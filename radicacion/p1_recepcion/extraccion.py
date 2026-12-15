"""Extracción por reglas de datos clave con evidencia (paso 5 de P1)."""
from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path

import yaml

from radicacion.campos import menciones, normalizar_tipo, separar_nit
from radicacion.campos.documentos import NIT, SIN_TIPO, catalogo_tipos, digito_verificacion_nit
from radicacion.campos.personas import CAMPOS_NOMBRE, limpiar_nombre
from radicacion.dominio.modelos import DatoExtraido, Evidencia, Fragmento, TipoFragmento
from radicacion.texto import buscar_fechas, plegar, solo_digitos

CAMPOS: dict[str, str] = {
    "documento_identidad": "Documento con su tipo: '<TIPO> <número>' (TIPO del catálogo de tipos de documento; ND "
                           "si la etiqueta no dice el tipo). Número sin puntos, comas ni espacios.",
    "nit": "NIT de 3 a 10 dígitos, sin puntos y SIN dígito de verificación.",
    "nit_sin_rotulo": "NIT de 9 dígitos con su DV válido escrito sin la palabra NIT (p. ej. en un membrete); candidato de "
                      "menor peso: el rol lo decide la IA.",
    "numero_siniestro": "Número de siniestro (9 a 15 dígitos) que sigue a la palabra 'siniestro' o está en una "
                        "columna de tabla titulada 'Siniestro'.",
    "fecha": "Fecha mencionada, normalizada como dd/mm/aaaa.",
    "fecha_dictamen": "Fecha (dd/mm/aaaa) precedida por la palabra 'dictamen' (máx. 80 caracteres antes).",
    "correo": "Correo electrónico en minúsculas.",
    "radicado_referenciado": "Radicado o expediente citado: prefijo ENT, SAL o EXP + dígitos, sin guiones ni espacios.",
    "junta_regional": "Nombre oficial de la junta regional mencionada (catálogo juntas_regionales.yaml).",
    "nit_junta": "NIT de la junta regional mencionada, tomado del catálogo; la cita es la mención de la junta.",
    "firmeza_ejecutoria": "Mención de firmeza o ejecutoria (constancia de ejecutoria, en firme, ejecutoriado...).",
    "mencion_reposicion": "Mención de un recurso de reposición.",
    "tipo_evento": "'accidente' o 'enfermedad' por una mención singular del tipo de evento (accidente de trabajo, "
                   "enfermedad laboral, enfermedad común...); una mención que une los dos tipos no cuenta.",
}

RUTA_JUNTAS = Path(__file__).with_name("juntas_regionales.yaml")
_PREFIJO_JUNTA = (r"(?:junta\s+(?:regional\s+)?de\s+calificaci[oó]n(?:\s+de\s+invalidez)?|junta\s+regional|JRCI)"
                  r"\s+(?:del?\s+)?")
_RE_PREFIJO_JUNTA = re.compile(_PREFIJO_JUNTA, re.IGNORECASE)
_NO_LETRA = r"(?![A-Za-zÁÉÍÓÚÜÑáéíóúüñ])"
_NUMERO_ETIQUETA = r"\s*(?:(?i:no|nro|n°|nº|n[úu]m|n[úu]mero)\.?\s*)?[:#.\-]?\s*"

_RE_SINIESTRO = re.compile(r"(?i:s\s?i\s?n\s?i\s?e\s?s\s?t\s?r\s?o)s?" + _NO_LETRA + _NUMERO_ETIQUETA + r"(?P<num>\d{9,15})(?!\d)")
_RE_DICTAMEN = re.compile(r"dictamen", re.IGNORECASE)
_RE_CORREO = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,}")
_RE_RADICADO = re.compile(r"(?<![A-Za-z0-9])(?P<pref>ENT|SAL|EXP)(?P<num>(?:[ \-]?\d){6,20})(?!\d)")
_RE_FIRMEZA = re.compile(
    r"(?<!\w)(constancia\s+de\s+(?:firmeza|ejecutoria)|acta\s+de\s+ejecutoria|en\s+firme|firmeza"
    r"|ejecutoriedad|ejecutoriad[oa]s?|ejecutoria)(?!\w)", re.IGNORECASE)
