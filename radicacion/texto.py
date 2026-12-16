"""Primitivas de texto compartidas. Única implementación de plegado, espacios, dígitos y fechas."""
from __future__ import annotations

import re
import unicodedata
from datetime import date

MESES = {
    "enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6, "julio": 7, "agosto": 8,
    "septiembre": 9, "setiembre": 9, "octubre": 10, "noviembre": 11, "diciembre": 12,
}
MESES_ABREVIADOS = {
    "ene": 1, "feb": 2, "mar": 3, "abr": 4, "may": 5, "jun": 6, "jul": 7, "ago": 8,
    "sep": 9, "sept": 9, "set": 9, "oct": 10, "nov": 11, "dic": 12,
}
_MESES_TODOS = MESES | MESES_ABREVIADOS
_MES = "(?P<mes>" + "|".join(sorted(_MESES_TODOS, key=len, reverse=True)) + r")\.?(?![a-z])"
_DIGITO = re.compile(r"\d")
_FECHAS = (
    re.compile(r"(?<!\d)(?<!\d\.)(?P<d>\d{1,2})(?P<s>[/.-])(?P<m>\d{1,2})(?P=s)(?P<a>\d{4})(?!\d)(?!\.\d)"),
    re.compile(r"(?<!\d)(?P<a>\d{4})-(?P<m>\d{1,2})-(?P<d>\d{1,2})(?!\d)"),
    re.compile(r"(?<!\d)(?<!\d\.)(?P<d>\d{1,2})\s*[°o]?(?:\s+de\s+|\s*[-/.]\s*|\s+)" + _MES
               + r"(?:\s+del?\s+|\s*[-/.]\s*|\s*,?\s+)(?P<a>\d{4})(?!\d)"),
    re.compile(r"(?<![a-z])" + _MES + r"\s+(?P<d>\d{1,2})\s*[°o]?\s*(?:,\s*|\s+del?\s+|\s+)(?P<a>\d{4})(?!\d)"),
)


def _plegar_caracter(c: str) -> str:
    compatible = unicodedata.normalize("NFKC", c)
    base = compatible if len(compatible) == 1 else c
    return unicodedata.normalize("NFD", base)[0].lower()[0]


class _TablaPlegado(dict):
    def __missing__(self, codigo: int) -> str:
        plegado = _plegar_caracter(chr(codigo))
        if len(self) < _MAX_TABLA:
            self[codigo] = plegado
        return plegado


_MAX_TABLA = 65_536
_TABLA_PLEGADO = _TablaPlegado()


_NO_ASCII = re.compile(r"[^\x00-\x7f]")


def _plegar_coincidencia(m: re.Match[str]) -> str:
    return _TABLA_PLEGADO[ord(m.group(0))]


def plegar(texto: str) -> str:
    """Minúsculas, sin tildes y con caracteres de compatibilidad resueltos (１ → 1)."""
    if texto.isascii():
        return texto.lower()
    if len(texto.encode("utf-8", "surrogatepass")) - len(texto) < len(texto) // 4:
        return _NO_ASCII.sub(_plegar_coincidencia, texto).lower()
    return texto.translate(_TABLA_PLEGADO)


_PROPIOS_1252 = "\u0152\u0153\u0160\u0161\u0178\u017d\u017e\u0192\u02c6\u02dc\u2013-\u203a\u20ac\u2122"
_SIGUE = rf"[\u0080-\u00bf{_PROPIOS_1252}]"
_SECUENCIA_UTF8 = re.compile(rf"[\u00c2\u00c3\u00c5\u00c6\u00cb]{_SIGUE}|\u00e2{_SIGUE}{_SIGUE}")
_REPARABLE = re.compile(rf"[\u0080-\u00ff{_PROPIOS_1252}\u2010-\u2044]")
_VECES_CODIFICADO = 3


def _byte_original(c: str) -> bytes:
    try:
        return c.encode("cp1252")
    except UnicodeEncodeError:
        return c.encode("latin-1")


def _decodificar_secuencia(m: re.Match[str]) -> str:
    try:
        letra = b"".join(_byte_original(c) for c in m.group(0)).decode("utf-8")
    except UnicodeError:
        return m.group(0)
    return letra if _REPARABLE.fullmatch(letra) else m.group(0)


def reparar_codificacion(texto: str) -> str:
    """Letras en UTF-8 leídas como Windows-1252 («informaciÃ³n» → «información»). Lo que no vuelve exacto no se toca."""
    for _ in range(_VECES_CODIFICADO):
        reparado = _SECUENCIA_UTF8.sub(_decodificar_secuencia, texto)
        if reparado == texto:
            break
        texto = reparado
    return texto


def colapsar_espacios(texto: str) -> str:
    """Cada tramo de espacios en blanco (`str.isspace`, la misma clase que usa `re`) como un espacio, sin bordes."""
    return " ".join(texto.split())


def solo_digitos(texto: str) -> str:
    return "".join(c for c in texto if c.isdigit())


def buscar_fechas(texto: str) -> list[tuple[date, int, int]]:
    """Fechas válidas con su posición: dd/mm/aaaa."""
    plano = plegar(texto)
    if not _DIGITO.search(plano):
        return []
    halladas: list[tuple[date, int, int]] = []
    for patron in _FECHAS:
        for m in patron.finditer(plano):
            if any(m.start() < fin and inicio < m.end() for _, inicio, fin in halladas):
                continue
            mes = _MESES_TODOS[m.group("mes")] if "mes" in patron.groupindex else int(m.group("m"))
            try:
                halladas.append((date(int(m.group("a")), mes, int(m.group("d"))), m.start(), m.end()))
            except ValueError:
                continue
    return sorted(halladas, key=lambda h: h[1])


def fechas_en(texto: str) -> list[date]:
    return [f for f, _, _ in buscar_fechas(texto)]
