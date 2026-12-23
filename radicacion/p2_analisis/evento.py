from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass

from radicacion.dominio.modelos import Fragmento
from radicacion.p2_analisis.genero import _Afectado, _plano

ACCIDENTE, ENFERMEDAD = "accidente", "enfermedad"
LABORAL, COMUN, DIAGNOSTICO = "laboral", "comun", "diagnostico"
_LABORAL = r"(?:de\s+trabajo|laboral|profesional|de\s+origen\s+(?:laboral|profesional))(?!\w)"
_AT = rf"accidente\s+{_LABORAL}"
_EL = rf"enfermedad\s+{_LABORAL}"
# «EL» suelto es casi siempre el artículo: la sigla solo cuenta junto a «tipo de evento» o a la palabra origen.
_EVENTO = rf"(?:(?P<acc>{_AT}|(?<![\w.])a\.?t(?!\w))|(?P<enf>{_EL}|(?<=origen )e\.?l\.?(?=\s*(?:$|[\n.;:]))))"
_NOMBRADO = re.compile(rf"(?<!\w)(?:(?P<acc>{_AT})|(?P<enf>{_EL}))")
_OPCION = r"(?:accidente|enfermedad)(?:\s+(?:de\s+trabajo|laboral|profesional))?|a\.?t\.?|e\.?[lp]\.?"
_MES = r"(?:enero|febrero|marzo|abril|mayo|junio|julio|agosto|sep?tiembre|octubre|noviembre|diciembre)"
_FECHA = rf"(?:\d{{1,4}}\s?[/.\-]\s?\d{{1,2}}\s?[/.\-]\s?\d{{2,4}}|\d{{1,2}}\s+(?:de\s+)?{_MES})"
_MARCA = r"[☒☑✓✔✗✘■]|(?<!\w)x(?!\w)"

_TIPO_DE_EVENTO = re.compile(
    rf"(?<!\w)(?:tipo\s+(?:de\s+|del\s+)?(?:evento|siniestro|contingencia)|evento\s+(?:reportado|calificado))[\s:.\-|*]{{1,8}}"
    rf"(?P<a>{_OPCION})(?!\w)(?P<ma>[^\w\n]*(?:x(?!\w))?[^\w\n]*)(?:(?P<b>{_OPCION})(?!\w)(?P<mb>[^\w\n]*(?:x(?!\w))?))?")
_ORIGEN = re.compile(rf"(?<!\w)origen\s*(?::|de(?:l)?\s|es\s|como\s|-|\|)?\s*(?:una?\s+|la\s+)?{_EVENTO}")
_FECHA_DEL_ACCIDENTE = re.compile(rf"fecha\s+(?:de\s+|del\s+)?(?:ocurrencia\s+(?:de\s+|del\s+)?)?(?:accidente|at)(?:\s+{_LABORAL})?[\s:|.\-*]{{1,6}}{_FECHA}")
_CON_FECHA_O_NUMERO = re.compile(
    rf"(?<!\w){_EVENTO}[\s:,.()\-°]{{0,4}}(?:\([a-z.]{{2,4}}\)\s*)?(?:(?!no\s+(?:es|fue)\b|llam|marq|tel|cel|linea)[a-z°º]{{1,14}}[\s:.,]{{1,3}}){{0,5}}?"
    rf"(?:{_FECHA}|(?<!\d)\d{{7,15}}(?!\d))")
_CAUSA = re.compile(
    rf"(?:derivad[oa]s?\s+de(?:l)?|consecuencia\s+de(?:l)?|(?:a|por)\s+causa\s+de(?:l)?|secuelas\s+de(?:l)?|incapacidad\s+por"
    rf"|relacionad[oa]s?\s+con|(?<!\w)mi|sufri(?:o|do|r)?|calificad[oa]s?\s+como)\s+(?:e?l\s+|la\s+|una?\s+|mi\s+|su\s+|presunt[oa]\s+)?{_EVENTO}")
_ROTULOS = (_ORIGEN, _CON_FECHA_O_NUMERO, _CAUSA)

