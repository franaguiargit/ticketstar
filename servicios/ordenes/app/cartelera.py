"""Llamada al servicio de eventos (canal síncrono, REST).

Órdenes no toca las tablas de eventos. Cuando necesita saber cómo es la sala de
una función se lo pide por HTTPS, directo por la red interna y sin pasar por el
gateway. Es síncrono porque sin esa respuesta no podemos seguir: la persona
está esperando el mapa de butacas en la pantalla.

A eventos lo buscamos en Consul en el momento (Entrega 4). Si hay varias
instancias, probamos con una y, si no contesta, con la siguiente (eso lo hace
comun.consul.llamar). Lo que contesta /interno/funciones está en el contrato
contratos/interno.v1.yaml.
"""
from comun import consul


class CarteleraNoDisponible(Exception):
    """El servicio de eventos no contestó o contestó con un error."""


def pedir_funcion(cliente, funcion_id):
    """Devuelve la función con sus sectores, o None si ese cliente no tiene esa función."""
    try:
        respuesta = consul.llamar("eventos", "GET", f"/interno/funciones/{funcion_id}",
                                  headers={"X-Cliente": cliente})
    except consul.ServicioNoDisponible as error:
        raise CarteleraNoDisponible(str(error)) from error
    if respuesta.status_code == 404:
        return None
    if respuesta.status_code != 200:
        raise CarteleraNoDisponible(f"eventos respondió {respuesta.status_code}")
    return respuesta.json()
