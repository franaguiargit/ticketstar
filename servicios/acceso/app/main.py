"""Servicio de acceso de TicketStar (Entrega 5).

Se encarga de quién puede hacer qué:

- Autoriza cada pedido a la API. El gateway, antes de pasar un pedido a /v1/...,
  le pregunta acá (/interno/autorizar) si la credencial vale y es de ese cliente.
  Hay dos credenciales: la clave de la API del sistema del cliente, y el token del
  checkout (forma A), que solo sirve para la compra de su sesión.
- Firma el token del checkout cuando órdenes arma la página.
- El panel del personal del cliente (/panel): login con usuario y contraseña, y
  permisos por rol. Los administradores ven ventas y manejan usuarios y claves;
  la gente de la puerta solo valida entradas.
- Valida las entradas en la puerta (entradas.py): firma, que sean de ese cliente,
  que no estén anuladas y que no hayan pasado antes.
"""
import os
import re
import socket
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import psycopg
from fastapi import FastAPI, Header, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel

from comun import consul
from comun.salud import EstadoBase

from . import claves, datos_demo, entradas, panel
from .base import anotar, conectar, crear_tablas, esperar_base

INSTANCIA = os.environ.get("INSTANCIA") or socket.gethostname()
COOKIE = "ts_panel"
DURACION_PANEL = timedelta(hours=8)
MAX_INTENTOS = 5
BLOQUEO = timedelta(minutes=5)
PUERTAS = ["Puerta 1", "Puerta 2", "Puerta 3"]

# Lo único que puede hacer el token del checkout. Que la reserva u orden sea de SU
# sesión lo revisa órdenes (le pasamos la sesión en X-Credencial).
UUID = r"[0-9a-fA-F-]{36}"
RUTAS_CHECKOUT = [
    ("GET", re.compile(r"^/v1/eventos(/\d+)?$")),
    ("GET", re.compile(r"^/v1/funciones/\d+/butacas$")),
    ("GET", re.compile(rf"^/v1/sesiones/{UUID}$")),
    ("POST", re.compile(r"^/v1/reservas$")),
    ("GET", re.compile(rf"^/v1/reservas/{UUID}$")),
    ("DELETE", re.compile(rf"^/v1/reservas/{UUID}$")),
    ("POST", re.compile(rf"^/v1/reservas/{UUID}/confirmar$")),
    ("POST", re.compile(r"^/v1/pagos$")),
    ("GET", re.compile(rf"^/v1/pagos/{UUID}$")),
    ("GET", re.compile(rf"^/v1/ordenes/{UUID}$")),
    ("GET", re.compile(rf"^/v1/sesiones/{UUID}/turno$")),
    ("POST", re.compile(rf"^/v1/sesiones/{UUID}/turno$")),
]

# Las claves de la API se consultan en cada pedido: guardamos el resultado unos
# segundos para no ir a la base cada vez. Una clave revocada deja de andar en 10 s.
CACHE_SEGUNDOS = 10
_cache_claves = {}



estado_base = EstadoBase()  # lo que contesta /salud sobre la base


@asynccontextmanager
async def lifespan(app):
    estado_base.arrancar(conectar)
    esperar_base()
    crear_tablas()
    datos_demo.cargar()
    registro = consul.mantener_registro("acceso")
    yield
    registro.parar()


app = FastAPI(title="TicketStar - acceso", version="0.5.0", lifespan=lifespan)


@app.middleware("http")
async def marcar_instancia(request, call_next):
    respuesta = await call_next(request)
    respuesta.headers["X-Instancia"] = INSTANCIA
    return respuesta


@app.exception_handler(psycopg.OperationalError)
async def base_caida(request, exc):
    return JSONResponse(status_code=503, content={"detail": "La base de datos no está disponible en este momento"})


@app.get("/salud")
async def salud():
    # async y sin consultar la base acá: ver comun/salud.py (Entrega 6)
    base = estado_base.estado
    return {"servicio": "acceso", "estado": "ok", "base": base, "instancia": INSTANCIA}


