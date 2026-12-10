"""Autenticación y autorización de la API (Entrega 5).

Las credenciales de la API son dos: la clave del sistema del cliente y el token de
nuestro checkout. Acá se prueba que cada una pueda hacer solo lo suyo, y que no se
puedan falsificar.
"""
import json
import pathlib
import re
import time

import jwt
import pytest

from ayuda import CA, Cliente

CLAVE_TOKENS = pathlib.Path(CA).with_name("clave-tokens.txt")


def token_del_checkout(teatro, sesion):
    """El token que nuestro checkout le da al navegador (está en los datos de la página)."""
    html = teatro.get(f"/checkout/{sesion['id']}").text()
    datos = json.loads(re.search(r'<script id="datos" type="application/json">(.*?)</script>', html).group(1))
    return datos["token"]


def con_token(api, nombre, token):
    cliente = Cliente(api, nombre)
    cliente.clave = token
    return cliente


def test_el_token_del_checkout_solo_sirve_para_su_compra(api, teatro):
    sesion = teatro.abrir_sesion("socio-token")
    otra = teatro.abrir_sesion("socio-otro")
    navegador = con_token(api, "teatro-avenida", token_del_checkout(teatro, sesion))
    funcion = teatro.una_funcion()

    # Lo que necesita el checkout, sí
    assert navegador.get("/v1/eventos").status == 200
    assert navegador.get(f"/v1/funciones/{funcion}/butacas").status == 200
    assert navegador.get(f"/v1/sesiones/{sesion['id']}").status == 200
    reserva = navegador.reservar(sesion, funcion, teatro.libres(funcion, 1))
    assert reserva.status == 201

    # Lo que no: abrir sesiones, listar compras de un usuario, tocar otra sesión
    assert navegador.post("/v1/sesiones", {"usuario_externo": "x"}).status == 403
    assert navegador.get("/v1/ordenes?usuario_externo=socio-1024").status == 403
    assert navegador.get(f"/v1/sesiones/{otra['id']}").status == 403
    assert navegador.reservar(otra, funcion, teatro.libres(funcion, 1)).status == 403
    ajena = teatro.reservar(otra, funcion, teatro.libres(funcion, 1)).json()
    assert navegador.get(f"/v1/reservas/{ajena['id']}").status == 403
    assert navegador.post(f"/v1/reservas/{ajena['id']}/confirmar").status == 403
    assert navegador.delete(f"/v1/reservas/{ajena['id']}").status == 403

    # Y en el subdominio de otro cliente no vale
    assert con_token(api, "club-atletico", navegador.clave).get("/v1/eventos").status == 403
    teatro.delete(f"/v1/reservas/{ajena['id']}")
    teatro.delete(f"/v1/reservas/{reserva.json()['id']}")


def test_un_token_modificado_o_falso_no_pasa(api, teatro):
    sesion = teatro.abrir_sesion("socio-token-falso")
    token = token_del_checkout(teatro, sesion)
    cabecera, datos, firma = token.split(".")

    # Cambiar los datos (por ejemplo, ponerle otra sesión) rompe la firma
    otros = json.loads(jwt.utils.base64url_decode(datos))
    otros["ses"] = "00000000-0000-4000-8000-000000000000"
    trucho = f"{cabecera}.{jwt.utils.base64url_encode(json.dumps(otros).encode()).decode()}.{firma}"
    assert con_token(api, "teatro-avenida", trucho).get("/v1/eventos").status == 401

    # Sin firma ("alg": "none")
    sin_firma = jwt.encode({**otros}, None, algorithm="none")
    assert con_token(api, "teatro-avenida", sin_firma).get("/v1/eventos").status == 401

    # Firmado con otra clave
    otra_clave = jwt.encode({**otros}, "una-clave-que-no-es-la-nuestra-de-32-bytes", algorithm="HS256")
    assert con_token(api, "teatro-avenida", otra_clave).get("/v1/eventos").status == 401


@pytest.mark.skipif(not CLAVE_TOKENS.exists(), reason="hace falta la clave de desarrollo")
def test_un_token_vencido_o_de_otro_tipo_no_pasa(api, teatro):
    clave = CLAVE_TOKENS.read_text().strip()
    ahora = int(time.time())
    base = {"cli": "teatro-avenida", "ses": "00000000-0000-4000-8000-000000000000", "iss": "ticketstar-acceso"}
    vencido = jwt.encode({**base, "typ": "checkout", "iat": ahora - 120, "exp": ahora - 60}, clave, algorithm="HS256")
    assert con_token(api, "teatro-avenida", vencido).get("/v1/eventos").status == 401
    # Un token del panel (otro tipo) no sirve para la API
    del_panel = jwt.encode({"uid": 1, "cli": "teatro-avenida", "rol": "admin", "iss": "ticketstar-acceso",
                            "typ": "panel", "iat": ahora, "exp": ahora + 60}, clave, algorithm="HS256")
    assert con_token(api, "teatro-avenida", del_panel).get("/v1/eventos").status == 401


def test_los_headers_internos_no_se_pueden_falsificar(teatro):
    # Mandar X-Credencial a mano, sin clave, no sirve: el gateway la pisa con lo que dice acceso
    assert teatro.get("/v1/eventos", headers={"Authorization": "", "X-Credencial": "sistema"}).status == 401
    # Y X-Cliente lo pone el gateway según el subdominio: con la clave del teatro se ve el teatro
    cartelera = teatro.get("/v1/eventos", headers={"X-Cliente": "club-atletico"}).json()
    assert cartelera["cliente"] == "teatro-avenida"


def test_las_rutas_internas_no_se_publican(teatro):
    for ruta in ("/interno/autorizar", "/interno/ventas?cliente=teatro-avenida", "/_autorizar"):
        assert teatro.get(ruta).status == 404, ruta


def test_una_clave_revocada_deja_de_andar(page, api):
    """El administrador crea una clave nueva desde el panel, se usa, la revoca y deja de servir."""
    from ayuda import ingresar_panel

    ingresar_panel(page, "teatro-avenida", "admin")
    page.goto(page.url.split("/panel")[0] + "/panel/claves")
    page.click("#nueva-clave")
    clave = page.text_content("#clave-nueva").strip()
    assert clave.startswith("tsk_teatro_")
    nueva = Cliente(api, "teatro-avenida", clave)
    assert nueva.get("/v1/eventos").status == 200

    prefijo = clave[:18]
    page.locator("#claves tr", has_text=prefijo).locator("button").click()
    assert "revocada" in page.locator("#claves tr", has_text=prefijo).text_content()
    # Cada instancia de acceso guarda las claves 10 segundos como mucho
    limite = time.time() + 15
    while nueva.get("/v1/eventos").status != 401:
        assert time.time() < limite, "la clave revocada siguió andando más de 15 segundos"
        time.sleep(1)
