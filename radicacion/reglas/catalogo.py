from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from radicacion.campos.esquema import DefCampo, Esquema, cargar_esquema
from radicacion.dominio.modelos import TipoGestion


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class DefSubtipo(_Base):
    nombre: str
    codigo_sgdea: int | None = None
    palabras_guia: list[str] = Field(default_factory=list)
    descripcion: str = ""
    por_regla: bool = False   # lo asigna una regla del sistema, no la IA: no se ofrece en la clasificación


class DefTipo(_Base):
    nombre: str
    descripcion: str
    palabras_guia: list[str]
    subtipos: dict[str, DefSubtipo] = Field(default_factory=dict)


class Catalogo(_Base):
    version: int
    tipos: dict[TipoGestion, DefTipo]
    esquema: Esquema
    # Fuera de `tipos` a propósito: la extracción no lo ve; solo la clasificación lo ofrece.
    no_corresponde: DefTipo | None = None

    @model_validator(mode="after")
    def _coherente(self) -> "Catalogo":
        if TipoGestion.NO_DETERMINADO in self.tipos:
            raise ValueError("no_determinado no se define en el catálogo")
        if TipoGestion.NO_CORRESPONDE in self.tipos:
            raise ValueError("no_corresponde va en su propia sección del catálogo, no en tipos")
        for nombre, campo in self.esquema.campos.items():
            for tipo in [*campo.obligatorio, *(campo.aplica or [])]:
                if tipo not in self.tipos:
                    raise ValueError(f"el campo {nombre} usa un tipo de gestión fuera del catálogo: {tipo.value}")
        return self

    @property
    def campos(self) -> dict[str, DefCampo]:
        return self.esquema.campos

    def campo_canonico(self, nombre: str) -> str | None:
        return self.esquema.canonico(nombre)

    def campo_por_presencia(self, nombre: str) -> str | None:
        """Campo sí/no que se activa con la sola presencia de un dato de P1 (p. ej. firmeza_ejecutoria)."""
        return self.esquema.por_presencia(nombre)

    def tipo(self, tipo: TipoGestion) -> DefTipo | None:
        if tipo == TipoGestion.NO_CORRESPONDE:
            return self.no_corresponde
        return self.tipos.get(tipo)

    def subtipo_valido(self, tipo: TipoGestion, subtipo: str | None) -> bool:
        definicion = self.tipo(tipo)
        return subtipo is None or (definicion is not None and subtipo in definicion.subtipos)

    def requeridos(self, tipo: TipoGestion) -> list[str]:
        return self.esquema.obligatorios(tipo)

    def palabras(self, tipo: TipoGestion, subtipo: str | None = None) -> list[str]:
        definicion = self.tipos.get(tipo)
        if not definicion:
            return []
        if subtipo and subtipo in definicion.subtipos:
            return [*definicion.palabras_guia, *definicion.subtipos[subtipo].palabras_guia]
        return list(definicion.palabras_guia)


def cargar_catalogo(dir_catalogos: Path, esquema: Esquema | None = None) -> Catalogo:
    """Lee y valida tipos_gestion.yaml con el esquema de campos. Un catálogo mal formado falla al arrancar."""
    with open(Path(dir_catalogos) / "tipos_gestion.yaml", encoding="utf-8") as f:
        datos = yaml.safe_load(f)
    return Catalogo.model_validate({**datos, "esquema": esquema or cargar_esquema()})
