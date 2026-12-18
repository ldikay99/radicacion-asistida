from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

import phonenumbers
import yaml

from radicacion.campos.resultado import Resultado, ok, rechazo, revision
from radicacion.texto import colapsar_espacios, plegar, solo_digitos

RUTA_PROPIOS = Path(__file__).parent / "catalogos" / "propios.yaml"
RUTA_PALABRAS = Path(__file__).parent / "catalogos" / "palabras.yaml"
LONGITUD_TELEFONO_SGDEA = 10

_CORREO = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}")
_ARROBA_OCR = re.compile(r"\s*(?:\(a\)|\[a\]|©)\s*", re.IGNORECASE)
_NO_RESPONDER = re.compile(r"^(?:no-?reply|no-?responder|noresponder|donotreply)", re.IGNORECASE)
_SEPARADORES_LOCAL = re.compile(r"[._\-]")
_SECUENCIAS = ("01234567890", "9876543210")
_PAIS = re.compile(r"(?:00)?57(?=\d{8})")
_CELULAR = re.compile(r"(?:03|0)?(3\d{9})")
_FIJO = re.compile(r"(?:0[3579]?)?(60[124-8][2-9]\d{6})")
_FIJO_ANTIGUO = re.compile(r"(?:0[3579]?)?([124-8])([2-9]\d{6})")
_REGIONES = {"1": ("11", "25"), "2": ("76", "19", "52"), "4": ("05", "23", "27"), "5": ("08", "13", "47", "20", "44", "70"),
             "6": ("66", "63", "17"), "7": ("81", "68", "54"),
             "8": ("18", "97", "95", "99", "86", "91", "94", "85", "50", "15", "88", "73", "41")}
_REGION_POR_DEPARTAMENTO = {d: region for region, departamentos in _REGIONES.items() for d in departamentos}
_ROTULO_TELEFONO = re.compile(r"(?i)\b(?:tel[eé]fonos?|telefax|tels?|tlf|celular(?:es)?|cel|m[oó]vil(?:es)?|whats?app|pbx|fijo"
                              r"|contacto|n[uú]mero|nro|no)\b[\s.:]*")
_O_POR_CERO = re.compile(r"(?<=[\dOo])[Oo](?=[\dOo])")
_VARIOS = re.compile(r"[/;,|]|\s+-+\s+|\s+[yo]\s+|(?<=\d{7})-(?=\(?\d{3})")
_EXTENSION = re.compile(r"(?i)ext")
REVISIONES_DE_FORMA = frozenset({"fijo_sin_indicativo", "sin_numeracion", "predio_sin_nomenclatura",
                                 "nomenclatura_no_reconocida"})
_CLASES = {phonenumbers.PhoneNumberType.MOBILE: "celular", phonenumbers.PhoneNumberType.FIXED_LINE: "fijo",
           phonenumbers.PhoneNumberType.FIXED_LINE_OR_MOBILE: "fijo", phonenumbers.PhoneNumberType.TOLL_FREE: "linea_gratuita"}

_VIAS = {
    "CL": ("CALLE", "CLL", "CL", "C"),
    "KR": ("CARRERA", "CRA", "KRA", "KR", "CR", "K"),
    "AC": ("AC",),
    "AK": ("AK",),
    "AV": ("AVENIDA", "AV", "AVDA"),
    "DG": ("DIAGONAL", "DIAG", "DG", "D"),
    "TV": ("TRANSVERSAL", "TRANSV", "TV", "TR", "T"),
}
_VIA_POR_TEXTO = {variante: codigo for codigo, variantes in _VIAS.items() for variante in variantes}
VIAS = tuple(_VIA_POR_TEXTO)
_CUADRANTES = {"SUR": "S", "NORTE": "N", "ESTE": "E", "ORIENTE": "E", "OESTE": "W", "OCCIDENTE": "W"}
_COMPLEMENTOS = {
    "APARTAMENTO": "AP", "APTO": "AP", "APT": "AP", "BLOQUE": "BQ", "BODEGA": "BG", "CASA": "CA", "CS": "CA",
    "CONJUNTO": "CO", "EDIFICIO": "ED", "ESQUINA": "EQ", "ETAPA": "ET", "INTERIOR": "IN", "INT": "IN",
    "LOCAL": "LC", "LOTE": "LT", "MANZANA": "MZ", "MZA": "MZ", "PISO": "PI", "PLANTA": "PL", "UNIDAD": "UN",
    "BARRIO": "BR", "BRR": "BR", "URBANIZACION": "UR", "URB": "UR",
}
_GUIONES = str.maketrans({c: "-" for c in "\u2010\u2011\u2012\u2013\u2014\u2015\u2212"})
_PEGADO = re.compile(r"\b(CALLE|CLL|CL|CARRERA|CRA|KRA|KR|CR|AVENIDA|AVDA|AV|AC|AK|DIAGONAL|DIAG|DG|TRANSVERSAL|TRANSV|TV"
                     r"|MANZANA|MZA|MZ|CASA|CS|LOTE|LT|KILOMETRO|KM)(?=\d)")
