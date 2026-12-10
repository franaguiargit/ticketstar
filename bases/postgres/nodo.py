# -*- coding: utf-8 -*-
"""Supervisor de un nodo de Postgres de TicketStar (Entrega 5).

Tenemos dos nodos de Postgres: uno es el primario (recibe las escrituras) y el otro es
una réplica que copia todo lo que pasa en el primario. Cada nodo corre este programa,
que decide qué papel le toca y lo cambia si hace falta:

- Quién es el primario lo decide un candado en Consul (clave ticketstar/postgres/lider).
  Consul tiene 3 servidores y usa Raft, así que el candado lo tiene uno solo aunque se
  caiga un servidor. El candado va atado a una sesión que hay que renovar: si el nodo
  primario se muere, deja de renovarla, Consul la vence y el candado queda libre.
- Si un nodo no tiene el candado pero su Postgres está como primario, lo apaga en el
  momento (así nunca hay dos primarios a la vez, el "cerebro partido"). También se apaga
  si no puede hablar con Consul por más de unos segundos, antes de que venza su sesión.
- La replicación es sincrónica: el primario no confirma una escritura hasta que la réplica
  la tiene en disco. Así, si el primario se cae, no se pierde ninguna venta confirmada.
  La réplica solo puede tomar el candado si figura como sincrónica en Consul (clave
  ticketstar/postgres/sincronica). Si la réplica se cae, el primario pasa a asincrónico
  para no frenar las ventas, y antes la borra de esa clave: con eso elegimos no perder
  datos antes que seguir andando (si justo después se cae el primario, hay que esperarlo).
- El nodo que vuelve después de una caída arranca como réplica del primario nuevo:
  borra sus datos y se copia todo de nuevo (pg_basebackup). Con la base chica de
  TicketStar tarda unos segundos.

Las aplicaciones no saben cuál es el primario: se conectan con los dos hosts en la URL y
target_session_attrs=read-write, y libpq elige el que acepta escrituras.

Variables: NODO (postgres-1), HOST_NODO y PUERTO_NODO (cómo lo encuentran los demás),
OTRO_NODO y OTRO_PUERTO, PGDATA, PG_BIN, CERTS, CONSUL_URL (lista separada por comas),
ESCUCHA, RED_PERMITIDA, CLAVE_BASE.
"""
import base64
import json
import os
import pathlib
import shutil
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request

NODO = os.environ["NODO"]
HOST = os.environ.get("HOST_NODO", NODO)
PUERTO = os.environ.get("PUERTO_NODO", "5432")
OTRO_HOST = os.environ["OTRO_NODO"]
OTRO_PUERTO = os.environ.get("OTRO_PUERTO", "5432")
PGDATA = pathlib.Path(os.environ["PGDATA"])
BIN = os.environ.get("PG_BIN", "")
CERTS = os.environ.get("CERTS", "/certs")
ESCUCHA = os.environ.get("ESCUCHA", "0.0.0.0")
RED = os.environ.get("RED_PERMITIDA", "0.0.0.0/0")
USUARIO = "ticketstar"
CLAVE = os.environ.get("CLAVE_BASE", "ticketstar")
CONSUL = [u.strip().rstrip("/") for u in os.environ.get("CONSUL_URL", "https://consul:8501").split(",")]

CLAVE_LIDER = "ticketstar/postgres/lider"
CLAVE_SINCRONICA = "ticketstar/postgres/sincronica"
TTL = 10           # segundos de la sesión de Consul (el mínimo que acepta)
MARGEN = 7         # sin renovar por más de esto, el primario se apaga solo
ESPERA_AJENA = 3   # la réplica espera esto con el candado libre, por si el primario lo retoma
pausa_hasta = 0    # después de soltar el candado por una falla, no lo volvemos a pedir enseguida


def log(texto):
    print(f"{time.strftime('%H:%M:%S')} [{NODO}] {texto}", flush=True)


# --------------------------------------------------------------------------- Consul
class ConsulCaido(Exception):
    pass


_contexto = ssl.create_default_context(cafile=f"{CERTS}/ca.crt")
_servidor = 0


