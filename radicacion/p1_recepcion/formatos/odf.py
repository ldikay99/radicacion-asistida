from __future__ import annotations

import io
import re
import zipfile
from collections.abc import Callable
from datetime import date, datetime

from lxml import etree

from radicacion.p1_recepcion.formatos import celdas
from radicacion.p1_recepcion.formatos.base import (
    Aviso,
    Contexto,
    Danado,
    DocumentoExtraido,
    Excedido,
    Formato,
    PaginaExtraida,
    Protegido,
)
from radicacion.p1_recepcion.formatos.hojas import MAX_COLUMNAS_COMBINADA, Hoja, texto_hoja
from radicacion.p1_recepcion.formatos.ocultos import (
    TAMANO_MINIMO_VISIBLE_PT,
    avisar_ocultos,
    aviso_oculto,
    con_datos,
    hex_blanco,
)
from radicacion.p1_recepcion.formatos.ofimatica import Segmentos, region

MIME_ODT = "application/vnd.oasis.opendocument.text"
MIME_ODS = "application/vnd.oasis.opendocument.spreadsheet"
MIME_ODP = "application/vnd.oasis.opendocument.presentation"

_NS = {
    "office": "urn:oasis:names:tc:opendocument:xmlns:office:1.0",
    "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
    "table": "urn:oasis:names:tc:opendocument:xmlns:table:1.0",
    "draw": "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0",
    "style": "urn:oasis:names:tc:opendocument:xmlns:style:1.0",
    "fo": "urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0",
    "svg": "urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0",
    "xlink": "http://www.w3.org/1999/xlink",
}


def _q(prefijo: str, nombre: str) -> str:
    return f"{{{_NS[prefijo]}}}{nombre}"


_PARRAFOS = frozenset({_q("text", "p"), _q("text", "h")})
_FILA = _q("table", "table-row")
_CELDA = _q("table", "table-cell")
_IMAGEN = _q("draw", "image")
_ANIDADOS = frozenset({_q("draw", "frame"), _q("text", "note"), _q("office", "annotation")})
_OMITIDOS = frozenset({_q("office", "annotation"), _q("text", "tracked-changes"), _q("office", "forms")})
_ESPACIO, _TABULADOR, _SALTO = _q("text", "s"), _q("text", "tab"), _q("text", "line-break")
_HREF = _q("xlink", "href")
_NOTAS_ODP = "{urn:oasis:names:tc:opendocument:xmlns:presentation:1.0}notes"
_CAMPO_TEXTO_OCULTO, _CAMPO_PARRAFO_OCULTO = _q("text", "hidden-text"), _q("text", "hidden-paragraph")
_ESTA_OCULTO = _q("text", "is-hidden")
_ESTILO_TEXTO, _ESTILO_TABLA = _q("text", "style-name"), _q("table", "style-name")
_MOSTRAR = _q("text", "display")
_ENCABEZADOS = etree.XPath("//style:master-page/style:header | //style:master-page/style:header-first", namespaces=_NS)
_PIES = etree.XPath("//style:master-page/style:footer | //style:master-page/style:footer-first", namespaces=_NS)
_DIAPOSITIVAS = etree.XPath("/office:document-content/office:body/office:presentation/draw:page", namespaces=_NS)
_CUERPO_TEXTO = etree.XPath("/office:document-content/office:body/office:text", namespaces=_NS)
_PARSER_SEGURO = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False, remove_comments=True)
_LONGITUD = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*(cm|mm|in|pt|pc|px)?\s*$")
_CM_POR_UNIDAD = {"cm": 1.0, "mm": 0.1, "in": 2.54, "pt": 2.54 / 72, "pc": 2.54 / 6, "px": 2.54 / 96, None: 1.0}


class _Paquete:
    def __init__(self, contenido: bytes, ctx: Contexto) -> None:
        self.ctx = ctx
        self.maximo = ctx.cfg.tamano_maximo_anexo_mb * 1024 * 1024
        try:
            self.zip = zipfile.ZipFile(io.BytesIO(contenido))
            self.nombres = {i.filename: i for i in self.zip.infolist()}
        except (zipfile.BadZipFile, OSError, ValueError) as e:
            raise Danado("odf_danado") from e
        manifiesto = self.leer("META-INF/manifest.xml") or b""
        if b"encryption-data" in manifiesto:
            raise Protegido("office_con_clave")

    def leer(self, nombre: str) -> bytes | None:
        info = self.nombres.get(nombre)
        if info is None:
            return None
        if info.file_size > self.maximo:
            raise Excedido("odf_parte_demasiado_grande")
        try:
            with self.zip.open(info) as f:
                return f.read(self.maximo)
        except (zipfile.BadZipFile, OSError, RuntimeError, ValueError, EOFError) as e:
            raise Danado("odf_danado") from e

    def xml(self, nombre: str, obligatorio: bool = True):
        datos = self.leer(nombre)
        if datos is None:
            if obligatorio:
                raise Danado("odf_danado")
            return None
        try:
            return etree.fromstring(datos, _PARSER_SEGURO)
        except etree.XMLSyntaxError as e:
            raise Danado("odf_danado") from e

    def cerrar(self) -> None:
        self.zip.close()


