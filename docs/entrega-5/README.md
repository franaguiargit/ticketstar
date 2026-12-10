# Entrega 5: Seguridad y confiabilidad

Tag: `v5-seguridad`

- [informe-entrega-5.pdf](informe-entrega-5.pdf): el informe descriptivo y técnico. También está el [.docx](informe-entrega-5.docx).
- [amenazas.md](amenazas.md): el informe de amenazas (STRIDE). Cada amenaza dice cómo la cubrimos y qué prueba lo comprueba.
- [seguridad.png](seguridad.png): quién se identifica cómo, quién revisa cada credencial y qué va cifrado.
- [replicacion.png](replicacion.png): los dos nodos de Postgres y el candado en Consul.
- [capturas/](capturas): el panel del personal, la puerta (entrada válida y entrada ya usada), el checkout y el mail con el QR, y Consul con sus 3 servidores.

## Qué hay de nuevo

- Todo va cifrado con TLS, con una CA propia de desarrollo que arma [seguridad/certificados.py](../../seguridad/certificados.py) (la primera vez que se levanta, lo hace solo el contenedor `certificados`).
- El servicio [acceso](../../servicios/acceso) revisa cada pedido que entra por el gateway. Maneja las claves de la API de los clientes, el token del checkout, los usuarios del personal (panel en `/panel`) y la validación de entradas en la puerta.
- Las órdenes traen sus entradas, una por butaca, con un QR firmado.
- Hay dos instancias de órdenes y de acceso, dos nodos de Postgres (primario y réplica, con [bases/postgres/nodo.py](../../bases/postgres/nodo.py)) y tres servidores de Consul.
- La API pasó a la versión 1.1.0: ahora pide credencial (es un cambio que rompe, ver la sección "Autenticación" de [api-clientes.v1.yaml](../../contratos/api-clientes.v1.yaml)).

## Para probarlo

```bash
docker compose up -d --build
docker compose -f clientes-demo/teatro-avenida/docker-compose.yml up -d --build
```

El navegador va a avisar que no conoce la CA. Para que no avise, hay que importar `seguridad/certs/ca.crt` como autoridad de confianza; si no, alcanza con aceptar el aviso.

| Qué | Dónde | Usuario y contraseña |
|---|---|---|
| Sitio del teatro (forma A) | https://localhost:3001 | |
| Panel del teatro | https://teatro-avenida.ticketstar.localhost/panel | lucia / Admin-Teatro-2026 (admin), jorge / Puerta-Teatro-2026 (puerta) |
| Panel del club | https://club-atletico.ticketstar.localhost/panel | marta / Admin-Club-2026 (admin), pedro / Puerta-Club-2026 (puerta) |
| La API | https://teatro-avenida.ticketstar.localhost/v1/eventos | header `Authorization: Bearer tsk_teatro_demo_9f2c4e1ab7d84c3e` |
| Consul | https://localhost:8501/ui | |
| Mails | http://localhost:8025 | |

Las pruebas de esta entrega son `test_tls.py`, `test_autorizacion.py`, `test_panel.py`, `test_puerta.py` y `test_fallas.py` (ver [pruebas/README.md](../../pruebas/README.md)).

![Seguridad](seguridad.png)

![Réplicas](replicacion.png)
