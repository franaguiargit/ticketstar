FROM python:3.12-slim

# El contexto de la imagen es la carpeta servicios/, para poder copiar la librería común
WORKDIR /servicio
COPY notificaciones/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY comun ./comun
COPY notificaciones/app ./app

# No corre como root: si alguien lograra ejecutar algo adentro, no sería administrador
RUN useradd --system --no-create-home servicio
USER servicio

CMD ["python", "-u", "-m", "app.main"]