_RE_REPOSICION = re.compile(r"(?<!\w)(recurso\s+de\s+reposici[oó]n|reposici[oó]n)(?!\w)", re.IGNORECASE)
_RE_EVENTO = re.compile(
    r"(?<!\w)(?:(?P<accidente>accidente\s+(?:de\s+trabajo|laboral|de\s+origen\s+(?:laboral|com[uú]n)|com[uú]n))"
    r"|(?P<enfermedad>enfermedad\s+(?:laboral|profesional|de\s+origen\s+(?:laboral|com[uú]n)|com[uú]n|general)))"
    r"(?!\w)", re.IGNORECASE)
_UNE_EVENTOS = re.compile(r"^\s*(?:o|y|u|/|,)\s*(?:accidente|enfermedad)", re.IGNORECASE)


@dataclass(frozen=True)
class _Hallazgo:
    campo: str
    valor: str
    inicio: int
    fin: int


@dataclass(frozen=True)
class Junta:
    id: str
    nombre: str
    nit: str
    patron: re.Pattern[str]


def _flexible(texto: str) -> str:
    """Regex que tolera tildes y espacios variables para un texto del catálogo."""
    clases = {"a": "[aá]", "e": "[eé]", "i": "[ií]", "o": "[oó]", "u": "[uúü]", "n": "[nñ]", "l": "[lI1]"}
    partes: list[str] = []
    for c in plegar(texto):
        partes.append(r"\s+" if c.isspace() else clases.get(c, re.escape(c)))
    return "".join(partes)


@lru_cache(maxsize=4)
def cargar_juntas(ruta: Path = RUTA_JUNTAS) -> tuple[Junta, ...]:
    """Carga el catálogo de juntas y compila un patrón por junta (alias más largos primero)."""
    datos = yaml.safe_load(ruta.read_text(encoding="utf-8"))
    juntas: list[Junta] = []
    for j in datos["juntas"]:
        alias = sorted(j["alias"], key=len, reverse=True)
        patron = re.compile(_PREFIJO_JUNTA + "(?:" + "|".join(_flexible(a) for a in alias) + ")" + _NO_LETRA, re.IGNORECASE)
        juntas.append(Junta(id=j["id"], nombre=j["nombre"], nit=str(j["nit"]), patron=patron))
    return tuple(juntas)


_TIPO_EN_BLOQUE = re.compile(r"tipo\s+(?:de\s+)?(?:documento|identificaci[oó]n|doc\.?)\s*(?:[:|\-]\s*|\n\s*)"
                             r"(?P<valor>[^\n|:]{1,40})", re.IGNORECASE)


def _tipo_rotulado(texto: str) -> str | None:
    palabras = re.findall(r"[^\s(),;:]+", texto[:60])
    for n in range(min(4, len(palabras)), 0, -1):
        frase = " ".join(palabras[:n]).strip(".-")
        if n == 1 and len(frase.replace(".", "")) <= 3 and (
                plegar(frase).replace(".", "") in _PALABRAS_CORTAS or not (frase.isupper() or "." in frase)):
            continue
        tipo = normalizar_tipo(frase)
        if tipo:
            return tipo
    return None


_PALABRAS_CORTAS = frozenset({"de", "la", "el", "en", "y", "a", "o", "del", "al", "con", "no", "los", "las", "un"})


def _tipo_del_bloque(texto: str) -> str | None:
    tipos = {t for m in _TIPO_EN_BLOQUE.finditer(texto) if (t := _tipo_rotulado(m.group("valor")))}
    return tipos.pop() if len(tipos) == 1 else None


def _reglas_documento(texto: str) -> Iterator[_Hallazgo]:
    """Documentos con etiqueta (catálogo de tipos)."""
    menciones_texto = menciones(texto)
    tipo_bloque = _tipo_del_bloque(texto) if any(m.tipo is None for m in menciones_texto) else None
    for m in menciones_texto:
        if m.tipo is None:
            despues = re.match(r"[\s,(\-]*", texto[m.fin:])
            tipo = _tipo_rotulado(texto[m.fin + despues.end():]) or tipo_bloque
            if tipo:
                m = replace(m, tipo=tipo)
        numero = m.numero
        if m.tipo == NIT:
            numero = _nit_extraido(m.numero, m.dv)
        yield _Hallazgo("documento_identidad", f"{m.tipo or SIN_TIPO} {numero}", m.inicio, m.fin)
        if m.tipo == NIT and 3 <= len(numero) <= 10:
            yield _Hallazgo("nit", numero, m.inicio, m.fin)


