"""El panel del personal del cliente: login y permisos por rol (Entrega 5).

Usuarios de la demo: en el teatro lucia (admin) y jorge (puerta); en el club marta
(admin) y pedro (puerta). Las contraseñas están en el README.
"""
import os
import re
import time
import uuid

import jwt
import pytest
from playwright.sync_api import expect

from ayuda import LOCAL_ENTORNO, SUFIJO, Panel, ingresar_panel

def nuevo_usuario(page, rol="puerta", clave="Clave-de-prueba-123"):
    """Lo crea el administrador del teatro desde el panel y devuelve (usuario, clave)."""
    usuario = "prueba-" + uuid.uuid4().hex[:8]
    ingresar_panel(page, "teatro-avenida", "admin")
    page.click("text=Usuarios")
    page.fill("#nuevo-usuario", usuario)
    page.fill("#nuevo-nombre", "Persona de prueba")
    page.select_option("#nuevo-rol", rol)
    page.fill("#nuevo-clave", clave)
    page.click("#crear")
    expect(page.locator("#mensaje")).to_contain_text(f"Usuario {usuario} creado")
    page.click("text=Salir")
    return usuario, clave


def test_el_administrador_entra_y_ve_las_ventas(page):
    ingresar_panel(page, "teatro-avenida", "admin")
    expect(page).to_have_url(re.compile(r"/panel/ventas$"))
    expect(page.locator("#ventas")).to_be_visible()
    for enlace in ("Ventas", "Puerta", "Usuarios", "Claves de la API"):
        expect(page.locator("header", has_text=enlace)).to_be_visible()


def test_con_la_contrasena_mal_no_entra(page):
    ingresar_panel(page, "teatro-avenida", usuario="lucia", clave="no-es-esta")
    expect(page.locator("#error")).to_have_text("Usuario o contraseña incorrectos.")
    # El mismo mensaje si el usuario no existe: no se puede averiguar qué usuarios hay
    ingresar_panel(page, "teatro-avenida", usuario="no-existe", clave="no-es-esta")
    expect(page.locator("#error")).to_have_text("Usuario o contraseña incorrectos.")


def test_la_gente_de_la_puerta_solo_ve_la_puerta(page):
    ingresar_panel(page, "teatro-avenida", "puerta")
    expect(page).to_have_url(re.compile(r"/panel/puerta$"))
    expect(page.locator("header", has_text="Usuarios")).to_have_count(0)
    base = page.url.split("/panel")[0]
    for ruta in ("/panel/ventas", "/panel/usuarios", "/panel/claves"):
        respuesta = page.goto(base + ruta)
        assert respuesta.status == 403, ruta
        expect(page.locator("#sin-permiso")).to_be_visible()


def test_un_usuario_creado_por_el_administrador_entra_con_su_rol(page):
    usuario, clave = nuevo_usuario(page, "puerta")
    ingresar_panel(page, "teatro-avenida", usuario=usuario, clave=clave)
    expect(page).to_have_url(re.compile(r"/panel/puerta$"))
    assert page.goto(page.url.split("/panel")[0] + "/panel/usuarios").status == 403


def test_un_usuario_desactivado_queda_afuera_en_el_momento(page, browser):
    usuario, clave = nuevo_usuario(page, "puerta")
    otra = browser.new_context(ignore_https_errors=True).new_page()
    ingresar_panel(otra, "teatro-avenida", usuario=usuario, clave=clave)
    expect(otra).to_have_url(re.compile(r"/panel/puerta$"))

    ingresar_panel(page, "teatro-avenida", "admin")
    page.click("text=Usuarios")
    page.locator("#usuarios tr", has_text=usuario).locator("button").click()
    expect(page.locator("#usuarios tr", has_text=usuario)).to_contain_text("desactivado")

    # La sesión que tenía abierta deja de valer, y no puede volver a entrar
    otra.reload()
    expect(otra).to_have_url(re.compile(r"/panel/ingresar$"))
    ingresar_panel(otra, "teatro-avenida", usuario=usuario, clave=clave)
    expect(otra.locator("#error")).to_be_visible()


def test_cinco_intentos_fallidos_bloquean_el_usuario(page):
    usuario, clave = nuevo_usuario(page, "puerta")
    panel = Panel("teatro-avenida")
    for _ in range(5):
        assert panel.ingresar(usuario, "mal-mal-mal").status_code == 401
    # Ahora ni con la contraseña buena
    bloqueado = panel.ingresar(usuario, clave)
    assert bloqueado.status_code == 429
    assert "bloqueado" in bloqueado.text


