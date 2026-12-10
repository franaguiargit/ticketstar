"""Entradas con QR firmado (Entrega 5).

Cuando se confirma una compra se emite una entrada por butaca. Lo que va en el QR
es un texto firmado: TS1.<datos>.<firma>. Los datos dicen de qué entrada, cliente,
función y butaca se trata; la firma es Ed25519 con la clave privada que tiene solo
este servicio (seguridad/certs/firma-entradas.key).

La puerta (servicio acceso) verifica la firma con la clave pública: si alguien
cambia un solo carácter, o arma una entrada de cero, la firma no coincide. Lo que
la firma no frena es que la misma entrada se use dos veces (una captura del QR
compartida): eso lo frena acceso, que anota cada entrada que pasa.
"""
import base64
import functools
import json
import os

import segno
from cryptography.hazmat.primitives import serialization

CARPETA = os.environ.get("CERTS", "/certs")


@functools.cache
def _clave_privada():
    with open(os.path.join(CARPETA, "firma-entradas.key"), "rb") as archivo:
        return serialization.load_pem_private_key(archivo.read(), None)


def _b64(datos):
    return base64.urlsafe_b64encode(datos).rstrip(b"=").decode()


def firmar(entrada_id, cliente, funcion_id, butaca, evento, fecha):
    datos = {"e": str(entrada_id), "c": cliente, "f": funcion_id, "b": butaca,
             "n": evento[:40], "d": fecha.isoformat()[:16]}
    cuerpo = "TS1." + _b64(json.dumps(datos, separators=(",", ":"), ensure_ascii=False).encode())
    return cuerpo + "." + _b64(_clave_privada().sign(cuerpo.encode()))


def qr_svg(codigo):
    """El QR como SVG, para mostrarlo en una página."""
    return segno.make(codigo, error="m").svg_inline(scale=3, border=2)
