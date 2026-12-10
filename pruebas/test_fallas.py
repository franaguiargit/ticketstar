"""Qué pasa cuando se cae cada pieza (Entrega 5, confiabilidad).

Cada prueba tira una pieza de golpe (como si se cortara la luz de esa máquina), mira que
el sistema siga vendiendo o que se recupere solo, y la vuelve a prender. Los tiempos que
se miden son los del informe. Necesitan poder apagar y prender cosas: docker compose
(kill/start) o, en el entorno sin Docker, entorno.py.
"""
import json
import time
import uuid

import pytest

from ayuda import GATEWAY, LOCAL_ENTORNO, PASARELA, Panel, comprar, consul_get, controlar, esperar, esperar_mail, sql

pytestmark = pytest.mark.fallas


def sanas(servicio):
    """Direcciones de las instancias sanas de un servicio, según Consul."""
    filas = consul_get(f"/v1/health/service/{servicio}?passing").json()
    return {f"{f['Service']['Address']}:{f['Service']['Port']}" for f in filas}


def lider_postgres():
    return json.loads(consul_get("/v1/kv/ticketstar/postgres/lider?raw").text)["nodo"]


def sincronica():
    return consul_get("/v1/kv/ticketstar/postgres/sincronica?raw").text


def vende(cliente):
    """Una compra entera por la API (forma B); devuelve la orden o None si algo falló."""
    try:
        return comprar(cliente, 1, "socio-fallas")
    except AssertionError:
        return None


def esperar_todo_sano(cliente, segundos=90):
    esperar(lambda: len(sanas("ordenes")) == 2 and len(sanas("acceso")) == 2 and len(sanas("pagos")) == 2
            and sanas("eventos") and sanas("facturacion"),
            segundos, "todas las instancias sanas en Consul")
    esperar(lambda: vende(cliente), segundos, "que se pueda comprar")


def nueva_reserva(cliente, usuario):
    funcion = cliente.una_funcion()
    reserva = cliente.reservar(cliente.abrir_sesion(usuario), funcion, cliente.libres(funcion, 1))
    assert reserva.status == 201, reserva.text()
    return reserva.json()


def pagar_preferencia(api, url_pago):
    """Lo que hace la persona en la página de la pasarela (forma A), sin navegador."""
    preferencia = url_pago.rsplit("/", 1)[1]
    return api.post(f"{PASARELA}/pagar/{preferencia}", form={"tarjeta": "4111111111111111", "titular": "Ana"})


# --------------------------------------------------------------------------- servicios
def test_se_cae_una_instancia_de_ordenes(teatro):
    esperar_todo_sano(teatro)
    controlar("matar", "ordenes-1")
    caida = time.time()
    try:
        # El gateway pasa a la otra instancia: ninguna compra falla, ni siquiera la primera
        for _ in range(5):
            assert vende(teatro), "falló una compra con una instancia de órdenes caída"
        # Y Consul la saca de la lista por su chequeo de salud
        esperar(lambda: len(sanas("ordenes")) == 1, 30, "que Consul saque la instancia caída")
        print(f"5 compras sin errores; Consul sacó la instancia caída a los {time.time() - caida:.0f} s")
    finally:
        controlar("arrancar", "ordenes-1")
    esperar(lambda: len(sanas("ordenes")) == 2, 60, "que la instancia vuelva a la lista")


def test_se_cae_una_instancia_de_acceso(teatro):
    esperar_todo_sano(teatro)
    controlar("matar", "acceso-1")
    try:
        # El gateway sigue autorizando con la otra (la API y el panel)
        for _ in range(10):
            assert teatro.get("/v1/eventos").status == 200
        assert Panel("teatro-avenida", "puerta").respuesta_login.status_code == 303
    finally:
        controlar("arrancar", "acceso-1")
    esperar(lambda: len(sanas("acceso")) == 2, 60, "que acceso vuelva a la lista")