_NUMERO_PEGADO = re.compile(r"\b(?:NRO|NO|N)\.?(?=\d)")
_MANZANA = re.compile(r"(?:^| )MZ [0-9A-Z]{1,4}(?: [A-Z])? (?:CA|LT|AP|IN|BQ|LC) [0-9A-Z]{1,5}(?: |$)")
_PREDIO = re.compile(r"(?:^| )(?:MZ|CA|LT|BR|UR|CO|ET|BQ)(?: |$)")
_RURAL = re.compile(r"\b(VEREDA|VDA|FINCA|KM|KILOMETRO|CORREGIMIENTO|HACIENDA|PARCELA|SECTOR|CASERIO|INSPECCION)\b")
_ESTRUCTURA = re.compile(
    r"^(?P<via>CL|KR|AC|AK|AV|DG|TV) \d{1,3}[A-Z]?(?: BIS)?(?: [A-Z])?(?: [SNEW])?"
    r" \d{1,3}[A-Z]?(?: BIS)?(?: [A-Z])? \d{1,3}(?: [SNEW])?(?: .+)?$")


@lru_cache(maxsize=1)
def _relleno_correo() -> dict[str, frozenset[str]]:
    datos = yaml.safe_load(RUTA_PALABRAS.read_text(encoding="utf-8")) or {}
    return {parte: frozenset(_SEPARADORES_LOCAL.sub("", plegar(str(v))) for v in datos.get(f"correo_relleno_{parte}") or [])
            for parte in ("local", "dominio")}


def es_correo_de_relleno(correo: str) -> bool:
    """Parte local o dominio que no identifican un buzón ('no@', 'sin.correo@', 'xxx@', 'ana@ninguno.com')."""
    return _dominio_de_relleno(correo) or _local_de_relleno(correo)


def _dominio_de_relleno(correo: str) -> bool:
    dominio = correo.lower().partition("@")[2]
    return _SEPARADORES_LOCAL.sub("", dominio.split(".", 1)[0]) in _relleno_correo()["dominio"]


def _local_de_relleno(correo: str) -> bool:
    clave = _SEPARADORES_LOCAL.sub("", correo.lower().partition("@")[0])
    return not clave or (len(clave) > 1 and len(set(clave)) == 1) or clave in _relleno_correo()["local"]


def es_dominio_propio(correo: str) -> bool:
    dominio = correo.lower().rpartition("@")[2]
    return any(dominio == d or dominio.endswith("." + d) for d in propios()["dominios_correo"])


@lru_cache(maxsize=1)
def _dominios_publicos() -> frozenset[str]:
    datos = yaml.safe_load(RUTA_PALABRAS.read_text(encoding="utf-8")) or {}
    return frozenset(str(d).strip().lower() for d in datos.get("correo_dominios_publicos") or [])


def dominio(correo: str | None) -> str | None:
    """Dominio del correo en minúsculas (None si no es un correo)."""
    local, arroba, resto = (correo or "").strip().lower().rpartition("@")
    return resto if arroba and local and "." in resto else None


def es_dominio_publico(correo: str) -> bool:
    return dominio(correo) in _dominios_publicos()


def mismo_dominio(correo_a: str | None, correo_b: str | None) -> bool | None:
    a, b = dominio(correo_a), dominio(correo_b)
    if not a or not b or any(es_dominio_publico(c) or es_dominio_propio(c) for c in (correo_a, correo_b)):
        return None
    return a == b or a.endswith("." + b) or b.endswith("." + a)


_SUFIJOS_DE_DOMINIO = frozenset({"com", "org", "net", "gov", "gob", "edu", "mil", "int", "info", "biz", "co"})


def _raiz(dominio_correo: str) -> str:
    partes = dominio_correo.split(".")[:-1]
    while len(partes) > 1 and partes[-1] in _SUFIJOS_DE_DOMINIO:
        partes.pop()
    return partes[-1] if partes else ""


def misma_raiz(correo_a: str | None, correo_b: str | None) -> bool:
    if mismo_dominio(correo_a, correo_b) is None:
        return False
    a, b = _raiz(dominio(correo_a)), _raiz(dominio(correo_b))
    return len(a) >= 3 and a == b