_NUMERO_SUELTO = re.compile(r"(?<![\w.,'’\-])(?:\d{1,3}(?:[.,'’]\d{3}){1,4}|\d{6,15})(?![\w.,'’\-]?\d)")


def _reglas_rotulo_despues(texto: str) -> Iterator[_Hallazgo]:
    """Un número que no tiene rótulo antes y lo tiene justo después (a lo sumo una coma o un paréntesis en medio)."""
    rotulados = [(m.inicio, m.fin) for m in menciones(texto)]
    for m in _NUMERO_SUELTO.finditer(texto):
        if any(i <= m.start() < f for i, f in rotulados):
            continue
        despues = re.match(r"[ \t]*[,(]?[ \t]*", texto[m.end():])
        tipo = _tipo_rotulado(texto[m.end() + despues.end():])
        if not tipo or tipo == NIT:
            continue
        fin = m.end() + despues.end() + len(re.match(r"[^\n)]{0,40}\)?", texto[m.end() + despues.end():]).group(0))
        yield _Hallazgo("documento_identidad", f"{tipo} {solo_digitos(m.group(0))}", m.start(), fin)


_NIT_CON_DV = re.compile(r"(?<![\w.,'’\-])(?P<base>[89]\d{2}[.\s]?\d{3}[.\s]?\d{3})\s?[-–]\s?(?P<dv>\d)(?![\w.,\-]?\d)")


def _reglas_nit_sin_rotulo(texto: str) -> Iterator[_Hallazgo]:
    rotulados = [(m.inicio, m.fin) for m in menciones(texto)]
    for m in _NIT_CON_DV.finditer(texto):
        if any(i <= m.start() < f for i, f in rotulados):
            continue
        base = solo_digitos(m.group("base"))
        if str(digito_verificacion_nit(base)) == m.group("dv"):
            yield _Hallazgo("nit_sin_rotulo", base, m.start(), m.end())


_SEPARADOR_CELDAS = re.compile(r"[ ]*\|[ ]*|[ ]*\t[ ]*|[ ]{3,}")


def _celdas(linea: str) -> list[tuple[str, int, int]]:
    """Celdas de una línea de tabla (separadas por '|', tabulador o tres o más espacios, como las deja el OCR)."""
    salida, inicio = [], 0
    for m in _SEPARADOR_CELDAS.finditer(linea):
        salida.append((linea[inicio:m.start()], inicio, m.start()))
        inicio = m.end()
    salida.append((linea[inicio:], inicio, len(linea)))
    return [(c.strip(), i, f) for c, i, f in salida if c.strip() or len(salida) > 1]


_COLUMNA_NIT = re.compile(r"(?<![a-z0-9])(?:nit|rut|n\.?\s?i\.?\s?t\.?)(?![a-z0-9])")
_COLUMNA_NUMERO = re.compile(r"^(?:n(?:o|ro|umero|[uú]m)?\.?\s*(?:de\s+)?)?(?:documento|cedula|identificacion|c\.?\s?c\.?|nuip)\b"
                             r"|^(?:numero|no\.?|nro\.?)(?:\s+de)?(?:\s+(?:documento|identificacion|cedula))?$")


def _columnas(encabezado: list[str]) -> tuple[list[int], list[int], list[int], list[int]]:
    """Columnas por su título: número de documento de persona, tipo de documento, siniestro y NIT (empresa)."""
    numero, tipo, siniestro, nit = [], [], [], []
    for i, celda in enumerate(encabezado):
        c = plegar(celda.split(" / ")[-1]).strip()
        if "siniestro" in c:
            siniestro.append(i)
        elif _COLUMNA_NIT.search(c):
            nit.append(i)
        elif "tipo" in c and re.search(r"doc|ident", c):
            tipo.append(i)
        elif "fecha" in c:
            continue
        elif _COLUMNA_NUMERO.search(c):
            numero.append(i)
    return numero, tipo, siniestro, nit


