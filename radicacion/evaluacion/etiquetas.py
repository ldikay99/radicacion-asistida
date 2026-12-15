"""Corpus etiquetado para la evaluación de calidad."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from radicacion.dominio.modelos import TipoGestion

ARCHIVO_ETIQUETAS = "etiquetas.json"
CARPETA_SOLICITUDES = "solicitudes"
DESTINO_AUTOMATICA = "automatica"
DESTINO_FORMULARIO = "formulario"
_DESTINOS = frozenset({DESTINO_AUTOMATICA, DESTINO_FORMULARIO})


@dataclass(frozen=True)
class Etiqueta:
    """Verdad esperada de una solicitud."""
    archivo: str
    tipo_gestion: str | None = None
    subtipo: str | None = None
    destino: str | None = None
    campos: dict[str, str | None] = field(default_factory=dict)
    dificultad: tuple[str, ...] = ()

    @classmethod
    def desde_dict(cls, datos: dict) -> Etiqueta:
        archivo = datos.get("archivo")
        if not isinstance(archivo, str) or not archivo or Path(archivo).name != archivo:
            raise ValueError("cada etiqueta exige 'archivo' con el nombre del archivo de la solicitud")
        tipo = datos.get("tipo_gestion")
        if tipo is not None and tipo not in {t.value for t in TipoGestion}:
            raise ValueError(f"{archivo}: tipo_gestion desconocido")
        destino = datos.get("destino")
        if destino is not None and destino not in _DESTINOS:
            raise ValueError(f"{archivo}: destino debe ser 'automatica' o 'formulario'")
        campos = datos.get("campos") or {}
        if not isinstance(campos, dict) or not all(v is None or isinstance(v, str) for v in campos.values()):
            raise ValueError(f"{archivo}: 'campos' debe ser un objeto de textos o null")
        return cls(archivo=archivo, tipo_gestion=tipo, subtipo=datos.get("subtipo"), destino=destino,
                   campos=dict(campos), dificultad=tuple(datos.get("dificultad") or ()))

    def a_dict(self) -> dict:
        return {"archivo": self.archivo, "tipo_gestion": self.tipo_gestion, "subtipo": self.subtipo,
                "destino": self.destino, "campos": dict(self.campos), "dificultad": list(self.dificultad)}


def cargar_etiquetas(corpus: Path) -> dict[str, Etiqueta]:
    """Etiquetas por archivo. Falla si un archivo etiquetado no existe en `solicitudes/` o está repetido."""
    datos = json.loads((corpus / ARCHIVO_ETIQUETAS).read_text(encoding="utf-8"))
    etiquetas: dict[str, Etiqueta] = {}
    for crudo in datos.get("solicitudes", []):
        etiqueta = Etiqueta.desde_dict(crudo)
        if etiqueta.archivo in etiquetas:
            raise ValueError(f"{etiqueta.archivo}: etiqueta repetida")
        if not (corpus / CARPETA_SOLICITUDES / etiqueta.archivo).is_file():
            raise ValueError(f"{etiqueta.archivo}: no existe en {CARPETA_SOLICITUDES}/")
        etiquetas[etiqueta.archivo] = etiqueta
    return etiquetas


def guardar_etiquetas(corpus: Path, etiquetas: list[Etiqueta]) -> Path:
    ruta = corpus / ARCHIVO_ETIQUETAS
    ruta.write_text(json.dumps({"version": 1, "solicitudes": [e.a_dict() for e in etiquetas]}, ensure_ascii=False,
                               indent=2) + "\n", encoding="utf-8")
    return ruta


def id_externo(archivo: Path) -> str:
    """Identificador con que la fuente local registra el archivo (el de la solicitud JSON o el nombre)."""
    if archivo.suffix.lower() == ".json":
        valor = json.loads(archivo.read_text(encoding="utf-8")).get("id_externo")
        if valor:
            return str(valor)
    return f"archivo:{archivo.name}"
