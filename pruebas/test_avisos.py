"""Avisos al sistema del cliente (webhooks firmados) y vencimiento activo (Entrega 6).

TicketStar le avisa al sitio de cada cliente cuando se confirma una compra, vence una
reserva o se devuelve un pago. Los sitios de la demo verifican la firma y muestran lo que
les llegó en /avisos (y en /avisos.json, que es lo que miran estas pruebas).
"""
import hashlib
import hmac
import json
import pathlib
import time
import uuid

import httpx
import pytest
import yaml
from jsonschema import Draft202012Validator
from playwright.sync_api import Page, expect

from ayuda import (CASILLA, SITIO_CLUB, SITIO_TEATRO, Panel, avisos_de, comprar, contexto_tls, controlar, esperar,
                   esperar_aviso, esperar_mail, sql)

CONTRATOS = pathlib.Path(__file__).resolve().parents[1] / "contratos"
MENSAJES = yaml.safe_load((CONTRATOS / "mensajes.v1.yaml").read_text(encoding="utf-8"))
API = yaml.safe_load((CONTRATOS / "api-clientes.v1.yaml").read_text(encoding="utf-8"))

# Los secretos con los que firmamos los avisos de cada cliente (los mismos que tienen sus sitios)
SECRETO_TEATRO = "whts_teatro_2b7f4c9e"
SECRETO_CLUB = "whts_club_8d1e6a35"


def cumple_contrato(aviso, mensaje):
    """El aviso tiene la forma de AvisoTicketStar (api-clientes) y sus datos la del mensaje
    de ese tipo en mensajes.v1.yaml."""
    for esquema, valor in [(API["components"]["schemas"]["AvisoTicketStar"], aviso),
                           (MENSAJES["components"]["schemas"][mensaje], aviso["datos"])]:
        errores = list(Draft202012Validator(esquema, format_checker=Draft202012Validator.FORMAT_CHECKER)
                       .iter_errors(valor))
        assert not errores, errores[0].message


def mandar_al_sitio(cuerpo, firma=None):
    """Un POST al webhook del sitio del teatro, como lo haría TicketStar (o alguien que se hace pasar)."""
    cabeceras = {"Content-Type": "application/json", "X-TicketStar-Evento": "orden.confirmada"}
    if firma:
        cabeceras["X-TicketStar-Firma"] = firma
    url = SITIO_TEATRO.replace("://localhost", "://127.0.0.1") + "/webhooks/ticketstar"
    return httpx.post(url, content=cuerpo, headers=cabeceras, verify=contexto_tls(), timeout=5)


def firmar(secreto, cuerpo, hora=None):
    t = str(int(hora or time.time()))
    return f"t={t},v1={hmac.new(secreto.encode(), t.encode() + b'.' + cuerpo, hashlib.sha256).hexdigest()}"


def nueva_reserva(cliente, usuario, cuantas=1):
    funcion = cliente.una_funcion()
    reserva = cliente.reservar(cliente.abrir_sesion(usuario), funcion, cliente.libres(funcion, cuantas))
    assert reserva.status == 201, reserva.text()
    return reserva.json()


def mails_con(api, texto):
    return [m for m in api.get(CASILLA + "/api/v1/messages?limit=200").json()["messages"] if texto in m["Subject"]]


# --------------------------------------------------------------------------- compra confirmada
def test_al_confirmar_una_compra_le_llega_el_aviso_al_sitio_del_cliente(teatro):
    orden = comprar(teatro, 2, "socio-avisos")

    aviso, tardo = esperar_aviso(SITIO_TEATRO, "orden.confirmada", "orden_id", orden["id"])
    print(f"el aviso llegó al sitio del teatro {tardo:.1f} s después de confirmar")
    cumple_contrato(aviso, "OrdenConfirmada")
    assert aviso["datos"]["codigo"] == orden["codigo"]
    assert aviso["datos"]["butacas"] == orden["butacas"]
    # Al club no le llega nada de las compras del teatro
    assert not [a for a in avisos_de(SITIO_CLUB) if a["datos"].get("orden_id") == orden["id"]]


