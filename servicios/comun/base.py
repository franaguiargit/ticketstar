"""Conexión a Postgres con los dos nodos (Entrega 5) y pool de conexiones (Entrega 6).

DATABASE_URL trae los dos nodos (postgres-1,postgres-2) y target_session_attrs=read-write:
libpq los prueba en orden y se queda con el que acepta escrituras, que es el primario.
Para no probar cada vez primero un nodo que está caído (en Windows, intentar conectarse
a un puerto cerrado tarda unos 2 segundos), recordamos cuál fue el primario la última vez
y lo ponemos primero en la lista.

Pool (Entrega 6). La prueba de carga mostró que abrir una conexión cuesta 60-90 ms (TLS y
autenticación) y que una reserva abría cuatro o cinco. Ahora `with conectar() as conn:`
presta una conexión que ya estaba abierta y al terminar la devuelve (con commit, o
rollback si hubo un error), en vez de cerrarla. Si una conexión se rompe (por ejemplo,
porque se cayó el primario) se tiran todas las que estaban guardadas para esa base: las
nuevas se conectan con target_session_attrs=read-write y encuentran al primario nuevo.
"""
import os
import threading

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.pq import TransactionStatus

_ultimo = {}  # url -> (host, puerto) que aceptó escrituras la última vez

# Cuántas conexiones sin usar se guardan como mucho por base (por proceso)
GUARDADAS = int(os.environ.get("CONEXIONES_GUARDADAS", "10"))
_libres = {}  # (url, opciones) -> conexiones abiertas sin usar
_candado = threading.Lock()


def _abrir(url, opciones):
    datos = conninfo_to_dict(url)
    hosts = str(datos.get("host", "")).split(",")
    if len(hosts) < 2:
        return psycopg.connect(url, **opciones)
    puertos = str(datos.get("port", "5432")).split(",")
    if len(puertos) == 1:
        puertos = puertos * len(hosts)
    nodos = list(zip(hosts, puertos))
    if _ultimo.get(url) in nodos:
        nodos.remove(_ultimo[url])
        nodos.insert(0, _ultimo[url])
    datos["host"] = ",".join(h for h, _ in nodos)
    datos["port"] = ",".join(p for _, p in nodos)
    conexion = psycopg.connect(make_conninfo(**datos), **opciones)
    _ultimo[url] = (conexion.info.host, str(conexion.info.port))
    return conexion


class _Prestada:
    """Lo que devuelve conectar(): se usa con `with` igual que una conexión de psycopg."""

    def __init__(self, clave, url, opciones):
        self.clave, self.url, self.opciones = clave, url, opciones
        self.conn = None

    def __enter__(self):
        with _candado:
            libres = _libres.get(self.clave, [])
            while libres and self.conn is None:
                conn = libres.pop()
                if not conn.closed and conn.info.transaction_status == TransactionStatus.IDLE:
                    self.conn = conn
                else:
                    conn.close()
        if self.conn is None:
            self.conn = _abrir(self.url, self.opciones)
        return self.conn

    def __exit__(self, tipo, error, traza):
        conn, self.conn = self.conn, None
        try:
            if tipo is None:
                conn.commit()
            else:
                conn.rollback()
        except psycopg.Error:
            conn.close()
        if conn.closed or conn.broken or isinstance(error, psycopg.OperationalError):
            # Se rompió: probablemente se cayó el primario. Las guardadas también son viejas.
            conn.close()
            descartar(self.clave)
            return False
        with _candado:
            libres = _libres.setdefault(self.clave, [])
            if len(libres) < GUARDADAS:
                libres.append(conn)
                return False
        conn.close()
        return False


def descartar(clave=None):
    """Cierra las conexiones guardadas (de una base, o de todas)."""
    with _candado:
        claves = [clave] if clave is not None else list(_libres)
        viejas = [c for k in claves for c in _libres.pop(k, [])]
    for conn in viejas:
        try:
            conn.close()
        except psycopg.Error:
            pass


def conectar(url, **opciones):
    clave = (url, tuple(sorted((k, repr(v)) for k, v in opciones.items())))
    return _Prestada(clave, url, opciones)
