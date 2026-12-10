"""Butacas, reservas y órdenes.

Acá está el punto de concurrencia del sistema: dos personas que quieren la
misma butaca al mismo tiempo. Se resuelve en la base, en tomar_butaca().
"""
import os
import string
import uuid
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from . import cartelera, entradas, fila
from .base import conectar

# Los tipos de aviso que se publican en RabbitMQ (contratos/mensajes.v1.yaml)
AVISO_ORDEN_CONFIRMADA = "orden.confirmada"
AVISO_RESERVA_VENCIDA = "reserva.vencida"

# Una reserva vencida se suelta del todo un rato después (por si el pago está llegando)
GRACIA = timedelta(seconds=int(os.environ.get("SEGUNDOS_GRACIA", "60")))

DURACION_RESERVA = timedelta(seconds=int(os.environ.get("SEGUNDOS_RESERVA", "600")))
MAX_BUTACAS = 6

# Solo para la demo de concurrencia. Con RESERVA_SIN_CONTROL=1 se usa la versión
# ingenua de la reserva, para poder mostrar el problema. Normalmente va apagado.
SIN_CONTROL = os.environ.get("RESERVA_SIN_CONTROL", "0") == "1"

DATOS_RESERVA = (
    "SELECT r.id, r.sesion_id, r.butacas, r.total, r.estado, r.creada, r.vence, "
    "r.vence < now() AND r.estado = 'activa' AS vencida, "
    "f.id AS funcion_id, f.evento, f.lugar, f.fecha "
    "FROM reservas r JOIN funciones f ON f.id = r.funcion_id "
)
DATOS_ORDEN = (
    "SELECT o.id, upper(left(o.id::text, 8)) AS codigo, o.reserva_id, o.usuario_externo, o.email, "
    "o.butacas, o.total, o.creada, o.pago_id, "
    "f.id AS funcion_id, f.evento, f.lugar, f.fecha "
    "FROM ordenes o JOIN funciones f ON f.id = o.funcion_id "
)


# --------------------------------------------------------------------------- funciones y butacas
def armar_butacas(funcion):
    """Con los sectores que manda eventos arma la lista de butacas: Platea-A-1, Platea-A-2..."""
    butacas = []
    for sector in funcion["sectores"]:
        for n in range(sector["filas"]):
            fila = string.ascii_uppercase[n] if sector["filas"] <= 26 else str(n + 1)
            for numero in range(1, sector["butacas_por_fila"] + 1):
                butacas.append((funcion["id"], f"{sector['nombre']}-{fila}-{numero}", len(butacas),
                                sector["nombre"], fila, numero, sector["precio"]))
    return butacas


def leer_funcion(funcion_id):
    with conectar() as conn:
        return conn.execute(
            "SELECT id, cliente, evento_id, evento, lugar, fecha FROM funciones WHERE id = %s",
            (funcion_id,),
        ).fetchone()


def buscar_funcion(cliente, funcion_id):
    """Devuelve la función. La primera vez que nos piden una le preguntamos a eventos
    cómo es la sala y guardamos sus butacas; después ya no hace falta volver a llamarlo."""
    funcion = leer_funcion(funcion_id)
    if funcion is None:
        datos = cartelera.pedir_funcion(cliente, funcion_id)
        if datos is None:
            raise HTTPException(404, "No existe esa función")
        with conectar() as conn:
            # Si dos pedidos cargan la misma función a la vez, el segundo no duplica nada
            conn.execute(
                "INSERT INTO funciones (id, cliente, evento_id, evento, lugar, fecha) "
                "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING",
                (datos["id"], cliente, datos["evento_id"], datos["evento"], datos["lugar"], datos["fecha"]),
            )
            conn.cursor().executemany(
                "INSERT INTO butacas (funcion_id, codigo, posicion, sector, fila, numero, precio) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                armar_butacas(datos),
            )
        funcion = leer_funcion(funcion_id)
    if funcion["cliente"] != cliente:
        # Si la función es de otro cliente contestamos lo mismo que si no existiera
        raise HTTPException(404, "No existe esa función")
    return funcion


