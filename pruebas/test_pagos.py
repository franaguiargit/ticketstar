"""Pagos con la pasarela de prueba (Entrega 6).

La compra se cobra con la cuenta de la pasarela del cliente y se confirma cuando la
pasarela avisa (forma A) o cuando el cliente nos pasa un pago que verificamos
(forma B). Si la reserva ya no se puede confirmar, se devuelve la plata (saga con
compensación). Las caídas (pasarela lenta, pagos u órdenes caídos) están en
test_fallas.py.
"""
import hashlib
import hmac
import json
import time
import uuid

from playwright.sync_api import expect

from ayuda import (CUENTAS_PASARELA, PASARELA, SITIO_CLUB, SITIO_TEATRO, TARJETA_RECHAZADA, Cliente, esperar,
                   pagar_en_la_pasarela)


def esperar_pago(cliente, pago_id, estados=("confirmado", "reembolsado", "rechazado"), segundos=15):
    def ver():
        pago = cliente.get(f"/v1/pagos/{pago_id}").json()
        return pago if pago["estado"] in estados else None
    return esperar(ver, segundos, f"que el pago {pago_id} quede en {estados}")[0]


def pagar_preferencia(api, url_pago, tarjeta="4111111111111111"):
    """Lo que hace la persona en la página de la pasarela, sin navegador."""
    preferencia = url_pago.rsplit("/", 1)[1]
    return api.post(f"{PASARELA}/pagar/{preferencia}", form={"tarjeta": tarjeta, "titular": "Ana"})


def firmar(cliente, cuerpo, hora=None):
    t = str(int(hora or time.time()))
    firma = hmac.new(CUENTAS_PASARELA[cliente][1].encode(), f"{t}.{cuerpo}".encode(), hashlib.sha256).hexdigest()
    return {"Content-Type": "application/json", "X-Pasarela-Firma": f"t={t},v1={firma}"}


def nueva_reserva(cliente, usuario, cuantas=1):
    """Una reserva a nombre de un usuario nuevo en cada corrida (así no se mezclan las compras)."""
    usuario = f"{usuario}-{uuid.uuid4().hex[:6]}"
    funcion = cliente.una_funcion()
    sesion = cliente.abrir_sesion(usuario, email=f"{usuario}@example.com")
    reserva = cliente.reservar(sesion, funcion, cliente.libres(funcion, cuantas))
    assert reserva.status == 201, reserva.text()
    return {**reserva.json(), "usuario": usuario}


# --------------------------------------------------------------------------- forma A, con navegador
def test_tarjeta_rechazada_y_despues_aprobada_en_el_checkout(page, teatro):
    page.goto(SITIO_TEATRO)
    page.locator("form button").first.click()
    page.locator("button.butaca.libre").last.click()
    page.click("#reservar")
    expect(page.locator("#paso-pagar")).to_be_visible()

    # La pasarela rechaza la tarjeta: la persona vuelve al checkout y la reserva sigue
    pagar_en_la_pasarela(page, TARJETA_RECHAZADA, volver=False)
    expect(page.locator("#resultado")).to_have_text("La tarjeta fue rechazada")
    page.click("#volver")
    expect(page.locator("#paso-pagar")).to_be_visible(timeout=10000)
    expect(page.locator("#aviso")).to_contain_text("rechaz")

    # Con otra tarjeta sale
    pagar_en_la_pasarela(page)
    expect(page.locator("#paso-listo")).to_be_visible(timeout=15000)
    expect(page.locator("#listo-entradas .entrada")).to_have_count(1)


def test_la_pagina_de_la_pasarela_es_de_la_cuenta_del_cliente(page, teatro):
    reserva = nueva_reserva(teatro, "socio-pasarela")
    pago = teatro.post("/v1/pagos", {"reserva_id": reserva["id"]}).json()
    page.goto(pago["url_pago"])
    # Le paga al teatro (con su cuenta), por el total de la reserva
    expect(page.locator("#comercio")).to_have_text("Teatro Avenida")
    expect(page.locator("#monto")).to_have_text("$" + f"{reserva['total']:,}".replace(",", "."))
    teatro.delete(f"/v1/reservas/{reserva['id']}")


