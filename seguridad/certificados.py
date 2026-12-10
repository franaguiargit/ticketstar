"""Genera los certificados TLS de desarrollo (Entrega 5).

Arma una autoridad certificante propia ("TicketStar CA de desarrollo") y con ella
firma un certificado para cada parte del sistema, con los nombres por los que la
llaman las demás. Así toda la comunicación va cifrada y cada lado puede verificar
con quién habla: el gateway verifica a los servicios, órdenes verifica a eventos,
los servicios verifican a Postgres y a RabbitMQ, y el sistema del cliente nos
verifica a nosotros.

    python seguridad/certificados.py                # crea seguridad/certs si no existe
    python seguridad/certificados.py --rehacer      # los vuelve a crear todos

En Docker lo corre el contenedor "certificados" antes de que arranque el resto.
Las claves privadas NO van al repositorio (seguridad/certs está en .gitignore).
En producción los certificados de afuera serían de una CA pública (Let's Encrypt)
y las claves estarían en un gestor de secretos, no en una carpeta.
"""
import argparse
import datetime
import ipaddress
import os
import pathlib

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

AQUI = pathlib.Path(__file__).parent

# nombre del archivo -> nombres (DNS) por los que lo llaman. Todos llevan además
# localhost y 127.0.0.1, para el entorno de prueba sin Docker.
CERTIFICADOS = {
    # Lo que ve el público y el sistema del cliente
    "gateway": ["ticketstar.localhost", "*.ticketstar.localhost", "gateway"],
    # Servicios: el gateway y los otros servicios los llaman por el nombre que da Consul
    "eventos": ["eventos", "eventos.service.consul"],
    "ordenes": ["ordenes", "ordenes.service.consul"],
    "acceso": ["acceso", "acceso.service.consul"],
    "pagos": ["pagos", "pagos.service.consul"],
    "facturacion": ["facturacion", "facturacion.service.consul"],
    # Infraestructura
    "postgres": ["postgres", "postgres-1", "postgres-2"],
    "rabbitmq": ["rabbitmq"],
    "redis": ["redis"],
    "mail": ["mail"],
    # Las IP 127.0.6.x son de los 3 servidores de Consul del entorno sin Docker
    "consul": ["consul", "consul-1", "consul-2", "consul-3", "server.dc1.consul",
               "127.0.6.1", "127.0.6.2", "127.0.6.3"],
    # Los sistemas de afuera de la demo. En la realidad cada uno tendría su propio certificado.
    "pasarela": ["pasarela", "pasarela.localhost"],
    "teatro-avenida": ["teatro-avenida", "teatro.localhost"],
    "club-atletico": ["club-atletico", "club.localhost"],
}


def _guardar_clave(clave, ruta):
    ruta.write_bytes(clave.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                         serialization.NoEncryption()))
    # Legible por el usuario de cada contenedor (rabbitmq, postgres...). Solo para desarrollo:
    # Postgres igual la copia con permisos 600 antes de usarla (ver bases/postgres/nodo.py).
    os.chmod(ruta, 0o644)


def _nombre(texto):
    return x509.Name([x509.NameAttribute(NameOID.ORGANIZATION_NAME, "TicketStar (desarrollo)"),
                      x509.NameAttribute(NameOID.COMMON_NAME, texto)])


def crear_ca(carpeta):
    clave = ec.generate_private_key(ec.SECP256R1())
    ahora = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(_nombre("TicketStar CA de desarrollo"))
        .issuer_name(_nombre("TicketStar CA de desarrollo"))
        .public_key(clave.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(ahora - datetime.timedelta(days=1))
        .not_valid_after(ahora + datetime.timedelta(days=730))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=True,
                                     content_commitment=False, key_encipherment=False, data_encipherment=False,
                                     key_agreement=False, encipher_only=False, decipher_only=False), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(clave.public_key()), critical=False)
        .sign(clave, hashes.SHA256())
    )
    _guardar_clave(clave, carpeta / "ca.key")
    (carpeta / "ca.crt").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return clave, cert


def crear_certificado(carpeta, nombre, dns, clave_ca, cert_ca):
    clave = ec.generate_private_key(ec.SECP256R1())
    ahora = datetime.datetime.now(datetime.timezone.utc)
    nombres = []
    for d in dns + ["localhost", "127.0.0.1"]:
        try:
            nombres.append(x509.IPAddress(ipaddress.ip_address(d)))
        except ValueError:
            nombres.append(x509.DNSName(d))
    cert = (
        x509.CertificateBuilder()
        .subject_name(_nombre(dns[0]))
        .issuer_name(cert_ca.subject)
        .public_key(clave.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(ahora - datetime.timedelta(days=1))
        .not_valid_after(ahora + datetime.timedelta(days=365))
        .add_extension(x509.SubjectAlternativeName(nombres), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH, ExtendedKeyUsageOID.CLIENT_AUTH]),
                       critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(clave_ca.public_key()), critical=False)
        .sign(clave_ca, hashes.SHA256())
    )
    _guardar_clave(clave, carpeta / f"{nombre}.key")
    (carpeta / f"{nombre}.crt").write_bytes(cert.public_bytes(serialization.Encoding.PEM))


