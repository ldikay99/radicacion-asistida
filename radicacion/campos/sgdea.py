"""Mapeo de los campos de radicación a SGDEA."""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, model_validator

from radicacion.campos import divipola
from radicacion.campos.documentos import NIT, catalogo_tipos, normalizar_tipo, separar_nit, separar_tipo
from radicacion.campos.esquema import DefCampo, cargar_esquema
from radicacion.campos.validadores import catalogos_genero, codigo_sgdea, si_no, valores_catalogo
from radicacion.dominio.modelos import Caso, TipoGestion
from radicacion.texto import colapsar_espacios, solo_digitos

RUTA_CATALOGO = Path(__file__).parent / "catalogos" / "sgdea.yaml"
SIN_CODIGO = "sin_codigo_sgdea"
FORMATO_INVALIDO = "formato_invalido"
SIN_VALOR = "obligatorio_sin_valor"
_CODIFICADOS = frozenset({"tipo_documento", "genero", "tipo_remitente", "tipo_evento", "pais", "departamento",
                          "municipio"})
_CABECERA = re.compile(r"[A-Za-z0-9-]{1,64}")
_NO_ALFANUMERICO = re.compile(r"[^0-9A-Za-z]")
_NO_ADMITIDOS_EN_NOMBRE = re.compile(r"[<>:\"|?*]")

EXCEDE_LONGITUD = "excede_longitud_sgdea"
Codigos = Callable[[str, str, TipoGestion | None], int | None]


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Rutas(_Base):
    personas: str
    empresas: str
    empresas_listado: str | None = None
    trazabilidad: str
    adjuntos: str
    documentos_radicado: str
    consultar_por_referencia: str | None = None
    consultar_radicado: str | None = None
    buscar_radicados: str | None = None
    trazabilidad_radicado: str | None = None
    formulario_validacion: str | None = None
    presign: str | None = None
    confirmar_documento: str | None = None


class Almacenamiento(_Base):
    """Subida previa de soportes: reserva, carga a la URL firmada y confirmación; la radicación lleva sus ids."""
    modulo: str
    origen_tipo: str
    tipo_documento: str
    max_bytes_archivo: int
    max_bytes_total: int
    max_archivos: int
    extensiones: list[str]


class ReglaConstancia(_Base):
    tipo_solicitud: int
    oficina_automatica: str
    oficina_respaldo: str


class Errores(_Base):
    antes_de_crear: list[str]
    codigo_radicacion: str
    causas_de_dato: dict[str, list[str]]
    causas_de_configuracion: list[str]


class Tramite(_Base):
    tipo_tramite: str
    radicar: str
    proceso_trazabilidad: str
    nombre_trazabilidad: str


class TextosTrazabilidad(_Base):
    estado: str
    nombre: str
    comentario: str


class Sistema(_Base):
    medio_respuesta: int
    autorizacion_datos: bool
    formato_fecha: str
    formatos_fecha_alternos: list[str]
    max_nombre_archivo: int
    max_nombre_archivo_corto: int
    prefijo_documento_generado: str
    constancia_requiere_fecha: bool
    nombre_soporte: str
    campo_referencia: str
    trazabilidad: TextosTrazabilidad
    cabecera_idempotencia: str | None = None
    omitir_sin_dato: list[str] = []

    @model_validator(mode="after")
    def _cabecera(self) -> "Sistema":
        if self.cabecera_idempotencia is not None and not _CABECERA.fullmatch(self.cabecera_idempotencia):
            raise ValueError("cabecera_idempotencia: nombre de cabecera HTTP no válido")
        return self


class Paginacion(_Base):
    """Búsqueda de radicados con `{pagina}` en la ruta: primera página y tope de páginas por consulta."""
    primera: int = 0
    max_paginas: int = 5

    @model_validator(mode="after")
    def _rango(self) -> "Paginacion":
        if self.primera < 0 or self.max_paginas < 1:
            raise ValueError("paginacion: primera >= 0 y max_paginas >= 1")
        return self


class ClavesRespuesta(_Base):
    numero_radicado: list[str]
    id_radicado: list[str]
    id_documento: list[str]
    nombre_documento: list[str]
    expediente: list[str]
    estado: list[str]
    fecha_radicado: list[str]
    usuario: list[str]
    textos: list[str]
    origen: list[str] = ["origen"]


class Personas(_Base):
    catalogo_genero: str
    alternativas: list[str]


