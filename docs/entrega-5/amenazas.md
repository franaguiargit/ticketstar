# Informe de amenazas de TicketStar (Entrega 5)

Este informe dice qué protegimos, de qué, cómo y con qué prueba lo comprobamos. Para
ordenarlo usamos STRIDE, la lista de seis tipos de amenaza que vimos en el módulo 5
(suplantación, modificación, repudio, filtración de información, denegación de servicio y
elevación de privilegios). Al final van las cosas que sabemos que no cubrimos.

## Qué hay que proteger

| Qué | Por qué importa |
|---|---|
| Las butacas y las órdenes | Es la plata de los clientes: una butaca vendida dos veces o una venta perdida es un problema real con una persona en la puerta. |
| Las entradas (el QR) | Si se pudiera inventar o copiar una entrada, se podría entrar sin pagar o entrar dos personas con la misma. |
| Las claves de la API de cada cliente | Con la clave del teatro se puede vender y ver todas las compras del teatro. |
| Los datos de los compradores | Mail y usuario de quien compró. No guardamos datos de tarjeta (eso lo hace el cliente o la pasarela). |
| El aislamiento entre clientes | El club no puede ver ni tocar nada del teatro (es la regla principal desde la E1). |

## Quién puede atacar

- Alguien de afuera que conoce la URL de la API, sin ninguna clave.
- Un cliente (por ejemplo, el club) que intenta ver o tocar cosas de otro cliente.
- Un comprador que abre las herramientas del navegador en nuestro checkout y quiere usar
  el token para algo más que su compra.
- Alguien que copia, modifica o inventa un QR para entrar al evento.
- Alguien que escucha la red (por ejemplo, un wifi público) o que logra meter una
  máquina en la red interna y hacerse pasar por un servicio.
- Una persona del personal con un rol bajo (puerta) que quiere hacer cosas de administrador.

También tratamos como "amenaza" a las fallas sin atacante: que se caiga una máquina, la
base de datos o un servidor de Consul en medio de una venta.

## Las amenazas, una por una

### S: suplantación (hacerse pasar por otro)

| Amenaza | Cómo lo evitamos | Prueba |
|---|---|---|
| Llamar a la API sin ser cliente | El gateway le pregunta a acceso por cada pedido (`auth_request`). Sin una clave válida contesta 401. Las claves se guardan como hash SHA-256, nunca en texto. | `test_contratos.py::test_sin_credencial_o_con_la_de_otro_cliente` (las 11 operaciones de /v1) |
| Usar la clave del club en el subdominio del teatro | Cada clave pertenece a un cliente. Acceso compara el cliente de la clave con el del subdominio y, si no coinciden, contesta 403. | la misma prueba, con la clave del club |
| Falsificar el token del checkout (cambiarle la sesión, sacarle la firma, firmarlo con otra clave) | Es un JWT firmado con HS256. La clave solo la tiene acceso y se exige el tipo (`typ`) y el emisor. El `alg: none` se rechaza. | `test_autorizacion.py::test_un_token_modificado_o_falso_no_pasa`, `test_un_token_vencido_o_de_otro_tipo_no_pasa` |
| Inventar una entrada | El QR va firmado con Ed25519. La clave privada la tiene solo órdenes, que es quien las emite. Acceso (la puerta) tiene solo la pública: puede verificar una entrada, pero no fabricarla. | `test_puerta.py::test_una_entrada_modificada_o_inventada_no_pasa` |
| Entrar al panel con la contraseña de otro | Las contraseñas se guardan con scrypt. Después de 5 intentos fallidos el usuario queda bloqueado 5 minutos, y el gateway limita los intentos de login por IP (60 por minuto). El mensaje de error es el mismo exista o no el usuario. | `test_panel.py::test_cinco_intentos_fallidos_bloquean_el_usuario`, `test_el_gateway_frena_los_intentos_en_masa`, `test_con_la_contrasena_mal_no_entra` |
| Una máquina que se anota en Consul haciéndose pasar por un servicio | Todos los servicios atienden con un certificado de nuestra CA, y el gateway y los servicios lo verifican. Un impostor sin ese certificado no recibe pedidos. | `test_tls.py::test_un_impostor_anotado_en_consul_no_recibe_ningun_pedido` (se anota uno falso y recibe 0 pedidos de 30) |
| Mandar a mano los headers internos (`X-Cliente`, `X-Credencial`) | El gateway los pisa siempre: el cliente sale del subdominio y la credencial de lo que contesta acceso. | `test_autorizacion.py::test_los_headers_internos_no_se_pueden_falsificar`, `test_reglas.py::test_el_cliente_sale_del_subdominio_y_no_del_header` |

### T: modificación de datos