class _Ocultos:

    def __init__(self, *raices) -> None:
        crudos: dict[str, tuple[str | None, dict[str, bool]]] = {}
        for raiz in raices:
            for estilo in raiz.iter(_ESTILO) if raiz is not None else ():
                crudos[estilo.get(_q("style", "name"))] = (estilo.get(_q("style", "parent-style-name")),
                                                          _propiedades(estilo))
        self.estilos = {nombre: self._resolver(crudos, nombre, frozenset()) for nombre in crudos}
        self.activo = any(p.get("invisible") or p.get("blanco") for p in self.estilos.values())
        self.quitado: list[str] = []

    def _resolver(self, crudos, nombre: str | None, vistos: frozenset[str]) -> dict[str, bool]:
        if nombre not in crudos or nombre in vistos:
            return {}
        padre, propias = crudos[nombre]
        return {**self._resolver(crudos, padre, vistos | {nombre}), **propias}

    def heredar(self, base: dict[str, bool], elemento) -> dict[str, bool]:
        if not self.activo:
            return base
        return {**base, **self.estilos.get(elemento.get(_ESTILO_TEXTO) or elemento.get(_ESTILO_TABLA), {})}

    def contexto(self, elemento) -> dict[str, bool]:
        efectivas: dict[str, bool] = {}
        if self.activo:
            for nodo in (*reversed(list(elemento.iterancestors())), elemento):
                efectivas = self.heredar(efectivas, nodo)
        return efectivas

    def oculto(self, elemento, efectivas: dict[str, bool]) -> bool:
        return bool(efectivas.get("invisible") or (efectivas.get("blanco") and not efectivas.get("fondo"))
                    or any(h.tag == _CAMPO_PARRAFO_OCULTO and h.get(_ESTA_OCULTO) == "true" for h in elemento))

    def tomar(self) -> list[str]:
        quitado, self.quitado = self.quitado, []
        return quitado


def _propiedades(estilo) -> dict[str, bool]:
    propias: dict[str, bool] = {}
    texto = estilo.find("style:text-properties", _NS)
    if texto is not None:
        tamano = _cm(texto.get(_q("fo", "font-size")))
        if texto.get(_MOSTRAR) == "none" or (tamano is not None and tamano < TAMANO_MINIMO_VISIBLE_PT * 2.54 / 72):
            propias["invisible"] = True
        if texto.get(_q("fo", "color")):
            propias["blanco"] = hex_blanco(texto.get(_q("fo", "color")).lstrip("#"))
    for nombre in ("style:text-properties", "style:paragraph-properties", "style:table-cell-properties"):
        propiedades = estilo.find(nombre, _NS)
        color = propiedades.get(_q("fo", "background-color")) if propiedades is not None else None
        if color and color != "transparent" and not hex_blanco(color.lstrip("#")):
            propias["fondo"] = True
    return propias


def _texto_propio(elemento, ocultos: _Ocultos | None = None, efectivas: dict[str, bool] | None = None) -> str:
    """Texto de un párrafo sin el de los marcos, notas y comentarios anidados (se recorren aparte)."""
    if ocultos is not None and efectivas is None:
        efectivas = ocultos.contexto(elemento)
    oculto = ocultos is not None and ocultos.oculto(elemento, efectivas)
    partes: list[str] = []
    propias = ocultos.quitado if oculto else partes
    propias.append(elemento.text or "")
    for hijo in elemento:
        if hijo.tag == _ESPACIO:
            propias.append(" " * min(int(hijo.get(_q("text", "c")) or 1), 100))
        elif hijo.tag == _TABULADOR:
            propias.append("\t")
        elif hijo.tag == _SALTO:
            propias.append("\n")
        elif hijo.tag == _CAMPO_TEXTO_OCULTO and ocultos is not None and hijo.get(_ESTA_OCULTO) == "true":
            ocultos.quitado.append("".join(hijo.itertext()))
        elif isinstance(hijo.tag, str) and hijo.tag not in _ANIDADOS:
            partes.append(_texto_propio(hijo, ocultos, ocultos.heredar(efectivas, hijo) if ocultos else None))
        propias.append(hijo.tail or "")
    return "".join(partes)


