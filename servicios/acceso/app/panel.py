"""Páginas del panel del personal del cliente (Entrega 5).

Lo usan dos tipos de usuario de cada cliente: los administradores (ven las ventas,
manejan los usuarios y las claves de la API) y la gente de la puerta (solo valida
entradas). Todo el texto que viene de afuera pasa por escape() antes de ir al HTML.
"""
from html import escape

ESTILO = """
body { font-family: Arial, sans-serif; background: #f3f4f6; margin: 0; color: #222; }
header { background: #1f3864; color: #fff; padding: 12px 24px; display: flex; align-items: center; gap: 18px; }
header b { font-size: 16px; }
header a, header button { color: #fff; font-size: 14px; background: none; border: 0; cursor: pointer;
                          text-decoration: underline; padding: 0; }
header .quien { margin-left: auto; font-size: 13px; }
main { max-width: 860px; margin: 24px auto; background: #fff; padding: 24px 28px; border: 1px solid #ddd;
       border-radius: 8px; }
h1 { font-size: 20px; margin-top: 0; }
table { border-collapse: collapse; width: 100%; margin: 12px 0; }
th, td { text-align: left; padding: 6px 8px; border-bottom: 1px solid #eee; font-size: 14px; }
th { color: #555; }
label { display: block; margin: 10px 0 4px; font-size: 14px; }
input, select, textarea { font-size: 15px; padding: 6px 8px; width: 100%; box-sizing: border-box; }
textarea { height: 70px; font-family: monospace; font-size: 12px; }
.boton { display: inline-block; margin-top: 12px; padding: 9px 16px; background: #1f3864; color: #fff;
         border: 0; border-radius: 4px; font-size: 14px; cursor: pointer; width: auto; }
.chico { padding: 4px 10px; margin: 0; font-size: 12px; }
.secundario { background: #6b6b6b; }
.error { background: #fdecea; border: 1px solid #f1b0a8; padding: 10px 12px; }
.ok { background: #e7f5e9; border: 1px solid #9fd4a6; padding: 10px 12px; }
.resultado { margin-top: 18px; padding: 18px; border-radius: 8px; font-size: 18px; }
.resultado.valida { background: #1e7e34; color: #fff; }
.resultado.usada, .resultado.invalida { background: #b00020; color: #fff; }
.resultado small { display: block; font-size: 14px; margin-top: 6px; }
.clave { font-family: monospace; background: #fff8e1; border: 1px solid #f0d58a; padding: 8px; word-break: break-all; }
.nota { font-size: 13px; color: #666; }
"""


def pagina(titulo, cuerpo, usuario=None, cliente_nombre=""):
    nav = ""
    if usuario:
        enlaces = ['<a href="/panel/puerta">Puerta</a>']
        if usuario["rol"] == "admin":
            enlaces = ['<a href="/panel/ventas">Ventas</a>'] + enlaces + [
                '<a href="/panel/usuarios">Usuarios</a>', '<a href="/panel/claves">Claves de la API</a>']
        nav = " ".join(enlaces) + f"""
        <span class="quien">{escape(usuario['nombre'])} ({escape(usuario['rol'])})</span>
        <form method="post" action="/panel/salir" style="margin:0"><button>Salir</button></form>"""
    return f"""<!doctype html>
<html lang="es">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(titulo)} - Panel de {escape(cliente_nombre)}</title><style>{ESTILO}</style></head>
<body>
<header><b>Panel de {escape(cliente_nombre)} · TicketStar</b> {nav}</header>
<main>{cuerpo}</main>
</body></html>"""


def ingresar(cliente_nombre, error=None, usuario=""):
    aviso = f'<p class="error" id="error">{escape(error)}</p>' if error else ""
    return pagina("Ingresar", f"""
    <h1>Ingresar al panel</h1>
    {aviso}
    <form method="post" action="/panel/ingresar">
      <label for="usuario">Usuario</label>
      <input id="usuario" name="usuario" value="{escape(usuario)}" autocomplete="username" required>
      <label for="clave">Contraseña</label>
      <input id="clave" name="clave" type="password" autocomplete="current-password" required>
      <button class="boton" id="entrar">Entrar</button>
    </form>
    <p class="nota">Solo para el personal de {escape(cliente_nombre)}. Después de 5 intentos fallidos el usuario
    queda bloqueado 5 minutos.</p>""", cliente_nombre=cliente_nombre)


def prohibido(usuario, cliente_nombre):
    return pagina("Sin permiso", """
    <h1>No tenés permiso para ver esto</h1>
    <p id="sin-permiso">Tu usuario no tiene acceso a esta parte del panel. Si lo necesitás, pedíselo a un
    administrador.</p>""", usuario, cliente_nombre)


