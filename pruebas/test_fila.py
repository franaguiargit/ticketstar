"""Fila de espera (Entrega 6) y el escenario principal de la Entrega 1.

En las funciones con mucha demanda el cliente prende la fila desde su panel. Cada persona
saca turno, ve cuántas tiene adelante y entra de a tandas, en orden de llegada. Sin turno
no se puede reservar.
"""
from datetime import datetime

import pytest
from playwright.sync_api import Page, expect

from ayuda import SITIO_TEATRO, Panel, esperar, esperar_aviso, esperar_mail, ingresar_panel, pagar_en_la_pasarela

CONCIERTO = "Concierto de fin de año"
CADA = 3  # SEGUNDOS_ENTRE_TANDAS de órdenes


def funcion_del_concierto(cliente):
    evento = next(e for e in cliente.get("/v1/eventos").json()["eventos"] if e["nombre"] == CONCIERTO)
    funcion_id = evento["funciones"][0]["id"]
    cliente.butacas(funcion_id)  # así órdenes ya la conoce y aparece en el panel
    return funcion_id


def cambiar_fila(funcion_id, accion, tanda=""):
    respuesta = Panel("teatro-avenida", "admin").http.post(
        f"/panel/funciones/{funcion_id}/fila", data={"accion": accion, "tanda": str(tanda)})
    assert respuesta.status_code == 303, respuesta.text


@pytest.fixture
def concierto_con_fila(teatro):
    """El admin del teatro prende la fila del concierto (entran 2 por tanda) y al final la apaga."""
    funcion_id = funcion_del_concierto(teatro)
    cambiar_fila(funcion_id, "prender", 2)
    yield funcion_id
    cambiar_fila(funcion_id, "apagar")


def turno(cliente, sesion, funcion_id, metodo="POST"):
    if metodo == "POST":
        respuesta = cliente.post(f"/v1/sesiones/{sesion['id']}/turno", {"funcion_id": funcion_id})
    else:
        respuesta = cliente.get(f"/v1/sesiones/{sesion['id']}/turno?funcion_id={funcion_id}")
    assert respuesta.status == 200, respuesta.text()
    return respuesta.json()


def test_sin_fila_el_turno_dice_que_se_puede_reservar_enseguida(teatro):
    funcion_id = teatro.una_funcion()
    sesion = teatro.abrir_sesion("socio-sin-fila")
    assert turno(teatro, sesion, funcion_id)["estado"] == "sin_fila"
    assert teatro.reservar(sesion, funcion_id, teatro.libres(funcion_id, 1)).status == 201


def test_sin_turno_no_se_puede_reservar(teatro, concierto_con_fila):
    sesion = teatro.abrir_sesion("fan-apurado")
    respuesta = teatro.reservar(sesion, concierto_con_fila, teatro.libres(concierto_con_fila, 1))
    assert respuesta.status == 409
    assert "fila de espera" in respuesta.json()["detail"]
    # Preguntar por un turno que no se sacó da 404
    assert teatro.get(f"/v1/sesiones/{sesion['id']}/turno?funcion_id={concierto_con_fila}").status == 404


def test_entran_de_a_tandas_y_en_orden_de_llegada(teatro, concierto_con_fila):
    sesiones = [teatro.abrir_sesion(f"fan-{i}") for i in range(6)]
    primeros = [turno(teatro, s, concierto_con_fila) for s in sesiones]
    # Cada uno tiene adelante a todos los que llegaron antes, menos los que ya entraron (puede
    # pasar una tanda mientras sacamos los turnos, y los que entraron no pueden "desentrar")
    ya_entraron = [i - t["adelante"] for i, t in enumerate(primeros) if t["estado"] == "esperando"]
    assert all(n >= 0 for n in ya_entraron) and ya_entraron == sorted(ya_entraron), primeros
    # Volver a pedir el turno no hace perder el lugar
    assert turno(teatro, sesiones[-1], concierto_con_fila).get("adelante", 0) <= primeros[-1].get("adelante", 0)

    # Mientras espera no puede reservar
    ultimo = sesiones[-1]
    if turno(teatro, ultimo, concierto_con_fila, "GET")["estado"] == "esperando":
        assert teatro.reservar(ultimo, concierto_con_fila, teatro.libres(concierto_con_fila, 1)).status == 409

    def todos_adentro():
        estados = [turno(teatro, s, concierto_con_fila, "GET") for s in sesiones]
        return estados if all(e["estado"] == "adentro" for e in estados) else None
    estados, tardo = esperar(todos_adentro, 30, "que entren los 6")
    print(f"entraron 6 personas de a 2 en {tardo:.1f} s")

    # "hasta" es la hora en que entró más el tiempo para reservar: los de una misma tanda
    # tienen la misma hora. Tandas de a 2 como mucho, en orden de llegada, separadas CADA segundos.
    horas = [datetime.fromisoformat(e["hasta"]) for e in estados]
    tandas = sorted(set(horas))
    assert horas == sorted(horas), "entraron en otro orden que el de llegada"
    assert all(horas.count(h) <= 2 for h in tandas), horas
    assert all((b - a).total_seconds() >= CADA - 0.5 for a, b in zip(tandas, tandas[1:])), tandas

    # Ya adentro, reserva como siempre
    assert teatro.reservar(ultimo, concierto_con_fila, teatro.libres(concierto_con_fila, 1)).status == 201


def test_el_admin_prende_y_apaga_la_fila_desde_el_panel(page: Page, teatro):
    funcion_del_concierto(teatro)
    ingresar_panel(page, "teatro-avenida", "admin")
    fila = page.locator("#ventas tr", has_text=CONCIERTO)
    fila.locator("input[name=tanda]").fill("5")
    fila.get_by_role("button", name="Prender").click()
    expect(fila).to_contain_text(f"entran 5 cada {CADA} s")
    fila.get_by_role("button", name="Apagar").click()
    expect(fila).to_contain_text("apagada")


def test_escenario_principal_comprar_cuando_se_abre_la_venta(page: Page, api, teatro, concierto_con_fila):
    """El escenario principal de la Entrega 1, de punta a punta: la persona entra al sitio
    del teatro, espera su turno en la fila, elige butacas, paga en la pasarela con la
    cuenta del teatro, se confirma la compra, al teatro le llega el aviso y a la persona
    el mail con las entradas."""
    # Hay gente que llegó antes
    for i in range(4):
        turno(teatro, teatro.abrir_sesion(f"fan-temprano-{i}"), concierto_con_fila)

    page.goto(SITIO_TEATRO)
    page.locator(".evento", has_text=CONCIERTO).get_by_role("button", name="Comprar entradas").click()
    expect(page.locator("#sala-de-espera")).to_be_visible()
    expect(page.locator("#fila-adelante")).to_contain_text("adelante tuyo")
    expect(page.locator("#zona-butacas")).to_be_hidden()

    # Le toca: ve el mapa y elige
    expect(page.locator("#aviso")).to_contain_text("Es tu turno", timeout=30000)
    page.locator("button.butaca.libre").last.click()
    page.click("#reservar")
    expect(page.locator("#paso-pagar")).to_be_visible()

    page.click("#pagar")
    pagar_en_la_pasarela(page)
    expect(page.get_by_role("heading", name="La compra está confirmada")).to_be_visible(timeout=15000)
    codigo = page.locator("#listo-codigo").inner_text().strip()

    esperar_aviso(SITIO_TEATRO, "orden.confirmada", "codigo", codigo)
    mail = esperar_mail(api, codigo)
    assert CONCIERTO in mail["Subject"]