def _celda(celda, ocultos: _Ocultos | None = None) -> str:
    return " ".join(" ".join(_texto_propio(p, ocultos).split()) for p in celda.iter(*_PARRAFOS))


def _fila(fila, ocultos: _Ocultos | None = None) -> str:
    celdas: list[str] = []
    for celda in fila.iter(_CELDA):
        texto = _celda(celda, ocultos)
        if texto and (not celdas or celdas[-1] != texto):
            celdas.append(texto)
    return " | ".join(celdas)


def _recorrer(raiz, texto: Callable[[str], None], imagen: Callable[[etree._Element], None],
              ocultos: _Ocultos | None = None) -> None:
    caminante = etree.iterwalk(raiz, events=("start",))
    for _, elemento in caminante:
        if elemento.tag in _OMITIDOS:
            caminante.skip_subtree()
        elif ocultos is not None and elemento.get(_MOSTRAR) == "none":
            ocultos.quitado.append("".join(elemento.itertext()))
            caminante.skip_subtree()
        elif elemento.tag in _PARRAFOS:
            texto(_texto_propio(elemento, ocultos))
        elif elemento.tag == _FILA:
            texto(_fila(elemento, ocultos))
            caminante.skip_subtree()
        elif elemento.tag == _IMAGEN:
            imagen(elemento)


def _ruta_interna(imagen) -> str | None:
    """Ruta de una imagen dentro del paquete; las enlazadas por URL se ignoran (nunca se descargan)."""
    ruta = (imagen.get(_HREF) or "").removeprefix("./")
    return ruta if ruta and ":" not in ruta and not ruta.startswith("/") else None


def extraer_odt(contenido: bytes, ctx: Contexto) -> DocumentoExtraido:
    if not ctx.inicio:
        return DocumentoExtraido()
    paquete = _Paquete(contenido, ctx)
    try:
        segmentos = Segmentos(ctx)

        def imagen(elemento) -> None:
            ruta = _ruta_interna(elemento)
            datos = paquete.leer(ruta) if ruta else None
            if datos is not None:
                segmentos.imagen(f"/{ruta}", datos)

        estilos, contenido_xml = paquete.xml("styles.xml", obligatorio=False), paquete.xml("content.xml")
        ocultos = _Ocultos(estilos, contenido_xml)
        for encabezado in _ENCABEZADOS(estilos) if estilos is not None else ():
            _recorrer(encabezado, segmentos.texto, imagen, ocultos)
        for cuerpo in _CUERPO_TEXTO(contenido_xml):
            _recorrer(cuerpo, segmentos.texto, imagen, ocultos)
        for pie in _PIES(estilos) if estilos is not None else ():
            _recorrer(pie, segmentos.texto, imagen, ocultos)
        avisar_ocultos(segmentos.avisos, ocultos.tomar())
        return segmentos.resultado()
    finally:
        paquete.cerrar()


MAX_REPETICION_FILAS = 65_536
_VALOR = _q("office", "value")
_TIPO_VALOR = _q("office", "value-type")
_CELDA_CUBIERTA = _q("table", "covered-table-cell")
_TABLA = _q("table", "table")
_ESTILO = _q("style", "style")
_PROPIEDADES_TABLA = _q("style", "table-properties")
_CIENTIFICO = re.compile(r"\d[Ee][+-]?\d")


def extraer_ods(contenido: bytes, ctx: Contexto) -> DocumentoExtraido:
    paquete = _Paquete(contenido, ctx)
    try:
        info = paquete.nombres.get("content.xml")
        if info is None:
            raise Danado("odf_danado")
        if info.file_size > paquete.maximo:
            raise Excedido("odf_parte_demasiado_grande")
        resultado = DocumentoExtraido()
        with paquete.zip.open(info) as fuente:
            lector = _LectorOds(fuente)
            indice = 0
            for hoja in lector.hojas():
                if indice in ctx.rango(indice + 1):
                    texto = texto_hoja(hoja, ctx.cfg.max_caracteres_fragmento)
                    if hoja.oculta and texto.strip():
                        resultado.avisos.append(aviso_oculto(texto, f"hoja {indice + 1}"))
                    resultado.paginas.append(PaginaExtraida(indice + 1, texto))
                else:
                    for _ in hoja.filas:
                        pass
                indice += 1
            resultado.total_paginas = indice
            if lector.repeticiones_cortadas:
                resultado.avisos.append(Aviso("filas_repetidas_cortadas", f"más de {MAX_REPETICION_FILAS} copias"))
        return resultado
    except (etree.XMLSyntaxError, zipfile.BadZipFile, OSError, EOFError, ValueError) as e:
        raise Danado("odf_danado") from e
    finally:
        paquete.cerrar()


