# TicketStar

Proyecto final de **Programación Distribuida y Componentes**.

TicketStar es un servicio de venta de entradas que se le ofrece a teatros, clubes y productoras. Cada cliente sigue teniendo su propia página y sus propios usuarios, y se conecta con nosotros por una API. Nosotros resolvemos la venta: la cartelera, la reserva de butacas, el pago, la entrada con QR y el control en la puerta. Cada cliente entra por su propio subdominio (`teatro-avenida.ticketstar...`).

**Integrantes:** Francisco Aguiar y Rodrigo Rodriguez.

## Entregas

| Entrega | Tag | Documentación |
|---|---|---|
| 0. Plan del proyecto | `v0-plan` | [docs/entrega-0](docs/entrega-0) |
| 1. Propuesta de arquitectura (4+1) | `v1-propuesta` | [docs/entrega-1](docs/entrega-1) |
| 2. Infraestructura | `v2-infraestructura` | [docs/entrega-2](docs/entrega-2) |
| 3. Comunicación síncrona y asíncrona | `v3-comunicacion` | [docs/entrega-3](docs/entrega-3) |
| 4. Contratos de interfaz y descubrimiento de servicios | `v4-contratos` | [docs/entrega-4](docs/entrega-4) |
| 5. Seguridad y confiabilidad | `v5-seguridad` | [docs/entrega-5](docs/entrega-5) |
| 6. Integración final: patrones, escalabilidad, demo y defensa | `v6-final` | [docs/entrega-6](docs/entrega-6) |

## Qué hay andando (Entrega 6)

Está el escenario principal de la Entrega 1 completo: la persona entra al sitio del cliente, espera su turno en la fila si la función está muy pedida, elige butacas, paga con la cuenta del cliente en la pasarela, recibe el mail con las entradas, al cliente le llega el aviso, y en la puerta se valida el QR. En la Entrega 6 se agregó:

- Pagos: un servicio de pagos (dos instancias) y una pasarela de prueba aparte ([`pasarela-demo/`](pasarela-demo)), genérica, que cobra con la cuenta de cada cliente. Circuit breaker si la pasarela anda mal, aviso de la pasarela firmado y verificado, y saga con compensación: si un pago aprobado no se puede usar (la reserva venció), se devuelve solo.
- Fila de espera para las funciones con mucha demanda: el cliente la prende desde el panel y la gente entra de a tandas, viendo cuántos tiene adelante.
- Avisos al sistema del cliente (webhooks firmados con reintentos), vencimiento activo de las reservas y facturación (lo que le cobramos a cada cliente por entrada vendida).
- Caché de la cartelera en el gateway, pool de conexiones a la base y pruebas de carga con k6 ([docs/entrega-6/carga.md](docs/entrega-6/carga.md)).
- La matriz de casos de uso contra pruebas: [pruebas/CASOS.md](pruebas/CASOS.md).

En la Entrega 5 se había agregado:

- Seguridad: la API pide credencial (la clave del sistema de cada cliente, o el token de nuestro checkout), el personal de cada cliente tiene usuarios con roles en un panel (`/panel`) y todo va cifrado con TLS. El informe de amenazas está en [docs/entrega-5/amenazas.md](docs/entrega-5/amenazas.md).
- Entradas con QR firmado y la validación en la puerta: cada entrada sirve una sola vez, aunque la lean dos puertas a la vez.
- Réplicas: dos instancias de órdenes y de acceso, dos nodos de Postgres (si se cae el primario, la réplica toma su lugar sola) y tres servidores de Consul.

Antes (Entrega 4) se habían agregado los contratos de cada interfaz ([`contratos/`](contratos)), el descubrimiento de servicios con Consul y el segundo cliente de prueba.

Son cuatro sistemas separados, cada uno con su propio `docker compose`:

**TicketStar** (este repo, `docker-compose.yml` de la raíz)