class CatalogoSGDEA(_Base):
    version: int
    rutas: Rutas
    tramites: dict[TipoGestion, Tramite]
    sistema: Sistema
    si_falta: dict[str, str | bool]
    respuesta: ClavesRespuesta
    personas: Personas
    paginacion: Paginacion = Paginacion()
    canal_radicacion: dict[TipoGestion, int] = {}
    almacenamiento: Almacenamiento | None = None
    constancia: ReglaConstancia | None = None
    errores: Errores | None = None
    no_radicables: dict[str, list[int]] = {}

    @model_validator(mode="after")
    def _coherente(self) -> "CatalogoSGDEA":
        sin_canal = [t.value for t in self.tramites if t not in self.canal_radicacion]
        if sin_canal:
            raise ValueError(f"canal_radicacion: trámite sin código de canal: {sin_canal}")
        campos = cargar_esquema().campos
        for campo in [*self.si_falta, *self.sistema.omitir_sin_dato, *self.no_radicables,
                      *(c for lista in (self.errores.causas_de_dato.values() if self.errores else ()) for c in lista)]:
            if campo not in campos or not campos[campo].sgdea:
                raise ValueError(f"campo sin nombre SGDEA: {campo}")
        if bool(self.rutas.presign) != bool(self.rutas.confirmar_documento and self.almacenamiento):
            raise ValueError("presign exige confirmar_documento y la sección almacenamiento")
        if self.personas.catalogo_genero not in catalogos_genero():
            raise ValueError(f"catálogo de género desconocido: {self.personas.catalogo_genero}")
        tipos = catalogo_tipos().tipos
        for tipo in self.personas.alternativas:
            if tipo not in tipos or not tipos[tipo].sigla_sgdea:
                raise ValueError(f"tipo de documento sin sigla SGDEA: {tipo}")
        rutas = [*self.rutas.model_dump().values(), *(t.radicar for t in self.tramites.values())]
        if any(r is not None and not r.startswith("/") for r in rutas):
            raise ValueError("las rutas deben ser relativas y empezar por '/'")
        return self

    def tramite(self, tipo: TipoGestion) -> Tramite | None:
        return self.tramites.get(tipo)

    def canal(self, tipo: TipoGestion) -> int | None:
        """Código del canal de radicación en el catálogo del trámite (cada trámite tiene su propia numeración)."""
        return self.canal_radicacion.get(tipo)


@lru_cache(maxsize=2)
def cargar_catalogo_sgdea(ruta: Path = RUTA_CATALOGO) -> CatalogoSGDEA:
    """Un catálogo mal formado falla al arrancar."""
    return CatalogoSGDEA.model_validate(yaml.safe_load(Path(ruta).read_text(encoding="utf-8")))


def sigla_personas(tipo: str | None) -> str | None:
    """Sigla del tipo de documento en la consulta de personas de SGDEA."""
    definicion = catalogo_tipos().tipos.get(tipo or "")
    return definicion.sigla_sgdea if definicion else None


def tipo_documento_personas(valor: str | None) -> str | None:
    """Tipo interno de un registro de personas de SGDEA, que mezcla siglas ('CC', 'NI') y códigos ('10', '7')."""
    texto = (valor or "").strip()
    if texto.isdigit():
        tipo = next((t for t, d in catalogo_tipos().tipos.items() if d.codigo_sgdea == int(texto)), None)
    else:
        tipo = normalizar_tipo(texto)
    return tipo if tipo and not catalogo_tipos().tipos[tipo].sin_numero else None


@dataclass(frozen=True)
class Codificado:
    valor: str | None
    motivo: str | None = None


def codificar(definicion: DefCampo, valor: str | None, formato_fecha: str, codigos: Codigos = codigo_sgdea,
              tramite: TipoGestion | None = None) -> Codificado:
    codificado = _codificar(definicion, valor, formato_fecha, codigos, tramite)
    maximo = definicion.longitud_sgdea
    if maximo and codificado.valor is not None and len(codificado.valor) > maximo:
        return Codificado(None, EXCEDE_LONGITUD)
    return codificado


def _codificar(definicion: DefCampo, valor: str | None, formato_fecha: str, codigos: Codigos,
               tramite: TipoGestion | None) -> Codificado:
    if valor is None or not str(valor).strip():
        return Codificado(None, SIN_VALOR)
    validador = definicion.validador
    if validador in _CODIFICADOS:
        codigo = codigos(validador, valor, tramite)
        if codigo is None:
            return Codificado(None, SIN_CODIGO)
        return Codificado(str(codigo)) if str(codigo).isdigit() else Codificado(None, FORMATO_INVALIDO)
    if validador == "telefono":
        texto, digitos = valor.strip(), solo_digitos(valor)
        if texto.startswith("+57") or (len(digitos) == 12 and digitos.startswith("57") and not texto.startswith("+")):
            digitos = digitos[2:]
        return Codificado(digitos) if digitos else Codificado(None, FORMATO_INVALIDO)
    if validador == "fecha":
        try:
            return Codificado(date.fromisoformat(valor.strip()).strftime(formato_fecha))
        except ValueError:
            return Codificado(None, FORMATO_INVALIDO)
    if validador == "si_no":
        booleano = si_no(valor)
        return Codificado(None, FORMATO_INVALIDO) if booleano is None else Codificado("true" if booleano else "false")
    return Codificado(colapsar_espacios(valor))


