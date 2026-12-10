"""Servicio de notificaciones de TicketStar.

No tiene API: es un proceso que escucha una cola de RabbitMQ y, por cada orden
confirmada, le manda a la persona el mail con sus entradas. Desde la Entrega 6
también le avisa al sistema de cada cliente (webhooks firmados, avisos_clientes.py).

Es asíncrono porque nadie está mirando la pantalla esperando el mail. Si este
servicio está apagado, los avisos se juntan en la cola y se mandan cuando vuelve.
"""
import io
import json
import os
import smtplib
import threading
import time
from email.message import EmailMessage
from html import escape

import segno

import pika
import psycopg

from comun import base as base_comun
from comun import tls

from . import avisos_clientes

DATABASE_URL = os.environ.get(
    "DATABASE_URL", "postgresql://ticketstar:ticketstar@localhost:5432/ticketstar"
)
RABBITMQ_URL = os.environ.get("RABBITMQ_URL", "amqps://ticketstar:ticketstar@rabbitmq:5671/")
SMTP_HOST = os.environ.get("SMTP_HOST", "mail")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "1025"))
REMITENTE = os.environ.get("REMITENTE", "entradas@ticketstar.example")

# Lo que escuchamos está en el contrato contratos/mensajes.v1.yaml
EXCHANGE = "ticketstar"
COLA = "notificaciones"
AVISO = "orden.confirmada"