| Amenaza | Cómo lo evitamos | Prueba |
|---|---|---|
| Cambiar la butaca de una entrada para pasar a una ubicación mejor | La firma cubre todos los datos de la entrada: si se cambia un solo carácter, la firma deja de valer. | `test_puerta.py::test_una_entrada_modificada_o_inventada_no_pasa` |
| Modificar algo en tránsito (entre el navegador y el gateway, o entre servicios) | Todo va por TLS: el gateway por HTTPS (el 80 solo redirige, y con HSTS), el gateway y los servicios entre sí por HTTPS verificando la CA, Postgres con `verify-full`, RabbitMQ por `amqps` y el mail con STARTTLS obligatorio. | `test_tls.py` (11 pruebas: cada conexión rechaza ir sin cifrar) |
| Vender dos veces la misma butaca | Restricción única en la base: de dos reservas a la vez, gana una y la otra recibe 409 (desde la E3). | `test_misma_butaca.py`, `concurrencia.py` |

### R: repudio (negar haber hecho algo)

| Amenaza | Cómo lo evitamos | Prueba |
|---|---|---|
| "Esa entrada no la usé yo" o "por esa puerta no entró nadie" | Cada ingreso queda anotado con la puerta, el usuario del personal y la hora (`acceso.ingresos`), y cada acción del panel en `acceso.registro` (logins, usuarios creados, claves revocadas, entradas rechazadas). | `test_puerta.py::test_compra_en_el_checkout_y_entrada_en_la_puerta` (la segunda lectura muestra la hora y la puerta de la primera) |
| "Esa compra no la hicimos nosotros" (un cliente) | Cada orden queda con el cliente, la sesión y el usuario externo, y para hacerla hace falta la clave de ese cliente. | `test_reglas.py::test_las_ordenes_de_un_cliente_no_aparecen_en_otro` |

### I: filtración de información

| Amenaza | Cómo lo evitamos | Prueba |
|---|---|---|
| Ver las compras de otro cliente | Todas las consultas filtran por el cliente que puso el gateway. | `test_reglas.py::test_un_cliente_no_puede_tocar_la_compra_de_otro` |
| Que un comprador use el token del checkout para listar compras ajenas | El token solo sirve para su sesión: no puede abrir sesiones, ni listar órdenes, ni tocar reservas de otra sesión (403). | `test_autorizacion.py::test_el_token_del_checkout_solo_sirve_para_su_compra` |
| Leer la base y sacar las contraseñas o las claves de la API | En la base hay solo hashes (scrypt para contraseñas, SHA-256 para claves). | `test_panel.py::test_las_contrasenas_se_guardan_con_scrypt` |
| Que un servicio comprometido lea las claves de otro | Cada contenedor monta solo su carpeta de claves (`seguridad/certs/<servicio>`). Por ejemplo, órdenes no tiene la clave de los tokens y nadie tiene la clave privada de la CA. Además, los servicios no corren como root. | toda la suite corre con ese reparto (el entorno local lo hace igual que Docker) |
| Llegar a las rutas internas (`/interno/...`) desde afuera | El gateway no las publica. Además, la red interna de Docker no se ve desde afuera. | `test_autorizacion.py::test_las_rutas_internas_no_se_publican`, `test_reglas.py::test_las_rutas_internas_no_salen_por_el_gateway` |
| Robar la cookie del panel con un script (XSS) | La cookie es `HttpOnly`, `Secure` y `SameSite=Strict`, y todo lo que escribe un usuario se muestra escapado. | `test_panel.py::test_una_cookie_falsificada_no_sirve`, `test_lo_que_escribe_un_usuario_no_se_ejecuta_en_la_pagina` |

### D: denegación de servicio (y fallas)

| Amenaza o falla | Cómo lo manejamos | Prueba |
|---|---|---|
| Se cae una instancia de órdenes o de acceso | Hay dos de cada una. El gateway pasa a la otra y Consul saca a la caída por su chequeo de salud. | `test_fallas.py::test_se_cae_una_instancia_de_ordenes`, `test_se_cae_una_instancia_de_acceso` |
| Se cae el Postgres primario | Hay dos nodos con replicación sincrónica. La réplica toma el candado en Consul y pasa a primario sola. Las aplicaciones tienen los dos nodos en la URL y se conectan al que acepta escrituras. No se pierde ninguna venta confirmada. | `test_fallas.py::test_se_cae_el_primario_de_postgres` (medimos unos 35 s sin poder comprar) |
| Se cae la réplica de Postgres | El primario deja de esperarla (pasa a asincrónico) y se sigue vendiendo. | `test_fallas.py::test_se_cae_la_replica_de_postgres` |
| Se cae un servidor de Consul, incluso el líder | Son 3 con Raft: los otros dos eligen otro líder. Las instancias que estaban anotadas en el caído se anotan en otro. | `test_fallas.py::test_se_cae_el_lider_de_consul` |
| Se cae RabbitMQ | El aviso queda guardado en la base de órdenes (outbox) y el mail sale cuando la cola vuelve. Comprar no depende de la cola. | `test_fallas.py::test_sin_rabbitmq_se_compra_igual_y_el_mail_llega_despues` |
| Se caen las dos instancias de órdenes en medio de un evento | La cartelera sigue andando y en la puerta se sigue entrando: la entrada se valida solo con la firma, y la lectura queda marcada. | `test_fallas.py::test_sin_ordenes_la_cartelera_y_la_puerta_siguen` |
| Fuerza bruta contra el login del panel | Límite por IP en el gateway (429) y bloqueo del usuario. | `test_panel.py` (las dos pruebas de arriba) |
| Que queden dos Postgres primarios (cerebro partido) | Solo es primario el que tiene el candado en Consul. Si un nodo no puede renovar el candado por 7 segundos, apaga su Postgres antes de que venza (a los 10). | `test_fallas.py::test_hay_un_solo_primario_y_es_el_del_candado` |

