"""Verificación de las entradas en la puerta (Entrega 5).

El QR de cada entrada es un texto firmado: TS1.<datos>.<firma>. Lo firma órdenes con
su clave privada Ed25519 cuando se confirma la compra. Acá tenemos solamente la
clave pública: alcanza para saber si una entrada es auténtica y no fue modificada,
pero no sirve para fabricar entradas nuevas. Así, aunque alguien se meta en la
puerta, no puede inventar entradas.

Que la firma esté bien no alcanza: la misma entrada (por ejemplo, una captura del
QR compartida) puede pasar dos veces. Eso lo frena la tabla de ingresos, en
main.validar_entrada.
"""
import base64
import functools
import json
import os

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization

from .claves import CARPETA


@functools.cache
def _clave_publica():
    with open(os.path.join(CARPETA, "firma-entradas.pub"), "rb") as archivo:
        return serialization.load_pem_public_key(archivo.read())


def _b64(texto):
    return base64.urlsafe_b64decode(texto + "=" * (-len(texto) % 4))


def leer_entrada(codigo):
    """Devuelve los datos de la entrada si la firma es válida, o None si no."""
    partes = (codigo or "").strip().split(".")
    if len(partes) != 3 or partes[0] != "TS1":
        return None
    try:
        _clave_publica().verify(_b64(partes[2]), f"{partes[0]}.{partes[1]}".encode())
        datos = json.loads(_b64(partes[1]))
    except (InvalidSignature, ValueError, TypeError):
        return None
    if not all(k in datos for k in ("e", "c", "f", "b")):
        return None
    return {"entrada_id": datos["e"], "cliente": datos["c"], "funcion_id": datos["f"], "butaca": datos["b"],
            "evento": datos.get("n", ""), "fecha": datos.get("d", "")}
