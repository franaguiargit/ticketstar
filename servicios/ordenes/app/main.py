"""Servicio de órdenes de TicketStar.

Maneja la compra: las sesiones que abre el sistema del cliente en nombre de sus
usuarios, la reserva de butacas, la confirmación y nuestra página de checkout.

Habla con los otros servicios de dos formas:
- síncrona: le pide por REST a eventos cómo es la sala de una función (cartelera.py)
- asíncrona: deja en RabbitMQ el aviso de cada orden confirmada (mensajes.py)

Lo que recibe y devuelve cada ruta está en contratos/api-clientes.v1.yaml, y el
aviso que publica en contratos/mensajes.v1.yaml. A eventos lo encuentra por
Consul (comun/consul.py), y también se anota ahí para que el gateway lo encuentre.
Desde la Entrega 5 todo lo que entra y sale va por TLS (comun/tls.py).
"""
import os
import socket
import threading
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

import httpx
import psycopg
from fastapi import FastAPI, Header, HTTPException, Response
from fastapi.encoders import jsonable_encoder
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from comun import consul
from comun.salud import EstadoBase
from . import fila, mensajes, reservas
from .base import conectar, crear_tablas, esperar_base
from .cartelera import CarteleraNoDisponible
from .checkout import NOMBRES, pagina_checkout

DURACION_SESION = timedelta(minutes=15)

# Dirección pública de cada cliente. {cliente} se reemplaza por el subdominio.
URL_PUBLICA = os.environ.get("URL_PUBLICA", "http://{cliente}.ticketstar.localhost")

# Para ver qué instancia atendió cada pedido cuando hay más de una
INSTANCIA = os.environ.get("INSTANCIA") or socket.gethostname()


def vencedor(detener):
    """Cada 5 segundos suelta las reservas vencidas y avisa (reservas.vencer_reservas)."""
    while not detener.wait(5):
        try:
            cuantas = reservas.vencer_reservas()
            if cuantas:
                print(f"{cuantas} reserva(s) vencida(s): se soltaron las butacas y se avisó", flush=True)
        except psycopg.OperationalError:
            pass
        except Exception as error:
            print("error venciendo reservas:", error, flush=True)


def portero(detener):
    """Cada segundo deja entrar una tanda en las funciones con fila a las que les toca (fila.py)."""
    while not detener.wait(1):
        try:
            fila.dejar_entrar()
        except psycopg.OperationalError:
            pass
        except Exception as error:
            print("error en la fila de espera:", error, flush=True)



estado_base = EstadoBase()  # lo que contesta /salud sobre la base


@asynccontextmanager
async def lifespan(app):
    estado_base.arrancar(conectar)
    esperar_base()
    crear_tablas()
    detener = mensajes.arrancar_publicador()
    threading.Thread(target=vencedor, args=(detener,), daemon=True).start()
    threading.Thread(target=portero, args=(detener,), daemon=True).start()
    if reservas.SIN_CONTROL:
        print("OJO: RESERVA_SIN_CONTROL=1, la reserva NO está protegida (solo para la demo)", flush=True)
    registro = consul.mantener_registro("ordenes")
    yield
    registro.parar()
    detener.set()


app = FastAPI(title="TicketStar - ordenes", version="0.5.0", lifespan=lifespan)


@app.middleware("http")
async def marcar_instancia(request, call_next):
    respuesta = await call_next(request)
    respuesta.headers["X-Instancia"] = INSTANCIA
    return respuesta


@app.exception_handler(psycopg.OperationalError)
async def base_caida(request, exc):
    # Si se cae Postgres, el servicio sigue vivo y avisa en vez de tirar un error 500
    return JSONResponse(status_code=503, content={"detail": "La base de datos no está disponible en este momento"})


@app.exception_handler(CarteleraNoDisponible)
async def cartelera_caida(request, exc):
    return JSONResponse(status_code=503, content={"detail": "No pudimos consultar la cartelera en este momento"})


class NuevaSesion(BaseModel):
    usuario_externo: str = Field(min_length=1, max_length=100,
                                 description="El id del usuario en el sistema del cliente")
    email: str | None = Field(default=None, max_length=200)
    evento_id: int | None = None
    url_retorno: str | None = Field(default=None, max_length=500,
                                    description="A dónde mandamos a la persona cuando termina")


class NuevaReserva(BaseModel):
    sesion_id: uuid.UUID
    funcion_id: int
    butacas: list[str] = Field(min_length=1, max_length=reservas.MAX_BUTACAS,
                               description="Los códigos de las butacas, por ejemplo Platea-C-7")


