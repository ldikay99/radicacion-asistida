from __future__ import annotations

import io
import re

from lxml import etree
from PIL import Image

from radicacion.p1_recepcion.formatos.base import (
    Aviso,
    Contexto,
    Danado,
    DocumentoExtraido,
    Formato,
    PaginaExtraida,
    Protegido,
    RegionImagen,
)
from radicacion.p1_recepcion.formatos.ocultos import (
    TAMANO_MINIMO_VISIBLE_PT,
    avisar_ocultos,
    aviso_oculto,
    con_datos,
    hex_blanco,
)
from radicacion.p1_recepcion.ocr.metricas import UMBRALES
from radicacion.p1_recepcion.ocr.preprocesamiento import abrir, para_ocr
from radicacion.seguridad.instrucciones import estilo_oculta

MIME_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
MIME_PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
MIME_DOCM = "application/vnd.ms-word.document.macroEnabled.12"
MIME_PPTM = "application/vnd.ms-powerpoint.presentation.macroEnabled.12"
_TIPOS_SIN_MACROS = (
    (b"application/vnd.ms-word.document.macroEnabled.main+xml",
     b"application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"),
    (b"application/vnd.ms-word.template.macroEnabledTemplate.main+xml",
     b"application/vnd.openxmlformats-officedocument.wordprocessingml.template.main+xml"),
    (b"application/vnd.ms-powerpoint.presentation.macroEnabled.main+xml",
     b"application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"),
    (b"application/vnd.ms-powerpoint.slideshow.macroEnabled.main+xml",
     b"application/vnd.openxmlformats-officedocument.presentationml.slideshow.main+xml"),
    (b"application/vnd.ms-powerpoint.template.macroEnabled.main+xml",
     b"application/vnd.openxmlformats-officedocument.presentationml.template.main+xml"),
)
MIME_OFFICE_CIFRADO = "application/x-office-cifrado"

_NS = {
    "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "v": "urn:schemas-microsoft-com:vml",
    "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006",
}
_CUADROS = etree.XPath(".//w:txbxContent[not(ancestor::mc:Fallback)]", namespaces=_NS)
_PARRAFOS = etree.XPath(".//w:p", namespaces=_NS)
_TEXTOS = etree.XPath(".//w:t[not(ancestor::w:txbxContent)]", namespaces=_NS)
_TEXTOS_CUADRO = etree.XPath(".//w:t", namespaces=_NS)
_IMAGENES = etree.XPath(".//a:blip/@r:embed[not(ancestor::mc:Fallback)] | "
                        ".//v:imagedata/@r:id[not(ancestor::mc:Fallback)]", namespaces=_NS)
_NOTAS = etree.XPath("/w:footnotes/w:footnote[not(@w:type)] | /w:endnotes/w:endnote[not(@w:type)]", namespaces=_NS)
_PARSER_SEGURO = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)
_FALSOS = frozenset({"0", "false", "off"})
_TEMA_BLANCO = frozenset({"background1", "bg1"})
_PARTES_DE_TEXTO = re.compile(r"/word/(?:document|header\d*|footer\d*)\.xml")
_NS_DIBUJO = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
_POR_DEFECTO = ""
_ESCALA_MINIMA_VISIBLE = 20
# 22 pulgadas: más que el ancho o el alto de cualquier hoja de oficina.
_EMU_FUERA_DE_LA_HOJA = 22 * 914_400


def _w(nombre: str) -> str:
    return f"{{{_NS['w']}}}{nombre}"


def _con_relleno(elemento) -> bool:
    sombra = elemento.find(_w("shd")) if elemento is not None else None
    relleno = sombra.get(_w("fill")) if sombra is not None else None
    return bool(relleno) and relleno != "auto" and not hex_blanco(relleno)