def test_sin_ordenes_la_cartelera_y_la_puerta_siguen(teatro):
    """Escenarios de la E1: sin el servicio de órdenes no se puede comprar, pero la cartelera
    sigue andando y en la puerta se sigue entrando (se valida solo con la firma del QR)."""
    esperar_todo_sano(teatro)
    codigo = comprar(teatro, 1, "socio-sin-ordenes")["entradas"][0]["codigo"]
    controlar("matar", "ordenes-1", "ordenes-2")
    try:
        assert teatro.get("/v1/eventos").status == 200
        sesion = teatro.post("/v1/sesiones", {"usuario_externo": "socio-x"})
        assert sesion.status == 503
        assert "no está disponible" in sesion.json()["detail"]
        resultado = Panel("teatro-avenida", "puerta").validar(codigo)
        assert resultado["estado"] == "valida"
        assert "solo con la firma" in resultado["aviso"]
    finally:
        controlar("arrancar", "ordenes-1", "ordenes-2")
    esperar_todo_sano(teatro)


def test_sin_rabbitmq_se_compra_igual_y_el_mail_llega_despues(api, teatro):
    """El aviso queda guardado en la base de órdenes (outbox) y sale cuando vuelve la cola."""
    esperar_todo_sano(teatro)
    controlar("matar", "rabbitmq")
    try:
        orden = comprar(teatro, 1, "socio-sin-cola", email="sin-cola@ejemplo.com")
        assert orden["codigo"]
    finally:
        controlar("arrancar", "rabbitmq")
    esperar_mail(api, orden["codigo"], segundos=120)


# --------------------------------------------------------------------------- Postgres
def test_se_cae_el_primario_de_postgres(teatro):
    """La réplica toma el lugar sola y no se pierde ninguna venta confirmada."""
    esperar_todo_sano(teatro)
    esperar(lambda: sincronica() not in ("", None), 60, "que haya una réplica sincrónica")
    primario = lider_postgres()
    replica = sincronica()
    confirmada = comprar(teatro, 2, "socio-antes-de-la-caida")

    controlar("matar", primario)
    inicio = time.time()
    try:
        _, tardo = esperar(lambda: vende(teatro), 60, "que se vuelva a poder comprar")
        print(f"sin poder comprar durante {time.time() - inicio:.0f} s; la compra de antes de la caída sigue")
        assert lider_postgres() == replica
        # La compra confirmada antes de la caída sigue ahí (replicación sincrónica)
        assert teatro.get(f"/v1/ordenes/{confirmada['id']}").json()["butacas"] == confirmada["butacas"]
    finally:
        controlar("arrancar", primario)
    # El que se cayó vuelve como réplica del nuevo primario, y otra vez sincrónica
    esperar(lambda: sincronica() == primario, 120, f"que {primario} vuelva como réplica sincrónica")
    assert lider_postgres() == replica


def test_se_cae_la_replica_de_postgres(teatro):
    """El primario deja de esperar a la réplica (pasa a asincrónico) y se sigue vendiendo."""
    esperar_todo_sano(teatro)
    esperar(lambda: sincronica() not in ("", None), 60, "que haya una réplica sincrónica")
    replica = sincronica()
    controlar("matar", replica)
    try:
        _, tardo = esperar(lambda: vende(teatro), 30, "que se pueda comprar sin la réplica")
        print(f"sin la réplica, la primera compra salió a los {tardo:.0f} s")
        # Ya no figura como sincrónica: si ahora se cayera el primario, la réplica no lo
        # reemplaza (le faltarían ventas)
        esperar(lambda: sincronica() == "", 15, "que la réplica deje de figurar como sincrónica")
    finally:
        controlar("arrancar", replica)
    esperar(lambda: sincronica() == replica, 120, "que la réplica vuelva a estar al día")


