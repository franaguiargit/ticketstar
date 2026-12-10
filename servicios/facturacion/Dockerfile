FROM python:3.12-slim

# El contexto de la imagen es la carpeta servicios/, para poder copiar la librería común
WORKDIR /servicio
COPY facturacion/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY comun ./comun
COPY facturacion/app ./app

# No corre como root: si alguien lograra ejecutar algo adentro, no sería administrador
RUN useradd --system --no-create-home servicio
USER servicio

EXPOSE 8000
# Atiende solo por HTTPS, con su certificado (seguridad/certificados.py)
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--ssl-keyfile", "/certs/facturacion.key", "--ssl-certfile", "/certs/facturacion.crt"]
