"""Facturación (Entrega 6): lo que le cobramos a cada cliente por las entradas que vende.

Facturación escucha las compras confirmadas por RabbitMQ y las suma con la tarifa por
entrada de cada cliente (teatro $350, club $250). El admin lo ve en su panel.
"""
from playwright.sync_api import Page, expect

from ayuda import SUFIJO, Panel, comprar, esperar, ingresar_panel
from test_avisos import facturado

TARIFA = {"teatro-avenida": 350, "club-atletico": 250}


def test_cada_compra_se_suma_a_la_facturacion_de_su_cliente(teatro, club):
    panel_teatro, panel_club = Panel("teatro-avenida", "admin"), Panel("club-atletico", "admin")
    antes_teatro, antes_club = facturado(panel_teatro), facturado(panel_club)

    comprar(teatro, 3, "socio-facturacion")

    esperado = (antes_teatro[0] + 3, antes_teatro[1] + 3 * TARIFA["teatro-avenida"])
    _, tardo = esperar(lambda: facturado(panel_teatro) == esperado, 15, "que se sume la compra a la facturación")
    print(f"la compra se sumó a la facturación en {tardo:.1f} s")
    # Lo del teatro no se le factura al club
    assert facturado(panel_club) == antes_club


def test_el_admin_ve_lo_que_le_facturamos_en_el_panel(page: Page):
    ingresar_panel(page, "club-atletico", "admin")
    expect(page.locator("#facturacion")).to_contain_text("Cargo por servicio: $250 por entrada")
    expect(page.locator("#facturacion")).to_contain_text("Total a facturar")


def test_la_facturacion_es_solo_para_el_admin(page: Page):
    ingresar_panel(page, "teatro-avenida", "puerta")
    page.wait_for_url("**/panel/puerta")
    respuesta = page.goto(f"https://teatro-avenida.ticketstar.localhost{SUFIJO}/panel/ventas")
    assert respuesta.status == 403
    expect(page.locator("#facturacion")).to_have_count(0)
