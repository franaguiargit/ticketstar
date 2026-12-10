"""La compra por la forma B (solo API), en el sitio del Club Atlético.

En la forma B la persona nunca sale del sitio del club: el club dibuja sus
propias ubicaciones y su paso de pago, y le habla a TicketStar por la API. El
sitio del club se escribió solo con el contrato, así que si esto anda es porque
el contrato alcanza para integrarse sin preguntarnos nada.
"""
import re

import pytest
from playwright.sync_api import expect

from ayuda import SITIO_CLUB, esperar_mail


@pytest.fixture
def pedidos_del_navegador(page):
    """Todas las direcciones que pide el navegador durante la prueba."""
    urls = []
    page.on("request", lambda pedido: urls.append(pedido.url))
    return urls


def elegir_libres(page, cuantas, sector=None):
    lugares = page.locator(".ubicacion:has(input:not([disabled]))")
    if sector:
        # Las filas del sector vienen después de su título: buscamos por el title (Sector-Fila-Número)
        lugares = page.locator(f'.ubicacion[title^="{sector}-"]:has(input:not([disabled]))')
    codigos = []
    for i in range(cuantas):
        lugar = lugares.nth(i)
        codigos.append(lugar.get_attribute("title"))
        lugar.click()
    return codigos


def test_compra_completa_sin_salir_del_club(page, api, club, teatro, pedidos_del_navegador):
    page.goto(SITIO_CLUB)
    expect(page.get_by_role("heading", name="Final del torneo")).to_be_visible()
    expect(page.get_by_text("Hamlet")).to_have_count(0)  # eso es del teatro

    page.locator(".evento", has_text="Final del torneo").get_by_role("link", name="Elegir ubicación").click()
    expect(page.get_by_role("heading", name="Final del torneo")).to_be_visible()
    codigos = elegir_libres(page, 2, sector="Preferencial")
    page.get_by_role("button", name="Reservar las ubicaciones").click()

    expect(page.get_by_role("heading", name="Tus ubicaciones están reservadas")).to_be_visible()
    expect(page.locator("#ubicaciones")).to_have_text(", ".join(sorted(codigos)))
    expect(page.locator("#total")).to_have_text("$60.000")

    page.get_by_role("button", name="Pagar con la tarjeta del socio").click()
    expect(page).to_have_url(re.compile(r"/mis-entradas\?compra="))
    aviso = page.locator(".ok")
    expect(aviso).to_contain_text("está confirmada")
    codigo_compra = re.search(r"compra (\w+)", aviso.inner_text()).group(1)
    expect(page.locator(".compra", has_text=codigo_compra)).to_contain_text(codigos[0])

    # El mail también sale para las compras de la forma B, con el nombre del club
    mail = esperar_mail(api, codigo_compra)
    assert mail["To"][0]["Address"] == "martin@example.com"
    assert mail["From"]["Name"] == "Club Atlético"

    # La persona nunca estuvo en TicketStar: el navegador solo habló con el sitio del club
    afuera = [url for url in pedidos_del_navegador if not url.startswith(SITIO_CLUB)]
    assert afuera == [], f"El navegador salió del sitio del club: {afuera[:3]}"

    # Y la compra es del club: desde el subdominio del teatro no existe
    orden = next(o for o in club.get("/v1/ordenes?usuario_externo=socio-77").json()["ordenes"]
                 if o["codigo"] == codigo_compra)
    assert teatro.get(f"/v1/ordenes/{orden['id']}").status == 404
    assert teatro.get("/v1/ordenes?usuario_externo=socio-77").json()["ordenes"] == []


def test_si_otro_se_lleva_la_ubicacion_el_club_lo_avisa(page, club):
    page.goto(SITIO_CLUB)
    page.locator(".evento", has_text="Recital de verano").get_by_role("link", name="Elegir ubicación").click()
    funcion_id = int(page.locator('input[name="funcion_id"]').input_value())
    [codigo] = elegir_libres(page, 1)

    # Mientras la persona mira el mapa, otra compra (por la API) se lleva esa ubicación
    otra = club.reservar(club.abrir_sesion("socio-apurado"), funcion_id, [codigo])
    assert otra.status == 201

    page.get_by_role("button", name="Reservar las ubicaciones").click()
    expect(page.locator("#error")).to_contain_text(codigo)
    expect(page.locator(f'.ubicacion[title="{codigo}"] input')).to_be_disabled()
    club.delete(f"/v1/reservas/{otra.json()['id']}")


def test_cancelar_suelta_las_ubicaciones(page, club):
    page.goto(SITIO_CLUB)
    page.locator(".evento", has_text="Recital de verano").get_by_role("link", name="Elegir ubicación").click()
    funcion_id = int(page.locator('input[name="funcion_id"]').input_value())
    [codigo] = elegir_libres(page, 1)
    page.get_by_role("button", name="Reservar las ubicaciones").click()
    assert club.butacas(funcion_id)[codigo] == "reservada"

    page.get_by_role("button", name="Cancelar").click()
    expect(page.locator(f'.ubicacion[title="{codigo}"] input')).to_be_enabled()
    assert club.butacas(funcion_id)[codigo] == "libre"


def test_mas_de_seis_ubicaciones_no_se_puede(page):
    page.goto(SITIO_CLUB)
    page.locator(".evento", has_text="Recital de verano").get_by_role("link", name="Elegir ubicación").click()
    elegir_libres(page, 7)
    page.get_by_role("button", name="Reservar las ubicaciones").click()
    # El límite lo pone TicketStar (422) y el club muestra el mensaje
    expect(page.locator("#error")).to_be_visible()
    expect(page.locator(".ubicacion input:checked")).to_have_count(0)
