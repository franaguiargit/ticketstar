"""Verifica que el código cumpla los contratos de esta carpeta.

No hace falta tener el sistema levantado: lee los contratos, carga cada servicio
(sin conectarse a la base) y lee la configuración del gateway. Revisa:

1. Que los contratos estén bien escritos (OpenAPI 3.1 y el esquema del aviso).
2. Que cada servicio implemente exactamente las rutas que el contrato le asigna
   (x-servicio), con los mismos parámetros y los mismos campos en los pedidos.
3. Que el gateway mande cada ruta pública al servicio que dice el contrato, y que
   no publique las rutas internas.
4. Que el aviso que arma órdenes cumpla mensajes.v1.yaml, y que notificaciones
   entienda el ejemplo del contrato.

Con --comparar <tag o commit> además compara los contratos con los de esa versión
y avisa si hay algún cambio que rompe a quien ya los usa (por ejemplo, sacar un campo).

    python contratos/verificar.py
    python contratos/verificar.py --comparar v4-contratos

Necesita las dependencias de los servicios y las de contratos/requirements.txt.
"""
import argparse
import importlib
import pathlib
import re
import subprocess
import sys
from datetime import datetime, timezone

import yaml
from jsonschema import Draft202012Validator
from openapi_spec_validator import validate as validar_openapi

RAIZ = pathlib.Path(__file__).resolve().parent.parent
CONTRATOS = RAIZ / "contratos"
METODOS = ("get", "post", "put", "patch", "delete")

problemas = []


def ok(texto):
    print(f"  OK        {texto}")


def mal(texto):
    problemas.append(texto)
    print(f"  PROBLEMA  {texto}")


def leer(nombre, texto=None):
    return yaml.safe_load(texto if texto is not None else (CONTRATOS / nombre).read_text(encoding="utf-8"))


def resolver(doc, esquema):
    """Sigue los $ref locales (#/components/...) hasta llegar al esquema de verdad."""
    while isinstance(esquema, dict) and "$ref" in esquema:
        nodo = doc
        for parte in esquema["$ref"].lstrip("#/").split("/"):
            nodo = nodo[parte.replace("~1", "/").replace("~0", "~")]
        esquema = nodo
    return esquema


def tipos(doc, esquema):
    """Los tipos que acepta un esquema, escritos igual venga de FastAPI o del contrato.
    Por ejemplo {"type": ["string", "null"]} y {"anyOf": [{"type": "string"}, {"type": "null"}]}
    dan los dos {"string", "null"}. Un uuid queda como "uuid"."""
    esquema = resolver(doc, esquema or {})
    if "anyOf" in esquema or "oneOf" in esquema:
        return set().union(*(tipos(doc, e) for e in esquema.get("anyOf", esquema.get("oneOf"))))
    tipo = esquema.get("type")
    lista = set(tipo) if isinstance(tipo, list) else {tipo} if tipo else set()
    if esquema.get("format") == "uuid":
        lista = {"uuid" if t == "string" else t for t in lista}
    return lista


def operaciones(doc):
    """{(MÉTODO, ruta): operación} de un contrato OpenAPI."""
    return {(metodo.upper(), ruta): op
            for ruta, item in doc.get("paths", {}).items()
            for metodo, op in item.items() if metodo in METODOS}


def servicios_de(op):
    servicio = op.get("x-servicio")
    return set(servicio) if isinstance(servicio, list) else {servicio}


def parametros(doc, op):
    """{(lugar, nombre en minúscula si es header): (obligatorio, tipos)}"""
    salida = {}
    for p in op.get("parameters", []):
        p = resolver(doc, p)
        nombre = p["name"].lower() if p["in"] == "header" else p["name"]
        salida[(p["in"], nombre)] = (bool(p.get("required")), tipos(doc, p.get("schema")))
    return salida


def cuerpo(doc, op):
    """(propiedades con sus tipos, obligatorias) del JSON que se manda en el pedido, o None."""
    contenido = op.get("requestBody", {}).get("content", {}).get("application/json")
    if not contenido:
        return None
    esquema = resolver(doc, contenido["schema"])
    props = {n: tipos(doc, e) for n, e in esquema.get("properties", {}).items()}
    return props, set(esquema.get("required", []))


