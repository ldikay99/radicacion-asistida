"""Contenido activo dentro de documentos de ofimática, sobre el XML ya interpretado (entidades y comillas resueltas)."""
from __future__ import annotations

import io
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from lxml import etree

_OPCIONES = {"resolve_entities": False, "no_network": True, "load_dtd": False, "huge_tree": True, "recover": True,
             "remove_comments": True, "remove_pis": True}
_PARSER = etree.XMLParser(**_OPCIONES)
_ELEMENTOS_POR_REVISION = 8192
_MIN_VALOR_ACTIVO = 6


def arbol_xml(datos: bytes) -> etree._Element | None:
    try:
        return etree.fromstring(datos, _PARSER)
    except (etree.XMLSyntaxError, ValueError):
        return None


def _local(nombre: object) -> str:
    """Nombre local en minúsculas, con espacio de nombres (`{...}x`) o con un prefijo sin declarar (`w:x`)."""
    return str(nombre).rsplit("}", 1)[-1].rsplit(":", 1)[-1].lower()


@dataclass
class ParteXML:
    raiz: str = ""
    campos: set[str] = field(default_factory=set)
    formulas: set[str] = field(default_factory=set)
    elementos: set[str] = field(default_factory=set)
    relacion_peligrosa: bool = False
    relacion_a_macrohoja: bool = False
    tipo_de_macrohoja: bool = False
    accion_ejecutable: bool = False
    macro_odf: bool = False
    dde_odf: bool = False
    entidades: bool = False
    anidamiento_excesivo: bool = False


_ELEMENTOS_DE_CAMPO = frozenset({"fldsimple", "fldchar"})
_ELEMENTOS_DE_INTERES = frozenset({"ddelink", "olelink", "event-listener", "dde-connection-decl", "dde-link",
                                   "dde-source", "section-source", "table-source"})
_ELEMENTOS_FORMULA = frozenset({"f", "formula", "formula1", "formula2", "definedname", "calculatedcolumnformula",
                                "totalsrowformula"})


class _Vencido(Exception):
    pass


def analizar_parte(datos: bytes, vencido: Callable[[], bool] | None = None) -> ParteXML | None:
    parte = ParteXML()
    revision = _Revision(parte, vencido)
    parser = etree.XMLParser(target=revision, **_OPCIONES)
    try:
        etree.fromstring(datos, parser)
    except (etree.XMLSyntaxError, ValueError, _Vencido):
        pass
    revision.terminar()
    parte.anidamiento_excesivo = anidamiento_excesivo(parser.error_log)
    if any(marca in datos for marca in _MARCAS_DE_ENTIDAD):
        parte.entidades = _declara_entidades(datos)
    return parte if parte.raiz or parte.entidades else None


_MARCAS_DE_ENTIDAD = tuple("<!ENTITY".encode(codificacion) for codificacion in ("ascii", "utf-16-le", "utf-16-be"))


def _declara_entidades(datos: bytes) -> bool:
    try:
        for _, elemento in etree.iterparse(io.BytesIO(datos), events=("start",), **_OPCIONES):
            dtd = elemento.getroottree().docinfo.internalDTD
            return dtd is not None and next(iter(dtd.iterentities()), None) is not None
    except (etree.XMLSyntaxError, ValueError):
        pass
    return True


def anidamiento_excesivo(errores) -> bool:
    return any("Excessive depth" in (error.message or "") for error in errores)


class _Revision:

    def __init__(self, parte: ParteXML, vencido: Callable[[], bool] | None) -> None:
        self.parte = parte
        self.vencido = vencido
        self.campos = _Campos(lambda instruccion: parte.campos.add(campo_activo(instruccion) or ""))
        self.nombres: dict[str, str] = {}
        self.abierto: str | None = None
        self.tramos: list[str] = []
        self.vistos = 0

    def start(self, etiqueta: str, atributos) -> None:
        nombre = self.nombres.get(etiqueta)
        if nombre is None:
            nombre = self.nombres[etiqueta] = _local(etiqueta)
        parte = self.parte
        parte.raiz = parte.raiz or nombre
        if self.abierto is not None:
            self._cerrar_texto()
        if nombre == "instrtext" or nombre in _ELEMENTOS_FORMULA:
            self.abierto = nombre
        elif nombre in _ELEMENTOS_DE_CAMPO:
            self.campos.agregar(nombre, atributos)
        elif nombre in _ELEMENTOS_DE_INTERES:
            parte.elementos.add(nombre)
        elif nombre == "relationship":
            _revisar_relacion(atributos, parte)
        elif nombre in ("override", "default"):
            parte.tipo_de_macrohoja = parte.tipo_de_macrohoja or es_macrohoja(atributos.get("ContentType") or "")
        for clave, valor in atributos.items():
            if len(valor) >= _MIN_VALOR_ACTIVO:
                _revisar_atributo(clave, valor, parte)
        self.vistos += 1
        if self.vencido is not None and not self.vistos % _ELEMENTOS_POR_REVISION and self.vencido():
            raise _Vencido

    def data(self, texto: str) -> None:
        if self.abierto is not None:
            self.tramos.append(texto)

    def end(self, etiqueta: str) -> None:
        if self.abierto is not None:
            self._cerrar_texto()

    def close(self) -> None:
        return None

    def _cerrar_texto(self) -> None:
        # como `.text`: el texto del elemento llega hasta su primer hijo
        nombre, texto = self.abierto, "".join(self.tramos)
        self.abierto, self.tramos = None, []
        if nombre == "instrtext":
            self.campos.texto(texto)
        elif texto:
            self.parte.formulas.add(formula_peligrosa(texto) or "")

    def terminar(self) -> None:
        if self.abierto is not None:
            self._cerrar_texto()
        self.campos.cerrar()


