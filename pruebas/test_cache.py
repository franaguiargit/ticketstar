"""Caché de la cartelera en el gateway (Entrega 6).

La cartelera es lo que más se pide cuando se abre una venta y cambia poco: el gateway la
guarda 10 segundos por cliente. El permiso se revisa igual en cada pedido, y cada cliente
tiene su propia copia.
"""
import time

import pytest

from ayuda import CLAVES, LOCAL_ENTORNO, controlar, esperar

# En Docker eventos es una sola instancia; en el entorno sin Docker hay dos
EVENTOS = ["eventos-1", "eventos-2"] if LOCAL_ENTORNO else ["eventos"]


def cartelera(api, cliente, clave):
    from ayuda import GATEWAY, SUFIJO

    cabeceras = {"Host": f"{cliente}.ticketstar.localhost{SUFIJO}"}
    if clave:
        cabeceras["Authorization"] = f"Bearer {clave}"
    return api.get(f"{GATEWAY}/v1/eventos", headers=cabeceras)


def test_la_cartelera_se_guarda_en_el_gateway(api):
    cartelera(api, "teatro-avenida", CLAVES["teatro-avenida"])
    segunda = cartelera(api, "teatro-avenida", CLAVES["teatro-avenida"])
    assert segunda.status == 200
    assert segunda.headers["x-cache"] in ("HIT", "STALE", "UPDATING")
    # Las cabeceras de seguridad siguen estando
    assert "max-age" in segunda.headers["strict-transport-security"]


def test_cada_cliente_tiene_su_cartelera_y_el_permiso_se_revisa_siempre(api):
    teatro = cartelera(api, "teatro-avenida", CLAVES["teatro-avenida"]).json()
    club = cartelera(api, "club-atletico", CLAVES["club-atletico"]).json()
    assert {e["nombre"] for e in teatro["eventos"]}.isdisjoint({e["nombre"] for e in club["eventos"]})
    # Aunque esté guardada, sin clave o con la clave de otro cliente no se ve
    assert cartelera(api, "teatro-avenida", None).status == 401
    assert cartelera(api, "teatro-avenida", CLAVES["club-atletico"]).status == 403


@pytest.mark.fallas
def test_si_eventos_se_cae_la_cartelera_se_sigue_viendo(api):
    assert cartelera(api, "teatro-avenida", CLAVES["teatro-avenida"]).status == 200
    controlar("matar", *EVENTOS)
    try:
        time.sleep(12)  # ya pasaron los 10 segundos: la copia está vencida y eventos no contesta
        respuesta = cartelera(api, "teatro-avenida", CLAVES["teatro-avenida"])
        assert respuesta.status == 200
        assert respuesta.headers["x-cache"] in ("STALE", "UPDATING")
        assert respuesta.json()["eventos"]
    finally:
        controlar("arrancar", *EVENTOS)
    esperar(lambda: cartelera(api, "teatro-avenida", CLAVES["teatro-avenida"]).headers.get("x-cache") == "HIT",
            40, "que la cartelera se vuelva a actualizar desde eventos")
