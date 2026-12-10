"""Avisos al sistema de cada cliente (webhooks), Entrega 6.

Cuando pasa algo con una compra le avisamos al sistema del cliente con un POST a la
URL que nos dio: una orden confirmada, una reserva que venció sin pagarse o un pago
que se devolvió. Así el teatro o el club se entera aunque la persona nunca vuelva a
su sitio (por ejemplo, si la pasarela confirmó el pago después).

- Cada aviso va firmado con el secreto de ese cliente: X-TicketStar-Firma:
  t=<hora>,v1=<HMAC-SHA256 de "<hora>.<cuerpo>">. El cliente verifica la firma y la
  hora, y así sabe que el aviso es nuestro y que no es uno viejo reenviado.
- Si el cliente no contesta 2xx, se reintenta con una espera cada vez más larga
  (1, 2, 4, 8... segundos, hasta 5 minutos). Después de 10 intentos queda "fallido".
- El aviso lleva un id: si llega dos veces (porque contestó tarde), el cliente lo
  reconoce y no lo procesa de nuevo.

Los avisos llegan de RabbitMQ a la cola "avisos-clientes" y se guardan en la base
antes de confirmarle a RabbitMQ; un hilo aparte los va entregando.
"""
import hashlib
import hmac
import json
import os
import time
import uuid
from datetime import datetime, timezone

import httpx
import pika
import psycopg

from comun import tls

EXCHANGE = "ticketstar"
COLA = "avisos-clientes"
TIPOS = ["orden.confirmada", "reserva.vencida", "pago.reembolsado"]
MAX_INTENTOS = 10

TABLAS = """
-- A dónde le avisamos a cada cliente y con qué secreto firmamos
CREATE TABLE IF NOT EXISTS notificaciones.destinos (
    cliente TEXT PRIMARY KEY,
    url     TEXT NOT NULL,
    secreto TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notificaciones.avisos_clientes (
    id           UUID PRIMARY KEY,
    mensaje_id   TEXT NOT NULL UNIQUE,
    cliente      TEXT NOT NULL,
    tipo         TEXT NOT NULL,
    cuerpo       TEXT NOT NULL,
    estado       TEXT NOT NULL DEFAULT 'pendiente' CHECK (estado IN ('pendiente', 'entregado', 'fallido')),
    intentos     INT NOT NULL DEFAULT 0,
    proximo      TIMESTAMPTZ NOT NULL DEFAULT now(),
    ultimo_error TEXT,
    creado       TIMESTAMPTZ NOT NULL DEFAULT now(),
    entregado    TIMESTAMPTZ
);
"""

# Los dos clientes de la demo. En Docker los sitios están en la red pública con su nombre.
DESTINOS_DEMO = [
    ("teatro-avenida", os.environ.get("WEBHOOK_TEATRO", "https://teatro-avenida:3000/webhooks/ticketstar"),
     os.environ.get("SECRETO_WEBHOOK_TEATRO", "whts_teatro_2b7f4c9e")),
    ("club-atletico", os.environ.get("WEBHOOK_CLUB", "https://club-atletico:3000/webhooks/ticketstar"),
     os.environ.get("SECRETO_WEBHOOK_CLUB", "whts_club_8d1e6a35")),
]


def preparar(conn):
    conn.execute(TABLAS)
    for cliente, url, secreto in DESTINOS_DEMO:
        conn.execute("INSERT INTO destinos VALUES (%s, %s, %s) ON CONFLICT (cliente) "
                     "DO UPDATE SET url = EXCLUDED.url, secreto = EXCLUDED.secreto", (cliente, url, secreto))


def firmar(secreto, cuerpo, ahora=None):
    t = str(int(ahora or time.time()))
    return f"t={t},v1={hmac.new(secreto.encode(), t.encode() + b'.' + cuerpo, hashlib.sha256).hexdigest()}"


# --------------------------------------------------------------------------- de la cola a la base
def guardar(conectar, mensaje_id, tipo, datos):
    aviso_id = uuid.uuid4()
    cuerpo = json.dumps({"id": str(aviso_id), "tipo": tipo, "creado": datetime.now(timezone.utc).isoformat(),
                         "datos": datos}, ensure_ascii=False)
    with conectar() as conn:
        if conn.execute("SELECT 1 FROM destinos WHERE cliente = %s", (datos["cliente"],)).fetchone() is None:
            print(f"{datos['cliente']} no tiene URL para avisos, no se le avisa {tipo}", flush=True)
            return
        # mensaje_id es UNIQUE: si RabbitMQ entrega el mismo aviso dos veces, se guarda una sola
        conn.execute("INSERT INTO avisos_clientes (id, mensaje_id, cliente, tipo, cuerpo) "
                     "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (mensaje_id) DO NOTHING",
                     (aviso_id, mensaje_id, datos["cliente"], tipo, cuerpo))