# --------------------------------------------------------------------------- 1. los contratos
def revisar_documentos(api, interno, mensajes):
    print("\n1. Los contratos están bien escritos")
    for nombre, doc in (("api-clientes.v1.yaml", api), ("interno.v1.yaml", interno)):
        try:
            validar_openapi(doc)
            ok(f"{nombre}: OpenAPI {doc['openapi']} válido, versión {doc['info']['version']}, "
               f"{len(operaciones(doc))} operaciones")
        except Exception as error:  # el validador tira distintos tipos de error
            mal(f"{nombre}: no es un OpenAPI válido: {str(error).splitlines()[0]}")
        sin_servicio = [f"{m} {r}" for (m, r), op in operaciones(doc).items() if not op.get("x-servicio")]
        if sin_servicio:
            mal(f"{nombre}: estas rutas no dicen qué servicio las atiende (x-servicio): {sin_servicio}")

    esquema = mensajes["components"]["schemas"]["OrdenConfirmada"]
    Draft202012Validator.check_schema(esquema)
    ejemplo = mensajes["components"]["messages"]["OrdenConfirmada"]["examples"][0]["payload"]
    errores = list(Draft202012Validator(esquema).iter_errors(ejemplo))
    if errores:
        mal(f"mensajes.v1.yaml: el ejemplo no cumple su propio esquema: {errores[0].message}")
    else:
        ok(f"mensajes.v1.yaml: AsyncAPI {mensajes['asyncapi']}, versión {mensajes['info']['version']}, "
           "el ejemplo cumple el esquema")


# --------------------------------------------------------------------------- 2. los servicios
def cargar_paquete(carpeta, modulo):
    """Importa servicios/<carpeta>/app/<modulo>. Todos los servicios llaman a su paquete
    "app", así que antes de cargar uno se olvida el anterior."""
    for nombre in [n for n in sys.modules if n == "app" or n.startswith("app.")]:
        del sys.modules[nombre]
    # La librería común (servicios/comun) la comparten todos
    if str(RAIZ / "servicios") not in sys.path:
        sys.path.append(str(RAIZ / "servicios"))
    sys.path.insert(0, str(RAIZ / "servicios" / carpeta))
    try:
        return importlib.import_module(f"app.{modulo}")
    finally:
        sys.path.pop(0)


def revisar_servicio(nombre, contratos):
    print(f"\n2. El servicio {nombre} cumple el contrato")
    app = cargar_paquete(nombre, "main").app
    implementado = app.openapi()
    hechas = operaciones(implementado)

    esperadas = {}
    for doc in contratos:
        for clave, op in operaciones(doc).items():
            if nombre in servicios_de(op):
                esperadas[clave] = (doc, op)

    for clave in sorted(set(hechas) - set(esperadas)):
        mal(f"{nombre} tiene la ruta {clave[0]} {clave[1]}, que no está en ningún contrato")
    for clave in sorted(set(esperadas) - set(hechas)):
        mal(f"el contrato dice que {nombre} atiende {clave[0]} {clave[1]}, pero no la tiene")

    for clave in sorted(set(hechas) & set(esperadas)):
        doc, esperada = esperadas[clave]
        hecha = hechas[clave]
        ruta = f"{clave[0]} {clave[1]}"
        diferencias = []

        p_contrato, p_codigo = parametros(doc, esperada), parametros(implementado, hecha)
        if clave[1].startswith(("/v1/", "/checkout/", "/webhooks/")):
            # X-Cliente y X-Credencial los pone el gateway: no son parte de la API pública
            # (la credencial pública es Authorization, que está en securitySchemes)
            p_codigo.pop(("header", "x-cliente"), None)
            p_codigo.pop(("header", "x-credencial"), None)
        elif ("header", "x-cliente") in p_contrato and ("header", "x-cliente") in p_codigo:
            # En el código es opcional para poder contestar un 400 claro si falta
            p_codigo[("header", "x-cliente")] = p_contrato[("header", "x-cliente")]
        for p in sorted(set(p_contrato) | set(p_codigo)):
            if p not in p_codigo:
                diferencias.append(f"le falta el parámetro {p[1]} ({p[0]})")
            elif p not in p_contrato:
                diferencias.append(f"tiene el parámetro {p[1]} ({p[0]}), que no está en el contrato")
            elif p_contrato[p] != p_codigo[p]:
                diferencias.append(f"el parámetro {p[1]} es distinto: contrato {p_contrato[p]}, código {p_codigo[p]}")

        c_contrato, c_codigo = cuerpo(doc, esperada), cuerpo(implementado, hecha)
        if (c_contrato is None) != (c_codigo is None):
            diferencias.append("uno tiene cuerpo JSON y el otro no")
        elif c_contrato:
            (props_c, oblig_c), (props_i, oblig_i) = c_contrato, c_codigo
            for campo in sorted(set(props_c) | set(props_i)):
                if campo not in props_i:
                    diferencias.append(f"el pedido no acepta el campo {campo}")
                elif campo not in props_c:
                    diferencias.append(f"el pedido acepta el campo {campo}, que no está en el contrato")
                elif props_c[campo] != props_i[campo]:
                    diferencias.append(f"el campo {campo} del pedido es distinto: "
                                       f"contrato {sorted(props_c[campo])}, código {sorted(props_i[campo])}")
            if oblig_c != oblig_i:
                diferencias.append(f"campos obligatorios distintos: contrato {sorted(oblig_c)}, código {sorted(oblig_i)}")

        exito_codigo = {c for c in hecha.get("responses", {}) if c.startswith("2")}
        exito_contrato = {c for c in esperada.get("responses", {}) if c.startswith("2")}
        if exito_codigo != exito_contrato:
            diferencias.append(f"contesta {sorted(exito_codigo)} cuando sale bien y el contrato dice {sorted(exito_contrato)}")

        if diferencias:
            for d in diferencias:
                mal(f"{nombre} {ruta}: {d}")
        else:
            ok(f"{ruta}")


