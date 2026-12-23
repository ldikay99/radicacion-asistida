from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from radicacion.campos.documentos import clave_documento, numeros_en, separar_tipo
from radicacion.campos.nombres_de_pila import HOMBRE, MUJER, es_nombre_de_pila
from radicacion.campos.personas import a_una_edicion
from radicacion.dominio.modelos import Fragmento
from radicacion.texto import plegar

ESCRITO, TRATO = "genero_escrito", "genero_por_el_trato"
_ROTULO = re.compile(r"(?<!\w)(?<!identidad de )(?:sexo|genero)(?!\w)"
                     r"(?:\s+(?:biologico|al nacer|(?:de\s+|del\s+)?documento(?:\s+de)?\s+identidad))?")
_EDAD = r"(?:\d{1,3}\s*anos?\W{1,3})?"
_PALABRA = re.compile(rf"[\W_]{{0,8}}{_EDAD}([a-z]{{3,10}})(?!\w)")
_LETRA = re.compile(r"[\W_]{0,6}([mfh])(?![\w/]|[\s_]*[/|_\-]?\s*[mfhx](?!\w)|[/.]?\s*(?:de\s+)?nac)")
_CASILLAS = re.compile(
    r"[\W_]{0,6}(?P<a>masculino|femenino|hombre|mujer|[mfh])(?P<ma>[^\w]*(?:x(?!\w))?[^\w]*)(?P<b>masculino|femenino|hombre|mujer|[mfh])"
    r"(?P<mb>[^\w\n]*(?:x(?!\w))?)(?!\w)")
_MARCA = re.compile(r"(?<!\w)x(?!\w)|[☒☑✓✔✗✘■]")
_SEXOS = {"femenino": MUJER, "femenina": MUJER, "mujer": MUJER, "fem": MUJER, "f": MUJER, "masculino": HOMBRE,
          "masculina": HOMBRE, "hombre": HOMBRE, "varon": HOMBRE, "masc": HOMBRE, "hom": HOMBRE, "m": HOMBRE, "h": HOMBRE}
_FILA = re.compile(r"\d{1,4}\s*[/\-]\s*\d{1,2}\s*[/\-]\s*\d{1,4}\s+(femenino|masculino|mujer|hombre|[mf])(?!\w)")
_FILA_CEDULA = re.compile(r"\d[.,]\d{2}\s+(?:ab|a|b|[o0])\s?[+\-]\s+([mf])\W*$")
_PERSONA_CON_SEXO = re.compile(r"(?<!\w)(?:paciente|usuari[oa]|trabajador[a]?)\s+(femenin[oa]|masculin[oa])(?!\w)")
_DE_OTRO = re.compile(r"(?:hij[oa]|recien nacid[oa]|bebe|feto|menor|espos[oa]|conyuge|madre|padre|herman[oa]|beneficiari[oa]"
                      r"|acompanante|acudiente|medic[oa]|apoderad[oa]|testigo)\W+(?:\w+\W+){0,3}$")
_TITULO = (r"(?P<mujer>(?:senora|sra|srta|senorita|dona|trabajadora|afiliada|afectada|asegurada|ciudadana|calificada)(?![\w(/@]))"
           r"|(?P<hombre>(?:senor|sr|don)(?![\w(/@]))")
_TRATO = re.compile(rf"(?<!\w)(?<!senor/)(?:{_TITULO})[.\s,:;*\"“|\-]{{0,6}}")
_CONCUERDA = re.compile(r"[\s,.;:*\"”|\-]{0,6}(?:mujer\W+|(?:colombiana\W+)?mayor de edad\W+(?:y\W+|e\W+)?)?"
                        r"(?:identificada|domiciliada|vinculada|afiliada|nacida)(?![\w(/@])")
_PARTICULAS = frozenset({"de", "del", "la", "las", "los", "y"})
_MARGEN = 3
_VECES_QUE_DESCARTAN = 10
_ANEXO_DE_IDENTIDAD = re.compile(r"cedula de ciudadania|identificacion personal|registraduria")


@dataclass(frozen=True)
class Hallado:
    genero: str
    regla: str
    fragmento: Fragmento
    cita: str