# --------------------------------------------------------------------------- el aviso de la pasarela
def test_un_aviso_sin_firma_con_otra_clave_o_viejo_se_rechaza(teatro):
    cuerpo = json.dumps({"tipo": "pago", "pago_id": "pag_inventado", "estado": "aprobado"})
    sin_firma = teatro.post("/webhooks/pasarela", cuerpo, headers={"Content-Type": "application/json"})
    assert sin_firma.status == 401
    # Firmado con el secreto del club, mandado al subdominio del teatro
    ajena = teatro.post("/webhooks/pasarela", cuerpo, headers={
        **firmar("club-atletico", cuerpo), "Content-Type": "application/json"})
    assert ajena.status == 401
    # Bien firmado pero de hace 10 minutos (alguien lo copió y lo reenvía)
    vieja = teatro.post("/webhooks/pasarela", cuerpo, headers=firmar("teatro-avenida", cuerpo, time.time() - 600))
    assert vieja.status == 401
    # Bien firmado y nuevo: se acepta, pero no se le cree el contenido (la pasarela no conoce ese pago)
    buena = teatro.post("/webhooks/pasarela", cuerpo, headers=firmar("teatro-avenida", cuerpo))
    assert buena.status == 200 and buena.json()["resultado"] == "pago desconocido"


def test_un_aviso_que_miente_el_estado_no_confirma_nada(teatro):
    """El aviso dice "aprobado" pero el pago fue rechazado: le preguntamos a la pasarela."""
    reserva = nueva_reserva(teatro, "socio-aviso-falso")
    rechazado = teatro.cobrar(reserva, TARJETA_RECHAZADA, avisar=False)
    cuerpo = json.dumps({"tipo": "pago", "pago_id": rechazado["id"], "estado": "aprobado"})
    assert teatro.post("/webhooks/pasarela", cuerpo, headers=firmar("teatro-avenida", cuerpo)).status == 200
    assert teatro.get(f"/v1/reservas/{reserva['id']}").json()["estado"] == "activa"
    teatro.delete(f"/v1/reservas/{reserva['id']}")


def test_el_mismo_aviso_varias_veces_es_una_sola_compra(teatro):
    reserva = nueva_reserva(teatro, "socio-aviso-repetido")
    cobro = teatro.cobrar(reserva)  # la pasarela avisa sola...
    pago = teatro.post("/v1/pagos", {"reserva_id": reserva["id"], "pago_pasarela": cobro["id"]}).json()  # ...y el cliente
    # Y el aviso llega repetido (la pasarela reintenta si no le contestamos a tiempo)
    cuerpo = json.dumps({"tipo": "pago", "pago_id": cobro["id"], "estado": "aprobado"})
    for _ in range(3):
        assert teatro.post("/webhooks/pasarela", cuerpo, headers=firmar("teatro-avenida", cuerpo)).status == 200
    assert esperar_pago(teatro, pago["id"])["estado"] == "confirmado"
    compras = teatro.get(f"/v1/ordenes?usuario_externo={reserva['usuario']}").json()["ordenes"]
    assert [o["id"] for o in compras] == [pago["orden_id"]]


def test_si_la_reserva_se_cancela_mientras_paga_se_devuelve_la_plata(api, teatro):
    reserva = nueva_reserva(teatro, "socio-devolucion")
    pago = teatro.post("/v1/pagos", {"reserva_id": reserva["id"]}).json()
    # Mientras la persona está en la pasarela, la reserva se cancela (o vence y otro toma la butaca)
    assert teatro.delete(f"/v1/reservas/{reserva['id']}").status == 204
    assert pagar_preferencia(api, pago["url_pago"]).status == 200

    devuelto = esperar_pago(teatro, pago["id"])
    assert devuelto["estado"] == "reembolsado" and devuelto["orden_id"] is None
    assert "devolvió" in devuelto["detalle"]
    assert teatro.butacas(reserva["funcion_id"])[reserva["butacas"][0]] == "libre"


