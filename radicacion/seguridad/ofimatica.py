"""Contenido activo dentro de documentos de ofimática, sobre el XML ya interpretado (entidades y comillas resueltas)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from lxml import etree

_PARSER = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=True, recover=True,
                          remove_comments=True, remove_pis=True)


def arbol_xml(datos: bytes) -> etree._Element | None:
    """Raíz del XML, o None si no hay nada interpretable."""
    try:
        return etree.fromstring(datos, _PARSER)
    except (etree.XMLSyntaxError, ValueError):
        return None


def _local(nombre: object) -> str:
    """Nombre local en minúsculas, con espacio de nombres (`{...}x`) o con un prefijo sin declarar (`w:x`)."""
    return str(nombre).rsplit("}", 1)[-1].rsplit(":", 1)[-1].lower()


@dataclass
class ParteXML:
    """Lo que interesa a seguridad de una parte XML, reunido en una sola pasada."""
    raiz: str = ""
    instrucciones: list[str] = field(default_factory=list)
    formulas: list[str] = field(default_factory=list)
    elementos: set[str] = field(default_factory=set)


_ELEMENTOS_DE_INTERES = frozenset({"ddelink", "olelink", "event-listener", "dde-connection-decl", "dde-link",
                                   "dde-source", "section-source", "table-source"})
_ELEMENTOS_FORMULA = frozenset({"f", "formula", "formula1", "formula2", "definedname", "calculatedcolumnformula",
                                "totalsrowformula"})


def analizar_parte(raiz: etree._Element) -> ParteXML:
    """Instrucciones de campos de Word, fórmulas y elementos activos (DDE, OLE, eventos, fuentes externas)."""
    parte = ParteXML(raiz=_local(raiz.tag))
    campos = _Campos(parte.instrucciones)
    for elemento in raiz.iter():
        if not isinstance(elemento.tag, str):
            continue
        nombre = _local(elemento.tag)
        if nombre in ("fldsimple", "fldchar", "instrtext"):
            campos.agregar(nombre, elemento)
        elif nombre in _ELEMENTOS_FORMULA and elemento.text:
            parte.formulas.append(elemento.text)
        elif nombre in _ELEMENTOS_DE_INTERES:
            parte.elementos.add(nombre)
    campos.cerrar()
    return parte


_RE_ESQUEMA = re.compile(r"^[a-z][a-z0-9+.-]*://", re.IGNORECASE)
_RE_UNIDAD = re.compile(r"^[a-z][:|]$", re.IGNORECASE)


def ruta_de_red(destino: str) -> bool:
    """UNC (`\\\\servidor\\recurso`, `//servidor`) o `file://servidor/...`: abrirla envía credenciales de red."""
    ruta = destino.strip().strip("\"'").replace("\\", "/")
    if ruta.lower().startswith("file:"):
        resto = ruta[5:]
        barras = len(resto) - len(resto.lstrip("/"))
        servidor = resto.lstrip("/").split("/", 1)[0].lower()
        if barras == 2:
            return servidor not in ("", "localhost") and not _RE_UNIDAD.match(servidor)
        return barras >= 4
    return ruta.startswith("//") and not ruta.startswith("///")


def origen_remoto(destino: str) -> bool:
    ruta = destino.strip().strip("\"'")
    if ruta_de_red(ruta):
        return True
    return bool(_RE_ESQUEMA.match(ruta)) and not ruta.lower().startswith("file:")


_CAMPOS_DDE = frozenset({"dde", "ddeauto"})
_CAMPOS_INCLUSION = frozenset({"includetext", "includepicture", "include", "import", "link"})
_RE_TIPO_CAMPO = re.compile(r"\s*([A-Za-z]+)")
_RE_ARGUMENTO = re.compile(r'"([^"]*)"|(\S+)')


def campo_activo(instruccion: str) -> str | None:
    """'dde' o 'remoto' si la instrucción de un campo ejecuta comandos o trae contenido de fuera; si no, None."""
    m = _RE_TIPO_CAMPO.match(instruccion)
    if not m:
        return None
    tipo = m.group(1).lower()
    if tipo in _CAMPOS_DDE:
        return "dde"
    if tipo in _CAMPOS_INCLUSION:
        for entre_comillas, suelto in _RE_ARGUMENTO.findall(instruccion[m.end():]):
            argumento = entre_comillas or suelto
            if origen_remoto(argumento) or origen_remoto(argumento.replace("\\\\", "\\")):
                return "remoto"
    return None


class _Campos:
    """Reconstruye la instrucción de cada campo en orden de documento."""

    def __init__(self, instrucciones: list[str]) -> None:
        self.instrucciones = instrucciones
        self.pila: list[list[str] | None] = []
        self.sueltos: list[str] = []

    def agregar(self, nombre: str, elemento: etree._Element) -> None:
        if nombre == "fldsimple":
            self.instrucciones += [v for k, v in elemento.attrib.items() if _local(k) == "instr"]
        elif nombre == "instrtext":
            destino = self.pila[-1] if self.pila else self.sueltos
            if destino is not None:
                destino.append(elemento.text or "")
        else:
            tipo = next((v for k, v in elemento.attrib.items() if _local(k) == "fldchartype"), "").strip().lower()
            self._marca(tipo)

    def _marca(self, tipo: str) -> None:
        if tipo == "begin":
            self._vaciar_sueltos()
            self.pila.append([])
        elif tipo in ("separate", "end") and self.pila:
            if self.pila[-1] is not None:
                self.instrucciones.append("".join(self.pila[-1]))
                self.pila[-1] = None
            if tipo == "end":
                self.pila.pop()

    def _vaciar_sueltos(self) -> None:
        if self.sueltos:
            self.instrucciones.append("".join(self.sueltos))
            self.sueltos = []

    def cerrar(self) -> None:
        self._vaciar_sueltos()
        self.instrucciones += ["".join(tramos) for tramos in self.pila if tramos is not None]


_RELACIONES_ACTIVAS = frozenset({"attachedtemplate", "oleobject", "frame", "subdocument", "afchunk", "package",
                                 "control"})
_RELACIONES_A_PEDIDO = frozenset({"hyperlink", "externallinkpath"})


def relaciones_peligrosas(raiz: etree._Element) -> list[str]:
    """Relaciones externas que Office carga al abrir (tipo activo o destino en una ruta de red)."""
    peligrosas: list[str] = []
    for relacion in raiz.iter("{*}Relationship"):
        if (relacion.get("TargetMode") or "").strip().lower() != "external":
            continue
        tipo = (relacion.get("Type") or "").strip().rstrip("/").rsplit("/", 1)[-1].lower()
        destino = relacion.get("Target") or ""
        if tipo in _RELACIONES_ACTIVAS or (tipo not in _RELACIONES_A_PEDIDO and ruta_de_red(destino)):
            peligrosas.append(f"{tipo} -> {destino[:120]}")
    return peligrosas


def es_macrohoja(tipo_o_ruta: str) -> bool:
    """Hoja de macros de Excel 4.0 (XLM) por su tipo de contenido, tipo de relación, elemento raíz o ruta."""
    texto = tipo_o_ruta.lower()
    return "macrosheet" in texto or texto.startswith(("xl/macrosheets/", "xl/intlmacrosheets/"))


def tipos_de_contenido_con_macrohoja(raiz: etree._Element) -> bool:
    return any(es_macrohoja(e.get("ContentType") or "") for e in raiz.iter("{*}Override", "{*}Default"))


def relaciones_a_macrohoja(raiz: etree._Element) -> bool:
    return any(es_macrohoja(r.get("Type") or "") for r in raiz.iter("{*}Relationship"))


_RE_FUNCION_PELIGROSA = re.compile(r"(?<![\w.])(?:_xlfn\.|_xll\.)?(?:WEBSERVICE|CALL|REGISTER(?:\.ID)?|EXEC)\s*\(",
                                   re.IGNORECASE)
_RE_TOKENS_FORMULA = re.compile(r'"(?:[^"]|"")*"|\'(?:[^\']|\'\')*\'|\|')


def formula_peligrosa(formula: str) -> str | None:
    if "|" in formula and any(m.group(0) == "|" for m in _RE_TOKENS_FORMULA.finditer(formula)):
        return "dde"
    if _RE_FUNCION_PELIGROSA.search(_RE_TOKENS_FORMULA.sub(_vaciar_texto, formula)):
        return "funcion"
    return None


def _vaciar_texto(m: re.Match[str]) -> str:
    return '""' if m.group(0).startswith('"') else m.group(0)


_ACCIONES_EJECUTABLES = ("ppaction://program", "ppaction://macro", "ppaction://ole")
_MINUSCULAS = "translate(., 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz')"
_XP_PPACTION = etree.XPath(f"//@*[contains({_MINUSCULAS}, 'ppaction')]")


def acciones_ejecutables(raiz: etree._Element) -> bool:
    return any(re.sub(r"\s", "", str(v)).lower().startswith(_ACCIONES_EJECUTABLES) for v in _XP_PPACTION(raiz))


_XP_MACRO_ODF = etree.XPath(f"//@*[contains({_MINUSCULAS}, 'vnd.sun.star.script:') or "
                            f"contains({_MINUSCULAS}, 'macro:')]")
_XP_FORMULA_ODF = etree.XPath("//@*[local-name()='formula' or substring-after(name(), ':')='formula']")
_RE_FUNCION_ODF = re.compile(r"(?<![\w.])(?:DDE|WEBSERVICE)\s*\(", re.IGNORECASE)


def activo_odf(raiz: etree._Element, parte: ParteXML) -> set[str]:
    """Códigos de contenido activo de una parte XML de OpenDocument."""
    codigos: set[str] = set()
    if "event-listener" in parte.elementos or _XP_MACRO_ODF(raiz):
        codigos.add("macros")
    if parte.elementos & {"dde-connection-decl", "dde-link", "dde-source"} or any(
            _RE_FUNCION_ODF.search(_RE_TOKENS_FORMULA.sub(_vaciar_texto, str(f))) for f in _XP_FORMULA_ODF(raiz)):
        codigos.add("odf_dde")
    if parte.elementos & {"section-source", "table-source"}:
        codigos.add("odf_referencia_externa")
    return codigos


_RE_TOKEN_RTF = re.compile(rb"\\'([0-9a-fA-F]{2})|\\([a-zA-Z]{1,32})(-?\d{1,10})? ?|\\([^a-zA-Z])|([{}])|"
                           rb"([^\\{}\r\n]+)|[\r\n]+")
_MAX_BIN_RTF = 1 << 31


def instrucciones_rtf(contenido: bytes) -> list[bytes]:
    r"""Instrucción completa de cada campo (`\fldinst`) en una sola pasada: el texto de sus grupos internos se une."""
    if b"\\fldinst" not in contenido:
        return []
    instrucciones: list[bytearray] = []
    pila: list[bytearray | None] = []
    actual: bytearray | None = None
    inicio_de_grupo = ignorable = False
    posicion, largo = 0, len(contenido)
    while posicion < largo:
        m = _RE_TOKEN_RTF.match(contenido, posicion)
        if m is None:
            posicion += 1
            continue
        posicion = m.end()
        hexadecimal, palabra, parametro, simbolo, llave, texto = m.groups()
        if llave is not None:
            if llave == b"{":
                pila.append(actual)
                inicio_de_grupo, ignorable = True, False
            else:
                actual = pila.pop() if pila else None
                inicio_de_grupo = False
        elif palabra is not None:
            if palabra == b"fldinst":
                actual = bytearray()
                instrucciones.append(actual)
            elif palabra == b"bin" and parametro:
                posicion += min(max(int(parametro), 0), _MAX_BIN_RTF)
            elif inicio_de_grupo and ignorable:
                actual = None
            inicio_de_grupo = False
        elif simbolo is not None:
            if simbolo == b"*" and inicio_de_grupo:
                ignorable = True
                continue
            if simbolo in (b"\\", b"{", b"}") and actual is not None:
                actual += simbolo
            inicio_de_grupo = False
        elif hexadecimal is not None:
            if actual is not None:
                actual.append(int(hexadecimal, 16))
            inicio_de_grupo = False
        elif texto is not None:
            if actual is not None:
                actual += texto
            inicio_de_grupo = False
    return [bytes(i) for i in instrucciones]
