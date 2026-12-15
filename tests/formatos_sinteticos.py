"""Archivos sintéticos (datos inventados) de formatos que ninguna biblioteca de Python escribe."""
from __future__ import annotations

import io
import struct
import zipfile
import zlib

from muestras import generar_muestras as gm

DATOS = __import__("pathlib").Path(__file__).resolve().parent / "datos" / "formatos"


def doc(texto: str, comprimido: bool = False, cifrado: bool = False, flujos: dict[str, bytes] | None = None) -> bytes:
    """Word 97 con una sola pieza de texto. Marcas de Word: '\\r' párrafo, '\\x07' celda, '\\x13…\\x14…\\x15' campo."""
    inicio_texto = 0x800
    datos_texto = texto.encode("cp1252") if comprimido else texto.encode("utf-16-le")
    banderas = 0x0200 | (0x0100 if cifrado else 0)
    base = struct.pack("<HHHHHHHHII", 0xA5EC, 0x00C1, 0, 0x0C0A, 0, banderas, 0x00BF, 0, 0, 0)
    base = base.ljust(32, b"\x00")
    rg_w = struct.pack("<H", 14) + b"\x00" * 28
    lw = [0] * 22
    lw[3] = len(texto)
    rg_lw = struct.pack("<H", 22) + struct.pack("<22I", *lw)
    pares = [0] * (93 * 2)
    fc = (inicio_texto * 2) | 0x40000000 if comprimido else inicio_texto
    plc = struct.pack("<II", 0, len(texto)) + struct.pack("<HIH", 0, fc, 0)
    clx = b"\x02" + struct.pack("<I", len(plc)) + plc
    pares[33 * 2], pares[33 * 2 + 1] = 0, len(clx)
    rg_fc = struct.pack("<H", 93) + struct.pack(f"<{len(pares)}I", *pares) + struct.pack("<H", 0)
    fib = (base + rg_w + rg_lw + rg_fc).ljust(inicio_texto, b"\x00")
    documento = fib + datos_texto + b"\x00" * 512
    return gm.cfb({"WordDocument": documento, "1Table": clx.ljust(512, b"\x00"), **(flujos or {})})


def _registro(tipo: int, cuerpo: bytes, contenedor: bool = False, instancia: int = 0) -> bytes:
    return struct.pack("<HHI", (instancia << 4) | (0xF if contenedor else 0), tipo, len(cuerpo)) + cuerpo


def ppt(textos: list[str], plantilla: str = "Haga clic para modificar el estilo de título del patrón",
        extra: bytes = b"") -> bytes:
    """Presentación con los textos en átomos UTF-16 y 8 bits, y un patrón de diapositivas con texto de plantilla."""
    atomos = b"".join(_registro(0x0FA0, t.encode("utf-16-le")) if i % 2 == 0 else _registro(0x0FA8, t.encode("cp1252"))
                      for i, t in enumerate(textos))
    lista = _registro(0x0FF0, _registro(0x03F3, b"\x00" * 20) + atomos, contenedor=True)
    documento = _registro(0x03E8, _registro(0x03E9, b"\x00" * 40) + lista, contenedor=True)
    patron = _registro(0x03F8, _registro(0x0FA0, plantilla.encode("utf-16-le")), contenedor=True)
    flujo = documento + patron + extra
    return gm.cfb({"PowerPoint Document": flujo.ljust(4096, b"\x00"), "Current User": b"\x00" * 32})


def _cabecera_rar(tipo: int, banderas: int, resto: bytes) -> bytes:
    cuerpo = struct.pack("<BHH", tipo, banderas, 7 + len(resto)) + resto
    return struct.pack("<H", zlib.crc32(cuerpo) & 0xFFFF) + cuerpo


def rar(entradas: dict[str, bytes]) -> bytes:
    """RAR 4 con cada entrada guardada (método 0x30, sin compresión), como lo escribe `rar -m0`."""
    salida = bytearray(b"Rar!\x1a\x07\x00")
    salida += _cabecera_rar(0x73, 0, b"\x00" * 6)
    for nombre, datos in entradas.items():
        bnombre = nombre.encode("utf-8")
        resto = struct.pack("<IIBIIBBHI", len(datos), len(datos), 2, zlib.crc32(datos), 0x5A210000, 20, 0x30,
                            len(bnombre), 0x20) + bnombre
        salida += _cabecera_rar(0x74, 0x8000, resto) + datos
    salida += _cabecera_rar(0x7B, 0x4000, b"")
    return bytes(salida)