def _propiedades(rpr) -> dict[str, bool]:
    if rpr is None:
        return {}
    propias: dict[str, bool] = {}
    vanish, color, tamano, resaltado, escala = (rpr.find(_w(n)) for n in ("vanish", "color", "sz", "highlight", "w"))
    if vanish is not None:
        propias["vanish"] = (vanish.get(_w("val")) or "1").lower() not in _FALSOS
    if color is not None:
        propias["blanco"] = hex_blanco(color.get(_w("val"))) or color.get(_w("themeColor")) in _TEMA_BLANCO
    if tamano is not None:
        valor = tamano.get(_w("val")) or ""
        propias["chico"] = valor.isdigit() and int(valor) < 2 * TAMANO_MINIMO_VISIBLE_PT
    if escala is not None:
        # Ancho de letra en porcentaje: por debajo del 20 % una letra de 10 pt mide menos de 2 pt de ancho.
        valor = (escala.get(_w("val")) or "").rstrip("%")
        propias["estrecho"] = valor.isdigit() and int(valor) < _ESCALA_MINIMA_VISIBLE
    if _con_relleno(rpr) or (resaltado is not None and resaltado.get(_w("val")) not in (None, "none")):
        propias["fondo"] = True
    return propias


def _estilos(raiz) -> dict[str, dict[str, bool]]:
    crudos = {}
    parrafo_por_defecto = None
    for estilo in raiz.iter(_w("style")):
        base = estilo.find(_w("basedOn"))
        crudos[estilo.get(_w("styleId"))] = (base.get(_w("val")) if base is not None else None,
                                             _propiedades(estilo.find(_w("rPr"))))
        if estilo.get(_w("type")) == "paragraph" and (estilo.get(_w("default")) or "0").lower() not in _FALSOS:
            parrafo_por_defecto = estilo.get(_w("styleId"))

    def resolver(nombre: str | None, vistos: frozenset[str] = frozenset()) -> dict[str, bool]:
        if nombre not in crudos or nombre in vistos:
            return {}
        base, propias = crudos[nombre]
        return {**resolver(base, vistos | {nombre}), **propias}

    documento = raiz.find(f"{_w('docDefaults')}/{_w('rPrDefault')}/{_w('rPr')}")
    resueltos = {nombre: resolver(nombre) for nombre in crudos}
    resueltos[_POR_DEFECTO] = {**_propiedades(documento), **resolver(parrafo_por_defecto)}
    return resueltos


def _estilo_de(elemento, nombre: str) -> str | None:
    hijo = elemento.find(_w(nombre)) if elemento is not None else None
    return hijo.get(_w("val")) if hijo is not None else None


def _texto_oculto(corrida, estilos: dict[str, dict[str, bool]], sobre_fondo: bool) -> bool:
    rpr = corrida.find(_w("rPr"))
    parrafo = next(corrida.iterancestors(_w("p")), None)
    del_parrafo = _estilo_de(parrafo.find(_w("pPr")) if parrafo is not None else None, "pStyle")
    efectivas = {**estilos.get(_POR_DEFECTO, {}), **estilos.get(del_parrafo, {}),
                 **estilos.get(_estilo_de(rpr, "rStyle"), {}), **_propiedades(rpr)}
    if efectivas.get("vanish"):
        return True
    if not "".join(t.text or "" for t in corrida.iter(_w("t"))).strip():
        return False
    if efectivas.get("chico") or efectivas.get("estrecho"):
        return True
    if not efectivas.get("blanco") or efectivas.get("fondo") or sobre_fondo:
        return False
    celda = next(corrida.iterancestors(_w("tc")), None)
    return not (next(corrida.iterancestors(_w("txbxContent")), None) is not None
                or _con_relleno(parrafo.find(_w("pPr")) if parrafo is not None else None)
                or _con_relleno(celda.find(_w("tcPr")) if celda is not None else None))


def _quitar_ocultos(raiz, estilos: dict[str, dict[str, bool]], sobre_fondo: bool) -> list[str]:
    quitado = []
    for cuadro in list(raiz.iter(_w("txbxContent"))):
        if _forma_oculta(cuadro):
            quitado.append(" ".join(t.text or "" for t in cuadro.iter(_w("t"))))
            for hijo in list(cuadro):
                cuadro.remove(hijo)
    for corrida in list(raiz.iter(_w("r"))):
        if corrida.getparent() is not None and _texto_oculto(corrida, estilos, sobre_fondo):
            quitado.append("".join(t.text or "" for t in corrida.iter(_w("t"))))
            corrida.getparent().remove(corrida)
    return quitado


