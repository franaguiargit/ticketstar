"""Cifrado en tránsito (Entrega 5): que todo vaya por TLS y que se verifique con quién se habla.

Las primeras pruebas miran el gateway desde afuera, como lo ve un cliente. Las
marcadas con `solo_local` miran adentro (servicios, Postgres, RabbitMQ, mail):
en Docker eso no se ve desde la máquina, que es justamente la idea, así que
corren solo en el entorno sin Docker (TICKETSTAR_ENTORNO=local).
"""
import datetime
import http.server
import os
import smtplib
import socket
import ssl
import threading
import urllib.request

import pytest

from ayuda import CA, CONSUL, GATEWAY, PUERTO, PUERTO_HTTP, contexto_tls

LOCAL = os.environ.get("TICKETSTAR_ENTORNO") == "local"
solo_local = pytest.mark.skipif(not LOCAL, reason="mira la red interna: solo en el entorno sin Docker")
HOST_TEATRO = "teatro-avenida.ticketstar.localhost"


def apreton(nombre, contexto, puerto=int(PUERTO)):
    """Hace el saludo TLS con el gateway y devuelve (versión, certificado)."""
    with socket.create_connection(("127.0.0.1", puerto), timeout=5) as crudo:
        with contexto.wrap_socket(crudo, server_hostname=nombre) as tls:
            return tls.version(), tls.getpeercert()


def test_el_gateway_tiene_un_certificado_valido_para_cada_cliente():
    for nombre in (HOST_TEATRO, "club-atletico.ticketstar.localhost"):
        version, cert = apreton(nombre, contexto_tls())
        assert version in ("TLSv1.2", "TLSv1.3")
        nombres = [valor for tipo, valor in cert["subjectAltName"] if tipo == "DNS"]
        assert "*.ticketstar.localhost" in nombres


def test_si_el_nombre_no_coincide_la_conexion_se_corta():
    # Es lo que pasaría si alguien nos redirige a otro servidor con nuestro certificado
    with pytest.raises(ssl.SSLCertVerificationError):
        apreton("otro-sitio.example", contexto_tls())


def test_sin_nuestra_ca_el_certificado_no_se_acepta():
    # Un cliente que solo confía en las CA públicas no acepta el de desarrollo:
    # en producción el gateway tendría uno de Let's Encrypt
    sin_ca = ssl.create_default_context()
    sin_ca.load_default_certs()
    with pytest.raises(ssl.SSLCertVerificationError):
        apreton(HOST_TEATRO, sin_ca)


def test_no_acepta_versiones_viejas_de_tls():
    viejo = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    viejo.check_hostname, viejo.verify_mode = False, ssl.CERT_NONE
    try:
        viejo.minimum_version = ssl.TLSVersion.TLSv1
        viejo.maximum_version = ssl.TLSVersion.TLSv1_1
        viejo.set_ciphers("DEFAULT:@SECLEVEL=0")
    except (ValueError, ssl.SSLError):
        pytest.skip("este Python no puede ofrecer TLS 1.1")
    with pytest.raises(ssl.SSLError) as error:
        apreton(HOST_TEATRO, viejo)
    if "NO_PROTOCOLS_AVAILABLE" in str(error.value):
        pytest.skip("este OpenSSL no puede ofrecer TLS 1.1")


