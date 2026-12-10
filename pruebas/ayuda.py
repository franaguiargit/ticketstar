"""Direcciones y funciones que comparten las pruebas."""
import os
import pathlib
import ssl
import time

# Desde la Entrega 5 todo va por HTTPS. El gateway atiende en el 443 (en el entorno
# sin Docker, en el 8443) y el 80 solo redirige.
PUERTO = os.environ.get("PUERTO_GATEWAY", "443")
_sufijo = "" if PUERTO == "443" else f":{PUERTO}"
PUERTO_HTTP = os.environ.get("PUERTO_GATEWAY_HTTP", "80" if PUERTO == "443" else "8080")
SUFIJO = _sufijo
# En el entorno sin Docker algunas pruebas miran adentro (la base, los procesos)
LOCAL_ENTORNO = os.environ.get("TICKETSTAR_ENTORNO") == "local"

# La CA de desarrollo con la que verificamos los certificados (seguridad/certificados.py)
CA = os.environ.get("TICKETSTAR_CA",
                    str(pathlib.Path(__file__).resolve().parents[1] / "seguridad" / "certs" / "ca.crt"))

# Lo que abre el navegador
URL_TEATRO = f"https://teatro-avenida.ticketstar.localhost{_sufijo}"
SITIO_TEATRO = os.environ.get("SITIO_TEATRO", "https://localhost:3001")
SITIO_CLUB = os.environ.get("SITIO_CLUB", "https://localhost:3002")
CASILLA = os.environ.get("CASILLA_MAIL", "http://localhost:8025")
CONSULES = os.environ.get("CONSUL_URL", "https://127.0.0.1:8501").split(",")
CONSUL = CONSULES[0]
GATEWAY = f"https://127.0.0.1{_sufijo}"


def contexto_tls():
    """Para urllib y ssl: confía solo en nuestra CA y verifica el nombre."""
    return ssl.create_default_context(cafile=CA)

# Las claves de la API de los clientes de prueba (Entrega 5). Son las mismas que reciben sus sitios.
CLAVES = {
    "teatro-avenida": os.environ.get("CLAVE_API_TEATRO", "tsk_teatro_demo_9f2c4e1ab7d84c3e"),
    "club-atletico": os.environ.get("CLAVE_API_CLUB", "tsk_club_demo_51be07c3a9e24f6d"),
}

# Usuarios del panel de la demo: (usuario, contraseña)
USUARIOS = {
    ("teatro-avenida", "admin"): ("lucia", "Admin-Teatro-2026"),
    ("teatro-avenida", "puerta"): ("jorge", "Puerta-Teatro-2026"),
    ("club-atletico", "admin"): ("marta", "Admin-Club-2026"),
    ("club-atletico", "puerta"): ("pedro", "Puerta-Club-2026"),
}

# Si órdenes se levantó con una reserva corta (SEGUNDOS_RESERVA=3), se prueba el vencimiento
SEGUNDOS_RESERVA = int(os.environ.get("SEGUNDOS_RESERVA", "600"))


class Cliente:
    """Llama a la API de un cliente por el gateway, como lo haría su sistema.

    Los pedidos van a la dirección del gateway con el subdominio en el Host. Es lo
    mismo que entrar por <cliente>.ticketstar.localhost, pero no depende de que
    la máquina resuelva ese nombre fuera del navegador.
    """

    def __init__(self, api, nombre, clave=None):
        self.api = api
        self.nombre = nombre
        self.host = f"{nombre}.ticketstar.localhost{_sufijo}"
        self.url = f"https://{self.host}"
        # Desde la Entrega 5 cada pedido lleva la clave de la API del cliente
        self.clave = clave or CLAVES.get(nombre, "")

    def pedir(self, metodo, ruta, datos=None, headers=None):
        return self.api.fetch(GATEWAY + ruta, method=metodo, data=datos,
                              headers={"Host": self.host, "Authorization": f"Bearer {self.clave}",
                                       **(headers or {})})

    def get(self, ruta, **kw):
        return self.pedir("GET", ruta, **kw)

    def post(self, ruta, datos=None, **kw):
        return self.pedir("POST", ruta, datos, **kw)

    def delete(self, ruta):
        return self.pedir("DELETE", ruta)

    # ---- atajos para armar los casos
    def abrir_sesion(self, usuario="prueba", evento_id=None, email=None):
        respuesta = self.post("/v1/sesiones", {"usuario_externo": usuario, "evento_id": evento_id, "email": email})
        assert respuesta.status == 201, respuesta.text()
        return respuesta.json()

    def una_funcion(self):
        """La primera función del cliente que tiene butacas para vender."""
        for evento in self.get("/v1/eventos").json()["eventos"]:
            for funcion in evento["funciones"]:
                if self.butacas(funcion["id"]):
                    return funcion["id"]
        raise AssertionError(f"{self.nombre} no tiene funciones con butacas")

    def butacas(self, funcion_id):
        respuesta = self.get(f"/v1/funciones/{funcion_id}/butacas")
        assert respuesta.status == 200, respuesta.text()
        return {butaca["codigo"]: butaca["estado"] for butaca in respuesta.json()["butacas"]}

    def libres(self, funcion_id, cuantas):
        libres = [codigo for codigo, estado in self.butacas(funcion_id).items() if estado == "libre"]
        assert len(libres) >= cuantas, "No quedan butacas libres para la prueba"
        # Del final de la sala, para no chocar con las que eligen las pruebas de navegador
        return libres[-cuantas:]

    def reservar(self, sesion, funcion_id, butacas):
        return self.post("/v1/reservas", {"sesion_id": sesion["id"], "funcion_id": funcion_id, "butacas": butacas})


