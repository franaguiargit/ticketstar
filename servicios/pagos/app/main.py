"""Servicio de pagos de TicketStar (Entrega 6).

Cobra cada reserva con la cuenta de la pasarela del propio cliente, así la plata le
llega a él (nuestra comisión se factura aparte, ver facturación).

- Forma A: el checkout pide un pago (POST /v1/pagos), le devolvemos el link de la
  pasarela, la persona paga ahí y vuelve al checkout.
- Forma B: el sistema del cliente cobra directo en la pasarela con su cuenta y nos
  pasa el id de ese pago (POST /v1/pagos con pago_pasarela). Lo verificamos con la
  pasarela antes de creerle.

La pasarela nos avisa por webhook (POST /webhooks/pasarela). El aviso viene firmado
con el secreto de la cuenta del cliente; aun así no le creemos el contenido:
le preguntamos a la pasarela cómo está el pago.

Confirmar la compra es una saga de dos pasos en dos servicios distintos: pagos
cobra y después órdenes confirma. No hay una transacción que cubra los dos, así que
si el segundo paso no se puede hacer (la reserva venció o se canceló mientras la
persona pagaba), se compensa el primero: se devuelve la plata (reembolso). Si
órdenes no contesta, se reintenta más tarde (reconciliar()).

A la pasarela le hablamos a través de un circuit breaker (pasarela.py).
"""
import hashlib
import hmac
import json
import os
import socket
import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import httpx
import psycopg
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from psycopg.types.json import Jsonb

from comun import consul, mensajes
from comun.salud import EstadoBase
from . import pasarela
from .base import conectar, crear_tablas, esperar_base
from .pasarela import PasarelaNoDisponible

URL_PUBLICA = os.environ.get("URL_PUBLICA", "https://{cliente}.ticketstar.localhost")
# A dónde manda la pasarela sus avisos. Puede no ser igual a la pública: en Docker la
# pasarela llega al gateway por la red, al 443, aunque afuera se publique en otro puerto
URL_AVISOS = os.environ.get("URL_AVISOS", URL_PUBLICA)
INSTANCIA = os.environ.get("INSTANCIA") or socket.gethostname()
# Un aviso firmado hace más de 5 minutos se rechaza: así no sirve copiar uno viejo y reenviarlo
TOLERANCIA_FIRMA = 300

# El aviso que se publica cuando se devuelve un pago (contratos/mensajes.v1.yaml)
AVISO_PAGO_REEMBOLSADO = "pago.reembolsado"

DATOS_PAGO = "SELECT id, reserva_id, estado, monto, orden_id, detalle, creado, actualizado FROM pagos "


def reconciliar(detener):
    """Cada 2 segundos busca pagos aprobados que todavía no se pudieron confirmar
    (por ejemplo porque órdenes estaba caído) y prueba de nuevo."""
    while not detener.wait(2):
        try:
            with conectar() as conn:
                pendientes = conn.execute(
                    "SELECT id FROM pagos WHERE estado = 'aprobado' "
                    "AND (proximo_intento IS NULL OR proximo_intento <= now()) ORDER BY creado LIMIT 20"
                ).fetchall()
            for pago in pendientes:
                aplicar(pago["id"])
        except psycopg.OperationalError:
            pass  # la base no anda: en 2 segundos se prueba de nuevo
        except Exception as error:
            print("error reconciliando pagos:", error, flush=True)



estado_base = EstadoBase()  # lo que contesta /salud sobre la base


@asynccontextmanager
async def lifespan(app):
    estado_base.arrancar(conectar)
    esperar_base()
    crear_tablas()
    detener = threading.Event()
    threading.Thread(target=reconciliar, args=(detener,), daemon=True).start()
    detener_publicador = mensajes.arrancar_publicador(conectar)
    registro = consul.mantener_registro("pagos")
    yield
    registro.parar()
    detener.set()
    detener_publicador.set()


app = FastAPI(title="TicketStar - pagos", version="0.6.0", lifespan=lifespan)


@app.middleware("http")
async def marcar_instancia(request, call_next):
    respuesta = await call_next(request)
    respuesta.headers["X-Instancia"] = INSTANCIA
    return respuesta


