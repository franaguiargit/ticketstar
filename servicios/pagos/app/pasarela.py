"""Cómo le hablamos a la pasarela de pagos, con un circuit breaker en el medio.

La pasarela es de otra empresa: si se cae o anda lenta no podemos hacer nada para
arreglarla, pero sí podemos no empeorar las cosas. Sin el circuit breaker, cada
persona que toca "Pagar" se queda esperando el timeout entero (3 segundos), y cada
pedido ocupa un hilo del servicio mientras tanto. Con el circuit breaker:

- cerrado: los pedidos pasan normalmente. Se cuentan las fallas seguidas.
- abierto: después de FALLAS_PARA_ABRIR fallas seguidas, durante SEGUNDOS_ABIERTO
  no se llama a la pasarela: se contesta enseguida que los pagos no están
  disponibles. La reserva de la persona no se pierde.
- medio abierto: pasado ese tiempo se deja pasar un solo pedido de prueba. Si
  sale bien se vuelve a cerrado; si falla, se abre de nuevo.

Cuenta como falla que no conteste, que tarde más que el timeout o que conteste 5xx.
Un 4xx (por ejemplo un pago que no existe) es una respuesta normal de la pasarela.
Cada instancia de pagos tiene su propio circuit breaker.
"""
import os
import threading
import time

import httpx

from comun import tls

PASARELA_API = os.environ.get("PASARELA_API", "https://pasarela:3003")
TIMEOUT = float(os.environ.get("PASARELA_TIMEOUT", "3"))
FALLAS_PARA_ABRIR = int(os.environ.get("FALLAS_PARA_ABRIR", "3"))
SEGUNDOS_ABIERTO = float(os.environ.get("SEGUNDOS_ABIERTO", "20"))


class PasarelaNoDisponible(Exception):
    pass


class CircuitBreaker:
    def __init__(self, fallas_para_abrir, segundos_abierto):
        self.fallas_para_abrir = fallas_para_abrir
        self.segundos_abierto = segundos_abierto
        self.estado = "cerrado"
        self.fallas = 0
        self.abierto_desde = 0.0
        self._lock = threading.Lock()

    def _cambiar(self, estado, motivo=""):
        if estado != self.estado:
            print(f"circuit breaker de la pasarela: {self.estado} -> {estado} {motivo}".rstrip(), flush=True)
            self.estado = estado

    def antes(self):
        """Se llama antes de cada pedido. Si el circuito está abierto, corta acá."""
        with self._lock:
            if self.estado == "abierto":
                if time.monotonic() - self.abierto_desde < self.segundos_abierto:
                    raise PasarelaNoDisponible("circuito abierto")
                self._cambiar("medio abierto", "(dejo pasar un pedido de prueba)")
                return
            if self.estado == "medio abierto":
                # Ya hay un pedido de prueba en camino: los demás esperan a ver cómo le va
                raise PasarelaNoDisponible("circuito medio abierto")

    def exito(self):
        with self._lock:
            self.fallas = 0
            self._cambiar("cerrado")

    def falla(self, motivo):
        with self._lock:
            self.fallas += 1
            if self.estado == "medio abierto" or self.fallas >= self.fallas_para_abrir:
                self.abierto_desde = time.monotonic()
                self._cambiar("abierto", f"({self.fallas} fallas seguidas, la última: {motivo})")


circuito = CircuitBreaker(FALLAS_PARA_ABRIR, SEGUNDOS_ABIERTO)


def llamar(metodo, ruta, token, **kw):
    """Un pedido a la API de la pasarela con la cuenta (token) del cliente."""
    circuito.antes()
    try:
        with httpx.Client(verify=tls.contexto(), timeout=TIMEOUT) as http:
            respuesta = http.request(metodo, PASARELA_API + ruta,
                                     headers={"Authorization": f"Bearer {token}"}, **kw)
    except httpx.HTTPError as error:
        circuito.falla(type(error).__name__)
        raise PasarelaNoDisponible(type(error).__name__) from error
    if respuesta.status_code >= 500:
        circuito.falla(f"respondió {respuesta.status_code}")
        raise PasarelaNoDisponible(f"respondió {respuesta.status_code}")
    circuito.exito()
    return respuesta
