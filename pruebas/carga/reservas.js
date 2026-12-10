// Muchas reservas a la vez, sin fila de espera: cuánto aguanta órdenes (Entrega 6).
// Cada iteración es lo que hace el sistema de un cliente: abre una sesión de compra,
// mira el mapa, reserva una butaca libre al azar y la suelta. Se corre con las dos
// instancias de órdenes y con una sola, para comparar (ver docs/entrega-6/carga.md).
//
//   PUERTO=8443 k6 run -e RITMO=40 pruebas/carga/reservas.js
import { check } from "k6";
import { Counter, Trend } from "k6/metrics";
import { CLAVE_TEATRO, TEATRO, api, funcionDe, opcionesBase } from "./comun.js";

const RITMO = Number(__ENV.RITMO || 40);           // compras por segundo
const DURACION = __ENV.DURACION || "30s";

export const options = {
  ...opcionesBase,
  scenarios: {
    reservas: {
      executor: "constant-arrival-rate",
      rate: RITMO,
      timeUnit: "1s",
      duration: DURACION,
      preAllocatedVUs: RITMO * 2,
      maxVUs: RITMO * 10,
    },
  },
  thresholds: {
    "http_req_duration{paso:reservar}": ["p(95)<2000"],
    "http_req_failed{paso:reservar}": ["rate<0.05"],
    // Para que el resumen muestre cuántas atendió cada instancia
    "reservas_por_instancia{instancia:ordenes-1}": ["count>=0"],
    "reservas_por_instancia{instancia:ordenes-2}": ["count>=0"],
  },
};

const ocupadas = new Counter("butaca_ocupada");      // 409: otro la reservó primero (es lo esperable)
const porInstancia = new Counter("reservas_por_instancia");
const tiempoReserva = new Trend("tiempo_reservar", true);

export function setup() {
  // Una función con la sala vacía (480 butacas): si no, se mide la pelea por las pocas que quedan
  return { funcion: funcionDe(TEATRO, CLAVE_TEATRO, __ENV.EVENTO || "La casa de Bernarda Alba") };
}

export default function ({ funcion }) {
  const usuario = `carga-${__VU}-${__ITER}`;
  const sesion = api("POST", `${TEATRO}/v1/sesiones`, CLAVE_TEATRO, { usuario_externo: usuario },
    { paso: "sesion" });
  if (!check(sesion, { "abre la sesión": (r) => r.status === 201 })) return;

  const mapa = api("GET", `${TEATRO}/v1/funciones/${funcion}/butacas`, CLAVE_TEATRO, undefined, { paso: "mapa" });
  if (!check(mapa, { "trae el mapa": (r) => r.status === 200 })) return;
  const libres = mapa.json("butacas").filter((b) => b.estado === "libre");
  if (!libres.length) return;
  const butaca = libres[Math.floor(Math.random() * libres.length)].codigo;

  const reserva = api("POST", `${TEATRO}/v1/reservas`, CLAVE_TEATRO,
    { sesion_id: sesion.json("id"), funcion_id: funcion, butacas: [butaca] }, { paso: "reservar" });
  tiempoReserva.add(reserva.timings.duration);
  porInstancia.add(1, { instancia: reserva.headers["X-Instancia"] || "?" });
  if (reserva.status === 409) {
    ocupadas.add(1);
    return;
  }
  if (check(reserva, { "reserva la butaca": (r) => r.status === 201 })) {
    api("DELETE", `${TEATRO}/v1/reservas/${reserva.json("id")}`, CLAVE_TEATRO, undefined, { paso: "soltar" });
  }
}
