"""Conexión a Postgres del servicio de acceso y sus tablas (esquema propio: acceso)."""
import os
import time

import psycopg
from psycopg.rows import dict_row

from comun import base as base_comun

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://ticketstar:ticketstar@localhost:5432/ticketstar")

TABLAS = """
CREATE SCHEMA IF NOT EXISTS acceso;

-- Los clientes dados de alta (el subdominio es el id)
CREATE TABLE IF NOT EXISTS acceso.clientes (
    id     TEXT PRIMARY KEY,
    nombre TEXT NOT NULL,
    activo BOOLEAN NOT NULL DEFAULT true
);

-- Claves de la API de cada cliente (las usa su sistema, de servidor a servidor).
-- No guardamos la clave: guardamos su hash. Si alguien se lleva la base, no le sirve.
CREATE TABLE IF NOT EXISTS acceso.claves (
    hash      TEXT PRIMARY KEY,
    prefijo   TEXT NOT NULL,
    cliente   TEXT NOT NULL REFERENCES acceso.clientes (id),
    creada    TIMESTAMPTZ NOT NULL DEFAULT now(),
    revocada  TIMESTAMPTZ
);

-- El personal del cliente que entra al panel: administradores y gente de la puerta.
-- La clave se guarda con scrypt (lenta a propósito, con sal propia).
CREATE TABLE IF NOT EXISTS acceso.usuarios (
    id                SERIAL PRIMARY KEY,
    cliente           TEXT NOT NULL REFERENCES acceso.clientes (id),
    usuario           TEXT NOT NULL,
    nombre            TEXT NOT NULL,
    rol               TEXT NOT NULL CHECK (rol IN ('admin', 'puerta')),
    clave_hash        TEXT NOT NULL,
    activo            BOOLEAN NOT NULL DEFAULT true,
    intentos_fallidos INT NOT NULL DEFAULT 0,
    bloqueado_hasta   TIMESTAMPTZ,
    creado            TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (cliente, usuario)
);

-- Cada vez que se escanea una entrada en la puerta (Entrega 5). La primera lectura
-- válida queda acá; si la misma entrada vuelve a pasar, se ve cuándo y por dónde entró.
CREATE TABLE IF NOT EXISTS acceso.ingresos (
    entrada_id TEXT PRIMARY KEY,
    cliente    TEXT NOT NULL,
    funcion_id INT NOT NULL,
    butaca     TEXT NOT NULL,
    puerta     TEXT NOT NULL,
    usuario    TEXT NOT NULL,
    momento    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Registro de lo que pasa en la puerta y en el panel (para auditar después)
CREATE TABLE IF NOT EXISTS acceso.registro (
    id      BIGSERIAL PRIMARY KEY,
    momento TIMESTAMPTZ NOT NULL DEFAULT now(),
    cliente TEXT NOT NULL,
    usuario TEXT,
    accion  TEXT NOT NULL,
    detalle TEXT
);
"""


def conectar():
    return base_comun.conectar(DATABASE_URL, row_factory=dict_row, connect_timeout=3,
                           options="-c search_path=acceso")


def esperar_base(intentos=60):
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
        conn.execute("SELECT pg_advisory_xact_lock(1004)")
        conn.execute(TABLAS)


def anotar(cliente, usuario, accion, detalle=None):
    with conectar() as conn:
        conn.execute("INSERT INTO registro (cliente, usuario, accion, detalle) VALUES (%s, %s, %s, %s)",
                     (cliente, usuario, accion, detalle))
