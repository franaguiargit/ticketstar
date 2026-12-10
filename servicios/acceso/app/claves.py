"""Claves, contraseñas y tokens (Entrega 5).

- Claves de la API: las usa el sistema de cada cliente. Son largas y al azar, así
  que alcanza con guardar su SHA-256 (no hace falta sal: no se pueden adivinar).
- Contraseñas del personal: las elige una persona, así que se guardan con scrypt,
  que es lento a propósito y lleva sal propia. Así, aunque se filtre la tabla,
  probar contraseñas de a millones no es viable.
- Tokens (JWT firmados con HS256): el del checkout (forma A) y el de la sesión del
  panel. Los firma solo este servicio con clave-tokens.txt, y dicen hasta cuándo valen.
"""
import base64
import functools
import hashlib
import hmac
import os
import secrets
import time

import jwt

CARPETA = os.environ.get("CERTS", "/certs")
EMISOR = "ticketstar-acceso"
SCRYPT = {"n": 2**14, "r": 8, "p": 1}


@functools.cache
def _clave_tokens():
    with open(os.path.join(CARPETA, "clave-tokens.txt"), encoding="ascii") as archivo:
        return archivo.read().strip()


# --------------------------------------------------------------------------- API
def hash_clave(clave):
    return hashlib.sha256(clave.encode()).hexdigest()


def nueva_clave(cliente):
    """Devuelve (clave, prefijo). La clave se muestra una sola vez; el prefijo sirve para reconocerla."""
    clave = f"tsk_{cliente.split('-')[0]}_{secrets.token_urlsafe(24)}"
    return clave, clave[:18]


# --------------------------------------------------------------------------- contraseñas
def hash_contrasena(contrasena):
    sal = os.urandom(16)
    h = hashlib.scrypt(contrasena.encode(), salt=sal, dklen=32, **SCRYPT)
    return "scrypt${n}${r}${p}${sal}${h}".format(
        **SCRYPT, sal=base64.b64encode(sal).decode(), h=base64.b64encode(h).decode())


# Para que tarde lo mismo si el usuario no existe (si no, por el tiempo se sabría qué usuarios hay)
_FALSO = hash_contrasena(secrets.token_hex(8))


def verificar_contrasena(contrasena, guardado):
    _, n, r, p, sal, h = (guardado or _FALSO).split("$")
    calculado = hashlib.scrypt(contrasena.encode(), salt=base64.b64decode(sal), dklen=32,
                               n=int(n), r=int(r), p=int(p))
    return guardado is not None and hmac.compare_digest(calculado, base64.b64decode(h))


# --------------------------------------------------------------------------- tokens
def firmar(tipo, datos, segundos):
    ahora = int(time.time())
    return jwt.encode({**datos, "typ": tipo, "iss": EMISOR, "iat": ahora, "exp": ahora + int(segundos)},
                      _clave_tokens(), algorithm="HS256")


def leer(token, tipo):
    """Devuelve los datos del token, o None si no es válido, venció o es de otro tipo.

    Se fija el algoritmo (HS256): un token con "alg": "none" o firmado con otra
    clave no pasa.
    """
    try:
        datos = jwt.decode(token, _clave_tokens(), algorithms=["HS256"], issuer=EMISOR,
                           options={"require": ["exp", "iat", "iss", "typ"]})
    except jwt.PyJWTError:
        return None
    return datos if datos.get("typ") == tipo else None