class _LectorOds:
    def __init__(self, fuente) -> None:
        self._eventos = etree.iterparse(fuente, events=("start", "end"), resolve_entities=False, no_network=True,
                                        huge_tree=False, remove_comments=True, load_dtd=False)
        self._ocultos: set[str] = set()
        self.repeticiones_cortadas = False

    def hojas(self):
        for evento, elemento in self._eventos:
            if evento == "end" and elemento.tag == _ESTILO:
                propiedades = elemento.find(_PROPIEDADES_TABLA)
                if propiedades is not None and propiedades.get(_q("table", "display")) == "false":
                    self._ocultos.add(elemento.get(_q("style", "name")))
            elif evento == "start" and elemento.tag == _TABLA:
                combinadas: list[tuple[int, int, int, int]] = []
                yield Hoja(elemento.get(_q("table", "name")) or "", self._filas(combinadas), combinadas,
                           elemento.get(_q("table", "style-name")) in self._ocultos)

    def _filas(self, combinadas: list[tuple[int, int, int, int]]):
        numero = anidadas = 0
        for evento, elemento in self._eventos:
            if elemento.tag == _TABLA:
                if evento == "start":
                    anidadas += 1
                    continue
                if anidadas:
                    anidadas -= 1
                    continue
                elemento.clear()
                return
            if evento != "end":
                continue
            if elemento.tag != _FILA:
                continue
            repetida = _entero(elemento.get(_q("table", "number-rows-repeated")))
            valores = self._valores(elemento, numero + 1, combinadas)
            _soltar(elemento)
            if not any(valores):
                numero += repetida
                continue
            if repetida > MAX_REPETICION_FILAS:
                repetida, self.repeticiones_cortadas = MAX_REPETICION_FILAS, True
            for _ in range(repetida):
                numero += 1
                yield numero, list(valores)

    def _valores(self, fila, numero: int, combinadas: list[tuple[int, int, int, int]]) -> list[str]:
        valores: list[str] = []
        pendientes = 0
        for celda in fila:
            if celda.tag not in (_CELDA, _CELDA_CUBIERTA):
                continue
            repetida = _entero(celda.get(_q("table", "number-columns-repeated")))
            valor = _valor_ods(celda) if celda.tag == _CELDA else ""
            if not valor:
                pendientes += repetida
                continue
            columna = len(valores) + pendientes + 1
            valores += [""] * pendientes
            pendientes = 0
            valores += [valor] * min(repetida, MAX_COLUMNAS_COMBINADA)
            filas_unidas = _entero(celda.get(_q("table", "number-rows-spanned")))
            columnas_unidas = _entero(celda.get(_q("table", "number-columns-spanned")))
            if filas_unidas > 1 or columnas_unidas > 1:
                combinadas.append((numero, columna, numero + filas_unidas - 1, columna + columnas_unidas - 1))
        return valores


def _entero(valor: str | None) -> int:
    try:
        return max(int(valor), 1) if valor else 1
    except ValueError:
        return 1


def _soltar(elemento) -> None:
    """Libera la fila ya leída y las anteriores (el árbol no crece con la hoja)."""
    elemento.clear()
    padre = elemento.getparent()
    if padre is not None:
        while elemento.getprevious() is not None:
            del padre[0]


def _valor_ods(celda) -> str:
    tipo = celda.get(_TIPO_VALOR)
    mostrado = " ".join(" ".join(_texto_propio(p).split()) for p in celda if p.tag in _PARRAFOS).strip()
    if tipo == "date":
        fecha = _fecha_ods(celda.get(_q("office", "date-value")) or "")
        return celdas.mostrar(fecha) if fecha is not None else celdas.texto(mostrado)
    if tipo in ("float", "percentage", "currency") and (not mostrado or _CIENTIFICO.search(mostrado)):
        try:
            numero = float(celda.get(_VALOR) or "")
        except ValueError:
            return celdas.texto(mostrado)
        return celdas.general(numero * 100) + "%" if tipo == "percentage" else celdas.general(numero)
    return celdas.texto(mostrado)


