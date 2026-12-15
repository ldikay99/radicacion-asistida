"""Office 97-2003."""
from __future__ import annotations

import io
import struct

from radicacion.p1_recepcion.formatos.base import (
    Contexto,
    Danado,
    DocumentoExtraido,
    Formato,
    NoSoportado,
    PaginaExtraida,
    Protegido,
)

MIME_DOC = "application/msword"
MIME_PPT = "application/vnd.ms-powerpoint"
_IDENTIFICADOR_WORD = 0xA5EC
_INDICE_CLX = 33
_MAX_PIEZAS = 1_000_000
_MAX_PROFUNDIDAD_PPT = 64
_TEXTO_UTF16, _TEXTO_8BITS = 0x0FA0, 0x0FA8
_CIFRADO_PPT = 0x2F14
_PLANTILLAS_PPT = frozenset({0x03F8, 0x0FC9})
_CONTROLES_DOC = {"\r": "\n", "\x0b": "\n", "\x0c": "\n\n", "\x0e": "\n\n", "\x1e": "-", "\x1f": "", "\x01": "",
                  "\x02": "", "\x03": "", "\x04": "", "\x05": "", "\x08": "", "\x00": ""}


class _Doc:
    def __init__(self, contenido: bytes) -> None:
        import olefile

        try:
            with olefile.OleFileIO(io.BytesIO(contenido)) as ole:
                self.documento = ole.openstream("WordDocument").read()
                fib = self.documento
                if len(fib) < 0x22 or struct.unpack_from("<H", fib, 0)[0] != _IDENTIFICADOR_WORD:
                    raise Danado("doc_danado")
                banderas = struct.unpack_from("<H", fib, 0x0A)[0]
                if banderas & 0x0100 or banderas & 0x8000:
                    raise Protegido("office_con_clave")
                if struct.unpack_from("<H", fib, 2)[0] < 101:
                    raise NoSoportado("doc_word95")
                nombre_tabla = "1Table" if banderas & 0x0200 else "0Table"
                if not ole.exists(nombre_tabla):
                    raise Danado("doc_danado")
                self.tabla = ole.openstream(nombre_tabla).read()
        except (OSError, ValueError, struct.error) as e:
            raise Danado("doc_danado") from e

    def texto_crudo(self) -> str:
        fc, lcb = self._clx()
        clx = self.tabla[fc:fc + lcb]
        posicion = 0
        while posicion < len(clx) and clx[posicion] == 0x01:
            posicion += 3 + struct.unpack_from("<h", clx, posicion + 1)[0]
        if posicion + 5 > len(clx) or clx[posicion] != 0x02:
            raise Danado("doc_danado")
        largo = struct.unpack_from("<I", clx, posicion + 1)[0]
        plc = clx[posicion + 5:posicion + 5 + largo]
        piezas = (len(plc) - 4) // 12
        if piezas <= 0 or piezas > _MAX_PIEZAS:
            raise Danado("doc_danado")
        cps = struct.unpack_from(f"<{piezas + 1}I", plc, 0)
        partes: list[str] = []
        for i in range(piezas):
            cantidad = max(cps[i + 1] - cps[i], 0)
            fc_pieza = struct.unpack_from("<I", plc, 4 * (piezas + 1) + 8 * i + 2)[0]
            if fc_pieza & 0x40000000:
                inicio = (fc_pieza & 0x3FFFFFFF) // 2
                partes.append(self.documento[inicio:inicio + cantidad].decode("cp1252", errors="replace"))
            else:
                inicio = fc_pieza & 0x3FFFFFFF
                partes.append(self.documento[inicio:inicio + 2 * cantidad].decode("utf-16-le", errors="replace"))
        return "".join(partes)

    def _clx(self) -> tuple[int, int]:
        fib = self.documento
        posicion = 32
        csw = struct.unpack_from("<H", fib, posicion)[0]
        posicion += 2 + 2 * csw
        cslw = struct.unpack_from("<H", fib, posicion)[0]
        posicion += 2 + 4 * cslw
        pares = struct.unpack_from("<H", fib, posicion)[0]
        posicion += 2
        if pares <= _INDICE_CLX:
            raise Danado("doc_danado")
        fc, lcb = struct.unpack_from("<II", fib, posicion + 8 * _INDICE_CLX)
        if lcb == 0 or fc + lcb > len(self.tabla):
            raise Danado("doc_danado")
        return fc, lcb


