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


RADICADOS_RECIENTES = 30


class UsoCorreo(_Base):
    correo: str
    recientes: int = 0                      # veces en los últimos RADICADOS_RECIENTES radicados de la entidad
    total: int = 0
    ultima: str | None = None               # AAAA-MM-DD


class UsoContacto(_Base):
    dato: str                               # pais | departamento | municipio | direccion | telefono
    valor: str
    veces: int                              # radicados recientes de la entidad con este valor
    con_dato: int                           # radicados recientes de la entidad que traen el dato


class EmpresaInstitucional(Contacto):
    nit: str
    razon_social: str | None = None
    proveedor: str | None = None            # GESTAR | BELISARIO (si la fuente lo trae)
    otros: dict[str, str] = Field(default_factory=dict)
    correos_radicados: tuple[UsoCorreo, ...] = ()

    @property
    def correos_registrados(self) -> tuple[str, ...]:
        return tuple(u.correo for u in self.correos_radicados)

    @property
    def uso_correos(self) -> tuple[tuple[str, int], ...]:
        return tuple((u.correo, u.recientes) for u in self.correos_radicados if u.recientes)


@runtime_checkable
class FuenteInstitucional(Protocol):
    def personas(self, documento: str, tipo: str | None = None) -> list[PersonaInstitucional]: ...
    def siniestros(self, documento: str, tipo: str | None = None) -> list[SiniestroInstitucional]: ...
    def empresa(self, nit: str) -> EmpresaInstitucional | None: ...


@runtime_checkable
class HistorialCorreos(Protocol):
    # `hasta` (AAAA-MM-DD) y `excluir` (un radicado) dejan solo lo que SGDEA tenía al recibir un caso: evaluación.
    def correos_de(self, nit: str, hasta: str | None = None, excluir: str | None = None) -> tuple[UsoCorreo, ...]: ...
    def entidades_del_correo(self, correo: str, hasta: str | None = None,
                             excluir: str | None = None) -> tuple[tuple[str, int], ...]: ...
    def contacto_de(self, nit: str, hasta: str | None = None, excluir: str | None = None) -> tuple[UsoContacto, ...]: ...