def decodificar(definicion: DefCampo, valor: str | None, formatos_fecha: Sequence[str], *, preferido: str | None = None,
                codigos: Codigos = codigo_sgdea, tramite: TipoGestion | None = None) -> Codificado:
    """Valor del formulario de SGDEA → valor interno, con los mismos catálogos que `codificar` (los del trámite)."""
    if valor is None or not str(valor).strip():
        return Codificado(None, SIN_VALOR)
    texto = str(valor).strip()
    validador = definicion.validador
    if validador in _CODIFICADOS:
        if not texto.isdigit():
            return Codificado(None, FORMATO_INVALIDO)
        codigo = int(texto)
        if preferido and codigos(validador, preferido, tramite) == codigo:
            return Codificado(preferido)
        interno = next((v for v in _internos(validador, codigo) if codigos(validador, v, tramite) == codigo), None)
        return Codificado(interno) if interno else Codificado(None, SIN_CODIGO)
    if validador == "si_no":
        booleano = si_no(texto)
        return Codificado(None, FORMATO_INVALIDO) if booleano is None else Codificado("si" if booleano else "no")
    if validador == "fecha":
        for formato in formatos_fecha:
            try:
                return Codificado(datetime.strptime(texto, formato).date().isoformat())
            except ValueError:
                continue
        return Codificado(None, FORMATO_INVALIDO)
    return Codificado(colapsar_espacios(texto))


def _internos(validador: str, codigo: int) -> tuple[str, ...]:
    """Valores internos candidatos para un código SGDEA, en el orden de su catálogo."""
    if validador == "tipo_documento":
        return tuple(catalogo_tipos().tipos)
    if validador in ("genero", "tipo_remitente", "tipo_evento"):
        return tuple(valores_catalogo()[validador])
    if validador == "pais":
        pais = divipola.pais_de_codigo_sgdea(codigo)
        return (pais,) if pais else ()
    interno = divipola.divipola_de_id_sgdea(validador, codigo)
    return (interno,) if interno else ()


def clave_documento_conciliacion(valor: str | None) -> str:
    """Documento para correlacionar con SGDEA: sin separadores y en mayúsculas (conserva las letras)."""
    return _NO_ALFANUMERICO.sub("", valor or "").upper()


def documento_busqueda(valor: str, tipo: str | None = None) -> str:
    """Documento para buscar radicados: el NIT sin dígito de verificación."""
    if tipo == NIT:
        return separar_nit(valor)[0]
    return clave_documento_conciliacion(separar_tipo(valor)[1])


def documento_conciliacion(caso: Caso) -> str | None:
    """Documento del afectado del caso, normalizado para buscar y correlacionar su radicado."""
    valores = {c.campo: c.valor for c in caso.validacion.campos if c.valor} if caso.validacion else {}
    documento = valores.get("documento_afectado")
    return (documento_busqueda(documento, valores.get("tipo_documento_afectado")) or None) if documento else None


def sin_tildes(texto: str) -> str:
    """'Ñandú Pérez' → 'Nandu Perez'."""
    descompuesto = unicodedata.normalize("NFD", texto)
    return unicodedata.normalize("NFC", "".join(c for c in descompuesto if unicodedata.category(c) != "Mn"))


def nombres_archivo(nombres: list[str], maximo: int) -> list[str]:
    """Sin rutas ni caracteres de control."""
    usados: set[str] = set()
    salida: list[str] = []
    for nombre in nombres:
        base = _limpiar(nombre)
        candidato, n = _truncar(base, maximo), 1
        while candidato.casefold() in usados:
            n += 1
            candidato = _truncar(base, maximo, f"_{n}")
        usados.add(candidato.casefold())
        salida.append(candidato)
    return salida


def clave_archivo(nombre: str) -> str:
    """Comparación de nombres de archivo entre lo enviado y lo que reporta SGDEA."""
    return "".join(c for c in sin_tildes(nombre).casefold() if c.isalnum())


def _limpiar(nombre: str) -> str:
    """Sin rutas, caracteres de control ni los que SGDEA no admite; el único punto es el de la extensión."""
    base = (nombre or "").replace("\\", "/").rsplit("/", 1)[-1]
    base = colapsar_espacios("".join(c for c in base if not unicodedata.category(c).startswith("C"))).strip(" .")
    base = _NO_ADMITIDOS_EN_NOMBRE.sub("_", base)
    raiz, punto, extension = base.rpartition(".")
    return (raiz.replace(".", "_") + punto + extension if raiz else base) or "anexo"


def _truncar(nombre: str, maximo: int, sufijo: str = "") -> str:
    punto = nombre.rfind(".")
    extension = nombre[punto:] if 0 < punto and len(nombre) - punto <= 10 else ""
    raiz = nombre[: len(nombre) - len(extension)] if extension else nombre
    disponible = max(maximo - len(extension) - len(sufijo), 1)
    if len(raiz) + len(sufijo) + len(extension) <= maximo:
        return raiz + sufijo + extension
    return raiz[:disponible].rstrip() + sufijo + extension