| Contenedor | Qué hace | Se ve desde afuera |
|---|---|---|
| `gateway` | nginx. Mira el subdominio para saber de qué cliente es el pedido, le pide a acceso que revise la credencial y lo manda al servicio que corresponde. | Sí, puertos 443 (HTTPS) y 80 (redirige a HTTPS) |
| `acceso-1`, `acceso-2` | Python + FastAPI. Claves de la API, tokens del checkout, usuarios del personal (panel) y validación de las entradas en la puerta. | No |
| `eventos` | Python + FastAPI. La cartelera de cada cliente: eventos, funciones y cómo es cada sala. | No |
| `ordenes-1`, `ordenes-2` | Python + FastAPI. Sesiones de compra, reserva de butacas, órdenes, entradas con QR y la página de checkout. | No |
| `pagos-1`, `pagos-2` | Python + FastAPI. Los pagos de cada reserva con la cuenta del cliente en la pasarela, el circuit breaker y las devoluciones. Recibe el aviso de la pasarela. | Solo `/webhooks/pasarela`, por el gateway |
| `notificaciones` | Python. Escucha la cola y manda el mail de cada compra, con los QR. Desde la E6 también le avisa al sistema de cada cliente (webhooks). No tiene API. | No |
| `facturacion` | Python + FastAPI. Escucha las compras confirmadas y suma lo que le cobramos a cada cliente. | No |
| `postgres-1`, `postgres-2` | Postgres 17 con nuestro supervisor (`bases/postgres/nodo.py`): uno es el primario y el otro su réplica sincrónica. | No |
| `consul-1`, `consul-2`, `consul-3` | Consul 2.1. El registro de servicios (y el candado que dice cuál Postgres es el primario). | Solo su API y su pantalla, en esta máquina (8501 a 8503) |
| `rabbitmq` | RabbitMQ 4.3, solo con TLS. La cola de avisos entre nuestros servicios. | Solo su consola, en esta máquina (15672) |
| `mail` | Mailpit. Una casilla de prueba que hace de servidor de mail de afuera. | Solo su pantalla, en esta máquina (8025) |
| `certificados` | Corre una vez al principio: crea la CA de desarrollo y los certificados ([`seguridad/certificados.py`](seguridad/certificados.py)). | No |

**Sitio del Teatro Avenida** (`clientes-demo/teatro-avenida`)

Es un cliente de prueba hecho en Node, como si fuera el sistema de otra empresa. Muestra la cartelera que le pide a TicketStar, abre la compra y manda a la persona a nuestro checkout (forma A). Cuando vuelve, le muestra sus entradas. Corre en el puerto 3001.

**Pasarela de pagos de prueba** (`pasarela-demo`)

Hace de pasarela de pagos de afuera (no imita a ninguna real). Cada cliente tiene su cuenta y su secreto. Tiene su página de pago, cobra, devuelve y avisa por webhook firmado. Tarjetas de prueba: 4111 1111 1111 1111 aprueba y 4000 0000 0000 0002 rechaza. Corre en el puerto 3003.

**Sitio del Club Atlético** (`clientes-demo/club-atletico`)

El segundo cliente de prueba, también en Node. Usa la forma B: la persona nunca sale del sitio del club. El club dibuja sus propias ubicaciones del estadio, tiene su propio paso de pago y a TicketStar solo le habla por la API. Lo escribimos mirando únicamente el contrato. Corre en el puerto 3002.

### Cómo se comunican