def escuchar(conectar):
    conexion = pika.BlockingConnection(tls.parametros_rabbit(os.environ.get(
        "RABBITMQ_URL", "amqps://ticketstar:ticketstar@rabbitmq:5671/")))
    canal = conexion.channel()
    canal.exchange_declare(EXCHANGE, exchange_type="topic", durable=True)
    canal.queue_declare(COLA, durable=True)
    for tipo in TIPOS:
        canal.queue_bind(COLA, EXCHANGE, routing_key=tipo)
    canal.basic_qos(prefetch_count=10)

    def al_recibir(canal, entrega, propiedades, cuerpo):
        mensaje_id = propiedades.message_id or f"sin-id-{entrega.delivery_tag}"
        try:
            guardar(conectar, mensaje_id, entrega.routing_key, json.loads(cuerpo))
        except (ValueError, KeyError, TypeError):
            print(f"Aviso {mensaje_id} descartado, viene mal armado", flush=True)
        except psycopg.OperationalError:
            time.sleep(3)
            canal.basic_nack(entrega.delivery_tag, requeue=True)
            return
        canal.basic_ack(entrega.delivery_tag)

    canal.basic_consume(COLA, al_recibir)
    print("Escuchando la cola de avisos a los clientes", flush=True)
    canal.start_consuming()


def escuchar_siempre(conectar):
    while True:
        try:
            escuchar(conectar)
        except (pika.exceptions.AMQPError, OSError):
            time.sleep(3)


# --------------------------------------------------------------------------- de la base al cliente
def entregar_uno(conectar, http, aviso_id):
    with conectar() as conn:
        # Cada aviso en su propia transacción; SKIP LOCKED por si hay más de un repartidor
        aviso = conn.execute(
            "SELECT a.id, a.tipo, a.cuerpo, a.intentos, d.url, d.secreto FROM avisos_clientes a "
            "JOIN destinos d USING (cliente) WHERE a.id = %s AND a.estado = 'pendiente' "
            "FOR UPDATE OF a SKIP LOCKED", (aviso_id,)).fetchone()
        if aviso is None:
            return
        aviso_id, tipo, cuerpo, intentos, url, secreto = aviso
        cuerpo = cuerpo.encode()
        try:
            respuesta = http.post(url, content=cuerpo, headers={
                "Content-Type": "application/json", "X-TicketStar-Evento": tipo,
                "X-TicketStar-Firma": firmar(secreto, cuerpo)})
            error = None if respuesta.is_success else f"respondió {respuesta.status_code}"
        except httpx.HTTPError as e:
            error = type(e).__name__
        if error is None:
            conn.execute("UPDATE avisos_clientes SET estado = 'entregado', entregado = now(), "
                         "intentos = intentos + 1, ultimo_error = NULL WHERE id = %s", (aviso_id,))
        elif intentos + 1 >= MAX_INTENTOS:
            conn.execute("UPDATE avisos_clientes SET estado = 'fallido', intentos = intentos + 1, "
                         "ultimo_error = %s WHERE id = %s", (error, aviso_id))
            print(f"aviso {tipo} a {url} fallido después de {MAX_INTENTOS} intentos ({error})", flush=True)
        else:
            espera = min(2 ** intentos, 300)
            conn.execute("UPDATE avisos_clientes SET intentos = intentos + 1, ultimo_error = %s, "
                         "proximo = now() + make_interval(secs => %s) WHERE id = %s", (error, espera, aviso_id))
            print(f"aviso {tipo} a {url} falló ({error}), reintento en {espera} s", flush=True)


def repartir(conectar):
    """Hilo que entrega los avisos pendientes cuyo momento ya llegó."""
    with httpx.Client(verify=tls.contexto(), timeout=5) as http:
        while True:
            try:
                with conectar() as conn:
                    pendientes = conn.execute(
                        "SELECT id FROM avisos_clientes WHERE estado = 'pendiente' AND proximo <= now() "
                        "ORDER BY creado LIMIT 50").fetchall()
                for (aviso_id,) in pendientes:
                    entregar_uno(conectar, http, aviso_id)
            except psycopg.OperationalError:
                pass
            except Exception as error:
                print("error repartiendo avisos:", error, flush=True)
            time.sleep(1)