# --------------------------------------------------------------------------- autorización (gateway)
def negar(codigo, motivo):
    # El motivo va en un código corto: el gateway lo traduce al mensaje en castellano
    return Response(status_code=codigo, headers={"X-Motivo": motivo})


def buscar_clave(clave):
    h = claves.hash_clave(clave)
    guardada = _cache_claves.get(h)
    if guardada and guardada[1] > time.monotonic():
        return guardada[0]
    with conectar() as conn:
        fila = conn.execute("SELECT cliente, revocada IS NOT NULL AS revocada FROM claves WHERE hash = %s",
                            (h,)).fetchone()
    _cache_claves[h] = (fila, time.monotonic() + CACHE_SEGUNDOS)
    return fila


# La subconsulta del gateway llega como GET; el método del pedido original viene en X-Metodo.
# Los otros métodos se aceptan por las dudas, pero no son parte del contrato.
@app.get("/interno/autorizar", status_code=204)
@app.api_route("/interno/autorizar", methods=["POST", "PUT", "DELETE", "PATCH", "HEAD"], status_code=204,
               include_in_schema=False)
def autorizar(x_metodo: str = Header(), x_ruta: str = Header(), x_cliente: str = Header(default=""),
              authorization: str = Header(default="")):
    if not authorization.startswith("Bearer "):
        return negar(401, "falta-credencial")
    valor = authorization[7:].strip()

    if valor.startswith("tsk_"):
        fila = buscar_clave(valor)
        if fila is None or fila["revocada"]:
            return negar(401, "clave-invalida")
        if fila["cliente"] != x_cliente:
            return negar(403, "otro-cliente")
        return Response(status_code=204, headers={"X-Credencial": "sistema"})

    datos = claves.leer(valor, "checkout")
    if datos is None:
        return negar(401, "token-invalido")
    if datos.get("cli") != x_cliente:
        return negar(403, "otro-cliente")
    ruta = x_ruta.split("?")[0]
    if not any(metodo == x_metodo and patron.match(ruta) for metodo, patron in RUTAS_CHECKOUT):
        return negar(403, "no-permitido")
    return Response(status_code=204, headers={"X-Credencial": f"checkout:{datos['ses']}"})


class PedidoToken(BaseModel):
    cliente: str
    sesion_id: uuid.UUID
    vence: datetime


@app.post("/interno/tokens/checkout")
def token_checkout(pedido: PedidoToken):
    """Lo pide órdenes al armar la página del checkout. Vale lo mismo que la sesión de compra."""
    segundos = max(60, (pedido.vence - datetime.now(timezone.utc)).total_seconds())
    return {"token": claves.firmar("checkout", {"cli": pedido.cliente, "ses": str(pedido.sesion_id)}, segundos)}


# --------------------------------------------------------------------------- panel: sesión y permisos
class IrAlLogin(Exception):
    pass


class SinPermiso(Exception):
    def __init__(self, usuario):
        self.usuario = usuario


def nombre_cliente(cliente):
    with conectar() as conn:
        fila = conn.execute("SELECT nombre FROM clientes WHERE id = %s", (cliente,)).fetchone()
    return fila["nombre"] if fila else cliente


@app.exception_handler(IrAlLogin)
async def ir_al_login(request, exc):
    return RedirectResponse("/panel/ingresar", status_code=303)


@app.exception_handler(SinPermiso)
async def sin_permiso(request, exc):
    cliente = request.headers.get("x-cliente", "")
    return HTMLResponse(panel.prohibido(exc.usuario, nombre_cliente(cliente)), status_code=403)


def usuario_actual(request):
    """El usuario del panel según la cookie, o None. Se vuelve a leer de la base en cada pedido:
    si un administrador lo desactiva, deja de poder entrar en ese momento."""
    cliente = request.headers.get("x-cliente", "")
    datos = claves.leer(request.cookies.get(COOKIE, ""), "panel")
    if not datos or datos.get("cli") != cliente:
        return None
    with conectar() as conn:
        return conn.execute("SELECT id, cliente, usuario, nombre, rol FROM usuarios "
                            "WHERE id = %s AND cliente = %s AND activo", (datos["uid"], cliente)).fetchone()


