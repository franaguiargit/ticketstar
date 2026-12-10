"""Cifrado en tránsito (Entrega 5): todo lo que sale de un servicio va por TLS.

Los certificados los genera seguridad/certificados.py con una CA propia. Cada
servicio confía solamente en esa CA para hablar con los demás, y verifica el
nombre del otro lado: si alguien se mete en el medio con otro certificado, la
conexión se corta.
"""
import functools
import os
import ssl
import urllib.parse

CARPETA = os.environ.get("CERTS", "/certs")
CA = os.path.join(CARPETA, "ca.crt")


@functools.cache
def contexto():
    """Contexto TLS para conectarse a otro componente, verificando su certificado con nuestra CA."""
    ctx = ssl.create_default_context(cafile=CA)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def parametros_rabbit(url):
    """Parámetros de pika para RABBITMQ_URL. Si es amqps://, la conexión va cifrada y verificada."""
    import pika

    parametros = pika.URLParameters(url)
    partes = urllib.parse.urlsplit(url)
    if partes.scheme == "amqps":
        parametros.ssl_options = pika.SSLOptions(contexto(), server_hostname=partes.hostname)
    return parametros
