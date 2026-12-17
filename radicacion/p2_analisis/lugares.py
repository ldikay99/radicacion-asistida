"""El municipio escrito junto a una dirección ('Calle 10 No. 20-30, Cali')."""
from __future__ import annotations

import re

from radicacion.campos import divipola, validar

_VENTANA = 60
_SEGMENTOS = 3
_PALABRAS_MAX = 4
_SEPARADOR = re.compile(r"[,;|]|\s[-–—]\s")
_FRASE = re.compile(r"[^\W\d_][\w.]*(?:[ \t]+[^\W\d_][\w.]*)*")
_PALABRA = re.compile(r"[^\W\d_][\w.]*")
_CODIGO = re.compile(r"\d{5}")


def municipios_de(departamento: str) -> list[str]:
    return [c for c, m in divipola._cargar().municipios.items() if m.departamento == departamento]


def lugar_junto(linea: str, inicio: int, fin: int, departamento: str | None = None) -> tuple[str, str, str] | None:
    """(código, texto como está escrito, valor) del único municipio junto a la dirección; None si no hay o es dudoso."""
    ultimo = [m.end() for m in re.finditer(r"\d", linea[inicio:fin])]
    desde = inicio + ultimo[-1] if ultimo else fin
    for zona, antes in ((linea[desde:fin + _VENTANA], False), (linea[max(0, inicio - _VENTANA):inicio], True)):
        hallados = _en_la_zona(zona, antes, departamento)
        if hallados is None:
            return None
        if hallados:
            codigo, (escrito, valor) = next(iter(hallados.items()))
            return codigo, escrito, valor
    return None


def _en_la_zona(zona: str, antes: bool, departamento: str | None) -> dict[str, tuple[str, str]] | None:
    """Municipios de la zona por código; {} si no hay ninguno y None si hay más de uno o uno ambiguo."""
    partes = _SEPARADOR.split(zona)
    if antes:
        partes.reverse()
    contexto = {"departamento": departamento} if departamento else {}
    lugares: dict[str, tuple[str, str]] = {}
    homonimos: list[str] = []
    departamentos: set[str] = set()
    for parte in partes[:_SEGMENTOS]:
        frases = _FRASE.findall(parte.rpartition(":")[2] if antes else parte.partition(":")[0])
        if frases:
            _leer(frases[-1 if antes else 0], antes, contexto, lugares, homonimos, departamentos)
        if ":" in parte:
            break
    if len(set(homonimos)) > 1 or (homonimos and lugares) \
            or any(d != c[:2] for c in lugares for d in departamentos):
        return None
    if homonimos:
        resuelto = validar("municipio", homonimos[0], {"departamento": next(iter(departamentos))}) \
            if len(departamentos) == 1 else None
        if resuelto is None or not resuelto.valido or not _CODIGO.fullmatch(resuelto.normalizado or ""):
            return None
        return {resuelto.normalizado: (homonimos[0], resuelto.normalizado)}
    return lugares if len(lugares) == 1 else (None if lugares else {})


def _leer(frase: str, antes: bool, contexto: dict[str, str], lugares: dict[str, tuple[str, str]],
          homonimos: list[str], departamentos: set[str]) -> None:
    palabras = list(_PALABRA.finditer(frase))
    for n in range(min(_PALABRAS_MAX, len(palabras)), 0, -1):
        tramo = palabras[-n:] if antes else palabras[:n]
        escrito = frase[tramo[0].start():tramo[-1].end()].rstrip(".,")
        departamento = validar("departamento", escrito)
        if (lugares or homonimos) and departamento.valido:
            departamentos.add(departamento.normalizado or "")
            return
        municipio = validar("municipio", escrito, contexto)
        if municipio.valido and _CODIGO.fullmatch(municipio.normalizado or ""):
            lugares.setdefault(municipio.normalizado or "", (escrito, escrito))
            return
        if municipio.motivo == "municipio_homonimo":
            homonimos.append(escrito)
            return
        if departamento.valido:
            departamentos.add(departamento.normalizado or "")
            return
