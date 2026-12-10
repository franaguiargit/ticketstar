// Checkout de TicketStar (forma A). Corre en el navegador de la persona y usa la
// misma API que usaría el sistema de un cliente, siempre por el gateway.

const datos = JSON.parse(document.getElementById("datos").textContent);
const $ = (id) => document.getElementById(id);

let funcionId = null;
let elegidas = new Set();
let botones = {};          // código de butaca -> su botón en el mapa
let precios = {};
let reserva = datos.reserva;
let reloj = null;
let refresco = null;
let esperaTurno = null;    // Entrega 6: el timer de la sala de espera

async function api(metodo, ruta, cuerpo) {
  try {
    // El token solo sirve para esta compra: con él no se puede abrir otra sesión ni ver otras compras
    const headers = { Authorization: "Bearer " + datos.token };
    if (cuerpo) headers["Content-Type"] = "application/json";
    const respuesta = await fetch(ruta, {
      method: metodo,
      headers,
      body: cuerpo ? JSON.stringify(cuerpo) : undefined,
    });
    const json = await respuesta.json().catch(() => ({}));
    return { estado: respuesta.status, datos: json };
  } catch {
    return { estado: 0, datos: { detail: "No hay conexión con TicketStar" } };
  }
}

const plata = (monto) => "$" + Number(monto).toLocaleString("es-AR");

// "2026-10-15T21:00:00" -> "15/10 a las 21:00"
function formatearFecha(iso) {
  const [fecha, hora] = iso.split("T");
  const [, mes, dia] = fecha.split("-");
  return `${dia}/${mes} a las ${hora.slice(0, 5)}`;
}

function avisar(texto) {
  $("aviso").textContent = texto || "";
  $("aviso").hidden = !texto;
}

function mostrar(paso) {
  clearInterval(refresco);
  clearInterval(reloj);
  clearTimeout(esperaTurno);
  for (const nombre of ["elegir", "pagar", "esperando", "listo"]) {
    $("paso-" + nombre).hidden = nombre !== paso;
  }
}

// ---------------------------------------------------------------- paso 1: elegir las butacas
async function elegirButacas() {
  mostrar("elegir");
  if (!datos.evento_id) {
    avisar("Esta compra no tiene un evento elegido. Volvé al sitio y elegí qué querés ver.");
    return;
  }
  if (!$("funcion").options.length) {
    const r = await api("GET", "/v1/eventos/" + datos.evento_id);
    if (r.estado !== 200) {
      avisar(`No pudimos cargar las funciones (${r.datos.detail}). Probá de nuevo en un rato.`);
      return;
    }
    $("evento").textContent = `${r.datos.nombre} · ${r.datos.lugar}`;
    for (const funcion of r.datos.funciones) {
      $("funcion").add(new Option(formatearFecha(funcion.fecha), funcion.id));
    }
  }
  await cambiarFuncion();
  // El mapa se vuelve a pedir cada unos segundos para ver lo que van reservando los demás
  refresco = setInterval(cargarMapa, 4000);
}

async function cambiarFuncion() {
  funcionId = Number($("funcion").value);
  elegidas.clear();
  botones = {};
  $("mapa").innerHTML = "";
  clearTimeout(esperaTurno);
  // Entrega 6: si la función tiene fila de espera, primero se saca turno y se espera
  const turno = await api("POST", `/v1/sesiones/${datos.sesion_id}/turno`, { funcion_id: funcionId });
  if (turno.estado === 200 && turno.datos.estado === "esperando") {
    mostrarFila(turno.datos);
    return;
  }
  salirDeLaFila();
  await cargarMapa();
}

// ---------------------------------------------------------------- la sala de espera (Entrega 6)
function mostrarFila(turno) {
  $("sala-de-espera").hidden = false;
  $("zona-butacas").hidden = true;
  const n = turno.adelante;
  $("fila-adelante").textContent = n === 0 ? "Sos el próximo en entrar."
    : `Hay ${n} ${n === 1 ? "persona" : "personas"} adelante tuyo.`;
  $("fila-espera").textContent = (turno.tanda === 1 ? "Entra 1 persona" : `Entran ${turno.tanda} personas`) + ` cada ${turno.cada_segundos} segundos, `
    + `así que calculamos unos ${turno.espera_estimada} segundos.`;
  esperaTurno = setTimeout(revisarTurno, 2000);
}

