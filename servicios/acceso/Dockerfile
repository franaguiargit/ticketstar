FROM python:3.12-slim

# El contexto de la imagen es la carpeta servicios/, para poder copiar la librería común
WORKDIR /servicio
COPY acceso/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY comun ./comun
COPY acceso/app ./app

# No corre como root: si alguien lograra ejecutar algo adentro, no sería administrador
RUN useradd --system --no-create-home servicio
USER servicio

EXPOSE 8000
# Atiende solo por HTTPS, con su certificado (seguridad/certificados.py)
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--ssl-keyfile", "/certs/acceso.key", "--ssl-certfile", "/certs/acceso.crt"]
