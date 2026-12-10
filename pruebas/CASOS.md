# Casos de uso y qué prueba los cubre

Esta tabla junta lo que prometimos (los escenarios de la Entrega 1 y lo que pide cada
entrega) con la prueba que lo demuestra. Todas son pruebas automáticas que se corren con
`pytest pruebas` (ver `pruebas/README.md`); las de navegador usan Playwright. Las de carga
se corren aparte con k6 (`pruebas/carga/`, resultados en `docs/entrega-6/carga.md`).

## 1. Los escenarios de la Entrega 1

| Escenario (E1) | Qué tiene que pasar | Prueba |
|---|---|---|
| Principal: comprar cuando se abre la venta | La persona entra al sitio del cliente, el cliente abre la compra en su nombre, le damos turno en la fila, cuando le toca elige butacas, paga con las credenciales del cliente, se confirma, sale la entrada con QR, le avisamos al cliente por webhook y le llega el mail | `test_fila.py::test_escenario_principal_comprar_cuando_se_abre_la_venta` (navegador, de punta a punta) |
| Principal, paso a paso | Fila de a tandas y en orden; sin turno no se reserva | `test_fila.py::test_entran_de_a_tandas_y_en_orden_de_llegada`, `test_sin_turno_no_se_puede_reservar` |
| Principal, la concurrencia | Si otro se llevó la butaca, se le avisa y elige de nuevo | `test_misma_butaca.py::test_dos_personas_eligen_la_misma_butaca` (dos navegadores), `test_club.py::test_si_otro_se_lleva_la_ubicacion_el_club_lo_avisa`, `pruebas/concurrencia.py` |
| Principal, el pago | Se paga con la cuenta del cliente; verificamos que el aviso de la pasarela sea de verdad | `test_pagos.py::test_la_pagina_de_la_pasarela_es_de_la_cuenta_del_cliente`, `test_un_aviso_sin_firma_con_otra_clave_o_viejo_se_rechaza`, `test_un_aviso_que_miente_el_estado_no_confirma_nada` |
| Principal, "mis entradas" | El cliente nos pide las entradas y las muestra | `test_compra.py::test_compra_completa`, `test_club.py::test_compra_completa_sin_salir_del_club` |
| Entrar al evento | Varias puertas a la vez: la primera vale, la segunda dice que ya se usó, con hora y puerta | `test_puerta.py::test_varias_puertas_leen_la_misma_entrada_a_la_vez`, `test_compra_en_el_checkout_y_entrada_en_la_puerta` |
| El cliente no contesta | Reintentamos espaciando cada vez más; la compra ya está hecha igual | `test_avisos.py::test_si_el_sitio_del_cliente_esta_caido_el_aviso_le_llega_cuando_vuelve` |
| La pasarela se cae | Después de varios errores dejamos de llamarla un rato y avisamos; el resto sigue | `test_fallas.py::test_la_pasarela_anda_lenta_y_se_abre_el_circuit_breaker`, `test_sin_pagos_se_ve_la_cartelera_y_se_reserva` |
| Se vence la reserva | Si no paga en diez minutos las butacas vuelven a estar libres y le avisamos al cliente | `test_avisos.py::test_una_reserva_que_no_se_paga_se_suelta_sola_y_se_avisa`, `test_reglas.py::test_una_reserva_que_no_se_paga_se_vence` |
| Dos clientes a la vez | Los dos funcionando juntos, cada uno viendo solo lo suyo | `test_reglas.py::test_cada_cliente_tiene_su_cartelera`, `test_un_cliente_no_puede_tocar_la_compra_de_otro`, `test_las_ordenes_de_un_cliente_no_aparecen_en_otro`, `test_puerta.py::test_una_entrada_del_teatro_no_sirve_en_el_club`, `test_cache.py::test_cada_cliente_tiene_su_cartelera_y_el_permiso_se_revisa_siempre` |

## 2. Lo que pide cada entrega

### Entrega 2: infraestructura

| Requisito | Prueba o evidencia |
|---|---|
| Al menos dos nodos separados | El sistema del cliente corre aparte (`clientes-demo/`), y del nuestro hay 2 instancias de órdenes, acceso y pagos: `test_descubrimiento.py::test_el_gateway_reparte_entre_las_instancias_que_da_consul` |
| Cada nodo se inicia y detiene solo | `test_fallas.py` tira cada pieza por separado y las demás siguen |
| Modelo de ejecución (microservicios) justificado | Informe de la E2 y E6 |
| README para levantarlo | `README.md` |

### Entrega 3: comunicación

