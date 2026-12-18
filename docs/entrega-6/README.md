# Entrega 6: Integración final, demo en vivo y defensa

Tag: `v6-final`

- [informe-entrega-6.pdf](informe-entrega-6.pdf): el informe descriptivo y técnico. También está el [.docx](informe-entrega-6.docx).
- [demo.md](demo.md): el guion de la demo en vivo, con los comandos para romper cada pieza y qué mostrar.
- [carga.md](carga.md): las pruebas de carga con k6, los problemas que encontramos y cómo los arreglamos.
- [../../pruebas/CASOS.md](../../pruebas/CASOS.md): cada escenario de la Entrega 1 y cada punto de cada entrega, con la prueba que lo demuestra.
- [arquitectura-capas.png](arquitectura-capas.png): la vista simple, en 4 capas (para explicarla en la defensa).
- [arquitectura.png](arquitectura.png): el sistema completo.
- [despliegue-uml.png](despliegue-uml.png): el diagrama de despliegue UML (qué corre en cada nodo y con qué protocolo se conectan).
- [compra.png](compra.png): la compra del escenario principal paso a paso (fila, pago y saga).
- [capturas/](capturas): la sala de espera, el turno, la pasarela, la compra confirmada, los avisos en el sitio del teatro, el circuit breaker, el panel con la fila y la facturación, y Consul.

## Qué hay de nuevo

- Pagos: el servicio [pagos](../../servicios/pagos) (dos instancias) cobra con la cuenta de cada cliente en una [pasarela de prueba](../../pasarela-demo) que corre aparte. Tiene circuit breaker, verifica la firma del aviso de la pasarela y, si un pago aprobado no se puede usar (la reserva venció o se canceló), devuelve la plata (saga con compensación).
- Fila de espera: el admin la prende desde el panel en una función y la gente entra de a tandas, en orden. Sin turno, órdenes no deja reservar.
- Avisos al sistema del cliente: webhooks firmados (HMAC-SHA256) cuando se confirma una compra, vence una reserva o se devuelve un pago, con reintentos. Los dos sitios de prueba los verifican y los muestran en `/avisos`.
- Las reservas vencidas se sueltan solas (antes se notaba recién cuando alguien quería la butaca).
- Facturación: el servicio [facturacion](../../servicios/facturacion) suma lo que le cobramos a cada cliente por entrada vendida; el admin lo ve en el panel.
- El gateway guarda la cartelera 10 segundos por cliente y la sigue mostrando si eventos se cae.
- Pool de conexiones a la base, `/salud` que no se traba con carga, y keepalive del gateway a acceso (salieron de las pruebas de carga).
- Contratos en la versión 1.2.0 (ver [contratos/README.md](../../contratos/README.md)).

## Para probarlo

```bash
docker compose up -d --build
docker compose -f clientes-demo/teatro-avenida/docker-compose.yml up -d --build
docker compose -f clientes-demo/club-atletico/docker-compose.yml up -d --build
docker compose -f pasarela-demo/docker-compose.yml up -d --build
```

| Qué | Dónde | Usuario y contraseña |
|---|---|---|
| Sitio del teatro (forma A) | https://localhost:3001 | |
| Sitio del club (forma B) | https://localhost:3002 | |
| Pasarela de prueba | https://localhost:3003 | tarjeta 4111 1111 1111 1111 (aprueba) o 4000 0000 0000 0002 (rechaza) |
| Panel del teatro | https://teatro-avenida.ticketstar.localhost/panel | lucia / Admin-Teatro-2026 (admin), jorge / Puerta-Teatro-2026 (puerta) |
| Panel del club | https://club-atletico.ticketstar.localhost/panel | marta / Admin-Club-2026 (admin), pedro / Puerta-Club-2026 (puerta) |
| Consul | https://localhost:8501/ui | |
| Mails | http://localhost:8025 | |

La fila de espera se prende desde el panel del teatro, en "Concierto de fin de año". Para que haya gente adelante: `k6 run -e USUARIOS=150 pruebas/carga/apertura.js`.

Las pruebas nuevas de esta entrega son `test_pagos.py`, `test_fila.py`, `test_avisos.py`, `test_facturacion.py`, `test_cache.py` y las nuevas de `test_fallas.py` (ver [pruebas/README.md](../../pruebas/README.md)).

![Arquitectura](arquitectura.png)

![La compra paso a paso](compra.png)