_OTRA_OPCION_DESPUES = re.compile(r"[\s)(]*(?:\((?:at|el|ep)\)\s*)?(?:o|y|u|e|y/o|/|,|-|\|)\s*(?:(?:de|la|el|un|una|presunta)\s+)?(?:accidente|enfermedad|a\.?t(?!\w)|e\.?[lp](?!\w)|pcl(?!\w)|\w+\s+(?:o|y)\s+(?:accidente|enfermedad))")
_OTRA_OPCION_ANTES = re.compile(r"(?:(?:accidente|enfermedad)\w*(?:\s+\w+){0,4}|(?<!\w)(?:at|e[lp]))\s*(?:\([a-z]{2}\)\s*)?(?:o|y|u|e|y/o|/|,|-|\|)\s*(?:(?:de|la|el|un|una)\s+)?$")
_NIEGA_ANTES = re.compile(r"(?<!\w)(?:no|niega|niegan|sin|descarta\w*|tampoco|ni|ningun|desvirtu\w+)\W+(?:(?!pero\b|sino\b)\w+\W+){0,4}$")
_NIEGA_DESPUES = re.compile(r"\W{0,4}(?:niega|negativo|ningun[oa]?|no(?:\s+(?:refiere|aplica|presenta|reporta))?\s*(?:$|[\n.,;|])|n/a)")
_ANTECEDENTE = re.compile(r"(?<!\w)antecedentes?\W+(?:\w+\W+){0,5}$")
_GENERAL = re.compile(
    r"(?<!\w)(?:en\s+caso\s+de|caso\s+de|prevencion\s+de(?:l)?|riesgos?\s+de|concepto\s+de|definicion\s+de|se\s+entiende\s+(?:por|como)|celular"
    r"|linea|llam[ea]\w*|marque|articulo\s+\d+\W+(?:\w+\W+)?|es|un\s+posible|posible|si\s+(?:es|fue|se\s+trata\s+de)|copia\s+del?|formato\s+\w*|(?:reporte|informe|investigacion)\s+de(?:l)?|de\s+un\s+presunto)"
    r"\W+(?:(?:un|una|el|la)\s+)?(?:\S+\s+){0,1}$")
_LINEA_TELEFONICA = re.compile(r"(?:celular|linea|llam[ea]\w*|marque)\W+(?:\S+\s+){0,4}$")
_EN_ABSTRACTO = re.compile(r"(?<!\w)(?:caso|prevencion|riesgos?|definicion)\s+de(?:l)?\s+(?:(?:un|una|el|la)\s+)?$")
_DEFINICION = re.compile(r"\W{0,4}(?:es\s+enfermedad|la\s+contraida|todo\s+suceso|aquell[oa])")
_ORIGEN_COMUN = re.compile(r"(?:accidente|enfermedad|patologia|evento|origen)\w*\W+(?:\w+\W+){0,3}(?:comun|general)(?!\w)")
_ENFERMEDAD_COMUN = re.compile(r"(?<!\w)origen\W+(?:\w+\W+){0,2}?enfermedad\s+(?:comun|general)(?!\w)|(?<!\w)enfermedad\s+de\s+origen\s+comun(?!\w)")
_SIGLA_AT = re.compile(r"(?<!\w)A\.?T(?!\w)")
_SIGLA_EN_PLANO = re.compile(r"(?<!\w)a\.?t\.?(?!\w)")
_NOMBRE_SOLO = re.compile(r"(?<!\w)(?:accidente|enfermedad)(?!\w)")
_VENTAJA = 5


@dataclass(frozen=True)
class EventoHallado:
    tipo: str
    firme: bool
    fragmento: Fragmento
    cita: str
    marcado: bool = False


def clase_de_cita(cita: str) -> str:
    """Qué respalda una cita: un evento, uno de origen común (no dice cuál es el de la solicitud) o solo un diagnóstico."""
    plano = _plano(cita or "")
    if _NOMBRADO.search(plano) or _SIGLA_AT.search(cita or ""):
        return LABORAL
    if _ORIGEN_COMUN.search(plano):
        return COMUN
    return LABORAL if _NOMBRE_SOLO.search(plano) else DIAGNOSTICO


def _tipo(palabra: str) -> str:
    return ACCIDENTE if palabra.startswith("a") else ENFERMEDAD


def _descartado(plano: str, inicio: int, fin: int, firme: bool) -> bool:
    antes, despues = plano[max(0, inicio - 70):inicio], plano[fin:fin + 45]
    # Una frase que une las dos opciones no dice cuál es, y un antecedente es otro evento.
    if any(p.match(despues) for p in (_OTRA_OPCION_DESPUES, _NIEGA_DESPUES, _DEFINICION)):
        return True
    patrones = (_OTRA_OPCION_ANTES, _NIEGA_ANTES, _ANTECEDENTE, _EN_ABSTRACTO if firme else _GENERAL)
    return any(p.search(antes) for p in patrones)


