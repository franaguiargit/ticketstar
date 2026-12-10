"""El sistema cumple el contrato de la API (contratos/api-clientes.v1.yaml).

Cada pedido entra por el gateway, como lo haría el sistema de un cliente, y cada
respuesta se valida contra el contrato: que el código de estado sea uno de los
previstos y que el cuerpo tenga exactamente los campos y tipos escritos ahí.
Al final se revisa que se haya probado cada operación del contrato.

contratos/verificar.py revisa lo mismo pero mirando el código; esto lo revisa
con el sistema andando, que es lo que de verdad ve un cliente.
"""
import uuid

import pytest

from contrato import Contrato, validadas

API = Contrato("api-clientes.v1.yaml")
INTERNO = Contrato("interno.v1.yaml")
NO_EXISTE = str(uuid.uuid4())


@pytest.fixture(scope="module")
def funcion(teatro):
    return teatro.una_funcion()


# --------------------------------------------------------------------------- cartelera
def test_cartelera(teatro):
    cartelera = API.validar("GET", "/v1/eventos", teatro.get("/v1/eventos"))
    evento = cartelera["eventos"][0]
    API.validar("GET", "/v1/eventos/{evento_id}", teatro.get(f"/v1/eventos/{evento['id']}"))
    API.validar("GET", "/v1/eventos/{evento_id}", teatro.get("/v1/eventos/999999"))       # 404
    API.validar("GET", "/v1/eventos/{evento_id}", teatro.get("/v1/eventos/hamlet"))       # 422


def test_la_capacidad_sale_de_la_sala(teatro):
    # Cambio interno de la Entrega 4: la capacidad ya no es una columna, se calcula con
    # los sectores. El campo sigue ahí y vale lo mismo que antes para el teatro.
    eventos = {e["nombre"]: e for e in teatro.get("/v1/eventos").json()["eventos"]}
    assert {f["capacidad"] for f in eventos["Hamlet"]["funciones"]} == {12 * 20 + 8 * 20 + 4 * 20}
    assert {f["capacidad"] for f in eventos["Noche de stand up"]["funciones"]} == {10 * 15}


# --------------------------------------------------------------------------- sesiones
def test_sesiones(teatro):
    completa = API.validar("POST", "/v1/sesiones", teatro.post("/v1/sesiones", {
        "usuario_externo": "socio-contrato", "email": "contrato@example.com", "evento_id": 1,
        "url_retorno": "https://localhost:3001/mis-entradas"}))
    assert completa["url_checkout"].endswith(f"/checkout/{completa['id']}")
    API.validar("POST", "/v1/sesiones", teatro.post("/v1/sesiones", {"usuario_externo": "solo-el-id"}))
    API.validar("POST", "/v1/sesiones", teatro.post("/v1/sesiones", {"email": "sin-usuario@example.com"}))  # 422
    API.validar("POST", "/v1/sesiones", teatro.post("/v1/sesiones", {
        "usuario_externo": "x", "url_retorno": "javascript:alert(1)"}))                                      # 422

    sesion = API.validar("GET", "/v1/sesiones/{sesion_id}", teatro.get(f"/v1/sesiones/{completa['id']}"))
    assert sesion["vencida"] is False and sesion["email"] == "contrato@example.com"
    API.validar("GET", "/v1/sesiones/{sesion_id}", teatro.get(f"/v1/sesiones/{NO_EXISTE}"))  # 404
    API.validar("GET", "/v1/sesiones/{sesion_id}", teatro.get("/v1/sesiones/no-es-un-id"))   # 422


# --------------------------------------------------------------------------- butacas, reservas y órdenes
def test_butacas(teatro, funcion):
    mapa = API.validar("GET", "/v1/funciones/{funcion_id}/butacas", teatro.get(f"/v1/funciones/{funcion}/butacas"))
    assert mapa["funcion"]["id"] == funcion and mapa["butacas"]
    API.validar("GET", "/v1/funciones/{funcion_id}/butacas", teatro.get("/v1/funciones/999999/butacas"))  # 404