def mapa_de_butacas(funcion_id):
    with conectar() as conn:
        # Una reserva vencida ya no cuenta: esa butaca se muestra libre
        return conn.execute(
            "SELECT codigo, sector, fila, numero, precio, "
            "CASE WHEN estado = 'reservada' AND vence < now() THEN 'libre' ELSE estado END AS estado "
            "FROM butacas WHERE funcion_id = %s ORDER BY posicion",
            (funcion_id,),
        ).fetchall()


# --------------------------------------------------------------------------- el punto de concurrencia
def tomar_butaca(conn, funcion_id, codigo, reserva_id, vence):
    """Marca la butaca como reservada SOLO si en ese momento está libre (o su reserva ya venció).

    Es una sola sentencia. Postgres bloquea la fila mientras la cambia, así que si
    llegan dos pedidos juntos por la misma butaca, el segundo espera a que termine
    el primero, vuelve a mirar la condición, ve que ya no está libre y no la toca.
    Devuelve el precio si la pudo tomar, o None si ya la tiene otro.
    """
    butaca = conn.execute(
        "UPDATE butacas SET estado = 'reservada', reserva_id = %s, vence = %s "
        "WHERE funcion_id = %s AND codigo = %s "
        "AND (estado = 'libre' OR (estado = 'reservada' AND vence < now())) "
        "RETURNING precio",
        (reserva_id, vence, funcion_id, codigo),
    ).fetchone()
    return butaca["precio"] if butaca else None


def tomar_butaca_sin_control(conn, funcion_id, codigo, reserva_id, vence):
    """La versión ingenua. La dejamos SOLO para mostrar el problema en la demo.

    Primero mira si la butaca está libre y después la marca. Son dos pasos, y entre
    uno y otro se puede meter otro pedido que también la vio libre: terminan los
    dos creyendo que la butaca es suya.
    """
    butaca = conn.execute(
        "SELECT precio, estado, vence FROM butacas WHERE funcion_id = %s AND codigo = %s",
        (funcion_id, codigo),
    ).fetchone()
    libre = butaca["estado"] == "libre" or (
        butaca["estado"] == "reservada" and butaca["vence"] < datetime.now(timezone.utc))
    if not libre:
        return None
    conn.execute(
        "UPDATE butacas SET estado = 'reservada', reserva_id = %s, vence = %s "
        "WHERE funcion_id = %s AND codigo = %s",
        (reserva_id, vence, funcion_id, codigo),
    )
    return butaca["precio"]


def reservar(cliente, sesion_id, funcion_id, codigos):
    """Aparta las butacas pedidas por un rato. O quedan todas reservadas o no queda ninguna."""
    tomar = tomar_butaca_sin_control if SIN_CONTROL else tomar_butaca
    reserva_id = uuid.uuid4()
    vence = datetime.now(timezone.utc) + DURACION_RESERVA
    total = 0
    with conectar() as conn:
        existen = conn.execute(
            "SELECT codigo FROM butacas WHERE funcion_id = %s AND codigo = ANY(%s)",
            (funcion_id, codigos),
        ).fetchall()
        faltan = set(codigos) - {butaca["codigo"] for butaca in existen}
        if faltan:
            raise HTTPException(422, f"No existe la butaca {sorted(faltan)[0]} en esa función")

        # Siempre en el mismo orden, así dos reservas que comparten butacas no se quedan
        # esperándose una a la otra
        for codigo in sorted(codigos):
            precio = tomar(conn, funcion_id, codigo, reserva_id, vence)
            if precio is None:
                # Al salir con un error se deshace todo lo de esta reserva
                raise HTTPException(409, f"La butaca {codigo} ya no está disponible")
            total += precio

        conn.execute(
            "INSERT INTO reservas (id, cliente, sesion_id, funcion_id, butacas, total, vence) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (reserva_id, cliente, sesion_id, funcion_id, sorted(codigos), total, vence),
        )
    return buscar_reserva(cliente, reserva_id)


# --------------------------------------------------------------------------- reservas y órdenes
def buscar_reserva(cliente, reserva_id):
    with conectar() as conn:
        reserva = conn.execute(
            DATOS_RESERVA + "WHERE r.id = %s AND r.cliente = %s", (reserva_id, cliente)
        ).fetchone()
    if reserva is None:
        raise HTTPException(404, "No existe esa reserva")
    return reserva