def cliente_del_pedido(x_cliente):
    if not x_cliente:
        raise HTTPException(400, "Falta el cliente: hay que entrar por el subdominio del cliente")
    return x_cliente


def sesion_permitida(x_credencial):
    """Qué credencial trajo el pedido (la revisó el servicio de acceso y el gateway la pasa
    en X-Credencial). Devuelve None si es el sistema del cliente (puede todo lo de su
    cliente) o el id de la sesión si es el checkout (solo puede tocar su propia compra)."""
    if x_credencial == "sistema":
        return None
    if x_credencial and x_credencial.startswith("checkout:"):
        try:
            return uuid.UUID(x_credencial.removeprefix("checkout:"))
        except ValueError:
            pass
    raise HTTPException(401, "Falta la credencial")


def solo_su_sesion(permitida, sesion_id):
    if permitida is not None and permitida != sesion_id:
        raise HTTPException(403, "El checkout solo puede tocar la compra de su propia sesión")


def solo_el_sistema(permitida):
    if permitida is not None:
        raise HTTPException(403, "Esto solo lo puede hacer el sistema del cliente")


def buscar_sesion(sesion_id, cliente):
    with conectar() as conn:
        return conn.execute(
            "SELECT id, usuario_externo, email, evento_id, url_retorno, creada, vence "
            "FROM sesiones WHERE id = %s AND cliente = %s",
            (sesion_id, cliente),
        ).fetchone()


@app.get("/salud")
async def salud():
    # async y sin consultar la base acá: ver comun/salud.py (Entrega 6)
    base = estado_base.estado
    return {"servicio": "ordenes", "estado": "ok", "base": base, "cola": mensajes.estado["cola"],
            "instancia": INSTANCIA}


# --------------------------------------------------------------------------- sesiones de compra
@app.post("/v1/sesiones", status_code=201)
def abrir_sesion(datos: NuevaSesion, x_cliente: str | None = Header(default=None),
                 x_credencial: str | None = Header(default=None)):
    cliente = cliente_del_pedido(x_cliente)
    solo_el_sistema(sesion_permitida(x_credencial))
    if datos.url_retorno and not datos.url_retorno.startswith(("http://", "https://")):
        raise HTTPException(422, "url_retorno tiene que empezar con http:// o https://")

    sesion_id = uuid.uuid4()
    vence = datetime.now(timezone.utc) + DURACION_SESION
    with conectar() as conn:
        conn.execute(
            "INSERT INTO sesiones (id, cliente, usuario_externo, email, evento_id, url_retorno, vence) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (sesion_id, cliente, datos.usuario_externo, datos.email, datos.evento_id,
             datos.url_retorno, vence),
        )
    return {
        "id": sesion_id,
        "vence": vence,
        "url_checkout": URL_PUBLICA.format(cliente=cliente) + f"/checkout/{sesion_id}",
    }


@app.get("/v1/sesiones/{sesion_id}")
def ver_sesion(sesion_id: uuid.UUID, x_cliente: str | None = Header(default=None),
               x_credencial: str | None = Header(default=None)):
    cliente = cliente_del_pedido(x_cliente)
    solo_su_sesion(sesion_permitida(x_credencial), sesion_id)
    sesion = buscar_sesion(sesion_id, cliente)
    if sesion is None:
        raise HTTPException(404, "No existe esa sesión")
    sesion["vencida"] = sesion["vence"] < datetime.now(timezone.utc)
    return sesion


# --------------------------------------------------------------------------- butacas y reservas
@app.get("/v1/funciones/{funcion_id}/butacas")
def ver_butacas(funcion_id: int, x_cliente: str | None = Header(default=None),
                x_credencial: str | None = Header(default=None)):
    cliente = cliente_del_pedido(x_cliente)
    sesion_permitida(x_credencial)
    funcion = reservas.buscar_funcion(cliente, funcion_id)
    del funcion["cliente"]
    with conectar() as conn:
        funcion["fila"] = fila.leer_fila(conn, funcion_id) is not None  # Entrega 6
    return {"funcion": funcion, "butacas": reservas.mapa_de_butacas(funcion_id)}