def test_reserva_y_compra(teatro, funcion):
    sesion = teatro.abrir_sesion("socio-contrato", email="contrato@example.com")
    butacas = teatro.libres(funcion, 2)
    reserva = API.validar("POST", "/v1/reservas", teatro.reservar(sesion, funcion, butacas))
    assert reserva["estado"] == "activa" and reserva["butacas"] == sorted(butacas)

    otra = teatro.abrir_sesion("socio-contrato-2")
    API.validar("POST", "/v1/reservas", teatro.reservar(otra, funcion, butacas[:1]))            # 409
    API.validar("POST", "/v1/reservas", teatro.reservar(otra, funcion, ["Platea-ZZ-99"]))        # 422
    API.validar("POST", "/v1/reservas", teatro.reservar(otra, 999999, ["Platea-A-1"]))           # 404
    API.validar("POST", "/v1/reservas", teatro.post("/v1/reservas", {"sesion_id": NO_EXISTE,
                                                                    "funcion_id": funcion,
                                                                    "butacas": butacas[:1]}))      # 404

    API.validar("GET", "/v1/reservas/{reserva_id}", teatro.get(f"/v1/reservas/{reserva['id']}"))
    API.validar("GET", "/v1/reservas/{reserva_id}", teatro.get(f"/v1/reservas/{NO_EXISTE}"))      # 404
    API.validar("GET", "/v1/reservas/{reserva_id}", teatro.get("/v1/reservas/123"))               # 422

    # Sin pago, confirmar contesta 402 (desde la 1.2.0)
    API.validar("POST", "/v1/reservas/{reserva_id}/confirmar", teatro.post(f"/v1/reservas/{reserva['id']}/confirmar"))
    cobro = teatro.cobrar(reserva, avisar=False)
    pago = API.validar("POST", "/v1/pagos", teatro.post("/v1/pagos", {"reserva_id": reserva["id"],
                                                                      "pago_pasarela": cobro["id"]}))
    assert pago["estado"] == "confirmado" and pago["monto"] == reserva["total"]
    API.validar("GET", "/v1/pagos/{pago_id}", teatro.get(f"/v1/pagos/{pago['id']}"))
    orden = API.validar("POST", "/v1/reservas/{reserva_id}/confirmar",
                        teatro.post(f"/v1/reservas/{reserva['id']}/confirmar"))
    assert orden["reserva_id"] == reserva["id"] and orden["total"] == reserva["total"]
    assert orden["id"] == pago["orden_id"] and orden["pago_id"] == pago["id"]
    API.validar("POST", "/v1/reservas/{reserva_id}/confirmar", teatro.post(f"/v1/reservas/{NO_EXISTE}/confirmar"))
    API.validar("DELETE", "/v1/reservas/{reserva_id}", teatro.delete(f"/v1/reservas/{reserva['id']}"))  # 409

    lista = API.validar("GET", "/v1/ordenes", teatro.get("/v1/ordenes?usuario_externo=socio-contrato"))
    assert orden["id"] in [o["id"] for o in lista["ordenes"]]
    API.validar("GET", "/v1/ordenes", teatro.get("/v1/ordenes"))                                  # 422
    API.validar("GET", "/v1/ordenes/{orden_id}", teatro.get(f"/v1/ordenes/{orden['id']}"))
    API.validar("GET", "/v1/ordenes/{orden_id}", teatro.get(f"/v1/ordenes/{NO_EXISTE}"))          # 404


def test_cancelar(teatro, funcion):
    sesion = teatro.abrir_sesion("socio-contrato-cancela")
    reserva = teatro.reservar(sesion, funcion, teatro.libres(funcion, 1)).json()
    API.validar("DELETE", "/v1/reservas/{reserva_id}", teatro.delete(f"/v1/reservas/{reserva['id']}"))  # 204
    API.validar("DELETE", "/v1/reservas/{reserva_id}", teatro.delete(f"/v1/reservas/{NO_EXISTE}"))     # 404
    # Una reserva cancelada ya no se puede pagar
    API.validar("POST", "/v1/reservas/{reserva_id}/confirmar", teatro.post(f"/v1/reservas/{reserva['id']}/confirmar"))


