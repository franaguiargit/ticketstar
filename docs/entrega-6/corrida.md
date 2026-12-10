# Última corrida completa (Entrega 6)

Corrida del 10/12/2026 en el entorno sin Docker (`_herramientas/entorno-local/entorno.py`),
con Edge para las pruebas de navegador:

```
PUERTO_GATEWAY=8443 TICKETSTAR_ENTORNO=local pytest pruebas --browser-channel msedge -v -s
```

```
$ pytest pruebas
test_autorizacion.py      6 pasan
test_avisos.py            8 pasan
test_cache.py             3 pasan
test_club.py              4 pasan
test_compra.py            2 pasan
test_contratos.py         13 pasan
test_descubrimiento.py    5 pasan
test_facturacion.py       3 pasan
test_fallas.py            12 pasan
test_fila.py              5 pasan
test_misma_butaca.py      1 pasa
test_pagos.py             11 pasan
test_panel.py             12 pasan
test_puerta.py            6 pasan
test_reglas.py            9 pasan, 1 salteada
test_tls.py               11 pasan
111 passed, 1 skipped, 3 warnings in 304.11s (0:05:04)
```

La salteada es `test_reglas.py::test_una_reserva_que_no_se_paga_se_vence`, que necesita
levantar órdenes con reservas de 3 segundos. El vencimiento lo prueban igual, con el tiempo
normal, `test_avisos.py::test_una_reserva_que_no_se_paga_se_suelta_sola_y_se_avisa` y
`test_avisos.py::test_una_reserva_vencida_hace_poco_todavia_se_puede_pagar`.

En GitHub Actions corre la misma suite contra `docker compose` en cada push
(`.github/workflows/verificar.yml`).

## Lo que midieron las pruebas de fallas

Algunas pruebas imprimen cuánto tardó el sistema en recuperarse:

| Prueba | Resultado |
|---|---|
| `test_avisos.py::test_al_confirmar_una_compra_le_llega_el_aviso_al_sitio_del_cliente` | el aviso llegó al sitio del teatro 1.0 s después de confirmar |
| `test_avisos.py::test_una_reserva_que_no_se_paga_se_suelta_sola_y_se_avisa` | órdenes soltó la reserva y el aviso llegó al sitio en 3.1 s |
| `test_avisos.py::test_si_el_sitio_del_cliente_esta_caido_el_aviso_le_llega_cuando_vuelve` | el aviso llegó 0.5 s después de que volvió el sitio |
| `test_fallas.py::test_se_cae_una_instancia_de_ordenes` | 5 compras sin errores; Consul sacó la instancia caída a los 10 s |
| `test_fallas.py::test_se_cae_el_primario_de_postgres` | sin poder comprar durante 28 s; la compra de antes de la caída sigue |
| `test_fallas.py::test_se_cae_la_replica_de_postgres` | sin la réplica, la primera compra salió a los 0 s |
| `test_fallas.py::test_se_cae_el_lider_de_consul` | Consul eligió líder nuevo (consul-1) en 2 s |
| `test_fallas.py::test_la_pasarela_anda_lenta_y_se_abre_el_circuit_breaker` | 6 pedidos esperaron el timeout (~3.1 s); con el circuito abierto el 503 salió en 41 ms; volvió a andar 13 s después de arreglar la pasarela |
| `test_fallas.py::test_si_ordenes_esta_caido_cuando_se_aprueba_el_pago_se_confirma_cuando_vuelve` | cobrado con órdenes caído; se confirmó 3 s después de prender órdenes |
| `test_fallas.py::test_sin_facturacion_se_compra_igual_y_se_factura_cuando_vuelve` | facturación sumó las 2 compras 1.2 s después de volver |
| `test_fila.py::test_entran_de_a_tandas_y_en_orden_de_llegada` | entraron 6 personas de a 2 en 7.0 s |

Qué prueba cubre cada caso de uso: [pruebas/CASOS.md](../../pruebas/CASOS.md). Las pruebas
de carga van aparte: [carga.md](carga.md).
