"""Fila de espera para las funciones con mucha demanda (Entrega 6).

Cuando se abre la venta de algo muy pedido no dejamos que todos pidan butacas a la vez:
cada persona saca un turno y la vamos dejando entrar de a tandas (TANDA personas cada
CADA segundos). Mientras espera ve cuántas personas tiene adelante. Así a la base no le
llegan miles de reservas juntas: la fila absorbe el pico y la base trabaja a un ritmo
que aguanta (en la materia, "queue-based load leveling").

La fila se prende por función (tabla filas): la prende el administrador del cliente desde
el panel, por ejemplo el día que abre la venta de un recital. Si una función no tiene
fila, el turno contesta "sin_fila" y se reserva como siempre.

La persona que entra tiene SEGUNDOS_ADENTRO para reservar. Después, si no reservó, tiene
que volver a sacar turno (va al final). Una vez que reservó, la reserva dura lo de siempre.

La tanda la hace un hilo de cada instancia de órdenes. FOR UPDATE SKIP LOCKED sobre la
fila de la función y la hora de la última tanda: aunque haya dos instancias, cada tanda
se hace una sola vez.
"""
import math
import os
from datetime import timedelta

from fastapi import HTTPException

from .base import conectar

CADA = int(os.environ.get("SEGUNDOS_ENTRE_TANDAS", "3"))
TANDA_POR_DEFECTO = int(os.environ.get("TANDA_FILA", "20"))
ADENTRO = timedelta(seconds=int(os.environ.get("SEGUNDOS_ADENTRO", "300")))

# Las tablas (filas y turnos) están en base.py, con las demás



def leer_fila(conn, funcion_id):
    return conn.execute("SELECT funcion_id, tanda FROM filas WHERE funcion_id = %s", (funcion_id,)).fetchone()


def estado(conn, funcion_id, sesion_id):
    """Cómo está el turno de una sesión. None si no sacó turno."""
    fila = leer_fila(conn, funcion_id)
    if fila is None:
        return {"funcion_id": funcion_id, "estado": "sin_fila"}
    turno = conn.execute("SELECT numero, entro, now() AS ahora FROM turnos WHERE funcion_id = %s AND sesion_id = %s",
                         (funcion_id, sesion_id)).fetchone()
    if turno is None:
        return None
    base = {"funcion_id": funcion_id, "tanda": fila["tanda"], "cada_segundos": CADA}
    if turno["entro"] is not None:
        hasta = turno["entro"] + ADENTRO
        return {**base, "estado": "adentro" if hasta > turno["ahora"] else "vencido", "hasta": hasta}
    adelante = conn.execute("SELECT count(*) AS n FROM turnos WHERE funcion_id = %s AND entro IS NULL AND numero < %s",
                            (funcion_id, turno["numero"])).fetchone()["n"]
    return {**base, "estado": "esperando", "adelante": adelante,
            "espera_estimada": math.ceil((adelante + 1) / fila["tanda"]) * CADA}


def sacar_turno(funcion_id, sesion_id):
    """Pone a la sesión en la fila (si ya estaba, la deja donde está). Si el turno se le
    había vencido sin reservar, vuelve a la fila, al final."""
    with conectar() as conn:
        if leer_fila(conn, funcion_id) is not None:
            conn.execute(
                "INSERT INTO turnos (funcion_id, sesion_id) VALUES (%s, %s) ON CONFLICT (funcion_id, sesion_id) "
                "DO UPDATE SET numero = nextval(pg_get_serial_sequence('ordenes.turnos', 'numero')), "
                "pedido = now(), entro = NULL WHERE turnos.entro IS NOT NULL AND turnos.entro < now() - %s",
                (funcion_id, sesion_id, ADENTRO))
        return estado(conn, funcion_id, sesion_id)


def ver_turno(funcion_id, sesion_id):
    with conectar() as conn:
        turno = estado(conn, funcion_id, sesion_id)
    if turno is None:
        raise HTTPException(404, "Esta sesión no sacó turno para esa función (POST /v1/sesiones/{id}/turno)")
    return turno


def exigir_turno(funcion_id, sesion_id):
    """Antes de reservar: si la función tiene fila, la sesión tiene que estar adentro."""
    with conectar() as conn:
        turno = estado(conn, funcion_id, sesion_id)
    if turno is None or turno["estado"] in ("esperando", "vencido"):
        motivo = {None: "primero hay que sacar turno (POST /v1/sesiones/{id}/turno)",
                  "esperando": "todavía no es tu turno",
                  "vencido": "se te pasó el turno sin reservar, hay que sacar otro"}[turno and turno["estado"]]
        raise HTTPException(409, f"Esta función tiene fila de espera: {motivo}")


def dejar_entrar():
    """Una tanda en cada función con fila a la que ya le toca. Devuelve cuántos entraron."""
    entraron = 0
    with conectar() as conn:
        filas = conn.execute(
            "SELECT funcion_id, tanda FROM filas WHERE ultima_tanda IS NULL OR ultima_tanda <= now() - %s "
            "FOR UPDATE SKIP LOCKED", (timedelta(seconds=CADA),)).fetchall()
        for fila in filas:
            entraron += conn.execute(
                "UPDATE turnos SET entro = now() WHERE (funcion_id, sesion_id) IN ("
                " SELECT funcion_id, sesion_id FROM turnos WHERE funcion_id = %s AND entro IS NULL"
                " ORDER BY numero LIMIT %s)", (fila["funcion_id"], fila["tanda"])).rowcount
            conn.execute("UPDATE filas SET ultima_tanda = now() WHERE funcion_id = %s", (fila["funcion_id"],))
    return entraron


def cambiar(cliente, funcion_id, activa, tanda):
    """Prende o apaga la fila de una función (lo pide el panel del cliente). Al apagarla,
    los que estaban esperando pasan directo."""
    with conectar() as conn:
        if activa:
            conn.execute("INSERT INTO filas (funcion_id, cliente, tanda) VALUES (%s, %s, %s) "
                         "ON CONFLICT (funcion_id) DO UPDATE SET tanda = EXCLUDED.tanda",
                         (funcion_id, cliente, tanda or TANDA_POR_DEFECTO))
        else:
            conn.execute("DELETE FROM filas WHERE funcion_id = %s", (funcion_id,))
            conn.execute("DELETE FROM turnos WHERE funcion_id = %s", (funcion_id,))
        return resumen(conn, funcion_id)


def resumen(conn, funcion_id):
    """Para el panel: si la fila está prendida, cuántos esperan y cuántos están adentro."""
    fila = leer_fila(conn, funcion_id)
    if fila is None:
        return None
    cuenta = conn.execute(
        "SELECT count(*) FILTER (WHERE entro IS NULL) AS esperando, "
        "count(*) FILTER (WHERE entro > now() - %s) AS adentro FROM turnos WHERE funcion_id = %s",
        (ADENTRO, funcion_id)).fetchone()
    return {"tanda": fila["tanda"], "cada_segundos": CADA, **cuenta}