def puerta(usuario, cliente_nombre, puertas, elegida, resultado=None):
    opciones = "".join(f'<option{" selected" if p == elegida else ""}>{escape(p)}</option>' for p in puertas)
    caja = ""
    if resultado:
        entrada = resultado.get("entrada") or {}
        detalle = ""
        if entrada:
            fecha = str(entrada.get("fecha", ""))
            if len(fecha) >= 16:  # 2026-12-14T22:00 -> 14/12 a las 22:00
                fecha = f"{fecha[8:10]}/{fecha[5:7]} a las {fecha[11:16]}"
            detalle = (f"<small>{escape(str(entrada.get('evento', '')))} · {escape(fecha)}"
                       f" · Butaca {escape(str(entrada.get('butaca', '')))}</small>")
        if resultado.get("aviso"):
            detalle += f"<small>{escape(resultado['aviso'])}</small>"
        caja = (f'<div class="resultado {resultado["estado"]}" id="resultado" data-estado="{resultado["estado"]}">'
                f'{escape(resultado["mensaje"])}{detalle}</div>')
    return pagina("Puerta", f"""
    <h1>Control de entradas</h1>
    <form method="post" action="/panel/puerta" id="form-puerta">
      <label for="puerta">Puerta</label>
      <select id="puerta" name="puerta">{opciones}</select>
      <label for="codigo">Código de la entrada (lo que tiene el QR)</label>
      <textarea id="codigo" name="codigo" required autofocus></textarea>
      <button class="boton" id="validar">Validar</button>
      <button class="boton" type="button" id="camara" hidden>Escanear con la cámara</button>
    </form>
    {caja}
    <video id="video" hidden playsinline style="width:100%;margin-top:12px"></video>
    <script>
    // En el celular (Chrome de Android) el navegador sabe leer QR: se escanea con la cámara
    // y se valida solo. En la compu se pega el código a mano.
    if ("BarcodeDetector" in window) {{
      const boton = document.getElementById("camara");
      boton.hidden = false;
      boton.onclick = async () => {{
        const video = document.getElementById("video");
        video.hidden = false;
        video.srcObject = await navigator.mediaDevices.getUserMedia({{ video: {{ facingMode: "environment" }} }});
        await video.play();
        const lector = new BarcodeDetector({{ formats: ["qr_code"] }});
        const leer = async () => {{
          const codigos = await lector.detect(video);
          if (codigos.length) {{
            document.getElementById("codigo").value = codigos[0].rawValue;
            document.getElementById("form-puerta").submit();
          }} else {{ requestAnimationFrame(leer); }}
        }};
        leer();
      }};
    }}
    </script>""", usuario, cliente_nombre)


def _pesos(n):
    return "$" + f"{int(n):,}".replace(",", ".")


def _fila(funcion):
    """Entrega 6: la fila de espera de una función, con el botón para prenderla o apagarla."""
    fila = funcion.get("fila")
    accion = f'/panel/funciones/{funcion["funcion_id"]}/fila'
    if fila is None:
        return (f'<form method="post" action="{accion}" class="fila" style="margin:0">apagada '
                f'<input type="hidden" name="accion" value="prender">'
                f'<input name="tanda" type="number" min="1" max="500" value="20" style="width:4em" '
                f'title="Cuántas personas entran por tanda"> por tanda '
                f'<button class="boton chico">Prender</button></form>')
    return (f'<form method="post" action="{accion}" class="fila" style="margin:0">'
            f'<span class="estado-fila">{fila["esperando"]} esperando, {fila["adentro"]} adentro '
            f'(entran {fila["tanda"]} cada {fila["cada_segundos"]} s)</span> '
            f'<input type="hidden" name="accion" value="apagar">'
            f'<button class="boton chico secundario">Apagar</button></form>')