# --------------------------------------------------------------------------- 3. el gateway
def bloques_del_gateway():
    """Lee gateway/nginx.conf y devuelve las locations del server de los clientes:
    [(tipo, prefijo, servicio o None)] donde tipo es "=" (exacta) o "" (por prefijo)."""
    conf = (RAIZ / "gateway" / "nginx.conf").read_text(encoding="utf-8")
    inicio = conf.index("server_name ~^(?<cliente>")
    server = conf[inicio:]
    locations = []
    for m in re.finditer(r"location\s+(=\s*)?(\S+)\s*\{(.*?)\n\s*\}", server, re.S):
        exacta, prefijo, adentro = m.group(1), m.group(2), m.group(3)
        if prefijo.startswith("@"):
            continue
        destino = re.search(r"https?://([a-z0-9-]+)\.service\.consul", adentro)
        locations.append(("=" if exacta else "", prefijo, destino.group(1) if destino else None))
    return locations


def location_para(locations, ruta):
    """La location que usaría nginx para una ruta (la exacta, o el prefijo más largo).
    Los {parámetros} de la ruta se cambian por un valor de ejemplo."""
    ejemplo = re.sub(r"\{[^}]+\}", "1", ruta)
    exactas = [l for l in locations if l[0] == "=" and l[1] == ejemplo]
    if exactas:
        return exactas[0]
    candidatas = [l for l in locations if l[0] == "" and ejemplo.startswith(l[1])]
    return max(candidatas, key=lambda l: len(l[1]))


def revisar_gateway(api, interno):
    print("\n3. El gateway manda cada ruta al servicio que dice el contrato")
    locations = bloques_del_gateway()
    for (metodo, ruta), op in sorted(operaciones(api).items()):
        _, prefijo, servicio = location_para(locations, ruta)
        esperado = op["x-servicio"]
        if servicio == esperado:
            ok(f"{metodo} {ruta} -> {servicio} (location {prefijo})")
        else:
            mal(f"{metodo} {ruta}: el contrato dice {esperado} y el gateway la manda a {servicio} (location {prefijo})")
    for (metodo, ruta), op in sorted(operaciones(interno).items()):
        _, prefijo, servicio = location_para(locations, ruta)
        if servicio is None:
            ok(f"{metodo} {ruta} es interna y el gateway no la publica")
        else:
            mal(f"{metodo} {ruta} es interna pero el gateway la publica (location {prefijo} -> {servicio})")