| Requisito | Prueba o evidencia |
|---|---|
| Canal síncrono (REST) | `test_contratos.py` (toda la API) |
| Canal asíncrono (RabbitMQ) | `test_compra.py` (el mail sale por la cola), `test_fallas.py::test_sin_rabbitmq_se_compra_igual_y_el_mail_llega_despues`, `test_facturacion.py`, `test_avisos.py` |
| Por qué cada semántica | Informe de la E3 y E6 |
| Caso de concurrencia resuelto y demostrable | `test_misma_butaca.py`, `pruebas/concurrencia.py`, `test_puerta.py::test_varias_puertas_leen_la_misma_entrada_a_la_vez`, `test_pagos.py::test_dos_pagos_para_la_misma_reserva_se_devuelve_el_segundo` |

### Entrega 4: middleware

| Requisito | Prueba o evidencia |
|---|---|
| Contratos documentados formalmente | `contratos/` (OpenAPI 3.1 y AsyncAPI 3.0) y `contratos/verificar.py` |
| Se puede cambiar un componente sin romper el contrato | `test_contratos.py::test_se_probo_cada_operacion_del_contrato` (cada respuesta se valida contra el contrato), `verificar.py --comparar` |
| Descubrimiento de servicios | `test_descubrimiento.py` (5 pruebas) |
| Desacople verificado | `verificar.py` compara el código de cada servicio con el contrato (corre en GitHub Actions) |

### Entrega 5: seguridad y confiabilidad

| Requisito | Prueba |
|---|---|
| Autenticación de usuarios | `test_panel.py` (contraseña, bloqueo, cookie falsificada, scrypt), `test_autorizacion.py` (claves de la API y tokens del checkout) |
| Autorización | `test_panel.py::test_la_gente_de_la_puerta_solo_ve_la_puerta`, `test_facturacion.py::test_la_facturacion_es_solo_para_el_admin`, `test_autorizacion.py::test_el_token_del_checkout_solo_sirve_para_su_compra` |
| Cifrado en tránsito | `test_tls.py` (11 pruebas: gateway, servicios, Postgres, RabbitMQ, mail, Consul) |
| Replicación o recuperación ante fallos | `test_fallas.py::test_se_cae_el_primario_de_postgres`, `test_se_cae_la_replica_de_postgres`, `test_se_cae_el_lider_de_consul`, `test_se_cae_una_instancia_de_ordenes` |
| Informe de amenazas | `docs/entrega-5/amenazas.md` |

### Entrega 6: patrones, escalabilidad e integración

| Requisito | Prueba |
|---|---|
| Circuit breaker | `test_fallas.py::test_la_pasarela_anda_lenta_y_se_abre_el_circuit_breaker` |
| Fila de espera | `test_fila.py` (5 pruebas), `pruebas/carga/apertura.js` |
| Varias instancias de órdenes | `test_fallas.py::test_se_cae_una_instancia_de_ordenes`, `pruebas/carga/reservas.js` (1 contra 2) |
| Pruebas de carga con k6 | `pruebas/carga/` y `docs/entrega-6/carga.md` |
| Caché | `test_cache.py` |
| Saga con compensación (pago y reembolso) | `test_pagos.py::test_si_la_reserva_se_cancela_mientras_paga_se_devuelve_la_plata`, `test_fallas.py::test_si_ordenes_esta_caido_cuando_se_aprueba_el_pago_se_confirma_cuando_vuelve` |
| Facturación (lo que le cobramos a cada cliente) | `test_facturacion.py`, `test_fallas.py::test_sin_facturacion_se_compra_igual_y_se_factura_cuando_vuelve` |
| Avisos al cliente (webhooks firmados) | `test_avisos.py` |
| Entrega "al menos una vez" sin duplicados | `test_avisos.py::test_si_un_aviso_se_publica_dos_veces_nadie_lo_procesa_dos_veces`, `test_pagos.py::test_el_mismo_aviso_varias_veces_es_una_sola_compra` |
| Las seis capas integradas | Toda la suite corre contra el sistema completo levantado (nada simulado salvo la pasarela, que es un servicio aparte) |

## 3. Las dos formas de conectarse

| Forma | Prueba |
|---|---|
| A: el cliente manda a la persona a nuestro checkout | `test_compra.py`, `test_pagos.py::test_tarjeta_rechazada_y_despues_aprobada_en_el_checkout`, `test_fila.py::test_escenario_principal_comprar_cuando_se_abre_la_venta` |
| B: el cliente arma su propia pantalla con nuestra API | `test_club.py`, `test_pagos.py::test_el_club_cobra_con_su_tarjeta_rechazada_y_despues_aprobada`, `test_forma_b_no_se_confirma_con_un_pago_que_no_corresponde` |

## 4. Última corrida completa

Ver `docs/entrega-6/corrida.md`.