def _valores_de_fila(encabezado: list[str], valores: list[str], desde: int, hasta: int) -> Iterator[_Hallazgo]:
    numero, tipo, siniestro, nit = _columnas(encabezado)
    for c in siniestro:
        if c < len(valores) and re.fullmatch(r"\d{9,15}", valores[c].strip()):
            yield _Hallazgo("numero_siniestro", valores[c].strip(), desde, hasta)
    for c in nit:
        celda = re.sub(r"^(?i:nit|rut)\.?\s*(?:(?i:no)\.?\s*)?[:#]?\s*", "", valores[c].strip()) if c < len(valores) else ""
        if c < len(valores) and re.fullmatch(r"\d[\d.,'’ \-]{1,18}\d", celda):
            valores = [*valores[:c], celda, *valores[c + 1:]]
            dv = re.search(r"[-–]\s*(\d)\s*$", valores[c])
            base = solo_digitos(valores[c][:dv.start()] if dv else valores[c])
            cifras = _nit_extraido(base, dv.group(1) if dv else None)
            if 3 <= len(cifras) <= 10:
                yield _Hallazgo("nit", cifras, desde, hasta)
    for c in numero:
        if c >= len(valores):
            continue
        t = next((x for x in (normalizar_tipo(valores[k]) for k in tipo if k < len(valores)) if x), None)
        t = t or normalizar_tipo(encabezado[c].split(" / ")[-1])
        valor = valores[c].strip()
        rotulado = menciones(valor)
        if len(rotulado) == 1 and rotulado[0].tipo != NIT:
            m = rotulado[0]
            yield _Hallazgo("documento_identidad", f"{m.tipo or t or SIN_TIPO} {m.numero}", desde, hasta)
            continue
        if t and _alfanumerico(t) and re.fullmatch(r"[A-Za-z0-9]{1,4}[\-]?\d[A-Za-z0-9]{2,14}", valor):
            yield _Hallazgo("documento_identidad", f"{t} {valor.replace('-', '').upper()}", desde, hasta)
            continue
        if not re.fullmatch(r"\d[\d.,'’ \-]{1,18}\d", valor):
            continue
        cifras = solo_digitos(valor)
        if not 3 <= len(cifras) <= 15:
            continue
        if t == NIT:
            yield _Hallazgo("nit", _nit_extraido(cifras, None), desde, hasta)
            continue
        yield _Hallazgo("documento_identidad", f"{t or SIN_TIPO} {cifras}", desde, hasta)


def _alfanumerico(tipo: str) -> bool:
    definicion = catalogo_tipos().tipos.get(tipo)
    return definicion is not None and definicion.alfabeto == "alfanumerico"


_CELDA_ROTULADA = re.compile(r"^\s*(?P<rotulo>[^:|]{1,60}?):\s?(?P<valor>[^|]*?)\s*$")


def _celdas_rotuladas(linea: str) -> list[tuple[str, str]] | None:
    partes = linea.split(" | ")
    if len(partes) < 2:
        return None
    celdas = [(m.group("rotulo"), m.group("valor")) for p in partes if (m := _CELDA_ROTULADA.match(p))]
    return celdas if len(celdas) == len(partes) else None


def _reglas_celdas_rotuladas(texto: str) -> Iterator[_Hallazgo]:
    inicio = 0
    for linea in texto.split("\n"):
        celdas = _celdas_rotuladas(linea)
        if celdas:
            yield from _valores_de_fila([r for r, _ in celdas], [v for _, v in celdas], inicio, inicio + len(linea))
        inicio += len(linea) + 1


def _tramos_tabulares(texto: str) -> list[tuple[int, int]]:
    tramos = []
    lineas = texto.split("\n")
    inicios = [0]
    for linea in lineas[:-1]:
        inicios.append(inicios[-1] + len(linea) + 1)
    i = 0
    while i < len(lineas):
        if _celdas_rotuladas(lineas[i]):
            tramos.append((inicios[i], inicios[i] + len(lineas[i])))
            i += 1
            continue
        encabezado = [c for c, _, _ in _celdas(lineas[i])]
        if len(encabezado) >= 2 and any(_columnas(encabezado)):
            j = i + 1
            while j < len(lineas) and len(_celdas(lineas[j])) == len(encabezado):
                j += 1
            if j > i + 1:
                tramos.append((inicios[i], inicios[j - 1] + len(lineas[j - 1])))
                i = j
                continue
        i += 1
    return tramos


