FROM python:3.12-slim

WORKDIR /pasarela
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY pasarela.py .

RUN useradd --system --create-home pasarela && mkdir /datos && chown pasarela /datos
USER pasarela

EXPOSE 3003
CMD ["uvicorn", "pasarela:app", "--host", "0.0.0.0", "--port", "3003", "--ssl-keyfile", "/certs/pasarela.key", "--ssl-certfile", "/certs/pasarela.crt"]
