"""Interruptores de lo que gasta IA o sale del sistema. Arrancan apagados y se consultan en el momento de cada acción."""
from __future__ import annotations

import json
import threading
from datetime import UTC, datetime
from pathlib import Path

AUTOMATICO, RADICAR, MOVER = "automatico", "radicar", "mover"
NOMBRES = {AUTOMATICO: "Proceso automático", RADICAR: "Radicar", MOVER: "Mover correos"}


class LlaveApagada(RuntimeError):
    pass


class LlaveNoDisponible(RuntimeError):
    pass


class Llaves:
    """Solo en memoria: al reiniciar vuelven a estar apagadas. `impedimentos` dice por qué una no se puede encender."""

    def __init__(self, bitacora: Path | None = None) -> None:
        self._activas = dict.fromkeys(NOMBRES, False)
        self._bitacora = bitacora
        self._candado = threading.Lock()
        self.impedimentos: dict[str, str] = {}

    def activa(self, nombre: str) -> bool:
        return self._activas[nombre]

    def poner(self, nombre: str, activa: bool) -> None:
        with self._candado:
            if activa and (motivo := self.impedimentos.get(nombre)):
                raise LlaveNoDisponible(motivo)
            if self._activas[nombre] == activa:
                return
            self._activas[nombre] = activa
            if self._bitacora:
                self._bitacora.parent.mkdir(parents=True, exist_ok=True)
                with self._bitacora.open("a", encoding="utf-8") as f:
                    f.write(json.dumps({"momento": datetime.now(UTC).isoformat(timespec="seconds"), "llave": nombre,
                                        "activa": activa}) + "\n")

    def exigir(self, nombre: str) -> None:
        if not self._activas[nombre]:
            raise LlaveApagada(f"«{NOMBRES[nombre]}» está apagado.")

    def estado(self) -> dict[str, dict]:
        return {n: {"nombre": t, "activa": self._activas[n], "impedimento": self.impedimentos.get(n)}
                for n, t in NOMBRES.items()}
