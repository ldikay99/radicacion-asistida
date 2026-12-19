from __future__ import annotations

import threading
from dataclasses import asdict
from datetime import datetime, timedelta, timezone

from demo.consulta_periodica import ConsultaPeriodica
from radicacion.adaptadores.fuente_formulario_web import VENTANA_DUPLICADO, RadicadoWeb

CADA_S = 300
DIAS = 3


class FormularioWeb(ConsultaPeriodica):

    nombre = "formulario-web"

    def __init__(self, motor, fuente, *, dias: int = DIAS, usuario_web: int | None = None, cada_s: float = CADA_S,
                 reloj=lambda: datetime.now(timezone.utc)) -> None:
        super().__init__(cada_s)
        self._motor, self._fuente = motor, fuente
        self._dias, self._usuario, self._reloj = dias, usuario_web, reloj
        self._candado = threading.Lock()
        self._radicados: list[RadicadoWeb] = []
        self._lista: tuple[tuple, list[dict]] | None = None

    def _consultar(self, avanzo) -> list[RadicadoWeb]:
        hasta = self._reloj()
        return self._fuente.recientes(hasta - timedelta(days=self._dias), hasta, self._usuario)

    def _aplicar(self, radicados: list[RadicadoWeb]) -> None:
        with self._candado:
            self._radicados = radicados

    def _correos(self, r: RadicadoWeb, escritos: dict) -> list[dict]:
        # Los correos del buzón aún no tienen documento del afectado: se cruzan por la dirección de quien escribe.
        direcciones = {c for c in (r.correo_remitente, r.correo_afectado) if c}
        if not direcciones or r.fecha is None:
            return []
        salida = []
        for caso_id, escrito in escritos.items():
            o = escrito.original
            if (o.remitente or "").lower() in direcciones and abs(escrito.llegada - r.fecha) <= VENTANA_DUPLICADO:
                salida.append({"caso": caso_id, "asunto": o.asunto, "fecha": escrito.llegada.isoformat(),
                               "horas": round(abs((escrito.llegada - r.fecha).total_seconds()) / 3600, 1)})
        return salida

    def lista(self) -> list[dict]:
        with self._candado:
            radicados = self._radicados
        escritos = self._motor.escritos()
        clave = (id(radicados), tuple(escritos))
        hecha = self._lista
        if hecha is not None and hecha[0] == clave:
            return hecha[1]
        salida = []
        for r in radicados:
            datos = asdict(r)
            datos["fecha"] = r.fecha.isoformat() if r.fecha else None
            datos["fecha_dictamen"] = r.fecha_dictamen.isoformat() if r.fecha_dictamen else None
            datos["correos"] = self._correos(r, escritos)
            salida.append(datos)
        self._lista = (clave, salida)
        return salida

    def estado(self) -> dict:
        lista = self.lista()
        return {**self._estado(), "dias": self._dias, "total": len(lista), "lista": lista}
