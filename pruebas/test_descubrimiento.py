"""El descubrimiento de servicios con Consul (Entrega 4).

Ningún servicio tiene anotada la dirección de otro: cada instancia se anota en
Consul cuando arranca y el gateway las busca ahí. Estas pruebas miran la lista
de Consul (su pantalla queda en el puerto 8500, solo en la propia máquina) y
comprueban que el gateway use justo esas instancias.

Las pruebas que apagan instancias a propósito no están acá porque necesitan
prender y apagar contenedores (ver "Probar el descubrimiento a mano" en el README).
"""
from ayuda import CONSUL, GATEWAY


def instancias_sanas(api, servicio):
    respuesta = api.get(f"{CONSUL}/v1/health/service/{servicio}?passing=true")
    assert respuesta.status == 200, "No se pudo consultar Consul"
    return [f"{i['Service']['Address']}:{i['Service']['Port']}" for i in respuesta.json()]


def test_los_servicios_estan_anotados_en_consul(api):
    for servicio in ("eventos", "ordenes"):
        assert instancias_sanas(api, servicio), f"No hay ninguna instancia sana de {servicio} en Consul"


def test_cada_instancia_se_anota_con_su_chequeo_de_salud(api):
    chequeos = api.get(f"{CONSUL}/v1/health/checks/ordenes").json()
    assert chequeos and all(c["Type"] == "http" and c["Interval"] == "5s" for c in chequeos)
    assert all(c["Status"] == "passing" for c in chequeos if c["ServiceID"].startswith("ordenes-"))


def test_el_gateway_reparte_entre_las_instancias_que_da_consul(teatro):
    # Cada respuesta de órdenes dice qué instancia la atendió (header X-Instancia).
    # Con 30 pedidos tienen que aparecer todas las instancias sanas que conoce Consul.
    sanas = instancias_sanas(teatro.api, "ordenes")
    atendieron = {teatro.get("/v1/ordenes?usuario_externo=nadie").headers["x-instancia"] for _ in range(30)}
    assert len(atendieron) == len(sanas), f"Consul tiene {sanas} y atendieron {atendieron}"


def test_el_gateway_no_tiene_direcciones_fijas():
    # Los servicios se nombran como los publica Consul (<servicio>.service.consul),
    # y el gateway le pregunta a Consul por DNS (a cualquiera de los 3 servidores, desde la E5)
    import pathlib
    conf = (pathlib.Path(__file__).resolve().parent.parent / "gateway" / "nginx.conf").read_text(encoding="utf-8")
    resolver = next(l.split() for l in conf.splitlines() if l.strip().startswith("resolver "))
    assert sum(x.endswith(":8600") for x in resolver) == 3, resolver
    destinos = [linea.split()[-1] for linea in conf.splitlines() if linea.strip().startswith("set $destino")]
    assert destinos and all(".service.consul:" in d for d in destinos), destinos


def test_el_estado_sale_de_una_instancia_anotada(api):
    for servicio in ("eventos", "ordenes"):
        assert api.get(f"{GATEWAY}/estado/{servicio}").json()["estado"] == "ok"