def cancelar(cliente, reserva_id):
    """Suelta las butacas de una reserva que todavía no se pagó."""
    with conectar() as conn:
        reserva = conn.execute(
            "SELECT funcion_id, butacas, estado FROM reservas WHERE id = %s AND cliente = %s FOR UPDATE",
            (reserva_id, cliente),
        ).fetchone()
        if reserva is None:
            raise HTTPException(404, "No existe esa reserva")
        if reserva["estado"] == "confirmada":
            raise HTTPException(409, "Esa reserva ya está confirmada")
        for codigo in reserva["butacas"]:
            # Solo si la butaca sigue siendo de esta reserva (si venció, puede tenerla otro)
            conn.execute(
                "UPDATE butacas SET estado = 'libre', reserva_id = NULL, vence = NULL "
                "WHERE funcion_id = %s AND codigo = %s AND reserva_id = %s AND estado = 'reservada'",
                (reserva["funcion_id"], codigo, reserva_id),
            )
        conn.execute("UPDATE reservas SET estado = 'cancelada' WHERE id = %s", (reserva_id,))


def confirmar(cliente, cliente_nombre, reserva_id, pago_id):
    """Confirma la compra: las butacas pasan a vendidas, se crea la orden y se deja el
    aviso para los otros servicios. Todo en una transacción: queda todo hecho o nada.

    Al confirmar se emite una entrada por butaca, con su QR firmado (Entrega 5).
    Desde la Entrega 6 solo se confirma con un pago aprobado (pago_id, del servicio de
    pagos). Si la reserva venció mientras la persona pagaba pero nadie tomó las
    butacas, se confirma igual: la plata ya está cobrada y las butacas siguen libres.
    """
    with conectar() as conn:
        # FOR UPDATE: si llegan dos confirmaciones de la misma reserva (un doble clic),
        # la segunda espera a la primera y encuentra la reserva ya confirmada
        reserva = conn.execute(
            "SELECT r.sesion_id, r.funcion_id, r.butacas, r.total, r.estado, s.usuario_externo, s.email "
            "FROM reservas r JOIN sesiones s ON s.id = r.sesion_id "
            "WHERE r.id = %s AND r.cliente = %s FOR UPDATE OF r",
            (reserva_id, cliente),
        ).fetchone()
        if reserva is None:
            raise HTTPException(404, "No existe esa reserva")
        if reserva["estado"] == "cancelada":
            raise HTTPException(409, "Esa reserva fue cancelada")
        if reserva["estado"] == "confirmada":
            orden = conn.execute(DATOS_ORDEN + "WHERE o.reserva_id = %s", (reserva_id,)).fetchone()
            # Dos pagos para la misma reserva (por ejemplo, pagó en dos pestañas): el
            # segundo no confirma nada y el servicio de pagos lo devuelve
            if orden["pago_id"] is not None and str(orden["pago_id"]) != str(pago_id):
                raise HTTPException(409, "Esa reserva ya se pagó con otro pago")
            return agregar_entradas(conn, [orden])[0]

        for codigo in reserva["butacas"]:
            # Si la butaca sigue con el id de esta reserva, nadie la tomó (al tomar una
            # butaca vencida se le pone el id de la reserva nueva)
            vendida = conn.execute(
                "UPDATE butacas SET estado = 'vendida', vence = NULL "
                "WHERE funcion_id = %s AND codigo = %s AND reserva_id = %s AND estado = 'reservada'",
                (reserva["funcion_id"], codigo, reserva_id),
            ).rowcount
            if not vendida:
                raise HTTPException(409, "La reserva venció y otra persona tomó las butacas")

        orden_id = uuid.uuid4()
        conn.execute("UPDATE reservas SET estado = 'confirmada' WHERE id = %s", (reserva_id,))
        conn.execute(
            "INSERT INTO ordenes (id, cliente, reserva_id, sesion_id, usuario_externo, email, "
            "funcion_id, butacas, total, pago_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (orden_id, cliente, reserva_id, reserva["sesion_id"], reserva["usuario_externo"],
             reserva["email"], reserva["funcion_id"], reserva["butacas"], reserva["total"], pago_id),
        )
        orden = conn.execute(DATOS_ORDEN + "WHERE o.id = %s", (orden_id,)).fetchone()

        # Una entrada por butaca, cada una con su QR firmado (entradas.py)
        for butaca in reserva["butacas"]:
            entrada_id = uuid.uuid4()
            conn.execute(
                "INSERT INTO entradas (id, orden_id, cliente, funcion_id, butaca, codigo) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (entrada_id, orden_id, cliente, reserva["funcion_id"], butaca,
                 entradas.firmar(entrada_id, cliente, reserva["funcion_id"], butaca, orden["evento"], orden["fecha"])),
            )
        agregar_entradas(conn, [orden])

        # El aviso se guarda en la misma transacción que la orden. Si RabbitMQ está
        # caído la compra no falla: el mensaje queda acá y sale cuando vuelve.
        conn.execute(
            "INSERT INTO mensajes (id, tipo, datos) VALUES (%s, %s, %s)",
            (uuid.uuid4(), AVISO_ORDEN_CONFIRMADA, Jsonb(aviso_orden_confirmada(orden, cliente, cliente_nombre))),
        )
    return orden


