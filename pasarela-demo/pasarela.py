"""Pasarela de pagos de prueba (simulada).

No es parte de TicketStar: hace de "la empresa de pagos" con la que cada cliente
tiene su cuenta. No imita a ninguna pasarela real, pero funciona como funcionan
casi todas, que es lo que nos importa para probar TicketStar:

- Cada comercio (el teatro, el club) tiene su cuenta, con un token para la API y
  un secreto con el que la pasarela firma los avisos que manda.
- Forma A: TicketStar crea una "preferencia" (qué se cobra y a dónde volver), la
  persona paga en la página de la pasarela y vuelve al checkout.
- Forma B: el sistema del cliente cobra directo con la tarjeta (POST /v1/pagos).
- En los dos casos la pasarela avisa por webhook (POST a la URL de notificación),
  firmado con HMAC-SHA256 y con la hora, y si no le contestan 2xx reintenta cada
  vez más espaciado.
- Se puede devolver un pago aprobado (reembolso).

Tarjetas de prueba: 4111 1111 1111 1111 se aprueba, 4000 0000 0000 0002 se rechaza.
Guarda todo en un SQLite propio: no comparte nada con TicketStar.
"""
import hashlib
import hmac
import html
import json
import os
import socket
import sqlite3
import threading
import time
import uuid
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Form, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field

URL_PUBLICA = os.environ.get("URL_PUBLICA", "https://localhost:3003")
ARCHIVO = os.environ.get("DATOS", "pasarela.db")
CA = os.path.join(os.environ.get("CERTS", "/certs"), "ca.crt")

# Las cuentas de los comercios de la demo. En una pasarela real se dan de alta en su sitio.
CUENTAS = {
    os.environ.get("TOKEN_TEATRO", "pas_test_teatro_7c1e9a42"): {
        "comercio": "Teatro Avenida", "secreto": os.environ.get("SECRETO_TEATRO", "whsec_teatro_5d2b8e91")},
    os.environ.get("TOKEN_CLUB", "pas_test_club_3f58b2c6"): {
        "comercio": "Club Atlético", "secreto": os.environ.get("SECRETO_CLUB", "whsec_club_a4c7e013")},
}
APRUEBA = "4111111111111111"
RECHAZA = "4000000000000002"

# Para las pruebas de fallas: cuánto tarda la API en contestar y si contesta con error
modo = {"demora": 0.0, "fallar": False}

# Fuera de Docker los nombres *.localhost no siempre se resuelven: los mandamos a 127.0.0.1
if os.environ.get("RESOLVER_LOCALHOST") == "1":
    _original = socket.getaddrinfo

    def _getaddrinfo(host, *args, **kw):
        if isinstance(host, str) and host.endswith(".localhost"):
            host = "127.0.0.1"
        return _original(host, *args, **kw)

    socket.getaddrinfo = _getaddrinfo


