from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from radicacion.campos.validadores import VALIDADORES
from radicacion.dominio.modelos import TipoGestion
from radicacion.texto import plegar

RUTA_ESQUEMA = Path(__file__).parent / "esquemas" / "campos.yaml"

FORMULARIO = "formulario"
CANAL = "canal"
INSTITUCIONAL = "institucional"
DOCUMENTO = "documento"
CLASIFICACION = "clasificacion"
DERIVADO = "derivado"
REGISTRO_PUBLICO = "registro_publico"
PRELLENADO = "prellenado"                # formulario de reclasificación que llenó PQRD: evidencia por confirmar
FUENTES = (FORMULARIO, CANAL, INSTITUCIONAL, DOCUMENTO, CLASIFICACION, DERIVADO, REGISTRO_PUBLICO)
_BAJO_PRELLENADO = frozenset({DOCUMENTO, CLASIFICACION, DERIVADO})
GRUPOS = ("remitente", "afectado", "solicitud")
TIPOS = ("texto", "codigo", "fecha", "booleano")


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class DefCampo(_Base):
    sgdea: str | None = None
    grupo: str
    tipo: str = "texto"
    validador: str
    fuentes: list[str]
    obligatorio: list[TipoGestion] = Field(default_factory=list)
    aplica: list[TipoGestion] | None = None
    descripcion: str
    consulta: str | None = None
    alias: list[str] = Field(default_factory=list)
    alias_presencia: list[str] = Field(default_factory=list)
    formulario: list[str] = Field(default_factory=list)
    contexto: dict[str, str] = Field(default_factory=dict)
    cita_debe_contener: list[str] = Field(default_factory=list)
    cita_contiene_valor: bool = True
    longitud_sgdea: int | None = None
    excluye_nit: list[TipoGestion] = Field(default_factory=list)

    @model_validator(mode="after")
    def _coherente(self) -> "DefCampo":
        if self.grupo not in GRUPOS or self.tipo not in TIPOS:
            raise ValueError(f"grupo o tipo desconocido: {self.grupo}, {self.tipo}")
        if self.validador not in VALIDADORES:
            raise ValueError(f"validador desconocido: {self.validador}")
        if not self.fuentes or any(f not in FUENTES for f in self.fuentes) or len(set(self.fuentes)) != len(self.fuentes):
            raise ValueError(f"fuentes inválidas: {self.fuentes}")
        if DOCUMENTO in self.fuentes and not self.consulta:
            raise ValueError("un campo que se toma del documento necesita una consulta de recuperación")
        if self.aplica is not None and any(t not in self.aplica for t in self.obligatorio):
            raise ValueError("un campo obligatorio debe aplicar a ese tipo de gestión")
        return self

    def aplica_a(self, tipo: TipoGestion) -> bool:
        return self.aplica is None or tipo in self.aplica

    def prioridad(self, fuente: str) -> float:
        if fuente == PRELLENADO:
            # Lo digitó PQRD sobre los mismos documentos: medido, el radicado final lo conservó frente a la lectura.
            return next((i for i, f in enumerate(self.fuentes) if f in _BAJO_PRELLENADO), len(self.fuentes)) - 0.5
        return self.fuentes.index(fuente) if fuente in self.fuentes else len(self.fuentes)


class Esquema(_Base):
    version: int
    campos: dict[str, DefCampo]

    @model_validator(mode="after")
    def _referencias(self) -> "Esquema":
        for nombre, d in self.campos.items():
            for campo in d.contexto.values():
                if campo not in self.campos:
                    raise ValueError(f"{nombre}: contexto con campo inexistente {campo}")
        claves = [_clave(k) for d in self.campos.values() for k in d.formulario]
        if len(claves) != len(set(claves)):
            raise ValueError("una clave de formulario no puede pertenecer a dos campos")
        return self

    def obligatorios(self, tipo: TipoGestion) -> list[str]:
        return [n for n, d in self.campos.items() if tipo in d.obligatorio]

    def del_documento(self, tipo: TipoGestion | None = None) -> list[str]:
        """Campos que se extraen del documento con cita (los únicos que se piden a la IA)."""
        return [n for n, d in self.campos.items() if DOCUMENTO in d.fuentes and (tipo is None or d.aplica_a(tipo))]

    def canonico(self, nombre: str) -> str | None:
        clave = nombre.strip().lower()
        if clave in self.campos:
            return clave
        return next((c for c, d in self.campos.items() if clave in d.alias), None)

    def por_presencia(self, nombre: str) -> str | None:
        clave = nombre.strip().lower()
        return next((c for c, d in self.campos.items() if clave in d.alias_presencia), None)

    def por_formulario(self, clave: str) -> str | None:
        buscada = _clave(clave)
        return next((c for c, d in self.campos.items() if buscada in {_clave(k) for k in d.formulario}), None)


def _clave(texto: str) -> str:
    return "_".join(plegar(texto).replace("-", " ").split())


@lru_cache(maxsize=2)
def cargar_esquema(ruta: Path = RUTA_ESQUEMA) -> Esquema:
    """Un esquema mal formado falla al arrancar."""
    return Esquema.model_validate(yaml.safe_load(Path(ruta).read_text(encoding="utf-8")))