@app.post("/v1/reservas", status_code=201)
def reservar(datos: NuevaReserva, x_cliente: str | None = Header(default=None),
             x_credencial: str | None = Header(default=None)):
    cliente = cliente_del_pedido(x_cliente)
    solo_su_sesion(sesion_permitida(x_credencial), datos.sesion_id)
    sesion = buscar_sesion(datos.sesion_id, cliente)
    if sesion is None:
        raise HTTPException(404, "No existe esa sesión")
    if sesion["vence"] < datetime.now(timezone.utc):
        raise HTTPException(409, "La sesión de compra venció. Hay que empezar de nuevo desde el sitio")
    reservas.buscar_funcion(cliente, datos.funcion_id)
    fila.exigir_turno(datos.funcion_id, datos.sesion_id)
    return reservas.reservar(cliente, datos.sesion_id, datos.funcion_id, sorted(set(datos.butacas)))


# --------------------------------------------------------------------------- fila de espera (Entrega 6)
class PedidoTurno(BaseModel):
    funcion_id: int


def sesion_para_turno(sesion_id, cliente, x_credencial):
    solo_su_sesion(sesion_permitida(x_credencial), sesion_id)
    sesion = buscar_sesion(sesion_id, cliente)
    if sesion is None:
        raise HTTPException(404, "No existe esa sesión")
    if sesion["vence"] < datetime.now(timezone.utc):
        raise HTTPException(409, "La sesión de compra venció. Hay que empezar de nuevo desde el sitio")


@app.post("/v1/sesiones/{sesion_id}/turno")
def sacar_turno(sesion_id: uuid.UUID, datos: PedidoTurno, x_cliente: str | None = Header(default=None),
                x_credencial: str | None = Header(default=None)):
    cliente = cliente_del_pedido(x_cliente)
    sesion_para_turno(sesion_id, cliente, x_credencial)
    reservas.buscar_funcion(cliente, datos.funcion_id)
    return fila.sacar_turno(datos.funcion_id, sesion_id)


@app.get("/v1/sesiones/{sesion_id}/turno")
def ver_turno(sesion_id: uuid.UUID, funcion_id: int, x_cliente: str | None = Header(default=None),
              x_credencial: str | None = Header(default=None)):
    cliente = cliente_del_pedido(x_cliente)
    sesion_para_turno(sesion_id, cliente, x_credencial)
    reservas.buscar_funcion(cliente, funcion_id)
    return fila.ver_turno(funcion_id, sesion_id)


class CambioFila(BaseModel):
    activa: bool
    tanda: int = Field(default=0, ge=0, le=500, description="Cuántos entran por tanda. 0: lo de siempre")


@app.post("/interno/funciones/{funcion_id}/fila")
def cambiar_fila(funcion_id: int, datos: CambioFila, x_cliente: str = Header()):
    reservas.buscar_funcion(x_cliente, funcion_id)
    return {"funcion_id": funcion_id, "fila": fila.cambiar(x_cliente, funcion_id, datos.activa, datos.tanda)}


def reserva_permitida(cliente, reserva_id, x_credencial):
    """Busca la reserva y, si el pedido viene del checkout, revisa que sea de su sesión."""
    reserva = reservas.buscar_reserva(cliente, reserva_id)
    solo_su_sesion(sesion_permitida(x_credencial), reserva["sesion_id"])
    return reserva


@app.get("/v1/reservas/{reserva_id}")
def ver_reserva(reserva_id: uuid.UUID, x_cliente: str | None = Header(default=None),
                x_credencial: str | None = Header(default=None)):
    return reserva_permitida(cliente_del_pedido(x_cliente), reserva_id, x_credencial)


@app.delete("/v1/reservas/{reserva_id}", status_code=204)
def cancelar_reserva(reserva_id: uuid.UUID, x_cliente: str | None = Header(default=None),
                     x_credencial: str | None = Header(default=None)):
    cliente = cliente_del_pedido(x_cliente)
    reserva_permitida(cliente, reserva_id, x_credencial)
    reservas.cancelar(cliente, reserva_id)
    return Response(status_code=204)


