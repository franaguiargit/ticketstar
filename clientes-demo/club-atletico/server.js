// Sitio de prueba del Club Atlético, el segundo cliente de TicketStar (Entrega 4).
//
// Usa la forma B de integración: la persona nunca sale del sitio del club. El club
// arma su propia pantalla de ubicaciones y su propio paso de pago, y a TicketStar
// solo le habla por la API, de servidor a servidor.
//
// Lo escribimos mirando solamente el contrato (contratos/api-clientes.v1.yaml), sin
// mirar el código de TicketStar. Al lado de cada llamada está el operationId del
// contrato que usa. Igual que el sitio del teatro, no usa librerías: solo Node.

const fs = require("node:fs");
const http = require("node:http");
const https = require("node:https");

const PUERTO = Number(process.env.PUERTO || 3000);
const TICKETSTAR_API = process.env.TICKETSTAR_API || "https://club-atletico.ticketstar.localhost";

// El login del club todavía no está hecho, así que usamos siempre este socio
const SOCIO = { id: "socio-77", nombre: "Martín", email: "martin@example.com" };

class ErrorTicketStar extends Error {
  constructor(mensaje, estado) {
    super(mensaje);
    this.estado = estado;
  }
}

// La clave de la API que nos dio TicketStar (Entrega 5). Va en cada llamada, de servidor
// a servidor: nunca llega al navegador de la persona.
const CLAVE_API = process.env.TICKETSTAR_CLAVE || "tsk_club_demo_51be07c3a9e24f6d";
const CABECERAS = { Authorization: `Bearer ${CLAVE_API}` };

// La cuenta del club en la pasarela de pagos (Entrega 6). El club cobra con su cuenta y
// después le pasa a TicketStar el id del pago, que TicketStar verifica con la pasarela.
const PASARELA_API = process.env.PASARELA_API || "https://pasarela:3003";
const PASARELA_TOKEN = process.env.PASARELA_TOKEN || "pas_test_club_3f58b2c6";
// Las tarjetas que el socio tiene guardadas en el club (de prueba: la segunda se rechaza)
const TARJETAS = { "1111": "4111111111111111", "0002": "4000000000000002" };

async function cobrarEnLaPasarela(reserva, tarjeta) {
  let respuesta;
  try {
    respuesta = await fetch(PASARELA_API + "/v1/pagos", {
      method: "POST",
      headers: { Authorization: `Bearer ${PASARELA_TOKEN}`, "Content-Type": "application/json" },
      body: JSON.stringify({
        monto: reserva.total,
        descripcion: `${reserva.evento} - ${reserva.butacas.join(", ")}`,
        referencia_externa: reserva.id,   // así TicketStar sabe de qué reserva es el pago
        tarjeta,
        url_notificacion: TICKETSTAR_API + "/webhooks/pasarela",
      }),
      signal: AbortSignal.timeout(5000),
    });
  } catch {
    throw new ErrorTicketStar("La pasarela de pagos no responde. Probá de nuevo en un rato.", 503);
  }
  if (!respuesta.ok) throw new ErrorTicketStar("La pasarela de pagos no está disponible", 503);
  return respuesta.json();
}

async function llamarTicketStar(metodo, ruta, cuerpo) {
  let respuesta;
  try {
    respuesta = await fetch(TICKETSTAR_API + ruta, {
      method: metodo,
      headers: cuerpo ? { ...CABECERAS, "Content-Type": "application/json" } : CABECERAS,
      body: cuerpo ? JSON.stringify(cuerpo) : undefined,
      signal: AbortSignal.timeout(5000),
    });
  } catch {
    throw new ErrorTicketStar("TicketStar no responde", 0);
  }
  if (respuesta.status === 204) return null;
  const datos = await respuesta.json().catch(() => ({}));
  if (!respuesta.ok) {
    // El contrato dice que los errores vienen como { detail: texto } (o una lista si el pedido está mal armado)
    const detalle = typeof datos.detail === "string" ? datos.detail : `error ${respuesta.status}`;
    throw new ErrorTicketStar(detalle, respuesta.status);
  }
  return datos;
}