# --------------------------------------------------------------------------- Consul
def test_se_cae_el_lider_de_consul(teatro):
    """Con 3 servidores, si se cae el líder los otros dos eligen otro (Raft, mayoría 2 de 3)."""
    esperar_todo_sano(teatro)
    servidores = consul_get("/v1/operator/raft/configuration").json()["Servers"]
    lider = next(s["Node"] for s in servidores if s["Leader"])
    controlar("matar", lider)
    try:
        # Hay líder nuevo, y no es el que se cayó
        nuevo, tardo = esperar(lambda: next((s["Node"] for s in consul_get(
            "/v1/operator/raft/configuration").json()["Servers"] if s["Leader"]), None), 30, "un líder nuevo")
        assert nuevo != lider
        print(f"Consul eligió líder nuevo ({nuevo}) en {tardo:.0f} s")
        # Las instancias que estaban anotadas en el servidor caído se vuelven a anotar en otro
        esperar(lambda: len(sanas("ordenes")) == 2 and len(sanas("acceso")) == 2, 60,
                "que todas las instancias vuelvan a estar anotadas")
        esperar(lambda: vende(teatro), 30, "que se pueda comprar")
    finally:
        controlar("arrancar", lider)
    esperar(lambda: len(consul_get("/v1/operator/raft/configuration").json()["Servers"]) == 3
            and all(s["Voter"] for s in consul_get("/v1/operator/raft/configuration").json()["Servers"]),
            60, "que vuelvan a ser 3 servidores")
    esperar_todo_sano(teatro)


@pytest.mark.skipif(not LOCAL_ENTORNO, reason="mira los dos Postgres directo: solo en el entorno sin Docker")
def test_hay_un_solo_primario_y_es_el_del_candado():
    """Después de todas las caídas de arriba: un solo nodo acepta escrituras, y es el que
    tiene el candado en Consul (nunca quedan dos primarios)."""
    import psycopg

    from ayuda import CA
    primarios = {}
    for nodo, puerto in (("postgres-1", 55432), ("postgres-2", 55433)):
        with psycopg.connect(f"postgresql://ticketstar:ticketstar@127.0.0.1:{puerto}/ticketstar"
                             f"?sslmode=verify-full&sslrootcert={CA}") as conn:
            primarios[nodo] = not conn.execute("SELECT pg_is_in_recovery()").fetchone()[0]
    assert sum(primarios.values()) == 1, primarios
    assert primarios[lider_postgres()]


# --------------------------------------------------------------------------- pagos (Entrega 6)
def test_la_pasarela_anda_lenta_y_se_abre_el_circuit_breaker(api, teatro):
    """La pasarela tarda más que nuestro timeout. Después de 3 fallas seguidas cada
    instancia de pagos deja de llamarla y contesta 503 enseguida, sin dejar a la persona
    esperando. El resto del sistema sigue, la reserva no se pierde y cuando la pasarela
    se arregla los pagos vuelven solos."""
    esperar_todo_sano(teatro)
    reserva = nueva_reserva(teatro, "socio-circuit-breaker")

    def modo(**cambios):
        api.post(f"{PASARELA}/prueba/modo", data={"demora": 0, "fallar": False, **cambios})

    modo(demora=5)  # el timeout de pagos con la pasarela es de 3 s
    tiempos = []
    try:
        for _ in range(12):
            inicio = time.time()
            respuesta = teatro.post("/v1/pagos", {"reserva_id": reserva["id"]})
            tiempos.append(time.time() - inicio)
            assert respuesta.status == 503 and "no están disponibles" in respuesta.json()["detail"]
            if len(tiempos) >= 3 and max(tiempos[-3:]) < 0.5:
                break
        else:
            raise AssertionError(f"el circuito no se abrió: {[round(t, 1) for t in tiempos]}")
        estados = {api.get(f"{GATEWAY}/estado/pagos").json()["pasarela"] for _ in range(6)}
        assert "abierto" in estados
        # Con el circuito abierto el resto sigue andando y la reserva sigue guardada
        assert teatro.get("/v1/eventos").status == 200
        assert teatro.get(f"/v1/reservas/{reserva['id']}").json()["estado"] == "activa"
    finally:
        modo()
    arreglo = time.time()
    esperar(lambda: teatro.post("/v1/pagos", {"reserva_id": reserva["id"]}).status == 201, 60,
            "que los pagos vuelvan a andar")
    lentos = [t for t in tiempos if t >= 2.5]
    print(f"{len(lentos)} pedidos esperaron el timeout (~{min(lentos):.1f} s); con el circuito abierto "
          f"el 503 salió en {min(tiempos) * 1000:.0f} ms; volvió a andar {time.time() - arreglo:.0f} s "
          f"después de arreglar la pasarela")
    teatro.delete(f"/v1/reservas/{reserva['id']}")


