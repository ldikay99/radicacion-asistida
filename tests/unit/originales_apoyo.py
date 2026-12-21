from __future__ import annotations

import hashlib
from pathlib import Path

from radicacion.adaptadores.originales import OriginalesEfimeros
from radicacion.dominio.modelos import Canal, ProcedenciaAnexo, Solicitud
from radicacion.p1_recepcion.registro import crear_solicitud


class CanalPrueba:
    def __init__(self) -> None:
        self.mensajes: dict[str, list[tuple[str, bytes]]] = {}
        self.pedidos: list[str] = []

    def releer_mensaje(self, id_externo: str) -> tuple[Solicitud, dict[str, bytes]] | None:
        self.pedidos.append(id_externo)
        partes = self.mensajes.get(id_externo)
        if partes is None:
            return None
        return crear_solicitud(Canal.CORREO, anexos=[(n, c, None) for n, c in partes], id_externo=id_externo)


class OriginalesPrueba(OriginalesEfimeros):
    def __init__(self, dir_temporal: Path | str | None = None) -> None:
        self.canal = CanalPrueba()
        super().__init__([("", self.canal)], dir_temporal)

    def guardar(self, solicitud_id: str, nombre: str, contenido: bytes) -> dict:
        id_externo = f"prueba:{solicitud_id}"
        partes = self.canal.mensajes.setdefault(id_externo, [])
        partes.append((nombre, contenido))
        return {"procedencia": ProcedenciaAnexo(id_externo=id_externo, posicion=len(partes) - 1),
                "sha256": hashlib.sha256(contenido).hexdigest()}