def psd(imagen) -> bytes:
    rgb = imagen.convert("RGB")
    ancho, alto = rgb.size
    canales = b"".join(rgb.getchannel(c).tobytes() for c in "RGB")
    return (b"8BPS" + struct.pack(">H6xHIIHH", 1, 3, alto, ancho, 8, 3) + struct.pack(">I", 0) * 3
            + struct.pack(">H", 0) + canales)


def _varint(valor: int) -> bytes:
    salida = bytearray()
    while True:
        byte = valor & 0x7F
        valor >>= 7
        salida.append(byte | (0x80 if valor else 0))
        if not valor:
            return bytes(salida)


def _campo(numero: int, valor: bytes | int) -> bytes:
    if isinstance(valor, int):
        return _varint(numero << 3) + _varint(valor)
    return _varint((numero << 3) | 2) + _varint(len(valor)) + valor


def _snappy_literal(datos: bytes) -> bytes:
    """Bloque Snappy válido hecho solo de literales (sin copias): basta para que el lector lo descomprima."""
    salida = bytearray(_varint(len(datos)))
    for inicio in range(0, len(datos), 60):
        trozo = datos[inicio:inicio + 60]
        salida.append((len(trozo) - 1) << 2)
        salida += trozo
    return bytes(salida)


def iwa(mensajes: list[tuple[int, bytes]]) -> bytes:
    """Índice IWA con los mensajes (tipo, protobuf) en un solo ArchiveInfo."""
    informacion = _campo(1, 1) + b"".join(_campo(2, _campo(1, tipo) + _campo(3, len(cuerpo))) for tipo, cuerpo in mensajes)
    flujo = _varint(len(informacion)) + informacion + b"".join(cuerpo for _, cuerpo in mensajes)
    bloque = _snappy_literal(flujo)
    return b"\x00" + len(bloque).to_bytes(3, "little") + bloque


def texto_iwa(*textos: str) -> tuple[int, bytes]:
    """TSWP.StorageArchive (tipo 2001) con el texto."""
    return 2001, b"".join(_campo(3, t.encode("utf-8")) for t in textos)


def celdas_iwa(*textos: str) -> tuple[int, bytes]:
    """TST.TableDataList (tipo 6005) con cadenas de celdas."""
    return 6005, _campo(1, 1) + _campo(2, len(textos) + 1) + b"".join(
        _campo(3, _campo(1, i + 1) + _campo(2, 1) + _campo(3, t.encode("utf-8"))) for i, t in enumerate(textos))


def iwork(mensajes: list[tuple[int, bytes]], vista_previa: bytes | None = None, vista_pdf: bytes | None = None,
          extra: dict[str, bytes] | None = None) -> bytes:
    entradas = {"Index/Document.iwa": iwa(mensajes), "Metadata/Properties.plist": b"bplist00",
                "Metadata/DocumentIdentifier": b"00000000-0000-0000-0000-000000000000"}
    if vista_previa is not None:
        entradas["preview.jpg"] = vista_previa
    if vista_pdf is not None:
        entradas["QuickLook/Preview.pdf"] = vista_pdf
    salida = io.BytesIO()
    with zipfile.ZipFile(salida, "w", zipfile.ZIP_DEFLATED) as z:
        for nombre, datos in {**entradas, **(extra or {})}.items():
            z.writestr(nombre, datos)
    return salida.getvalue()


def con_macros(contenido: bytes, tipo_normal: bytes, tipo_macros: bytes, carpeta: str) -> bytes:
    """Paquete OOXML convertido en su versión con macros: tipo de la parte principal y un proyecto VBA (inerte)."""
    origen = zipfile.ZipFile(io.BytesIO(contenido))
    partes = {i.filename: origen.read(i) for i in origen.infolist()}
    partes["[Content_Types].xml"] = partes["[Content_Types].xml"].replace(tipo_normal, tipo_macros)
    partes[f"{carpeta}/vbaProject.bin"] = gm.cfb({"VBA/dir": b"Sub AutoOpen()", "_VBA_PROJECT": b"x"})
    return gm.zip_de(partes)


def docm(texto: str) -> bytes:
    from docx import Document

    documento = Document()
    documento.add_paragraph(texto)
    salida = io.BytesIO()
    documento.save(salida)
    return con_macros(salida.getvalue(),
                      b"application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml",
                      b"application/vnd.ms-word.document.macroEnabled.main+xml", "word")


def fijo(nombre: str) -> bytes:
    """Archivo real de `tests/datos/formatos` (generado con Microsoft Office a partir de datos inventados)."""
    return (DATOS / nombre).read_bytes()