# --------------------------------------------------------------------------- base
def conectar():
    conn = sqlite3.connect(ARCHIVO, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def crear_tablas():
    with conectar() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS preferencias (
            id TEXT PRIMARY KEY, cuenta TEXT NOT NULL, monto INTEGER NOT NULL, descripcion TEXT NOT NULL,
            referencia_externa TEXT, url_notificacion TEXT, url_retorno TEXT, creada REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS pagos (
            id TEXT PRIMARY KEY, cuenta TEXT NOT NULL, preferencia TEXT, monto INTEGER NOT NULL,
            descripcion TEXT, referencia_externa TEXT, estado TEXT NOT NULL, tarjeta TEXT NOT NULL,
            url_notificacion TEXT, creado REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS avisos (
            id TEXT PRIMARY KEY, cuenta TEXT NOT NULL, url TEXT NOT NULL, cuerpo TEXT NOT NULL,
            intentos INTEGER NOT NULL DEFAULT 0, proximo REAL NOT NULL, ultimo_error TEXT);
        """)


def cuenta_de(authorization):
    token = (authorization or "").removeprefix("Bearer ").strip()
    if token not in CUENTAS:
        raise HTTPException(401, "Token de la pasarela inválido")
    return token


def demorar():
    if modo["demora"]:
        time.sleep(modo["demora"])
    if modo["fallar"]:
        raise HTTPException(500, "Error interno de la pasarela (simulado)")


def datos_pago(fila):
    return {"id": fila["id"], "estado": fila["estado"], "monto": fila["monto"],
            "descripcion": fila["descripcion"], "referencia_externa": fila["referencia_externa"],
            "preferencia": fila["preferencia"], "tarjeta": "**** " + fila["tarjeta"][-4:],
            "creado": fila["creado"]}


def cobrar(conn, cuenta, monto, descripcion, referencia, tarjeta, url_notificacion, preferencia=None):
    tarjeta = tarjeta.replace(" ", "")
    if tarjeta == APRUEBA:
        estado = "aprobado"
    elif tarjeta == RECHAZA or len(tarjeta) != 16 or not tarjeta.isdigit():
        estado = "rechazado"
    else:
        estado = "aprobado"
    pago_id = "pag_" + uuid.uuid4().hex[:16]
    conn.execute("INSERT INTO pagos VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                 (pago_id, cuenta, preferencia, monto, descripcion, referencia, estado, tarjeta,
                  url_notificacion, time.time()))
    if url_notificacion:
        avisar(conn, cuenta, url_notificacion, {"tipo": "pago", "pago_id": pago_id, "estado": estado})
    return pago_id, estado


# --------------------------------------------------------------------------- avisos (webhooks)
def avisar(conn, cuenta, url, cuerpo):
    conn.execute("INSERT INTO avisos (id, cuenta, url, cuerpo, proximo) VALUES (?, ?, ?, ?, ?)",
                 (uuid.uuid4().hex, cuenta, url, json.dumps(cuerpo), time.time()))


def firmar(secreto, cuerpo, ahora=None):
    """Firma = HMAC-SHA256 de "<hora>.<cuerpo>". Con la hora adentro, un aviso viejo
    copiado no se puede volver a mandar más tarde: el que lo recibe mira la hora."""
    t = str(int(ahora or time.time()))
    firma = hmac.new(secreto.encode(), t.encode() + b"." + cuerpo, hashlib.sha256).hexdigest()
    return f"t={t},v1={firma}"


def mandar_avisos(detener):
    with httpx.Client(verify=CA, timeout=5) as http:
        while not detener.is_set():
            try:
                with conectar() as conn:
                    pendientes = conn.execute(
                        "SELECT * FROM avisos WHERE proximo <= ? ORDER BY proximo LIMIT 20", (time.time(),)).fetchall()
                for aviso in pendientes:
                    cuerpo = aviso["cuerpo"].encode()
                    secreto = CUENTAS[aviso["cuenta"]]["secreto"]
                    try:
                        r = http.post(aviso["url"], content=cuerpo, headers={
                            "Content-Type": "application/json",
                            "X-Pasarela-Firma": firmar(secreto, cuerpo)})
                        error = None if r.is_success else f"respondió {r.status_code}"
                    except httpx.HTTPError as e:
                        error = type(e).__name__
                    with conectar() as conn:
                        if error is None:
                            conn.execute("DELETE FROM avisos WHERE id = ?", (aviso["id"],))
                        elif aviso["intentos"] >= 9:
                            print(f"aviso {aviso['id']} descartado después de 10 intentos ({error})", flush=True)
                            conn.execute("DELETE FROM avisos WHERE id = ?", (aviso["id"],))
                        else:
                            # 1, 2, 4, 8... segundos, como mucho un minuto
                            espera = min(2 ** aviso["intentos"], 60)
                            print(f"aviso a {aviso['url']} falló ({error}), reintento en {espera} s", flush=True)
                            conn.execute("UPDATE avisos SET intentos = intentos + 1, proximo = ?, ultimo_error = ? "
                                         "WHERE id = ?", (time.time() + espera, error, aviso["id"]))
            except Exception as e:  # que el hilo no se muera por un error raro
                print("error mandando avisos:", e, flush=True)
            detener.wait(0.5)


@asynccontextmanager
async def lifespan(app):
    crear_tablas()
    detener = threading.Event()
    threading.Thread(target=mandar_avisos, args=(detener,), daemon=True).start()
    yield
    detener.set()


app = FastAPI(title="Pasarela de pagos de prueba", lifespan=lifespan)


# --------------------------------------------------------------------------- API para comercios
class NuevaPreferencia(BaseModel):
    monto: int = Field(gt=0)
    descripcion: str
    referencia_externa: str | None = None
    url_notificacion: str | None = None
    url_retorno: str


class NuevoPago(BaseModel):
    monto: int = Field(gt=0)
    descripcion: str
    referencia_externa: str | None = None
    tarjeta: str
    url_notificacion: str | None = None


@app.post("/v1/preferencias", status_code=201)
def crear_preferencia(datos: NuevaPreferencia, authorization: str | None = Header(default=None)):
    cuenta = cuenta_de(authorization)
    demorar()
    pref = "pref_" + uuid.uuid4().hex[:16]
    with conectar() as conn:
        conn.execute("INSERT INTO preferencias VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                     (pref, cuenta, datos.monto, datos.descripcion, datos.referencia_externa,
                      datos.url_notificacion, datos.url_retorno, time.time()))
    return {"id": pref, "url_pago": f"{URL_PUBLICA}/pagar/{pref}"}


@app.post("/v1/pagos", status_code=201)
def crear_pago(datos: NuevoPago, authorization: str | None = Header(default=None)):
    cuenta = cuenta_de(authorization)
    demorar()
    with conectar() as conn:
        pago_id, _ = cobrar(conn, cuenta, datos.monto, datos.descripcion, datos.referencia_externa,
                            datos.tarjeta, datos.url_notificacion)
        return datos_pago(conn.execute("SELECT * FROM pagos WHERE id = ?", (pago_id,)).fetchone())


@app.get("/v1/pagos/{pago_id}")
def ver_pago(pago_id: str, authorization: str | None = Header(default=None)):
    cuenta = cuenta_de(authorization)
    demorar()
    with conectar() as conn:
        fila = conn.execute("SELECT * FROM pagos WHERE id = ? AND cuenta = ?", (pago_id, cuenta)).fetchone()
    if fila is None:
        raise HTTPException(404, "No existe ese pago en esta cuenta")
    return datos_pago(fila)


@app.post("/v1/pagos/{pago_id}/reembolso")
def reembolsar(pago_id: str, authorization: str | None = Header(default=None)):
    cuenta = cuenta_de(authorization)
    demorar()
    with conectar() as conn:
        fila = conn.execute("SELECT * FROM pagos WHERE id = ? AND cuenta = ?", (pago_id, cuenta)).fetchone()
        if fila is None:
            raise HTTPException(404, "No existe ese pago en esta cuenta")
        if fila["estado"] == "rechazado":
            raise HTTPException(409, "Un pago rechazado no se puede devolver")
        if fila["estado"] == "aprobado":
            conn.execute("UPDATE pagos SET estado = 'reembolsado' WHERE id = ?", (pago_id,))
        return datos_pago(conn.execute("SELECT * FROM pagos WHERE id = ?", (pago_id,)).fetchone())


# --------------------------------------------------------------------------- página de pago (forma A)
ESTILO = """
body { font-family: system-ui, sans-serif; background: #eef2f0; margin: 0; color: #1d2b25; }
header { background: #1f5f4a; color: white; padding: 14px 24px; font-weight: 600; }
header small { font-weight: 400; opacity: .8; margin-left: 8px; }
main { max-width: 440px; margin: 32px auto; background: white; border-radius: 10px; padding: 24px 28px;
       box-shadow: 0 1px 4px rgba(0,0,0,.08); }
.monto { font-size: 30px; font-weight: 700; margin: 6px 0 16px; }
label { display: block; font-size: 14px; margin: 12px 0 4px; }
input { width: 100%; box-sizing: border-box; padding: 10px; font-size: 16px; border: 1px solid #b7c4be; border-radius: 6px; }
button { margin-top: 18px; width: 100%; padding: 12px; font-size: 16px; background: #1f5f4a; color: white;
         border: 0; border-radius: 6px; cursor: pointer; }
.ayuda { font-size: 13px; color: #5b6b64; margin-top: 16px; }
.ok { color: #1f7a3a; } .mal { color: #b00020; }
a { color: #1f5f4a; }
"""


def pagina(titulo, cuerpo):
    return HTMLResponse(f"""<!DOCTYPE html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{titulo}</title>
<style>{ESTILO}</style></head><body>
<header>Pasarela de pagos de prueba <small>simulada, no mueve plata de verdad</small></header>
<main>{cuerpo}</main></body></html>""")


def plata(monto):
    return f"${monto:,}".replace(",", ".")


def volver(url, estado):
    return f"{url}{'&' if '?' in url else '?'}estado={estado}"


@app.get("/pagar/{pref}", response_class=HTMLResponse)
def pagina_pago(pref: str):
    with conectar() as conn:
        p = conn.execute("SELECT * FROM preferencias WHERE id = ?", (pref,)).fetchone()
        aprobado = conn.execute("SELECT 1 FROM pagos WHERE preferencia = ? AND estado != 'rechazado'",
                                (pref,)).fetchone()
    if p is None:
        return pagina("Pago", "<h2>No encontramos ese pago</h2>")
    comercio = html.escape(CUENTAS[p["cuenta"]]["comercio"])
    if aprobado:
        return pagina("Pago", f"""<h2 class="ok">Este pago ya está hecho</h2>
<p><a href="{html.escape(volver(p['url_retorno'], 'aprobado'))}">Volver a {comercio}</a></p>""")
    return pagina(f"Pagar a {comercio}", f"""
<div>Le pagás a <strong id="comercio">{comercio}</strong></div>
<div>{html.escape(p['descripcion'])}</div>
<div class="monto" id="monto">{plata(p['monto'])}</div>
<form method="post">
  <label for="tarjeta">Número de tarjeta</label>
  <input id="tarjeta" name="tarjeta" inputmode="numeric" autocomplete="off" placeholder="4111 1111 1111 1111" required>
  <label for="titular">Nombre del titular</label>
  <input id="titular" name="titular" autocomplete="off" required>
  <button id="pagar">Pagar {plata(p['monto'])}</button>
</form>
<p class="ayuda">Tarjetas de prueba: 4111 1111 1111 1111 (se aprueba) y 4000 0000 0000 0002 (se rechaza).</p>
<p class="ayuda"><a href="{html.escape(volver(p['url_retorno'], 'cancelado'))}">Cancelar y volver a {comercio}</a></p>
""")


@app.post("/pagar/{pref}", response_class=HTMLResponse)
def pagar(pref: str, tarjeta: str = Form(), titular: str = Form()):
    with conectar() as conn:
        p = conn.execute("SELECT * FROM preferencias WHERE id = ?", (pref,)).fetchone()
        if p is None:
            return pagina("Pago", "<h2>No encontramos ese pago</h2>")
        if conn.execute("SELECT 1 FROM pagos WHERE preferencia = ? AND estado != 'rechazado'", (pref,)).fetchone():
            return RedirectResponse(f"/pagar/{pref}", status_code=303)
        _, estado = cobrar(conn, p["cuenta"], p["monto"], p["descripcion"], p["referencia_externa"],
                           tarjeta, p["url_notificacion"], preferencia=pref)
    comercio = html.escape(CUENTAS[p["cuenta"]]["comercio"])
    if estado == "aprobado":
        destino = html.escape(volver(p["url_retorno"], "aprobado"))
        return pagina("Pago aprobado", f"""<meta http-equiv="refresh" content="2;url={destino}">
<h2 class="ok" id="resultado">Pago aprobado</h2><p>Te estamos llevando de vuelta a {comercio}...</p>
<p><a href="{destino}" id="volver">Volver a {comercio}</a></p>""")
    return pagina("Pago rechazado", f"""<h2 class="mal" id="resultado">La tarjeta fue rechazada</h2>
<p><a href="/pagar/{pref}" id="reintentar">Probar con otra tarjeta</a></p>
<p><a href="{html.escape(volver(p['url_retorno'], 'rechazado'))}" id="volver">Volver a {comercio}</a></p>""")


# --------------------------------------------------------------------------- para las pruebas
class Modo(BaseModel):
    demora: float = 0
    fallar: bool = False


@app.post("/prueba/modo")
def cambiar_modo(datos: Modo):
    """Simula una pasarela lenta o con errores (para probar el circuit breaker de TicketStar)."""
    modo.update(demora=datos.demora, fallar=datos.fallar)
    return modo


@app.get("/")
def inicio():
    return {"pasarela": "de prueba", "modo": modo}