# --------------------------------------------------------------------------- 4. los avisos
def revisar_mensajes(mensajes):
    print("\n4. Los avisos por RabbitMQ cumplen mensajes.v1.yaml")
    canal = mensajes["channels"]["ordenConfirmada"]
    direccion = canal["address"]
    exchange = canal["bindings"]["amqp"]["exchange"]["name"]
    esquema = mensajes["components"]["schemas"]["OrdenConfirmada"]
    ejemplo = mensajes["components"]["messages"]["OrdenConfirmada"]["examples"][0]["payload"]

    # El que publica: órdenes
    reservas = cargar_paquete("ordenes", "reservas")
    publicador = cargar_paquete("ordenes", "mensajes")
    if (publicador.EXCHANGE, reservas.AVISO_ORDEN_CONFIRMADA) == (exchange, direccion):
        ok(f"órdenes publica en el exchange {exchange} con la clave {direccion}")
    else:
        mal(f"órdenes publica en {publicador.EXCHANGE} / {reservas.AVISO_ORDEN_CONFIRMADA} "
            f"y el contrato dice {exchange} / {direccion}")
    # Una orden tal como la devuelve la base (la misma consulta DATOS_ORDEN de reservas.py)
    orden = {
        "id": "3f2a9c1b-6d1e-4c55-9a0e-2b7c1d9e8f10", "codigo": "3F2A9C1B",
        "reserva_id": "9b1d2c3e-0000-4000-8000-000000000001", "usuario_externo": "socio-1024",
        "email": None, "butacas": ["Platea-A-1"], "total": 9000,
        "creada": datetime.now(timezone.utc), "funcion_id": 6, "evento": "Noche de stand up",
        "lugar": "Sala chica", "fecha": datetime(2026, 12, 14, 22, 0),
        "entradas": [{"id": "7d1c2a0e-3b7f-4c1e-9a55-2f0d6c8b1e01", "butaca": "Platea-A-1",
                      "codigo": "TS1.eyJlIjoiN2QxYyJ9.ZmlybWE", "estado": "valida", "qr_svg": "<svg/>"}],
    }
    aviso = reservas.aviso_orden_confirmada(orden, "teatro-avenida", "Teatro Avenida")
    errores = list(Draft202012Validator(esquema, format_checker=Draft202012Validator.FORMAT_CHECKER).iter_errors(aviso))
    sobran = set(aviso) - set(esquema["properties"])
    if errores:
        mal(f"el aviso que arma órdenes no cumple el contrato: {errores[0].message}")
    elif sobran:
        mal(f"el aviso que arma órdenes tiene campos que no están en el contrato: {sorted(sobran)}")
    else:
        ok("el aviso que arma órdenes cumple el esquema del contrato")

    # El que escucha: notificaciones
    notif = cargar_paquete("notificaciones", "main")
    if (notif.EXCHANGE, notif.AVISO) == (exchange, direccion):
        ok(f"notificaciones escucha el exchange {exchange} con la clave {direccion}")
    else:
        mal(f"notificaciones escucha {notif.EXCHANGE} / {notif.AVISO} y el contrato dice {exchange} / {direccion}")
    try:
        mail = notif.armar_mail(ejemplo)
        assert ejemplo["codigo"] in mail["Subject"] and mail["To"] == ejemplo["email"]
        ok("notificaciones arma el mail con el ejemplo del contrato")
    except Exception as error:  # cualquier error acá es que no entiende el aviso
        mal(f"notificaciones no puede armar el mail con el ejemplo del contrato: {error!r}")

    # Entrega 6: los avisos nuevos (reserva.vencida, pago.reembolsado) y los que escuchan
    def cumple(nombre, quien, aviso):
        esquema = mensajes["components"]["schemas"][nombre]
        errores = list(Draft202012Validator(esquema, format_checker=Draft202012Validator.FORMAT_CHECKER)
                       .iter_errors(aviso))
        sobran = set(aviso) - set(esquema["properties"])
        if errores:
            mal(f"el aviso {nombre} que arma {quien} no cumple el contrato: {errores[0].message}")
        elif sobran:
            mal(f"el aviso {nombre} que arma {quien} tiene campos que no están en el contrato: {sorted(sobran)}")
        else:
            ok(f"el aviso {nombre} que arma {quien} cumple el esquema del contrato")

    direcciones = {nombre: canal["address"] for nombre, canal in mensajes["channels"].items()}
    if reservas.AVISO_RESERVA_VENCIDA == direcciones["reservaVencida"]:
        ok(f"órdenes publica las reservas vencidas con la clave {reservas.AVISO_RESERVA_VENCIDA}")
    else:
        mal(f"órdenes publica {reservas.AVISO_RESERVA_VENCIDA} y el contrato dice {direcciones['reservaVencida']}")
    cumple("ReservaVencida", "órdenes", reservas.aviso_reserva_vencida({
        "id": "9b1d2c3e-5f60-4a71-8b92-0c1d2e3f4a5b", "sesion_id": "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d",
        "cliente": "teatro-avenida", "usuario_externo": "socio-1024", "funcion_id": 6,
        "butacas": ["Platea-A-1"], "total": 9000, "vence": datetime.now(timezone.utc)}))

    pagos = cargar_paquete("pagos", "main")
    if pagos.AVISO_PAGO_REEMBOLSADO == direcciones["pagoReembolsado"]:
        ok(f"pagos publica las devoluciones con la clave {pagos.AVISO_PAGO_REEMBOLSADO}")
    else:
        mal(f"pagos publica {pagos.AVISO_PAGO_REEMBOLSADO} y el contrato dice {direcciones['pagoReembolsado']}")
    cumple("PagoReembolsado", "pagos", pagos.aviso_pago_reembolsado(
        {"id": "4c5d6e7f-8091-4a2b-9c3d-4e5f60718293", "reserva_id": "9b1d2c3e-5f60-4a71-8b92-0c1d2e3f4a5b",
         "cliente": "teatro-avenida", "monto": 9000}, "La reserva venció"))

    # Los que escuchan: cada operación "receive" del contrato tiene que estar atada en el código
    facturacion = cargar_paquete("facturacion", "main")
    avisos = cargar_paquete("notificaciones", "avisos_clientes")
    atados = {"facturacion": {facturacion.AVISO} if facturacion.EXCHANGE == exchange else set(),
              "avisos-clientes": set(avisos.TIPOS) if avisos.EXCHANGE == exchange else set()}
    for nombre, op in mensajes["operations"].items():
        cola = op.get("x-cola", op["x-servicio"])
        if op["action"] != "receive" or cola not in atados:
            continue
        clave = direcciones[op["channel"]["$ref"].split("/")[-1]]
        if clave in atados[cola]:
            ok(f"la cola {cola} ({op['x-servicio']}) escucha {clave} ({nombre})")
        else:
            mal(f"el contrato dice que la cola {cola} escucha {clave} ({nombre}) y el código no la ata")
    if atados["avisos-clientes"] - set(direcciones.values()):
        mal(f"avisos-clientes escucha claves que no están en el contrato: {sorted(atados['avisos-clientes'] - set(direcciones.values()))}")