def consul(metodo, ruta, cuerpo=None):
    """Pide algo a Consul probando los servidores en orden. Devuelve el JSON, o None si es 404."""
    global _servidor
    error = None
    for i in range(len(CONSUL)):
        n = (_servidor + i) % len(CONSUL)
        datos = None
        if cuerpo is not None:
            datos = cuerpo.encode() if isinstance(cuerpo, str) else json.dumps(cuerpo).encode()
        pedido = urllib.request.Request(CONSUL[n] + ruta, data=datos, method=metodo)
        try:
            with urllib.request.urlopen(pedido, context=_contexto, timeout=3) as respuesta:
                _servidor = n
                texto = respuesta.read()
                return json.loads(texto) if texto else None
        except urllib.error.HTTPError as e:
            if e.code == 404:
                _servidor = n
                return None
            error = e  # por ejemplo 500 "No cluster leader": probamos con otro
        except OSError as e:
            error = e
    raise ConsulCaido(str(error))


def leer_clave(clave):
    """Devuelve (valor, sesion) de una clave de Consul; (None, None) si no existe."""
    datos = consul("GET", f"/v1/kv/{clave}")
    if not datos:
        return None, None
    valor = base64.b64decode(datos[0]["Value"]).decode() if datos[0].get("Value") else ""
    return valor, datos[0].get("Session")


# --------------------------------------------------------------------------- Postgres
def programa(nombre):
    return os.path.join(BIN, nombre) if BIN else nombre


def correr(*args, **kw):
    env = {**os.environ, "PGPASSWORD": CLAVE}
    return subprocess.run([programa(args[0]), *args[1:]], capture_output=True, text=True, env=env, **kw)


def clave_tls():
    """Postgres en Linux no acepta una clave privada que puedan leer otros usuarios: la copiamos con permiso 600."""
    origen = pathlib.Path(CERTS) / "postgres.key"
    if os.name == "nt":
        return origen.as_posix()
    destino = PGDATA.parent / "postgres.key"
    shutil.copyfile(origen, destino)
    os.chmod(destino, 0o600)
    return destino.as_posix()


def opciones():
    return (f"-p {PUERTO} -c listen_addresses={ESCUCHA} -c ssl=on -c ssl_cert_file={CERTS}/postgres.crt "
            f"-c ssl_key_file={clave_tls()} -c cluster_name={NODO} -c wal_sender_timeout=5s "
            f"-c wal_receiver_timeout=5s -c wal_keep_size=256MB -c hot_standby=on")


def tiene_datos():
    return (PGDATA / "PG_VERSION").exists()


def es_replica_en_disco():
    return (PGDATA / "standby.signal").exists()


def corriendo():
    return tiene_datos() and correr("pg_ctl", "status", "-D", str(PGDATA)).returncode == 0


def arrancar():
    # Sin capturar la salida: el proceso de Postgres hereda la nuestra y escribe ahí su log
    r = subprocess.run([programa("pg_ctl"), "start", "-w", "-t", "120", "-D", str(PGDATA), "-o", opciones()],
                       env={**os.environ, "PGPASSWORD": CLAVE})
    if r.returncode != 0:
        raise RuntimeError("no arrancó postgres")


def apagar(modo="fast"):
    correr("pg_ctl", "stop", "-D", str(PGDATA), "-m", modo, "-t", "30")


def sql(consulta, host=None, puerto=None):
    conexion = (f"host={host or HOST} port={puerto or PUERTO} user={USUARIO} dbname=postgres "
                f"sslmode=verify-full sslrootcert={CERTS}/ca.crt connect_timeout=3")
    r = correr("psql", conexion, "-AtX", "-c", consulta, timeout=20)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip())
    return r.stdout.strip()


def escribir_hba():
    (PGDATA / "pg_hba.conf").write_text(
        "# TicketStar: solo conexiones cifradas y con clave\n"
        f"hostssl   all          all          {RED}  scram-sha-256\n"
        f"hostssl   replication  all          {RED}  scram-sha-256\n"
        "hostnossl all          all          all    reject\n", encoding="utf-8")