def test_el_puerto_80_redirige_a_https():
    pedido = urllib.request.Request(f"http://127.0.0.1:{PUERTO_HTTP}/v1/eventos", headers={"Host": HOST_TEATRO})

    class SinSeguir(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    with pytest.raises(urllib.error.HTTPError) as respuesta:
        urllib.request.build_opener(SinSeguir).open(pedido, timeout=5)
    assert respuesta.value.code == 301
    assert respuesta.value.headers["Location"].startswith(f"https://{HOST_TEATRO}")


def test_el_navegador_queda_obligado_a_usar_https(teatro):
    respuesta = teatro.get("/v1/eventos")
    assert respuesta.status == 200
    assert "max-age=" in respuesta.headers["strict-transport-security"]
    assert respuesta.headers["x-frame-options"] == "DENY"


# --------------------------------------------------------------------------- adentro
@solo_local
def test_los_servicios_no_atienden_sin_tls():
    import httpx

    with pytest.raises(httpx.HTTPError):
        httpx.get("http://127.0.1.1:8000/salud", timeout=3)
    # Y por HTTPS sí, verificando el certificado con el nombre de Consul
    with httpx.Client(verify=contexto_tls()) as http:
        respuesta = http.get("https://127.0.1.1:8000/salud", extensions={"sni_hostname": "eventos.service.consul"})
    assert respuesta.json()["estado"] == "ok"


@solo_local
def test_postgres_rechaza_conexiones_sin_cifrar():
    import psycopg

    with pytest.raises(psycopg.OperationalError) as error:
        psycopg.connect("postgresql://ticketstar:ticketstar@127.0.0.1:55432/ticketstar?sslmode=disable",
                        connect_timeout=3)
    assert "no encryption" in str(error.value)
    with psycopg.connect(f"postgresql://ticketstar:ticketstar@127.0.0.1:55432/ticketstar"
                         f"?sslmode=verify-full&sslrootcert={CA}", connect_timeout=3) as conn:
        assert conn.execute("SELECT ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid()").fetchone()[0] is True


@solo_local
def test_rabbitmq_solo_escucha_con_tls():
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", 5672), timeout=2).close()
    version, _ = apreton("rabbitmq", contexto_tls(), puerto=5671)
    assert version in ("TLSv1.2", "TLSv1.3")


@solo_local
def test_el_servidor_de_mail_exige_starttls():
    with smtplib.SMTP("127.0.0.1", 1025, timeout=5) as smtp:
        with pytest.raises(smtplib.SMTPException):
            smtp.sendmail("prueba@example.com", ["nadie@example.com"], "Subject: sin cifrar\n\nhola")


def _certificado_trucho(directorio):
    """Un certificado para eventos.service.consul, pero firmado por el atacante y no por nuestra CA."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    clave = ec.generate_private_key(ec.SECP256R1())
    nombre = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "eventos.service.consul")])
    ahora = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(nombre).issuer_name(nombre).public_key(clave.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(ahora - datetime.timedelta(days=1))
            .not_valid_after(ahora + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("eventos.service.consul")]), critical=False)
            .sign(clave, hashes.SHA256()))
    (directorio / "trucho.crt").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (directorio / "trucho.key").write_bytes(clave.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return directorio / "trucho.crt", directorio / "trucho.key"


@solo_local
def test_un_impostor_anotado_en_consul_no_recibe_ningun_pedido(tmp_path, teatro):
    """Alguien de la red interna anota en Consul un "eventos" propio, con un certificado que no
    firmó nuestra CA. El gateway y órdenes lo encuentran en Consul, pero al verificar el
    certificado cortan la conexión antes de mandarle nada, y siguen con la instancia real."""
    import httpx

    recibidos = []

    class Impostor(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            recibidos.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"eventos": []}')

        def log_message(self, *args):
            pass

    cert, clave = _certificado_trucho(tmp_path)
    servidor = http.server.ThreadingHTTPServer(("127.0.9.9", 8000), Impostor)
    contexto = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    contexto.load_cert_chain(cert, clave)
    servidor.socket = contexto.wrap_socket(servidor.socket, server_side=True)
    threading.Thread(target=servidor.serve_forever, daemon=True).start()

    consul = httpx.Client(base_url=CONSUL, verify=contexto_tls(), timeout=5)
    consul.put("/v1/agent/service/register", json={
        "ID": "eventos-impostor", "Name": "eventos", "Address": "127.0.9.9", "Port": 8000}).raise_for_status()
    try:
        anotados = consul.get("/v1/health/service/eventos", params={"passing": "true"}).json()
        assert "127.0.9.9" in [s["Service"]["Address"] for s in anotados]

        # El gateway: 20 pedidos, todos bien, ninguno al impostor
        for _ in range(20):
            assert teatro.get("/v1/eventos").status == 200

        # Órdenes (comun.consul.llamar): la misma verificación del lado de los servicios
        os.environ["CONSUL_URL"] = CONSUL
        os.environ["CERTS"] = os.path.dirname(CA)
        import sys
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "servicios"))
        from comun import consul as descubrimiento
        for _ in range(10):
            assert descubrimiento.llamar("eventos", "GET", "/salud").json()["servicio"] == "eventos"

        assert recibidos == [], f"el impostor recibió pedidos: {recibidos}"
    finally:
        consul.put("/v1/agent/service/deregister/eventos-impostor")
        servidor.shutdown()