# --------------------------------------------------------------------------- forma B: verificar el pago
def test_forma_b_no_se_confirma_con_un_pago_que_no_corresponde(teatro, club):
    reserva = nueva_reserva(teatro, "socio-pago-trucho", cuantas=2)
    otra = nueva_reserva(teatro, "socio-otro")

    def informar(pago_pasarela):
        return teatro.post("/v1/pagos", {"reserva_id": reserva["id"], "pago_pasarela": pago_pasarela})

    assert informar("pag_inventado").status == 422
    # Un pago aprobado, pero de otra reserva
    assert informar(teatro.cobrar(otra, avisar=False)["id"]).status == 422
    # De esta reserva, pero por menos plata
    assert informar(teatro.cobrar(reserva, avisar=False, monto=100)["id"]).status == 422
    # Cobrado con la cuenta del club: en la cuenta del teatro no existe
    assert informar(club.cobrar(reserva, avisar=False)["id"]).status == 422
    # Rechazado por la pasarela
    assert informar(teatro.cobrar(reserva, TARJETA_RECHAZADA, avisar=False)["id"]).status == 402

    assert teatro.get(f"/v1/reservas/{reserva['id']}").json()["estado"] == "activa"
    teatro.delete(f"/v1/reservas/{reserva['id']}")
    teatro.delete(f"/v1/reservas/{otra['id']}")


def test_dos_pagos_para_la_misma_reserva_se_devuelve_el_segundo(teatro):
    reserva = nueva_reserva(teatro, "socio-paga-dos-veces")
    primero = teatro.pagar(reserva).json()
    segundo = teatro.pagar(reserva).json()
    assert primero["estado"] == "confirmado"
    assert segundo["estado"] == "reembolsado" and "otro pago" in segundo["detalle"]
    compras = teatro.get(f"/v1/ordenes?usuario_externo={reserva['usuario']}").json()["ordenes"]
    assert len(compras) == 1


def test_si_el_club_se_cae_despues_de_cobrar_la_compra_se_confirma_igual(club):
    """El club cobró pero su sistema se cayó antes de pasarnos el pago. Con el aviso de la
    pasarela (referencia_externa = la reserva) confirmamos la compra igual."""
    reserva = nueva_reserva(club, "socio-club-caido")
    club.cobrar(reserva)  # nunca llama a /v1/pagos

    def comprada():
        compras = club.get(f"/v1/ordenes?usuario_externo={reserva['usuario']}").json()["ordenes"]
        return compras or None
    compras, _ = esperar(comprada, 15, "que la compra se confirme con el aviso de la pasarela")
    assert compras[0]["reserva_id"] == reserva["id"]


def test_el_checkout_solo_ve_y_paga_lo_de_su_sesion(page, teatro):
    """El token del checkout de una sesión no sirve para ver pagos ni pagar reservas de otra."""
    mia = nueva_reserva(teatro, "socio-checkout-1")
    ajena = nueva_reserva(teatro, "socio-checkout-2")
    pago_ajeno = teatro.post("/v1/pagos", {"reserva_id": ajena["id"]}).json()

    page.goto(f"{teatro.url}/checkout/{mia['sesion_id']}")
    token = page.evaluate("JSON.parse(document.getElementById('datos').textContent).token")
    navegador = Cliente(teatro.api, "teatro-avenida", clave=token)
    assert navegador.get(f"/v1/pagos/{pago_ajeno['id']}").status == 404
    assert navegador.post("/v1/pagos", {"reserva_id": ajena["id"]}).status == 403
    propio = navegador.post("/v1/pagos", {"reserva_id": mia["id"], "url_retorno": "https://otro-sitio.example"})
    assert propio.status == 201
    # Desde el checkout no se puede elegir a dónde vuelve la persona: siempre al checkout
    page.goto(propio.json()["url_pago"])
    assert "/checkout/" in page.locator("text=Cancelar y volver").get_attribute("href")
    assert "otro-sitio" not in page.content()
    for reserva in (mia, ajena):
        teatro.delete(f"/v1/reservas/{reserva['id']}")


# --------------------------------------------------------------------------- forma B, con navegador
def test_el_club_cobra_con_su_tarjeta_rechazada_y_despues_aprobada(page):
    page.goto(SITIO_CLUB)
    page.locator(".evento", has_text="Final del torneo").get_by_role("link", name="Elegir ubicación").click()
    page.locator(".ubicacion:has(input:not([disabled]))").last.click()
    page.get_by_role("button", name="Reservar las ubicaciones").click()
    expect(page.get_by_role("heading", name="Tus ubicaciones están reservadas")).to_be_visible()
    page.select_option("#tarjeta", "0002")
    page.get_by_role("button", name="Pagar con la tarjeta del socio").click()
    expect(page.locator(".error")).to_contain_text("rechazada")
    page.select_option("#tarjeta", "1111")
    page.get_by_role("button", name="Pagar con la tarjeta del socio").click()
    expect(page.locator(".ok")).to_contain_text("está confirmada")