| De | A | Cómo | Por qué |
|---|---|---|---|
| Sitio del teatro y checkout | gateway y servicios | REST (síncrono) | Hay una persona esperando la respuesta en la pantalla. |
| `ordenes` | `eventos` | REST (síncrono), por la red interna | Para armar las butacas de una función, órdenes necesita saber en ese momento cómo es la sala. |
| gateway y `ordenes` | `consul` | DNS (gateway) y HTTP (órdenes) | Para saber en qué dirección está cada instancia sana de un servicio. |
| gateway | `acceso` | Una subconsulta REST por cada pedido (`auth_request`) | Para saber si la credencial vale y qué puede hacer antes de pasar el pedido. |
| `ordenes` | `notificaciones` | Mensajes por RabbitMQ (asíncrono) | Nadie espera el mail mirando la pantalla. Si notificaciones está apagado, el aviso queda en la cola. |
| `ordenes` y `pagos` | `facturacion` y `notificaciones` | Mensajes por RabbitMQ (orden.confirmada, reserva.vencida, pago.reembolsado) | Facturación y los avisos a los clientes no son parte de la compra: si están caídos se ponen al día después. |
| `pagos` | pasarela | REST (síncrono), con timeout y circuit breaker | Para crear el cobro o verificar un pago hay que esperar la respuesta; si la pasarela anda mal, cortamos rápido. |
| pasarela | `pagos` | Webhook firmado (por el gateway) | La pasarela nos avisa cuando se aprueba un pago, aunque la persona cierre la página. |
| `pagos` | `ordenes` | REST (síncrono), por la red interna | Para confirmar la compra en cuanto se aprueba el pago. Si órdenes está caído, pagos lo reintenta. |
| `notificaciones` | sitios de los clientes | Webhook firmado con reintentos | Para que el cliente se entere de lo que pasó aunque la persona no vuelva a su sitio. |

Todas estas conexiones van cifradas con TLS, y cada uno verifica el certificado del otro lado. La explicación completa está en los informes de la [Entrega 3](docs/entrega-3), la [Entrega 4](docs/entrega-4), la [Entrega 5](docs/entrega-5) y la [Entrega 6](docs/entrega-6).

## Cómo levantarlo

### Requisitos

