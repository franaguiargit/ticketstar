"""Clientes, claves de la API y usuarios de la demo.

Las claves de la API de los dos clientes de prueba vienen de variables de entorno
(CLAVE_API_TEATRO, CLAVE_API_CLUB), las mismas que reciben sus sitios. En un
cliente real la clave se genera desde el panel y se muestra una sola vez.
Las contraseñas de los usuarios de la demo están en el README.
"""
import os

from . import claves
from .base import conectar

CLIENTES = [("teatro-avenida", "Teatro Avenida"), ("club-atletico", "Club Atlético")]

CLAVES_DEMO = {
    "teatro-avenida": os.environ.get("CLAVE_API_TEATRO", "tsk_teatro_demo_9f2c4e1ab7d84c3e"),
    "club-atletico": os.environ.get("CLAVE_API_CLUB", "tsk_club_demo_51be07c3a9e24f6d"),
}

# (cliente, usuario, nombre, rol, contraseña)
USUARIOS = [
    ("teatro-avenida", "lucia", "Lucía Gómez", "admin", "Admin-Teatro-2026"),
    ("teatro-avenida", "jorge", "Jorge Paz", "puerta", "Puerta-Teatro-2026"),
    ("club-atletico", "marta", "Marta Ruiz", "admin", "Admin-Club-2026"),
    ("club-atletico", "pedro", "Pedro Sosa", "puerta", "Puerta-Club-2026"),
]


def cargar():
    with conectar() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(1005)")
        for cliente, nombre in CLIENTES:
            conn.execute("INSERT INTO clientes (id, nombre) VALUES (%s, %s) ON CONFLICT DO NOTHING", (cliente, nombre))
        for cliente, clave in CLAVES_DEMO.items():
            conn.execute("INSERT INTO claves (hash, prefijo, cliente) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                         (claves.hash_clave(clave), clave[:18], cliente))
        for cliente, usuario, nombre, rol, contrasena in USUARIOS:
            existe = conn.execute("SELECT 1 FROM usuarios WHERE cliente = %s AND usuario = %s",
                                  (cliente, usuario)).fetchone()
            if not existe:
                conn.execute("INSERT INTO usuarios (cliente, usuario, nombre, rol, clave_hash) "
                             "VALUES (%s, %s, %s, %s, %s)",
                             (cliente, usuario, nombre, rol, claves.hash_contrasena(contrasena)))