def _en(plano: str) -> Iterator[tuple[str, bool, int, int, bool]]:
    for m in _TIPO_DE_EVENTO.finditer(plano):
        if not m["b"]:
            if not _OTRA_OPCION_DESPUES.match(plano[m.end("a"):m.end("a") + 45]):
                yield _tipo(m["a"]), True, m.start(), m.end("a"), False
            continue
        a, b = (bool(re.search(_MARCA, m[g] or "")) for g in ("ma", "mb"))
        if a != b and _tipo(m["a"]) != _tipo(m["b"]):
            yield _tipo(m["a"] if a else m["b"]), True, m.start(), m.end(), True
    for m in _FECHA_DEL_ACCIDENTE.finditer(plano):
        if not _ANTECEDENTE.search(plano[max(0, m.start() - 70):m.start()]):
            yield ACCIDENTE, True, m.start(), m.end(), False
    for patron in _ROTULOS:
        for m in patron.finditer(plano):
            grupo = "acc" if m["acc"] else "enf"
            if not _descartado(plano, m.start(grupo) if patron is _CON_FECHA_O_NUMERO else m.start(), m.end(grupo), True) \
                    and not _LINEA_TELEFONICA.search(plano[max(0, m.start() - 50):m.start()]):
                yield (ACCIDENTE if m["acc"] else ENFERMEDAD), True, m.start(), m.end(), False
    for m in _NOMBRADO.finditer(plano):
        if not _descartado(plano, m.start(), m.end(), False):
            yield (ACCIDENTE if m["acc"] else ENFERMEDAD), False, m.start(), m.end(), False


def _paginas_propias(fragmentos: list[Fragmento], nombre: str | None, documento: str | None) -> set[tuple[str, int | None]]:
    """Las páginas que nombran al afectado o traen su documento; todas si aún no se sabe quién es."""
    afectado = _Afectado(nombre, documento)
    conocido = bool(afectado.palabras) or len(afectado.documento) >= 5
    paginas: dict[tuple[str, int | None], str] = {}
    for f in fragmentos:
        paginas[f.documento_id, f.pagina] = f"{paginas.get((f.documento_id, f.pagina), '')}\n{f.texto}"
    return {p for p, texto in paginas.items() if not conocido or afectado.esta_en(texto)}


def enfermedad_comun_en_textos(fragmentos: Iterable[Fragmento], nombre: str | None, documento: str | None) -> bool:
    fragmentos = list(fragmentos)
    propias = _paginas_propias(fragmentos, nombre, documento)
    return any((f.documento_id, f.pagina) in propias and _ENFERMEDAD_COMUN.search(_plano(f.texto)) for f in fragmentos)


def evento_en_textos(fragmentos: Iterable[Fragmento], nombre: str | None, documento: str | None,
                     en_el_mensaje: Callable[[Fragmento, int], bool]) -> list[EventoHallado]:
    """El evento que la solicitud dice del afectado, uno por tipo: dos significa que no se puede decidir."""
    fragmentos = list(fragmentos)
    propias = _paginas_propias(fragmentos, nombre, documento)
    suyos = {doc for doc, _ in propias}
    mensaje: list[EventoHallado] = []
    en_su_pagina: list[EventoHallado] = []
    en_su_documento: list[EventoHallado] = []
    for f in fragmentos:
        plano = _plano(f.texto)
        for tipo, firme, inicio, fin, marcado in _en(plano):
            if _SIGLA_EN_PLANO.search(plano[inicio:fin]) and not _NOMBRE_SOLO.search(plano[inicio:fin]) \
                    and not _SIGLA_AT.search(f.texto[inicio:fin]):
                continue  # «at» en minúsculas no es la sigla
            hallado = EventoHallado(tipo, firme, f, f.texto[inicio:fin].strip(), marcado)
            if en_el_mensaje(f, inicio):
                mensaje.append(hallado)
            elif (f.documento_id, f.pagina) in propias:
                en_su_pagina.append(hallado)
            elif f.documento_id in suyos:
                en_su_documento.append(hallado)
    anexos = en_su_pagina + en_su_documento
    # Lo que pide el mensaje es el evento de esta solicitud; los anexos pueden traer otros de antes.
    for grupo in ([h for h in mensaje if h.firme], [h for h in anexos if h.firme], mensaje, en_su_pagina, en_su_documento):
        if grupo:
            return _por_tipo(grupo)
    return []


def _por_tipo(hallados: list[EventoHallado]) -> list[EventoHallado]:
    grupos: dict[str, list[EventoHallado]] = {}
    for h in hallados:
        grupos.setdefault(h.tipo, []).append(h)
    orden = sorted(grupos.values(), key=len, reverse=True)
    if len(orden) == 2 and len(orden[0]) >= _VENTAJA * len(orden[1]) and not any(h.firme for h in orden[1]):
        orden = orden[:1]
    return [min(g, key=lambda h: h.fragmento.requiere_revision) for g in orden]
