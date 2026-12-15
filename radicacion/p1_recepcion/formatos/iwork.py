"""Pages, Numbers y Keynote (Apple iWork): la vista previa interna y el texto, leídos como datos del paquete ZIP."""
from __future__ import annotations

import gzip
import io
import zipfile

from lxml import etree

from radicacion.p1_recepcion.formatos.base import (
    Aviso,
    Contexto,
    Danado,
    DocumentoExtraido,
    Excedido,
    Formato,
    PaginaExtraida,
)
from radicacion.p1_recepcion.formatos.despacho import extraer_hijo, incorporar_hijo

MIME_IWORK = "application/x-iwork"
_VISTAS_PDF = ("quicklook/preview.pdf", "preview.pdf")
_VISTAS_IMAGEN = ("preview.jpg", "preview-web.jpg", "quicklook/preview.jpg", "quicklook/thumbnail.jpg",
                  "thumbnail.jpg", "preview-micro.jpg", "quicklook/thumbnail.png")
_XML_2009 = ("index.xml", "index.xml.gz", "index.apxl", "index.apxl.gz")
_TIPOS_TEXTO = frozenset({2001, 2005})
_TIPO_LISTA_TABLA = 6005
_PARSER = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False, recover=True,
                          remove_comments=True, remove_pis=True)


class _Snappy(Exception):
    pass


def extraer_iwork(contenido: bytes, ctx: Contexto) -> DocumentoExtraido:
    maximo = ctx.cfg.tamano_maximo_anexo_mb * 1024 * 1024
    try:
        paquete = zipfile.ZipFile(io.BytesIO(contenido))
        nombres = {i.filename.lower(): i for i in paquete.infolist() if not i.is_dir()}
    except (zipfile.BadZipFile, OSError, ValueError) as e:
        raise Danado("iwork_danado") from e
    resultado = DocumentoExtraido()
    with paquete:
        if ctx.inicio:
            texto = _texto(paquete, nombres, maximo, resultado.avisos)
            if texto:
                resultado.paginas.append(PaginaExtraida(None, texto))
        vista = next((n for n in _VISTAS_PDF if n in nombres), None) or max(
            (n for n in _VISTAS_IMAGEN if n in nombres), key=lambda n: nombres[n].file_size, default=None)
        if vista is not None:
            info = nombres[vista]
            if info.file_size > maximo:
                resultado.avisos.append(Aviso("excedido", "vista_previa_demasiado_grande"))
            else:
                nombre = "vista_previa." + vista.rsplit(".", 1)[-1]
                incorporar_hijo(resultado, extraer_hijo(nombre, _leer(paquete, info, maximo), ctx), "vista", nombre,
                                ctx)
    if not resultado.paginas and ctx.inicio:
        resultado.avisos.append(Aviso("vacio", "sin_vista_previa_ni_texto"))
    return resultado


def _leer(paquete: zipfile.ZipFile, info: zipfile.ZipInfo, maximo: int) -> bytes:
    try:
        with paquete.open(info) as f:
            datos = f.read(maximo + 1)
    except (zipfile.BadZipFile, OSError, RuntimeError, ValueError, EOFError) as e:
        raise Danado("iwork_danado") from e
    if len(datos) > maximo:
        raise Excedido("iwork_parte_demasiado_grande")
    return datos


def _texto(paquete: zipfile.ZipFile, nombres: dict[str, zipfile.ZipInfo], maximo: int, avisos: list[Aviso]) -> str:
    indices = sorted((n for n in nombres if n.startswith("index/") and n.endswith(".iwa")),
                     key=lambda n: (n != "index/document.iwa", n))
    textos: list[str] = []
    presupuesto = [maximo]
    for nombre in indices:
        try:
            textos += cadenas_iwa(_leer(paquete, nombres[nombre], maximo), presupuesto)
        except (_Snappy, Danado, IndexError, ValueError):
            avisos.append(Aviso("danado", nombre))
        except Excedido:
            avisos.append(Aviso("excedido", nombre))
            break
    for nombre in _XML_2009:
        if nombre in nombres:
            datos = _leer(paquete, nombres[nombre], maximo)
            if nombre.endswith(".gz"):
                try:
                    with gzip.GzipFile(fileobj=io.BytesIO(datos)) as g:
                        datos = g.read(maximo + 1)
                except (OSError, EOFError) as e:
                    raise Danado("iwork_danado") from e
                if len(datos) > maximo:
                    raise Excedido("iwork_parte_demasiado_grande")
            textos += _texto_xml(datos)
            break
    vistos: set[str] = set()
    unicos = [t for t in (" ".join(x.replace("￼", " ").split()) for x in textos)
              if t and not (t in vistos or vistos.add(t))]
    return "\n".join(unicos)


def _texto_xml(datos: bytes) -> list[str]:
    """Párrafos del XML de iWork 2009: el texto de cada elemento `p` (y de las celdas `t`/`ct`)."""
    try:
        raiz = etree.fromstring(datos, _PARSER)
    except (etree.LxmlError, ValueError):
        return []
    if raiz is None:
        return []
    salida = []
    for elemento in raiz.iter():
        if isinstance(elemento.tag, str) and etree.QName(elemento).localname in ("p", "ct"):
            salida.append("".join(elemento.itertext()))
    return salida


