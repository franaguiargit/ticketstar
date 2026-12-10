"""El estado de la base para /salud, sin trabarse (Entrega 6).

Consul consulta /salud cada 5 segundos y espera 2. Hasta la E5 /salud consultaba la base
en el momento, y con eso encontramos una falla en cascada en la prueba de carga (k6): si
una instancia está sobrecargada, todos sus hilos están ocupados con pedidos lentos y el
/salud se queda esperando en la misma cola. Consul la saca aunque esté viva, todo el
tráfico va a la otra, que también se satura, y al final no queda ninguna.

Una instancia lenta no es una instancia muerta. Por eso /salud es async (lo atiende el
event loop, no la cola de hilos) y la base la revisa este hilo cada 2 segundos.
"""
import threading
import time

import psycopg


class EstadoBase:
    def __init__(self):
        self.estado = "ok"

    def arrancar(self, conectar):
        threading.Thread(target=self._revisar, args=(conectar,), daemon=True).start()

    def _revisar(self, conectar):
        while True:
            try:
                with conectar() as conn:
                    conn.execute("SELECT 1")
                self.estado = "ok"
            except psycopg.Error:
                self.estado = "sin conexion"
            time.sleep(2)