# --------------------------------------------------------------------------- 5. cambios que rompen
def comparar_esquemas(doc_v, viejo, doc_n, nuevo, donde, rompe, sentido):
    """Compara dos esquemas. sentido="respuesta": rompe si falta algo que antes venía.
    sentido="pedido": rompe si ahora se exige algo que antes no."""
    viejo, nuevo = resolver(doc_v, viejo or {}), resolver(doc_n, nuevo or {})
    tv, tn = tipos(doc_v, viejo), tipos(doc_n, nuevo)
    if sentido == "respuesta" and not tn <= tv | {None}:
        rompe(f"{donde}: ahora puede venir como {sorted(tn - tv)} (antes {sorted(tv)})")
    if sentido == "pedido" and not tv <= tn:
        rompe(f"{donde}: ya no acepta {sorted(tv - tn)}")
    if sentido == "respuesta" and "enum" in nuevo and set(nuevo["enum"]) - set(viejo.get("enum", nuevo["enum"])):
        rompe(f"{donde}: puede traer valores nuevos {sorted(set(nuevo['enum']) - set(viejo['enum']))}")
    pv, pn = viejo.get("properties", {}), nuevo.get("properties", {})
    rv, rn = set(viejo.get("required", [])), set(nuevo.get("required", []))
    if sentido == "respuesta":
        for campo in sorted(set(pv) - set(pn)):
            rompe(f"{donde}: se sacó el campo {campo}")
        for campo in sorted((rv - rn) & set(pn)):
            rompe(f"{donde}: el campo {campo} antes venía siempre y ahora puede no venir")
    else:
        for campo in sorted(rn - rv):
            rompe(f"{donde}: ahora es obligatorio mandar {campo}")
    for campo in sorted(set(pv) & set(pn)):
        comparar_esquemas(doc_v, pv[campo], doc_n, pn[campo], f"{donde}.{campo}", rompe, sentido)
    if "items" in viejo and "items" in nuevo:
        comparar_esquemas(doc_v, viejo["items"], doc_n, nuevo["items"], f"{donde}[]", rompe, sentido)