def _reglas_tabla_texto(texto: str) -> Iterator[_Hallazgo]:
    lineas = texto.split("\n")
    inicios = [0]
    for linea in lineas[:-1]:
        inicios.append(inicios[-1] + len(linea) + 1)
    i = 0
    while i < len(lineas):
        if _celdas_rotuladas(lineas[i]):
            i += 1
            continue
        encabezado = [c for c, _, _ in _celdas(lineas[i])]
        if len(encabezado) < 2 or not any(_columnas(encabezado)):
            i += 1
            continue
        j = i + 1
        while j < len(lineas) and len(fila := _celdas(lineas[j])) == len(encabezado):
            yield from _valores_de_fila(encabezado, [c for c, _, _ in fila], inicios[j], inicios[j] + len(lineas[j]))
            j += 1
        i = max(j, i + 1)


def _nit_extraido(numero: str, dv: str | None) -> str:
    if dv is None and len(numero) == 10 and numero[0] in "89":
        base, ultimo = numero[:9], numero[9]
        return base if str(digito_verificacion_nit(base)) == ultimo else numero
    return separar_nit(numero)[0]


def _reglas_siniestro(texto: str) -> Iterator[_Hallazgo]:
    for m in _RE_SINIESTRO.finditer(texto):
        if set(m.group("num")) != {"0"}:
            yield _Hallazgo("numero_siniestro", m.group("num"), m.start(), m.end())


_ANIO_MINIMO = 1900


def _fechas(texto: str) -> list[_Hallazgo]:
    return [_Hallazgo("fecha", f"{f.day:02d}/{f.month:02d}/{f.year:04d}", i, j)
            for f, i, j in buscar_fechas(texto) if f.year >= _ANIO_MINIMO]


def _reglas_fecha(texto: str) -> Iterator[_Hallazgo]:
    """Todas las fechas; además, la PRIMERA fecha que sigue a 'dictamen' (máx. 80 caracteres) es fecha_dictamen."""
    fechas = _fechas(texto)
    yield from fechas
    for m in _RE_DICTAMEN.finditer(texto):
        siguiente = next((f for f in fechas if f.inicio >= m.end()), None)
        if siguiente and siguiente.inicio - m.end() <= 80:
            yield _Hallazgo("fecha_dictamen", siguiente.valor, m.start(), siguiente.fin)


def _reglas_correo(texto: str) -> Iterator[_Hallazgo]:
    if "@" not in texto:
        return
    for m in _RE_CORREO.finditer(texto):
        yield _Hallazgo("correo", m.group(0).lower(), m.start(), m.end())


def _reglas_radicado(texto: str) -> Iterator[_Hallazgo]:
    for m in _RE_RADICADO.finditer(texto):
        yield _Hallazgo("radicado_referenciado", m.group("pref") + solo_digitos(m.group("num")), m.start(), m.end())


def _reglas_junta(texto: str) -> Iterator[_Hallazgo]:
    """Todos los patrones empiezan por el mismo prefijo: sin él en el texto no hay mención de ninguna junta."""
    if not _RE_PREFIJO_JUNTA.search(texto):
        return
    for junta in cargar_juntas():
        for m in junta.patron.finditer(texto):
            yield _Hallazgo("junta_regional", junta.nombre, m.start(), m.end())
            yield _Hallazgo("nit_junta", junta.nit, m.start(), m.end())


def _reglas_firmeza(texto: str) -> Iterator[_Hallazgo]:
    for m in _RE_FIRMEZA.finditer(texto):
        yield _Hallazgo("firmeza_ejecutoria", " ".join(m.group(0).lower().split()), m.start(), m.end())
    for m in _RE_REPOSICION.finditer(texto):
        yield _Hallazgo("mencion_reposicion", " ".join(m.group(0).lower().split()), m.start(), m.end())


def _reglas_evento(texto: str) -> Iterator[_Hallazgo]:
    """Una mención que une los dos tipos ("accidente de trabajo o enfermedad laboral") no dice cuál es el evento."""
    for m in _RE_EVENTO.finditer(texto):
        antes = texto[max(0, m.start() - 40):m.start()]
        if _UNE_EVENTOS.match(texto[m.end():m.end() + 25]) or re.search(
                r"(?:accidente|enfermedad)\w*(?:\s+\w+){0,4}\s*(?:o|y|u|/|,)\s*$", antes, re.IGNORECASE):
            continue
        yield _Hallazgo("tipo_evento", "accidente" if m.group("accidente") else "enfermedad", m.start(), m.end())