def cadenas_iwa(datos: bytes, presupuesto: list[int]) -> list[str]:
    """Cadenas de texto de un índice IWA. `presupuesto[0]`: bytes descomprimidos que aún se permiten (compartido)."""
    flujo = bytearray()
    posicion = 0
    while posicion + 4 <= len(datos):
        if datos[posicion] != 0:
            raise _Snappy("bloque")
        largo = int.from_bytes(datos[posicion + 1:posicion + 4], "little")
        flujo += _snappy(datos[posicion + 4:posicion + 4 + largo], presupuesto)
        posicion += 4 + largo
    return _mensajes(bytes(flujo))


def _snappy(bloque: bytes, presupuesto: list[int]) -> bytes:
    """Bloque Snappy sin CRC (formato de iWork). El largo declarado se descuenta del presupuesto antes de descomprimir."""
    total, posicion = _varint(bloque, 0)
    if total > presupuesto[0]:
        raise Excedido("iwork_bomba")
    presupuesto[0] -= total
    salida = bytearray()
    while posicion < len(bloque):
        etiqueta = bloque[posicion]
        posicion += 1
        tipo = etiqueta & 0x03
        if tipo == 0:
            largo = etiqueta >> 2
            if largo >= 60:
                bytes_largo = largo - 59
                largo = int.from_bytes(bloque[posicion:posicion + bytes_largo], "little")
                posicion += bytes_largo
            largo += 1
            salida += bloque[posicion:posicion + largo]
            posicion += largo
        else:
            if tipo == 1:
                largo = 4 + ((etiqueta >> 2) & 0x07)
                distancia = ((etiqueta >> 5) << 8) | bloque[posicion]
                posicion += 1
            elif tipo == 2:
                largo = 1 + (etiqueta >> 2)
                distancia = int.from_bytes(bloque[posicion:posicion + 2], "little")
                posicion += 2
            else:
                largo = 1 + (etiqueta >> 2)
                distancia = int.from_bytes(bloque[posicion:posicion + 4], "little")
                posicion += 4
            if distancia == 0 or distancia > len(salida):
                raise _Snappy("copia")
            for _ in range(largo):
                salida.append(salida[-distancia])
        if len(salida) > total:
            raise _Snappy("largo")
    return bytes(salida)


def _varint(datos: bytes, posicion: int) -> tuple[int, int]:
    valor = desplazamiento = 0
    while True:
        if posicion >= len(datos) or desplazamiento > 63:
            raise _Snappy("varint")
        byte = datos[posicion]
        posicion += 1
        valor |= (byte & 0x7F) << desplazamiento
        if not byte & 0x80:
            return valor, posicion
        desplazamiento += 7


def _campos(datos: bytes):
    """(número, tipo de cable, valor) de cada campo de un mensaje protobuf; los de largo variable como bytes."""
    posicion = 0
    while posicion < len(datos):
        clave, posicion = _varint(datos, posicion)
        numero, tipo = clave >> 3, clave & 0x07
        if tipo == 0:
            valor, posicion = _varint(datos, posicion)
        elif tipo == 1:
            valor, posicion = datos[posicion:posicion + 8], posicion + 8
        elif tipo == 2:
            largo, posicion = _varint(datos, posicion)
            valor, posicion = datos[posicion:posicion + largo], posicion + largo
        elif tipo == 5:
            valor, posicion = datos[posicion:posicion + 4], posicion + 4
        else:
            raise _Snappy("protobuf")
        yield numero, tipo, valor


def _mensajes(flujo: bytes) -> list[str]:
    """Recorre [largo][ArchiveInfo][mensajes...] y toma las cadenas de los tipos de texto."""
    cadenas: list[str] = []
    posicion = 0
    while posicion < len(flujo):
        largo, posicion = _varint(flujo, posicion)
        informacion, posicion = flujo[posicion:posicion + largo], posicion + largo
        for numero, tipo, valor in _campos(informacion):
            if numero != 2 or tipo != 2:
                continue
            datos_mensaje = dict((n, v) for n, t, v in _campos(valor) if n in (1, 3) and t == 0)
            tipo_mensaje, largo_mensaje = datos_mensaje.get(1, 0), datos_mensaje.get(3, 0)
            mensaje, posicion = flujo[posicion:posicion + largo_mensaje], posicion + largo_mensaje
            if tipo_mensaje in _TIPOS_TEXTO:
                cadenas += [_utf8(v) for n, t, v in _campos(mensaje) if n == 3 and t == 2]
            elif tipo_mensaje == _TIPO_LISTA_TABLA:
                for n, t, entrada in _campos(mensaje):
                    if n == 3 and t == 2:
                        cadenas += [_utf8(v) for m, u, v in _campos(entrada) if m == 3 and u == 2]
    return cadenas


def _utf8(valor: bytes) -> str:
    return valor.decode("utf-8", errors="replace")


FORMATOS = (Formato("iwork", frozenset({MIME_IWORK}), extraer_iwork, paginado=True),)