def _plano(texto: str) -> str:
    """Sin tildes ni mayúsculas, con el mismo largo que el original para poder citarlo."""
    plano = "".join(p if len(p := plegar(c)) == 1 else c for c in texto)
    return plano


def _sexo(palabra: str) -> str | None:
    if palabra in _SEXOS:
        return _SEXOS[palabra]
    parecidas = {g for escrita, g in (("femenino", MUJER), ("masculino", HOMBRE))
                 if len(palabra) >= 7 and a_una_edicion(palabra, escrita)}
    return parecidas.pop() if len(parecidas) == 1 else None


def _tras_el_rotulo(linea: str, desde: int) -> tuple[str, int] | None:
    casillas = _CASILLAS.match(linea, desde)
    if casillas:
        antes, despues = (bool(_MARCA.search(casillas[m])) for m in ("ma", "mb"))
        if casillas["a"] == casillas["b"] or antes == despues:
            return None
        letra = casillas["a"] if antes else casillas["b"]
        # Junto a la H de hombre, la M es de mujer.
        mujer = letra == "m" and "h" in (casillas["a"], casillas["b"])
        return MUJER if mujer else _SEXOS[letra], casillas.end()
    palabra = _PALABRA.match(linea, desde)
    if palabra and (genero := _sexo(palabra[1])):
        return genero, palabra.end()
    letra = _LETRA.match(linea, desde)
    return (_SEXOS[letra[1]], letra.end()) if letra else None


def _escritos(texto: str) -> Iterator[tuple[str, int, int]]:
    """(género, inicio, fin) de cada sexo escrito: junto a su rótulo, en la fila de abajo o la de arriba de una cédula."""
    inicio = 0
    lineas = []
    for linea in texto.split("\n"):
        lineas.append((inicio, linea))
        inicio += len(linea) + 1
    for i, (base, linea) in enumerate(lineas):
        for m in _ROTULO.finditer(linea):
            if _DE_OTRO.search(linea[:m.start()]):
                continue
            hallado = _tras_el_rotulo(linea, m.end())
            if hallado:
                yield hallado[0], base + m.start(), base + hallado[1]
            elif "nacimiento" in linea and i + 1 < len(lineas) and (fila := _FILA.search(lineas[i + 1][1])):
                yield _SEXOS[fila[1]], base + m.start(), lineas[i + 1][0] + fila.end()
            elif "estatura" in linea and i and (fila := _FILA_CEDULA.search(lineas[i - 1][1])):
                yield _SEXOS[fila[1]], lineas[i - 1][0] + fila.start(), base + m.end()
        for m in _PERSONA_CON_SEXO.finditer(linea):
            yield _SEXOS[m[1]], base + m.start(), base + m.end()


class _Afectado:
    def __init__(self, nombre: str | None, documento: str | None) -> None:
        self.palabras = [p for p in re.findall(r"[a-zñ]+", _plano(nombre or "")) if len(p) > 1 and p not in _PARTICULAS]
        self.documento = clave_documento(separar_tipo(documento or "")[1])
        self._pila = {p for p in self.palabras if es_nombre_de_pila(p)}

    def con_su_documento(self, texto: str) -> bool:
        return len(self.documento) >= 5 and any(clave_documento(n) == self.documento for n, _, _ in numeros_en(texto))

    def esta_en(self, texto: str) -> bool:
        if self.con_su_documento(texto):
            return True
        presentes = set(re.findall(r"[a-zñ]+", _plano(texto)))
        propias = set(self.palabras)
        return len(propias) >= 2 and len(propias & presentes) >= max(2, len(propias) - 1)

    def empieza_en(self, texto: str, desde: int) -> int | None:
        """Fin del nombre si el texto lo trae en esa posición; no basta compartir los apellidos."""
        seguidas, fin = [], desde
        for m in re.compile(r"[a-zñ]+").finditer(texto, desde, desde + 90):
            if re.search(r"[^\s.,*\"|\-]", texto[fin:m.start()]) or not (m[0] in self.palabras or m[0] in _PARTICULAS):
                break
            seguidas.append(m[0])
            fin = m.end()
        propias = {p for p in seguidas if p in self.palabras}
        completo = len(propias) >= min(3, len(set(self.palabras)))
        return fin if len(propias) >= 2 and (completo or self._pila & propias) else None