def crear_secretos(carpeta):
    """Las otras dos claves del sistema, que no son certificados:

    - clave-tokens.txt: con esta firma acceso los tokens (del checkout y del panel).
      Solo la tiene acceso.
    - firma-entradas.key / .pub: par Ed25519 para el QR de las entradas. La privada
      la tiene solo órdenes (que las emite); acceso (la puerta) tiene solo la pública,
      así que puede verificar una entrada pero no inventar una.
    - consul-gossip.txt: clave con la que se cifran los mensajes entre servidores de Consul.
    """
    if not (carpeta / "clave-tokens.txt").exists():
        import secrets
        (carpeta / "clave-tokens.txt").write_text(secrets.token_urlsafe(48), encoding="ascii")
        os.chmod(carpeta / "clave-tokens.txt", 0o644)
        print("  clave-tokens.txt")
    if not (carpeta / "firma-entradas.key").exists():
        clave = ed25519.Ed25519PrivateKey.generate()
        _guardar_clave(clave, carpeta / "firma-entradas.key")
        (carpeta / "firma-entradas.pub").write_bytes(clave.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
        print("  firma-entradas.key / firma-entradas.pub")
    if not (carpeta / "consul-gossip.txt").exists():
        # Cifra el "chisme" (gossip) entre los servidores de Consul: 32 bytes en base64
        import base64
        import secrets
        clave = base64.b64encode(secrets.token_bytes(32)).decode()
        (carpeta / "consul-gossip.txt").write_text(clave, encoding="ascii")
        (carpeta / "consul-gossip.hcl").write_text(f'encrypt = "{clave}"\n', encoding="ascii")
        os.chmod(carpeta / "consul-gossip.txt", 0o644)
        os.chmod(carpeta / "consul-gossip.hcl", 0o644)
        print("  consul-gossip.txt / consul-gossip.hcl")


# Qué archivos ve cada contenedor (docker-compose monta seguridad/certs/<nombre> en /certs).
# Cada uno tiene solo lo suyo: órdenes no ve la clave de los tokens, acceso no tiene la
# clave privada de las entradas y nadie tiene la clave de la CA.
REPARTO = {
    "gateway": ["ca.crt", "gateway.crt", "gateway.key"],
    "eventos": ["ca.crt", "eventos.crt", "eventos.key"],
    "ordenes": ["ca.crt", "ordenes.crt", "ordenes.key", "firma-entradas.key"],
    "acceso": ["ca.crt", "acceso.crt", "acceso.key", "clave-tokens.txt", "firma-entradas.pub"],
    "notificaciones": ["ca.crt"],
    "pagos": ["ca.crt", "pagos.crt", "pagos.key"],
    "facturacion": ["ca.crt", "facturacion.crt", "facturacion.key"],
    "postgres": ["ca.crt", "postgres.crt", "postgres.key"],
    "rabbitmq": ["ca.crt", "rabbitmq.crt", "rabbitmq.key"],
    "redis": ["ca.crt", "redis.crt", "redis.key"],
    "consul": ["ca.crt", "consul.crt", "consul.key", "consul-gossip.hcl"],
    "mail": ["mail.crt", "mail.key"],
    "pasarela": ["ca.crt", "pasarela.crt", "pasarela.key"],
    "teatro-avenida": ["ca.crt", "teatro-avenida.crt", "teatro-avenida.key"],
    "club-atletico": ["ca.crt", "club-atletico.crt", "club-atletico.key"],
}


def repartir(carpeta):
    import shutil
    for destino, archivos in REPARTO.items():
        (carpeta / destino).mkdir(exist_ok=True)
        for archivo in archivos:
            shutil.copyfile(carpeta / archivo, carpeta / destino / archivo)
            os.chmod(carpeta / destino / archivo, 0o644)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("carpeta", nargs="?", default=str(AQUI / "certs"))
    parser.add_argument("--rehacer", action="store_true", help="borra y vuelve a crear todos los certificados")
    args = parser.parse_args()
    carpeta = pathlib.Path(args.carpeta)
    carpeta.mkdir(parents=True, exist_ok=True)

    if (carpeta / "ca.crt").exists() and not args.rehacer:
        faltan = [n for n in CERTIFICADOS if not (carpeta / f"{n}.crt").exists()]
        if not faltan:
            crear_secretos(carpeta)
            repartir(carpeta)
            print(f"Los certificados ya existen en {carpeta}")
            return
        clave_ca = serialization.load_pem_private_key((carpeta / "ca.key").read_bytes(), None)
        cert_ca = x509.load_pem_x509_certificate((carpeta / "ca.crt").read_bytes())
    else:
        clave_ca, cert_ca = crear_ca(carpeta)
        faltan = list(CERTIFICADOS)
        print("Creada la CA de desarrollo")

    for nombre in faltan:
        crear_certificado(carpeta, nombre, CERTIFICADOS[nombre], clave_ca, cert_ca)
        print(f"  {nombre}: {', '.join(CERTIFICADOS[nombre])}")
    crear_secretos(carpeta)
    repartir(carpeta)
    print(f"Listo: {carpeta}")


if __name__ == "__main__":
    main()
