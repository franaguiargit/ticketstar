"""Conexión a Postgres con los dos nodos (Entrega 5).

DATABASE_URL trae los dos nodos (postgres-1,postgres-2) y target_session_attrs=read-write:
libpq los prueba en orden y se queda con el que acepta escrituras, que es el primario.
Para no probar cada vez primero un nodo que está caído (en Windows, intentar conectarse
a un puerto cerrado tarda unos 2 segundos), recordamos cuál fue el primario la última vez
y lo ponemos primero en la lista.
"""
import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo

_ultimo = {}  # url -> (host, puerto) que aceptó escrituras la última vez


def conectar(url, **opciones):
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