def _paginas(fragmentos: Iterable[Fragmento]) -> dict[tuple[str, int | None], list[Fragmento]]:
    paginas: dict[tuple[str, int | None], list[Fragmento]] = {}
    for f in fragmentos:
        paginas.setdefault((f.documento_id, f.pagina), []).append(f)
    return paginas


def _cerca(afectado: _Afectado, texto: str, inicio: int, fin: int) -> bool:
    lineas = texto.split("\n")
    a, b = texto.count("\n", 0, inicio), texto.count("\n", 0, fin)
    return afectado.esta_en("\n".join(lineas[max(0, a - _MARGEN):b + _MARGEN + 1]))


def _cita(texto: str, inicio: int, fin: int) -> str:
    return texto[inicio:fin].strip()


def genero_en_textos(fragmentos: Iterable[Fragmento], nombre: str | None, documento: str | None) -> list[Hallado]:
    """El género que la solicitud dice del afectado: primero el escrito y luego el del trato, uno por valor."""
    afectado = _Afectado(nombre, documento)
    if not afectado.palabras and len(afectado.documento) < 5:
        return []
    paginas = _paginas(fragmentos)
    suyos = {doc for (doc, _), fs in paginas.items() if any(afectado.con_su_documento(f.texto) for f in fs)}
    en_su_pagina, en_su_documento, por_trato = [], [], []
    for (doc, _), fs in paginas.items():
        propia = afectado.esta_en("\n".join(f.texto for f in fs))
        if not propia and doc not in suyos:
            continue
        junto, lejos = [], []
        for f in fs:
            plano = _plano(f.texto)
            for genero, inicio, fin in _escritos(plano):
                hallado = Hallado(genero, ESCRITO, f, _cita(f.texto, inicio, fin))
                (junto if _cerca(afectado, f.texto, inicio, fin) else lejos).append(hallado)
            if propia:
                por_trato += [Hallado(g, TRATO, f, _cita(f.texto, i, j)) for g, i, j in _tratos(plano, afectado)]
        if propia:
            en_su_pagina += junto or lejos
        elif not any(_ANEXO_DE_IDENTIDAD.search(_plano(f.texto)) for f in fs):
            en_su_documento += lejos
    return [*_uno_por_genero(en_su_pagina or en_su_documento), *_uno_por_genero(por_trato)]


def _tratos(plano: str, afectado: _Afectado) -> Iterator[tuple[str, int, int]]:
    for m in _TRATO.finditer(plano):
        fin = afectado.empieza_en(plano, m.end())
        if fin is not None and not re.search(r"(?:el/la|la/el|\(a\)|/a)\W*$", plano[:m.start()][-8:]):
            yield (MUJER if m["mujer"] else HOMBRE), m.start(), fin
    for m in re.finditer(r"[a-zñ]+", plano):
        if m[0] in afectado.palabras and (fin := afectado.empieza_en(plano, m.start())) is not None \
                and (concuerda := _CONCUERDA.match(plano, fin)):
            yield MUJER, m.start(), concuerda.end()


def _uno_por_genero(hallados: list[Hallado]) -> list[Hallado]:
    elegidos: dict[str, Hallado] = {}
    veces: dict[str, int] = {}
    for h in hallados:
        veces[h.genero] = veces.get(h.genero, 0) + 1
        previo = elegidos.get(h.genero)
        if previo is None or previo.fragmento.requiere_revision and not h.fragmento.requiere_revision:
            elegidos[h.genero] = h
    rotulados = {h.genero for h in hallados if h.regla == TRATO or _ROTULO.search(_plano(h.cita))}
    # Una mención suelta contra muchas del otro es un error de copia de la historia clínica, no otra versión.
    mayor = max(veces.values(), default=0)
    return sorted((h for g, h in elegidos.items() if g in rotulados or veces[g] * _VECES_QUE_DESCARTAN > mayor),
                  key=lambda h: -veces[h.genero])