def test_el_club_recibe_sus_avisos_firmados_con_su_secreto(club):
    orden = comprar(club, 1, "socio-avisos-club")
    aviso, _ = esperar_aviso(SITIO_CLUB, "orden.confirmada", "orden_id", orden["id"])
    assert aviso["datos"]["cliente"] == "club-atletico"


def test_el_personal_del_teatro_ve_los_avisos_en_su_sitio(page: Page, teatro):
    orden = comprar(teatro, 1, "socio-avisos-pagina")
    esperar_aviso(SITIO_TEATRO, "orden.confirmada", "orden_id", orden["id"])

    page.goto(SITIO_TEATRO)
    page.get_by_role("link", name="Avisos").click()
    fila = page.locator("tr.aviso-recibido", has_text=orden["codigo"])
    expect(fila).to_have_attribute("data-tipo", "orden.confirmada")
    expect(fila).to_contain_text("confirmada")


# --------------------------------------------------------------------------- la firma
def test_el_sitio_solo_acepta_avisos_firmados_por_ticketstar():
    aviso = {"id": str(uuid.uuid4()), "tipo": "orden.confirmada", "creado": "2026-12-10T21:00:00+00:00",
             "datos": {"orden_id": str(uuid.uuid4()), "codigo": "FALSO123", "cliente": "teatro-avenida",
                       "evento": "Hamlet", "butacas": ["Platea-A-1"]}}
    cuerpo = json.dumps(aviso).encode()

    assert mandar_al_sitio(cuerpo).status_code == 401                                     # sin firma
    assert mandar_al_sitio(cuerpo, firmar(SECRETO_CLUB, cuerpo)).status_code == 401        # secreto de otro
    assert mandar_al_sitio(cuerpo, firmar(SECRETO_TEATRO, cuerpo, time.time() - 600)).status_code == 401  # viejo
    cambiado = cuerpo.replace(b"Platea-A-1", b"Platea-A-9")
    assert mandar_al_sitio(cambiado, firmar(SECRETO_TEATRO, cuerpo)).status_code == 401    # lo cambiaron
    assert not [a for a in avisos_de(SITIO_TEATRO) if a["id"] == aviso["id"]]

    # Bien firmado entra, y si llega dos veces (un reintento) se procesa una sola
    assert mandar_al_sitio(cuerpo, firmar(SECRETO_TEATRO, cuerpo)).status_code == 200
    assert mandar_al_sitio(cuerpo, firmar(SECRETO_TEATRO, cuerpo)).status_code == 200
    assert len([a for a in avisos_de(SITIO_TEATRO) if a["id"] == aviso["id"]]) == 1


# --------------------------------------------------------------------------- vencimiento activo
def test_una_reserva_que_no_se_paga_se_suelta_sola_y_se_avisa(teatro):
    reserva = nueva_reserva(teatro, "socio-que-no-paga", 2)
    assert all(teatro.butacas(reserva["funcion_id"])[b] == "reservada" for b in reserva["butacas"])

    # En vez de esperar los 10 minutos de la reserva (más el minuto de gracia), la hacemos
    # vencer hace 2 minutos en la base
    rid = uuid.UUID(reserva["id"])
    sql(f"UPDATE ordenes.reservas SET vence = now() - interval '2 minutes' WHERE id = '{rid}';"
        f"UPDATE ordenes.butacas SET vence = now() - interval '2 minutes' WHERE reserva_id = '{rid}'")

    aviso, tardo = esperar_aviso(SITIO_TEATRO, "reserva.vencida", "reserva_id", reserva["id"])
    print(f"órdenes soltó la reserva y el aviso llegó al sitio en {tardo:.1f} s")
    cumple_contrato(aviso, "ReservaVencida")
    assert sorted(aviso["datos"]["butacas"]) == sorted(reserva["butacas"])
    assert aviso["datos"]["usuario_externo"] == "socio-que-no-paga"
    assert all(teatro.butacas(reserva["funcion_id"])[b] == "libre" for b in reserva["butacas"])

    # Si la persona paga igual (tarde), se le devuelve la plata y al sitio le llega ese aviso
    tarde = teatro.pagar(reserva).json()
    assert tarde["estado"] == "reembolsado", tarde
    aviso, _ = esperar_aviso(SITIO_TEATRO, "pago.reembolsado", "reserva_id", reserva["id"])
    cumple_contrato(aviso, "PagoReembolsado")
    assert aviso["datos"]["monto"] == reserva["total"]
    assert aviso["datos"]["pago_id"] == tarde["id"]


