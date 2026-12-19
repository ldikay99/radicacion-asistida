"""HTML (anexo .html/.htm/.xhtml y cuerpo de correo) y SVG: solo el texto visible, sin ejecutar nada ni seguir URLs."""
from __future__ import annotations

import base64
import binascii
import re

from lxml import etree
from lxml import html as lxml_html

from radicacion.p1_recepcion.formatos.base import Aviso, Contexto, DocumentoExtraido, Formato, PaginaExtraida
from radicacion.p1_recepcion.formatos.despacho import extraer_hijo, incorporar_hijo
from radicacion.p1_recepcion.formatos.texto import decodificar
from radicacion.p1_recepcion.formatos.ocultos import avisar_ocultos, aviso_oculto, con_datos
from radicacion.seguridad.instrucciones import color_sin_contraste, estilo_oculta, ocultos_html

MIME_HTML = "text/html"
MIME_SVG = "image/svg+xml"
_SVG_TEXTO = frozenset({"text", "title", "desc"})
_SVG_DESCARTADOS = frozenset({"script", "style", "foreignobject", "metadata", "defs"})
_SVG_PRESENTACION = ("display", "visibility", "opacity", "font-size", "fill", "fill-opacity", "stroke")
_SVG_FORMAS = frozenset({"rect", "circle", "ellipse", "path", "polygon"})
_PARSER_SVG = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False, recover=True,
                              remove_comments=True, remove_pis=True)
_DESCARTADOS = frozenset({"head", "script", "style", "noscript", "template", "iframe", "frame", "frameset", "object",
                          "embed", "applet", "svg", "canvas", "audio", "video"})
_BLOQUES = ("p", "div", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "thead", "tbody", "tfoot",
            "section", "article", "header", "footer", "nav", "aside", "main", "blockquote", "pre", "ul", "ol", "dl",
            "dt", "dd", "hr", "form", "fieldset", "address", "figure", "figcaption", "caption", "center")
_DATA_IMAGEN = re.compile(r"^\s*data:image/([a-z0-9.+-]{1,20});base64,", re.IGNORECASE)
_SEPARADOR_CELDA = re.compile(r"^[\s|]*+|(?<![\s|])[\s|]*+$")
_PARSER = lxml_html.HTMLParser(encoding="utf-8", no_network=True, remove_comments=True, remove_pis=True)


def html_a_texto(contenido: str) -> str:
    return _leer(contenido)[0]


def _leer(contenido: str) -> tuple[str, list[tuple[str, str]]]:
    try:
        raiz = lxml_html.document_fromstring(contenido.encode("utf-8", errors="replace"), parser=_PARSER)
    except (etree.LxmlError, ValueError):
        return "", []
    descartar = [e for e, _ in ocultos_html(raiz)[0]]
    descartar += [e for e in raiz.iter() if not isinstance(e.tag, str) or e.tag in _DESCARTADOS]
    for elemento in descartar:
        if elemento.getparent() is not None:
            elemento.drop_tree()
    fuentes = []
    for imagen in raiz.iter("img"):
        coincidencia = _DATA_IMAGEN.match(imagen.get("src") or "")
        if coincidencia:
            fuentes.append((coincidencia.group(1).lower(), imagen.get("src")[coincidencia.end():]))
    for celda in raiz.iter("td", "th"):
        celda.tail = " | " + (celda.tail or "")
    for salto in raiz.iter("br"):
        salto.tail = "\n" + (salto.tail or "")
    for bloque in raiz.iter(*_BLOQUES):
        bloque.text = "\n" + (bloque.text or "")
        bloque.tail = "\n" + (bloque.tail or "")
    lineas = (_SEPARADOR_CELDA.sub("", " ".join(linea.split())) for linea in raiz.text_content().split("\n"))
    return "\n".join(linea for linea in lineas if linea), fuentes


def extraer_html(contenido: bytes, ctx: Contexto) -> DocumentoExtraido:
    if not ctx.inicio:
        return DocumentoExtraido()
    texto, fuentes = _leer(decodificar(contenido))
    resultado = DocumentoExtraido(paginas=[PaginaExtraida(None, texto)])
    for indice, (nombre, datos) in enumerate(_imagenes(fuentes, ctx, resultado.avisos), start=1):
        incorporar_hijo(resultado, extraer_hijo(nombre, datos, ctx), str(indice), nombre, ctx)
    return resultado


def _imagenes(fuentes: list[tuple[str, str]], ctx: Contexto, avisos: list[Aviso]) -> list[tuple[str, bytes]]:
    """Decodifica las imágenes `data:` con los mismos límites de cantidad y tamaño que las entradas de un ZIP."""
    from radicacion.seguridad.archivos import MAX_ENTRADAS_ZIP

    maximo, restante = ctx.cfg.tamano_maximo_anexo_mb * 1024 * 1024, ctx.cfg.tamano_maximo_total_mb * 1024 * 1024
    imagenes: list[tuple[str, bytes]] = []
    for subtipo, codificado in fuentes:
        if len(imagenes) >= MAX_ENTRADAS_ZIP or len(codificado) * 3 // 4 > min(maximo, restante):
            avisos.append(Aviso("excedido", "imagen_data_uri"))
            break
        try:
            datos = base64.b64decode("".join(codificado.split()), validate=True)
        except (binascii.Error, ValueError):
            avisos.append(Aviso("danado", "imagen_data_uri"))
            continue
        restante -= len(datos)
        if _visible(datos):
            imagenes.append((f"imagen_{len(imagenes) + 1}.{subtipo.split('+')[0]}", datos))
    return imagenes