def test_sin_pagos_se_ve_la_cartelera_y_se_reserva(teatro):
    """Lo que dijimos en la E0: si falla pagos, el resto (por ejemplo la cartelera) sigue."""
    esperar_todo_sano(teatro)
    controlar("matar", "pagos-1", "pagos-2")
    try:
        assert teatro.get("/v1/eventos").status == 200
        reserva = nueva_reserva(teatro, "socio-sin-pagos")
        assert teatro.post("/v1/pagos", {"reserva_id": reserva["id"]}).status == 503
        assert teatro.post(f"/v1/reservas/{reserva['id']}/confirmar").status == 503
    finally:
        controlar("arrancar", "pagos-1", "pagos-2")
    esperar(lambda: len(sanas("pagos")) == 2, 60, "que pagos vuelva a la lista de Consul")
    # La reserva no se perdió: se paga apenas vuelve
    assert teatro.pagar(reserva).json()["estado"] == "confirmado"


def test_si_ordenes_esta_caido_cuando_se_aprueba_el_pago_se_confirma_cuando_vuelve(api, teatro):
    """La saga no pierde la plata cobrada: el pago queda aprobado y el reconciliador de
    pagos le pide a órdenes que confirme cuando vuelve."""
    esperar_todo_sano(teatro)
    reserva = nueva_reserva(teatro, "socio-saga")
    pago = teatro.post("/v1/pagos", {"reserva_id": reserva["id"]}).json()
    controlar("matar", "ordenes-1", "ordenes-2")
    try:
        assert pagar_preferencia(api, pago["url_pago"]).status == 200
        estado, _ = esperar(lambda: teatro.get(f"/v1/pagos/{pago['id']}").json()["estado"] == "aprobado", 20,
                            "que el pago quede aprobado (cobrado, sin confirmar)")
    finally:
        controlar("arrancar", "ordenes-1", "ordenes-2")
    vuelta = time.time()
    esperar(lambda: teatro.get(f"/v1/pagos/{pago['id']}").json()["estado"] == "confirmado", 90,
            "que el pago se confirme cuando vuelve órdenes")
    print(f"cobrado con órdenes caído; se confirmó {time.time() - vuelta:.0f} s después de prender órdenes")


def test_sin_facturacion_se_compra_igual_y_se_factura_cuando_vuelve(teatro):
    """Facturación no está en el camino de la compra: si se cae, se sigue vendiendo, el
    panel lo dice y las ventas se suman cuando vuelve (esperan en la cola de RabbitMQ)."""
    from test_avisos import facturado

    esperar_todo_sano(teatro)
    panel = Panel("teatro-avenida", "admin")
    antes, _ = esperar(lambda: facturado(panel), 30, "que el panel muestre la facturación")
    controlar("matar", "facturacion")
    try:
        ordenes = [vende(teatro), vende(teatro)]
        assert None not in ordenes
        html, _ = esperar(lambda: (h := panel.http.get("/panel/ventas").text) and "no está disponible" in h and h,
                          30, "que el panel diga que la facturación no está disponible")
        assert 'id="ventas"' in html  # el resto del panel se ve igual
    finally:
        controlar("arrancar", "facturacion")
    # Se miran esas dos órdenes y no solo el total: la compra que hace esperar_todo_sano puede
    # llegar a facturación un instante después de leer "antes".
    ids = ", ".join(f"'{uuid.UUID(orden['id'])}'" for orden in ordenes)
    _, tardo = esperar(lambda: sql(f"SELECT count(*) FROM facturacion.ventas WHERE orden_id IN ({ids})") == [("2",)],
                       60, "que se sumen las dos compras cuando vuelve facturación")
    # Y el panel lo muestra en cuanto Consul vuelve a dar a facturación por sana
    esperar(lambda: (d := facturado(panel))[0] >= antes[0] + 2 and d[1] >= antes[1] + 2 * 350, 30,
            "que el panel muestre las dos compras facturadas")
    print(f"facturación sumó las 2 compras {tardo:.1f} s después de volver")
