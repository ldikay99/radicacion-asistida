from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from radicacion.dominio.modelos import Caso, EstadoCampo
from radicacion.p2_analisis import correcciones
from radicacion.p2_analisis.correcciones import editables
from radicacion.pantalla.edicion import opciones, texto_motivo

__all__ = ["Ediciones", "ValorNoValido", "aplicar", "editables", "opciones", "validar"]


class Ediciones:
    """Correcciones de la persona por caso. Se guardan en disco y prevalecen sobre lo sugerido al radicar."""

    def __init__(self, archivo: Path) -> None:
        self._archivo = archivo
        self._candado = threading.Lock()
        try:
            self._datos: dict[str, dict[str, str]] = json.loads(archivo.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self._datos = {}

    def de(self, caso_id: str) -> dict[str, str]:
        return dict(self._datos.get(caso_id) or {})

    def poner(self, caso_id: str, campo: str, valor: str | None) -> None:
        with self._candado:
            propias = dict(self._datos.get(caso_id) or {})
            if valor is None:
                propias.pop(campo, None)
            else:
                propias[campo] = valor
            nuevos = {**self._datos, caso_id: propias}
            temporal = self._archivo.with_suffix(".tmp")
            self._archivo.parent.mkdir(parents=True, exist_ok=True)
            with temporal.open("w", encoding="utf-8") as f:
                json.dump(nuevos, f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            temporal.replace(self._archivo)
            self._datos = nuevos


class ValorNoValido(ValueError):
    pass


def validar(campo: str, valor: str, actuales: dict[str, str | None]) -> tuple[str, str | None]:
    """Valor normalizado y un aviso si queda para revisar. ValorNoValido si no se puede usar."""
    try:
        normalizado, motivo = correcciones.validar_uno(campo, valor, actuales)
    except correcciones.CorreccionNoValida as error:
        raise ValorNoValido(texto_motivo(error.motivo)) from None
    return normalizado, texto_motivo(motivo) if motivo else None


def aplicar(caso: Caso, propias: dict[str, str]) -> list[str]:
    """Pone en el caso lo que la persona corrigió. Devuelve los campos cambiados."""
    if not propias or caso.validacion is None:
        return []
    por_campo = {c.campo: c for c in caso.validacion.campos}
    cambiados = []
    for campo, valor in propias.items():
        estado = por_campo.get(campo)
        if estado is None:
            estado = EstadoCampo(campo=campo)
            caso.validacion.campos.append(estado)
        if estado.valor == (valor or None):
            continue
        estado.valor, estado.fuente, estado.metodo = valor or None, "persona", "persona"
        estado.confianza, estado.evidencia, estado.advertencias, estado.opciones = 1.0, None, [], []
        cambiados.append(campo)
    return cambiados