function escapar(texto) {
  const reemplazos = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  return String(texto ?? "").replace(/[&<>"']/g, (c) => reemplazos[c]);
}

// "2026-12-21T17:00:00" -> "21/12 a las 17:00"
function formatearFecha(iso) {
  const [fecha, hora] = iso.split("T");
  const [, mes, dia] = fecha.split("-");
  return `${dia}/${mes} a las ${hora.slice(0, 5)}`;
}

const pesos = (n) => "$" + Number(n).toLocaleString("es-AR");

function pagina(titulo, contenido) {
  return `<!doctype html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>${escapar(titulo)}</title>
<style>
.entradas { margin-top: 8px; } .entrada { display: inline-block; text-align: center; margin: 4px 12px 4px 0; font-size: 12px; } .entrada svg { display: block; }
  body { font-family: Verdana, sans-serif; margin: 0; background: #f2f5f2; color: #1d2b1d; font-size: 14px; }
  header { background: #14532d; color: #fff; padding: 14px 24px; border-bottom: 5px solid #facc15; }
  header h1 { margin: 0; font-size: 22px; }
  header p { margin: 4px 0 0; font-size: 13px; }
  header a { color: #fff; }
  main { max-width: 900px; margin: 20px auto; padding: 0 16px; }
  .caja { background: #fff; border: 1px solid #cfdacf; border-radius: 4px; padding: 12px 16px; margin-bottom: 12px; }
  .caja h3 { margin: 0 0 4px; }
  .gris { color: #667; font-size: 13px; }
  .boton { background: #14532d; color: #fff; border: 0; padding: 7px 12px; border-radius: 3px; cursor: pointer;
           font-size: 13px; text-decoration: none; display: inline-block; }
  .boton.claro { background: #fff; color: #14532d; border: 1px solid #14532d; }
  .sector { margin: 14px 0 6px; font-weight: bold; }
  .fila { white-space: nowrap; margin: 1px 0; }
  .fila b { display: inline-block; width: 20px; font-size: 11px; color: #667; }
  .ubicacion { display: inline-block; }
  .ubicacion input { display: none; }
  .ubicacion span { display: inline-block; width: 22px; height: 18px; line-height: 18px; margin: 1px; font-size: 9px;
                    text-align: center; border: 1px solid #6a9a6a; background: #e3f2e3; border-radius: 3px; cursor: pointer; }
  .ubicacion input:checked + span { background: #facc15; border-color: #a18300; }
  .ubicacion input:disabled + span { background: #ddd; border-color: #ccc; color: #aaa; cursor: default; }
  .error { background: #fdecea; border: 1px solid #f1b0a8; padding: 10px 12px; }
  .ok { background: #e7f6e7; border: 1px solid #9ccf9c; padding: 10px 12px; }
  table { border-collapse: collapse; }
  td { padding: 3px 12px 3px 0; }
  footer { text-align: center; font-size: 11px; color: #889; margin: 24px 0; }
</style>
</head>
<body>
<header><h1>Club Atlético</h1><p>Socio: ${escapar(SOCIO.nombre)} (${escapar(SOCIO.id)}) · <a href="/">Partidos y eventos</a> · <a href="/mis-entradas">Mis entradas</a> · <a href="/avisos">Avisos</a></p></header>
<main>${contenido}</main>
<footer>Venta de entradas powered by TicketStar</footer>
</body>
</html>`;
}

const avisoError = (texto) => (texto ? `<p class="error" id="error">${escapar(texto)}</p>` : "");

// --------------------------------------------------------------------------- páginas
async function paginaCartelera() {
  const { eventos } = await llamarTicketStar("GET", "/v1/eventos"); // listarEventos
  const lista = eventos.map((evento) => `
    <div class="caja evento">
      <h3>${escapar(evento.nombre)}</h3>
      <p class="gris">${escapar(evento.lugar)} · ${escapar(evento.descripcion)}</p>
      ${evento.funciones.map((f) => `
        <p>${formatearFecha(f.fecha)} · ${f.capacidad} ubicaciones
        <a class="boton" href="/funcion/${f.id}">Elegir ubicación</a></p>`).join("")}
    </div>`).join("");
  return pagina("Club Atlético - Entradas", "<h2>Partidos y eventos</h2>" + lista);
}

async function paginaUbicaciones(funcionId, error) {
  const { funcion, butacas } = await llamarTicketStar("GET", `/v1/funciones/${funcionId}/butacas`); // verButacas

  // Agrupamos las ubicaciones por sector y por fila para dibujar el estadio
  const sectores = new Map();
  for (const b of butacas) {
    if (!sectores.has(b.sector)) sectores.set(b.sector, { precio: b.precio, filas: new Map() });
    const filas = sectores.get(b.sector).filas;
    if (!filas.has(b.fila)) filas.set(b.fila, []);
    filas.get(b.fila).push(b);
  }
  let mapa = "";
  for (const [nombre, sector] of sectores) {
    mapa += `<div class="sector">${escapar(nombre)} · ${pesos(sector.precio)}</div>`;
    for (const [fila, lugares] of sector.filas) {
      mapa += `<div class="fila"><b>${escapar(fila)}</b>` + lugares.map((b) => `
        <label class="ubicacion" title="${escapar(b.codigo)}"><input type="checkbox" name="butaca" value="${escapar(b.codigo)}"
          ${b.estado === "libre" ? "" : "disabled"}><span>${b.numero}</span></label>`).join("") + "</div>";
    }
  }
  const libres = butacas.filter((b) => b.estado === "libre").length;
  return pagina(`${funcion.evento} - Club Atlético`, `
    <h2>${escapar(funcion.evento)}</h2>
    <p class="gris">${escapar(funcion.lugar)} · ${formatearFecha(funcion.fecha)} · quedan ${libres} ubicaciones</p>
    ${avisoError(error)}
    <form method="post" action="/reservar" class="caja">
      <input type="hidden" name="funcion_id" value="${funcion.id}">
      <p>Elegí hasta 6 ubicaciones (en gris las que ya no están).</p>
      ${mapa}
      <p><button class="boton" id="reservar">Reservar las ubicaciones</button></p>
    </form>`);
}

async function paginaReserva(reservaId, error) {
  const reserva = await llamarTicketStar("GET", `/v1/reservas/${encodeURIComponent(reservaId)}`); // verReserva
  if (reserva.estado !== "activa" || reserva.vencida) {
    return pagina("Reserva - Club Atlético", `<p class="error">Esa reserva ya no está activa.</p>
      <p><a class="boton" href="/funcion/${reserva.funcion_id}">Elegir de nuevo</a></p>`);
  }
  const hora = new Date(reserva.vence).toLocaleTimeString("es-AR", { hour: "2-digit", minute: "2-digit", hour12: false });
  return pagina("Pagar - Club Atlético", `
    <h2>Tus ubicaciones están reservadas</h2>
    ${avisoError(error)}
    <div class="caja">
      <table>
        <tr><td>Evento</td><td>${escapar(reserva.evento)}</td></tr>
        <tr><td>Fecha</td><td>${formatearFecha(reserva.fecha)}</td></tr>
        <tr><td>Ubicaciones</td><td id="ubicaciones">${reserva.butacas.map(escapar).join(", ")}</td></tr>
        <tr><td>Total</td><td id="total">${pesos(reserva.total)}</td></tr>
      </table>
      <p class="gris">La reserva se mantiene hasta las ${hora}. El pago lo cobra el club con su cuenta de la pasarela.</p>
      <form method="post" action="/reserva/${reserva.id}/pagar" style="display:inline">
        <select name="tarjeta" id="tarjeta">
          <option value="1111">Tarjeta terminada en 1111</option>
          <option value="0002">Tarjeta terminada en 0002</option>
        </select>
        <button class="boton" id="pagar">Pagar con la tarjeta del socio</button></form>
      <form method="post" action="/reserva/${reserva.id}/cancelar" style="display:inline">
        <button class="boton claro">Cancelar</button></form>
    </div>`);
}

// Las entradas de una compra, con su QR. El QR ya viene dibujado por TicketStar (SVG);
// el texto del código va en data-codigo para poder copiarlo.
function entradasConQr(orden) {
  const entradas = orden.entradas || [];
  if (!entradas.length) return "";
  return '<div class="entradas">' + entradas.map((e) => `
    <div class="entrada" data-codigo="${escapar(e.codigo)}">${e.qr_svg}<span>${escapar(e.butaca)}</span></div>`).join("") + "</div>";
}

async function paginaMisEntradas(codigoNuevo) {
  const { ordenes } = await llamarTicketStar("GET", "/v1/ordenes?usuario_externo=" + encodeURIComponent(SOCIO.id)); // listarOrdenes
  const aviso = codigoNuevo ? `<p class="ok">¡Listo! Tu compra ${escapar(codigoNuevo)} está confirmada.</p>` : "";
  const lista = ordenes.length ? ordenes.map((o) => `
    <div class="caja compra">
      <h3>${escapar(o.evento)}</h3>
      <p class="gris">${escapar(o.lugar)} · ${formatearFecha(o.fecha)}</p>
      <p>Ubicaciones: ${o.butacas.map(escapar).join(", ")} · Total ${pesos(o.total)} · Compra ${escapar(o.codigo)}</p>
      ${entradasConQr(o)}
    </div>`).join("") : "<p>Todavía no compraste entradas.</p>";
  return pagina("Mis entradas - Club Atlético", "<h2>Mis entradas</h2>" + aviso + lista);
}

// --------------------------------------------------------------------------- acciones
async function reservar(formulario) {
  const funcionId = Number(formulario.get("funcion_id"));
  const butacas = formulario.getAll("butaca");
  if (butacas.length === 0) return `/funcion/${funcionId}?error=` + encodeURIComponent("Elegí al menos una ubicación");
  try {
    // abrirSesion: la compra se abre a nombre de nuestro socio. En la forma B no hace falta url_retorno
    const sesion = await llamarTicketStar("POST", "/v1/sesiones", { usuario_externo: SOCIO.id, email: SOCIO.email });
    // reservarButacas: o quedan todas o ninguna
    const reserva = await llamarTicketStar("POST", "/v1/reservas", { sesion_id: sesion.id, funcion_id: funcionId, butacas });
    return `/reserva/${reserva.id}`;
  } catch (error) {
    // 409: alguna ya la tiene otra persona; 422: más de 6 o una que no existe
    if (error.estado === 409 || error.estado === 422) {
      return `/funcion/${funcionId}?error=` + encodeURIComponent(error.message);
    }
    throw error;
  }
}

async function pagar(reservaId, formulario) {
  // 1. El club cobra con su cuenta de la pasarela. 2. Le pasa el pago a TicketStar, que lo
  // verifica con la pasarela y confirma la compra (o la devuelve si la reserva ya no vale)
  const volver = (texto) => `/reserva/${encodeURIComponent(reservaId)}?error=` + encodeURIComponent(texto);
  try {
    const reserva = await llamarTicketStar("GET", `/v1/reservas/${encodeURIComponent(reservaId)}`); // verReserva
    const cobro = await cobrarEnLaPasarela(reserva, TARJETAS[formulario.get("tarjeta")] || TARJETAS["1111"]);
    if (cobro.estado !== "aprobado") return volver("La tarjeta fue rechazada. Probá con otra.");
    const pago = await llamarTicketStar("POST", "/v1/pagos", { reserva_id: reservaId, pago_pasarela: cobro.id }); // pagarReserva
    if (pago.estado === "confirmado") {
      const orden = await llamarTicketStar("GET", `/v1/ordenes/${encodeURIComponent(pago.orden_id)}`); // verOrden
      return "/mis-entradas?compra=" + encodeURIComponent(orden.codigo);
    }
    if (pago.estado === "reembolsado") return volver(pago.detalle || "No se pudo confirmar la compra y se devolvió el pago.");
    // aprobado: TicketStar lo va a confirmar apenas pueda; la compra aparece en "Mis entradas"
    return "/mis-entradas";
  } catch (error) {
    if ([402, 409, 422, 503].includes(error.estado)) return volver(error.message);
    throw error;
  }
}

async function cancelar(reservaId) {
  const reserva = await llamarTicketStar("GET", `/v1/reservas/${encodeURIComponent(reservaId)}`); // verReserva
  await llamarTicketStar("DELETE", `/v1/reservas/${encodeURIComponent(reservaId)}`); // cancelarReserva
  return `/funcion/${reserva.funcion_id}`;
}

// --------------------------------------------------------------------------- servidor
function leerFormulario(req) {
  return new Promise((resolve, reject) => {
    let cuerpo = "";
    req.on("data", (parte) => { cuerpo += parte; });
    req.on("end", () => resolve(new URLSearchParams(cuerpo)));
    req.on("error", reject);
  });
}

function responder(res, estado, html) {
  res.writeHead(estado, { "Content-Type": "text/html; charset=utf-8" });
  res.end(html);
}

function redirigir(res, destino) {
  res.writeHead(303, { Location: destino });
  res.end();
}

// Desde la Entrega 5 el sitio se sirve por HTTPS (TLS_CERT y TLS_KEY) y, al llamar a
// TicketStar, Node verifica nuestro certificado (la CA va en NODE_EXTRA_CA_CERTS).
// --------------------------------------------------------------------------- avisos de TicketStar (Entrega 6)
// TicketStar nos avisa por webhook cuando se confirma una compra, vence una reserva o se
// devuelve un pago. Verificamos la firma (HMAC-SHA256 con el secreto que nos dio TicketStar)
// y la hora, para saber que el aviso es de TicketStar y que no es uno viejo reenviado. Si
// el mismo aviso llega dos veces (por un reintento), no lo procesamos de nuevo.
const crypto = require("node:crypto");
const SECRETO_WEBHOOK = process.env.TICKETSTAR_SECRETO_WEBHOOK || "whts_club_8d1e6a35";
const avisos = [];          // los últimos avisos (en un sistema de verdad irían a la base)
const vistos = new Set();

function leerCuerpo(req) {
  return new Promise((resolve, reject) => {
    const partes = [];
    req.on("data", (parte) => partes.push(parte));
    req.on("end", () => resolve(Buffer.concat(partes)));
    req.on("error", reject);
  });
}

function firmaValida(encabezado, cuerpo) {
  const partes = Object.fromEntries(String(encabezado || "").split(",").map((p) => p.split("=", 2)));
  const t = Number(partes.t);
  if (!t || Math.abs(Date.now() / 1000 - t) > 300) return false;
  const esperada = crypto.createHmac("sha256", SECRETO_WEBHOOK).update(`${t}.`).update(cuerpo).digest("hex");
  const recibida = String(partes.v1 || "");
  return recibida.length === esperada.length && crypto.timingSafeEqual(Buffer.from(recibida), Buffer.from(esperada));
}

async function recibirAviso(req, res) {
  const cuerpo = await leerCuerpo(req);
  if (!firmaValida(req.headers["x-ticketstar-firma"], cuerpo)) {
    res.writeHead(401, { "Content-Type": "application/json" });
    res.end(JSON.stringify({ detail: "La firma del aviso no es válida" }));
    return;
  }
  const aviso = JSON.parse(cuerpo.toString("utf-8"));
  if (!vistos.has(aviso.id)) {
    vistos.add(aviso.id);
    avisos.unshift({ ...aviso, recibido: new Date().toISOString() });
    avisos.length = Math.min(avisos.length, 200);
    console.log(`Aviso de TicketStar: ${aviso.tipo}`);
  }
  res.writeHead(200, { "Content-Type": "application/json" });
  res.end(JSON.stringify({ recibido: true }));
}

function describirAviso(aviso) {
  const d = aviso.datos || {};
  const lista = (d.butacas || []).map(escapar).join(", ");
  if (aviso.tipo === "orden.confirmada") return `Compra ${escapar(d.codigo)} confirmada: ${escapar(d.evento)} (${lista})`;
  if (aviso.tipo === "reserva.vencida") return `Venció sin pagarse la reserva de ${escapar(d.usuario_externo)} (${lista})`;
  if (aviso.tipo === "pago.reembolsado") {
    return `Se devolvió un pago de $${Number(d.monto).toLocaleString("es-AR")}: ${escapar(d.motivo)}`;
  }
  return escapar(aviso.tipo);
}

function paginaAvisos() {
  const filas = avisos.map((a) => `
    <tr class="aviso-recibido" data-tipo="${escapar(a.tipo)}">
      <td>${new Date(a.recibido).toLocaleTimeString("es-AR", { hour12: false })}</td>
      <td>${escapar(a.tipo)}</td><td>${describirAviso(a)}</td></tr>`).join("");
  return pagina("Avisos de TicketStar", `<h2>Avisos de TicketStar</h2>
    <p>Lo que nos avisó TicketStar por webhook, con la firma verificada. Es para el personal del club.</p>
    ${filas ? `<table id="avisos">${filas}</table>` : "<p>Todavía no llegó ningún aviso.</p>"}`);
}

function crearServidor(manejador) {
  if (process.env.TLS_CERT) {
    const opciones = { cert: fs.readFileSync(process.env.TLS_CERT), key: fs.readFileSync(process.env.TLS_KEY) };
    return https.createServer(opciones, manejador);
  }
  return http.createServer(manejador);
}

const servidor = crearServidor(async (req, res) => {
  const url = new URL(req.url, "http://club");
  const partes = url.pathname.split("/").filter(Boolean);
  try {
    if (req.method === "GET" && url.pathname === "/") {
      responder(res, 200, await paginaCartelera());
    } else if (req.method === "GET" && partes[0] === "funcion" && partes.length === 2) {
      responder(res, 200, await paginaUbicaciones(Number(partes[1]), url.searchParams.get("error")));
    } else if (req.method === "POST" && url.pathname === "/reservar") {
      redirigir(res, await reservar(await leerFormulario(req)));
    } else if (req.method === "GET" && partes[0] === "reserva" && partes.length === 2) {
      responder(res, 200, await paginaReserva(partes[1], url.searchParams.get("error")));
    } else if (req.method === "POST" && partes[0] === "reserva" && partes[2] === "pagar") {
      redirigir(res, await pagar(partes[1], await leerFormulario(req)));
    } else if (req.method === "POST" && partes[0] === "reserva" && partes[2] === "cancelar") {
      redirigir(res, await cancelar(partes[1]));
    } else if (req.method === "GET" && url.pathname === "/mis-entradas") {
      responder(res, 200, await paginaMisEntradas(url.searchParams.get("compra")));
    } else if (req.method === "POST" && url.pathname === "/webhooks/ticketstar") {
      await recibirAviso(req, res);
    } else if (req.method === "GET" && url.pathname === "/avisos") {
      responder(res, 200, paginaAvisos());
    } else if (req.method === "GET" && url.pathname === "/avisos.json") {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(JSON.stringify(avisos));
    } else if (req.method === "GET" && url.pathname === "/salud") {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ sitio: "club-atletico", estado: "ok" }));
    } else {
      responder(res, 404, pagina("No encontrado", "<p>Esa página no existe.</p>"));
    }
  } catch (error) {
    const estado = error.estado === 404 ? 404 : 502;
    responder(res, estado, pagina("Error", `<p class="error">No pudimos completar el pedido (${escapar(error.message)}).
      Probá de nuevo en un rato.</p><p><a href="/">Volver</a></p>`));
  }
});

servidor.listen(PUERTO, () => {
  console.log(`Sitio del Club Atlético escuchando en el puerto ${PUERTO}`);
  console.log(`Usa la API de TicketStar en ${TICKETSTAR_API} (forma B, solo API)`);
});
