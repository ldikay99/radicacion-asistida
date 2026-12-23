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
RUTA_CENTROS = Path(__file__).parent / "catalogos" / "divipola_centros_poblados.csv"
_SEPARADOR_LUGAR = re.compile(r"\s*[,/]\s*|\s+-\s+")
_PARENTESIS_FINAL = re.compile(r"(.*?)\s*\(([^()]*)\)\s*")
_PREFIJO_LUGAR = re.compile(r"(?:municipio|mpio|ciudad|corregimiento|inspeccion de policia|inspeccion|caserio|vereda"
                            r"|centro poblado|distrito especial|distrito) (?:de|del) ")
_PREFIJO_DPTO = re.compile(r"(?:departamento|depto|dpto|dep) (?:de |del )?")
_SANTORAL = re.compile(r"(?:san|santa|santo|santiago|villa)\b")
_ARTICULO_INICIAL = re.compile(r"(?:la|el|los|las) ")
_ARTICULO = re.compile(r" (?:del|de la|de los|de las) ")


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
    lugares_por_nombre: dict[str, list[str]] = field(default_factory=dict)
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
    _cargar_lugares(d, alias.get("localidades", {}), set(alias.get("lugares_excluidos", [])))
    with open(RUTA_SGDEA, encoding="utf-8", newline="") as f:
        for fila in csv.DictReader(f):
            d.sgdea[(fila["nivel"], fila["divipola"])] = int(fila["id_sgdea"])
    return d


def _formas_cortas(clave: str) -> list[str]:
    formas = []
    if clave.endswith(" de indias"):
        formas.append(clave[:-len(" de indias")])
    if _SANTORAL.match(clave) and " de " in clave and not _ARTICULO.search(clave):
        formas.append(clave.rsplit(" de ", 1)[1])
    return formas


def _cargar_lugares(d: _Divipola, localidades: dict[str, list[str]], excluidos: set[str]) -> None:
    por_nombre: dict[str, set[str]] = {}

    def agregar(nombre: str, codigo: str) -> None:
        clave = normalizar_nombre(nombre)
        if len(clave) >= 3 and clave not in d.dpto_por_nombre and clave not in d.paises and clave not in excluidos:
            por_nombre.setdefault(clave, set()).add(codigo)

    for m in d.municipios.values():
        for forma in _formas_cortas(normalizar_nombre(m.nombre)):
            agregar(forma, m.codigo)
    with open(RUTA_CENTROS, encoding="utf-8", newline="") as f:
        for fila in csv.DictReader(f):
            nombre = fila["nombre"].split(",")[0]
            agregar(nombre, fila["cod_mpio"])
            partes = re.split(r"\s+-\s+|\s*/\s*", nombre)
            if len(partes) > 1:
                for parte in partes:
                    agregar(parte, fila["cod_mpio"])
    for codigo, nombres in localidades.items():
        for nombre in nombres:
            agregar(str(nombre), codigo)
    d.lugares_por_nombre = {clave: sorted(codigos) for clave, codigos in por_nombre.items()}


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
    if not normalizar_nombre(texto):
        return rechazo("vacio")
    codigo = _codigo_departamento(texto) or _departamento_del_municipio(texto)
    return ok(codigo, nombre=d.departamentos[codigo]) if codigo else revision("departamento_no_reconocido", texto)


def _codigo_departamento(texto: str) -> str | None:
    d = _cargar()
    if re.fullmatch(r"\d{1,2}", texto.strip()) and texto.strip().zfill(2) in d.departamentos:
        return texto.strip().zfill(2)
    candidatos = [texto, *reversed(_partes(texto))]
    if (m := _PARENTESIS_FINAL.fullmatch(texto)) and m[2].strip():
        candidatos.append(m[2])
    for candidato in candidatos:
        clave = normalizar_nombre(candidato)
        for variante in (clave, _PREFIJO_DPTO.sub("", clave, count=1)):
            if variante in d.dpto_por_nombre:
                return d.dpto_por_nombre[variante]
    return None


def _departamento_del_municipio(texto: str) -> str | None:
    codigos = _cargar().mpios_por_nombre.get(normalizar_nombre(texto), [])
    return codigos[0][:2] if len(codigos) == 1 else None


def validar_municipio(valor: str, departamento: str | None = None) -> Resultado:
    """Código de 5 dígitos o nombre ('Medellín', 'Cali - Valle', 'Rionegro (Antioquia)', un corregimiento o una localidad)."""
    texto = valor.strip()
    if re.fullmatch(r"\d{4,5}", texto):
        return _por_codigo(texto.zfill(5), departamento)
    if departamento is None and (m := _PARENTESIS_FINAL.fullmatch(texto)) and m[1].strip() \
            and _codigo_departamento(m[2]):
        texto, departamento = m[1], m[2]
    partes = _partes(texto)
    if len(partes) >= 2 and (codigo_dpto := _codigo_departamento(partes[-1])) \
            and (departamento is None or validar_departamento(departamento).normalizado == codigo_dpto):
        departamento = partes.pop()
    if not partes:
        return rechazo("vacio")
    dpto = _codigo_departamento(departamento) or _departamento_del_municipio(departamento) if departamento else None
    texto = ", ".join(partes)
    hallados = [_codigos(c, dpto) for c in (texto, *(reversed(partes) if len(partes) > 1 else ()))]
    hallados = [c for c in hallados if c]
    unico = next((c for c in hallados if len(c) == 1), None)
    if unico:
        codigo = unico[0]
        return ok(codigo, nombre=_cargar().municipios[codigo].nombre, departamento=codigo[:2])
    if hallados:
        return revision("municipio_homonimo", texto, opciones=",".join(hallados[0]))
    return revision("municipio_no_reconocido", texto)


def _partes(texto: str) -> list[str]:
    partes = [p for p in _SEPARADOR_LUGAR.split(texto) if p.strip()]
    while len(partes) > 1 and normalizar_nombre(partes[-1]) in _cargar().paises:
        partes.pop()
    return partes


def _codigos(texto: str, dpto: str | None) -> list[str]:
    d = _cargar()
    clave = normalizar_nombre(texto)
    for variante in (clave, _PREFIJO_LUGAR.sub("", clave, count=1), _ARTICULO_INICIAL.sub("", clave, count=1)):
        if variante and (codigos := _buscar(variante, dpto)):
            return codigos
    palabras = clave.split()
    for i in range(1, len(palabras)):
        codigo_dpto = d.dpto_por_nombre.get(" ".join(palabras[i:]))
        if codigo_dpto and dpto in (None, codigo_dpto) and (codigos := _buscar(" ".join(palabras[:i]), codigo_dpto)):
            return codigos
    return []


def _buscar(clave: str, dpto: str | None) -> list[str]:
    d = _cargar()
    oficiales = d.mpios_por_nombre.get(clave, [])
    lugares = d.lugares_por_nombre.get(clave, [])
    if dpto:
        return [c for c in oficiales if c[:2] == dpto] or [c for c in lugares if c[:2] == dpto]
    return list(oficiales or lugares)


def _por_codigo(codigo: str, departamento: str | None) -> Resultado:
    m = municipio(codigo)
    if m is None:
        return rechazo("codigo_desconocido", codigo)
    dpto = validar_departamento(departamento).normalizado if departamento else None
    if dpto and dpto != m.departamento:
        return revision("municipio_de_otro_departamento", codigo, departamento=m.departamento)
    return ok(codigo, nombre=m.nombre, departamento=m.departamento)