def test_una_reserva_vencida_hace_poco_todavia_se_puede_pagar(teatro):
    """El minuto de gracia: si el pago llega apenas vencida y nadie tomó las butacas, vale."""
    reserva = nueva_reserva(teatro, "socio-justo")
    rid = uuid.UUID(reserva["id"])
    sql(f"UPDATE ordenes.reservas SET vence = now() - interval '5 seconds' WHERE id = '{rid}';"
        f"UPDATE ordenes.butacas SET vence = now() - interval '5 seconds' WHERE reserva_id = '{rid}'")
    time.sleep(6)  # el que suelta las reservas pasa cada 5 segundos: no la tiene que soltar
    assert teatro.pagar(reserva).json()["estado"] == "confirmado"
    assert not [a for a in avisos_de(SITIO_TEATRO)
                if a["tipo"] == "reserva.vencida" and a["datos"]["reserva_id"] == reserva["id"]]


# --------------------------------------------------------------------------- "al menos una vez"
def test_si_un_aviso_se_publica_dos_veces_nadie_lo_procesa_dos_veces(api, teatro):
    """RabbitMQ entrega "al menos una vez". Simulamos que el publicador se cayó justo
    después de mandar el aviso y antes de anotarlo como publicado: lo vuelve a mandar
    con el mismo message_id. Ni el mail, ni el aviso al sitio, ni la facturación se repiten."""
    panel = Panel("teatro-avenida", "admin")
    orden = comprar(teatro, 1, "socio-repetido", email="repetido@example.com")
    esperar_aviso(SITIO_TEATRO, "orden.confirmada", "orden_id", orden["id"])
    esperar_mail(api, orden["codigo"])
    antes = facturado(panel)

    oid = uuid.UUID(orden["id"])
    sql(f"UPDATE ordenes.mensajes SET publicado = NULL WHERE datos->>'orden_id' = '{oid}'")
    time.sleep(6)  # el publicador lo vuelve a mandar enseguida; le damos tiempo a todos

    assert len([a for a in avisos_de(SITIO_TEATRO) if a["datos"].get("orden_id") == orden["id"]]) == 1
    assert len(mails_con(api, orden["codigo"])) == 1
    assert facturado(panel) == antes


def facturado(panel):
    """(entradas, total a facturar) del mes, como lo ve el admin en el panel."""
    import re

    html = panel.http.get("/panel/ventas").text
    encontrado = re.search(r'<p id="facturacion">(.*?)</p>', html, re.S)
    assert encontrado, "el panel de ventas no mostró la facturación"
    texto = encontrado.group(1)
    entradas = int(re.search(r"Entradas vendidas: (\d+)", texto).group(1))
    total = int(re.search(r"Total a facturar: \$([\d.]+)", texto).group(1).replace(".", ""))
    return entradas, total


# --------------------------------------------------------------------------- el sitio caído
@pytest.mark.fallas
def test_si_el_sitio_del_cliente_esta_caido_el_aviso_le_llega_cuando_vuelve(teatro):
    controlar("matar", "teatro-avenida")
    try:
        orden = comprar(teatro, 1, "socio-sitio-caido")  # la compra no depende del sitio
        time.sleep(8)  # mientras tanto notificaciones reintenta (1, 2, 4... segundos)
    finally:
        controlar("arrancar", "teatro-avenida")
    volvio = time.time()
    esperar(lambda: avisos_de(SITIO_TEATRO) is not None, 30, "que vuelva el sitio del teatro")
    aviso, _ = esperar_aviso(SITIO_TEATRO, "orden.confirmada", "orden_id", orden["id"], segundos=60)
    print(f"el aviso llegó {time.time() - volvio:.1f} s después de que volvió el sitio")
    cumple_contrato(aviso, "OrdenConfirmada")