### E: elevación de privilegios

| Amenaza | Cómo lo evitamos | Prueba |
|---|---|---|
| Que alguien de la puerta vea las ventas, cree usuarios o genere claves | Hay roles (admin y puerta) y cada página del panel exige el suyo (403 si no lo tiene). | `test_panel.py::test_la_gente_de_la_puerta_solo_ve_la_puerta` |
| Cambiarse el rol en la cookie | La cookie es un JWT firmado: si se le cambia el rol, la firma deja de valer y vuelve al login. | `test_panel.py::test_una_cookie_falsificada_no_sirve` |
| Un usuario desactivado que sigue con la sesión abierta | En cada pedido se mira en la base que el usuario siga activo: queda afuera en el momento. | `test_panel.py::test_un_usuario_desactivado_queda_afuera_en_el_momento` |
| Una clave de la API filtrada | El administrador la revoca desde el panel y deja de andar en 10 segundos como mucho (lo que dura el caché de acceso). | `test_autorizacion.py::test_una_clave_revocada_deja_de_andar` |
| Que otro sitio haga que el navegador del administrador mande un formulario (CSRF) | La cookie es `SameSite=Strict` y además los POST del panel exigen que el `Origin` sea el propio panel. | `test_panel.py::test_un_formulario_desde_otro_sitio_se_rechaza` |
| Una entrada del teatro usada en el club | La entrada dice de qué cliente es y la puerta del club la rechaza. | `test_puerta.py::test_una_entrada_del_teatro_no_sirve_en_el_club` |
| Una entrada usada dos veces (o en dos puertas a la vez) | La validación es atómica (clave primaria en `acceso.ingresos`): de diez lecturas simultáneas desde tres puertas, pasa una sola. | `test_puerta.py::test_varias_puertas_leen_la_misma_entrada_a_la_vez` |

## Lo que elegimos (y por qué)

- Entre no perder datos y seguir andando, para la base elegimos no perder datos. Si se
  cae la réplica y justo después el primario, la réplica no toma el lugar, porque le
  faltarían ventas, y el sistema queda sin poder vender hasta que vuelva el primario. Es
  el teorema CAP aplicado: ante una partición preferimos consistencia.
- La replicación sincrónica hace que cada venta tarde un poco más, porque espera a que
  la réplica la escriba en disco. Para una boletería es un buen precio a cambio de no
  perder ninguna venta confirmada.
- El cambio de primario tarda unos 35 segundos. Casi todo es el tiempo que Consul tarda
  en vencer la sesión del nodo caído: le pedimos 10 s, y Consul puede llegar a esperar el
  doble. Se podría bajar atando la sesión a un chequeo de salud, pero eso suma piezas, y
  preferimos un mecanismo simple que se pueda explicar entero.

## Lo que sabemos que no cubrimos

- La CA es de desarrollo. La genera `seguridad/certificados.py` en la carpeta del
  repo (fuera de Git, por el `.gitignore`). En producción los certificados públicos
  vendrían de una CA real (por ejemplo, Let's Encrypt) y las claves de un gestor de secretos.
- Las contraseñas y claves de la demo están en el código, para que la demo se pueda
  levantar sin configurar nada. Se pueden cambiar por variables de entorno.
- Entre servicios no hay TLS mutuo. Cada servicio verifica a quién llama, pero no
  verifica quién lo llama. Las rutas `/interno` dependen de que la red interna no se vea
  desde afuera. El paso siguiente sería TLS mutuo (o Consul Connect).
- Consul no tiene ACL. Quien llegue a la red interna puede anotar servicios (aunque,
  como prueba el impostor, no recibiría pedidos) o leer las claves del candado.
- Los sitios de los clientes usan certificados de nuestra CA. En la realidad cada
  cliente tendría los suyos.
- No hay protección contra un ataque de denegación de servicio grande (muchas IP a la
  vez). Eso se resuelve antes del gateway, con un proveedor de red.
- El token del checkout se ve en la página (lo usa el JavaScript de la compra). Es a
  propósito: vence con la reserva y solo sirve para esa sesión.