def crear_desde_cero():
    """El primer arranque del sistema: no hay datos en ningún lado."""
    log("no hay datos y nadie es primario: creo la base desde cero")
    PGDATA.mkdir(parents=True, exist_ok=True)
    archivo = PGDATA.parent / "clave-inicial"
    archivo.write_text(CLAVE, encoding="ascii")
    r = correr("initdb", "-D", str(PGDATA), "-U", USUARIO, f"--pwfile={archivo}", "-E", "UTF8",
               "--locale=C", "-A", "scram-sha-256")
    archivo.unlink()
    if r.returncode != 0:
        raise RuntimeError(r.stderr)
    escribir_hba()
    arrancar()
    sql("CREATE DATABASE ticketstar")


def copiar_del_primario():
    """Borra lo que haya y se copia todo del primario actual, para quedar como su réplica."""
    log(f"me copio los datos del primario ({OTRO_HOST}:{OTRO_PUERTO})")
    if PGDATA.exists():
        shutil.rmtree(PGDATA)
    conexion = (f"host={OTRO_HOST} port={OTRO_PUERTO} user={USUARIO} sslmode=verify-full "
                f"sslrootcert={CERTS}/ca.crt application_name={NODO}")
    r = correr("pg_basebackup", "-d", conexion, "-D", str(PGDATA), "-X", "stream", "-c", "fast", timeout=300)
    if r.returncode != 0:
        if PGDATA.exists():
            shutil.rmtree(PGDATA)
        raise RuntimeError(r.stderr.strip())
    # La réplica sigue al primario con esta conexión (la escribimos nosotros, a la vista)
    with open(PGDATA / "postgresql.auto.conf", "a", encoding="utf-8") as f:
        f.write(f"primary_conninfo = '{conexion} password={CLAVE}'\n")
        f.write("synchronous_standby_names = ''\n")
    (PGDATA / "standby.signal").touch()
    escribir_hba()
    arrancar()
    log("quedé como réplica")


def en_recuperacion():
    return sql("SELECT pg_is_in_recovery()") == "t"


def promover():
    log("tomé el candado: paso a ser el primario")
    # La réplica copió del primario su synchronous_standby_names: se vacía antes de promover,
    # si no el primario nuevo esperaría a una réplica que todavía no existe
    sql("ALTER SYSTEM SET synchronous_standby_names = ''")
    sql("SELECT pg_reload_conf()")
    sql("SELECT pg_promote(true, 60)")
    log("ahora soy el primario")


def ajustar_sincronia(sesion):
    """En el primario: replicación sincrónica si la réplica está al día; si no, asincrónica."""
    filas = [f.split("|") for f in sql(
        "SELECT application_name, state, sync_state FROM pg_stat_replication").splitlines() if f]
    al_dia = [f for f in filas if f[1] == "streaming"]
    actual = sql("SHOW synchronous_standby_names").strip('"')
    anotada, _ = leer_clave(CLAVE_SINCRONICA)
    if al_dia:
        nombre = al_dia[0][0]
        if actual != nombre:
            log(f"{nombre} está al día: replicación sincrónica")
            sql(f"ALTER SYSTEM SET synchronous_standby_names = '\"{nombre}\"'")
            sql("SELECT pg_reload_conf()")
        elif al_dia[0][2] == "sync" and anotada != nombre:
            consul("PUT", f"/v1/kv/{CLAVE_SINCRONICA}?acquire={sesion}", nombre)
    else:
        if anotada:
            # Primero se borra de Consul (ya no puede tomar el candado) y recién después se
            # deja de esperar a la réplica. Al revés, podría quedar una venta solo en el primario
            consul("PUT", f"/v1/kv/{CLAVE_SINCRONICA}?acquire={sesion}", "")
        if actual:
            log("la réplica no está: paso a replicación asincrónica para no frenar las ventas")
            sql("ALTER SYSTEM SET synchronous_standby_names = ''")
            sql("SELECT pg_reload_conf()")