def _forma_oculta(cuadro) -> bool:
    for ancestro in cuadro.iterancestors():
        etiqueta = etree.QName(ancestro)
        if etiqueta.namespace == _NS["v"] and estilo_oculta(ancestro.get("style") or ""):
            return True
        if etiqueta.namespace == _NS_DIBUJO and etiqueta.localname in ("anchor", "inline"):
            propiedades = ancestro.find(f"{{{_NS_DIBUJO}}}docPr")
            if propiedades is not None and (propiedades.get("hidden") or "0").lower() not in _FALSOS:
                return True
            return any((d.text or "").strip().lstrip("-").isdigit() and abs(int(d.text)) > _EMU_FUERA_DE_LA_HOJA
                       for d in ancestro.iter(f"{{{_NS_DIBUJO}}}posOffset"))
    return False


def _fondo_de_pagina(documento) -> bool:
    fondo = documento.element.find(_w("background"))
    color = fondo.get(_w("color")) if fondo is not None else None
    return bool(color) and color != "auto" and not hex_blanco(color)


def _quitar_ocultos_docx(documento, estilos: dict[str, dict[str, bool]], sobre_fondo: bool) -> list[str]:
    quitado: list[str] = []
    for parte in documento.part.package.iter_parts():
        if _PARTES_DE_TEXTO.fullmatch(str(parte.partname)) and hasattr(parte, "element"):
            quitado += _quitar_ocultos(parte.element, estilos, sobre_fondo)
    return quitado


class Segmentos:
    def __init__(self, ctx: Contexto) -> None:
        self.ctx = ctx
        self.paginas: list[PaginaExtraida] = []
        self.avisos: list[Aviso] = []
        self._texto: list[str] = []
        self._vistas: set[str] = set()

    def texto(self, valor: str) -> None:
        if valor.strip():
            self._texto.append(valor.strip())

    def imagen(self, nombre: str, blob: bytes) -> None:
        """`nombre`: ruta de la imagen dentro del paquete (una imagen repetida se lee una vez)."""
        if nombre in self._vistas:
            return
        self._vistas.add(nombre)
        lista = imagen_para_ocr(blob, self.avisos)
        if lista is None:
            return
        self._cerrar()
        self.paginas.append(PaginaExtraida(None, imagen=lista[0], mime_imagen=lista[1],
                                           clave=f"{self.ctx.sha256}:{nombre}"))

    def _cerrar(self) -> None:
        if self._texto:
            self.paginas.append(PaginaExtraida(None, "\n\n".join(self._texto)))
            self._texto = []

    def resultado(self) -> DocumentoExtraido:
        self._cerrar()
        return DocumentoExtraido(paginas=self.paginas, avisos=self.avisos)


def imagen_para_ocr(blob: bytes, avisos: list[Aviso]) -> tuple[bytes, str, int] | None:
    """Bytes, tipo y ancho original en píxeles; None si es un logo o icono (< 50.000 px) o no se decodifica."""
    try:
        imagen = abrir(blob)
        if imagen.width * imagen.height < UMBRALES.min_pixeles_imagen:
            return None
        imagen.load()
    except Image.DecompressionBombError:
        avisos.append(Aviso("excedido", "imagen incrustada demasiado grande"))
        return None
    except Exception:  # noqa: BLE001 - EMF/WMF u otra imagen no decodificable: se informa y se sigue
        avisos.append(Aviso("no_soportado", "imagen incrustada no decodificable"))
        return None
    return (*para_ocr(imagen, blob), imagen.width)


def region(blob: bytes, caja: tuple[float, float, float, float], ancho_pulgadas: float,
           avisos: list[Aviso]) -> RegionImagen | None:
    lista = imagen_para_ocr(blob, avisos)
    if lista is None:
        return None
    datos, mime, ancho_px = lista
    caja = tuple(min(max(v, 0.0), 1.0) for v in caja)
    return RegionImagen(datos, mime, caja, ancho_px / max(ancho_pulgadas, 1e-6) <= UMBRALES.ppp_baja_resolucion)


def sin_macros(contenido: bytes) -> bytes:
    import zipfile

    try:
        with zipfile.ZipFile(io.BytesIO(contenido)) as origen:
            nombre = next((n for n in origen.namelist() if n.lower() == "[content_types].xml"), None)
            tipos = origen.read(nombre) if nombre else b""
            if not any(viejo in tipos for viejo, _ in _TIPOS_SIN_MACROS):
                return contenido
            for viejo, nuevo in _TIPOS_SIN_MACROS:
                tipos = tipos.replace(viejo, nuevo)
            salida = io.BytesIO()
            with zipfile.ZipFile(salida, "w", zipfile.ZIP_DEFLATED) as destino:
                for info in origen.infolist():
                    destino.writestr(info, tipos if info.filename == nombre else origen.read(info))
            return salida.getvalue()
    except (zipfile.BadZipFile, OSError, RuntimeError, ValueError, KeyError, EOFError) as e:
        raise Danado("ooxml_danado") from e