def esperar_mail(api, texto, segundos=15):
    """El mail sale por la cola, así que no llega al instante: lo esperamos un rato."""
    limite = time.time() + segundos
    while time.time() < limite:
        for mail in api.get(CASILLA + "/api/v1/messages").json()["messages"]:
            if texto in mail["Subject"]:
                return mail
        time.sleep(0.5)
    raise AssertionError(f"No llegó ningún mail con '{texto}' en {segundos} segundos")


# --------------------------------------------------------------------------- Entrega 5
def comprar(cliente, cuantas=1, usuario="prueba-compra", email=None):
    """Compra por la API (forma B) y devuelve la orden con sus entradas."""
    funcion = cliente.una_funcion()
    sesion = cliente.abrir_sesion(usuario, email=email)
    reserva = cliente.reservar(sesion, funcion, cliente.libres(funcion, cuantas))
    assert reserva.status == 201, reserva.text()
    orden = cliente.post(f"/v1/reservas/{reserva.json()['id']}/confirmar")
    assert orden.status == 200, orden.text()
    return orden.json()


def ingresar_panel(pagina, cliente, rol=None, usuario=None, clave=None):
    """Entra al panel de un cliente desde el navegador (con un usuario de la demo o el que se pase)."""
    if rol:
        usuario, clave = USUARIOS[(cliente, rol)]
    pagina.goto(f"https://{cliente}.ticketstar.localhost{_sufijo}/panel/ingresar")
    pagina.fill("#usuario", usuario)
    pagina.fill("#clave", clave)
    pagina.click("#entrar")


class Panel:
    """El panel por HTTP, sin navegador (para lo que hace falta hacer muchas veces o en paralelo)."""

    def __init__(self, cliente, rol=None, usuario=None, clave=None, origen_local=None):
        import httpx

        transporte = httpx.HTTPTransport(verify=contexto_tls(), local_address=origen_local)
        self.http = httpx.Client(base_url=GATEWAY, transport=transporte, timeout=10, follow_redirects=False,
                                 headers={"Host": f"{cliente}.ticketstar.localhost{_sufijo}"})
        if rol:
            usuario, clave = USUARIOS[(cliente, rol)]
        if usuario:
            self.respuesta_login = self.ingresar(usuario, clave)

    def ingresar(self, usuario, clave):
        return self.http.post("/panel/ingresar", data={"usuario": usuario, "clave": clave})

    def validar(self, codigo, puerta="Puerta 1"):
        respuesta = self.http.post("/panel/puerta/validar", json={"codigo": codigo, "puerta": puerta})
        assert respuesta.status_code == 200, respuesta.text
        return respuesta.json()


# --------------------------------------------------------------------------- pruebas de fallas
REPO = pathlib.Path(__file__).resolve().parent.parent
ENTORNO_LOCAL = REPO.parent / "_herramientas" / "entorno-local" / "entorno.py"


def controlar(accion, *piezas):
    """Tira (matar: de golpe, como si se cortara la luz) o vuelve a prender piezas del sistema.
    Los nombres son los de docker-compose. Con Docker usa docker compose kill/start; en el
    entorno sin Docker, entorno.py."""
    import subprocess
    import sys

    if LOCAL_ENTORNO:
        comando = [sys.executable, str(ENTORNO_LOCAL), accion, ",".join(piezas)]
    else:
        comando = ["docker", "compose", {"matar": "kill", "arrancar": "start"}[accion], *piezas]
    subprocess.run(comando, cwd=REPO, check=True, capture_output=True)


def consul_get(ruta):
    """GET a la API de Consul, probando los servidores hasta que uno conteste."""
    import httpx

    for url in CONSULES:
        try:
            respuesta = httpx.get(url + ruta, verify=contexto_tls(), timeout=3)
            if respuesta.status_code < 500:
                return respuesta
        except httpx.HTTPError:
            pass
    raise AssertionError("ningún servidor de Consul contesta")


def esperar(condicion, segundos, que):
    """Repite condicion() hasta que dé algo verdadero; devuelve (resultado, segundos que tardó)."""
    inicio = time.time()
    while True:
        try:
            resultado = condicion()
            if resultado:
                return resultado, time.time() - inicio
        except Exception:  # noqa: BLE001 - mientras se recupera, cualquier error es "todavía no"
            pass
        assert time.time() - inicio < segundos, f"pasaron {segundos} segundos y todavía no: {que}"
        time.sleep(1)
