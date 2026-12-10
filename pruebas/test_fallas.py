"""Qué pasa cuando se cae cada pieza (Entrega 5, confiabilidad).

Cada prueba tira una pieza de golpe (como si se cortara la luz de esa máquina), mira que
el sistema siga vendiendo o que se recupere solo, y la vuelve a prender. Los tiempos que
se miden son los del informe. Necesitan poder apagar y prender cosas: docker compose
(kill/start) o, en el entorno sin Docker, entorno.py.
"""
import json
import time

import pytest

from ayuda import LOCAL_ENTORNO, Panel, comprar, consul_get, controlar, esperar, esperar_mail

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
    esperar(lambda: len(sanas("ordenes")) == 2 and len(sanas("acceso")) == 2 and sanas("eventos"),
            segundos, "todas las instancias sanas en Consul")
    esperar(lambda: vende(cliente), segundos, "que se pueda comprar")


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
