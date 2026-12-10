# Pruebas

Acá están las pruebas que corremos contra el sistema levantado (ver el [README de la raíz](../README.md)). Todas entran por el gateway, igual que los pedidos de un cliente.

| Archivo | Qué prueba | Qué hace falta |
|---|---|---|
| `concurrencia.py` | El caso de concurrencia: muchos pedidos a la vez por la misma butaca. | Solo Python 3.10 o más nuevo |
| `test_compra.py` | La compra completa en un navegador: sitio del teatro, checkout, reserva, pago, mail y "Mis entradas". | pytest y Playwright |
| `test_misma_butaca.py` | Dos navegadores que eligen la misma butaca y tocan "Reservar" a la vez. | pytest y Playwright |
| `test_reglas.py` | Las reglas del diseño: que un cliente no vea nada de otro, que solo se entre por el gateway y que la reserva quede entera o no quede. | pytest y Playwright |
| `test_contratos.py` | Que cada respuesta de la API cumpla el contrato (`contratos/api-clientes.v1.yaml`): códigos de estado, campos y tipos. Al final revisa que se haya probado cada operación del contrato. | pytest y Playwright |
| `test_club.py` | La compra por la forma B en el sitio del Club Atlético, sin pasar nunca por TicketStar. | pytest y Playwright |
| `test_descubrimiento.py` | Que los servicios estén anotados en Consul y que el gateway reparta entre las instancias sanas que da Consul. | pytest y Playwright |
| `test_tls.py` | Que todo vaya cifrado: el certificado del gateway, que el 80 redirija, que los servicios, Postgres, RabbitMQ y el mail no acepten conexiones sin cifrar, y que un servicio falso anotado en Consul no reciba pedidos. | pytest (algunas, solo en el entorno sin Docker) |
| `test_autorizacion.py` | Lo que puede cada credencial: el token del checkout solo sirve para su compra, los tokens modificados no pasan y una clave revocada deja de andar. | pytest y Playwright |
| `test_panel.py` | El panel del personal: login, roles, bloqueo por intentos, límite del gateway, cookies falsificadas, CSRF y XSS. | pytest y Playwright |
| `test_puerta.py` | Las entradas con QR: de la compra a la puerta, la entrada usada dos veces (o en tres puertas a la vez), QR modificados o de otro cliente. | pytest y Playwright |
| `test_fallas.py` | Qué pasa cuando se cae cada pieza: una instancia, el Postgres primario o la réplica, el líder de Consul, RabbitMQ, la pasarela lenta (circuit breaker), pagos, órdenes en medio de un pago y facturación. Tira y prende contenedores con `docker compose kill/start`. Tarda unos 4 minutos. | pytest y Docker (se pueden saltear con `-m "not fallas"`) |
| `test_pagos.py` | Los pagos con la pasarela de prueba: tarjeta rechazada y aprobada en el checkout y en el club, avisos de la pasarela falsos, repetidos o que mienten, reserva cancelada mientras se paga (se devuelve), dos pagos para la misma reserva. | pytest, Playwright y la pasarela (`pasarela-demo`) |
| `test_avisos.py` | Los avisos al sistema del cliente (webhooks firmados): que lleguen, que el sitio rechace los mal firmados, el vencimiento activo de las reservas, un aviso publicado dos veces y el sitio del cliente caído. | pytest y Playwright |
| `test_facturacion.py` | Que cada compra se sume a lo que le facturamos a su cliente y que lo vea solo el admin. | pytest y Playwright |
| `test_fila.py` | La fila de espera: de a tandas y en orden, sin turno no se reserva, el admin la prende desde el panel, y el escenario principal de la Entrega 1 de punta a punta en el navegador. | pytest y Playwright |
| `test_cache.py` | La caché de la cartelera en el gateway: por cliente, revisando el permiso, y que se siga viendo si eventos se cae. | pytest |
| `carga/` | Pruebas de carga con k6: la cartelera, reservas con 1 y 2 instancias, y la apertura de venta con fila. Resultados en `docs/entrega-6/carga.md`. | k6 |

La lista de qué prueba cubre cada escenario de la Entrega 1 y cada punto de cada entrega está en [CASOS.md](CASOS.md).

## El caso de concurrencia

Con TicketStar levantado, desde la raíz del repo:

```bash
python pruebas/concurrencia.py
```

En cada ronda el script elige una butaca libre, abre 20 sesiones de compra y larga los 20 pedidos de reserva al mismo tiempo. Tiene que quedar una sola reserva hecha y 19 rechazos con código 409. La última ronda es con pedidos de dos butacas que se pisan entre sí, para ver que no queda media reserva hecha. Al terminar cancela las reservas, así se puede correr las veces que haga falta.

