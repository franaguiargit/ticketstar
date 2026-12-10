"""Descubrimiento de servicios con Consul (Entrega 4, con TLS y varios servidores desde la 5).

Ningún servicio tiene anotada la dirección de otro. Cada instancia, cuando
arranca, se anota en Consul con su dirección y una URL de salud (/salud).
Consul consulta esa URL cada 5 segundos (por HTTPS, verificando el certificado):
si una instancia no contesta, la marca como caída y deja de darla.

Para encontrar a otro servicio se le pregunta a Consul quiénes están sanos:
- el gateway lo hace por DNS (eventos.service.consul)
- los servicios lo hacen por la API HTTPS de Consul, con buscar() o llamar()

CONSUL_URL puede tener varios servidores separados por comas (Entrega 5: Consul
con réplicas). Si el servidor donde estamos anotados se cae, nos anotamos en otro.
"""
import os
import random
import socket
import threading
from urllib.parse import urlsplit

import httpx

from . import tls

CONSUL_URLS = [u.strip() for u in os.environ.get("CONSUL_URL", "https://consul:8501").split(",") if u.strip()]

# La última lista que nos dio Consul de cada servicio. Si Consul se cae, seguimos
# usando esta en vez de quedarnos sin saber a quién llamar.
_ultimas = {}


class ServicioNoDisponible(Exception):
    """Ninguna instancia del servicio contestó (o Consul no conoce ninguna sana)."""


def _http(**kw):
    return httpx.Client(verify=tls.contexto(), timeout=kw.pop("timeout", 3), **kw)


def mi_direccion(consul_url):
    """La IP con la que nos ven los demás. En Docker es la del contenedor en la red interna.

    Algunos contenedores están en dos redes (pagos y notificaciones también están en la
    pública) y ahí el nombre del contenedor puede dar la IP de cualquiera de las dos: si
    nos anotamos con la pública, Consul no nos llega y nos marca caídos. Por eso usamos
    la IP de la placa por la que salimos hacia Consul, que siempre es la interna. El
    socket UDP no manda nada: connect() solo elige la ruta. Si Consul todavía no se
    puede resolver tira OSError, y mantener_registro() lo vuelve a intentar.
    """
    if os.environ.get("DIRECCION"):
        return os.environ["DIRECCION"]
    destino = urlsplit(consul_url)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect((destino.hostname, destino.port or 8501))
        return s.getsockname()[0]


def _datos_registro(nombre, direccion, puerto):
    return {
        "ID": f"{nombre}-{direccion}-{puerto}",
        "Name": nombre,
        "Address": direccion,
        "Port": puerto,
        "Check": {
            "HTTP": f"https://{direccion}:{puerto}/salud",
            # Consul verifica el certificado del servicio con nuestra CA y este nombre
            "TLSServerName": f"{nombre}.service.consul",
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

    Corre en un hilo aparte: si Consul todavía no arrancó, se reinicia y pierde la
    lista, o se cae el servidor donde estábamos anotados, lo vuelve a intentar
    (con el siguiente servidor de la lista) cada pocos segundos. Cuando el servicio
    se apaga bien (docker stop), registro.parar() lo borra de Consul. Si se cae de
    golpe no llega a borrarse: Consul lo marca como caído porque deja de contestar /salud.
    """
    puerto = int(os.environ.get("PUERTO", "8000"))
    detener = threading.Event()
    # Cada instancia arranca por un servidor distinto, así no quedan todas en el mismo
    orden = list(CONSUL_URLS)
    random.shuffle(orden)

    def hilo():
        anotado, actual, datos = False, 0, None
        with _http() as http:
            while not detener.is_set():
                url = orden[actual % len(orden)]
                try:
                    if datos is None:
                        datos = _datos_registro(nombre, mi_direccion(url), puerto)
                    existe = http.get(f"{url}/v1/agent/service/{datos['ID']}")
                    if existe.status_code == 404:
                        http.put(f"{url}/v1/agent/service/register", json=datos).raise_for_status()
                        print(f"Anotado en Consul ({url}) como {datos['ID']}", flush=True)
                    anotado = True
                    # Si antes estuvimos anotados en otro servidor que se cayó y volvió, ese
                    # registro viejo sigue ahí (Consul lo recuerda): lo borramos
                    for otro in orden:
                        if otro != url:
                            try:
                                http.put(f"{otro}/v1/agent/service/deregister/{datos['ID']}", timeout=2)
                            except httpx.HTTPError:
                                pass
                except (httpx.HTTPError, OSError):
                    if anotado:
                        print(f"Consul ({url}) no contesta, pruebo con otro en unos segundos", flush=True)
                    anotado = False
                    actual += 1
                detener.wait(5 if anotado else 2)
            if datos is None:
                return
            try:
                http.put(f"{orden[actual % len(orden)]}/v1/agent/service/deregister/{datos['ID']}")
                print(f"Borrado de Consul: {datos['ID']}", flush=True)
            except httpx.HTTPError:
                pass

    hilo_registro = threading.Thread(target=hilo, daemon=True)
    hilo_registro.start()
    return Registro(hilo_registro, detener)


def buscar(nombre):
    """Las direcciones (https://ip:puerto) de las instancias sanas de un servicio, mezcladas.

    Se mezclan para repartir los pedidos entre las instancias. Si ningún servidor
    de Consul contesta, devuelve la última lista que conocíamos.
    """
    servidores = list(CONSUL_URLS)
    random.shuffle(servidores)
    with _http(timeout=2) as http:
        for url in servidores:
            try:
                respuesta = http.get(f"{url}/v1/health/service/{nombre}", params={"passing": "true"})
                respuesta.raise_for_status()
                _ultimas[nombre] = [
                    f"https://{item['Service']['Address']}:{item['Service']['Port']}" for item in respuesta.json()
                ]
                break
            except (httpx.HTTPError, ValueError, KeyError):
                continue
        else:
            print(f"Consul no contesta, uso la última lista conocida de {nombre}", flush=True)
    direcciones = list(_ultimas.get(nombre, []))
    random.shuffle(direcciones)
    return direcciones


def llamar(nombre, metodo, ruta, *, reintentar_en=(), **kw):
    """Llama a una instancia sana de otro servicio por HTTPS y devuelve la respuesta.

    Si una instancia no contesta (o contesta alguno de los códigos de reintentar_en),
    prueba con la siguiente. Se conecta a la IP que dio Consul pero verifica el
    certificado contra el nombre <servicio>.service.consul.
    """
    instancias = buscar(nombre)
    if not instancias:
        raise ServicioNoDisponible(f"Consul no tiene ninguna instancia sana de {nombre}")
    ultimo_error = None
    with _http(timeout=kw.pop("timeout", 3)) as http:
        for direccion in instancias:
            try:
                respuesta = http.request(metodo, direccion + ruta,
                                         extensions={"sni_hostname": f"{nombre}.service.consul"}, **kw)
            except httpx.HTTPError as error:
                # Puede que se haya caído hace un segundo y Consul todavía no se enteró
                ultimo_error = error
                continue
            if respuesta.status_code in reintentar_en:
                ultimo_error = f"{direccion} respondió {respuesta.status_code}"
                continue
            return respuesta
    raise ServicioNoDisponible(f"ninguna instancia de {nombre} contestó ({ultimo_error})")
