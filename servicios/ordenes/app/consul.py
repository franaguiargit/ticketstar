"""Descubrimiento de servicios con Consul (Entrega 4).

Ningún servicio tiene anotada la dirección de otro. Cada instancia, cuando
arranca, se anota en Consul con su dirección y una URL de salud (/salud).
Consul consulta esa URL cada 5 segundos: si una instancia no contesta, la marca
como caída y deja de darla a quien pregunte.

Para encontrar a otro servicio se le pregunta a Consul quiénes están sanos:
- el gateway lo hace por DNS (eventos.service.consul)
- órdenes lo hace por la API HTTP de Consul, con buscar() de este archivo

Este archivo está repetido en cada servicio (eventos y ordenes) a propósito:
cada servicio se construye por separado y no comparte código con los otros.
"""
import os
import random
import socket
import threading

import httpx

CONSUL_URL = os.environ.get("CONSUL_URL", "http://consul:8500")

# La última lista que nos dio Consul de cada servicio. Si Consul se cae, seguimos
# usando esta en vez de quedarnos sin saber a quién llamar.
_ultimas = {}


def mi_direccion():
    """La IP con la que nos ven los demás. En Docker es la del contenedor en la red interna."""
    return os.environ.get("DIRECCION") or socket.gethostbyname(socket.gethostname())


def _datos_registro(nombre, direccion, puerto):
    return {
        "ID": f"{nombre}-{direccion}-{puerto}",
        "Name": nombre,
        "Address": direccion,
        "Port": puerto,
        "Check": {
            "HTTP": f"http://{direccion}:{puerto}/salud",
            "Interval": "5s",
            "Timeout": "2s",
            # Si una instancia está caída más de un minuto, Consul la borra de la lista
            "DeregisterCriticalServiceAfter": "1m",
        },
    }


class Registro:
    """Lo que devuelve mantener_registro. Al apagar el servicio se llama a parar()."""

    def __init__(self, hilo, detener):
        self._hilo, self._detener = hilo, detener

    def parar(self):
        # Esperamos a que el hilo borre la instancia de Consul antes de que el proceso termine
        self._detener.set()
        self._hilo.join(timeout=5)


def mantener_registro(nombre):
    """Anota esta instancia en Consul y la mantiene anotada mientras el servicio está vivo.

    Corre en un hilo aparte: si Consul todavía no arrancó (o se reinicia y pierde
    la lista), lo vuelve a intentar cada pocos segundos. Cuando el servicio se
    apaga bien (por ejemplo con docker stop), registro.parar() lo borra de Consul.
    Si el servicio se cae de golpe no llega a borrarse: Consul lo marca como caído
    porque deja de contestar /salud.
    """
    datos = _datos_registro(nombre, mi_direccion(), int(os.environ.get("PUERTO", "8000")))
    detener = threading.Event()

    def hilo():
        anotado = False
        while not detener.is_set():
            try:
                existe = httpx.get(f"{CONSUL_URL}/v1/agent/service/{datos['ID']}", timeout=3)
                if existe.status_code == 404:
                    httpx.put(f"{CONSUL_URL}/v1/agent/service/register", json=datos, timeout=3).raise_for_status()
                    print(f"Anotado en Consul como {datos['ID']}", flush=True)
                anotado = True
            except httpx.HTTPError:
                if anotado:
                    print("Consul no contesta, vuelvo a probar en unos segundos", flush=True)
                anotado = False
            detener.wait(10 if anotado else 3)
        try:
            httpx.put(f"{CONSUL_URL}/v1/agent/service/deregister/{datos['ID']}", timeout=3)
            print(f"Borrado de Consul: {datos['ID']}", flush=True)
        except httpx.HTTPError:
            pass

    hilo_registro = threading.Thread(target=hilo, daemon=True)
    hilo_registro.start()
    return Registro(hilo_registro, detener)


def buscar(nombre):
    """Las direcciones (http://ip:puerto) de las instancias sanas de un servicio, mezcladas.

    Se mezclan para repartir los pedidos entre las instancias. Si Consul no
    contesta, devuelve la última lista que conocíamos.
    """
    try:
        respuesta = httpx.get(f"{CONSUL_URL}/v1/health/service/{nombre}", params={"passing": "true"}, timeout=2)
        respuesta.raise_for_status()
        _ultimas[nombre] = [
            f"http://{item['Service']['Address']}:{item['Service']['Port']}" for item in respuesta.json()
        ]
    except (httpx.HTTPError, ValueError, KeyError):
        print(f"Consul no contesta, uso la última lista conocida de {nombre}", flush=True)
    direcciones = list(_ultimas.get(nombre, []))
    random.shuffle(direcciones)
    return direcciones