def validar_correo(valor: str, persona: bool = False) -> Resultado:
    """Forma práctica (no RFC completa) y límites de longitud."""
    texto = valor.strip()
    corregido = _ARROBA_OCR.sub("@", texto) if "@" not in texto else texto
    corregido = re.sub(r"\s*([@.])\s*", r"\1", corregido).lower()
    if not _CORREO.fullmatch(corregido):
        return rechazo("formato_invalido")
    local, _, dominio = corregido.partition("@")
    if len(local) > 64 or len(dominio) > 255 or len(corregido) > 254:
        return rechazo("longitud_invalida")
    if _dominio_de_relleno(corregido):
        return rechazo("correo_de_relleno", corregido)
    if _local_de_relleno(corregido):
        return revision("correo_de_relleno", corregido)
    propio = es_dominio_propio(corregido)
    if propio and persona:
        return rechazo("correo_de_la_entidad", corregido)
    if propio:
        return ok(corregido, dominio_propio="si")
    if corregido != texto.lower():
        return revision("corregido_ocr", corregido)
    if _NO_RESPONDER.match(local):
        return revision("buzon_no_responder", corregido)
    return ok(corregido)


@lru_cache(maxsize=1)
def propios() -> dict[str, frozenset[str]]:
    datos = yaml.safe_load(RUTA_PROPIOS.read_text(encoding="utf-8")) or {}
    return {"nits": frozenset(solo_digitos(str(n)) for n in datos.get("nits") or []),
            "nombres": frozenset(str(n).strip() for n in datos.get("nombres") or [] if str(n).strip()),
            "telefonos": frozenset(solo_digitos(str(t)) for t in datos.get("telefonos") or []),
            "dominios_correo": frozenset(str(d).strip().lower().lstrip("@.") for d in datos.get("dominios_correo") or []
                                         if str(d).strip())}


def es_telefono_de_relleno(digitos: str) -> bool:
    """Un solo dígito repetido ('3333333333', '0000000') o una secuencia ('1234567', '9876543210')."""
    return bool(digitos) and (len(set(digitos)) == 1 or (len(digitos) >= 7 and any(digitos in s for s in _SECUENCIAS)))


def validar_telefono(valor: str) -> Resultado:
    texto = _ROTULO_TELEFONO.sub("", valor.strip()).strip()
    corregido = _O_POR_CERO.sub("0", texto)
    resultado = _un_telefono(corregido)
    if resultado.severidad == "rechazo" and resultado.motivo not in ("telefono_de_relleno", "telefono_propio"):
        partes = [_un_telefono(p.strip()) for p in _VARIOS.split(corregido) if len(solo_digitos(p)) >= 7]
        validas = [p for p in partes if p.utilizable]
        if validas:
            resultado = next((p for p in validas if p.detalle.get("clase") == "celular"),
                             next((p for p in validas if p.valido), validas[0]))
    if corregido != texto and resultado.valido:
        return revision("corregido_ocr", resultado.normalizado, **resultado.detalle)
    return resultado


def completar_indicativo(numero: str, departamento: str | None) -> str | None:
    """Fijo de 7 dígitos + departamento (código DIVIPOLA) → número vigente de 10 dígitos."""
    region = _REGION_POR_DEPARTAMENTO.get(departamento or "")
    return f"60{region}{numero}" if region and re.fullmatch(r"[2-9]\d{6}", numero) else None


def mismo_telefono(a: str, b: str) -> bool:
    """El mismo número escrito con la numeración de antes o con la vigente ('5550123' y '6015550123')."""
    a, b = (validar_telefono(x).normalizado or solo_digitos(x) for x in (a, b))
    corto, largo = sorted((a, b), key=len)
    return bool(corto) and (a == b or (len(corto) == 7 and len(largo) == 10 and largo.startswith("60") and largo.endswith(corto)))