@app.post("/v1/reservas/{reserva_id}/confirmar")
def confirmar_reserva(reserva_id: uuid.UUID, x_cliente: str | None = Header(default=None),
                      x_credencial: str | None = Header(default=None)):
    """Desde la Entrega 6 la compra se confirma sola cuando se aprueba el pago (servicio de
    pagos). Esta ruta queda para los clientes que ya la usaban: si la reserva tiene un pago
    aprobado la confirma con ese pago, y si no contesta 402."""
    cliente = cliente_del_pedido(x_cliente)
    reserva_permitida(cliente, reserva_id, x_credencial)
    try:
        respuesta = consul.llamar("pagos", "GET", "/interno/pagos", params={"reserva_id": str(reserva_id)},
                                  headers={"X-Cliente": cliente}, reintentar_en=(503,))
        respuesta.raise_for_status()
    except (consul.ServicioNoDisponible, httpx.HTTPError):
        raise HTTPException(503, "Los pagos no están disponibles en este momento")
    pagados = [p for p in respuesta.json() if p["estado"] in ("aprobado", "confirmado")]
    if not pagados:
        raise HTTPException(402, "Falta el pago: primero hay que pagar la reserva (POST /v1/pagos)")
    return reservas.confirmar(cliente, NOMBRES.get(cliente, cliente), reserva_id, pagados[0]["id"])


# --------------------------------------------------------------------------- órdenes
@app.get("/v1/ordenes")
def listar_ordenes(usuario_externo: str, x_cliente: str | None = Header(default=None),
                   x_credencial: str | None = Header(default=None)):
    cliente = cliente_del_pedido(x_cliente)
    solo_el_sistema(sesion_permitida(x_credencial))
    return {"cliente": cliente, "ordenes": reservas.ordenes_de_usuario(cliente, usuario_externo)}


@app.get("/v1/ordenes/{orden_id}")
def ver_orden(orden_id: uuid.UUID, x_cliente: str | None = Header(default=None),
              x_credencial: str | None = Header(default=None)):
    return reservas.buscar_orden(cliente_del_pedido(x_cliente), orden_id, sesion_permitida(x_credencial))


# --------------------------------------------------------------------------- rutas internas
# No las publica el gateway: las usan otros servicios por la red interna (interno.v1.yaml).
@app.get("/interno/reservas/{reserva_id}")
def ver_reserva_interna(reserva_id: uuid.UUID, x_cliente: str = Header()):
    """Lo pregunta pagos antes de cobrar: el total, la sesión y si la reserva sigue activa."""
    return reservas.buscar_reserva(x_cliente, reserva_id)


class Pagada(BaseModel):
    pago_id: uuid.UUID


@app.post("/interno/reservas/{reserva_id}/pagada")
def reserva_pagada(reserva_id: uuid.UUID, datos: Pagada, x_cliente: str = Header()):
    """Lo llama pagos cuando la pasarela aprobó el pago: confirma la compra. Si contesta
    409 (la reserva venció y otro tomó las butacas, o se canceló), pagos devuelve la plata."""
    return reservas.confirmar(x_cliente, NOMBRES.get(x_cliente, x_cliente), reserva_id, datos.pago_id)


@app.get("/interno/entradas/{entrada_id}")
def ver_estado_entrada(entrada_id: uuid.UUID, x_cliente: str = Header()):
    """Lo pregunta la puerta (acceso): si la entrada sigue valiendo o se anuló."""
    return reservas.estado_entrada(x_cliente, entrada_id)


@app.get("/interno/ventas")
def ver_ventas(cliente: str):
    """Para el panel del cliente (acceso): cómo viene la venta de cada función."""
    return reservas.ventas(cliente)


# --------------------------------------------------------------------------- checkout (forma A)
@app.get("/checkout/{sesion_id}", response_class=HTMLResponse)
def checkout(sesion_id: uuid.UUID, x_cliente: str | None = Header(default=None)):
    cliente = cliente_del_pedido(x_cliente)
    sesion = buscar_sesion(sesion_id, cliente)
    if sesion is None:
        return HTMLResponse(pagina_checkout(cliente, None), status_code=404)
    reserva, orden = reservas.compra_de_la_sesion(sesion_id)
    # El navegador de la persona llama a la API con un token que solo sirve para esta
    # compra. Lo firma el servicio de acceso; nosotros no tenemos su clave.
    try:
        respuesta = consul.llamar("acceso", "POST", "/interno/tokens/checkout", json=jsonable_encoder(
            {"cliente": cliente, "sesion_id": sesion_id, "vence": sesion["vence"]}))
        respuesta.raise_for_status()
        token = respuesta.json()["token"]
    except (consul.ServicioNoDisponible, httpx.HTTPError):
        return HTMLResponse(pagina_checkout(cliente, None, error="El checkout no está disponible en este momento. "
                                                                 "Probá de nuevo en un rato."), status_code=503)
    return pagina_checkout(cliente, sesion, reserva, orden, token)
