"""Conexión a Postgres del servicio de pagos y sus tablas (esquema propio: pagos)."""
import os
import time

import psycopg
from psycopg.rows import dict_row

from comun import base as base_comun
from comun import mensajes

DATABASE_URL = os.environ.get(
    "DATABASE_URL", "postgresql://ticketstar:ticketstar@localhost:5432/ticketstar"
)

TABLAS = """
CREATE SCHEMA IF NOT EXISTS pagos;

-- La cuenta de cada cliente en la pasarela. El cliente cobra con su propia cuenta
-- (la plata le llega a él); nosotros solo usamos el token para armar los cobros.
-- En producción el token y el secreto irían cifrados o en un gestor de secretos.
CREATE TABLE IF NOT EXISTS pagos.cuentas (
    cliente         TEXT PRIMARY KEY,
    token           TEXT NOT NULL,
    secreto_webhook TEXT NOT NULL
);

-- Un pago por cada intento de pagar una reserva.
--   pendiente   -> se armó el link de pago y la persona todavía no pagó
--   rechazado   -> la pasarela rechazó la tarjeta
--   aprobado    -> la pasarela cobró, falta confirmar la compra en órdenes
--   confirmado  -> órdenes confirmó la compra (hay orden_id)
--   reembolsado -> no se pudo confirmar (la reserva venció o se canceló) y se devolvió la plata
CREATE TABLE IF NOT EXISTS pagos.pagos (
    id              UUID PRIMARY KEY,
    cliente         TEXT NOT NULL,
    reserva_id      UUID NOT NULL,
    sesion_id       UUID,
    monto           INT NOT NULL,
    preferencia     TEXT UNIQUE,
    pasarela_id     TEXT UNIQUE,
    estado          TEXT NOT NULL DEFAULT 'pendiente'
                    CHECK (estado IN ('pendiente', 'rechazado', 'aprobado', 'confirmado', 'reembolsado')),
    orden_id        UUID,
    detalle         TEXT,
    intentos        INT NOT NULL DEFAULT 0,
    proximo_intento TIMESTAMPTZ,
    creado          TIMESTAMPTZ NOT NULL DEFAULT now(),
    actualizado     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS pagos_por_reserva ON pagos.pagos (reserva_id);
""" + mensajes.TABLA.format(esquema="pagos")

# Las cuentas de la pasarela de prueba de los dos clientes de la demo
CUENTAS_DEMO = [
    ("teatro-avenida", os.environ.get("PASARELA_TOKEN_TEATRO", "pas_test_teatro_7c1e9a42"),
     os.environ.get("PASARELA_SECRETO_TEATRO", "whsec_teatro_5d2b8e91")),
    ("club-atletico", os.environ.get("PASARELA_TOKEN_CLUB", "pas_test_club_3f58b2c6"),
     os.environ.get("PASARELA_SECRETO_CLUB", "whsec_club_a4c7e013")),
]


def conectar():
    return base_comun.conectar(
        DATABASE_URL,
        row_factory=dict_row,
        connect_timeout=3,
        options="-c search_path=pagos",
    )


def esperar_base(intentos=30):
    for intento in range(1, intentos + 1):
        try:
            with base_comun.conectar(DATABASE_URL, connect_timeout=3):
                return
        except psycopg.OperationalError:
            print(f"Esperando a la base ({intento}/{intentos})...", flush=True)
            time.sleep(1)
    raise RuntimeError("No se pudo conectar a la base de datos")


def crear_tablas():
    with conectar() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(1006)")
        conn.execute(TABLAS)
        for cliente, token, secreto in CUENTAS_DEMO:
            conn.execute("INSERT INTO cuentas VALUES (%s, %s, %s) ON CONFLICT (cliente) DO NOTHING",
                         (cliente, token, secreto))