def _revisar_atributo(clave: str, valor: str, parte: ParteXML) -> None:
    minusculas = valor.lower()
    if "ppaction" in minusculas and _RE_ESPACIO.sub("", minusculas).startswith(_ACCIONES_EJECUTABLES):
        parte.accion_ejecutable = True
    if "vnd.sun.star.script:" in minusculas or "macro:" in minusculas:
        parte.macro_odf = True
    if clave.endswith("formula") and _local(clave) == "formula" and _RE_FUNCION_ODF.search(
            _RE_TOKENS_FORMULA.sub(_vaciar_texto, valor)):
        parte.dde_odf = True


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
    def __init__(self, registrar: Callable[[str], object]) -> None:
        self.registrar = registrar
        self.pila: list[list[str] | None] = []
        self.sueltos: list[str] = []

    def agregar(self, nombre: str, atributos) -> None:
        if nombre == "fldsimple":
            for instruccion in (v for k, v in atributos.items() if _local(k) == "instr"):
                self.registrar(instruccion)
        else:
            tipo = next((v for k, v in atributos.items() if _local(k) == "fldchartype"), "").strip().lower()
            self._marca(tipo)

    def texto(self, texto: str) -> None:
        destino = self.pila[-1] if self.pila else self.sueltos
        if destino is not None:
            destino.append(texto)

    def _marca(self, tipo: str) -> None:
        if tipo == "begin":
            self._vaciar_sueltos()
            self.pila.append([])
        elif tipo in ("separate", "end") and self.pila:
            if self.pila[-1] is not None:
                self.registrar("".join(self.pila[-1]))
                self.pila[-1] = None
            if tipo == "end":
                self.pila.pop()

    def _vaciar_sueltos(self) -> None:
        if self.sueltos:
            self.registrar("".join(self.sueltos))
            self.sueltos = []

    def cerrar(self) -> None:
        self._vaciar_sueltos()
        for tramos in self.pila:
            if tramos is not None:
                self.registrar("".join(tramos))


_RELACIONES_ACTIVAS = frozenset({"attachedtemplate", "oleobject", "frame", "subdocument", "afchunk", "package",
                                 "control"})
_RELACIONES_A_PEDIDO = frozenset({"hyperlink", "externallinkpath"})


def _revisar_relacion(relacion, parte: ParteXML) -> None:
    tipo = relacion.get("Type") or ""
    parte.relacion_a_macrohoja = parte.relacion_a_macrohoja or es_macrohoja(tipo)
    if (relacion.get("TargetMode") or "").strip().lower() != "external":
        return
    tipo = tipo.strip().rstrip("/").rsplit("/", 1)[-1].lower()
    destino = relacion.get("Target") or ""
    if tipo in _RELACIONES_ACTIVAS or (tipo not in _RELACIONES_A_PEDIDO and ruta_de_red(destino)):
        parte.relacion_peligrosa = True


def es_macrohoja(tipo_o_ruta: str) -> bool:
    texto = tipo_o_ruta.lower()
    return "macrosheet" in texto or texto.startswith(("xl/macrosheets/", "xl/intlmacrosheets/"))


_RE_FUNCION_PELIGROSA = re.compile(r"(?<![\w.])(?:_xlfn\.|_xll\.)?(?:WEBSERVICE|CALL|REGISTER(?:\.ID)?|EXEC)\s*\(",
                                   re.IGNORECASE)
_RE_TOKENS_FORMULA = re.compile(r'"(?:[^"]|"")*+"|\'(?:[^\']|\'\')*+\'|\|')


def formula_peligrosa(formula: str) -> str | None:
    if "|" in formula and any(m.group(0) == "|" for m in _RE_TOKENS_FORMULA.finditer(formula)):
        return "dde"
    if _RE_FUNCION_PELIGROSA.search(_RE_TOKENS_FORMULA.sub(_vaciar_texto, formula)):
        return "funcion"
    return None


def _vaciar_texto(m: re.Match[str]) -> str:
    return '""' if m.group(0).startswith('"') else m.group(0)


_ACCIONES_EJECUTABLES = ("ppaction://program", "ppaction://macro", "ppaction://ole")
_RE_ESPACIO = re.compile(r"\s")
_RE_FUNCION_ODF = re.compile(r"(?<![\w.])(?:DDE|WEBSERVICE)\s*\(", re.IGNORECASE)


def activo_odf(parte: ParteXML) -> set[str]:
    codigos: set[str] = set()
    if "event-listener" in parte.elementos or parte.macro_odf:
        codigos.add("macros")
    if parte.elementos & {"dde-connection-decl", "dde-link", "dde-source"} or parte.dde_odf:
        codigos.add("odf_dde")
    if parte.elementos & {"section-source", "table-source"}:
        codigos.add("odf_referencia_externa")
    return codigos


_RE_TOKEN_RTF = re.compile(rb"\\'([0-9a-fA-F]{2})|\\([a-zA-Z]{1,32})(-?\d{1,10})? ?|\\([^a-zA-Z])|([{}])|"
                           rb"([^\\{}\r\n]+)|[\r\n]+")
_MAX_BIN_RTF = 1 << 31


_TOKENS_POR_REVISION = 65536


def instrucciones_rtf(contenido: bytes, vencido: Callable[[], bool] | None = None) -> list[bytes]:
    if b"\\fldinst" not in contenido:
        return []
    vistos = 0
    instrucciones: list[bytearray] = []
    pila: list[bytearray | None] = []
    actual: bytearray | None = None
    inicio_de_grupo = ignorable = False
    posicion, largo = 0, len(contenido)
    while posicion < largo:
        vistos += 1
        if vencido is not None and vistos % _TOKENS_POR_REVISION == 0 and vencido():
            break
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
