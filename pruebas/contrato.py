"""Para validar las respuestas reales contra los contratos de la carpeta contratos/."""
import copy
import pathlib

import yaml
from jsonschema import Draft202012Validator, ValidationError
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

CARPETA = pathlib.Path(__file__).resolve().parent.parent / "contratos"

# Qué (método, ruta, código) se validó en esta corrida, para ver que no quede nada sin probar
validadas = set()


def _estricto(nodo):
    """En las pruebas exigimos que no venga ningún campo que no esté en el contrato.

    El contrato en sí no lo prohíbe (agregar un campo es un cambio compatible), pero
    si el código devuelve algo que no está escrito, queremos enterarnos para
    documentarlo: así el contrato no se queda atrás del código.
    """
    if isinstance(nodo, dict):
        if "properties" in nodo and "additionalProperties" not in nodo:
            nodo["additionalProperties"] = False
        for valor in nodo.values():
            _estricto(valor)
    elif isinstance(nodo, list):
        for valor in nodo:
            _estricto(valor)
    return nodo


def _puntero(*partes):
    return "/" + "/".join(str(p).replace("~", "~0").replace("/", "~1") for p in partes)


class Contrato:
    def __init__(self, archivo):
        self.nombre = archivo
        self.doc = yaml.safe_load((CARPETA / archivo).read_text(encoding="utf-8"))
        recurso = Resource.from_contents(_estricto(copy.deepcopy(self.doc)), default_specification=DRAFT202012)
        self.registro = Registry().with_resource("urn:contrato", recurso)

    def operaciones(self):
        return {(metodo.upper(), ruta): op for ruta, item in self.doc["paths"].items()
                for metodo, op in item.items() if metodo in ("get", "post", "put", "patch", "delete")}

    def validar(self, metodo, ruta, respuesta):
        """Comprueba que la respuesta (de Playwright) sea una de las que el contrato
        prevé para esa ruta, y que su cuerpo cumpla el esquema. Devuelve el cuerpo.
        La ruta se escribe como en el contrato: /v1/reservas/{reserva_id}."""
        op = self.doc["paths"][ruta][metodo.lower()]
        estado = str(respuesta.status)
        assert estado in op["responses"], (
            f"{metodo} {ruta} contestó {estado}, y el contrato no prevé ese código "
            f"(prevé {sorted(op['responses'])}): {respuesta.text()[:200]}")
        validadas.add((metodo, ruta, estado))

        puntero = _puntero("paths", ruta, metodo.lower(), "responses", estado)
        definicion = op["responses"][estado]
        if "$ref" in definicion:  # por ejemplo "#/components/responses/NoExiste"
            puntero = definicion["$ref"][1:]
            definicion = self._nodo(puntero)
        contenido = definicion.get("content")
        if not contenido:
            assert respuesta.body() == b"", f"{metodo} {ruta} ({estado}) no tendría que tener cuerpo"
            return None

        tipo = respuesta.headers.get("content-type", "").split(";")[0].strip()
        assert tipo in contenido, f"{metodo} {ruta} ({estado}) vino como {tipo}, el contrato dice {list(contenido)}"
        if tipo != "application/json":
            return respuesta.text()

        datos = respuesta.json()
        esquema = {"$ref": f"urn:contrato#{puntero}{_puntero('content', 'application/json', 'schema')}"}
        validador = Draft202012Validator(esquema, registry=self.registro,
                                         format_checker=Draft202012Validator.FORMAT_CHECKER)
        try:
            validador.validate(datos)
        except ValidationError as error:
            lugar = "/".join(str(p) for p in error.absolute_path) or "(la raíz)"
            raise AssertionError(f"{metodo} {ruta} ({estado}) no cumple {self.nombre}: "
                                 f"{error.message} en {lugar}") from None
        return datos

    def _nodo(self, puntero):
        nodo = self.doc
        for parte in puntero.strip("/").split("/"):
            nodo = nodo[parte.replace("~1", "/").replace("~0", "~")]
        return nodo
