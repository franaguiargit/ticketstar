"""Servicio de facturación de TicketStar (Entrega 6).

Lleva la cuenta de cuántas entradas vendió cada cliente, para saber cuánto cobrarle.
El cliente cobra las entradas con su propia cuenta de la pasarela; nosotros le
facturamos aparte un cargo fijo por entrada vendida (la tarifa de cada cliente).

Escucha la cola "facturacion" (el aviso orden.confirmada) y no participa de la compra:
si este servicio está caído nadie deja de comprar, los avisos se juntan en la cola y
se suman cuando vuelve. Si el mismo aviso llega dos veces, se cuenta una sola
(orden_id es la clave).

El panel del cliente (acceso) le pide el resumen del mes por /interno/facturacion/{cliente}.
"""
import json
import os
import socket
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import pika
import psycopg
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from psycopg.rows import dict_row

from comun import base as base_comun
from comun.salud import EstadoBase
from comun import consul, tls

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://ticketstar:ticketstar@localhost:5432/ticketstar")
RABBITMQ_URL = os.environ.get("RABBITMQ_URL", "amqps://ticketstar:ticketstar@rabbitmq:5671/")
INSTANCIA = os.environ.get("INSTANCIA") or socket.gethostname()

# Lo que escuchamos está en contratos/mensajes.v1.yaml
EXCHANGE = "ticketstar"
COLA = "facturacion"
AVISO = "orden.confirmada"

TABLAS = """
CREATE SCHEMA IF NOT EXISTS facturacion;

-- Lo que le cobramos a cada cliente por entrada vendida (en pesos)
CREATE TABLE IF NOT EXISTS facturacion.tarifas (
    cliente     TEXT PRIMARY KEY,
    por_entrada INT NOT NULL
);

-- Una fila por orden confirmada. Guardamos el cargo con la tarifa de ese momento:
-- si después cambia la tarifa, lo ya vendido no cambia.
CREATE TABLE IF NOT EXISTS facturacion.ventas (
    orden_id  UUID PRIMARY KEY,
    cliente   TEXT NOT NULL,
    entradas  INT NOT NULL,
    total     INT NOT NULL,
    cargo     INT NOT NULL,
    mes       TEXT NOT NULL,
    creada    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ventas_por_mes ON facturacion.ventas (cliente, mes);
"""

TARIFAS_DEMO = [("teatro-avenida", 350), ("club-atletico", 250)]
TARIFA_POR_DEFECTO = 300

estado = {"cola": "conectando"}


def conectar():
    return base_comun.conectar(DATABASE_URL, row_factory=dict_row, connect_timeout=3,
                               options="-c search_path=facturacion")


def preparar_base(intentos=30):
    for intento in range(1, intentos + 1):
        try:
            with conectar() as conn:
                conn.execute("SELECT pg_advisory_xact_lock(1007)")
                conn.execute(TABLAS)
                for cliente, por_entrada in TARIFAS_DEMO:
                    conn.execute("INSERT INTO tarifas VALUES (%s, %s) ON CONFLICT (cliente) DO NOTHING",
                                 (cliente, por_entrada))
                return
        except psycopg.OperationalError:
            print(f"Esperando a la base ({intento}/{intentos})...", flush=True)
            time.sleep(1)
    raise RuntimeError("No se pudo conectar a la base de datos")


# --------------------------------------------------------------------------- la cola
def sumar(orden):
    """Suma una orden confirmada. Devuelve False si ya estaba sumada."""
    entradas = len(orden["butacas"])
    mes = orden.get("creada", datetime.now(timezone.utc).isoformat())[:7]
    with conectar() as conn:
        tarifa = conn.execute("SELECT por_entrada FROM tarifas WHERE cliente = %s", (orden["cliente"],)).fetchone()
        por_entrada = tarifa["por_entrada"] if tarifa else TARIFA_POR_DEFECTO
        fila = conn.execute(
            "INSERT INTO ventas (orden_id, cliente, entradas, total, cargo, mes) VALUES (%s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (orden_id) DO NOTHING RETURNING orden_id",
            (orden["orden_id"], orden["cliente"], entradas, orden["total"], entradas * por_entrada, mes),
        ).fetchone()
    return fila is not None


def al_recibir(canal, entrega, propiedades, cuerpo):
    try:
        orden = json.loads(cuerpo)
        if not sumar(orden):
            print(f"La orden {orden['codigo']} ya estaba sumada", flush=True)
    except (ValueError, KeyError, TypeError) as error:
        print(f"Aviso descartado, viene mal armado: {error!r}", flush=True)
    except psycopg.OperationalError:
        time.sleep(3)
        canal.basic_nack(entrega.delivery_tag, requeue=True)
        return
    canal.basic_ack(entrega.delivery_tag)


def escuchar(detener):
    while not detener.is_set():
        try:
            conexion = pika.BlockingConnection(tls.parametros_rabbit(RABBITMQ_URL))
            canal = conexion.channel()
            canal.exchange_declare(EXCHANGE, exchange_type="topic", durable=True)
            canal.queue_declare(COLA, durable=True)
            canal.queue_bind(COLA, EXCHANGE, routing_key=AVISO)
            canal.basic_qos(prefetch_count=10)
            canal.basic_consume(COLA, al_recibir)
            estado["cola"] = "ok"
            print("Escuchando la cola de facturación", flush=True)
            while not detener.is_set():
                conexion.process_data_events(time_limit=1)
            conexion.close()
        except (pika.exceptions.AMQPError, OSError):
            estado["cola"] = "sin conexion"
            detener.wait(3)


# --------------------------------------------------------------------------- la API (interna)

estado_base = EstadoBase()  # lo que contesta /salud sobre la base


@asynccontextmanager
async def lifespan(app):
    estado_base.arrancar(conectar)
    preparar_base()
    detener = threading.Event()
    threading.Thread(target=escuchar, args=(detener,), daemon=True).start()
    registro = consul.mantener_registro("facturacion")
    yield
    registro.parar()
    detener.set()


app = FastAPI(title="TicketStar - facturacion", version="0.6.0", lifespan=lifespan)


@app.exception_handler(psycopg.OperationalError)
async def base_caida(request, exc):
    return JSONResponse({"detail": "El servicio no está disponible en este momento"}, status_code=503)


@app.get("/salud")
async def salud():
    # async y sin consultar la base acá: ver comun/salud.py (Entrega 6)
    base = estado_base.estado
    return {"servicio": "facturacion", "estado": "ok", "base": base, "instancia": INSTANCIA, "cola": estado["cola"]}


@app.get("/interno/facturacion/{cliente}")
def resumen(cliente: str, mes: str = ""):
    """Lo que vendió un cliente en un mes (por defecto el actual) y lo que le cobramos."""
    mes = mes or datetime.now(timezone.utc).strftime("%Y-%m")
    if len(mes) != 7 or mes[4] != "-":
        raise HTTPException(422, "El mes va como AAAA-MM")
    with conectar() as conn:
        suma = conn.execute(
            "SELECT count(*) AS ordenes, coalesce(sum(entradas), 0) AS entradas, coalesce(sum(total), 0) AS vendido, "
            "coalesce(sum(cargo), 0) AS a_cobrar FROM ventas WHERE cliente = %s AND mes = %s", (cliente, mes),
        ).fetchone()
        tarifa = conn.execute("SELECT por_entrada FROM tarifas WHERE cliente = %s", (cliente,)).fetchone()
    return {"cliente": cliente, "mes": mes, "por_entrada": tarifa["por_entrada"] if tarifa else TARIFA_POR_DEFECTO,
            **{k: int(v) for k, v in suma.items()}}