def ventas(usuario, cliente_nombre, datos, ingresos, facturacion=None, error=None):
    if error:
        return pagina("Ventas", f'<h1>Ventas</h1><p class="error">{escape(error)}</p>', usuario, cliente_nombre)
    filas = "".join(
        f"<tr><td>{escape(f['evento'])}</td><td>{escape(f['fecha'][:16].replace('T', ' '))}</td>"
        f"<td>{f['vendidas']}</td><td>{f['reservadas']}</td><td>{f['libres']}</td>"
        f"<td>{ingresos.get(f['funcion_id'], 0)}</td><td>{_pesos(f['recaudado'])}</td>"
        f"<td>{_fila(f)}</td></tr>"
        for f in datos["funciones"])
    ultimas = "".join(
        f"<tr><td>{escape(o['codigo'])}</td><td>{escape(o['usuario_externo'])}</td><td>{escape(o['evento'])}</td>"
        f"<td>{escape(', '.join(o['butacas']))}</td><td>{_pesos(o['total'])}</td></tr>"
        for o in datos["ordenes"])
    # Lo calcula el servicio de facturación (Entrega 6). Si está caído no se pierde nada:
    # las ventas se suman cuando vuelve
    if facturacion is not None:
        fact = (f'<h1 style="margin-top:24px">Lo que te facturamos este mes</h1>'
                f'<p id="facturacion">Entradas vendidas: {facturacion["entradas"]} · Compras: '
                f'{facturacion["ordenes"]} ({_pesos(facturacion["vendido"])}) · Cargo por servicio: '
                f'{_pesos(facturacion["por_entrada"])} por entrada · '
                f'<b>Total a facturar: {_pesos(facturacion["a_cobrar"])}</b></p>')
    else:
        fact = ('<h1 style="margin-top:24px">Lo que te facturamos este mes</h1>'
                '<p id="facturacion">La facturación no está disponible en este momento. Las ventas no se '
                'pierden: se suman apenas vuelva.</p>')
    return pagina("Ventas", f"""
    <h1>Ventas por función</h1>
    <table id="ventas"><tr><th>Evento</th><th>Fecha</th><th>Vendidas</th><th>Reservadas</th><th>Libres</th>
    <th>Ingresaron</th><th>Recaudado</th><th>Fila de espera</th></tr>{filas}</table>
    <h1 style="margin-top:24px">Últimas compras</h1>
    <table id="ultimas"><tr><th>Compra</th><th>Usuario</th><th>Evento</th><th>Butacas</th><th>Total</th></tr>
    {ultimas}</table>{fact}""", usuario, cliente_nombre)


def usuarios(usuario, cliente_nombre, lista, mensaje=None, error=None):
    filas = "".join(
        f"<tr><td>{escape(u['usuario'])}</td><td>{escape(u['nombre'])}</td><td>{escape(u['rol'])}</td>"
        f"<td>{'activo' if u['activo'] else 'desactivado'}</td><td>"
        + (f'<form method="post" action="/panel/usuarios/{u["id"]}/desactivar" style="margin:0">'
           f'<button class="boton chico">Desactivar</button></form>' if u["activo"] and u["id"] != usuario["id"] else "")
        + "</td></tr>" for u in lista)
    aviso = (f'<p class="ok" id="mensaje">{escape(mensaje)}</p>' if mensaje else "") + (
        f'<p class="error" id="error">{escape(error)}</p>' if error else "")
    return pagina("Usuarios", f"""
    <h1>Usuarios del panel</h1>
    {aviso}
    <table id="usuarios"><tr><th>Usuario</th><th>Nombre</th><th>Rol</th><th>Estado</th><th></th></tr>{filas}</table>
    <h1 style="margin-top:24px">Nuevo usuario</h1>
    <form method="post" action="/panel/usuarios">
      <label for="nuevo-usuario">Usuario</label><input id="nuevo-usuario" name="usuario" required>
      <label for="nuevo-nombre">Nombre</label><input id="nuevo-nombre" name="nombre" required>
      <label for="nuevo-rol">Rol</label>
      <select id="nuevo-rol" name="rol"><option value="puerta">Puerta (solo valida entradas)</option>
      <option value="admin">Administrador</option></select>
      <label for="nuevo-clave">Contraseña inicial (10 caracteres o más)</label>
      <input id="nuevo-clave" name="clave" type="password" required>
      <button class="boton" id="crear">Crear usuario</button>
    </form>""", usuario, cliente_nombre)


def claves_api(usuario, cliente_nombre, lista, nueva=None):
    filas = "".join(
        f"<tr><td><code>{escape(c['prefijo'])}…</code></td><td>{c['creada']:%d/%m/%Y %H:%M}</td>"
        f"<td>{'revocada' if c['revocada'] else 'activa'}</td><td>"
        + (f'<form method="post" action="/panel/claves/{escape(c["prefijo"])}/revocar" style="margin:0">'
           f'<button class="boton chico">Revocar</button></form>' if not c["revocada"] else "")
        + "</td></tr>" for c in lista)
    caja = ""
    if nueva:
        caja = f"""<p class="ok">Clave nueva creada. Copiala ahora: no la guardamos y no se vuelve a mostrar.</p>
        <p class="clave" id="clave-nueva">{escape(nueva)}</p>"""
    return pagina("Claves de la API", f"""
    <h1>Claves de la API</h1>
    <p class="nota">Las usa el sistema de {escape(cliente_nombre)} para hablar con TicketStar. Si una clave se
    filtra, se revoca acá y deja de funcionar enseguida.</p>
    {caja}
    <table id="claves"><tr><th>Clave</th><th>Creada</th><th>Estado</th><th></th></tr>{filas}</table>
    <form method="post" action="/panel/claves"><button class="boton" id="nueva-clave">Crear una clave nueva</button></form>
    """, usuario, cliente_nombre)
