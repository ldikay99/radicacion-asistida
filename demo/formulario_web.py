from __future__ import annotations

import logging
import threading
import time
from dataclasses import asdict
from datetime import datetime, timedelta, timezone

from radicacion.adaptadores.fuente_formulario_web import VENTANA_DUPLICADO, RadicadoWeb

log = logging.getLogger(__name__)
CADA_S = 300
DIAS = 3


class FormularioWeb:

    def __init__(self, motor, fuente, *, dias: int = DIAS, usuario_web: int | None = None, cada_s: float = CADA_S,
                 reloj=lambda: datetime.now(timezone.utc)) -> None:
        self._motor, self._fuente = motor, fuente
        self._dias, self._usuario, self._cada, self._reloj = dias, usuario_web, cada_s, reloj
        self._candado = threading.Lock()
        self._radicados: list[RadicadoWeb] = []
        self.error: str | None = None
        self.cargando = False
        self.al_dia_en: float | None = None

    def iniciar(self) -> threading.Thread:
        hilo = threading.Thread(target=self._vigilar, name="formulario-web", daemon=True)
        hilo.start()
        return hilo

    def _vigilar(self) -> None:
        while True:
            self.refrescar()
            time.sleep(self._cada)

    def refrescar(self) -> None:
        self.cargando = True
        try:
            hasta = self._reloj()
            radicados = self._fuente.recientes(hasta - timedelta(days=self._dias), hasta, self._usuario)
            with self._candado:
                self._radicados = radicados
            self.error, self.al_dia_en = None, time.time()
        except Exception as error:  # noqa: BLE001 - la pestaña sigue con lo último que trajo
            log.warning("formulario web no disponible error=%s", type(error).__name__)
            self.error = "No se pudo consultar el gestor documental. Se reintenta en unos minutos."
        finally:
            self.cargando = False

    def _correos(self, r: RadicadoWeb) -> list[dict]:
        # Los correos del buzón aún no tienen documento del afectado: se cruzan por la dirección de quien escribe.
        direcciones = {c for c in (r.correo_remitente, r.correo_afectado) if c}
        if not direcciones or r.fecha is None:
            return []
        salida = []
        for caso_id, escrito in list(self._motor.escritos().items()):
            o = escrito.original
            if (o.remitente or "").lower() in direcciones and abs(escrito.llegada - r.fecha) <= VENTANA_DUPLICADO:
                salida.append({"caso": caso_id, "asunto": o.asunto, "fecha": escrito.llegada.isoformat(),
                               "horas": round(abs((escrito.llegada - r.fecha).total_seconds()) / 3600, 1)})
        return salida

    def lista(self) -> list[dict]:
        with self._candado:
            radicados = list(self._radicados)
        salida = []
        for r in radicados:
            datos = asdict(r)
            datos["fecha"] = r.fecha.isoformat() if r.fecha else None
            datos["fecha_dictamen"] = r.fecha_dictamen.isoformat() if r.fecha_dictamen else None
            datos["correos"] = self._correos(r)
            salida.append(datos)
        return salida

    def estado(self) -> dict:
        lista = self.lista()
        return {"activa": True, "cargando": self.cargando, "error": self.error, "al_dia": self.al_dia_en is not None,
                "dias": self._dias, "total": len(lista), "lista": lista}