REGLAS: tuple[Callable[[str], Iterator[_Hallazgo]], ...] = (
    _reglas_documento, _reglas_rotulo_despues, _reglas_tabla_texto, _reglas_celdas_rotuladas, _reglas_nit_sin_rotulo,
    _reglas_siniestro, _reglas_fecha, _reglas_correo, _reglas_radicado, _reglas_junta, _reglas_firmeza, _reglas_evento,
)
_REGLAS_DE_TEXTO_LIBRE = frozenset({_reglas_documento, _reglas_rotulo_despues, _reglas_nit_sin_rotulo, _reglas_siniestro})


def _partir_campo(texto: str) -> tuple[str, str, int]:
    clave, separador, valor = texto.partition(": ")
    return plegar(clave), valor, len(clave) + len(separador)


def _tipo_documento_formulario(fragmentos: Iterable[Fragmento]) -> str:
    for f in fragmentos:
        clave, valor, _ = _partir_campo(f.texto)
        if f.tipo == TipoFragmento.CAMPO and "tipo" in clave and ("document" in clave or "identific" in clave):
            return normalizar_tipo(valor) or SIN_TIPO
    return SIN_TIPO


def _reglas_campo(fragmento: Fragmento, tipo_doc: str) -> Iterator[_Hallazgo]:
    clave, valor, desplazamiento = _partir_campo(fragmento.texto)
    es_documento = any(p in clave for p in ("documento", "identificacion", "cedula")) and "tipo" not in clave
    if not es_documento:
        return
    m = re.search(r"\d[\d., ]{1,18}\d", valor)
    if m and 3 <= len(solo_digitos(m.group(0))) <= 15:
        yield _Hallazgo("documento_identidad", f"{tipo_doc} {solo_digitos(m.group(0))}", 0, desplazamiento + m.end())


def _reglas_tabla(texto: str) -> Iterator[_Hallazgo]:
    """Fragmento de tabla: las mismas reglas por columna que cualquier tabla del texto (`_reglas_tabla_texto`)."""
    yield from _reglas_tabla_texto(texto)


def extraer_de_fragmento(fragmento: Fragmento, tipo_doc_formulario: str = "ND") -> list[DatoExtraido]:
    """Aplica todas las reglas a un fragmento. La cita es siempre `fragmento.texto[inicio:fin]`."""
    tabulares = _tramos_tabulares(fragmento.texto)
    hallazgos = [h for regla in REGLAS for h in regla(fragmento.texto)
                 if regla not in _REGLAS_DE_TEXTO_LIBRE or not any(i <= h.inicio < f for i, f in tabulares)]
    if fragmento.tipo == TipoFragmento.CAMPO:
        hallazgos.extend(_reglas_campo(fragmento, tipo_doc_formulario))
    elif fragmento.tipo == TipoFragmento.TABLA:
        hallazgos.extend(_reglas_tabla(fragmento.texto))
    datos: list[DatoExtraido] = []
    vistos: set[tuple[str, str]] = set()
    for h in hallazgos:
        if (h.campo, h.valor) in vistos:
            continue
        vistos.add((h.campo, h.valor))
        cita = fragmento.texto[h.inicio:h.fin].strip()
        if not cita or cita not in fragmento.texto:
            continue
        valor = limpiar_nombre(h.valor) or h.valor if h.campo in CAMPOS_NOMBRE else h.valor
        datos.append(DatoExtraido(
            campo=h.campo, valor=valor, metodo="regla", verificado=True,
            evidencia=Evidencia(fragmento_id=fragmento.id, documento_nombre=fragmento.documento_nombre,
                                pagina=fragmento.pagina, cita=cita),
        ))
    return datos


def extraer_datos(fragmentos: Iterable[Fragmento], ya_extraidos: set[tuple[str, str]] | None = None
                  ) -> list[DatoExtraido]:
    """Extrae datos de los fragmentos en orden."""
    lista = list(fragmentos)
    vistos = ya_extraidos if ya_extraidos is not None else set()
    tipo_doc = _tipo_documento_formulario(lista)
    resultado: list[DatoExtraido] = []
    recorridos: set[tuple[TipoFragmento, str]] = set()
    for fragmento in lista:
        if (fragmento.tipo, fragmento.texto) in recorridos:
            continue
        recorridos.add((fragmento.tipo, fragmento.texto))
        for dato in extraer_de_fragmento(fragmento, tipo_doc):
            clave = (dato.campo, dato.valor)
            if clave not in vistos:
                vistos.add(clave)
                resultado.append(dato)
    return resultado