async function revisarTurno() {
  const funcion = funcionId;
  const r = await api("GET", `/v1/sesiones/${datos.sesion_id}/turno?funcion_id=${funcion}`);
  if (funcion !== funcionId) return;  // mientras tanto eligió otra función
  if (r.estado === 200 && r.datos.estado === "esperando") {
    mostrarFila(r.datos);
  } else if (r.estado === 404 || (r.estado === 200 && r.datos.estado === "vencido")) {
    await cambiarFuncion();  // vuelve a sacar turno
  } else if (r.estado !== 200) {
    $("fila-espera").textContent = "Se cortó la conexión con TicketStar. Seguís en la fila, reintentamos solos.";
    esperaTurno = setTimeout(revisarTurno, 4000);
  } else {
    salirDeLaFila();
    avisar("¡Es tu turno! Elegí tus butacas.");
    await cargarMapa();
  }
}

function salirDeLaFila() {
  $("sala-de-espera").hidden = true;
  $("zona-butacas").hidden = false;
}

async function cargarMapa() {
  if (!$("sala-de-espera").hidden) return;  // en la fila todavía no se ven las butacas
  const r = await api("GET", `/v1/funciones/${funcionId}/butacas`);
  if (r.estado !== 200) {
    avisar(`No pudimos cargar las butacas (${r.datos.detail}).`);
    return;
  }
  if (!r.datos.butacas.length) {
    $("mapa").textContent = "Esta función todavía no tiene venta por butacas.";
  }
  for (const butaca of r.datos.butacas) {
    if (!botones[butaca.codigo]) agregarAlMapa(butaca);
    if (elegidas.has(butaca.codigo) && butaca.estado !== "libre") {
      elegidas.delete(butaca.codigo);
      avisar(`La butaca ${butaca.codigo} se la acaban de llevar. Elegí otra.`);
    }
    const boton = botones[butaca.codigo];
    boton.className = "butaca " + (elegidas.has(butaca.codigo) ? "elegida" : butaca.estado);
    boton.disabled = butaca.estado !== "libre";
  }
  actualizarResumen();
}

function agregarAlMapa(butaca) {
  const mapa = $("mapa");
  let fila = document.getElementById(`fila-${butaca.sector}-${butaca.fila}`);
  if (!fila) {
    if (!document.getElementById("sector-" + butaca.sector)) {
      const titulo = document.createElement("h3");
      titulo.id = "sector-" + butaca.sector;
      titulo.textContent = `${butaca.sector} · ${plata(butaca.precio)}`;
      mapa.append(titulo);
    }
    fila = document.createElement("div");
    fila.id = `fila-${butaca.sector}-${butaca.fila}`;
    fila.className = "fila";
    const letra = document.createElement("span");
    letra.className = "letra";
    letra.textContent = butaca.fila;
    fila.append(letra);
    mapa.append(fila);
  }
  const boton = document.createElement("button");
  boton.type = "button";
  boton.textContent = butaca.numero;
  boton.title = butaca.codigo;
  boton.dataset.codigo = butaca.codigo;
  boton.onclick = () => elegir(butaca.codigo);
  fila.append(boton);
  botones[butaca.codigo] = boton;
  precios[butaca.codigo] = butaca.precio;
}

function elegir(codigo) {
  avisar("");
  if (elegidas.has(codigo)) {
    elegidas.delete(codigo);
  } else if (elegidas.size >= datos.max_butacas) {
    avisar(`Podés elegir hasta ${datos.max_butacas} butacas por compra.`);
    return;
  } else {
    elegidas.add(codigo);
  }
  botones[codigo].className = "butaca " + (elegidas.has(codigo) ? "elegida" : "libre");
  actualizarResumen();
}

function actualizarResumen() {
  const lista = [...elegidas].sort();
  const total = lista.reduce((suma, codigo) => suma + precios[codigo], 0);
  $("resumen").textContent = lista.length
    ? `Elegiste ${lista.join(", ")}. Total: ${plata(total)}`
    : `Elegí hasta ${datos.max_butacas} butacas en el mapa.`;
  $("reservar").disabled = !lista.length;
}

$("funcion").onchange = () => { avisar(""); cambiarFuncion(); };

$("reservar").onclick = async () => {
  $("reservar").disabled = true;
  const r = await api("POST", "/v1/reservas", {
    sesion_id: datos.sesion_id,
    funcion_id: funcionId,
    butacas: [...elegidas],
  });
  if (r.estado === 201) {
    reserva = r.datos;
    avisar("");
    mostrarPago();
    return;
  }
  // Si se le pasó el turno de la fila sin reservar, vuelve a la fila
  if (r.estado === 409 && String(r.datos.detail).includes("fila de espera")) {
    avisar(r.datos.detail);
    await cambiarFuncion();
    return;
  }
  // Si otra persona llegó antes, la API contesta 409. Al volver a pedir el mapa, la
  // butaca que perdimos sale de la selección y se avisa cuál fue
  avisar("");
  await cargarMapa();
  if ($("aviso").hidden) avisar(r.datos.detail || "No pudimos hacer la reserva.");
};

