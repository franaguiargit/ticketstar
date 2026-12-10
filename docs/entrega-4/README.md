# Entrega 4: Contratos de interfaz y descubrimiento de servicios

Tag: `v4-contratos`

- [informe-entrega-4.pdf](informe-entrega-4.pdf): el informe descriptivo y técnico. También está el [.docx](informe-entrega-4.docx).
- [contratos.png](contratos.png): los tres contratos, quién cumple y quién usa cada uno.
- [descubrimiento.png](descubrimiento.png): cómo se anotan los servicios en Consul y cómo se encuentran.
- [capturas/](capturas): el contrato abierto en Swagger UI, la pantalla de Consul con los servicios anotados y la compra en el sitio del Club Atlético (forma B).

Los contratos están en [contratos/](../../contratos), con su [README](../../contratos/README.md): cómo leerlos, las reglas de versión y cómo se verifica que el código los cumpla. Para verificarlos sin levantar nada, desde la raíz del repo:

```bash
python contratos/verificar.py
```

Para ver el descubrimiento andando, ver la sección "Descubrimiento de servicios" del [README de la raíz del repo](../../README.md#descubrimiento-de-servicios). Las pruebas están en [pruebas/README.md](../../pruebas/README.md).

![Los contratos](contratos.png)

![El descubrimiento de servicios](descubrimiento.png)
