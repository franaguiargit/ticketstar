# Pruebas de carga (Entrega 6)

En la Entrega 1 dijimos que íbamos a hacer pruebas de carga con k6, porque no teníamos
experiencia y queríamos ver qué pasaba cuando se abre una venta. Acá está lo que medimos,
lo que se rompió y cómo lo arreglamos.

## Dónde corrió

- Una notebook con 12 núcleos, Windows 11, el entorno sin Docker
  (`_herramientas/entorno-local/entorno.py`): 2 instancias de órdenes, 2 de acceso, 2 de
  pagos, 2 de eventos, 2 nodos de Postgres, 3 Consul, RabbitMQ y nginx.
- k6 2.4.0 corriendo en la misma notebook. Esto importa: k6, el gateway, Postgres y todos
  los servicios se reparten los mismos 12 núcleos, así que los números son para comparar
  entre sí, no son la capacidad de un servidor de verdad.
- Los scripts están en `pruebas/carga/`. k6 no verifica el certificado porque nuestra CA de
  desarrollo no está instalada en Windows (TLS lo prueba `pruebas/test_tls.py`).

```
PUERTO=8443 k6 run -e RITMO=300 pruebas/carga/cartelera.js
PUERTO=8443 k6 run -e RITMO=40 pruebas/carga/reservas.js
PUERTO=8443 k6 run -e USUARIOS=200 -e TANDA=20 pruebas/carga/apertura.js
```

En Docker el gateway está en el 443, así que no hace falta `PUERTO`.

## Lo que encontramos (y arreglamos)

La primera corrida salió mal, y estuvo bueno que saliera mal: encontramos cuatro problemas
que con las pruebas funcionales no se veían.

1. nginx en Windows con varios workers. Con 300 pedidos por segundo a la cartelera
   fallaba la mitad (conexión rechazada) y la caché quedaba "actualizándose" para siempre.
   La documentación de nginx para Windows dice que, aunque se arranquen varios workers,
   trabaja uno solo. En el entorno sin Docker pasamos a `worker_processes 1` (lo cambia
   `nginx_local.py`; en Docker, que es Linux, queda `auto`). Después de eso, 0 errores.

2. El chequeo de salud entraba en la misma cola que los pedidos (falla en cascada). Con
   muchas reservas, órdenes tenía todos sus hilos ocupados y `/salud` quedaba esperando
   atrás. Consul no recibía respuesta en 2 segundos y sacaba a la instancia. Todo el tráfico
   iba a la otra, que se saturaba y también salía, y al final el gateway no tenía a quién
   mandarle nada ("ordenes.service.consul could not be resolved"). Una instancia lenta no
   está muerta. Ahora `/salud` es `async` (lo atiende el event loop, no la cola de hilos) y
   el estado de la base lo revisa un hilo cada 2 segundos (`servicios/comun/salud.py`).

3. Una conexión a Postgres nueva en cada consulta. Abrir una conexión cuesta 60-90 ms en
   esta máquina (TLS y autenticación) y una reserva abría cuatro o cinco: sin carga, una
   reserva tardaba unos 350 ms. Pusimos un pool en `servicios/comun/base.py`: las conexiones
   se reusan, y si una se rompe (por ejemplo, se cayó el primario) se tiran todas las
   guardadas y las nuevas buscan al primario nuevo. La reserva sola bajó a 15-30 ms. Las
   pruebas de caída de Postgres siguen pasando.

4. Una conexión TLS nueva del gateway a acceso en cada pedido. Cada pedido le pregunta
   a acceso si la credencial vale. Con `proxy_pass` a una variable, nginx abre una conexión
   (con su handshake) por pedido. Pasamos la autorización a un `upstream` con `resolve`
   (sigue preguntándole a Consul quién está sano) y `keepalive`. En la cartelera, el p95
   bajó de 1,03 s a 54 ms.

También vimos que la primera función de Hamlet tenía 342 butacas vendidas por todas las
corridas de pruebas de estos días: k6 estaba midiendo la pelea por las pocas que quedaban.
Las pruebas de carga ahora usan una función con la sala vacía.

## Cartelera (con la caché del gateway)

20 segundos a cada ritmo, mitad teatro y mitad club.

| Pedidos por segundo | Errores | p95 | Salieron de la caché | Llegaron a eventos |
|---|---|---|---|---|
| 150 | 0 % | 6 ms | 99 % | 4 |
| 300 | 0 % | 58 ms | 98 % | 4 |
| 500 | 0 % | 206 ms | 98 % | 4 |

"Llegaron a eventos" son las veces que el gateway fue a buscar la cartelera de nuevo: una
cada 10 segundos por cliente, se pida lo que se pida. El resto son HIT, o UPDATING (la
copia vencida, mientras se trae la nueva). Si eventos se cae, se sigue mostrando la última
copia (lo prueba `test_cache.py`).

## Reservas: 2 instancias de órdenes contra 1

Cada iteración es lo que hace el sistema de un cliente: abre una sesión, pide el mapa,
reserva una butaca al azar y la suelta. Son 4 pedidos a órdenes por iteración. 20 segundos
a cada ritmo, con el pool ya puesto.

| Compras por segundo | Instancias | Chequeos OK | p95 de reservar | Iteraciones hechas por segundo |
|---|---|---|---|---|
| 40 | 2 | 100 % | 844 ms | 34,7 |
| 40 | 1 | 100 % | 1,01 s | 33,4 |
| 80 | 2 | 88,6 % | 1,29 s | 47,6 |
| 80 | 1 | 74,7 % | 2,27 s | 62,1 (con más errores) |

Con 2 instancias el gateway repartió las reservas casi mitad y mitad (400 y 360 a 40 por
segundo). Con 40 por segundo las dos configuraciones aguantan; con 80, una sola instancia
ya no llega (un cuarto de los pedidos falla y el p95 casi se duplica). No llega a duplicar
la capacidad porque todo está en la misma notebook: con dos instancias de órdenes el cuello
de botella pasa a ser el gateway (un solo worker en Windows), acceso (que atiende la
autorización de todos los pedidos) y la misma CPU que usa k6.

Antes del pool, con 10 compras por segundo la reserva ya tardaba 4 segundos en promedio.

## Apertura de venta con fila de espera

200 personas llegan en 2 segundos a comprar el concierto, que tiene la fila prendida
(entran 20 cada 3 segundos). Cada una primero intenta reservar sin turno, después saca
turno, pregunta cada segundo y, cuando le toca, reserva.

- Las 200 reservaron. Ninguna pudo reservar sin turno (las 200 recibieron 409).
- Espera en la fila: 12 segundos en promedio, 23 como máximo.
- Lo que se quería ver: a órdenes le llegaron las reservas de a tandas. En el log del gateway
  se ven 20 reservas cada 3 segundos (02:07:54, 02:07:57, 02:08:00, 02:08:03...) en vez de
  200 juntas. Eso es lo que decía la Entrega 1: "la fila de espera deja entrar gente de a
  tandas, así no llegan tres mil pedidos juntos a la base".

## Lo que haríamos después

- Usar `upstream` con `keepalive` también para los demás servicios (lo hicimos solo para la
  autorización, que es lo que se pide en cada pedido).
- Correr k6 desde otra máquina, para que no le saque CPU al sistema que mide.
- Medir en Docker (Linux), donde nginx usa varios workers de verdad.