@app.exception_handler(psycopg.OperationalError)
async def base_caida(request, exc):
    return JSONResponse({"detail": "El servicio no está disponible en este momento"}, status_code=503)


@app.exception_handler(PasarelaNoDisponible)
async def pasarela_caida(request, exc):
    return JSONResponse({"detail": "Los pagos no están disponibles en este momento. Tu reserva sigue "
                                   "guardada: probá de nuevo en unos minutos."}, status_code=503)


# --------------------------------------------------------------------------- ayudas
def cliente_del_pedido(x_cliente):
    if not x_cliente:
        raise HTTPException(400, "Falta el cliente: hay que entrar por el subdominio del cliente")
    return x_cliente


def sesion_permitida(x_credencial):
    """Igual que en órdenes: None si es el sistema del cliente, o el id de la sesión si es el checkout."""
    if x_credencial == "sistema":
        return None
    if x_credencial and x_credencial.startswith("checkout:"):
        try:
            return uuid.UUID(x_credencial.removeprefix("checkout:"))
        except ValueError:
            pass
    raise HTTPException(401, "Falta la credencial")


def cuenta_del_cliente(cliente):
    with conectar() as conn:
        cuenta = conn.execute("SELECT token, secreto_webhook FROM cuentas WHERE cliente = %s", (cliente,)).fetchone()
    if cuenta is None:
        raise HTTPException(409, "Este cliente no tiene configurada su cuenta de la pasarela")
    return cuenta


def leer_reserva(cliente, reserva_id):
    """Le pregunta a órdenes cómo está la reserva (total, sesión, estado, vencimiento)."""
    try:
        respuesta = consul.llamar("ordenes", "GET", f"/interno/reservas/{reserva_id}",
                                  headers={"X-Cliente": cliente}, reintentar_en=(503,))
    except consul.ServicioNoDisponible:
        raise HTTPException(503, "El servicio no está disponible en este momento")
    if respuesta.status_code == 404:
        raise HTTPException(404, "No existe esa reserva")
    respuesta.raise_for_status()
    return respuesta.json()


def datos_pago(conn, pago_id, url_pago=None):
    pago = conn.execute(DATOS_PAGO + "WHERE id = %s", (pago_id,)).fetchone()
    if url_pago:
        pago["url_pago"] = url_pago
    return pago


def reintentar_mas_tarde(conn, pago, motivo):
    espera = min(2 ** pago["intentos"], 60)
    conn.execute("UPDATE pagos SET intentos = intentos + 1, detalle = %s, "
                 "proximo_intento = now() + make_interval(secs => %s), actualizado = now() WHERE id = %s",
                 (motivo, espera, pago["id"]))
    print(f"pago {pago['id']}: {motivo}; reintento en {espera} s", flush=True)


