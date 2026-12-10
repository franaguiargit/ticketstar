# Contratos de interfaz

Acá está escrito cómo se habla con cada parte de TicketStar. Es lo único que un componente puede saber de otro: qué rutas tiene, qué hay que mandarle y qué contesta. Si algo no está en estos archivos, nadie puede contar con eso.

Los escribimos primero y el código los sigue a ellos, no al revés. El sitio del Club Atlético (`clientes-demo/club-atletico`) lo armamos mirando solo `api-clientes.v1.yaml`, sin abrir el código de los servicios.

| Archivo | Formato | Qué describe | Quién lo cumple | Quién lo usa |
|---|---|---|---|---|
| [`api-clientes.v1.yaml`](api-clientes.v1.yaml) | OpenAPI 3.1 | La API que usan los sistemas de los clientes, por el gateway. 12 operaciones. | eventos y ordenes (cada ruta dice cuál en `x-servicio`) | Sitio del teatro (forma A), sitio del club (forma B) |
| [`interno.v1.yaml`](interno.v1.yaml) | OpenAPI 3.1 | Las rutas que se llaman nuestros servicios entre ellos por la red interna, y `/salud`. | eventos (y `/salud` todos) | ordenes, Consul |
| [`mensajes.v1.yaml`](mensajes.v1.yaml) | AsyncAPI 3.0 | El aviso `orden.confirmada` que va por RabbitMQ. | ordenes (lo publica) | notificaciones (lo escucha) |

## Cómo verlos

Son archivos YAML comunes. Para verlos lindos se pueden pegar en <https://editor.swagger.io> (los dos OpenAPI) o en <https://studio.asyncapi.com> (el de los mensajes). También se pueden importar en Postman (Import, y elegir el archivo): arma una colección con todas las rutas.

## Reglas de versión

La versión está en tres lugares que tienen que coincidir: el nombre del archivo (`v1`), el campo `info.version` (`1.0.0`) y, en la API, el comienzo de cada ruta (`/v1/...`).

Mientras sea v1 **solo se hacen cambios compatibles**, que suben el número del medio (1.0.0 a 1.1.0):

- agregar una ruta nueva
- agregar un campo nuevo a una respuesta (por eso quien usa la API tiene que ignorar los campos que no conoce)
- agregar un campo opcional a un pedido

Estos cambios **rompen** a quien ya usa la API y no se pueden hacer en la v1:

- sacar o cambiarle el nombre a una ruta o a un campo
- cambiarle el tipo a un campo
- hacer obligatorio algo que era opcional, o pedir algo nuevo obligatorio (un parámetro, un header, autenticación)
- que una respuesta pueda traer un valor nuevo en un campo de lista cerrada (por ejemplo un estado nuevo de butaca)

Si hace falta uno de esos cambios, se hace una v2 (`api-clientes.v2.yaml`, rutas `/v2/...`) y la v1 sigue andando un tiempo para que los clientes se pasen con calma.

Una excepción, a propósito: en la Entrega 5 la API empezó a pedir credencial (versión 1.1.0), que según estas reglas rompe. Lo hicimos dentro de la v1 porque todavía no hay clientes reales y los dos sitios de prueba son nuestros. `verificar.py --comparar v4-contratos` lo marca como cambio que rompe, y está bien que lo marque.

En la Entrega 6 (versión 1.2.0) pasó lo mismo con el pago: `confirmar` sin un pago aprobado ahora contesta 402. La 1.0 ya decía que el pago era provisorio ("por ahora simulado"), pero igual es un cambio que rompe y lo hicimos en la v1 por la misma razón. El resto de la 1.2.0 sí es compatible: rutas nuevas (`/v1/pagos`, el turno de la fila), campos nuevos en las respuestas, la sección `webhooks` (los avisos que le mandamos a cada cliente) y, en `mensajes.v1.yaml`, los avisos `reserva.vencida` y `pago.reembolsado`.

Por dentro cada servicio puede cambiar lo que quiera mientras cumpla el contrato. Por ejemplo, en esta entrega eventos dejó de guardar la capacidad de cada función y ahora la calcula con los sectores de la sala: la columna desapareció de la base, pero el campo `capacidad` sigue saliendo igual y nadie se enteró.

## Cómo se verifica

Que el código cumpla los contratos no depende de que nos acordemos: hay dos verificaciones que se corren solas.

**1. Mirando el código** (no hace falta levantar nada):

```bash
pip install -r contratos/requirements.txt -r servicios/eventos/requirements.txt -r servicios/ordenes/requirements.txt -r servicios/notificaciones/requirements.txt
python contratos/verificar.py
```

Revisa que los contratos estén bien escritos, que cada servicio tenga exactamente las rutas que el contrato le asigna (con los mismos parámetros y campos), que el gateway mande cada ruta al servicio que corresponde y no publique las internas, y que el aviso que arma órdenes cumpla `mensajes.v1.yaml`. Si algo no coincide, dice qué y termina con error.

Con `--comparar` además compara con los contratos de una versión anterior y avisa si hay algún cambio que rompe:

```bash
python contratos/verificar.py --comparar v4-contratos
```

**2. Con el sistema andando:** `pruebas/test_contratos.py` hace pedidos de verdad por el gateway y valida cada respuesta contra el contrato: que el código de estado sea uno de los previstos y que el cuerpo tenga los campos y tipos escritos. En las pruebas además se exige que no venga ningún campo que no esté documentado, así el contrato no se queda atrás del código. Al final revisa que se haya probado cada operación del contrato (ver [pruebas/README.md](../pruebas/README.md)).

## Si hay que cambiar algo

1. Primero se cambia el contrato.
2. Se corre `python contratos/verificar.py --comparar <último tag>`. Si dice que rompe, se piensa de nuevo (o se hace una v2).
3. Recién ahí se cambia el código, hasta que `verificar.py` y `pytest pruebas/test_contratos.py` den bien.

## Descubrimiento de servicios

Los contratos dicen *qué* tiene cada servicio. *Dónde* está lo dice Consul: ningún servicio tiene anotada la dirección de otro. Cada instancia se anota sola en Consul cuando arranca, con su dirección y su `/salud`, y Consul la saca si deja de contestar. El gateway pregunta por DNS (`ordenes.service.consul`) y órdenes por la API de Consul. Está explicado en el [README principal](../README.md#descubrimiento-de-servicios).
