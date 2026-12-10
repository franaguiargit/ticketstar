"""Servicio de eventos de TicketStar.

Maneja la cartelera de cada cliente: los eventos y sus funciones.
Todo lo que devuelve está filtrado por cliente. El cliente no lo elige quien
llama: lo saca el gateway del subdominio y nos llega en el header X-Cliente.

Las rutas /v1 son las que publica el gateway. Las /interno son para nuestros
otros servicios, que nos llaman directo por la red interna. Lo que devuelve cada
una está escrito en los contratos de la carpeta contratos/ del repo
(api-clientes.v1.yaml e interno.v1.yaml).
"""
import os
import socket
from contextlib import asynccontextmanager

import psycopg
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse

from comun import consul
from comun.salud import EstadoBase
from .base import conectar, esperar_base
from .datos_demo import crear_tablas_y_datos

# Para ver qué instancia contestó cuando hay más de una
INSTANCIA = os.environ.get("INSTANCIA") or socket.gethostname()

# La capacidad de una función es la suma de las butacas de los sectores de su sala.
# Hasta la Entrega 3 era una columna aparte; ahora se calcula, y el contrato no cambió.
CAPACIDAD = (
    "(SELECT COALESCE(sum(s.filas * s.butacas_por_fila), 0)::int "
    "FROM sectores s WHERE s.evento_id = f.evento_id) AS capacidad"
)



estado_base = EstadoBase()  # lo que contesta /salud sobre la base


@asynccontextmanager
async def lifespan(app):
    estado_base.arrancar(conectar)
    esperar_base()
    crear_tablas_y_datos()
    # Recién cuando la base está lista nos anotamos en Consul para que nos encuentren
    registro = consul.mantener_registro("eventos")
    yield
    registro.parar()


app = FastAPI(title="TicketStar - eventos", version="0.4.0", lifespan=lifespan)


@app.exception_handler(psycopg.OperationalError)
async def base_caida(request, exc):
    # Si se cae Postgres, el servicio sigue vivo y avisa en vez de tirar un error 500
    return JSONResponse(status_code=503, content={"detail": "La base de datos no está disponible en este momento"})


def cliente_del_pedido(x_cliente):
    if not x_cliente:
        raise HTTPException(400, "Falta el cliente: hay que entrar por el subdominio del cliente")
    return x_cliente


@app.get("/salud")
async def salud():
    # async y sin consultar la base acá: ver comun/salud.py (Entrega 6)
    base = estado_base.estado
    return {"servicio": "eventos", "estado": "ok", "base": base, "instancia": INSTANCIA}


@app.get("/v1/eventos")
def listar_eventos(x_cliente: str | None = Header(default=None)):
    cliente = cliente_del_pedido(x_cliente)
    with conectar() as conn:
        eventos = conn.execute(
            "SELECT id, nombre, descripcion, lugar FROM eventos WHERE cliente = %s ORDER BY id",
            (cliente,),
        ).fetchall()
        funciones = conn.execute(
            "SELECT f.id, f.evento_id, f.fecha, " + CAPACIDAD + " "
            "FROM funciones f JOIN eventos e ON e.id = f.evento_id "
            "WHERE e.cliente = %s ORDER BY f.fecha",
            (cliente,),
        ).fetchall()

    for evento in eventos:
        evento["funciones"] = [
            {"id": f["id"], "fecha": f["fecha"], "capacidad": f["capacidad"]}
            for f in funciones
            if f["evento_id"] == evento["id"]
        ]
    return {"cliente": cliente, "eventos": eventos}


@app.get("/v1/eventos/{evento_id}")
def ver_evento(evento_id: int, x_cliente: str | None = Header(default=None)):
    cliente = cliente_del_pedido(x_cliente)
    with conectar() as conn:
        evento = conn.execute(
            "SELECT id, nombre, descripcion, lugar FROM eventos WHERE id = %s AND cliente = %s",
            (evento_id, cliente),
        ).fetchone()
        if evento is None:
            # Si el evento es de otro cliente contestamos lo mismo que si no existiera
            raise HTTPException(404, "No existe ese evento")
        evento["funciones"] = conn.execute(
            "SELECT f.id, f.fecha, " + CAPACIDAD + " FROM funciones f WHERE f.evento_id = %s ORDER BY f.fecha",
            (evento_id,),
        ).fetchall()
    return evento


@app.get("/interno/funciones/{funcion_id}")
def ver_funcion(funcion_id: int, x_cliente: str | None = Header(default=None)):
    """La usa el servicio de órdenes para saber cómo es la sala de una función y armar sus butacas."""
    cliente = cliente_del_pedido(x_cliente)
    with conectar() as conn:
        funcion = conn.execute(
            "SELECT f.id, f.fecha, " + CAPACIDAD + ", e.id AS evento_id, e.nombre AS evento, e.lugar "
            "FROM funciones f JOIN eventos e ON e.id = f.evento_id "
            "WHERE f.id = %s AND e.cliente = %s",
            (funcion_id, cliente),
        ).fetchone()
        if funcion is None:
            raise HTTPException(404, "No existe esa función")
        funcion["sectores"] = conn.execute(
            "SELECT nombre, filas, butacas_por_fila, precio FROM sectores WHERE evento_id = %s ORDER BY id",
            (funcion["evento_id"],),
        ).fetchall()
    return funcion