# --------------------------------------------------------------------------- la saga
def aplicar(pago_id, esperar=False):
    """Paso 2 de la saga: con el pago aprobado, le pide a órdenes que confirme la compra.

    - órdenes confirma         -> el pago queda confirmado
    - la reserva ya no se puede confirmar (409/404) -> compensación: reembolso
    - órdenes no contesta      -> se reintenta más tarde (reconciliar)

    Si dos instancias (o el aviso y el reconciliador) quieren aplicar el mismo pago a la
    vez, una lo hace y la otra no: el reconciliador lo saltea (SKIP LOCKED) y el que
    tiene que contestar con el resultado (esperar=True) espera a que termine la otra y
    lee cómo quedó.
    """
    bloqueo = "FOR UPDATE" if esperar else "FOR UPDATE SKIP LOCKED"
    with conectar() as conn:
        pago = conn.execute(f"SELECT * FROM pagos WHERE id = %s AND estado = 'aprobado' {bloqueo}",
                            (pago_id,)).fetchone()
        if pago is None:
            return
        try:
            respuesta = consul.llamar("ordenes", "POST", f"/interno/reservas/{pago['reserva_id']}/pagada",
                                      json={"pago_id": str(pago_id)}, headers={"X-Cliente": pago["cliente"]},
                                      reintentar_en=(503,), timeout=5)
        except consul.ServicioNoDisponible:
            reintentar_mas_tarde(conn, pago, "órdenes no contestó")
            return

        if respuesta.status_code == 200:
            conn.execute("UPDATE pagos SET estado = 'confirmado', orden_id = %s, detalle = NULL, "
                         "actualizado = now() WHERE id = %s", (respuesta.json()["id"], pago_id))
            return

        if respuesta.status_code in (404, 409):
            motivo = respuesta.json().get("detail", "La reserva ya no se puede confirmar")
            token = conn.execute("SELECT token FROM cuentas WHERE cliente = %s", (pago["cliente"],)).fetchone()["token"]
            try:
                devolucion = pasarela.llamar("POST", f"/v1/pagos/{pago['pasarela_id']}/reembolso", token)
            except PasarelaNoDisponible:
                reintentar_mas_tarde(conn, pago, f"{motivo}. La devolución queda pendiente")
                return
            if devolucion.status_code == 200:
                conn.execute("UPDATE pagos SET estado = 'reembolsado', detalle = %s, actualizado = now() "
                             "WHERE id = %s", (f"{motivo}. Se devolvió el pago.", pago_id))
                # En la misma transacción, el aviso para el sistema del cliente
                conn.execute("INSERT INTO mensajes (id, tipo, datos) VALUES (%s, %s, %s)",
                             (uuid.uuid4(), AVISO_PAGO_REEMBOLSADO, Jsonb(aviso_pago_reembolsado(pago, motivo))))
                print(f"pago {pago_id} devuelto: {motivo}", flush=True)
            else:
                reintentar_mas_tarde(conn, pago, f"la pasarela no aceptó la devolución ({devolucion.status_code})")
            return

        reintentar_mas_tarde(conn, pago, f"órdenes respondió {respuesta.status_code}")


def aviso_pago_reembolsado(pago, motivo):
    """El aviso "pago.reembolsado" (contratos/mensajes.v1.yaml)."""
    return {"pago_id": str(pago["id"]), "reserva_id": str(pago["reserva_id"]), "cliente": pago["cliente"],
            "monto": pago["monto"], "motivo": motivo}


# --------------------------------------------------------------------------- API para clientes
class NuevoPago(BaseModel):
    reserva_id: uuid.UUID
    pago_pasarela: str | None = Field(
        default=None, description="Forma B: el id del pago que el cliente ya cobró en su cuenta de la pasarela")
    url_retorno: str | None = Field(
        default=None, description="A dónde vuelve la persona después de pagar (solo el sistema del cliente)")


@app.get("/salud")
async def salud():
    # async y sin consultar la base acá: ver comun/salud.py (Entrega 6)
    base = estado_base.estado
    return {"servicio": "pagos", "estado": "ok", "base": base, "instancia": INSTANCIA,
            "cola": mensajes.estado["cola"], "pasarela": pasarela.circuito.estado}


@app.post("/v1/pagos", status_code=201)
def pagar(datos: NuevoPago, x_cliente: str | None = Header(default=None),
          x_credencial: str | None = Header(default=None)):
    cliente = cliente_del_pedido(x_cliente)
    permitida = sesion_permitida(x_credencial)
    reserva = leer_reserva(cliente, datos.reserva_id)
    if permitida is not None and str(permitida) != reserva["sesion_id"]:
        raise HTTPException(403, "El checkout solo puede pagar la compra de su propia sesión")
    cuenta = cuenta_del_cliente(cliente)

    if datos.pago_pasarela:
        return usar_pago_de_la_pasarela(cliente, cuenta, reserva, datos.pago_pasarela)

    if reserva["estado"] == "confirmada":
        raise HTTPException(409, "Esa reserva ya está pagada")
    if reserva["estado"] != "activa" or reserva["vencida"]:
        raise HTTPException(409, "La reserva venció o se canceló. Hay que elegir las butacas de nuevo")

    pago_id = uuid.uuid4()
    publica = URL_PUBLICA.format(cliente=cliente)
    # Desde el checkout siempre se vuelve al checkout: así nadie puede usar el link de
    # pago para mandar a la persona a otro sitio
    retorno = (datos.url_retorno if permitida is None and datos.url_retorno
               else f"{publica}/checkout/{reserva['sesion_id']}")
    retorno += ("&" if "?" in retorno else "?") + f"pago={pago_id}"
    respuesta = pasarela.llamar("POST", "/v1/preferencias", cuenta["token"], json={
        "monto": reserva["total"],
        "descripcion": f"{reserva['evento']} - {', '.join(reserva['butacas'])}",
        "referencia_externa": str(reserva["id"]),
        "url_notificacion": f"{URL_AVISOS.format(cliente=cliente)}/webhooks/pasarela",
        "url_retorno": retorno,
    })
    if respuesta.status_code != 201:
        raise HTTPException(502, "La pasarela no aceptó el cobro")
    preferencia = respuesta.json()
    with conectar() as conn:
        conn.execute("INSERT INTO pagos (id, cliente, reserva_id, sesion_id, monto, preferencia) "
                     "VALUES (%s, %s, %s, %s, %s, %s)",
                     (pago_id, cliente, reserva["id"], reserva["sesion_id"], reserva["total"], preferencia["id"]))
        return datos_pago(conn, pago_id, preferencia["url_pago"])