def vencer_reservas():
    """Vencimiento activo (Entrega 6). Hasta la E5 una reserva vencida se notaba recién
    cuando alguien quería esa butaca. Ahora, un rato después de vencer (GRACIA), se
    sueltan las butacas que sigue teniendo y se le avisa al sistema del cliente
    (reserva.vencida), así puede avisarle a su usuario. Un pago que llega después de
    esto ya no confirma nada y se devuelve.

    Lo corre cada instancia cada 5 segundos. SKIP LOCKED: dos instancias no agarran la
    misma reserva, y si justo se está confirmando, la saltea.
    """
    with conectar() as conn:
        vencidas = conn.execute(
            "SELECT r.id, r.cliente, r.sesion_id, r.funcion_id, r.butacas, r.total, r.vence, s.usuario_externo "
            "FROM reservas r JOIN sesiones s ON s.id = r.sesion_id "
            "WHERE r.estado = 'activa' AND r.vencimiento_avisado IS NULL AND r.vence < now() - %s "
            "ORDER BY r.vence LIMIT 50 FOR UPDATE OF r SKIP LOCKED", (GRACIA,)
        ).fetchall()
        for reserva in vencidas:
            conn.execute(
                "UPDATE butacas SET estado = 'libre', reserva_id = NULL, vence = NULL "
                "WHERE funcion_id = %s AND reserva_id = %s AND estado = 'reservada'",
                (reserva["funcion_id"], reserva["id"]),
            )
            conn.execute("UPDATE reservas SET vencimiento_avisado = now() WHERE id = %s", (reserva["id"],))
            conn.execute("INSERT INTO mensajes (id, tipo, datos) VALUES (%s, %s, %s)",
                         (uuid.uuid4(), AVISO_RESERVA_VENCIDA, Jsonb(aviso_reserva_vencida(reserva))))
    return len(vencidas)


def aviso_reserva_vencida(reserva):
    """El aviso "reserva.vencida" (contratos/mensajes.v1.yaml)."""
    return {
        "reserva_id": str(reserva["id"]),
        "sesion_id": str(reserva["sesion_id"]),
        "cliente": reserva["cliente"],
        "usuario_externo": reserva["usuario_externo"],
        "funcion_id": reserva["funcion_id"],
        "butacas": reserva["butacas"],
        "total": reserva["total"],
        "vence": reserva["vence"].isoformat(),
    }


def aviso_orden_confirmada(orden, cliente, cliente_nombre):
    """El aviso "orden.confirmada" que va a RabbitMQ. Su forma está en el contrato
    contratos/mensajes.v1.yaml: si se cambia algo acá, contratos/verificar.py avisa."""
    return {
        "orden_id": str(orden["id"]),
        "codigo": orden["codigo"],
        "cliente": cliente,
        "cliente_nombre": cliente_nombre,
        "usuario_externo": orden["usuario_externo"],
        "email": orden["email"],
        "evento": orden["evento"],
        "lugar": orden["lugar"],
        "fecha": orden["fecha"].isoformat(),
        "butacas": orden["butacas"],
        "total": orden["total"],
        "entradas": [{"id": str(e["id"]), "butaca": e["butaca"], "codigo": e["codigo"]} for e in orden["entradas"]],
    }


