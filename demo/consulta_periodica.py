from __future__ import annotations

import logging
import threading
import time

log = logging.getLogger(__name__)
NO_RESPONDE = "No se pudo consultar el gestor documental. Se reintenta en unos minutos."
TARDA = "El gestor documental está tardando en responder."
LIMITE_S = 60


class ConsultaPeriodica:

    nombre = "consulta"

    def __init__(self, cada_s: float, limite_s: float = LIMITE_S) -> None:
        self._cada, self._limite = cada_s, limite_s
        self._despertar = threading.Event()
        self._vueltas = threading.Lock()
        self._vuelta = 0
        self._avance: float | None = None
        self._hilo: threading.Thread | None = None
        self.error: str | None = None
        self.al_dia_en: float | None = None

    @property
    def cargando(self) -> bool:
        return self._avance is not None

    def iniciar(self) -> threading.Thread:
        self._hilo = threading.Thread(target=self._vigilar, name=self.nombre, daemon=True)
        self._hilo.start()
        return self._hilo

    def _vigilar(self) -> None:
        while True:
            self.refrescar()
            self._despertar.wait(self._cada)
            self._despertar.clear()

    def refrescar(self) -> None:
        with self._vueltas:
            self._vuelta += 1
            vuelta, self._avance = self._vuelta, time.monotonic()
        try:
            resultado = self._consultar(lambda: self._avanzo(vuelta))
            if vuelta == self._vuelta:
                self._aplicar(resultado)
                self.error, self.al_dia_en = None, time.time()
        except Exception as error:  # noqa: BLE001 - la pestaña sigue con lo último que trajo
            log.warning("%s no disponible error=%s", self.nombre, type(error).__name__)
            if vuelta == self._vuelta:
                self.error = NO_RESPONDE
        finally:
            with self._vueltas:
                if vuelta == self._vuelta:
                    self._avance = None

    def _avanzo(self, vuelta: int) -> None:
        if vuelta == self._vuelta:
            self._avance = time.monotonic()

    def _tarda(self) -> bool:
        avance = self._avance
        return avance is not None and time.monotonic() - avance > self._limite

    def reintentar(self) -> None:
        ocupado = self.cargando
        if ocupado and not self._tarda():
            return
        with self._vueltas:
            self.error, self._avance = None, time.monotonic()
        if not ocupado and self._hilo is not None and self._hilo.is_alive():
            self._despertar.set()
        else:
            threading.Thread(target=self.refrescar, name=f"{self.nombre}-reintento", daemon=True).start()

    def _estado(self) -> dict:
        tarda = self._tarda()
        return {"activa": True, "cargando": self.cargando and not tarda, "error": self.error or (TARDA if tarda else None),
                "al_dia": self.al_dia_en is not None}

    def _consultar(self, avanzo):
        raise NotImplementedError

    def _aplicar(self, resultado) -> None:
        raise NotImplementedError