// ---------------------------------------------------------------- paso 2: pagar
function mostrarPago() {
  mostrar("pagar");
  $("pago-evento").textContent = `${reserva.evento} · ${formatearFecha(reserva.fecha)}`;
  $("pago-butacas").textContent = reserva.butacas.join(", ");
  $("pago-total").textContent = plata(reserva.total);
  const vence = new Date(reserva.vence).getTime();
  const actualizarReloj = () => {
    const segundos = Math.max(0, Math.round((vence - Date.now()) / 1000));
    const minutos = String(Math.floor(segundos / 60)).padStart(2, "0");
    $("reloj").textContent = `${minutos}:${String(segundos % 60).padStart(2, "0")}`;
    if (segundos === 0) {
      reserva = null;
      elegirButacas().then(() => avisar("Se terminó el tiempo de la reserva. Elegí las butacas de nuevo."));
    }
  };
  actualizarReloj();
  reloj = setInterval(actualizarReloj, 1000);
}

// Pagar (Entrega 6): pedimos el pago al servicio de pagos, que arma el cobro en la
// pasarela con la cuenta del cliente, y mandamos a la persona a la página de la pasarela.
// Después la pasarela la trae de vuelta acá con ?pago=<id>.
$("pagar").onclick = async () => {
  $("pagar").disabled = true;
  const r = await api("POST", "/v1/pagos", { reserva_id: reserva.id });
  if (r.estado === 201) {
    location.href = r.datos.url_pago;
    return;
  }
  $("pagar").disabled = false;
  const detalle = r.datos.detail || "No pudimos iniciar el pago.";
  if (r.estado === 409) {
    reserva = null;
    await elegirButacas();
  }
  avisar(detalle);
};

// Volvimos de la pasarela: preguntamos cómo quedó el pago hasta saberlo
async function esperarPago(pagoId) {
  mostrar("esperando");
  history.replaceState(null, "", location.pathname);
  for (let intento = 0; intento < 60; intento++) {
    const r = await api("GET", `/v1/pagos/${pagoId}`);
    const estado = r.estado === 200 ? r.datos.estado : null;
    if (estado === "confirmado") {
      location.reload();   // la página ya viene con la compra y las entradas
      return;
    }
    if (estado === "rechazado" || (estado === "pendiente" && datos.estado_pasarela !== "aprobado" && intento >= 2)) {
      if (reserva) mostrarPago();
      else await elegirButacas();
      avisar(estado === "rechazado" ? "La pasarela rechazó el pago. Probá con otra tarjeta."
                                    : "No se completó el pago. Podés intentarlo de nuevo.");
      return;
    }
    if (estado === "reembolsado") {
      reserva = null;
      await elegirButacas();
      avisar(`${r.datos.detail || "No pudimos confirmar la compra."} Ya pedimos la devolución de ${plata(r.datos.monto)} a la pasarela.`);
      return;
    }
    await new Promise((listo) => setTimeout(listo, 1000));
  }
  $("esperando-texto").textContent = "La pasarela todavía no nos confirmó el pago. Cuando lo haga, " +
    "la compra se confirma sola y te llega el mail con las entradas.";
}

$("cancelar").onclick = async () => {
  await api("DELETE", `/v1/reservas/${reserva.id}`);
  reserva = null;
  avisar("");
  elegirButacas();
};

// ---------------------------------------------------------------- paso 3: compra confirmada
function mostrarListo(orden) {
  mostrar("listo");
  $("listo-codigo").textContent = orden.codigo;
  $("listo-evento").textContent = `${orden.evento} · ${formatearFecha(orden.fecha)}`;
  $("listo-butacas").textContent = orden.butacas.join(", ");
  $("listo-total").textContent = plata(orden.total);
  $("listo-mail").textContent = orden.email ? `Te mandamos las entradas a ${orden.email}.` : "";
  // El QR lo arma TicketStar (SVG); acá solo lo mostramos
  $("listo-entradas").innerHTML = "";
  for (const entrada of orden.entradas || []) {
    const caja = document.createElement("div");
    caja.className = "entrada";
    caja.dataset.codigo = entrada.codigo;
    caja.innerHTML = entrada.qr_svg;
    caja.append(entrada.butaca);
    $("listo-entradas").append(caja);
  }
}

const pagoEnCurso = new URLSearchParams(location.search).get("pago");
datos.estado_pasarela = new URLSearchParams(location.search).get("estado");
if (datos.orden) mostrarListo(datos.orden);
else if (pagoEnCurso) esperarPago(pagoEnCurso);
else if (reserva) mostrarPago();
else elegirButacas();
