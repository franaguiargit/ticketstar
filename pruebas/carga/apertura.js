// Se abre la venta de una función muy pedida, con la fila de espera prendida (Entrega 6).
// Llegan USUARIOS personas casi juntas. Cada una saca turno, pregunta cada segundo cómo
// viene y, cuando le toca, reserva una butaca libre (y la suelta, para poder repetir la
// prueba). Lo que se mira: que nadie reserva sin turno, cuánto esperan y que a órdenes
// le llegan las reservas de a tandas y no todas juntas.
//
//   PUERTO=8443 k6 run -e USUARIOS=200 -e TANDA=20 pruebas/carga/apertura.js
import { check, sleep } from "k6";
import { Counter, Trend } from "k6/metrics";
import { CLAVE_TEATRO, TEATRO, api, cambiarFila, funcionDe, opcionesBase } from "./comun.js";

const USUARIOS = Number(__ENV.USUARIOS || 200);
const TANDA = Number(__ENV.TANDA || 20);

export const options = {
  ...opcionesBase,
  scenarios: {
    apertura: { executor: "per-vu-iterations", vus: USUARIOS, iterations: 1, maxDuration: "5m" },
  },
  thresholds: {
    checks: ["rate>0.99"],
  },
};

const espera = new Trend("espera_en_la_fila", true);
const reservaron = new Counter("reservaron");
const ocupadas = new Counter("butaca_ocupada");
const sinTurno = new Counter("reservas_sin_turno_aceptadas");

export function setup() {
  const funcion = funcionDe(TEATRO, CLAVE_TEATRO, "Concierto de fin de año");
  cambiarFila(funcion, "prender", TANDA);
  return { funcion };
}

export default function ({ funcion }) {
  sleep(Math.random() * 2);  // llegan casi juntos, en los primeros 2 segundos
  const sesion = api("POST", `${TEATRO}/v1/sesiones`, CLAVE_TEATRO, { usuario_externo: `fan-${__VU}` });
  if (!check(sesion, { "abre la sesión": (r) => r.status === 201 })) return;
  const id = sesion.json("id");

  // Intentar reservar sin turno: tiene que dar 409
  const apurado = api("POST", `${TEATRO}/v1/reservas`, CLAVE_TEATRO,
    { sesion_id: id, funcion_id: funcion, butacas: ["Platea-A-1"] });
  if (apurado.status === 201) sinTurno.add(1);

  const inicio = Date.now();
  let turno = api("POST", `${TEATRO}/v1/sesiones/${id}/turno`, CLAVE_TEATRO, { funcion_id: funcion });
  while (turno.status === 200 && turno.json("estado") === "esperando") {
    sleep(1);
    turno = api("GET", `${TEATRO}/v1/sesiones/${id}/turno?funcion_id=${funcion}`, CLAVE_TEATRO);
  }
  if (!check(turno, { "le toca entrar": (r) => r.status === 200 && r.json("estado") === "adentro" })) return;
  espera.add(Date.now() - inicio);

  for (let intento = 0; intento < 3; intento++) {
    const mapa = api("GET", `${TEATRO}/v1/funciones/${funcion}/butacas`, CLAVE_TEATRO);
    const libres = mapa.json("butacas").filter((b) => b.estado === "libre");
    const butaca = libres[Math.floor(Math.random() * libres.length)].codigo;
    const reserva = api("POST", `${TEATRO}/v1/reservas`, CLAVE_TEATRO,
      { sesion_id: id, funcion_id: funcion, butacas: [butaca] }, { paso: "reservar" });
    if (reserva.status === 201) {
      reservaron.add(1);
      api("DELETE", `${TEATRO}/v1/reservas/${reserva.json("id")}`, CLAVE_TEATRO);
      return;
    }
    ocupadas.add(1);
  }
}

export function teardown({ funcion }) {
  cambiarFila(funcion, "apagar");
}