def usar_pago_de_la_pasarela(cliente, cuenta, reserva, pago_pasarela):
    """Forma B: el cliente ya cobró con su cuenta. Antes de confirmar nada revisamos con la
    pasarela que el pago exista, esté aprobado, sea por el total y sea de esta reserva."""
    respuesta = pasarela.llamar("GET", f"/v1/pagos/{pago_pasarela}", cuenta["token"])
    if respuesta.status_code == 404:
        raise HTTPException(422, "Ese pago no existe en la cuenta de la pasarela del cliente")
    respuesta.raise_for_status()
    externo = respuesta.json()
    if externo["referencia_externa"] != reserva["id"]:
        raise HTTPException(422, "Ese pago es de otra compra (referencia_externa no es esta reserva)")
    if externo["monto"] != reserva["total"]:
        raise HTTPException(422, "El monto del pago no coincide con el total de la reserva")
    if externo["estado"] == "rechazado":
        raise HTTPException(402, "La pasarela rechazó ese pago")

    with conectar() as conn:
        # pasarela_id es UNIQUE: el mismo pago no puede pagar dos reservas
        conn.execute("INSERT INTO pagos (id, cliente, reserva_id, sesion_id, monto, pasarela_id, estado) "
                     "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (pasarela_id) DO NOTHING",
                     (uuid.uuid4(), cliente, reserva["id"], reserva["sesion_id"], reserva["total"],
                      pago_pasarela, "aprobado" if externo["estado"] == "aprobado" else "reembolsado"))
        pago_id = conn.execute("SELECT id FROM pagos WHERE pasarela_id = %s", (pago_pasarela,)).fetchone()["id"]
    aplicar(pago_id, esperar=True)
    with conectar() as conn:
        return datos_pago(conn, pago_id)


@app.get("/v1/pagos/{pago_id}")
def ver_pago(pago_id: uuid.UUID, x_cliente: str | None = Header(default=None),
             x_credencial: str | None = Header(default=None)):
    cliente = cliente_del_pedido(x_cliente)
    permitida = sesion_permitida(x_credencial)
    with conectar() as conn:
        pago = conn.execute(DATOS_PAGO.replace("SELECT ", "SELECT sesion_id, ") + "WHERE id = %s AND cliente = %s",
                            (pago_id, cliente)).fetchone()
    if pago is None or (permitida is not None and pago["sesion_id"] != permitida):
        raise HTTPException(404, "No existe ese pago")
    del pago["sesion_id"]
    return pago


# --------------------------------------------------------------------------- aviso de la pasarela
def firma_valida(secreto, encabezado, cuerpo):
    """X-Pasarela-Firma: t=<hora>,v1=<HMAC-SHA256 de "<hora>.<cuerpo>" con el secreto de la cuenta>."""
    try:
        partes = dict(p.split("=", 1) for p in (encabezado or "").split(","))
        hora = int(partes["t"])
    except (ValueError, KeyError):
        return False
    if abs(time.time() - hora) > TOLERANCIA_FIRMA:
        return False
    esperada = hmac.new(secreto.encode(), str(hora).encode() + b"." + cuerpo, hashlib.sha256).hexdigest()
    return hmac.compare_digest(esperada, partes.get("v1", ""))