def _fecha_ods(valor: str):
    try:
        return datetime.fromisoformat(valor) if "T" in valor else date.fromisoformat(valor[:10])
    except ValueError:
        return None


def extraer_odp(contenido: bytes, ctx: Contexto) -> DocumentoExtraido:
    paquete = _Paquete(contenido, ctx)
    try:
        contenido_xml, estilos = paquete.xml("content.xml"), paquete.xml("styles.xml", obligatorio=False)
        diapositivas = _DIAPOSITIVAS(contenido_xml)
        tamanos = _tamanos_pagina(estilos)
        ocultos = _Ocultos(estilos, contenido_xml)
        limite = min(len(diapositivas), ctx.cfg.max_paginas_pdf)
        resultado = DocumentoExtraido(total_paginas=limite)
        rango = ctx.rango(limite)
        for i in rango:
            diapositiva = diapositivas[i]
            pagina = PaginaExtraida(i + 1, clave=ctx.clave(i + 1))
            tamano = tamanos.get(diapositiva.get(_q("draw", "master-page-name")))
            textos: list[str] = []
            _recorrer(diapositiva, textos.append,
                      lambda imagen: _region_odp(imagen, paquete, pagina, tamano, resultado.avisos), ocultos)
            avisar_ocultos(resultado.avisos, ocultos.tomar(), f"diapositiva {i + 1}")
            notas = " ".join(" ".join(n.itertext()) for n in diapositiva.iter(_NOTAS_ODP))
            if con_datos(notas):
                resultado.avisos.append(aviso_oculto(notas, f"notas de la diapositiva {i + 1}"))
            pagina.texto = "\n".join(t.strip() for t in textos if t.strip())
            resultado.paginas.append(pagina)
        if len(diapositivas) > limite and len(rango) and rango.stop == limite:
            resultado.avisos.append(Aviso("paginas_truncadas", f"max_paginas_pdf={ctx.cfg.max_paginas_pdf}"))
        return resultado
    finally:
        paquete.cerrar()


def _region_odp(imagen, paquete: _Paquete, pagina: PaginaExtraida, tamano: tuple[float, float] | None,
                avisos: list[Aviso]) -> None:
    ruta = _ruta_interna(imagen)
    datos = paquete.leer(ruta) if ruta else None
    if datos is None:
        return
    marco = imagen.getparent()
    x, y, ancho, alto = (_cm(marco.get(_q("svg", n))) for n in ("x", "y", "width", "height"))
    if tamano and None not in (x, y, ancho, alto):
        caja = (x / tamano[0], y / tamano[1], (x + ancho) / tamano[0], (y + alto) / tamano[1])
    else:
        caja = (0.0, 0.0, 1.0, 1.0)
    ancho_cm = ancho or (tamano[0] if tamano else 25.4)
    encontrada = region(datos, caja, ancho_cm / 2.54, avisos)
    if encontrada is not None:
        pagina.regiones.append(encontrada)


def _tamanos_pagina(estilos) -> dict[str, tuple[float, float]]:
    """Ancho y alto (cm) de cada página maestra."""
    if estilos is None:
        return {}
    disenos: dict[str, tuple[float, float]] = {}
    for diseno in estilos.iterfind(".//style:page-layout", _NS):
        propiedades = diseno.find("style:page-layout-properties", _NS)
        if propiedades is None:
            continue
        ancho, alto = _cm(propiedades.get(_q("fo", "page-width"))), _cm(propiedades.get(_q("fo", "page-height")))
        if ancho and alto:
            disenos[diseno.get(_q("style", "name"))] = (ancho, alto)
    return {m.get(_q("style", "name")): disenos[m.get(_q("style", "page-layout-name"))]
            for m in estilos.iterfind(".//style:master-page", _NS) if m.get(_q("style", "page-layout-name")) in disenos}


def _cm(valor: str | None) -> float | None:
    coincidencia = _LONGITUD.match(valor or "")
    return float(coincidencia.group(1)) * _CM_POR_UNIDAD[coincidencia.group(2)] if coincidencia else None


FORMATOS = (
    Formato("odt", frozenset({MIME_ODT}), extraer_odt),
    Formato("ods", frozenset({MIME_ODS}), extraer_ods, paginado=True, por_bloques=True),
    Formato("odp", frozenset({MIME_ODP}), extraer_odp, paginado=True, por_bloques=True),
)