def extraer_docx(contenido: bytes, ctx: Contexto) -> DocumentoExtraido:
    if not ctx.inicio:
        return DocumentoExtraido()
    from docx import Document

    try:
        documento = Document(io.BytesIO(sin_macros(contenido)))
    except Exception as e:  # noqa: BLE001 - python-docx lanza tipos variados ante un paquete dañado
        raise Danado("docx_danado") from e
    segmentos = Segmentos(ctx)
    estilos, sobre_fondo = _estilos(documento.styles.element), _fondo_de_pagina(documento)
    quitado = _quitar_ocultos_docx(documento, estilos, sobre_fondo)
    partes_vistas: set[str] = set()
    for seccion in documento.sections:
        for encabezado in (seccion.first_page_header, seccion.header, seccion.even_page_header):
            _contenedor(encabezado, segmentos, partes_vistas)
    _bloques(documento, documento.part, segmentos)
    for seccion in documento.sections:
        for pie in (seccion.first_page_footer, seccion.footer, seccion.even_page_footer):
            _contenedor(pie, segmentos, partes_vistas)
    quitado += _notas(documento, segmentos, estilos, sobre_fondo)
    avisar_ocultos(segmentos.avisos, quitado)
    return segmentos.resultado()


def _contenedor(encabezado, segmentos: Segmentos, vistas: set[str]) -> None:
    if encabezado.is_linked_to_previous:
        return
    parte = encabezado.part
    if parte.partname in vistas:
        return
    vistas.add(parte.partname)
    _bloques(encabezado, parte, segmentos)


def _bloques(contenedor, parte, segmentos: Segmentos) -> None:
    from docx.table import Table

    for bloque in contenedor.iter_inner_content():
        if isinstance(bloque, Table):
            segmentos.texto(_tabla(bloque))
        else:
            _parrafo(bloque._p, parte, segmentos)


def _parrafo(elemento, parte, segmentos: Segmentos) -> None:
    segmentos.texto(_texto(elemento))
    for cuadro in _CUADROS(elemento):
        for p in _PARRAFOS(cuadro):
            segmentos.texto(_texto(p, _TEXTOS_CUADRO))
    for rid in _IMAGENES(elemento):
        relacionada = parte.related_parts.get(str(rid))
        if relacionada is not None:
            segmentos.imagen(str(relacionada.partname), relacionada.blob)


def _texto(elemento, consulta=_TEXTOS) -> str:
    return "".join(t.text or "" for t in consulta(elemento))


def _tabla(tabla) -> str:
    filas = [_unir_celdas(c.text for c in fila.cells) for fila in tabla.rows]
    return "\n".join(f for f in filas if f)


def _unir_celdas(celdas) -> str:
    """Une celdas sin repetir las combinadas (python-docx repite la celda combinada)."""
    vistas: list[str] = []
    for c in celdas:
        limpio = " ".join(c.split())
        if limpio and (not vistas or vistas[-1] != limpio):
            vistas.append(limpio)
    return " | ".join(vistas)


def _notas(documento, segmentos: Segmentos, estilos: dict[str, dict[str, bool]], sobre_fondo: bool) -> list[str]:
    quitado: list[str] = []
    for parte in documento.part.package.iter_parts():
        if str(parte.partname) not in ("/word/footnotes.xml", "/word/endnotes.xml"):
            continue
        try:
            raiz = etree.fromstring(parte.blob, _PARSER_SEGURO)
        except etree.XMLSyntaxError:
            segmentos.avisos.append(Aviso("danado", str(parte.partname)))
            continue
        quitado += _quitar_ocultos(raiz, estilos, sobre_fondo)
        for nota in _NOTAS(raiz):
            segmentos.texto(" ".join(_texto(p) for p in _PARRAFOS(nota)))
    return quitado


_EMU_POR_PULGADA = 914_400