# --------------------------------------------------------------------------- pagos (Entrega 6)
def test_pagos(teatro, funcion):
    sesion = teatro.abrir_sesion("socio-contrato-pagos")
    reserva = teatro.reservar(sesion, funcion, teatro.libres(funcion, 1)).json()
    # Forma A: devuelve el link de la pasarela y el pago queda pendiente
    pago = API.validar("POST", "/v1/pagos", teatro.post("/v1/pagos", {"reserva_id": reserva["id"]}))
    assert pago["estado"] == "pendiente" and pago["url_pago"].startswith("https://")
    API.validar("POST", "/v1/pagos", teatro.post("/v1/pagos", {"reserva_id": NO_EXISTE}))              # 404
    API.validar("POST", "/v1/pagos", teatro.post("/v1/pagos", {"reserva_id": "123"}))                  # 422
    API.validar("POST", "/v1/pagos", teatro.post("/v1/pagos", {"reserva_id": reserva["id"],
                                                               "pago_pasarela": "pag_no_existe"}))     # 422
    rechazado = teatro.cobrar(reserva, tarjeta="4000000000000002", avisar=False)
    API.validar("POST", "/v1/pagos", teatro.post("/v1/pagos", {"reserva_id": reserva["id"],
                                                               "pago_pasarela": rechazado["id"]}))     # 402
    API.validar("GET", "/v1/pagos/{pago_id}", teatro.get(f"/v1/pagos/{pago['id']}"))
    API.validar("GET", "/v1/pagos/{pago_id}", teatro.get(f"/v1/pagos/{NO_EXISTE}"))                    # 404
    API.validar("GET", "/v1/pagos/{pago_id}", teatro.get("/v1/pagos/123"))                             # 422
    teatro.delete(f"/v1/reservas/{reserva['id']}")
    API.validar("POST", "/v1/pagos", teatro.post("/v1/pagos", {"reserva_id": reserva["id"]}))          # 409


def test_aviso_de_la_pasarela(teatro):
    import hashlib, hmac, json, time
    from ayuda import CUENTAS_PASARELA
    cuerpo = json.dumps({"tipo": "pago", "pago_id": "pag_que_no_existe", "estado": "aprobado"})
    t = str(int(time.time()))
    firma = hmac.new(CUENTAS_PASARELA["teatro-avenida"][1].encode(), f"{t}.{cuerpo}".encode(), hashlib.sha256)
    con_firma = {"Content-Type": "application/json", "X-Pasarela-Firma": f"t={t},v1={firma.hexdigest()}"}
    respuesta = API.validar("POST", "/webhooks/pasarela", teatro.post("/webhooks/pasarela", cuerpo, headers=con_firma))
    assert respuesta["resultado"] == "pago desconocido"
    API.validar("POST", "/webhooks/pasarela", teatro.post("/webhooks/pasarela", cuerpo, headers={
        "Content-Type": "application/json", "X-Pasarela-Firma": f"t={t},v1=" + "0" * 64}))             # 401


def test_checkout(teatro):
    sesion = teatro.abrir_sesion("socio-contrato-checkout")
    html = API.validar("GET", "/checkout/{sesion_id}", teatro.get(f"/checkout/{sesion['id']}"))
    assert "powered by TicketStar" in html
    API.validar("GET", "/checkout/{sesion_id}", teatro.get(f"/checkout/{NO_EXISTE}"))  # 404


# --------------------------------------------------------------------------- credenciales (Entrega 5)
def test_turno_de_la_fila(teatro, funcion):
    from test_fila import cambiar_fila, funcion_del_concierto

    sesion = teatro.abrir_sesion("socio-contrato")
    ruta = f"/v1/sesiones/{sesion['id']}/turno"
    sin_fila = API.validar("POST", "/v1/sesiones/{sesion_id}/turno", teatro.post(ruta, {"funcion_id": funcion}))
    assert sin_fila["estado"] == "sin_fila"
    API.validar("GET", "/v1/sesiones/{sesion_id}/turno", teatro.get(f"{ruta}?funcion_id={funcion}"))
    API.validar("POST", "/v1/sesiones/{sesion_id}/turno",
                teatro.post(f"/v1/sesiones/{NO_EXISTE}/turno", {"funcion_id": funcion}))           # 404
    API.validar("POST", "/v1/sesiones/{sesion_id}/turno", teatro.post(ruta, {}))                  # 422
    API.validar("GET", "/v1/sesiones/{sesion_id}/turno", teatro.get(ruta))                        # 422
    # Con la fila prendida: el que llega primero entra, el segundo espera (los dos con su forma)
    concierto = funcion_del_concierto(teatro)
    cambiar_fila(concierto, "prender", 1)
    try:
        API.validar("GET", "/v1/sesiones/{sesion_id}/turno", teatro.get(f"{ruta}?funcion_id={concierto}"))  # 404
        estados = set()
        for usuario in ("socio-contrato-1", "socio-contrato-2"):
            otra = teatro.abrir_sesion(usuario)
            turno = API.validar("POST", "/v1/sesiones/{sesion_id}/turno",
                                teatro.post(f"/v1/sesiones/{otra['id']}/turno", {"funcion_id": concierto}))
            estados.add(turno["estado"])
        assert estados <= {"esperando", "adentro"} and "esperando" in estados
    finally:
        cambiar_fila(concierto, "apagar")


