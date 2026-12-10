// Lo que comparten las pruebas de carga (Entrega 6). Se corren con k6:
//   k6 run pruebas/carga/reservas.js
// En el entorno sin Docker el gateway está en el 8443: PUERTO=8443 k6 run ...
import http from "k6/http";

export const PUERTO = __ENV.PUERTO || "443";
const sufijo = PUERTO === "443" ? "" : `:${PUERTO}`;
export const TEATRO = `https://teatro-avenida.ticketstar.localhost${sufijo}`;
export const CLUB = `https://club-atletico.ticketstar.localhost${sufijo}`;
export const CLAVE_TEATRO = __ENV.CLAVE_TEATRO || "tsk_teatro_demo_9f2c4e1ab7d84c3e";
export const CLAVE_CLUB = __ENV.CLAVE_CLUB || "tsk_club_demo_51be07c3a9e24f6d";

// k6 no conoce nuestra CA de desarrollo, así que no verifica el certificado (la
// verificación de TLS la prueba pruebas/test_tls.py). Los nombres van a esta máquina.
export const opcionesBase = {
  insecureSkipTLSVerify: true,
  hosts: {
    "teatro-avenida.ticketstar.localhost": "127.0.0.1",
    "club-atletico.ticketstar.localhost": "127.0.0.1",
  },
};

export function api(metodo, url, clave, cuerpo, etiquetas = {}) {
  const params = {
    headers: { Authorization: `Bearer ${clave}`, "Content-Type": "application/json" },
    tags: etiquetas,
  };
  return http.request(metodo, url, cuerpo === undefined ? null : JSON.stringify(cuerpo), params);
}

export function funcionDe(base, clave, nombreEvento) {
  const eventos = api("GET", `${base}/v1/eventos`, clave).json("eventos");
  const evento = nombreEvento ? eventos.find((e) => e.nombre === nombreEvento) : eventos[0];
  return evento.funciones[0].id;
}

// El panel del admin (para prender o apagar la fila de espera antes y después de la prueba)
export function cambiarFila(funcionId, accion, tanda) {
  const jar = http.cookieJar();
  http.post(`${TEATRO}/panel/ingresar`, { usuario: "lucia", clave: "Admin-Teatro-2026" }, { redirects: 0, jar });
  http.post(`${TEATRO}/panel/funciones/${funcionId}/fila`, { accion, tanda: String(tanda || "") },
    { redirects: 0, jar });
}