def procesar_aviso(cliente, firma, cuerpo):
    cuenta = cuenta_del_cliente(cliente)
    if not firma_valida(cuenta["secreto_webhook"], firma, cuerpo):
        raise HTTPException(401, "La firma del aviso no es válida")
    try:
        pago_pasarela = str(json.loads(cuerpo)["pago_id"])
    except (ValueError, KeyError, TypeError):
        raise HTTPException(422, "El aviso no trae pago_id")

    # No le creemos al aviso: le preguntamos a la pasarela cómo está el pago. Si la
    # pasarela no contesta, devolvemos 503 y ella reintenta más tarde.
    respuesta = pasarela.llamar("GET", f"/v1/pagos/{pago_pasarela}", cuenta["token"])
    if respuesta.status_code == 404:
        return {"recibido": True, "resultado": "pago desconocido"}
    respuesta.raise_for_status()
    externo = respuesta.json()

    with conectar() as conn:
        pago = conn.execute("SELECT * FROM pagos WHERE cliente = %s AND (pasarela_id = %s OR preferencia = %s) "
                            "ORDER BY pasarela_id = %s DESC NULLS LAST LIMIT 1 FOR UPDATE",
                            (cliente, pago_pasarela, externo["preferencia"], pago_pasarela)).fetchone()
        if pago is None:
            # Forma B: el cliente cobró pero todavía no nos pasó el pago (o su sistema se
            # cayó justo después de cobrar). Con la referencia sabemos de qué reserva es.
            try:
                reserva = leer_reserva(cliente, uuid.UUID(externo["referencia_externa"] or ""))
            except (ValueError, HTTPException):
                return {"recibido": True, "resultado": "no es de ninguna reserva"}
            if externo["monto"] != reserva["total"] or externo["estado"] != "aprobado":
                return {"recibido": True, "resultado": "ignorado"}
            conn.execute("INSERT INTO pagos (id, cliente, reserva_id, sesion_id, monto, pasarela_id, estado) "
                         "VALUES (%s, %s, %s, %s, %s, %s, 'aprobado') ON CONFLICT (pasarela_id) DO NOTHING",
                         (uuid.uuid4(), cliente, reserva["id"], reserva["sesion_id"], reserva["total"], pago_pasarela))
            pago = conn.execute("SELECT * FROM pagos WHERE pasarela_id = %s", (pago_pasarela,)).fetchone()
        elif externo["estado"] == "aprobado" and pago["estado"] in ("pendiente", "rechazado"):
            conn.execute("UPDATE pagos SET estado = 'aprobado', pasarela_id = %s, actualizado = now() "
                         "WHERE id = %s", (pago_pasarela, pago["id"]))
        elif externo["estado"] == "rechazado" and pago["estado"] == "pendiente":
            conn.execute("UPDATE pagos SET estado = 'rechazado', pasarela_id = %s, "
                         "detalle = 'La pasarela rechazó la tarjeta', actualizado = now() WHERE id = %s",
                         (pago_pasarela, pago["id"]))
    aplicar(pago["id"], esperar=True)
    return {"recibido": True, "resultado": "procesado"}


@app.post("/webhooks/pasarela", openapi_extra={"requestBody": {"required": True, "content": {
    "application/json": {"schema": {"type": "object", "required": ["pago_id"],
                                    "properties": {"pago_id": {"type": "string"}, "tipo": {"type": "string"},
                                                   "estado": {"type": "string"}}}}}}})
async def aviso_de_la_pasarela(request: Request, x_cliente: str | None = Header(default=None),
                               x_pasarela_firma: str = Header(default="")):
    cliente = cliente_del_pedido(x_cliente)
    cuerpo = await request.body()
    # La firma se calcula sobre los bytes tal cual llegaron, por eso no dejamos que
    # FastAPI lea el JSON antes
    return await run_in_threadpool(procesar_aviso, cliente, x_pasarela_firma, cuerpo)


# --------------------------------------------------------------------------- rutas internas
@app.get("/interno/pagos")
def pagos_de_la_reserva(reserva_id: uuid.UUID, x_cliente: str = Header()):
    """Lo pregunta órdenes cuando el cliente usa /confirmar: si la reserva ya tiene un pago aprobado."""
    with conectar() as conn:
        return conn.execute(DATOS_PAGO + "WHERE reserva_id = %s AND cliente = %s ORDER BY creado",
                            (reserva_id, x_cliente)).fetchall()