def test_sin_credencial_o_con_la_de_otro_cliente(teatro, club):
    """Cada operación de /v1: sin credencial da 401 y con la clave de otro cliente da 403,
    y las dos respuestas cumplen el contrato (cuerpo de error y WWW-Authenticate)."""
    rutas = {
        ("GET", "/v1/eventos"): "/v1/eventos",
        ("GET", "/v1/eventos/{evento_id}"): "/v1/eventos/1",
        ("POST", "/v1/sesiones"): "/v1/sesiones",
        ("GET", "/v1/sesiones/{sesion_id}"): f"/v1/sesiones/{NO_EXISTE}",
        ("GET", "/v1/funciones/{funcion_id}/butacas"): "/v1/funciones/1/butacas",
        ("POST", "/v1/sesiones/{sesion_id}/turno"): f"/v1/sesiones/{NO_EXISTE}/turno",
        ("GET", "/v1/sesiones/{sesion_id}/turno"): f"/v1/sesiones/{NO_EXISTE}/turno?funcion_id=1",
        ("POST", "/v1/reservas"): "/v1/reservas",
        ("GET", "/v1/reservas/{reserva_id}"): f"/v1/reservas/{NO_EXISTE}",
        ("DELETE", "/v1/reservas/{reserva_id}"): f"/v1/reservas/{NO_EXISTE}",
        ("POST", "/v1/reservas/{reserva_id}/confirmar"): f"/v1/reservas/{NO_EXISTE}/confirmar",
        ("POST", "/v1/pagos"): "/v1/pagos",
        ("GET", "/v1/pagos/{pago_id}"): f"/v1/pagos/{NO_EXISTE}",
        ("GET", "/v1/ordenes"): "/v1/ordenes?usuario_externo=alguien",
        ("GET", "/v1/ordenes/{orden_id}"): f"/v1/ordenes/{NO_EXISTE}",
    }
    for (metodo, plantilla), ruta in rutas.items():
        sin = teatro.pedir(metodo, ruta, headers={"Authorization": ""})
        assert sin.status == 401, f"{metodo} {ruta} sin credencial dio {sin.status}"
        assert sin.headers["www-authenticate"].startswith("Bearer")
        API.validar(metodo, plantilla, sin)
        ajena = teatro.pedir(metodo, ruta, headers={"Authorization": f"Bearer {club.clave}"})
        assert ajena.status == 403, f"{metodo} {ruta} con la clave del club dio {ajena.status}"
        API.validar(metodo, plantilla, ajena)


# --------------------------------------------------------------------------- rutas internas
def test_salud_cumple_el_contrato_interno(api):
    # /salud no sale por el gateway con los subdominios de los clientes, pero el gateway
    # la muestra en /estado/<servicio> (sin subdominio) y es la que consulta Consul
    from ayuda import GATEWAY
    for servicio in ("eventos", "ordenes", "acceso", "pagos"):
        salud = INTERNO.validar("GET", "/salud", api.get(f"{GATEWAY}/estado/{servicio}"))
        assert salud["servicio"] == servicio


# --------------------------------------------------------------------------- que no quede nada sin probar
def test_se_probo_cada_operacion_del_contrato():
    """Corre al final: cada operación del contrato tiene que haberse probado al menos
    con su respuesta buena y con uno de sus errores (si el contrato prevé alguno)."""
    faltan = []
    for (metodo, ruta), op in API.operaciones().items():
        codigos = {estado for (m, r, estado) in validadas if (m, r) == (metodo, ruta)}
        buenas = {c for c in op["responses"] if c.startswith("2")}
        if not codigos & buenas:
            faltan.append(f"{metodo} {ruta} sin probar la respuesta buena")
        errores = {c for c in op["responses"] if c.startswith("4")}
        if errores and not codigos & errores:
            faltan.append(f"{metodo} {ruta} sin probar ninguno de sus errores {sorted(errores)}")
    assert not faltan, "\n".join(faltan)
