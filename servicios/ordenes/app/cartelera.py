"""Llamada al servicio de eventos (canal síncrono, REST).

Órdenes no toca las tablas de eventos. Cuando necesita saber cómo es la sala de
una función se lo pide por HTTP, directo por la red interna y sin pasar por el
gateway. Es síncrono porque sin esa respuesta no podemos seguir: la persona
está esperando el mapa de butacas en la pantalla.

Desde la Entrega 4 no tenemos anotada la dirección de eventos: se la pedimos a
Consul en el momento (consul.buscar). Si hay varias instancias, probamos con una
y, si no contesta, con la siguiente. Lo que contesta /interno/funciones está en
el contrato contratos/interno.v1.yaml.
"""
import httpx

from . import consul


class CarteleraNoDisponible(Exception):
    """El servicio de eventos no contestó o contestó con un error."""


def pedir_funcion(cliente, funcion_id):
    """Devuelve la función con sus sectores, o None si ese cliente no tiene esa función."""
    instancias = consul.buscar("eventos")
    if not instancias:
        raise CarteleraNoDisponible("Consul no tiene ninguna instancia sana de eventos")

    ultimo_error = None
    for direccion in instancias:
        try:
            respuesta = httpx.get(
                f"{direccion}/interno/funciones/{funcion_id}",
                headers={"X-Cliente": cliente},
                timeout=3,
            )
        except httpx.HTTPError as error:
            # Esa instancia no contestó (puede que se haya caído hace un segundo y
            # Consul todavía no se enteró): probamos con la siguiente
            ultimo_error = error
            continue
        if respuesta.status_code == 404:
            return None
        if respuesta.status_code != 200:
            raise CarteleraNoDisponible(f"eventos respondió {respuesta.status_code}")
        return respuesta.json()
    raise CarteleraNoDisponible(f"ninguna instancia de eventos contestó ({ultimo_error})")