def agregar_entradas(conn, ordenes, con_qr=True):
    """Le agrega a cada orden la lista de sus entradas (con el QR en SVG, para mostrarlo)."""
    por_orden = defaultdict(list)
    if ordenes:
        for e in conn.execute("SELECT id, orden_id, butaca, codigo, estado FROM entradas "
                              "WHERE orden_id = ANY(%s) ORDER BY butaca", ([o["id"] for o in ordenes],)):
            entrada = {"id": e["id"], "butaca": e["butaca"], "codigo": e["codigo"], "estado": e["estado"]}
            if con_qr:
                entrada["qr_svg"] = entradas.qr_svg(e["codigo"])
            por_orden[e["orden_id"]].append(entrada)
    for orden in ordenes:
        orden["entradas"] = por_orden[orden["id"]]
    return ordenes


def buscar_orden(cliente, orden_id, sesion=None):
    """La orden con sus entradas. Si viene del checkout (sesion), tiene que ser de esa sesión."""
    with conectar() as conn:
        orden = conn.execute(DATOS_ORDEN + "WHERE o.id = %s AND o.cliente = %s", (orden_id, cliente)).fetchone()
        if orden is None:
            raise HTTPException(404, "No existe esa orden")
        if sesion is not None:
            de_la_sesion = conn.execute("SELECT sesion_id FROM ordenes WHERE id = %s", (orden_id,)).fetchone()
            if de_la_sesion["sesion_id"] != sesion:
                raise HTTPException(403, "El checkout solo puede ver la compra de su propia sesión")
        return agregar_entradas(conn, [orden])[0]


def ordenes_de_usuario(cliente, usuario_externo):
    with conectar() as conn:
        ordenes = conn.execute(
            DATOS_ORDEN + "WHERE o.cliente = %s AND o.usuario_externo = %s ORDER BY o.creada DESC",
            (cliente, usuario_externo),
        ).fetchall()
        return agregar_entradas(conn, ordenes)


def estado_entrada(cliente, entrada_id):
    with conectar() as conn:
        fila = conn.execute("SELECT id, estado FROM entradas WHERE id = %s AND cliente = %s",
                            (entrada_id, cliente)).fetchone()
    if fila is None:
        raise HTTPException(404, "No existe esa entrada")
    return fila


def ventas(cliente):
    """Para el panel del cliente: cómo viene la venta de cada función y las últimas compras."""
    with conectar() as conn:
        funciones = conn.execute(
            "SELECT f.id AS funcion_id, f.evento, f.lugar, f.fecha, "
            "count(*) FILTER (WHERE b.estado = 'vendida') AS vendidas, "
            "count(*) FILTER (WHERE b.estado = 'reservada' AND b.vence >= now()) AS reservadas, "
            "count(*) FILTER (WHERE b.estado = 'libre' OR (b.estado = 'reservada' AND b.vence < now())) AS libres, "
            "COALESCE(sum(b.precio) FILTER (WHERE b.estado = 'vendida'), 0)::int AS recaudado "
            "FROM funciones f JOIN butacas b ON b.funcion_id = f.id "
            "WHERE f.cliente = %s GROUP BY f.id ORDER BY f.fecha", (cliente,)).fetchall()
        ultimas = conn.execute(
            DATOS_ORDEN + "WHERE o.cliente = %s ORDER BY o.creada DESC LIMIT 10", (cliente,)).fetchall()
        for funcion in funciones:
            funcion["fila"] = fila.resumen(conn, funcion["funcion_id"])  # Entrega 6
    return {"funciones": funciones, "ordenes": ultimas}


def compra_de_la_sesion(sesion_id):
    """Para el checkout: la reserva que la sesión tiene abierta y la orden, si ya compró."""
    with conectar() as conn:
        reserva = conn.execute(
            DATOS_RESERVA + "WHERE r.sesion_id = %s AND r.estado = 'activa' AND r.vence > now() "
            "ORDER BY r.creada DESC LIMIT 1", (sesion_id,)
        ).fetchone()
        orden = conn.execute(
            DATOS_ORDEN + "WHERE o.sesion_id = %s ORDER BY o.creada DESC LIMIT 1", (sesion_id,)
        ).fetchone()
        if orden:
            agregar_entradas(conn, [orden])
    return reserva, orden