- Docker Desktop (o Docker Engine con el plugin `compose`).
- git.
- Los puertos 443, 80, 3001, 3002 y 3003 libres, y también el 8025, del 8501 al 8503 y el 15672 (se abren solo en la propia máquina). Si el 443 o el 80 están ocupados, ver [Problemas comunes](#problemas-comunes).
- Para las pruebas, Python 3.10 o más nuevo.

### Paso a paso

1. Clonar el repo y entrar a la carpeta:

   ```bash
   git clone https://github.com/franaguiargit/ticketstar.git
   cd ticketstar
   ```

2. Levantar TicketStar (la primera vez tarda un poco porque construye las imágenes y crea los certificados):

   ```bash
   docker compose up -d --build
   ```

3. Ver que estén los 18 contenedores corriendo (`certificados` aparece terminado: corre una vez y listo):

   ```bash
   docker compose ps
   ```

4. Probar la API con cada cliente. Sin la clave contesta 401; con la clave, cada subdominio devuelve solo sus propios eventos:

   ```bash
   curl --cacert seguridad/certs/ca.crt https://teatro-avenida.ticketstar.localhost/v1/eventos
   curl --cacert seguridad/certs/ca.crt -H "Authorization: Bearer tsk_teatro_demo_9f2c4e1ab7d84c3e" https://teatro-avenida.ticketstar.localhost/v1/eventos
   curl --cacert seguridad/certs/ca.crt -H "Authorization: Bearer tsk_club_demo_51be07c3a9e24f6d" https://club-atletico.ticketstar.localhost/v1/eventos
   ```

   `--cacert` le dice a curl que confíe en nuestra CA de desarrollo. Los subdominios de `localhost` apuntan a la propia máquina, así que no hace falta tocar el archivo `hosts`.

5. Levantar los sitios de los dos clientes y la pasarela de pagos de prueba, que están en otros compose:

   ```bash
   docker compose -f clientes-demo/teatro-avenida/docker-compose.yml up -d --build
   docker compose -f clientes-demo/club-atletico/docker-compose.yml up -d --build
   docker compose -f pasarela-demo/docker-compose.yml up -d --build
   ```

6. Abrir <https://localhost:3001> (el navegador avisa que no conoce la CA: aceptar el aviso, o importar `seguridad/certs/ca.crt` como autoridad de confianza), tocar "Comprar entradas" en algún evento y hacer la compra: elegir las butacas en el mapa, "Reservar" y "Pagar". El checkout es de TicketStar y está en `teatro-avenida.ticketstar.localhost`. El pago se hace en la pasarela de prueba con la tarjeta 4111 1111 1111 1111 (la 4000 0000 0000 0002 la rechaza). Para ver la fila de espera, prenderla desde el panel en "Concierto de fin de año" (paso 9).

7. Ver el mail de la compra, con el QR de cada entrada, en la casilla de prueba, <http://localhost:8025>, y la compra con sus QR en "Mis entradas" del sitio del teatro.

8. Hacer lo mismo en el sitio del club, <https://localhost:3002> (forma B): "Elegir ubicación", marcar las ubicaciones en el estadio, "Reservar" y "Pagar". Acá no se pasa por el checkout de TicketStar.

9. Entrar al panel del teatro, <https://teatro-avenida.ticketstar.localhost/panel>, con `jorge` / `Puerta-Teatro-2026` (rol puerta), y pegar el código de una entrada (está en el atributo `data-codigo` del QR en "Mis entradas", o se escanea con la cámara del celular). La primera vez dice "Puede pasar" y la segunda "ya usada". Con `lucia` / `Admin-Teatro-2026` (admin) se ven además las ventas, los usuarios y las claves de la API. En el club son `marta` / `Admin-Club-2026` y `pedro` / `Puerta-Club-2026`.

### Descubrimiento de servicios

Cada instancia de `eventos` y de `ordenes` se anota sola en Consul cuando arranca, con su dirección y su ruta `/salud`. Consul consulta esa ruta cada 5 segundos y, si una instancia no contesta, deja de darla. El gateway le pregunta a Consul por DNS (`ordenes.service.consul`) y reparte los pedidos entre las instancias sanas; órdenes le pregunta por la API de Consul dónde está eventos. Ningún archivo tiene la dirección de un servicio escrita.

Hay dos instancias de órdenes (`ordenes-1` y `ordenes-2`) y en la pantalla de Consul, <https://localhost:8501/ui>, aparecen las dos con su chequeo en verde. Cada respuesta de órdenes trae el header `X-Instancia`, y pidiendo varias veces se ve que atienden las dos:

```bash
curl -s --cacert seguridad/certs/ca.crt -H "Authorization: Bearer tsk_teatro_demo_9f2c4e1ab7d84c3e" -D - -o /dev/null https://teatro-avenida.ticketstar.localhost/v1/funciones/1/butacas | grep -i x-instancia
```

Si se apaga una con `docker compose stop ordenes-2`, al apagarse se borra sola de Consul. Si se cae de golpe (`docker compose kill ordenes-2`) no llega a borrarse, pero en unos segundos Consul la marca en rojo porque no contesta `/salud`. En los dos casos el gateway deja de mandarle pedidos sin que falle ninguno, y al prenderla de nuevo (`docker compose start ordenes-2`) se vuelve a anotar sola.

Desde la Entrega 5 Consul tiene tres servidores: si se cae uno (aunque sea el líder), los otros dos siguen.

### Probar las fallas

`pruebas/test_fallas.py` tira cada pieza de golpe y mira que el sistema siga o se recupere: una instancia de órdenes o de acceso, el Postgres primario (la réplica toma su lugar en unos 30 segundos y no se pierde ninguna venta confirmada), la réplica, el líder de Consul y RabbitMQ. A mano:

```bash
docker compose kill postgres-1            # si era el primario, en unos 30 s postgres-2 pasa a primario
docker compose logs --tail 5 postgres-2   # "tomé el candado: paso a ser el primario"
docker compose start postgres-1           # vuelve como réplica del nuevo primario
```

### Probar lo de la Entrega 6

- Circuit breaker: hacer que la pasarela tarde (`curl --cacert seguridad/certs/ca.crt -X POST https://localhost:3003/prueba/modo -H "Content-Type: application/json" -d '{"demora": 5}'`) y probar pagar: las primeras veces espera 3 segundos y falla, después del tercer error el circuito se abre y contesta enseguida que el pago no está disponible. Se ve en `https://localhost/estado/pagos` (`"pasarela": "abierto"`). Volver con `{"demora": 0}`.
- Fila de espera: en el panel del teatro (lucia) prenderla en "Concierto de fin de año" y comprar ese evento desde el sitio del teatro. Para que haya gente adelante: `k6 run -e USUARIOS=150 pruebas/carga/apertura.js` (ver [pruebas/carga](pruebas/carga)).
- Avisos al cliente: después de una compra, el sitio del teatro los muestra en <https://localhost:3001/avisos>. Si se apaga el sitio del teatro y se compra por la API, el aviso le llega cuando vuelve.
- Facturación: en el panel del admin, debajo de las ventas.
- Pruebas de carga: `pruebas/carga/` y los resultados en [docs/entrega-6/carga.md](docs/entrega-6/carga.md).

### Probar el caso de concurrencia

Dos personas que quieren la misma butaca al mismo tiempo. Desde la raíz del repo:

```bash
python pruebas/concurrencia.py
```

Larga 20 pedidos a la vez por la misma butaca, varias veces. En cada ronda tiene que quedar una sola reserva y 19 rechazos. En [pruebas/README.md](pruebas/README.md) está cómo ver el mismo script fallando sin el arreglo, y cómo correr las pruebas de navegador.

### Probar el canal asíncrono

```bash
docker compose stop notificaciones
# hacer una compra: se confirma igual y el aviso queda esperando en la cola
docker compose exec rabbitmq rabbitmqctl list_queues name messages consumers
docker compose start notificaciones
# en unos segundos el mail aparece en http://localhost:8025
```

La cola también se puede mirar en la consola de RabbitMQ, <http://localhost:15672> (usuario y clave `ticketstar`).

### Probar que cada nodo es independiente

Desde la raíz del repo:

```bash
docker compose stop eventos
curl --cacert seguridad/certs/ca.crt -H "Authorization: Bearer tsk_teatro_demo_9f2c4e1ab7d84c3e" https://teatro-avenida.ticketstar.localhost/v1/eventos
# -> la cartelera igual: desde la Entrega 6 el gateway la guarda y, si eventos no contesta, muestra la última (X-Cache: STALE)
curl --cacert seguridad/certs/ca.crt https://localhost/estado/eventos
# -> 503 {"detail": "El servicio no está disponible en este momento"}
```

Con `eventos` apagado, el resto sigue andando: la cartelera sale de la caché del gateway (si nunca se pidió, el sitio del teatro muestra un aviso en lugar de la cartelera), y las funciones que órdenes ya conoce se siguen vendiendo. Para volver a prenderlo:

```bash
docker compose start eventos
```

En unos segundos el gateway lo vuelve a encontrar. Para ver el estado de cada servicio:

```bash
curl --cacert seguridad/certs/ca.crt https://localhost/estado/eventos
curl --cacert seguridad/certs/ca.crt https://localhost/estado/ordenes
```

### Apagar todo

```bash
docker compose -f clientes-demo/teatro-avenida/docker-compose.yml down   # el sitio del teatro
docker compose -f clientes-demo/club-atletico/docker-compose.yml down    # el sitio del club
docker compose -f pasarela-demo/docker-compose.yml down                  # la pasarela de prueba
docker compose down                                                      # TicketStar
```

Si además se quieren borrar los datos de la base, de la cola y de Consul, agregar `-v` al último comando.

## API

El contrato completo de la API está en [`contratos/api-clientes.v1.yaml`](contratos/api-clientes.v1.yaml) (OpenAPI 3.1), con lo que recibe y devuelve cada ruta y cada error posible. Cómo verlo, las reglas de versión y cómo se verifica que el código lo cumpla están en [`contratos/README.md`](contratos/README.md). Este es el resumen.

Todas las rutas van por HTTPS y por el subdominio del cliente, por ejemplo `https://teatro-avenida.ticketstar.localhost`, y piden la clave de la API del cliente en el header `Authorization: Bearer ...` (la del teatro en la demo es `tsk_teatro_demo_9f2c4e1ab7d84c3e`). Sin clave contestan 401 y con la clave de otro cliente, 403. El checkout usa un token propio que solo sirve para esa compra.

| Método | Ruta | Servicio | Qué hace |
|---|---|---|---|
| GET | `/v1/eventos` | eventos | Lista los eventos del cliente con sus funciones |
| GET | `/v1/eventos/{id}` | eventos | Un evento con sus funciones |
| POST | `/v1/sesiones` | ordenes | Abre una sesión de compra para un usuario del cliente |
| GET | `/v1/sesiones/{id}` | ordenes | Consulta una sesión |
| GET | `/v1/funciones/{id}/butacas` | ordenes | El mapa de butacas de una función, con el estado de cada una |
| POST | `/v1/sesiones/{id}/turno` | ordenes | Saca turno en la fila de espera de una función (si no tiene fila, contesta `sin_fila`) |
| GET | `/v1/sesiones/{id}/turno?funcion_id=` | ordenes | Cómo viene el turno: cuántos hay adelante, o si ya puede reservar |
| POST | `/v1/reservas` | ordenes | Reserva butacas por 10 minutos. Si alguna ya no está libre responde 409 y no reserva ninguna. En una función con fila, sin turno también da 409 |
| GET | `/v1/reservas/{id}` | ordenes | Consulta una reserva |
| DELETE | `/v1/reservas/{id}` | ordenes | Cancela una reserva sin pagar y suelta las butacas |
| POST | `/v1/pagos` | pagos | Paga una reserva: devuelve la página de la pasarela (forma A) o verifica el pago que hizo el cliente con su cuenta (forma B, `pago_pasarela`). Cuando se aprueba, la compra se confirma sola |
| GET | `/v1/pagos/{id}` | pagos | Cómo está un pago |
| POST | `/v1/reservas/{id}/confirmar` | ordenes | Devuelve la orden de una reserva ya pagada (sin un pago aprobado contesta 402) |
| GET | `/v1/ordenes?usuario_externo=` | ordenes | Las compras de un usuario del cliente |
| GET | `/v1/ordenes/{id}` | ordenes | Una orden |
| GET | `/checkout/{id}` | ordenes | Página de checkout (la persona llega acá desde el sitio del cliente) |

Ejemplo para abrir una sesión y reservar una butaca:

```bash
curl --cacert seguridad/certs/ca.crt -X POST https://teatro-avenida.ticketstar.localhost/v1/sesiones \
  -H "Authorization: Bearer tsk_teatro_demo_9f2c4e1ab7d84c3e" -H "Content-Type: application/json" \
  -d '{"usuario_externo": "socio-1024", "email": "ana@example.com", "evento_id": 1}'

curl --cacert seguridad/certs/ca.crt -X POST https://teatro-avenida.ticketstar.localhost/v1/reservas \
  -H "Authorization: Bearer tsk_teatro_demo_9f2c4e1ab7d84c3e" -H "Content-Type: application/json" \
  -d '{"sesion_id": "EL-ID-DE-LA-SESION", "funcion_id": 1, "butacas": ["Platea-C-7", "Platea-C-8"]}'
```

Además le avisamos al sistema de cada cliente por webhook firmado cuando se confirma una compra, vence una reserva o se devuelve un pago (sección `webhooks` del contrato), y la pasarela nos avisa a nosotros en `POST /webhooks/pasarela`.

Las rutas que empiezan con `/interno` son para que los servicios se llamen entre ellos por la red interna. El gateway no las publica. Están en [`contratos/interno.v1.yaml`](contratos/interno.v1.yaml).

## Estructura del repo

```
ticketstar/
  docker-compose.yml        nuestro sistema completo
  contratos/                los contratos de cada interfaz (OpenAPI y AsyncAPI) y el script que los verifica
  gateway/nginx.conf        el gateway: subdominio -> cliente -> credencial (acceso) -> servicio (que busca en Consul)
  seguridad/certificados.py crea la CA de desarrollo, los certificados y las claves (en seguridad/certs, fuera de Git)
  bases/                    Postgres con su supervisor (nodo.py), y la configuración de Consul y RabbitMQ
  servicios/
    comun/                  lo que comparten los servicios Python: TLS, Consul, la base (con pool), el publicador de mensajes y /salud
    acceso/                 credenciales, panel del personal y la puerta (FastAPI)
    eventos/                cartelera y salas (FastAPI)
    ordenes/                sesiones, reservas, órdenes, entradas con QR y checkout (FastAPI)
    pagos/                  pagos con la pasarela, circuit breaker y devoluciones (FastAPI)
    notificaciones/         escucha la cola: manda los mails y los avisos a los clientes
    facturacion/            lo que le cobramos a cada cliente (FastAPI + cola)
  pasarela-demo/            pasarela de pagos de prueba, con su propio compose
  clientes-demo/
    teatro-avenida/         sitio de prueba de un cliente, forma A (Node), con su propio compose
    club-atletico/          sitio de prueba de otro cliente, forma B (Node), con su propio compose
  pruebas/                  las pruebas (pytest + Playwright), la matriz CASOS.md, el script de concurrencia y las de carga (k6)
  docs/                     una carpeta por entrega
```

## Problemas comunes

- El puerto 443 o el 80 están ocupados. Copiar `.env.example` como `.env`, cambiar `PUERTO_GATEWAY=8443` y `PUERTO_GATEWAY_HTTP=8080`, y usar ese puerto en las URLs (`https://teatro-avenida.ticketstar.localhost:8443/v1/eventos`). Los compose de los clientes no hay que tocarlos, porque hablan con el gateway por adentro de Docker. A las pruebas hay que avisarles con `PUERTO_GATEWAY=8443`, y al script de concurrencia con `--gateway https://127.0.0.1:8443`.
- El navegador dice que la conexión no es privada. Es porque los certificados son de nuestra CA de desarrollo. Se puede aceptar el aviso o importar `seguridad/certs/ca.crt` como autoridad de confianza.
- En PowerShell `curl` no funciona igual. En Windows PowerShell `curl` es otro comando. Usar `curl.exe` en su lugar.
- El sitio del teatro no levanta y dice que no existe la red `ticketstar-publica`. Hay que levantar primero TicketStar (paso 2), que es el que crea esa red.
- Algún navegador no abre `*.localhost`. Probar con Chrome, Edge o Firefox, o usar curl.
- Un programa que no es el navegador ni curl no encuentra `teatro-avenida.ticketstar.localhost`. Fuera del navegador ese nombre no siempre se resuelve solo, depende de la red. Con curl se puede forzar: `curl --resolve teatro-avenida.ticketstar.localhost:443:127.0.0.1 --cacert seguridad/certs/ca.crt ...`.
- Ya tenía levantada una entrega anterior. Con `docker compose up -d --build --remove-orphans` alcanza. Desde la Entrega 5 la base vive en dos volúmenes nuevos (uno por nodo), así que arranca de cero con los datos de prueba; el volumen viejo (`ticketstar_datos-postgres`) se puede borrar con `docker volume rm`.
- El gateway contesta 503 a todo justo después de levantar. Los servicios tardan unos segundos en anotarse en Consul y en pasar su primer chequeo de salud. Esperar 10 segundos y probar de nuevo, o mirar <https://localhost:8501/ui>. Después de un cambio de primario de Postgres pasa lo mismo durante unos 30 segundos.