def _un_telefono(texto: str) -> Resultado:
    if re.search(r"[A-Za-z]", re.sub(r"(?i)ext(?:ensi[oó]n)?\.?:?", "", texto)):
        return rechazo("caracteres_no_numericos")
    digitos = solo_digitos(_EXTENSION.split(texto)[0])
    if not digitos:
        return rechazo("vacio")
    if es_telefono_de_relleno(digitos):
        return rechazo("telefono_de_relleno", digitos)
    nacional = None
    if not texto.startswith("+") or digitos.startswith("57"):
        nacional = _PAIS.sub("", digitos, count=1) if _PAIS.match(digitos) else digitos
    antiguo = _FIJO_ANTIGUO.fullmatch(nacional) if nacional else None
    vigente = (_CELULAR.fullmatch(nacional) or _FIJO.fullmatch(nacional)) if nacional else None
    if vigente or antiguo:
        numero = vigente[1] if vigente else f"60{antiguo[1]}{antiguo[2]}"
        if antiguo and not vigente and re.fullmatch(r"\d{8}", texto):
            return revision("indicativo_antiguo", numero, clase="fijo")
        return _nacional(numero, texto, antiguo=not vigente)
    try:
        numero = phonenumbers.parse(texto, "CO")
    except phonenumbers.NumberParseException:
        return rechazo("formato_invalido", digitos)
    nacional = phonenumbers.national_significant_number(numero)
    extra = {"extension": numero.extension} if numero.extension else {}
    if es_telefono_de_relleno(nacional):
        return rechazo("telefono_de_relleno", nacional)
    if nacional in propios()["telefonos"]:
        return rechazo("telefono_propio", nacional)
    if numero.country_code != 57:
        completo = f"{numero.country_code}{nacional}"
        if len(completo) > LONGITUD_TELEFONO_SGDEA:
            extra["longitud_sgdea"] = "excedida"
        return revision("telefono_extranjero", f"+{completo}", **extra)
    if not phonenumbers.is_valid_number(numero):
        if len(nacional) == 7 and nacional[0] not in "01":
            return revision("fijo_sin_indicativo", nacional, clase="fijo", **extra)
        return rechazo("fuera_del_plan_de_numeracion", nacional)
    clase = _CLASES.get(phonenumbers.number_type(numero), "otro")
    if clase in ("linea_gratuita", "otro"):
        return revision(clase, nacional, clase=clase, **extra)
    return ok(nacional, clase=clase, **extra)


def _nacional(numero: str, texto: str, antiguo: bool) -> Resultado:
    if es_telefono_de_relleno(numero):
        return rechazo("telefono_de_relleno", numero)
    if numero in propios()["telefonos"]:
        return rechazo("telefono_propio", numero)
    extra = {"clase": "celular" if numero[0] == "3" else "fijo"}
    extension = solo_digitos("".join(_EXTENSION.split(texto)[1:]))
    if extension:
        extra["extension"] = extension
    if antiguo:
        extra["indicativo_antiguo"] = "si"
    if numero[0] == "3" and not phonenumbers.is_valid_number(phonenumbers.parse(numero, "CO")):
        extra["prefijo_en_plan"] = "no"
    return ok(numero, **extra)


def normalizar_direccion(valor: str) -> str:
    """'Carrera 87B No. 19A-21 Interior 1 Apartamento 304' → 'KR 87B 19A 21 IN 1 AP 304'."""
    texto = plegar(valor.translate(_GUIONES)).upper()
    texto = _PEGADO.sub(r"\1 ", _NUMERO_PEGADO.sub(" ", texto))
    texto = re.sub(r"\b(?:NO|NRO|N°|NUM|NUMERO)\b\.?|#|N°", " ", texto)
    texto = re.sub(r"(?<=\d)\s*([A-Z])\b(?!\.)", r"\1", re.sub(r"[.,;:]", " ", texto.replace("-", " ")))
    tokens = colapsar_espacios(texto).split(" ")
    if len(tokens) > 1 and _VIA_POR_TEXTO.get(tokens[0]) == "AV" and _VIA_POR_TEXTO.get(tokens[1]) in ("CL", "KR"):
        tokens = ["AC" if _VIA_POR_TEXTO[tokens[1]] == "CL" else "AK", *tokens[2:]]
    via = [_VIA_POR_TEXTO.get(tokens[0]) or _COMPLEMENTOS.get(tokens[0]) or tokens[0]] if tokens else []
    resto = [_CUADRANTES.get(t) or _COMPLEMENTOS.get(t) or t for t in tokens[1:]]
    return " ".join(via + resto)


def validar_direccion(valor: str) -> Resultado:
    """Urbana: vía, número, generadora y placa, o manzana con casa, lote o apartamento ('MZ 9 CA 9')."""
    if not valor or not valor.strip():
        return rechazo("vacio")
    escrita = colapsar_espacios(valor).strip()
    normalizada = normalizar_direccion(valor)
    if len(escrita) > 200:
        return revision("longitud_mayor_a_200", escrita, normalizada=normalizada)
    if _RURAL.search(normalizada):
        return ok(escrita, rural="si", normalizada=normalizada)
    if _ESTRUCTURA.match(normalizada):
        return ok(escrita, rural="no", normalizada=normalizada)
    if _MANZANA.search(normalizada):
        return ok(escrita, rural="no", forma="manzana", normalizada=normalizada)
    if not re.search(r"\d", normalizada):
        return revision("sin_numeracion", escrita, normalizada=normalizada)
    if _PREDIO.search(normalizada):
        return revision("predio_sin_nomenclatura", escrita, normalizada=normalizada)
    return revision("nomenclatura_no_reconocida", escrita, normalizada=normalizada)