def test_el_gateway_frena_los_intentos_en_masa():
    """Contra la fuerza bruta desde una misma IP: 60 intentos por minuto (40 de golpe)."""
    # En el entorno sin Docker los intentos salen de otra IP de loopback, para no gastar el
    # límite de las demás pruebas, que salen todas de 127.0.0.1
    origen = "127.0.0.77" if LOCAL_ENTORNO else None
    panel = Panel("teatro-avenida", origen_local=origen)
    codigos = [panel.ingresar("no-existe", f"probando-{i}").status_code for i in range(60)]
    assert 429 in codigos, codigos
    assert codigos[:30].count(429) == 0  # los primeros pasan (y dan 401)
    if not LOCAL_ENTORNO:
        time.sleep(45)  # que se recupere el límite para las pruebas que siguen


def test_la_sesion_del_panel_de_un_cliente_no_sirve_en_otro(page):
    ingresar_panel(page, "teatro-avenida", "admin")
    expect(page).to_have_url(re.compile(r"/panel/ventas$"))
    page.goto(f"https://club-atletico.ticketstar.localhost{SUFIJO}/panel/ventas")
    expect(page).to_have_url(re.compile(r"club-atletico.*/panel/ingresar$"))


def test_una_cookie_falsificada_no_sirve(page):
    ingresar_panel(page, "teatro-avenida", "puerta")
    cookie = next(c for c in page.context.cookies() if c["name"] == "ts_panel")
    assert cookie["httpOnly"] and cookie["secure"] and cookie["sameSite"] == "Strict"
    datos = jwt.decode(cookie["value"], options={"verify_signature": False})
    # Se cambia el rol a admin y se firma con una clave inventada
    falsa = jwt.encode({**datos, "rol": "admin"}, "una-clave-inventada-de-mas-de-32-bytes", algorithm="HS256")
    page.context.add_cookies([{**cookie, "value": falsa}])
    page.goto(page.url.split("/panel")[0] + "/panel/ventas")
    expect(page).to_have_url(re.compile(r"/panel/ingresar$"))


def test_un_formulario_desde_otro_sitio_se_rechaza():
    """CSRF: aunque se tenga la cookie, un POST que viene de otro sitio (Origin) no pasa."""
    panel = Panel("teatro-avenida", "admin")
    respuesta = panel.http.post("/panel/usuarios", headers={"Origin": "https://sitio-malo.example"},
                                data={"usuario": "intruso", "nombre": "x", "rol": "admin", "clave": "x" * 12})
    assert respuesta.status_code == 403


def test_lo_que_escribe_un_usuario_no_se_ejecuta_en_la_pagina(page):
    """XSS: un nombre con HTML se muestra como texto."""
    ingresar_panel(page, "teatro-avenida", "admin")
    page.click("text=Usuarios")
    usuario = "xss-" + uuid.uuid4().hex[:6]
    page.fill("#nuevo-usuario", usuario)
    page.fill("#nuevo-nombre", '<img src=x onerror="window.hackeado=1">')
    page.select_option("#nuevo-rol", "puerta")
    page.fill("#nuevo-clave", "Clave-de-prueba-123")
    page.click("#crear")
    expect(page.locator("#usuarios")).to_contain_text('<img src=x onerror="window.hackeado=1">')
    assert page.evaluate("window.hackeado") is None


@pytest.mark.skipif(not LOCAL_ENTORNO, reason="mira la base: solo en el entorno sin Docker")
def test_las_contrasenas_se_guardan_con_scrypt():
    import psycopg

    from ayuda import CA
    with psycopg.connect(f"postgresql://ticketstar:ticketstar@127.0.0.1:55432/ticketstar"
                         f"?sslmode=verify-full&sslrootcert={CA}") as conn:
        guardadas = [fila[0] for fila in conn.execute("SELECT clave_hash FROM acceso.usuarios")]
        claves_api = [fila[0] for fila in conn.execute("SELECT hash FROM acceso.claves")]
    assert guardadas and all(g.startswith("scrypt$") for g in guardadas)
    assert not any("Admin-Teatro-2026" in g for g in guardadas)
    assert not any(c.startswith("tsk_") for c in claves_api)
