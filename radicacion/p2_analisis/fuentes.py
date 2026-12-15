"""Fuente institucional: datos maestros de personas."""
from __future__ import annotations

from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field


class _Base(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class Contacto(_Base):
    correo: str | None = None
    telefono: str | None = None
    direccion: str | None = None
    pais: str | None = None
    departamento: str | None = None
    municipio: str | None = None


class PersonaInstitucional(Contacto):
    documento: str
    tipo_documento: str | None = None       # como viene de la fuente (puede estar mal codificado)
    nombre: str | None = None
    genero: str | None = None
    catalogo_genero: str | None = None      # codificación del género en la fuente (valores.yaml → genero_por_fuente)
    fecha_nacimiento: str | None = None


class SiniestroInstitucional(_Base):
    numero: str
    documento_afectado: str
    tipo_evento: str | None = None          # "accidente" | "enfermedad"
    tipos_evento: tuple[str, ...] = ()
    estado: str | None = None


class EmpresaInstitucional(Contacto):
    nit: str
    razon_social: str | None = None
    proveedor: str | None = None            # GESTAR | BELISARIO (si la fuente lo trae)
    otros: dict[str, str] = Field(default_factory=dict)
    correos_registrados: tuple[str, ...] = ()
    uso_correos: tuple[tuple[str, int], ...] = ()


@runtime_checkable
class FuenteInstitucional(Protocol):
    """Consulta por número de documento o NIT."""
    def personas(self, documento: str, tipo: str | None = None) -> list[PersonaInstitucional]: ...
    def siniestros(self, documento: str, tipo: str | None = None) -> list[SiniestroInstitucional]: ...
    def empresa(self, nit: str) -> EmpresaInstitucional | None: ...