def comparar_con(ref):
    print(f"\n5. Cambios en los contratos desde {ref}")
    antes = 0
    for nombre in ("api-clientes.v1.yaml", "interno.v1.yaml"):
        try:
            texto = subprocess.run(["git", "show", f"{ref}:contratos/{nombre}"], cwd=RAIZ, check=True,
                                   capture_output=True, text=True, encoding="utf-8").stdout
        except subprocess.CalledProcessError:
            print(f"  (en {ref} no existía {nombre}, no hay con qué comparar)")
            continue
        viejo, nuevo = leer(nombre, texto), leer(nombre)
        antes += 1

        def rompe(texto, nombre=nombre):
            mal(f"{nombre}: ROMPE {texto}")

        ops_v, ops_n = operaciones(viejo), operaciones(nuevo)
        for clave in sorted(set(ops_v) - set(ops_n)):
            rompe(f"se sacó {clave[0]} {clave[1]}")
        for clave in sorted(set(ops_n) - set(ops_v)):
            ok(f"{nombre}: ruta nueva {clave[0]} {clave[1]} (compatible)")
        for clave in sorted(set(ops_v) & set(ops_n)):
            ov, on = ops_v[clave], ops_n[clave]
            ruta = f"{clave[0]} {clave[1]}"
            pv, pn = parametros(viejo, ov), parametros(nuevo, on)
            for p in sorted(set(pn) - set(pv)):
                if pn[p][0]:
                    rompe(f"{ruta}: ahora pide el parámetro obligatorio {p[1]} ({p[0]})")
            for p in sorted(set(pv) - set(pn)):
                rompe(f"{ruta}: se sacó el parámetro {p[1]} ({p[0]})")
            seg_v = ov.get("security", viejo.get("security", []))
            seg_n = on.get("security", nuevo.get("security", []))
            if seg_n and seg_n != seg_v and {} not in seg_n:
                rompe(f"{ruta}: ahora pide autenticación ({seg_n})")
            cv = ov.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema")
            cn = on.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema")
            if cv or cn:
                comparar_esquemas(viejo, cv, nuevo, cn, f"{ruta} (pedido)", rompe, "pedido")
            for codigo, rv in ov.get("responses", {}).items():
                rn = on.get("responses", {}).get(codigo)
                if rn is None:
                    if codigo.startswith("2"):
                        rompe(f"{ruta}: ya no contesta {codigo}")
                    continue
                ev = resolver(viejo, rv).get("content", {}).get("application/json", {}).get("schema")
                en = resolver(nuevo, rn).get("content", {}).get("application/json", {}).get("schema")
                if ev and en:
                    comparar_esquemas(viejo, ev, nuevo, en, f"{ruta} ({codigo})", rompe, "respuesta")
    if antes and not any("ROMPE" in p for p in problemas):
        ok("no hay cambios que rompan a quien ya usa la v1")


def main():
    argumentos = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    argumentos.add_argument("--comparar", metavar="REF", help="tag o commit con el que comparar los contratos")
    opciones = argumentos.parse_args()

    api, interno, mensajes = leer("api-clientes.v1.yaml"), leer("interno.v1.yaml"), leer("mensajes.v1.yaml")
    revisar_documentos(api, interno, mensajes)
    revisar_servicio("eventos", [api, interno])
    revisar_servicio("ordenes", [api, interno])
    revisar_servicio("acceso", [api, interno])
    revisar_servicio("pagos", [api, interno])
    revisar_servicio("facturacion", [api, interno])
    revisar_gateway(api, interno)
    revisar_mensajes(mensajes)
    if opciones.comparar:
        comparar_con(opciones.comparar)

    print()
    if problemas:
        print(f"RESULTADO: MAL. Hay {len(problemas)} problema(s) entre los contratos y el código.")
        sys.exit(1)
    print("RESULTADO: BIEN. El código cumple los contratos.")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