def exigir(request, *roles):
    usuario = usuario_actual(request)
    if usuario is None:
        raise IrAlLogin()
    if roles and usuario["rol"] not in roles:
        anotar(usuario["cliente"], usuario["usuario"], "sin permiso", request.url.path)
        raise SinPermiso(usuario)
    return usuario


async def formulario(request):
    """Lee un formulario HTML. Y si viene de otro sitio (Origin distinto), lo rechaza."""
    origen = request.headers.get("origin")
    host = request.headers.get("host", "").split(":")[0]
    if origen and urlsplit(origen).hostname != host:
        raise SinPermiso(usuario_actual(request) or {"nombre": "-", "rol": "-"})
    return {k: v[0] for k, v in parse_qs((await request.body()).decode()).items()}


def html(contenido, codigo=200):
    return HTMLResponse(contenido, status_code=codigo)


# --------------------------------------------------------------------------- panel: entrar y salir
@app.get("/panel/", include_in_schema=False)
@app.get("/panel", include_in_schema=False)
def panel_inicio(request: Request):
    usuario = exigir(request)
    return RedirectResponse("/panel/ventas" if usuario["rol"] == "admin" else "/panel/puerta", status_code=303)


@app.get("/panel/ingresar", include_in_schema=False)
def ver_ingresar(request: Request):
    return html(panel.ingresar(nombre_cliente(request.headers.get("x-cliente", ""))))


@app.post("/panel/ingresar", include_in_schema=False)
async def ingresar(request: Request):
    cliente = request.headers.get("x-cliente", "")
    datos = await formulario(request)
    usuario, contrasena = datos.get("usuario", "").strip(), datos.get("clave", "")
    nombre = nombre_cliente(cliente)
    with conectar() as conn:
        fila = conn.execute("SELECT id, clave_hash, rol, activo, intentos_fallidos, bloqueado_hasta "
                            "FROM usuarios WHERE cliente = %s AND usuario = %s", (cliente, usuario)).fetchone()
        ahora = datetime.now(timezone.utc)
        if fila and fila["bloqueado_hasta"] and fila["bloqueado_hasta"] > ahora:
            anotar(cliente, usuario, "login bloqueado")
            return html(panel.ingresar(nombre, "El usuario está bloqueado por demasiados intentos. "
                                               "Probá de nuevo en unos minutos.", usuario), 429)
        bien = claves.verificar_contrasena(contrasena, fila["clave_hash"] if fila else None)
        if not bien or not fila["activo"]:
            if fila:
                intentos = fila["intentos_fallidos"] + 1
                bloqueo = ahora + BLOQUEO if intentos >= MAX_INTENTOS else None
                conn.execute("UPDATE usuarios SET intentos_fallidos = %s, bloqueado_hasta = %s WHERE id = %s",
                             (0 if bloqueo else intentos, bloqueo, fila["id"]))
            anotar(cliente, usuario, "login fallido")
            # El mismo mensaje exista o no el usuario: así no se puede averiguar qué usuarios hay
            return html(panel.ingresar(nombre, "Usuario o contraseña incorrectos.", usuario), 401)
        conn.execute("UPDATE usuarios SET intentos_fallidos = 0, bloqueado_hasta = NULL WHERE id = %s", (fila["id"],))
    anotar(cliente, usuario, "login")
    token = claves.firmar("panel", {"uid": fila["id"], "cli": cliente, "rol": fila["rol"]},
                          DURACION_PANEL.total_seconds())
    respuesta = RedirectResponse("/panel/", status_code=303)
    # HttpOnly: un script de la página no la puede leer. Secure: solo viaja por HTTPS.
    # SameSite=Strict: el navegador no la manda si el pedido viene de otro sitio (frena CSRF).
    respuesta.set_cookie(COOKIE, token, max_age=int(DURACION_PANEL.total_seconds()), path="/panel",
                         httponly=True, secure=True, samesite="strict")
    return respuesta