def extraer_pptx(contenido: bytes, ctx: Contexto) -> DocumentoExtraido:
    from pptx import Presentation

    try:
        presentacion = Presentation(io.BytesIO(sin_macros(contenido)))
        diapositivas = list(presentacion.slides)
    except Exception as e:  # noqa: BLE001 - python-pptx lanza tipos variados ante un paquete dañado
        raise Danado("pptx_danado") from e
    ancho, alto = presentacion.slide_width or 1, presentacion.slide_height or 1
    limite = min(len(diapositivas), ctx.cfg.max_paginas_pdf)
    resultado = DocumentoExtraido(total_paginas=limite)
    rango = ctx.rango(limite)
    for i in rango:
        diapositiva = diapositivas[i]
        pagina = PaginaExtraida(i + 1, clave=ctx.clave(i + 1))
        ocultos = _OcultosPptx(diapositiva, (ancho, alto))
        textos = [_formas_pptx(diapositiva.shapes, pagina, (ancho, alto), resultado.avisos, ocultos)]
        if diapositiva.has_notes_slide and diapositiva.notes_slide.notes_text_frame is not None:
            notas = diapositiva.notes_slide.notes_text_frame.text
            textos.append(notas)
            # Las notas se leen, pero no están en la diapositiva: con datos, el caso lo revisa una persona.
            if con_datos(notas):
                resultado.avisos.append(aviso_oculto(notas, f"notas de la diapositiva {i + 1}"))
        if (diapositiva._element.get("show") or "1").lower() in _FALSOS:
            ocultos.quitado += textos
            textos, pagina.regiones = [], []
        pagina.texto = "\n\n".join(t.strip() for t in textos if t.strip())
        avisar_ocultos(resultado.avisos, ocultos.quitado, f"diapositiva {i + 1}")
        resultado.paginas.append(pagina)
    if len(diapositivas) > limite and len(rango) and rango.stop == limite:
        resultado.avisos.append(Aviso("paginas_truncadas", f"max_paginas_pdf={ctx.cfg.max_paginas_pdf}"))
    return resultado


_NS_P = "http://schemas.openxmlformats.org/presentationml/2006/main"
_RELLENOS = tuple(f"{{{_NS['a']}}}{n}" for n in ("solidFill", "gradFill", "blipFill", "pattFill"))
_TEMA_CLARO = frozenset({"bg1", "lt1"})


def _a(nombre: str) -> str:
    return f"{{{_NS['a']}}}{nombre}"


def _caja_pptx(forma) -> tuple[int, int, int, int] | None:
    try:
        x, y, ancho, alto = forma.left, forma.top, forma.width, forma.height
    except (AttributeError, ValueError, TypeError):
        return None
    return None if None in (x, y, ancho, alto) else (x, y, x + ancho, y + alto)


def _dibuja_fondo(elemento) -> bool:
    propiedades = elemento.find(f"{{{_NS_P}}}spPr")
    if propiedades is not None and propiedades.find(_a("noFill")) is not None:
        return False
    return elemento.tag == f"{{{_NS_P}}}pic" or elemento.find(f"{{{_NS_P}}}style") is not None \
        or (propiedades is not None and any(propiedades.find(r) is not None for r in _RELLENOS))


