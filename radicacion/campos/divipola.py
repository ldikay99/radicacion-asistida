"""País, departamento y municipio."""
from __future__ import annotations

import csv
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import yaml

from radicacion.campos.resultado import Resultado, ok, rechazo, revision
from radicacion.texto import colapsar_espacios, plegar

RUTA_DIVIPOLA = Path(__file__).parent / "catalogos" / "divipola.csv"
RUTA_ALIAS = Path(__file__).parent / "catalogos" / "divipola_alias.yaml"
RUTA_SGDEA = Path(__file__).parent / "catalogos" / "sgdea_ubicacion.csv"
_SEPARADOR_LUGAR = re.compile(r"\s*[,/]\s*|\s+-\s+")


@dataclass(frozen=True)
class Municipio:
    codigo: str
    nombre: str
    departamento: str


@dataclass
class _Divipola:
    departamentos: dict[str, str] = field(default_factory=dict)
    municipios: dict[str, Municipio] = field(default_factory=dict)
    dpto_por_nombre: dict[str, str] = field(default_factory=dict)
    mpios_por_nombre: dict[str, list[str]] = field(default_factory=dict)
    paises: dict[str, str] = field(default_factory=dict)
    codigos_pais: dict[str, int] = field(default_factory=dict)
    sgdea: dict[tuple[str, str], int] = field(default_factory=dict)


def normalizar_nombre(texto: str) -> str:
    plano = re.sub(r"\(.*?\)", " ", plegar(texto))
    plano = re.sub(r"[^a-z0-9 ]", " ", plano)
    plano = colapsar_espacios(plano)
    return re.sub(r"\s+d\s?c$", "", plano)


@lru_cache(maxsize=1)
def _cargar() -> _Divipola:
    d = _Divipola()
    with open(RUTA_DIVIPOLA, encoding="utf-8", newline="") as f:
        for fila in csv.DictReader(f):
            d.departamentos[fila["cod_dpto"]] = fila["dpto"]
            d.dpto_por_nombre[normalizar_nombre(fila["dpto"])] = fila["cod_dpto"]
            m = Municipio(fila["cod_mpio"], fila["nom_mpio"], fila["cod_dpto"])
            d.municipios[m.codigo] = m
            d.mpios_por_nombre.setdefault(normalizar_nombre(m.nombre), []).append(m.codigo)
    alias = yaml.safe_load(RUTA_ALIAS.read_text(encoding="utf-8"))
    for nombre, codigo in alias["departamentos"].items():
        d.dpto_por_nombre.setdefault(normalizar_nombre(nombre), codigo)
    for nombre, codigo in alias["municipios"].items():
        d.mpios_por_nombre.setdefault(normalizar_nombre(nombre), [codigo])
    for codigo, pais in alias["paises"].items():
        d.codigos_pais[codigo] = pais.get("codigo_sgdea")
        for nombre in pais["alias"]:
            d.paises[normalizar_nombre(str(nombre))] = codigo
    with open(RUTA_SGDEA, encoding="utf-8", newline="") as f:
        for fila in csv.DictReader(f):
            d.sgdea[(fila["nivel"], fila["divipola"])] = int(fila["id_sgdea"])
    return d


def municipio(codigo: str) -> Municipio | None:
    return _cargar().municipios.get(codigo)


def id_sgdea(nivel: str, divipola: str) -> int | None:
    """Id interno de SGDEA de un departamento o municipio (SGDEA no usa DIVIPOLA). None si no está mapeado."""
    return _cargar().sgdea.get((nivel, divipola))


def codigo_sgdea_pais(codigo: str) -> int | None:
    return _cargar().codigos_pais.get(codigo)


def divipola_de_id_sgdea(nivel: str, id_sgdea_: int) -> str | None:
    """Código DIVIPOLA de un id interno de SGDEA (departamento o municipio). None si no está mapeado."""
    return next((codigo for (n, codigo), i in _cargar().sgdea.items() if n == nivel and i == id_sgdea_), None)


def pais_de_codigo_sgdea(codigo_sgdea: int) -> str | None:
    return next((pais for pais, c in _cargar().codigos_pais.items() if c == codigo_sgdea), None)


def validar_pais(valor: str) -> Resultado:
    clave = normalizar_nombre(valor)
    if not clave:
        return rechazo("vacio")
    codigo = _cargar().paises.get(clave)
    return ok(codigo) if codigo else revision("pais_no_catalogado", clave.upper())


def validar_departamento(valor: str) -> Resultado:
    texto = valor.strip()
    d = _cargar()
    if re.fullmatch(r"\d{1,2}", texto):
        codigo = texto.zfill(2)
        return ok(codigo, nombre=d.departamentos[codigo]) if codigo in d.departamentos \
            else rechazo("codigo_desconocido", codigo)
    clave = normalizar_nombre(texto)
    if not clave:
        return rechazo("vacio")
    codigo = d.dpto_por_nombre.get(clave)
    return ok(codigo, nombre=d.departamentos[codigo]) if codigo else revision("departamento_no_reconocido", texto)


def validar_municipio(valor: str, departamento: str | None = None) -> Resultado:
    """Código de 5 dígitos o nombre ('Medellín', 'Cali - Valle')."""
    texto = valor.strip()
    d = _cargar()
    if re.fullmatch(r"\d{4,5}", texto):
        return _por_codigo(texto.zfill(5), departamento)
    partes = [p for p in _SEPARADOR_LUGAR.split(texto) if p]
    if len(partes) == 2 and departamento is None and validar_departamento(partes[1]).valido:
        texto, departamento = partes
    clave = normalizar_nombre(texto)
    if not clave:
        return rechazo("vacio")
    codigos = list(d.mpios_por_nombre.get(clave, []))
    dpto = validar_departamento(departamento).normalizado if departamento else None
    if dpto:
        codigos = [c for c in codigos if c[:2] == dpto]
    if len(codigos) == 1:
        return ok(codigos[0], nombre=d.municipios[codigos[0]].nombre, departamento=codigos[0][:2])
    if codigos:
        return revision("municipio_homonimo", texto, opciones=",".join(codigos))
    return revision("municipio_no_reconocido", texto)


def _por_codigo(codigo: str, departamento: str | None) -> Resultado:
    m = municipio(codigo)
    if m is None:
        return rechazo("codigo_desconocido", codigo)
    dpto = validar_departamento(departamento).normalizado if departamento else None
    if dpto and dpto != m.departamento:
        return revision("municipio_de_otro_departamento", codigo, departamento=m.departamento)
    return ok(codigo, nombre=m.nombre, departamento=m.departamento)
