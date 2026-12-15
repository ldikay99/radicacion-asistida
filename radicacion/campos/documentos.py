"""Documentos de identidad y NIT: catálogo de tipos."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from radicacion.campos import divipola
from radicacion.campos.contacto import propios
from radicacion.campos.resultado import Resultado, ok, rechazo, revision
from radicacion.texto import plegar, solo_digitos

RUTA_TIPOS = Path(__file__).parent / "catalogos" / "tipos_documento.yaml"
NIT = "NIT"
SIN_TIPO = "ND"

_PESOS_NIT = (3, 7, 13, 17, 19, 23, 29, 37, 41, 43, 47, 53, 59, 67, 71)
_NIT_GENERICO = "222222222222"
_SEPARADORES = re.compile(r"[\s.,]")
_CONECTOR = r"\s*(?:(?:no|nro|n°|num|numero)\.?\s*)?(?:[:#.\-]\s*)?"
_SEP_MILES = r"(?:[ \t]{0,2}[.,'’\-][ \t]{0,2}|[ \t])"
_DIGITO_OCR = r"[\dolisb|]"
_SEP_OCR = r"[ \t]{0,2}[.,'’\-][ \t]{0,2}"
_NUMERO = (r"(?P<num>(?P<ocr>" + _DIGITO_OCR + r"{1,3}(?:" + _SEP_OCR + _DIGITO_OCR + r"{3}){1,4}(?![.,'’]?[\dolisb|]))"
           r"|(?P<grupos>\d{1,3}(?:" + _SEP_MILES + r"\d{3}){1,4}(?![.,'’]?\d))"
           r"|[a-z]{1,3}-\d{3,15}(?![a-z0-9])|[a-z0-9]*\d[a-z0-9]*)")
_OCR_A_DIGITO = str.maketrans({"o": "0", "l": "1", "i": "1", "|": "1", "s": "5", "b": "8"})
_SIGUE_NUMERO = re.compile(r"\d|[.'’\-]\d")
_DV = r"(?:\s*[-–]\s*(?P<dv>\d)(?!\d))?"
_ALFANUMERICO_NUIP = re.compile(r"[A-Z0-9]{3}\d{7}")
_SIN_IDENTIFICACION = re.compile(r"(?P<mpio>\d{5})[A-Z]\d{4,6}")
_RELLENO = re.compile(r"(\d)\1{4,}|0?123456789?0?|987654321")
_SIGLAS_LEYENDA = ("cc", "ce", "cd", "ti", "pa", "pp", "pe", "pt", "pc", "rc", "sc", "pep", "ppt", "nuip", "nit")
_SIGLAS_MENU = re.compile(
    r"(?:(?<![A-Za-z0-9])(?:" + "|".join(s.upper() for s in _SIGLAS_LEYENDA)
    + "|(?i:" + "|".join(r"\.".join(s) for s in _SIGLAS_LEYENDA) + r"))\.?[\s/|,;_\-\[\]()xX]*){1,}$")
_MONTO = re.compile(r"(?:\$|\bcop\b|\bpesos?\b)\s*$", re.IGNORECASE)


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class DefTipoDocumento(_Base):
    nombre: str
    alfabeto: str
    longitud: tuple[int, int]
    longitud_revision: tuple[int, int] | None = None
    motivo_revision: str = "longitud_anterior"
    sin_numero: bool = False
    siglas: list[str] = Field(default_factory=list)
    palabras: list[str] = Field(default_factory=list)
    codigo_sgdea: int | None = None
    codigo_sgdea_por_tramite: dict[str, int] = Field(default_factory=dict)
    sigla_sgdea: str | None = None

    @model_validator(mode="after")
    def _alfabeto(self) -> "DefTipoDocumento":
        if self.alfabeto not in {"numerico", "alfanumerico"}:
            raise ValueError(f"alfabeto desconocido: {self.alfabeto}")
        return self


class CatalogoTipos(_Base):
    version: int
    longitud_maxima_sgdea: int | None = None
    tipos: dict[str, DefTipoDocumento]
    genericas: list[str]
    solo_valor: list[str] = Field(default_factory=list)


@dataclass(frozen=True)
class Mencion:
    """Documento mencionado en un texto: tipo por su etiqueta (None si la etiqueta es genérica)."""
    tipo: str | None
    numero: str
    dv: str | None
    inicio: int
    fin: int
    corregido: bool = False


@dataclass(frozen=True)
class _Etiquetas:
    patron: re.Pattern[str]
    por_clave: dict[str, str | None]
    siglas: frozenset[str]


@lru_cache(maxsize=1)
def catalogo_tipos() -> CatalogoTipos:
    return CatalogoTipos.model_validate(yaml.safe_load(RUTA_TIPOS.read_text(encoding="utf-8")))


def _clave(texto: str) -> str:
    return re.sub(r"[^a-z0-9]", "", plegar(texto))


def _patron_sigla(sigla: str) -> str:
    return r"\.?\s?".join(re.escape(c) for c in plegar(sigla)) + r"\.?"


def _patron_palabra(palabra: str) -> str:
    partes: list[str] = []
    previo = ""
    for c in plegar(palabra):
        if c == " ":
            partes.append(r"\s*" if previo == "." else r"\s+")
        elif c == ".":
            partes.append(r"\.?")
        elif c == "-":
            partes.append(r"[\s-]?")
        else:
            partes.append(re.escape(c))
        previo = c
    return "".join(partes)


@lru_cache(maxsize=1)
def _etiquetas() -> _Etiquetas:
    cat = catalogo_tipos()
    alternativas: list[tuple[int, str]] = []
    por_clave: dict[str, str | None] = {}
    siglas: set[str] = set()
    for codigo, d in cat.tipos.items():
        for sigla in d.siglas:
            por_clave[_clave(sigla)] = codigo
            if sigla not in cat.solo_valor:
                if len(sigla) <= 2:
                    siglas.add(_clave(sigla))
                alternativas.append((len(sigla), _patron_sigla(sigla)))
        for palabra in d.palabras:
            por_clave[_clave(palabra)] = codigo
            alternativas.append((len(palabra), _patron_palabra(palabra)))
    for generica in cat.genericas:
        por_clave[_clave(generica)] = None
        alternativas.append((len(generica), _patron_palabra(generica)))
    cuerpo = "|".join(p for _, p in sorted(alternativas, key=lambda x: -x[0]))
    patron = re.compile(r"(?<![a-z0-9])(?P<etq>" + cuerpo + r")(?![a-z])" + _CONECTOR + _NUMERO + _DV)
    return _Etiquetas(patron, por_clave, frozenset(siglas))


def normalizar_tipo(texto: str | None) -> str | None:
    """Código interno del tipo ('C.C.', 'cédula de ciudadanía', 'PPT', 'NI'...). None si no se reconoce o es ND."""
    if not texto:
        return None
    clave = _clave(texto)
    if clave.upper() in catalogo_tipos().tipos:
        return clave.upper()
    return _etiquetas().por_clave.get(clave)


def menciones(texto: str) -> list[Mencion]:
    """Documentos precedidos por una etiqueta."""
    et = _etiquetas()
    plano = plegar(texto)
    halladas: list[Mencion] = []
    for m in et.patron.finditer(plano):
        etiqueta = texto[m.start("etq"):m.end("etq")]
        clave = _clave(etiqueta)
        if clave in et.siglas and not (etiqueta.isupper() or "." in etiqueta):
            continue
        if _SIGUE_NUMERO.match(plano, m.end()):
            continue
        corregido = False
        if m.group("ocr") is not None:
            numero = re.sub(r"[\s.,\-'’]", "", plano[m.start("num"):m.end("num")])
            corregido = not numero.isdigit()
            numero = numero.translate(_OCR_A_DIGITO)
            if not numero.isdigit() or sum(c.isdigit() for c in plano[m.start("num"):m.end("num")]) * 2 < len(numero):
                continue
        else:
            numero = re.sub(r"[\s.,\-'’]", "", texto[m.start("num"):m.end("num")]).upper()
        if len(numero) < 3 or _MONTO.search(texto[max(0, m.start("num") - 6):m.start("num")]):
            continue
        tipo = et.por_clave.get(clave)
        if _SIGLAS_MENU.search(texto[max(0, m.start() - 40):m.start()]):
            tipo = None
        halladas.append(Mencion(tipo, numero, m.group("dv"), m.start(), m.end(), corregido))
    return halladas


_NUMERO_EN_TEXTO = re.compile(
    r"(?<![a-z0-9])(?:" + _DIGITO_OCR + r"{1,3}(?:" + _SEP_OCR + _DIGITO_OCR + r"{3}){1,4}(?![.,'’]?[\dolisb|])"
    r"|\d{1,3}(?:" + _SEP_MILES + r"\d{3}){1,4}(?![.,'’]?\d)|\d+)(?:\s?[-–]\s?\d(?!\d))?")


def numeros_en(texto: str) -> list[tuple[str, int, int]]:
    """Cada número del texto como cifras."""
    plano = plegar(texto or "")
    salida = []
    for m in _NUMERO_EN_TEXTO.finditer(plano):
        crudo = m.group(0)
        partes = re.fullmatch(r"(?P<b>.*?)(?:\s?[-–]\s?(?P<dv>\d))?", crudo, re.DOTALL)
        base, dv = (partes.group("b"), partes.group("dv")) if partes else (crudo, None)
        cifras = re.sub(r"[\s.,\-'’–]", "", base)
        if not cifras.isdigit():
            if sum(c.isdigit() for c in cifras) * 2 < len(cifras):
                continue
            cifras = cifras.translate(_OCR_A_DIGITO)
            if not cifras.isdigit():
                continue
        salida.append((cifras, m.start(), m.end()))
        if dv is not None:
            salida.append((cifras + dv, m.start(), m.end()))
    return salida


def normalizar_numeros(texto: str) -> str:
    """El texto con cada número escrito como cifras seguidas (`numeros_en`); el resto igual."""
    piezas, ultimo = [], 0
    for cifras, inicio, fin in numeros_en(texto):
        if inicio < ultimo:
            continue
        piezas += [texto[ultimo:inicio], cifras]
        ultimo = fin
    return "".join(piezas) + texto[ultimo:]


def numero_corregido_en(cita: str, valor: str) -> bool:
    """El número `valor` sale de la cita solo corrigiendo confusiones del OCR: es una lectura dudosa."""
    objetivo = clave_documento(separar_tipo(valor)[1])
    return any(m.corregido and objetivo in {clave_documento(m.numero), clave_documento(m.numero + (m.dv or ""))}
               for m in menciones(cita or ""))


def es_monto(texto: str, numero: str) -> bool:
    """El número aparece precedido de '$' o 'pesos' en el texto (un valor en dinero, no un documento)."""
    objetivo = re.sub(r"[^0-9]", "", numero)
    for m in re.finditer(r"\d[\d.,]*\d|\d", texto):
        if re.sub(r"[^0-9]", "", m.group(0)) == objetivo and _MONTO.search(texto[max(0, m.start() - 6):m.start()]):
            return True
    return False


def tipo_en_cita(cita: str, numero: str) -> str | None:
    """Tipo según la etiqueta que precede a `numero` dentro de la cita."""
    objetivo = clave_documento(numero)
    return next((m.tipo for m in menciones(cita) if m.tipo and objetivo in
                 {clave_documento(m.numero), clave_documento(m.numero + (m.dv or ""))}), None)


def separar_tipo(valor: str) -> tuple[str | None, str]:
    """'CC 1012345678' → ('CC', '1012345678'); 'ND 123' → (None, '123'); sin prefijo → (None, valor)."""
    partes = valor.strip().split(None, 1)
    if len(partes) == 2 and re.fullmatch(r"[A-Za-z.]{2,5}", partes[0]):
        if partes[0].upper() == SIN_TIPO:
            return None, partes[1].strip()
        tipo = normalizar_tipo(partes[0])
        if tipo:
            return tipo, partes[1].strip()
    return None, valor.strip()


def clave_documento(valor: str) -> str:
    """Clave para comparar números entre fuentes: alfanumérico en mayúsculas."""
    _, numero = separar_tipo(valor)
    return re.sub(r"[^0-9A-Za-z]", "", numero).upper().lstrip("0")


def clave_nit(valor: str) -> str:
    return separar_nit(valor)[0].lstrip("0")


def digito_verificacion_nit(base: str) -> int:
    """DIAN, módulo 11 con factores primos de derecha a izquierda."""
    digitos = solo_digitos(base)[::-1]
    total = sum(int(d) * _PESOS_NIT[i] for i, d in enumerate(digitos[: len(_PESOS_NIT)]))
    resto = total % 11
    return resto if resto in (0, 1) else 11 - resto


def separar_nit(valor: str) -> tuple[str, str | None]:
    """'860.069.804-2' → ('860069804', '2'). Sin guion, 10 dígitos que empiezan por 8 o 9 llevan el DV pegado."""
    _, numero = separar_tipo(valor)
    limpio = _SEPARADORES.sub("", numero).replace("–", "-").replace("'", "").replace("’", "")
    if "-" in limpio:
        base, _, dv = limpio.rpartition("-")
        return solo_digitos(base), (solo_digitos(dv) or None)
    digitos = solo_digitos(limpio)
    if len(digitos) == 10 and digitos[0] in "89":
        return digitos[:9], digitos[9]
    return digitos, None


def clase_nit(base: str) -> str:
    if len(base) == 9 and base[0] in "89":
        return "juridica"
    if len(base) == 9 and base[0] in "67":
        return "natural_extranjera"
    if len(base) <= 8 or (len(base) == 10 and base[0] in "12"):
        return "natural"
    return "fuera_de_rango"


def _dv_explicito(numero: str) -> bool:
    """El DV viene separado por guion ('800197268-4'); si no, `separar_nit` lo toma pegado a 10 dígitos."""
    return "-" in _SEPARADORES.sub("", numero).replace("–", "-")


def validar_nit(valor: str) -> Resultado:
    """DV explícito inválido → revisión `dv_invalido` (el error suele estar en la base)."""
    _, numero = separar_tipo(valor)
    if re.search(r"[A-Za-z]", numero):
        return rechazo("caracteres_no_numericos")
    base, dv = separar_nit(numero)
    if not base:
        return rechazo("vacio")
    if base == _NIT_GENERICO[: len(base)] and len(base) >= 9:
        return rechazo("nit_generico", base)
    if not 3 <= len(base) <= 10:
        return rechazo("longitud_invalida", base)
    if base.lstrip("0") in {n.lstrip("0") for n in propios()["nits"]}:
        return rechazo("nit_propio", base)
    esperado = str(digito_verificacion_nit(base))
    clase = clase_nit(base)
    if dv is not None and dv != esperado and not _dv_explicito(numero):
        return revision("nit_dv_no_confirmado", base + dv, base_si_dv=base, dv_leido=dv, dv_esperado=esperado,
                        clase=clase_nit(base + dv))
    if dv is not None and dv != esperado:
        return revision("dv_invalido", base, dv=dv, dv_esperado=esperado, clase=clase)
    if clase == "fuera_de_rango":
        return revision("nit_fuera_de_rango", base, dv=dv or esperado)
    return ok(base, dv=dv or esperado, dv_calculado="no" if dv else "si", clase=clase)


def pista_numero(valor: str) -> str:
    """Qué parece un número sin etiqueta: celular, fijo, documento, nit, anios, ambiguo o desconocido."""
    d = solo_digitos(valor)
    if len(d) == 12 and d.startswith("573"):
        return "celular"
    if len(d) == 10:
        if d[0] == "3":
            return "celular"
        if re.match(r"60[1245678]", d):
            return "fijo"
        if d[0] == "1":
            return "documento"
        if d[0] == "2":
            return "ambiguo"
        if d[0] in "89" and digito_verificacion_nit(d[:9]) == int(d[9]):
            return "nit"
        return "desconocido"
    if len(d) == 9 and d[0] in "6789":
        return "nit"
    if len(d) == 8 and re.fullmatch(r"(?:19|20)\d{2}(?:19|20)\d{2}", d):
        return "anios"
    if len(d) in (7, 8, 11, 15):
        return "ambiguo"
    return "desconocido"


def validar_tipo_documento(valor: str) -> Resultado:
    tipo = normalizar_tipo(valor)
    return ok(tipo) if tipo else rechazo("tipo_desconocido")


def exige_numero(tipo: str | None) -> bool:
    """False si el tipo declara que no hay documento (12 "Ninguno"): el número no se pide ni se valida."""
    definicion = catalogo_tipos().tipos.get(tipo or "")
    return not (definicion and definicion.sin_numero)


def validar_documento(valor: str, tipo: str | None = None, genero: str | None = None,
                      fecha_nacimiento: date | None = None) -> Resultado:
    """Número de documento según su tipo."""
    resultado = _validar_documento(valor, tipo, genero, fecha_nacimiento)
    maximo = catalogo_tipos().longitud_maxima_sgdea
    if maximo and resultado.utilizable and resultado.normalizado and len(resultado.normalizado) > maximo:
        return revision("excede_longitud_sgdea", resultado.normalizado, longitud_maxima=str(maximo),
                        **{k: v for k, v in resultado.detalle.items() if k != "longitud_maxima"})
    return resultado


def _validar_documento(valor: str, tipo: str | None, genero: str | None, fecha_nacimiento: date | None) -> Resultado:
    prefijo, numero = separar_tipo(valor)
    tipo = normalizar_tipo(tipo) or prefijo
    if tipo == NIT:
        return validar_nit(numero)
    limpio = re.sub(r"[\s.,\-]", "", numero).upper()
    if not limpio:
        return rechazo("vacio")
    if not exige_numero(tipo):
        return _sin_numero(tipo, limpio)
    if not re.fullmatch(r"[A-Z0-9]+", limpio):
        return rechazo("caracteres_invalidos")
    if not any(c.isdigit() for c in limpio):
        return rechazo("sin_digitos")
    resultado = _por_tipo(limpio, tipo, genero, fecha_nacimiento)
    if resultado.utilizable and _RELLENO.fullmatch(limpio.lstrip("0") or "0"):
        return revision("documento_de_relleno", limpio, **resultado.detalle)
    return resultado


def _por_tipo(limpio: str, tipo: str | None, genero: str | None, fecha_nacimiento: date | None) -> Resultado:
    if tipo is None:
        return _sin_tipo(limpio)
    definicion = catalogo_tipos().tipos[tipo]
    if definicion.alfabeto == "alfanumerico":
        return _alfanumerico(tipo, definicion, limpio)
    if tipo in ("TI", "RC") and not limpio.isdigit() and _ALFANUMERICO_NUIP.fullmatch(limpio):
        return ok(limpio, tipo=tipo, nuip_alfanumerico="si")
    if not limpio.isdigit():
        return rechazo("caracteres_no_numericos")
    return _numerico(tipo, definicion, limpio, genero, fecha_nacimiento)


def _sin_numero(tipo: str, limpio: str) -> Resultado:
    """Tipo "Ninguno": sin número no hay documento que validar."""
    significativo = limpio.lstrip("0")
    if not any(c.isdigit() for c in significativo) or _RELLENO.fullmatch(significativo):
        return rechazo("tipo_sin_numero", tipo=tipo)
    return revision("numero_con_tipo_sin_numero", limpio, tipo=tipo, pista=pista_numero(limpio))


def _sin_tipo(limpio: str) -> Resultado:
    if not limpio.isdigit():
        return revision("tipo_desconocido", limpio)
    pista = pista_numero(limpio)
    if pista in ("celular", "fijo"):
        return revision("parece_telefono", limpio, pista=pista)
    if pista == "nit":
        return revision("parece_nit", limpio, pista=pista)
    if pista == "anios":
        return revision("parece_dos_anios", limpio, pista=pista)
    if pista == "documento":
        return ok(limpio, pista=pista)
    if not 3 <= len(limpio) <= 20:
        return rechazo("longitud_invalida", limpio)
    return revision("tipo_documento_ambiguo", limpio, pista=pista)


def _en_rango(n: int, rango: tuple[int, int] | None) -> bool:
    return rango is not None and rango[0] <= n <= rango[1]


def _alfanumerico(tipo: str, d: DefTipoDocumento, limpio: str) -> Resultado:
    if tipo in ("AS", "MS"):
        m = _SIN_IDENTIFICACION.fullmatch(limpio)
        if not m:
            return rechazo("estructura_invalida", limpio)
        if not divipola.validar_municipio(m["mpio"]).valido:
            return revision("municipio_desconocido", limpio, tipo=tipo)
        return ok(limpio, tipo=tipo)
    if _en_rango(len(limpio), d.longitud):
        return ok(limpio, tipo=tipo)
    if _en_rango(len(limpio), d.longitud_revision):
        return revision("longitud_no_confirmada", limpio, tipo=tipo)
    return rechazo("longitud_invalida", limpio)


def _numerico(tipo: str, d: DefTipoDocumento, limpio: str, genero: str | None,
              fecha_nacimiento: date | None) -> Resultado:
    if tipo == "CC":
        return _cedula(limpio)
    if tipo == "TI" and len(limpio) == 11:
        return _nip(limpio, genero, fecha_nacimiento)
    if tipo in ("TI", "RC") and len(limpio) == 10 and limpio[0] not in "12":
        return revision("nuip_fuera_de_rango", limpio, tipo=tipo)
    if tipo == "CN" and len(limpio) not in (9, 14):
        return rechazo("longitud_invalida", limpio)
    if _en_rango(len(limpio), d.longitud):
        return ok(limpio, tipo=tipo)
    if _en_rango(len(limpio), d.longitud_revision):
        return revision(d.motivo_revision, limpio, tipo=tipo)
    return rechazo("longitud_invalida", limpio)


def _cedula(limpio: str) -> Resultado:
    """3 a 8 dígitos (antes del NUIP) o 10 que empiezan por 1 o 2. 9 dígitos no es una cédula."""
    numero = limpio.lstrip("0")
    extra = {"ceros_izquierda": "si"} if numero != limpio else {}
    if len(numero) == 9:
        return revision("cc_9_digitos", numero, tipo="CC", pista=pista_numero(numero), **extra)
    if len(numero) == 10 and numero[0] not in "12":
        return revision("cc_10_digitos_fuera_de_rango", numero, tipo="CC", pista=pista_numero(numero), **extra)
    if 3 <= len(numero) <= 8 or len(numero) == 10:
        return ok(numero, tipo="CC", **extra)
    return rechazo("longitud_invalida", numero)


def _nip(limpio: str, genero: str | None, fecha_nacimiento: date | None) -> Resultado:
    """NIP de 11 dígitos: AAMMDD de nacimiento y penúltima cifra par (hombre) o impar (mujer)."""
    aa, mm, dd = int(limpio[:2]), int(limpio[2:4]), int(limpio[4:6])
    try:
        nacimiento = date(2000 + aa if aa <= 10 else 1900 + aa, mm, dd)
    except ValueError:
        return revision("nip_fecha_invalida", limpio, tipo="TI")
    sexo = "HOMBRE" if int(limpio[-2]) % 2 == 0 else "MUJER"
    if fecha_nacimiento is not None and fecha_nacimiento != nacimiento:
        return revision("nip_no_coincide_fecha_nacimiento", limpio, tipo="TI")
    if genero in ("HOMBRE", "MUJER") and genero != sexo:
        return revision("nip_no_coincide_genero", limpio, tipo="TI")
    return ok(limpio, tipo="TI", fecha_nacimiento=nacimiento.isoformat(), sexo_nip=sexo)


_ETIQUETA_SINIESTRO = re.compile(r"siniestro|evento|furat|furel", re.IGNORECASE)
_ETIQUETA_OTRO_NUMERO = re.compile(
    r"(?:dictamen|radicad[oa]|expediente|consecutivo|factura|proceso|historia\s+cl[ií]nica|orden|autorizaci[oó]n|"
    r"acta|oficio|resoluci[oó]n|caso|ticket|solicitud)\W{0,4}(?:n[°ºo]\.?|nro\.?|n[uú]m(?:ero)?\.?)?\s*[:#.\-]?\s*$",
    re.IGNORECASE)


def etiqueta_contradice(validador: str, valor: str, cita: str) -> str | None:
    """La etiqueta que acompaña al número en la cita dice que es otro dato: un siniestro rotulado como NIT o cédula."""
    objetivo = clave_documento(valor)
    if validador == "siniestro":
        if any(clave_documento(m.numero) == objetivo for m in menciones(cita)):
            return "numero_con_etiqueta_de_documento"
        digitos = solo_digitos(valor)
        normal = normalizar_numeros(cita)
        posicion = normal.find(digitos) if digitos else -1
        antes = normal[max(0, posicion - 30):posicion] if posicion > 0 else ""
        if antes and _ETIQUETA_OTRO_NUMERO.search(antes) and not _ETIQUETA_SINIESTRO.search(antes):
            return "numero_con_etiqueta_de_otro_dato"
        return None
    if validador in ("documento", "nit"):
        if es_monto(cita, separar_tipo(valor)[1]):
            return "parece_monto"
        rotulados = {clave_documento(m.numero) for m in menciones(cita)}
        digitos = re.sub(r"[^0-9]", "", separar_tipo(valor)[1])
        normal = normalizar_numeros(cita)
        posicion = normal.find(digitos) if digitos else -1
        if objetivo not in rotulados and posicion > 0 and _ETIQUETA_SINIESTRO.search(normal[max(0, posicion - 25):posicion]):
            return "numero_con_etiqueta_de_siniestro"
    return None