```
Ronda 1: butaca Pullman-G-16  reservas hechas: 1   rechazos (409): 19  OK   (salieron en 4 ms)
...
RESULTADO: BIEN. En las 6 rondas cada butaca quedó para un solo pedido.
```

Opciones: `--pedidos 50` para largar más pedidos por ronda, `--rondas 10` para probar más butacas y `--gateway https://127.0.0.1:8443` si el gateway no está en el puerto 443.

Como hay dos instancias de órdenes (`ordenes-1` y `ordenes-2`), al final el script muestra cuántos pedidos atendió cada una.

### Ver el problema sin el arreglo

Para mostrar que el problema existe de verdad, órdenes tiene guardada la versión ingenua de la reserva (primero mira si la butaca está libre y después la marca). Se prende con una variable:

1. En el archivo `.env` de la raíz (si no existe, copiar `.env.example`), poner `RESERVA_SIN_CONTROL=1`.
2. Aplicar el cambio: `docker compose up -d ordenes-1 ordenes-2`
3. Correr el script de nuevo. No falla en todas las rondas, porque depende de cómo se crucen los pedidos, pero en varias aparece más de una reserva para la misma butaca:

   ```
   Ronda 3: butaca Pullman-H-17  reservas hechas: 3   rechazos (409): 17  PROBLEMA
            -> 3 pedidos distintos creen que la butaca Pullman-H-17 es suya
   RESULTADO: MAL. En 2 de 6 rondas una butaca quedó para más de un pedido.
   ```

4. Volver a dejar `RESERVA_SIN_CONTROL=0` y correr otra vez `docker compose up -d ordenes`.

Las dos versiones están una al lado de la otra en [`servicios/ordenes/app/reservas.py`](../servicios/ordenes/app/reservas.py): `tomar_butaca` y `tomar_butaca_sin_control`.

## Las pruebas de navegador y de contrato

Usan [Playwright](https://playwright.dev/python/), que maneja un navegador de verdad (y también lo usamos para los pedidos a la API). Hay que tener levantados TicketStar y los sitios del teatro y del club. Van por HTTPS confiando en nuestra CA (`seguridad/certs/ca.crt`, que crea el compose la primera vez) y con las claves de la API y los usuarios de la demo (están en `ayuda.py`).

```bash
pip install -r pruebas/requirements.txt
playwright install chromium
pytest pruebas
```

Si no se quiere bajar un navegador, se puede usar el Chrome o el Edge que ya esté instalado: `pytest pruebas --browser-channel chrome` (o `msedge`). Con `--headed` se ve el navegador mientras corre.

Si el gateway no está en el puerto 443, avisarle con la misma variable que usa el compose:

```bash
PUERTO_GATEWAY=8443 pytest pruebas          # en PowerShell: $env:PUERTO_GATEWAY=8443; pytest pruebas
```

Para que las pruebas encuentren los 3 servidores de Consul (las de fallas tiran uno):

```bash
CONSUL_URL=https://127.0.0.1:8501,https://127.0.0.1:8502,https://127.0.0.1:8503 pytest pruebas
```

Las pruebas compran entradas de verdad en la base de prueba. Para volver a tener las salas vacías: `docker compose down -v` y levantar de nuevo. Sin Docker usamos un entorno portable con los mismos programas (`_herramientas/entorno-local`, fuera del repo) y `TICKETSTAR_ENTORNO=local`.

Para correr solo las de contrato: `pytest pruebas/test_contratos.py`. La otra mitad de la verificación de los contratos no necesita nada levantado: `python contratos/verificar.py` (ver [contratos/README.md](../contratos/README.md)).

### El vencimiento de la reserva

Una reserva sin pagar dura 10 minutos, así que esa prueba normalmente se saltea. Para correrla hay que levantar órdenes con una reserva corta y avisarle lo mismo a pytest:

```bash
# en .env: SEGUNDOS_RESERVA=3   y después   docker compose up -d ordenes-1 ordenes-2
SEGUNDOS_RESERVA=3 pytest pruebas -k vence
```

## Probar el canal asíncrono a mano

1. Apagar el servicio de notificaciones: `docker compose stop notificaciones`
2. Hacer una compra desde <https://localhost:3001>. Se confirma igual, porque órdenes no espera a nadie.
3. Ver el aviso esperando en la cola, en <http://localhost:15672> (usuario y clave `ticketstar`), o con:

   ```bash
   docker compose exec rabbitmq rabbitmqctl list_queues name messages consumers
   ```

4. Prender el servicio: `docker compose start notificaciones`. En unos segundos el mail aparece en <http://localhost:8025>.

Lo mismo se puede hacer apagando RabbitMQ (`docker compose stop rabbitmq`): la compra se confirma, el aviso queda guardado en la base de órdenes y sale cuando RabbitMQ vuelve.
