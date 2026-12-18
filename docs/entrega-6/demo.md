# Guion de la demo en vivo (Entrega 6)

Unos 15 minutos. La idea es mostrar el escenario principal de la Entrega 1 de punta a
punta y después romper cosas a propósito para mostrar que el sistema aguanta.

## Antes de empezar

- Con Docker: `docker compose down -v && docker compose up -d --build`, y lo mismo con
  `clientes-demo/teatro-avenida`, `clientes-demo/club-atletico` y `pasarela-demo`. Esperar
  a que `docker compose ps` muestre todo sano (más o menos un minuto).
- Sin Docker (respaldo): `python _herramientas/demo/preparar_demo.py` deja la base limpia,
  la casilla de mail vacía y revisa que se pueda comprar.
- Pestañas abiertas: sitio del teatro (https://localhost:3001), sitio del club
  (https://localhost:3002), panel del teatro con lucia y, en otra ventana, con jorge (la
  puerta), Mailpit (http://localhost:8025), Consul (UI) y una terminal en la carpeta del repo.
- Tener abiertos los diagramas: `arquitectura-capas.png` (para arrancar), `arquitectura.png`
  (el detalle), `despliegue-uml.png` (qué corre en cada nodo) y `compra.png` (la compra paso
  a paso), los cuatro en `docs/entrega-6/`.

## 1. Qué es TicketStar (1 minuto)

Le vendemos la venta de entradas a teatros y clubes. Cada cliente tiene su sitio y sus
usuarios; nosotros resolvemos la fila, la reserva, el pago con la cuenta del cliente, la
entrada con QR y la puerta. Dos formas de conectarse: A (nuestro checkout) y B (su propia
pantalla con nuestra API). Mostrar `arquitectura-capas.png` de arriba a abajo: afuera
(clientes y pasarela), la entrada única (gateway y acceso), los servicios (los punteados
escuchan la cola) y abajo Postgres replicado, RabbitMQ y Consul. Si preguntan por una
parte, pasar a `arquitectura.png` o a `compra.png`.

## 2. Compra en el teatro, forma A (3 minutos)

1. En el sitio del teatro, "Comprar entradas" en Noche de stand up. Mostrar que la URL ya es
   la nuestra (teatro-avenida.ticketstar.localhost): el teatro nos mandó con una sesión.
2. Elegir dos butacas, reservar. Mostrar el reloj de la reserva.
3. Pagar: va a la pasarela, con la cuenta del teatro (lo dice arriba). Primero la tarjeta que
   rechaza (4000 0000 0000 0002): vuelve y avisa. Después la que aprueba (4111 1111 1111 1111).
4. Vuelve confirmada, con los QR. Mostrar el mail en Mailpit (salió por RabbitMQ).
5. En el sitio del teatro, "Avisos": le llegó el webhook firmado de la compra.
6. En el panel con jorge (puerta), escanear o pegar el código: entra. Pegarlo otra vez: "ya
   se usó", con la hora y la puerta.
7. En el panel con lucia: la venta aparece, y abajo lo que le facturamos ($350 por entrada).

## 3. Compra en el club, forma B (1 minuto)

En el sitio del club comprar sin salir nunca del club: el club arma su pantalla con nuestra
API y cobra con su cuenta de la pasarela; nosotros verificamos ese pago antes de confirmar.

## 4. Se abre la venta: fila de espera (2 minutos)

1. En el panel con lucia, prender la fila en "Concierto de fin de año" (tanda de 20).
2. En la terminal: `k6 run -e USUARIOS=150 -e TANDA=20 pruebas/carga/apertura.js` (sin
   Docker, con `PUERTO=8443`). Llegan 150 personas casi juntas.
3. En el sitio del teatro comprar el concierto: aparece la sala de espera con cuántas
   personas hay adelante, que va bajando. Cuando toca, "¡Es tu turno!" y el mapa.
4. En el panel se ve cuántos esperan y cuántos están adentro. Explicar: a la base le llegan
   20 reservas cada 3 segundos, no 150 juntas.

## 5. Romper cosas (4 minutos)

Elegir dos o tres según el tiempo. Los comandos son con Docker; sin Docker,
`python _herramientas/entorno-local/entorno.py matar <pieza>`.

| Qué se rompe | Comando | Qué mostrar |
|---|---|---|
| Una instancia de órdenes | `docker compose kill ordenes-1` | Se sigue comprando; en Consul queda una sana. `docker compose start ordenes-1` y vuelve sola |
| El primario de Postgres | `docker compose kill postgres-1` | En unos segundos el otro nodo pasa a primario (Consul, clave ticketstar/postgres/lider) y se sigue comprando |
| La pasarela lenta | `curl -k -X POST https://localhost:3003/prueba/modo -H "Content-Type: application/json" -d '{"demora": 5}'` | Las primeras compras tardan 3 s y fallan; después el circuit breaker se abre y contesta al toque "el pago no está disponible". Volver con `{"demora": 0}` |
| RabbitMQ | `docker compose kill rabbitmq` | Se compra igual; el mail no llega. `docker compose start rabbitmq` y llegan los que faltaban |
| El sitio del teatro | `docker compose -f clientes-demo/teatro-avenida/docker-compose.yml kill web` | Se compra igual (por la API); cuando vuelve, le llega el aviso (reintentos) |
| Facturación | `docker compose kill facturacion` | Se compra igual; el panel dice que la facturación no está disponible y después se pone al día |

## 6. Seguridad (1 minuto)

- Sin clave, 401; con la clave del club en el teatro, 403 (curl o el navegador).
- Todo es HTTPS: el puerto 80 redirige, y entre servicios también es TLS (el candado).
- La puerta (jorge) no puede ver las ventas.

## 7. Cómo sabemos que anda (1 minuto)

- `pruebas/CASOS.md`: cada escenario de la Entrega 1 y cada punto de cada entrega con la
  prueba que lo demuestra. Correr una en vivo, por ejemplo
  `pytest pruebas/test_fila.py -k escenario_principal --headed`.
- GitHub Actions: en cada push levanta todo en Docker y corre la suite completa.
- Los números de carga en `docs/entrega-6/carga.md`.

## Si algo sale mal

- Si una compra se traba: abrir otra sesión desde el sitio (las reservas vencen solas).
- Si el navegador se queja del certificado: es nuestra CA de desarrollo, aceptar.
- Si algo no levanta: `docker compose ps` / `entorno.py estado`, y mostrar los logs: también
  es parte de saber operar el sistema.
