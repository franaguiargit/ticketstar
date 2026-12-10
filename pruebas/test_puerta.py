"""Las entradas con QR y el control en la puerta (Entrega 5).

Escenario de la E1 "Entrar al evento": varias puertas escanean al mismo tiempo. La
primera vez la entrada es válida; la segunda dice que ya se usó, con la hora y la
puerta. Y no se puede inventar ni modificar una entrada, ni usar la de otro lugar.
"""
import base64
import json
import re
from concurrent.futures import ThreadPoolExecutor

from cryptography.hazmat.primitives.asymmetric import ed25519
from playwright.sync_api import expect

from ayuda import CASILLA, SITIO_CLUB, SITIO_TEATRO, Panel, comprar, esperar_mail, ingresar_panel, pagar_en_la_pasarela


def b64(datos):
    return base64.urlsafe_b64encode(datos).rstrip(b"=").decode()


def test_compra_en_el_checkout_y_entrada_en_la_puerta(page, browser):
    """De punta a punta: la persona compra en el sitio del teatro (forma A), le llega el
    mail con el QR, lo ve en "Mis entradas" y en la puerta la dejan pasar una sola vez."""
    page.goto(SITIO_TEATRO)
    page.locator("form button").first.click()
    expect(page.locator("#paso-elegir")).to_be_visible()
    page.locator("button.butaca.libre").last.click()
    page.click("#reservar")
    expect(page.locator("#paso-pagar")).to_be_visible()
    pagar_en_la_pasarela(page)
    expect(page.locator("#paso-listo")).to_be_visible(timeout=15000)

    # Un QR por butaca
    entradas = page.locator("#listo-entradas .entrada")
    expect(entradas).to_have_count(1)
    expect(entradas.locator("svg")).to_have_count(1)
    codigo = entradas.first.get_attribute("data-codigo")
    assert re.fullmatch(r"TS1\.[\w-]+\.[\w-]+", codigo)
    compra = page.text_content("#listo-codigo")

    # El mail trae el QR como imagen
    mail = esperar_mail(page.request, compra)
    detalle = page.request.get(f"{CASILLA}/api/v1/message/{mail['ID']}").json()
    imagenes = [a for a in detalle.get("Inline", []) + detalle.get("Attachments", [])
                if a["ContentType"] == "image/png"]
    assert len(imagenes) == 1

    # "Mis entradas" en el sitio del teatro también lo muestra
    page.goto(SITIO_TEATRO + "/mis-entradas")
    expect(page.locator(f'.entrada[data-codigo="{codigo}"] svg')).to_be_visible()

    # En la puerta: la primera vez pasa, la segunda no
    puerta = browser.new_context(ignore_https_errors=True).new_page()
    ingresar_panel(puerta, "teatro-avenida", "puerta")
    puerta.select_option("#puerta", "Puerta 2")
    puerta.fill("#codigo", codigo)
    puerta.click("#validar")
    expect(puerta.locator("#resultado")).to_have_attribute("data-estado", "valida")
    expect(puerta.locator("#resultado")).to_contain_text("Puede pasar")

    puerta.select_option("#puerta", "Puerta 3")
    puerta.fill("#codigo", codigo)
    puerta.click("#validar")
    expect(puerta.locator("#resultado")).to_have_attribute("data-estado", "usada")
    expect(puerta.locator("#resultado")).to_contain_text(re.compile(r"YA USADA: entró a las \d\d:\d\d:\d\d por Puerta 2"))


def test_varias_puertas_leen_la_misma_entrada_a_la_vez(teatro):
    """Diez lecturas de la misma entrada al mismo tiempo, desde tres puertas: pasa una sola."""
    codigo = comprar(teatro, 1, "socio-puertas")["entradas"][0]["codigo"]
    puertas = [Panel("teatro-avenida", "puerta") for _ in range(3)]
    with ThreadPoolExecutor(max_workers=10) as pool:
        resultados = list(pool.map(lambda i: puertas[i % 3].validar(codigo, f"Puerta {i % 3 + 1}"), range(10)))
    estados = [r["estado"] for r in resultados]
    assert estados.count("valida") == 1, estados
    assert estados.count("usada") == 9, estados


def test_una_entrada_modificada_o_inventada_no_pasa(teatro):
    entrada = comprar(teatro, 1, "socio-falsifica")["entradas"][0]
    puerta = Panel("teatro-avenida", "puerta")
    version, datos, firma = entrada["codigo"].split(".")

    # Cambiarle la butaca (por ejemplo, para pasar a una mejor ubicación)
    contenido = json.loads(base64.urlsafe_b64decode(datos + "=" * (-len(datos) % 4)))
    contenido["b"] = "Platea-A-1"
    cambiada = f"{version}.{b64(json.dumps(contenido).encode())}.{firma}"
    assert puerta.validar(cambiada)["estado"] == "invalida"

    # Firmada por otro (con una clave que no es la de TicketStar)
    otra_clave = ed25519.Ed25519PrivateKey.generate()
    cuerpo = f"TS1.{b64(json.dumps(contenido).encode())}"
    inventada = cuerpo + "." + b64(otra_clave.sign(cuerpo.encode()))
    assert puerta.validar(inventada)["estado"] == "invalida"

    # Cualquier texto
    assert puerta.validar("hola")["estado"] == "invalida"
    # La original sigue sirviendo (los intentos de arriba no la gastaron)
    assert puerta.validar(entrada["codigo"])["estado"] == "valida"


def test_una_entrada_del_teatro_no_sirve_en_el_club(teatro):
    codigo = comprar(teatro, 1, "socio-otro-lugar")["entradas"][0]["codigo"]
    resultado = Panel("club-atletico", "puerta").validar(codigo)
    assert resultado["estado"] == "invalida"
    assert "otro organizador" in resultado["mensaje"]


def test_cada_butaca_tiene_su_entrada(teatro):
    orden = comprar(teatro, 3, "socio-tres")
    assert sorted(e["butaca"] for e in orden["entradas"]) == sorted(orden["butacas"])
    assert len({e["codigo"] for e in orden["entradas"]}) == 3
    puerta = Panel("teatro-avenida", "puerta")
    assert [puerta.validar(e["codigo"])["estado"] for e in orden["entradas"]] == ["valida"] * 3


def test_la_compra_del_club_tambien_tiene_qr(page):
    """Forma B: el socio compra en el sitio del club y en la puerta del club lo dejan pasar."""
    page.goto(SITIO_CLUB)
    page.locator(".evento", has_text="Recital de verano").get_by_role("link", name="Elegir ubicación").click()
    page.locator(".ubicacion:has(input:not([disabled]))").last.click()
    page.locator("button", has_text="Reservar").click()
    page.locator("button", has_text="Pagar con la tarjeta del socio").click()
    expect(page.locator(".ok")).to_be_visible()
    codigo = page.locator(".compra").first.locator(".entrada").first.get_attribute("data-codigo")
    assert Panel("club-atletico", "puerta").validar(codigo)["estado"] == "valida"