# --------------------------------------------------------------------------- el ciclo
def main():
    sesion = None
    ultima_renovacion = time.time()
    libre_desde = None
    soy_lider = False

    if tiene_datos() and corriendo():
        apagar("immediate")  # quedó de una corrida anterior: arrancamos limpios

    while True:
        try:
            # 1. La sesión de Consul (si se venció, otra nueva)
            if sesion and consul("PUT", f"/v1/session/renew/{sesion}") is None:
                log("se venció mi sesión en Consul")
                sesion = None
                soy_lider = False
            if not sesion:
                sesion = consul("PUT", "/v1/session/create", {
                    "Name": f"postgres {NODO}", "TTL": f"{TTL}s", "LockDelay": "0s", "Behavior": "release",
                    "NodeChecks": [], "ServiceChecks": []})["ID"]
            ultima_renovacion = time.time()

            # 2. ¿Quién tiene el candado?
            valor, duenio = leer_clave(CLAVE_LIDER)
            lider = json.loads(valor)["nodo"] if valor else None
            if duenio == sesion:
                soy_lider = True
            else:
                soy_lider = False
                libre_desde = (libre_desde or time.time()) if not duenio else None
                if not duenio and time.time() > pausa_hasta and puedo_ser_lider(valor):
                    # La réplica le da unos segundos al primario por si solo cambió de servidor de Consul
                    if lider == NODO or not tiene_datos() or time.time() - libre_desde >= ESPERA_AJENA:
                        datos = json.dumps({"nodo": NODO, "host": HOST, "puerto": PUERTO})
                        soy_lider = bool(consul("PUT", f"/v1/kv/{CLAVE_LIDER}?acquire={sesion}", datos))

            # 3. Hacer lo que corresponde al papel
            if soy_lider:
                ser_primario(sesion)
            else:
                ser_replica(duenio)
        except ConsulCaido as e:
            # Sin Consul no sabemos si seguimos siendo el primario: pasado el margen, nos apagamos
            if time.time() - ultima_renovacion > MARGEN and corriendo() and not es_replica_en_disco():
                log(f"no puedo hablar con Consul ({e}): me apago para no quedar dos primarios")
                apagar("immediate")
                soy_lider = False
                sesion = None
        except Exception as e:  # noqa: BLE001 - el supervisor no se puede caer
            log(f"error: {e}")
        time.sleep(1)


def puedo_ser_lider(valor_lider):
    """Reglas para tomar el candado cuando está libre."""
    if not tiene_datos():
        return valor_lider is None  # solo en el primer arranque del sistema (nunca hubo primario)
    if not es_replica_en_disco():
        return True                 # yo era el primario (por ejemplo, se reinició Consul)
    anotada, _ = leer_clave(CLAVE_SINCRONICA)
    return anotada == NODO          # réplica: solo si tenía todo lo confirmado


def ser_primario(sesion):
    global pausa_hasta
    if not tiene_datos():
        crear_desde_cero()
    elif not corriendo():
        try:
            arrancar()
        except RuntimeError:
            # Si nuestro Postgres no levanta, soltamos el candado para que la réplica tome el lugar
            log("mi Postgres no arranca: suelto el candado")
            consul("PUT", f"/v1/session/destroy/{sesion}")
            pausa_hasta = time.time() + 30
            raise
        if es_replica_en_disco():
            promover()
        else:
            log("arranqué como primario")
    elif en_recuperacion():
        promover()
    ajustar_sincronia(sesion)


def ser_replica(duenio):
    if corriendo() and not es_replica_en_disco():
        # Postgres anda como primario pero el candado no es nuestro: afuera ya
        log("el candado no es mío y estoy como primario: me apago")
        apagar("immediate")
    if not duenio:
        return  # todavía no hay primario: esperamos (si teníamos datos de réplica, seguimos leyendo)
    if not tiene_datos() or not es_replica_en_disco():
        copiar_del_primario()  # un ex primario vuelve como réplica copiando todo de nuevo
    elif not corriendo():
        try:
            arrancar()
            log("arranqué como réplica")
        except RuntimeError:
            # Los datos de una réplica se pueden volver a copiar: los borramos y en la próxima vuelta se copia
            log("no arranca como réplica: borro los datos para copiarlos de nuevo")
            shutil.rmtree(PGDATA)
            raise


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