@app.post("/panel/salir", include_in_schema=False)
def salir():
    respuesta = RedirectResponse("/panel/ingresar", status_code=303)
    respuesta.delete_cookie(COOKIE, path="/panel", secure=True, httponly=True, samesite="strict")
    return respuesta


# --------------------------------------------------------------------------- panel: la puerta
def validar_entrada(usuario, codigo, puerta):
    """Valida una entrada en la puerta. Devuelve estado (valida, usada o invalida) y el mensaje."""
    if puerta not in PUERTAS:
        puerta = PUERTAS[0]
    entrada = entradas.leer_entrada(codigo)
    if entrada is None:
        anotar(usuario["cliente"], usuario["usuario"], "entrada inválida", puerta)
        return {"estado": "invalida", "mensaje": "Entrada NO válida: no la emitió TicketStar o fue modificada."}
    if entrada["cliente"] != usuario["cliente"]:
        anotar(usuario["cliente"], usuario["usuario"], "entrada de otro cliente", entrada["entrada_id"])
        return {"estado": "invalida", "mensaje": "Entrada NO válida para este lugar: es de otro organizador."}

    # ¿Sigue vigente? (si la compra se devolvió, la entrada queda anulada). Si órdenes no
    # contesta, la puerta no se frena: se valida solo con la firma y queda el aviso.
    aviso = None
    try:
        estado = consul.llamar("ordenes", "GET", f"/interno/entradas/{entrada['entrada_id']}",
                               headers={"X-Cliente": usuario["cliente"]}, reintentar_en=(503,))
        if estado.status_code == 404 or (estado.status_code == 200 and estado.json()["estado"] != "valida"):
            anotar(usuario["cliente"], usuario["usuario"], "entrada anulada", entrada["entrada_id"])
            return {"estado": "invalida", "entrada": entrada,
                    "mensaje": "Entrada NO válida: está anulada (la compra se devolvió)."}
    except consul.ServicioNoDisponible:
        aviso = "Órdenes no contestó: se validó solo con la firma del QR."

    with conectar() as conn:
        # La clave primaria hace que, si dos puertas leen la misma entrada a la vez, entre una sola
        nuevo = conn.execute(
            "INSERT INTO ingresos (entrada_id, cliente, funcion_id, butaca, puerta, usuario) "
            "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (entrada_id) DO NOTHING RETURNING momento",
            (entrada["entrada_id"], usuario["cliente"], entrada["funcion_id"], entrada["butaca"], puerta,
             usuario["usuario"])).fetchone()
        if nuevo is None:
            previo = conn.execute(
                "SELECT puerta, to_char(momento AT TIME ZONE 'America/Argentina/Buenos_Aires', 'HH24:MI:SS') AS hora "
                "FROM ingresos WHERE entrada_id = %s", (entrada["entrada_id"],)).fetchone()
            anotar(usuario["cliente"], usuario["usuario"], "entrada repetida", entrada["entrada_id"])
            return {"estado": "usada", "entrada": entrada, "previo": previo,
                    "mensaje": f"Entrada YA USADA: entró a las {previo['hora']} por {previo['puerta']}."}
    anotar(usuario["cliente"], usuario["usuario"], "ingreso", f"{entrada['entrada_id']} {puerta}")
    return {"estado": "valida", "entrada": entrada, "aviso": aviso, "mensaje": "Puede pasar."}


@app.get("/panel/puerta", include_in_schema=False)
def ver_puerta(request: Request, puerta: str = PUERTAS[0]):
    usuario = exigir(request, "admin", "puerta")
    return html(panel.puerta(usuario, nombre_cliente(usuario["cliente"]), PUERTAS, puerta))


