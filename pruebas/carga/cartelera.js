// Mucha gente mirando la cartelera a la vez (Entrega 6). El gateway la guarda 10 segundos
// por cliente: casi ningún pedido llega a eventos. La cabecera X-Cache dice si salió de la
// caché (HIT) o si fue a eventos (MISS).
//
//   PUERTO=8443 k6 run -e RITMO=300 pruebas/carga/cartelera.js
import { check } from "k6";
import { Counter } from "k6/metrics";
import { CLAVE_CLUB, CLAVE_TEATRO, CLUB, TEATRO, api, opcionesBase } from "./comun.js";

const RITMO = Number(__ENV.RITMO || 300);

export const options = {
  ...opcionesBase,
  scenarios: {
    cartelera: {
      executor: "constant-arrival-rate", rate: RITMO, timeUnit: "1s", duration: __ENV.DURACION || "30s",
      preAllocatedVUs: 50, maxVUs: 400,
    },
  },
  thresholds: {
    http_req_duration: ["p(95)<500"],
    http_req_failed: ["rate<0.01"],
    // Estos no son umbrales de verdad: están para que el resumen muestre cuántos fueron HIT y MISS
    "cartelera_cache{estado:HIT}": ["count>=0"],
    "cartelera_cache{estado:MISS}": ["count>=0"],
    "cartelera_cache{estado:UPDATING}": ["count>=0"],
    "cartelera_cache{estado:STALE}": ["count>=0"],
  },
};

const cache = new Counter("cartelera_cache");

export default function () {
  const [base, clave] = Math.random() < 0.5 ? [TEATRO, CLAVE_TEATRO] : [CLUB, CLAVE_CLUB];
  const r = api("GET", `${base}/v1/eventos`, clave);
  check(r, { "trae la cartelera": (x) => x.status === 200 });
  cache.add(1, { estado: r.headers["X-Cache"] || "?" });
}