TABLAS = """
CREATE SCHEMA IF NOT EXISTS notificaciones;

-- Los avisos que ya procesamos. RabbitMQ puede entregar el mismo aviso más de
-- una vez, y con esto no mandamos el mail repetido.
CREATE TABLE IF NOT EXISTS notificaciones.enviados (
    mensaje_id   TEXT PRIMARY KEY,
    tipo         TEXT NOT NULL,
    cliente      TEXT NOT NULL,
    destinatario TEXT,
    asunto       TEXT NOT NULL,
    enviado      TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""


def conectar():
    return base_comun.conectar(DATABASE_URL, connect_timeout=3, options="-c search_path=notificaciones")


def esperar_base(intentos=30):
    for intento in range(1, intentos + 1):
        try:
            with conectar() as conn:
                conn.execute("SELECT pg_advisory_xact_lock(1003)")
                conn.execute(TABLAS)
                avisos_clientes.preparar(conn)
                return
        except psycopg.OperationalError:
            print(f"Esperando a la base ({intento}/{intentos})...", flush=True)
            time.sleep(1)
    raise RuntimeError("No se pudo conectar a la base de datos")


# "2026-10-15T21:00:00" -> "15/10 a las 21:00"
def formatear_fecha(iso):
    fecha, hora = iso.split("T")
    _, mes, dia = fecha.split("-")
    return f"{dia}/{mes} a las {hora[:5]}"


def armar_mail(orden):
    mail = EmailMessage()
    mail["From"] = f"{orden['cliente_nombre']} <{REMITENTE}>"
    mail["To"] = orden["email"]
    mail["Subject"] = f"Tus entradas para {orden['evento']} (compra {orden['codigo']})"
    total = f"{orden['total']:,}".replace(",", ".")
    mail.set_content(
        f"¡Gracias por tu compra en {orden['cliente_nombre']}!\n\n"
        f"Evento: {orden['evento']}\n"
        f"Función: {formatear_fecha(orden['fecha'])}, {orden['lugar']}\n"
        f"Butacas: {', '.join(orden['butacas'])}\n"
        f"Total: ${total}\n"
        f"Código de compra: {orden['codigo']}\n\n"
        "Venta de entradas powered by TicketStar\n"
    )
    # Desde la Entrega 5 el mail trae las entradas: un QR por butaca. En la puerta lo
    # escanean y sirve una sola vez. Va como imagen adentro del mail y, por si el programa
    # de mail no muestra imágenes, también el código en texto.
    entradas = orden.get("entradas") or []
    if entradas:
        bloques = []
        for i, entrada in enumerate(entradas):
            bloques.append(f'<div style="display:inline-block;text-align:center;margin:8px">'
                           f'<img src="cid:qr{i}" alt="QR de la entrada" width="180"><br>'
                           f'<b>{escape(entrada["butaca"])}</b></div>')
        mail.add_alternative(
            f"<p>¡Gracias por tu compra en {escape(orden['cliente_nombre'])}!</p>"
            f"<p><b>{escape(orden['evento'])}</b><br>{escape(formatear_fecha(orden['fecha']))}, "
            f"{escape(orden['lugar'])}<br>Total: ${total} · Compra {escape(orden['codigo'])}</p>"
            f"<p>Tus entradas (mostrá el QR en la puerta, cada uno sirve una sola vez):</p>"
            + "".join(bloques) +
            "<p style='color:#888;font-size:12px'>Venta de entradas powered by TicketStar</p>",
            subtype="html")
        parte_html = mail.get_payload()[1]
        for i, entrada in enumerate(entradas):
            png = io.BytesIO()
            segno.make(entrada["codigo"], error="m").save(png, kind="png", scale=5, border=2)
            parte_html.add_related(png.getvalue(), maintype="image", subtype="png", cid=f"<qr{i}>",
                                   filename=f"entrada-{entrada['butaca']}.png")
    return mail


def procesar(mensaje_id, tipo, orden):
    """Manda el mail de una orden, salvo que ese aviso ya lo hayamos procesado antes."""
    mail = armar_mail(orden) if orden.get("email") else None
    with conectar() as conn:
        nuevo = conn.execute(
            "INSERT INTO enviados (mensaje_id, tipo, cliente, destinatario, asunto) "
            "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (mensaje_id) DO NOTHING RETURNING mensaje_id",
            (mensaje_id, tipo, orden["cliente"], orden.get("email"),
             mail["Subject"] if mail else "(sin mail)"),
        ).fetchone()
        if nuevo is None:
            print(f"El aviso {mensaje_id} ya estaba procesado, no se manda de nuevo", flush=True)
        elif mail is None:
            print(f"La orden {orden['codigo']} no tiene mail, no se manda nada", flush=True)
        else:
            # Si el mail falla, sale por error y se deshace el INSERT de arriba
            with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=10) as smtp:
                # El mail también sale cifrado (STARTTLS), verificando el certificado del servidor
                smtp.starttls(context=tls.contexto())
                smtp.send_message(mail)
            print(f"Mail enviado a {orden['email']}: {mail['Subject']}", flush=True)


def al_recibir(canal, entrega, propiedades, cuerpo):
    mensaje_id = propiedades.message_id or f"sin-id-{entrega.delivery_tag}"
    try:
        orden = json.loads(cuerpo)
        procesar(mensaje_id, entrega.routing_key, orden)
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        # Un aviso mal armado no se arregla reintentando: lo dejamos en el log y seguimos
        print(f"Aviso {mensaje_id} descartado, viene mal armado: {error!r}", flush=True)
    except (OSError, smtplib.SMTPException, psycopg.OperationalError) as error:
        # Falló el mail o la base: no confirmamos y el aviso vuelve a la cola
        print(f"No se pudo procesar el aviso {mensaje_id} ({error!r}), se reintenta", flush=True)
        time.sleep(5)
        canal.basic_nack(entrega.delivery_tag, requeue=True)
        return
    # Recién acá le decimos a RabbitMQ que lo saque de la cola
    canal.basic_ack(entrega.delivery_tag)


def escuchar():
    conexion = pika.BlockingConnection(tls.parametros_rabbit(RABBITMQ_URL))
    canal = conexion.channel()
    canal.exchange_declare(EXCHANGE, exchange_type="topic", durable=True)
    # La cola es durable: si se reinicia RabbitMQ, los avisos pendientes no se pierden
    canal.queue_declare(COLA, durable=True)
    canal.queue_bind(COLA, EXCHANGE, routing_key=AVISO)
    canal.basic_qos(prefetch_count=1)  # de a uno por vez
    canal.basic_consume(COLA, al_recibir)
    print("Escuchando la cola de notificaciones", flush=True)
    canal.start_consuming()


if __name__ == "__main__":
    esperar_base()
    threading.Thread(target=avisos_clientes.escuchar_siempre, args=(conectar,), daemon=True).start()
    threading.Thread(target=avisos_clientes.repartir, args=(conectar,), daemon=True).start()
    while True:
        try:
            escuchar()
        except (pika.exceptions.AMQPError, OSError):
            print("RabbitMQ no está disponible, reintento en 3 segundos", flush=True)
            time.sleep(3)