@app.post("/panel/puerta", include_in_schema=False)
async def puerta(request: Request):
    usuario = exigir(request, "admin", "puerta")
    datos = await formulario(request)
    resultado = validar_entrada(usuario, datos.get("codigo", ""), datos.get("puerta", PUERTAS[0]))
    return html(panel.puerta(usuario, nombre_cliente(usuario["cliente"]), PUERTAS,
                             datos.get("puerta", PUERTAS[0]), resultado))


class Lectura(BaseModel):
    codigo: str
    puerta: str = PUERTAS[0]


@app.post("/panel/puerta/validar", include_in_schema=False)
async def puerta_json(request: Request, lectura: Lectura):
    """Lo mismo que el formulario, en JSON (para un lector de QR o una app de la puerta)."""
    usuario = exigir(request, "admin", "puerta")
    await formulario(request)  # solo para revisar el Origin
    return validar_entrada(usuario, lectura.codigo, lectura.puerta)


# --------------------------------------------------------------------------- panel: administración
@app.get("/panel/ventas", include_in_schema=False)
def ver_ventas(request: Request):
    usuario = exigir(request, "admin")
    nombre = nombre_cliente(usuario["cliente"])
    try:
        respuesta = consul.llamar("ordenes", "GET", "/interno/ventas", params={"cliente": usuario["cliente"]},
                                  headers={"X-Cliente": usuario["cliente"]})
        datos = respuesta.json()
    except (consul.ServicioNoDisponible, ValueError):
        return html(panel.ventas(usuario, nombre, None, {}, error="No pudimos consultar las ventas en este momento."))
    facturacion = None
    try:
        respuesta = consul.llamar("facturacion", "GET", f"/interno/facturacion/{usuario['cliente']}",
                                  reintentar_en=(503,))
        if respuesta.status_code == 200:
            facturacion = respuesta.json()
    except consul.ServicioNoDisponible:
        pass  # si facturación está caído, el panel lo dice y muestra el resto igual
    with conectar() as conn:
        ingresos = {f["funcion_id"]: f["cuantos"] for f in conn.execute(
            "SELECT funcion_id, count(*) AS cuantos FROM ingresos WHERE cliente = %s GROUP BY funcion_id",
            (usuario["cliente"],))}
    return html(panel.ventas(usuario, nombre, datos, ingresos, facturacion))


@app.post("/panel/funciones/{funcion_id}/fila", include_in_schema=False)
async def cambiar_fila(request: Request, funcion_id: int):
    """Entrega 6: el admin prende o apaga la fila de espera de una función (la lleva órdenes)."""
    usuario = exigir(request, "admin")
    datos = await formulario(request)
    activa = datos.get("accion") == "prender"
    try:
        tanda = max(0, min(500, int(datos.get("tanda") or 0)))
    except ValueError:
        tanda = 0
    try:
        respuesta = consul.llamar("ordenes", "POST", f"/interno/funciones/{funcion_id}/fila",
                                  json={"activa": activa, "tanda": tanda}, headers={"X-Cliente": usuario["cliente"]})
    except consul.ServicioNoDisponible:
        return html(panel.ventas(usuario, nombre_cliente(usuario["cliente"]), None, {},
                                 error="No pudimos cambiar la fila de espera en este momento."))
    if respuesta.status_code == 200:
        anotar(usuario["cliente"], usuario["usuario"], "fila de espera " + ("prendida" if activa else "apagada"),
               str(funcion_id))
    return RedirectResponse("/panel/ventas", status_code=303)


def lista_usuarios(cliente):
    with conectar() as conn:
        return conn.execute("SELECT id, usuario, nombre, rol, activo FROM usuarios WHERE cliente = %s ORDER BY id",
                            (cliente,)).fetchall()


@app.get("/panel/usuarios", include_in_schema=False)
def ver_usuarios(request: Request):
    usuario = exigir(request, "admin")
    return html(panel.usuarios(usuario, nombre_cliente(usuario["cliente"]), lista_usuarios(usuario["cliente"])))