class _OcultosPptx:

    def __init__(self, diapositiva, tamano: tuple[int, int]) -> None:
        self.quitado: list[str] = []
        self.tamano = tamano
        capas = [diapositiva]
        try:
            capas += [diapositiva.slide_layout, diapositiva.slide_layout.slide_master]
        except Exception:  # noqa: BLE001 - sin diseño o patrón legibles: se decide con la diapositiva
            pass
        self.fondo_blanco = self._fondo_blanco(capas)
        self.fondos = [(forma._element, caja) for capa in capas for forma in capa.shapes
                       if _dibuja_fondo(forma._element) and (caja := _caja_pptx(forma)) is not None]

    @staticmethod
    def _fondo_blanco(capas: list) -> bool:
        mapa = capas[-1]._element.find(f"{{{_NS_P}}}clrMap")
        for capa in capas:
            fondo = capa._element.find(f".//{{{_NS_P}}}bg")
            if fondo is None:
                continue
            if any(fondo.find(f".//{r}") is not None for r in _RELLENOS[1:]):
                return False
            del_tema = [c.get("val") for c in fondo.iter(_a("schemeClr"))]
            return all(hex_blanco(c.get("val")) for c in fondo.iter(_a("srgbClr"))) \
                and all(c in _TEMA_CLARO for c in del_tema) \
                and (not del_tema or mapa is None or mapa.get("bg1", "lt1") == "lt1")
        return True

    def forma_oculta(self, forma, en_grupo: bool) -> bool:
        propiedades = forma._element.find(f"./*/{{{_NS_P}}}cNvPr")
        if propiedades is not None and (propiedades.get("hidden") or "0").lower() not in _FALSOS:
            return True
        caja = None if en_grupo else _caja_pptx(forma)
        return caja is not None and (caja[2] <= 0 or caja[3] <= 0 or caja[0] >= self.tamano[0] or caja[1] >= self.tamano[1])

    def quitar_corridas(self, forma, en_grupo: bool) -> None:
        caja = None if en_grupo else _caja_pptx(forma)
        sin_fondo = self.fondo_blanco and caja is not None and not _dibuja_fondo(forma._element) and not any(
            elemento is not forma._element and c[0] < caja[2] and caja[0] < c[2] and c[1] < caja[3] and caja[1] < c[3]
            for elemento, c in self.fondos)
        for corrida in list(forma.text_frame._txBody.iter(_a("r"))):
            propias = corrida.find(_a("rPr"))
            if propias is None:
                continue
            tamano = propias.get("sz") or ""
            color, del_tema = (propias.find(f"{_a('solidFill')}/{_a(n)}") for n in ("srgbClr", "schemeClr"))
            blanca = (color is not None and hex_blanco(color.get("val"))) \
                or (del_tema is not None and del_tema.get("val") in _TEMA_CLARO)
            texto = "".join(t.text or "" for t in corrida.iter(_a("t")))
            if texto.strip() and ((tamano.isdigit() and int(tamano) < 100 * TAMANO_MINIMO_VISIBLE_PT)
                                  or (blanca and sin_fondo)):
                self.quitado.append(texto)
                corrida.getparent().remove(corrida)


def _formas_pptx(formas, pagina: PaginaExtraida, tamano: tuple[int, int], avisos: list[Aviso],
                 ocultos: _OcultosPptx, en_grupo: bool = False) -> str:
    from pptx.enum.shapes import MSO_SHAPE_TYPE
    from pptx.shapes.picture import Picture

    textos: list[str] = []
    for forma in formas:
        if ocultos.forma_oculta(forma, en_grupo):
            ocultos.quitado.append(" ".join(t.text or "" for t in forma._element.iter(_a("t"))))
        elif forma.shape_type == MSO_SHAPE_TYPE.GROUP:
            textos.append(_formas_pptx(forma.shapes, pagina, tamano, avisos, ocultos, en_grupo=True))
        elif getattr(forma, "has_table", False) and forma.has_table:
            filas = (_unir_celdas(c.text for c in fila.cells) for fila in forma.table.rows)
            textos.append("\n".join(f for f in filas if f))
        elif getattr(forma, "has_text_frame", False) and forma.has_text_frame:
            ocultos.quitar_corridas(forma, en_grupo)
            textos.append(forma.text_frame.text)
        elif isinstance(forma, Picture):
            _imagen_pptx(forma, pagina, tamano, avisos)
    return "\n\n".join(t.strip() for t in textos if t.strip())


def _imagen_pptx(forma, pagina: PaginaExtraida, tamano: tuple[int, int], avisos: list[Aviso]) -> None:
    try:
        blob = forma.image.blob
    except (KeyError, ValueError, AttributeError):
        return
    x, y, w, h = (forma.left or 0, forma.top or 0, forma.width or 0, forma.height or 0)
    caja = (x / tamano[0], y / tamano[1], (x + w) / tamano[0], (y + h) / tamano[1])
    encontrada = region(blob, caja, w / _EMU_POR_PULGADA, avisos)
    if encontrada is not None:
        pagina.regiones.append(encontrada)


def extraer_office_cifrado(contenido: bytes, ctx: Contexto) -> DocumentoExtraido:
    raise Protegido("office_con_clave")


FORMATOS = (
    Formato("docx", frozenset({MIME_DOCX, MIME_DOCM}), extraer_docx),
    Formato("pptx", frozenset({MIME_PPTX, MIME_PPTM}), extraer_pptx, paginado=True, por_bloques=True),
    Formato("office_cifrado", frozenset({MIME_OFFICE_CIFRADO}), extraer_office_cifrado),
)