def texto_y_campos_doc(contenido: bytes) -> tuple[str, list[str]]:
    """Texto visible del DOC y las instrucciones de sus campos (para la revisión de seguridad)."""
    crudo = _Doc(contenido).texto_crudo()
    visible: list[str] = []
    instrucciones: list[str] = []
    pila: list[list[str] | None] = []
    for caracter in crudo:
        if caracter == "\x13":
            pila.append([])
            continue
        if caracter == "\x14" and pila:
            if pila[-1] is not None:
                instrucciones.append("".join(pila[-1]))
            pila[-1] = None
            continue
        if caracter == "\x15" and pila:
            if pila[-1] is not None:
                instrucciones.append("".join(pila[-1]))
            pila.pop()
            continue
        if pila and pila[-1] is not None:
            pila[-1].append(caracter)
            continue
        visible.append(caracter)
    return _limpiar_doc("".join(visible)), instrucciones


def _limpiar_doc(texto: str) -> str:
    texto = texto.replace("\x07\x07", " |\n").replace("\x07", " | ")
    texto = "".join(_CONTROLES_DOC.get(c, c) for c in texto)
    lineas = (" ".join(linea.split()).strip(" |").strip() for linea in texto.split("\n"))
    salida: list[str] = []
    for linea in lineas:
        if linea or (salida and salida[-1]):
            salida.append(linea)
    return "\n".join(salida).strip()


def extraer_doc(contenido: bytes, ctx: Contexto) -> DocumentoExtraido:
    if not ctx.inicio:
        return DocumentoExtraido()
    texto, _ = texto_y_campos_doc(contenido)
    return DocumentoExtraido(paginas=[PaginaExtraida(None, texto)])


def _registros_ppt(datos: bytes, inicio: int, fin: int, profundidad: int, salida: list[str]) -> None:
    posicion = inicio
    while posicion + 8 <= fin:
        version_instancia, tipo, largo = struct.unpack_from("<HHI", datos, posicion)
        cuerpo, posicion = posicion + 8, posicion + 8 + largo
        if posicion > fin:
            return
        if tipo == _CIFRADO_PPT:
            raise Protegido("office_con_clave")
        if tipo in _PLANTILLAS_PPT:
            continue
        if version_instancia & 0x000F == 0x000F:
            if profundidad >= _MAX_PROFUNDIDAD_PPT:
                raise Danado("ppt_danado")
            _registros_ppt(datos, cuerpo, posicion, profundidad + 1, salida)
        elif tipo == _TEXTO_UTF16:
            salida.append(datos[cuerpo:posicion].decode("utf-16-le", errors="replace"))
        elif tipo == _TEXTO_8BITS:
            salida.append(datos[cuerpo:posicion].decode("cp1252", errors="replace"))


def texto_ppt(contenido: bytes) -> str:
    import olefile

    try:
        with olefile.OleFileIO(io.BytesIO(contenido)) as ole:
            if ole.exists("EncryptedSummary"):
                raise Protegido("office_con_clave")
            datos = ole.openstream("PowerPoint Document").read()
    except (OSError, ValueError) as e:
        raise Danado("ppt_danado") from e
    textos: list[str] = []
    try:
        _registros_ppt(datos, 0, len(datos), 0, textos)
    except struct.error as e:
        raise Danado("ppt_danado") from e
    vistos: set[str] = set()
    salida: list[str] = []
    for texto in textos:
        limpio = "\n".join(" ".join(linea.split()) for linea in texto.replace("\x0b", "\r").split("\r")).strip()
        if limpio and limpio not in vistos:
            vistos.add(limpio)
            salida.append(limpio)
    return "\n\n".join(salida)


def extraer_ppt(contenido: bytes, ctx: Contexto) -> DocumentoExtraido:
    if not ctx.inicio:
        return DocumentoExtraido()
    return DocumentoExtraido(paginas=[PaginaExtraida(None, texto_ppt(contenido))])


FORMATOS = (
    Formato("doc", frozenset({MIME_DOC}), extraer_doc),
    Formato("ppt", frozenset({MIME_PPT}), extraer_ppt),
)