def _visible(datos: bytes) -> bool:
    """Descarta iconos y espaciadores (menos de 50.000 píxeles); si la cabecera no se lee, la lectura lo informa."""
    from radicacion.p1_recepcion.ocr.metricas import UMBRALES
    from radicacion.p1_recepcion.ocr.preprocesamiento import abrir

    try:
        ancho, alto = abrir(datos).size
    except Exception:  # noqa: BLE001 - imagen ilegible o enorme: el documento hijo informa su estado
        return True
    return ancho * alto >= UMBRALES.min_pixeles_imagen


def svg_a_texto(contenido: bytes) -> str:
    return _leer_svg(contenido)[0]


def _leer_svg(contenido: bytes) -> tuple[str, list[str], list[str]]:
    try:
        raiz = etree.fromstring(contenido, _PARSER_SVG)
    except (etree.LxmlError, ValueError):
        return "", [], []
    if raiz is None:
        return "", [], []
    lineas: list[str] = []
    quitado: list[str] = []
    descripciones: list[str] = []
    con_fondo = any(_pinta(_propiedades_svg(e)) for e in raiz.iter() if isinstance(e.tag, str)
                    and etree.QName(e).localname.lower() in _SVG_FORMAS)
    caminante = etree.iterwalk(raiz, events=("start",))
    for _, elemento in caminante:
        if not isinstance(elemento.tag, str):
            continue
        local = etree.QName(elemento).localname.lower()
        if local in _SVG_DESCARTADOS:
            caminante.skip_subtree()
        elif _svg_oculto(elemento, local, con_fondo):
            quitado.append(" ".join("".join(_texto_svg(elemento)).split()))
            caminante.skip_subtree()
        elif local in _SVG_TEXTO:
            texto = " ".join("".join(t for t in _texto_svg(elemento)).split())
            if texto:
                lineas.append(texto)
                if local != "text":
                    descripciones.append(texto)
            caminante.skip_subtree()
    return "\n".join(lineas), quitado, descripciones


def _propiedades_svg(elemento) -> dict[str, str]:
    propias = {a: elemento.get(a).strip().lower() for a in _SVG_PRESENTACION if elemento.get(a)}
    for parte in (elemento.get("style") or "").split(";"):
        nombre, separador, valor = parte.partition(":")
        if separador:
            propias[nombre.strip().lower()] = valor.strip().lower()
    return propias


def _pinta(propias: dict[str, str]) -> bool:
    relleno = propias.get("fill", "black")
    return relleno != "none" and not color_sin_contraste(relleno)


def _svg_oculto(elemento, local: str, con_fondo: bool) -> bool:
    propias = _propiedades_svg(elemento)
    es_texto = local in ("text", "tspan")
    # El relleno y el tamaño de un contenedor los puede cambiar cada texto; lo demás oculta todo lo que contiene.
    del_contenedor = ("display", "visibility", "opacity")
    if estilo_oculta(";".join(f"{n}:{propias[n]}" for n in (*del_contenedor, *(("font-size",) if es_texto else ()))
                              if n in propias)):
        return True
    if not es_texto:
        return False
    if _numero_svg(propias.get("fill-opacity"), 1.0) <= 0.1:
        return True
    relleno = propias.get("fill")
    if relleno and not con_fondo and propias.get("stroke", "none") == "none" \
            and (relleno == "none" or color_sin_contraste(relleno)):
        return True
    return any(_numero_svg(elemento.get(eje), 0.0) <= -100 for eje in ("x", "y"))


def _numero_svg(valor: str | None, por_defecto: float) -> float:
    coincidencia = re.match(r"\s*(-?(?:\d+(?:\.\d*)?|\.\d+))", valor or "")
    return float(coincidencia.group(1)) if coincidencia else por_defecto


def _texto_svg(elemento):
    yield elemento.text or ""
    for hijo in elemento:
        if isinstance(hijo.tag, str) and etree.QName(hijo).localname.lower() not in _SVG_DESCARTADOS:
            yield from _texto_svg(hijo)
        yield hijo.tail or ""


def extraer_svg(contenido: bytes, ctx: Contexto) -> DocumentoExtraido:
    if not ctx.inicio:
        return DocumentoExtraido()
    texto, quitado, descripciones = _leer_svg(contenido)
    resultado = DocumentoExtraido(paginas=[PaginaExtraida(None, texto)])
    avisar_ocultos(resultado.avisos, quitado)
    if con_datos(" ".join(descripciones)):
        resultado.avisos.append(aviso_oculto(" ".join(descripciones), "título o descripción"))
    return resultado


FORMATOS = (Formato("html", frozenset({MIME_HTML}), extraer_html), Formato("svg", frozenset({MIME_SVG}), extraer_svg))