@app.post("/panel/usuarios", include_in_schema=False)
async def crear_usuario(request: Request):
    usuario = exigir(request, "admin")
    datos = await formulario(request)
    nombre_cli = nombre_cliente(usuario["cliente"])
    nuevo, nombre, rol, clave = (datos.get("usuario", "").strip().lower(), datos.get("nombre", "").strip(),
                                 datos.get("rol", ""), datos.get("clave", ""))
    error = None
    if not re.fullmatch(r"[a-z0-9._-]{3,30}", nuevo):
        error = "El usuario tiene que tener entre 3 y 30 letras, números, puntos o guiones."
    elif rol not in ("admin", "puerta"):
        error = "El rol no es válido."
    elif len(clave) < 10:
        error = "La contraseña tiene que tener 10 caracteres o más."
    elif not nombre:
        error = "Falta el nombre."
    if error is None:
        with conectar() as conn:
            creado = conn.execute(
                "INSERT INTO usuarios (cliente, usuario, nombre, rol, clave_hash) VALUES (%s, %s, %s, %s, %s) "
                "ON CONFLICT (cliente, usuario) DO NOTHING RETURNING id",
                (usuario["cliente"], nuevo, nombre, rol, claves.hash_contrasena(clave))).fetchone()
        if creado is None:
            error = "Ya existe un usuario con ese nombre."
        else:
            anotar(usuario["cliente"], usuario["usuario"], "usuario creado", f"{nuevo} ({rol})")
            return html(panel.usuarios(usuario, nombre_cli, lista_usuarios(usuario["cliente"]),
                                       mensaje=f"Usuario {nuevo} creado con rol {rol}."))
    return html(panel.usuarios(usuario, nombre_cli, lista_usuarios(usuario["cliente"]), error=error), 422)


@app.post("/panel/usuarios/{usuario_id}/desactivar", include_in_schema=False)
async def desactivar_usuario(request: Request, usuario_id: int):
    usuario = exigir(request, "admin")
    await formulario(request)
    with conectar() as conn:
        # WHERE cliente = ...: un administrador no puede tocar usuarios de otro cliente
        conn.execute("UPDATE usuarios SET activo = false WHERE id = %s AND cliente = %s AND id <> %s",
                     (usuario_id, usuario["cliente"], usuario["id"]))
    anotar(usuario["cliente"], usuario["usuario"], "usuario desactivado", str(usuario_id))
    return RedirectResponse("/panel/usuarios", status_code=303)


def lista_claves(cliente):
    with conectar() as conn:
        return conn.execute("SELECT prefijo, creada, revocada FROM claves WHERE cliente = %s ORDER BY creada",
                            (cliente,)).fetchall()


@app.get("/panel/claves", include_in_schema=False)
def ver_claves(request: Request):
    usuario = exigir(request, "admin")
    return html(panel.claves_api(usuario, nombre_cliente(usuario["cliente"]), lista_claves(usuario["cliente"])))


@app.post("/panel/claves", include_in_schema=False)
async def nueva_clave(request: Request):
    usuario = exigir(request, "admin")
    await formulario(request)
    clave, prefijo = claves.nueva_clave(usuario["cliente"])
    with conectar() as conn:
        conn.execute("INSERT INTO claves (hash, prefijo, cliente) VALUES (%s, %s, %s)",
                     (claves.hash_clave(clave), prefijo, usuario["cliente"]))
    anotar(usuario["cliente"], usuario["usuario"], "clave creada", prefijo)
    return html(panel.claves_api(usuario, nombre_cliente(usuario["cliente"]), lista_claves(usuario["cliente"]), clave))


@app.post("/panel/claves/{prefijo}/revocar", include_in_schema=False)
async def revocar_clave(request: Request, prefijo: str):
    usuario = exigir(request, "admin")
    await formulario(request)
    with conectar() as conn:
        conn.execute("UPDATE claves SET revocada = now() WHERE prefijo = %s AND cliente = %s AND revocada IS NULL",
                     (prefijo, usuario["cliente"]))
    _cache_claves.clear()
    anotar(usuario["cliente"], usuario["usuario"], "clave revocada", prefijo)
    return RedirectResponse("/panel/claves", status_code=303)
