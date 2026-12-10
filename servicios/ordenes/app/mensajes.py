"""Los avisos de órdenes van por el publicador común (comun/mensajes.py)."""
from comun.mensajes import EXCHANGE, estado  # noqa: F401  (verificar.py y /salud los usan)
from comun import mensajes as _mensajes

from .base import conectar


def arrancar_publicador():
    return _mensajes.arrancar_publicador(conectar)
