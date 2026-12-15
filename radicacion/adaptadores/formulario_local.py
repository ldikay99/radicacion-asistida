"""Formulario del radicador en local: bandeja de archivos JSON."""
from __future__ import annotations

import json
import re
from pathlib import Path

from radicacion.dominio.modelos import Caso, Solicitud

_ID_SEGURO = re.compile(r"^[A-Za-z0-9_-]{1,80}$")


class FormularioLocal:
    """Implementa `FormularioValidacion` sobre disco."""

    configurado = True

    def __init__(self, dir: Path) -> None:
        self.bandeja = Path(dir) / "bandeja"
        self.bandeja.mkdir(parents=True, exist_ok=True)

    def enviar(self, caso: Caso, solicitud: Solicitud, resumen: dict) -> None:
        ruta = self._ruta(caso.solicitud_id)
        contenido = {"estado": caso.estado.value, "resumen": resumen}
        temporal = ruta.with_suffix(".tmp")
        temporal.write_text(json.dumps(contenido, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        temporal.replace(ruta)

    def resumen(self, solicitud_id: str) -> dict | None:
        """Lectura del resumen enviado (CLI, simulación de SGDEA y pruebas)."""
        ruta = self._ruta(solicitud_id)
        return json.loads(ruta.read_text(encoding="utf-8")) if ruta.exists() else None

    def _ruta(self, solicitud_id: str) -> Path:
        if not _ID_SEGURO.match(solicitud_id):
            raise ValueError("identificador de solicitud no válido")
        return self.bandeja / f"{solicitud_id}.json"
