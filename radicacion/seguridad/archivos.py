"""Validación de anexos por su contenido real (bytes mágicos), no por la extensión."""
from __future__ import annotations

import base64
import binascii
import hashlib
import html
import io
import re
import stat
import time
import unicodedata
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from lxml import etree
from lxml import html as lxml_html

from radicacion.config import Config
from radicacion.dominio.modelos import HallazgoSeguridad
from radicacion.seguridad import imagenes, ofimatica, ole, tabulares
from radicacion.seguridad.instrucciones import (
    detectar_instrucciones_ocultas,
    enlaces_de_html,
    texto_de_html,
)
from radicacion.seguridad.pii import enmascarar
from radicacion.seguridad.urls import DOMINIOS_PERMITIDOS, extraer_urls, url_permitida

if TYPE_CHECKING:
    from radicacion.p1_recepcion.correo import CorreoParseado

MIME_PDF = "application/pdf"
MIME_ZIP = "application/zip"
MIME_OLE = "application/x-ole-storage"
MIME_PE = "application/x-msdownload"
MIME_ELF = "application/x-executable"
MIME_MACHO = "application/x-mach-binary"
MIME_SCRIPT = "text/x-shellscript"
MIME_HTML = "text/html"
MIME_SVG = "image/svg+xml"
MIME_TEXTO = "text/plain"
MIME_EML = "message/rfc822"
MIME_BINARIO = "application/octet-stream"
MIME_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
MIME_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MIME_PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
MIME_DOCM = "application/vnd.ms-word.document.macroEnabled.12"
MIME_XLSM = "application/vnd.ms-excel.sheet.macroEnabled.12"
MIME_PPTM = "application/vnd.ms-powerpoint.presentation.macroEnabled.12"
MIME_XLSB = "application/vnd.ms-excel.sheet.binary.macroEnabled.12"
MIMES_OOXML_MACROS = frozenset({MIME_DOCM, MIME_XLSM, MIME_PPTM})
MIME_DOC = ole.MIME_DOC
MIME_XLS = ole.MIME_XLS
MIME_PPT = ole.MIME_PPT
MIMES_OFFICE_ANTIGUO = frozenset({MIME_DOC, MIME_XLS, MIME_PPT})
MIME_IWORK = "application/x-iwork"
MIME_MSG = "application/vnd.ms-outlook"
MIME_OFFICE_CIFRADO = "application/x-office-cifrado"
MIME_P7M = "application/pkcs7-mime"
MIME_TIFF = "image/tiff"
MIME_WEBP = "image/webp"
MIME_BMP = "image/bmp"
MIME_HEIC = "image/heic"
MIME_AVIF = "image/avif"
MIME_JP2 = "image/jp2"
MIME_PSD = "image/vnd.adobe.photoshop"
MIME_RTF = "application/rtf"
MIME_7Z = "application/x-7z-compressed"
MIME_RAR = "application/vnd.rar"
MIME_TAR = "application/x-tar"
MIME_GZIP = "application/gzip"
MIME_BZIP2 = "application/x-bzip2"
MIME_XZ = "application/x-xz"
MIMES_FLUJO_COMPRIMIDO = frozenset({MIME_GZIP, MIME_BZIP2, MIME_XZ})
MIME_ODT = "application/vnd.oasis.opendocument.text"
MIME_ODS = "application/vnd.oasis.opendocument.spreadsheet"
MIME_ODP = "application/vnd.oasis.opendocument.presentation"
MIMES_ODF = frozenset({MIME_ODT, MIME_ODS, MIME_ODP})
MIMES_IMAGEN = frozenset({"image/png", "image/jpeg", "image/gif", MIME_TIFF, MIME_WEBP, MIME_BMP, MIME_HEIC,
                          MIME_AVIF, MIME_JP2, MIME_PSD})

MIMES_EJECUTABLES = frozenset({MIME_PE, MIME_ELF, MIME_MACHO, MIME_SCRIPT, "application/java-vm"})
MIMES_PELIGROSOS = MIMES_EJECUTABLES | MIMES_OFFICE_ANTIGUO | MIMES_OOXML_MACROS | frozenset({
    MIME_HTML, MIME_SVG, MIME_OLE, MIME_XLSB, MIME_RTF})
MIMES_ARCHIVO_COMPRIMIDO = frozenset({MIME_ZIP, MIME_7Z, MIME_RAR, MIME_TAR}) | MIMES_FLUJO_COMPRIMIDO
MIMES_PAQUETE_ZIP = frozenset({MIME_ZIP, MIME_DOCX, MIME_XLSX, MIME_PPTX, MIME_XLSB, MIME_IWORK}) | \
    MIMES_OOXML_MACROS | MIMES_ODF
TIPOS_PERMITIDOS = frozenset({
    "application/pdf", "image/png", "image/jpeg", "image/tiff",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "application/vnd.ms-word.document.macroEnabled.12", "application/vnd.ms-excel.sheet.macroEnabled.12",
    "application/vnd.ms-powerpoint.presentation.macroEnabled.12",
    "application/vnd.ms-excel.sheet.binary.macroEnabled.12",
    "application/msword", "application/vnd.ms-excel", "application/vnd.ms-powerpoint",
    "application/vnd.oasis.opendocument.text", "application/vnd.oasis.opendocument.spreadsheet",
    "application/vnd.oasis.opendocument.presentation", "application/rtf", "text/html", "image/svg+xml",
    "application/x-iwork",
    "text/plain", "message/rfc822", "application/zip", "application/x-7z-compressed", "application/vnd.rar",
    "application/x-tar", "application/gzip", "application/x-bzip2", "application/x-xz",
    "image/gif", "image/bmp", "image/webp", "image/heic", "image/avif", "image/jp2", "image/vnd.adobe.photoshop",
    "application/pkcs7-mime", "application/vnd.ms-outlook", "application/x-office-cifrado",
})

SEVERIDAD_BLOQUEANTE = "bloqueante"
SEVERIDAD_CUARENTENA = "cuarentena"
CODIGOS_NEUTRALIZABLES = frozenset({
    "macros", "office_antiguo", "ole_objeto_incrustado", "ole_dde", "ole_campo_remoto", "xlsb_binario",
    "ooxml_objeto_activo", "ooxml_referencia_externa", "ooxml_dde", "ooxml_campo_remoto", "ooxml_funcion_peligrosa",
    "ooxml_accion_ejecutable", "odf_objeto_activo", "odf_dde", "odf_referencia_externa",
    "rtf_objeto_incrustado", "rtf_campo_activo", "contenido_activo", "html_utf7",
    "pdf_javascript", "pdf_accion_launch", "pdf_contenido_activo", "pdf_formulario_xfa", "pdf_envio_formulario",
    "pdf_importa_datos", "pdf_accion_embebido", "pdf_accion_automatica", "pdf_enlace_de_red",
    "pdf_embebido_no_inspeccionable", "csv_formula_ejecutable", "sylk_disfrazado", "nombre_enganoso",
    "imagen_poliglota", "zip_cifrado", "zip_ruta_insegura", "zip_enlace_simbolico",
    "xml_con_entidades", "marcado_demasiado_anidado",
})


def es_neutralizable(codigo: str) -> bool:
    """El hallazgo es contenido activo que la lectura descarta (el anexo se lee y queda en cuarentena)."""
    return codigo in CODIGOS_NEUTRALIZABLES or codigo.startswith("pdf_embebido_")

_FIRMAS: list[tuple[bytes, str]] = [
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"II*\x00", "image/tiff"),
    (b"MM\x00*", "image/tiff"),
    (b"II+\x00", "image/tiff"),
    (b"MM\x00+", "image/tiff"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"PK\x03\x04", MIME_ZIP),
    (b"PK\x05\x06", MIME_ZIP),
    (b"PK\x07\x08", MIME_ZIP),
    (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", MIME_OLE),
    (b"\x7fELF", MIME_ELF),
    (b"\xfe\xed\xfa\xce", MIME_MACHO), (b"\xfe\xed\xfa\xcf", MIME_MACHO),
    (b"\xce\xfa\xed\xfe", MIME_MACHO), (b"\xcf\xfa\xed\xfe", MIME_MACHO),
    (b"\xca\xfe\xba\xbe", MIME_MACHO),
    (b"\x00\x00\x00\x0cjP  \r\n\x87\n", MIME_JP2),
    (b"\xffO\xffQ", MIME_JP2),
    (b"8BPS\x00\x01", MIME_PSD),
    (b"7z\xbc\xaf\x27\x1c", MIME_7Z),
    (b"Rar!\x1a\x07", MIME_RAR),
    (b"\x1f\x8b", MIME_GZIP),
    (b"BZh", MIME_BZIP2),
    (b"\xfd7zXZ\x00", MIME_XZ),
    (b"{\\rt", MIME_RTF),
    (b"#!", MIME_SCRIPT),
]

_EXTENSIONES: dict[str, frozenset[str]] = {
    "pdf": frozenset({MIME_PDF}),
    "png": frozenset({"image/png"}),
    "jpg": frozenset({"image/jpeg"}), "jpeg": frozenset({"image/jpeg"}), "jfif": frozenset({"image/jpeg"}),
    "tif": frozenset({"image/tiff"}), "tiff": frozenset({"image/tiff"}),
    "gif": frozenset({"image/gif"}), "webp": frozenset({MIME_WEBP}), "bmp": frozenset({MIME_BMP}),
    "heic": frozenset({MIME_HEIC}), "heif": frozenset({MIME_HEIC}), "avif": frozenset({MIME_AVIF}),
    "jp2": frozenset({MIME_JP2}), "j2k": frozenset({MIME_JP2}), "jpf": frozenset({MIME_JP2}),
    "jpx": frozenset({MIME_JP2}), "psd": frozenset({MIME_PSD}),
    "docx": frozenset({MIME_DOCX, MIME_DOCM, MIME_OFFICE_CIFRADO}), "dotx": frozenset({MIME_DOCX, MIME_DOCM}),
    "xlsx": frozenset({MIME_XLSX, MIME_XLSM, MIME_OFFICE_CIFRADO}), "xltx": frozenset({MIME_XLSX, MIME_XLSM}),
    "pptx": frozenset({MIME_PPTX, MIME_PPTM, MIME_OFFICE_CIFRADO}), "ppsx": frozenset({MIME_PPTX, MIME_PPTM}),
    "potx": frozenset({MIME_PPTX, MIME_PPTM}),
    "docm": frozenset({MIME_DOCM, MIME_DOCX, MIME_OFFICE_CIFRADO}), "dotm": frozenset({MIME_DOCM, MIME_DOCX}),
    "xlsm": frozenset({MIME_XLSM, MIME_XLSX, MIME_OFFICE_CIFRADO}), "xltm": frozenset({MIME_XLSM, MIME_XLSX}),
    "pptm": frozenset({MIME_PPTM, MIME_PPTX, MIME_OFFICE_CIFRADO}), "potm": frozenset({MIME_PPTM, MIME_PPTX}),
    "ppsm": frozenset({MIME_PPTM, MIME_PPTX}),
    "xlsb": frozenset({MIME_XLSB, MIME_OFFICE_CIFRADO}),
    "pages": frozenset({MIME_IWORK}), "numbers": frozenset({MIME_IWORK}), "key": frozenset({MIME_IWORK}),
    "svg": frozenset({MIME_SVG}), "xhtml": frozenset({MIME_HTML}), "xht": frozenset({MIME_HTML}),
    "tsv": frozenset({MIME_TEXTO}),
    "tar": frozenset({MIME_TAR}), "gz": frozenset({MIME_GZIP}), "tgz": frozenset({MIME_GZIP}),
    "bz2": frozenset({MIME_BZIP2}), "tbz2": frozenset({MIME_BZIP2}), "xz": frozenset({MIME_XZ}),
    "txz": frozenset({MIME_XZ}),
    "p7m": frozenset({MIME_P7M}), "p7s": frozenset({MIME_P7M}),
    "txt": frozenset({MIME_TEXTO}), "csv": frozenset({MIME_TEXTO}),
    "eml": frozenset({MIME_EML, MIME_TEXTO}),
    "odt": frozenset({MIME_ODT}), "ods": frozenset({MIME_ODS}), "odp": frozenset({MIME_ODP}),
    "rtf": frozenset({MIME_RTF}), "html": frozenset({MIME_HTML}), "htm": frozenset({MIME_HTML}),
    "zip": frozenset({MIME_ZIP}), "7z": frozenset({MIME_7Z}), "rar": frozenset({MIME_RAR}),
    "doc": frozenset({MIME_DOC, MIME_OFFICE_CIFRADO}), "dot": frozenset({MIME_DOC}),
    "xls": frozenset({MIME_XLS, MIME_OFFICE_CIFRADO}), "xlt": frozenset({MIME_XLS}),
    "ppt": frozenset({MIME_PPT, MIME_OFFICE_CIFRADO}), "pps": frozenset({MIME_PPT}), "pot": frozenset({MIME_PPT}),
    "msg": frozenset({MIME_MSG, MIME_OLE}),
}

_EXTENSIONES_PELIGROSAS = frozenset({
    "exe", "dll", "scr", "com", "pif", "cpl", "msi", "msp", "bat", "cmd", "ps1", "psm1", "psd1", "ps1xml", "psc1",
    "vb", "vbs", "vbe", "js", "jse", "ws", "wsc", "wsf", "wsh", "sct", "hta", "lnk", "jar", "sh", "bash", "csh",
    "ksh", "zsh", "command", "py", "pl", "rb", "php", "reg", "inf", "ins", "isp", "scf", "msc", "gadget",
    "url", "website", "iqy", "rqy", "slk", "rdp", "desktop", "settingcontent-ms", "library-ms",
    "searchconnector-ms", "appref-ms", "xbap", "xll", "diagcab", "mde", "ade", "adp", "accde",
    "jnlp", "theme", "themepack", "deskthemepack", "phtml",
    "iso", "img", "vhd", "vhdx", "mht", "mhtml", "chm", "appx", "msix", "application", "apk", "aab", "xapk",
    "deb", "rpm", "pkg", "dmg", "xla", "xlam", "ppa", "ppam", "sldm", "one", "wsb", "msh", "msh1", "msh2",
    "mshxml", "msh1xml", "msh2xml", "elf", "bin", "run", "out", "so", "dylib", "ocx", "sys", "drv", "vxd", "lib",
})
_EXTENSIONES_TEXTO = frozenset({"", "txt", "csv", "tsv", "eml", "xml", "rels", "rdf"})
_MIMES_TEXTO = frozenset({MIME_TEXTO, MIME_EML})
_EXTENSIONES_MARCADO = frozenset({"html", "htm", "xhtml", "xht", "shtml", "shtm", "stm"})
_EXTENSION_REAL = {
    MIME_PDF: "pdf", "image/png": "png", "image/jpeg": "jpg", MIME_TIFF: "tif", "image/gif": "gif",
    MIME_WEBP: "webp", MIME_BMP: "bmp", MIME_HEIC: "heic", MIME_AVIF: "avif", MIME_DOCX: "docx", MIME_XLSX: "xlsx",
    MIME_PPTX: "pptx", MIME_ODT: "odt", MIME_ODS: "ods", MIME_ODP: "odp", MIME_P7M: "p7m", MIME_TEXTO: "txt",
    MIME_EML: "eml", MIME_MSG: "msg", MIME_ZIP: "zip", MIME_7Z: "7z", MIME_JP2: "jp2", MIME_PSD: "psd",
    MIME_RAR: "rar", MIME_TAR: "tar", MIME_GZIP: "gz", MIME_BZIP2: "bz2", MIME_XZ: "xz",
}

MAX_ENTRADAS_ZIP = 10_000
MAX_ENTRADAS_ANEXO = 100_000
MAX_BYTES_DESCOMPRIMIDOS = 2 * 1024 ** 3
MAX_RATIO_COMPRESION = 1000
MIN_BYTES_PARA_RATIO = 64 * 1024 * 1024
MAX_OBJETOS_PDF = 1_000_000
MAX_BYTES_FLUJO_PDF = 256 * 1024 * 1024
MAX_PAGINAS_TEXTO_OCULTO: int | None = None
MAX_MEGAPIXELES = 1000
_OID_CMS = (bytes.fromhex("06092a864886f70d010702"), bytes.fromhex("06092a864886f70d010703"))
_MARCAS_HEIF = frozenset({b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1"})

_BIDI_Y_INVISIBLES = re.compile("[\u200b-\u200f\u202a-\u202e\u2066-\u2069\u061c\u00ad\ufeff]")


@dataclass
class _Contexto:
    cfg: Config
    anexo_id: str | None
    hallazgos: list[HallazgoSeguridad] = field(default_factory=list)
    limite: float = 0.0
    inspecciones: int = 0
    agotado: bool = False
    validaciones: dict[tuple[str, str], list[HallazgoSeguridad]] | None = None
    descomprimido: int = 0
    entradas: int = 0

    def contar_entradas(self, cantidad: int) -> bool:
        self.entradas += cantidad
        if cantidad <= MAX_ENTRADAS_ZIP and self.entradas <= MAX_ENTRADAS_ANEXO:
            return True
        self.agregar("zip_demasiadas_entradas", "bloqueante",
                     f"{cantidad} entradas ({self.entradas} sumando los comprimidos del anexo)")
        return False

    def descomprimir(self, total: int, origen: str) -> bool:
        self.descomprimido += total
        if self.descomprimido <= MAX_BYTES_DESCOMPRIMIDOS:
            return True
        self.agregar("zip_bomba", "bloqueante", f"{origen}: los comprimidos del anexo declaran "
                                                f"{self.descomprimido} bytes descomprimidos en total")
        return False

    def agregar(self, codigo: str, severidad: str, detalle: str) -> None:
        if severidad == SEVERIDAD_BLOQUEANTE and es_neutralizable(codigo):
            severidad = SEVERIDAD_CUARENTENA
        self.hallazgos.append(HallazgoSeguridad(codigo=codigo, severidad=severidad,
                                                detalle=detalle[:300], anexo_id=self.anexo_id))

    def tiempo_de_inspeccion(self) -> float | None:
        """Segundos para la siguiente inspección aislada; None (y un hallazgo bloqueante) si el presupuesto se agotó."""
        self.inspecciones += 1
        restante = self.limite - time.monotonic()
        if self.inspecciones <= self.cfg.max_inspecciones_anexo and restante > 0:
            return restante
        self._agotar()
        return None

    def sin_tiempo(self) -> bool:
        if time.monotonic() < self.limite:
            return False
        self._agotar()
        return True

    def _agotar(self) -> None:
        if not self.agotado:
            self.agotado = True
            self.agregar("presupuesto_inspeccion_excedido", "bloqueante",
                         f"más de {self.cfg.max_inspecciones_anexo} inspecciones o "
                         f"{self.cfg.tiempo_maximo_documento_s:.0f} s para un mismo anexo")


def detectar_mime(contenido: bytes, nombre: str) -> str:
    if contenido.startswith(b"%PDF-"):
        return MIME_PDF
    if _es_pe(contenido):
        return MIME_PE
    if _es_cms(contenido):
        return MIME_P7M
    for firma, mime in _FIRMAS:
        if contenido.startswith(firma):
            if mime == MIME_ZIP:
                return _tipo_zip(contenido)
            return _tipo_ole(contenido) if mime == MIME_OLE else mime
    if _es_pdf(contenido):
        return MIME_PDF
    if contenido[257:262] == b"ustar":
        return MIME_TAR
    tipo = _tipo_imagen(contenido) or _tipo_texto(contenido)
    return MIME_HTML if tipo == MIME_TEXTO and _extension(nombre) in _EXTENSIONES_MARCADO else tipo


def _es_cms(contenido: bytes) -> bool:
    cabecera = contenido[:64]
    return cabecera[:1] == b"\x30" and any(oid in cabecera for oid in _OID_CMS)


def _tipo_imagen(contenido: bytes) -> str | None:
    if contenido[:4] == b"RIFF" and contenido[8:12] == b"WEBP":
        return MIME_WEBP
    if contenido[:2] == b"BM" and len(contenido) >= 18 and \
            int.from_bytes(contenido[14:18], "little") in (12, 40, 52, 56, 64, 108, 124):
        return MIME_BMP
    if contenido[4:8] == b"ftyp":
        marcas = {contenido[i:i + 4] for i in range(8, min(int.from_bytes(contenido[:4], "big"), 64), 4)}
        if b"avif" in marcas or b"avis" in marcas:
            return MIME_AVIF
        if marcas & _MARCAS_HEIF:
            return MIME_HEIC
    return None


def _tipo_ole(contenido: bytes) -> str:
    return ole.tipo(contenido)


def _es_pdf(contenido: bytes) -> bool:
    return b"%PDF-" in contenido[:1024]


def _es_pe(contenido: bytes) -> bool:
    if not contenido.startswith(b"MZ"):
        return False
    if len(contenido) >= 0x40:
        desplazamiento = int.from_bytes(contenido[0x3C:0x40], "little")
        if contenido[desplazamiento:desplazamiento + 4] == b"PE\x00\x00":
            return True
    return not _parece_texto(contenido[:512])


def _tipo_zip(contenido: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(contenido)) as z:
            nombres = {n.lower() for n in z.namelist()}
            tipos = _leer_limitado(z, "[Content_Types].xml", 512 * 1024) if "[content_types].xml" in nombres else b""
            odf = _leer_limitado(z, "mimetype", 128).decode("ascii", errors="replace").strip() \
                if "mimetype" in nombres else ""
    except (zipfile.BadZipFile, OSError, RuntimeError, ValueError, NotImplementedError):
        return MIME_ZIP
    macros = any(n.endswith("vbaproject.bin") for n in nombres) or b"macroenabled" in tipos.lower()
    if odf in MIMES_ODF:
        return odf
    if "xl/workbook.bin" in nombres:
        return MIME_XLSB
    for principal, normal, con_macros in (("word/document.xml", MIME_DOCX, MIME_DOCM),
                                          ("xl/workbook.xml", MIME_XLSX, MIME_XLSM),
                                          ("ppt/presentation.xml", MIME_PPTX, MIME_PPTM)):
        if principal in nombres:
            return con_macros if macros else normal
    return _tipo_zip_nombres(nombres)


def _tipo_zip_nombres(nombres: set[str]) -> str:
    if "index/document.iwa" in nombres or "index.apxl" in nombres or "index.apxl.gz" in nombres or (
            ({"index.xml", "index.xml.gz"} & nombres) and any(n.startswith("quicklook/") for n in nombres)):
        return MIME_IWORK
    return MIME_ZIP


def _leer_limitado(z: zipfile.ZipFile, nombre: str, limite: int) -> bytes:
    real = next((n for n in z.namelist() if n.lower() == nombre.lower()), nombre)
    with z.open(real) as f:
        return f.read(limite)


def _parece_texto(muestra: bytes) -> bool:
    if b"\x00" in muestra:
        return False
    control = sum(1 for b in muestra if b < 0x20 and b not in (0x09, 0x0A, 0x0C, 0x0D))
    return control <= max(1, len(muestra) // 100)


_RE_HTML = re.compile(rb"(?>\s*(?:<\?.*?\?>|<!--.*?-->|<!doctype(?!\s+html)[^>]*>))*+\s*"
                      rb"(?:<!doctype\s+html|<html|<head|<body|<script|<iframe|<object|<embed)",
                      re.IGNORECASE | re.DOTALL)
_ESPACIO_XHTML = b"http://www.w3.org/1999/xhtml"
_RE_SVG = re.compile(rb"<(?:[\w.-]+:)?svg[\s>]", re.IGNORECASE)
_RE_CABECERA_CORREO = re.compile(
    rb"^(from|to|subject|date|received|message-id|mime-version|return-path|delivered-to|cc|reply-to):[ \t]",
    re.IGNORECASE | re.MULTILINE)

_RE_LINEA_CABECERA = re.compile(rb"^[!-9;-~]{2,76}:[ \t]")
_FIN_CABECERAS = re.compile(rb"\r?\n\r?\n")
_MAX_CABECERAS_CORREO = 262144

_RE_PEM_CMS = re.compile(rb"^\s*-----BEGIN (PKCS7|CMS|PKCS #7 SIGNED DATA)-----")
_RE_BASE64 = re.compile(rb"^[A-Za-z0-9+/=\r\n]{64,}$")


def _base64_prefijo(muestra: bytes) -> bytes:
    limpio = b"".join(muestra.split())
    try:
        return base64.b64decode(limpio[:128])
    except (binascii.Error, ValueError):
        return b""


_MARCAS_UNICODE = ((b"\xff\xfe\x00\x00", "utf-32-le"), (b"\x00\x00\xfe\xff", "utf-32-be"),
                   (b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be"))


def como_utf8(contenido: bytes) -> bytes:
    for marca, codificacion in _MARCAS_UNICODE:
        if contenido.startswith(marca):
            return contenido[len(marca):].decode(codificacion, errors="replace").encode("utf-8")
    return contenido


def _cabeceras_de_correo(texto: bytes) -> bool:
    return len({m.group(1).lower() for m in _RE_CABECERA_CORREO.finditer(texto)}) >= 2


def _tipo_texto(contenido: bytes) -> str:
    contenido = como_utf8(contenido[:65536]) if contenido[:2] in (b"\xff\xfe", b"\xfe\xff", b"\x00\x00") else contenido
    muestra = contenido[:4096]
    if not _parece_texto(muestra):
        return MIME_BINARIO
    if _RE_PEM_CMS.match(muestra) or (_RE_BASE64.match(muestra) and _es_cms(_base64_prefijo(muestra))):
        return MIME_P7M
    sin_bom = muestra.lstrip(b"\xef\xbb\xbf")
    marcado = sin_bom.lstrip()[:1] == b"<"
    if marcado and _RE_SVG.search(sin_bom[:1024]):
        return MIME_SVG
    if _RE_HTML.match(sin_bom) or (marcado and _ESPACIO_XHTML in contenido):
        return MIME_HTML
    if marcado and _RE_SVG.search(contenido):
        return MIME_SVG
    if _cabeceras_de_correo(sin_bom) or (_RE_LINEA_CABECERA.match(sin_bom) and _cabeceras_de_correo(
            _FIN_CABECERAS.split(contenido.lstrip(b"\xef\xbb\xbf")[:_MAX_CABECERAS_CORREO], maxsplit=1)[0])):
        return MIME_EML
    return MIME_TEXTO


def validar_anexo(nombre: str, contenido: bytes, cfg: Config, anexo_id: str | None = None,
                  validaciones: dict[tuple[str, str], list[HallazgoSeguridad]] | None = None, *,
                  renombrable: bool = False) -> list[HallazgoSeguridad]:
    if validaciones is not None and not renombrable:
        previo = validaciones.get((hashlib.sha256(contenido).hexdigest(), nombre))
        if previo is not None:
            return list(previo)
    ctx = _Contexto(cfg=cfg, anexo_id=anexo_id, limite=time.monotonic() + cfg.tiempo_maximo_documento_s,
                    validaciones=validaciones)
    if renombrable:
        _revisar_contenido(nombre, contenido, ctx, profundidad=0, renombrable=True)
    else:
        _validar_contenido(nombre, contenido, ctx, profundidad=0)
    return ctx.hallazgos


def nombre_con_extension_real(nombre: str, mime: str | None) -> str:
    """Nombre con la extensión de su tipo real cuando la declarada no le corresponde (conserva el nombre base)."""
    real = _EXTENSION_REAL.get(mime or "")
    declarada = _extension(nombre)
    if real is None or mime in MIMES_PELIGROSOS or not _corregible(declarada) or _extension_coincide(declarada, mime):
        return nombre
    base = nombre.strip().rstrip(". ")
    raiz = base[: len(base) - len(declarada) - 1] if declarada else base
    return f"{raiz or 'anexo'}.{real}"


def _validar_contenido(nombre: str, contenido: bytes, ctx: _Contexto, profundidad: int) -> None:
    inicio = len(ctx.hallazgos)
    _revisar_contenido(nombre, contenido, ctx, profundidad)
    if ctx.validaciones is not None and not ctx.agotado:
        ctx.validaciones[(hashlib.sha256(contenido).hexdigest(), nombre)] = ctx.hallazgos[inicio:]


def _revisar_contenido(nombre: str, contenido: bytes, ctx: _Contexto, profundidad: int,
                       renombrable: bool = False) -> None:
    if len(contenido) > ctx.cfg.tamano_maximo_anexo_mb * 1024 * 1024:
        ctx.agregar("tamano_excedido", "bloqueante", f"{len(contenido)} bytes")
        return
    if not contenido:
        ctx.agregar("anexo_vacio", "advertencia", nombre[:120])
        return
    mime = detectar_mime(contenido, nombre)
    _revisar_nombre(nombre, contenido, mime, ctx, renombrable)
    if mime not in TIPOS_PERMITIDOS:
        ctx.agregar("tipo_no_permitido", "bloqueante", mime)
    _revisar_por_tipo(nombre, contenido, mime, ctx, profundidad)
    if _extension(nombre) in _EXTENSIONES_MARCADO and mime not in (MIME_HTML, MIME_SVG) and \
            _con_limites(ctx, marcado_activo, contenido):
        ctx.agregar("contenido_activo", "bloqueante",
                    f".{_extension(nombre)} con script, eventos, marcos, objetos o formularios (contenido {mime})")


def _revisar_por_tipo(nombre: str, contenido: bytes, mime: str, ctx: _Contexto, profundidad: int) -> None:
    if mime == MIME_PDF or mime in MIMES_IMAGEN:
        _revisar_zip_anexado(contenido, ctx, profundidad)
    if mime == MIME_PDF:
        _revisar_pdf(contenido, ctx, profundidad)
    elif mime == MIME_RTF:
        _revisar_rtf(contenido, ctx)
    elif mime == MIME_7Z:
        _revisar_archivo(contenido, ctx, profundidad, "7z")
    elif mime == MIME_RAR:
        _revisar_archivo(contenido, ctx, profundidad, "rar")
    elif mime == MIME_TAR:
        _revisar_archivo(contenido, ctx, profundidad, "tar")
    elif mime in MIMES_FLUJO_COMPRIMIDO:
        _revisar_flujo_comprimido(nombre, contenido, mime, ctx, profundidad)
    elif mime == MIME_P7M:
        _revisar_firmado(nombre, contenido, ctx, profundidad)
    elif mime == MIME_OFFICE_CIFRADO:
        ctx.agregar("office_con_clave", "advertencia", "documento de Office con contraseña: no se puede leer")
    elif mime in MIMES_OFFICE_ANTIGUO:
        _revisar_office_antiguo(contenido, mime, ctx)
    elif mime == MIME_OLE:
        ctx.agregar("ole_no_reconocido", "bloqueante", "contenedor OLE que no es Word, Excel, PowerPoint ni Outlook "
                                                       "(instalador MSI u otro programa)")
    elif mime == MIME_XLSB:
        ctx.agregar("xlsb_binario", "bloqueante", "libro binario de Excel: sus fórmulas y vínculos no se pueden "
                                                  "inspeccionar; se leen los datos y el original no se sube")
    elif mime in (MIME_HTML, MIME_SVG):
        _revisar_marcado(contenido, mime, ctx)
    elif mime in MIMES_EJECUTABLES:
        ctx.agregar("ejecutable", "bloqueante", mime)
    elif mime in MIMES_IMAGEN:
        _revisar_dimensiones(contenido, mime, ctx)
    elif mime in (MIME_EML, MIME_MSG) or (mime == MIME_TEXTO and _extension(nombre) == "eml"):
        _revisar_correo(contenido, mime, ctx, profundidad)
    elif mime == MIME_TEXTO:
        _revisar_texto(nombre, contenido, ctx)
    if mime in MIMES_PAQUETE_ZIP:
        _revisar_zip(nombre, contenido, mime, ctx, profundidad)


def _revisar_texto(nombre: str, contenido: bytes, ctx: _Contexto) -> None:
    from radicacion.p1_recepcion.formatos.texto import decodificar

    contenido = como_utf8(contenido)
    if _extension(nombre) in _EXTENSIONES_TABULARES:
        if tabulares.es_sylk(contenido):
            ctx.agregar("sylk_disfrazado", "bloqueante", "archivo SYLK (hoja de cálculo con fórmulas) con extensión "
                                                         f".{_extension(nombre)}")
        elif ejecutables := tabulares.celdas_ejecutables(contenido):
            ctx.agregar("csv_formula_ejecutable", "bloqueante",
                        f"{len(ejecutables)} celdas con DDE o funciones de red o de sistema (ejecución de comandos)")
        else:
            celdas = tabulares.celdas_peligrosas(contenido)
            if celdas:
                ctx.agregar("csv_formula", "advertencia",
                            f"{len(celdas)} celdas que empiezan por = + - @: el radicador debe abrirlo con precaución "
                            "(una hoja de cálculo las ejecuta como fórmulas)")
    _revisar_urls(extraer_urls(decodificar(contenido)), ctx)


_EXTENSIONES_TABULARES = frozenset({"csv", "tsv"})
_MAX_HALLAZGOS_URL = 20
_RE_URL_ABSOLUTA = re.compile(r"^\s*(?:[a-z][a-z0-9+.-]*:|//)", re.IGNORECASE)
_ESQUEMAS_SIN_RED = ("mailto:", "cid:", "data:", "tel:", "about:", "#")


def _revisar_urls(urls: Iterable[str], ctx: _Contexto) -> None:
    """URL absolutas fuera de la lista permitida: dato informativo `enlace_externo` (enmascarado en la auditoría)."""
    externas = [u for u in dict.fromkeys(u.strip() for u in urls)
                if _RE_URL_ABSOLUTA.match(u) and not u.lower().startswith(_ESQUEMAS_SIN_RED)
                and not url_permitida(u, DOMINIOS_PERMITIDOS)]
    for url in externas[:_MAX_HALLAZGOS_URL]:
        ctx.agregar("enlace_externo", "informativo", enmascarar(url)[:200])
    if len(externas) > _MAX_HALLAZGOS_URL:
        ctx.agregar("enlace_externo", "informativo", f"{len(externas) - _MAX_HALLAZGOS_URL} URL más")


def _extension(nombre: str) -> str:
    base = nombre.strip().rstrip(". ").replace("\\", "/").rsplit("/", 1)[-1].split(":", 1)[0].rstrip(". ")
    return base.rsplit(".", 1)[-1].lower() if "." in base else ""


def _extension_coincide(ext: str, mime: str | None) -> bool:
    """La extensión declarada corresponde al tipo real (los formatos de texto admiten cualquier extensión de texto)."""
    if mime in _MIMES_TEXTO and ext in _EXTENSIONES_TEXTO:
        return True
    if mime == MIME_HTML and ext in _EXTENSIONES_MARCADO | {"xml"}:
        return True
    return mime in _EXTENSIONES.get(ext, ())


def _corregible(ext: str) -> bool:
    return ext == "" or ext in _EXTENSIONES


def _revisar_nombre(nombre: str, contenido: bytes, mime: str, ctx: _Contexto, renombrable: bool) -> None:
    if _BIDI_Y_INVISIBLES.search(nombre) or any(ord(c) < 0x20 for c in nombre):
        ctx.agregar("nombre_enganoso", "bloqueante", "nombre con caracteres invisibles o de control bidi")
    ext = _extension(nombre)
    if ext in _EXTENSIONES_PELIGROSAS:
        ctx.agregar("extension_peligrosa", "bloqueante", f".{ext}")
    if renombrable and _corregible(ext):
        _revisar_extension_raiz(ext, contenido, mime, ctx)
        return
    compatibles = _EXTENSIONES.get(ext)
    texto_ajeno = mime in _MIMES_TEXTO and ext not in _EXTENSIONES_TEXTO
    if texto_ajeno or (compatibles is not None and mime not in compatibles):
        bloquea = texto_ajeno or mime in MIMES_PELIGROSOS or mime in MIMES_PAQUETE_ZIP
        ctx.agregar("extension_no_coincide", _severidad_disfraz(contenido, mime, ctx) if bloquea else "advertencia",
                    f".{ext} pero el contenido es {mime}")


def _revisar_extension_raiz(ext: str, contenido: bytes, mime: str, ctx: _Contexto) -> None:
    """Anexo raíz: la extensión se corrige si el tipo real es seguro, permitido y no se disfraza; si no, se bloquea."""
    if _extension_coincide(ext, mime):
        return
    if mime in MIMES_PELIGROSOS or mime not in TIPOS_PERMITIDOS:
        ctx.agregar("extension_no_coincide", _severidad_disfraz(contenido, mime, ctx),
                    f".{ext} pero el contenido es {mime}")
    elif _disfrazado(contenido, mime):
        ctx.agregar("extension_no_coincide", _severidad_disfraz(contenido, mime, ctx),
                    f".{ext} con contenido de script, activo o con firmas de otro tipo ({mime})")
    elif mime in _EXTENSION_REAL:
        ctx.agregar("extension_corregida", "informativo", f".{ext} declarada; contenido real .{_EXTENSION_REAL[mime]}")
    else:
        ctx.agregar("extension_no_coincide", "advertencia", f".{ext} pero el contenido es {mime}")


_RE_SCRIPT_TEXTO = re.compile(
    rb"^[ \t]*+(?:@?echo[ \t]+off|@?setlocal\b|set-executionpolicy\b|invoke-expression\b|iex[ \t(]|"
    rb"start-process\b|wscript\.|cscript\b|powershell(?:\.exe)?[ \t]+-|cmd(?:\.exe)?[ \t]+/[ck]\b)"
    rb"|createobject[ \t]*\(", re.IGNORECASE | re.MULTILINE)


def _severidad_disfraz(contenido: bytes, mime: str, ctx: _Contexto) -> str:
    if mime in MIMES_EJECUTABLES or mime in (MIME_OLE, MIME_BINARIO) or mime not in TIPOS_PERMITIDOS:
        return SEVERIDAD_BLOQUEANTE
    if mime in _MIMES_TEXTO and _RE_SCRIPT_TEXTO.search(como_utf8(contenido)):
        return SEVERIDAD_BLOQUEANTE
    return SEVERIDAD_CUARENTENA


def _disfrazado(contenido: bytes, mime: str) -> bool:
    if mime != MIME_PDF and _es_pdf(contenido):
        return True
    texto = como_utf8(contenido)
    return mime in _MIMES_TEXTO and bool(_RE_SCRIPT_TEXTO.search(texto) or _RE_ACTIVO_MARCADO.search(texto))


_NOMBRES_PDF_BLOQUEANTES = {
    "/JavaScript": "pdf_javascript", "/JS": "pdf_javascript",
    "/Launch": "pdf_accion_launch",
    "/RichMedia": "pdf_contenido_activo", "/XFA": "pdf_formulario_xfa",
    "/SubmitForm": "pdf_envio_formulario", "/ImportData": "pdf_importa_datos", "/GoToE": "pdf_accion_embebido",
}
_NOMBRES_PDF_EMBEBIDO = frozenset({"/EmbeddedFile", "/EmbeddedFiles"})


def _inspeccionar_pdf(contenido: bytes, cfg: Config, tiempo: float):
    """Inspección con pikepdf y PDFium en el proceso aislado (un PDF hostil no detiene la recepción)."""
    from radicacion.p1_recepcion.formatos import aislamiento, pdf

    return aislamiento.ejecutar_aislado(cfg, pdf.inspeccionar, contenido, MAX_OBJETOS_PDF, MAX_PAGINAS_TEXTO_OCULTO, "",
                                        cfg.tamano_maximo_anexo_mb * 1024 * 1024,
                                        cfg.tamano_maximo_total_mb * 1024 * 1024, tiempo_maximo=tiempo)


def _revisar_pdf(contenido: bytes, ctx: _Contexto, profundidad: int) -> None:
    from radicacion.p1_recepcion.formatos.aislamiento import LimiteExcedido

    tiempo = ctx.tiempo_de_inspeccion()
    if tiempo is None:
        return
    try:
        inspeccion = _inspeccionar_pdf(contenido, ctx.cfg, tiempo)
    except LimiteExcedido as e:
        ctx.agregar("pdf_inspeccion_excedida", "bloqueante", f"no se pudo inspeccionar dentro de los límites ({e})")
        return
    nombres = inspeccion.nombres
    if not inspeccion.legible:
        ctx.agregar("pdf_ilegible", "advertencia", "no se pudo abrir el PDF para inspección")
        _accion_automatica_cruda(nombres, ctx)
        if nombres & _NOMBRES_PDF_EMBEBIDO:
            ctx.agregar("pdf_embebido_no_inspeccionable", "bloqueante", "archivos embebidos en un PDF ilegible")
    else:
        _revisar_inspeccion(inspeccion, ctx, profundidad)
        if nombres & _NOMBRES_PDF_EMBEBIDO and not inspeccion.embebidos:
            ctx.agregar("pdf_embebido_no_inspeccionable", "bloqueante", "archivo embebido que no se pudo ubicar")
    for codigo in sorted({c for n, c in _NOMBRES_PDF_BLOQUEANTES.items() if n in nombres}):
        ctx.agregar(codigo, "bloqueante", "el PDF trae contenido activo o archivos incrustados")


def codigos_bloqueantes_pdf(inspeccion, cfg: Config,
                            validaciones: dict[tuple[str, str], list[HallazgoSeguridad]] | None = None) -> list[str]:
    """Códigos bloqueantes de una inspección (se usa tras abrir un PDF con contraseña); valida los embebidos."""
    codigos = {c for n, c in _NOMBRES_PDF_BLOQUEANTES.items() if n in inspeccion.nombres}
    for archivo in inspeccion.embebidos:
        if archivo.datos is None:
            codigos.add(f"pdf_embebido_{archivo.motivo}")
        else:
            codigos |= {h.codigo for h in validar_anexo(archivo.nombre, archivo.datos, cfg, validaciones=validaciones)
                        if h.severidad == "bloqueante"}
    if inspeccion.accion_al_abrir == "accion":
        codigos.add("pdf_accion_automatica")
    if inspeccion.bomba:
        codigos.add("pdf_bomba")
    if inspeccion.objetos_excedidos:
        codigos.add("pdf_inspeccion_incompleta")
    if inspeccion.max_pixeles_imagen > MAX_MEGAPIXELES * 1_000_000:
        codigos.add("imagen_demasiado_grande")
    if any(ofimatica.ruta_de_red(destino) for _, destino in inspeccion.enlaces):
        codigos.add("pdf_enlace_de_red")
    return sorted(codigos)


def _revisar_inspeccion(inspeccion, ctx: _Contexto, profundidad: int) -> None:
    if inspeccion.cifrado:
        ctx.agregar("pdf_cifrado", "advertencia", "PDF cifrado: no se puede leer ni inspeccionar por completo")
    if inspeccion.clave_usuario:
        ctx.agregar("pdf_con_clave_usuario", "advertencia", "requiere contraseña de apertura: no se puede leer")
    if inspeccion.paginas is not None and inspeccion.paginas > ctx.cfg.max_paginas_pdf:
        ctx.agregar("pdf_demasiadas_paginas", "advertencia",
                    f"{inspeccion.paginas} páginas (máximo {ctx.cfg.max_paginas_pdf})")
    if inspeccion.embebidos:
        ctx.agregar("pdf_archivo_embebido", "advertencia",
                    f"{len(inspeccion.embebidos)} archivos incrustados: se validan y leen como anexos")
        _revisar_embebidos(inspeccion.embebidos, ctx, profundidad)
    if inspeccion.accion_al_abrir == "accion":
        ctx.agregar("pdf_accion_automatica", "bloqueante", "/OpenAction ejecuta una acción al abrir")
    if inspeccion.objetos_excedidos:
        ctx.agregar("pdf_inspeccion_incompleta", "bloqueante", f"más de {MAX_OBJETOS_PDF} objetos: la estructura "
                    "no se pudo revisar completa")
    if inspeccion.bomba:
        ctx.agregar("pdf_bomba", "bloqueante", "flujo comprimido que se expande más allá de los límites "
                                               "(bomba de descompresión)")
    if inspeccion.max_pixeles_imagen > MAX_MEGAPIXELES * 1_000_000:
        ctx.agregar("imagen_demasiado_grande", "bloqueante",
                    f"imagen incrustada de {inspeccion.max_pixeles_imagen} píxeles (bomba de descompresión)")
    if inspeccion.texto_oculto:
        ctx.agregar("pdf_texto_oculto", "advertencia", "texto que no se ve al abrir el PDF")
        for codigo in detectar_instrucciones_ocultas(inspeccion.texto_oculto):
            ctx.agregar("instruccion_oculta", "advertencia", f"{codigo} en texto oculto del PDF")
    _revisar_enlaces_pdf(inspeccion.enlaces, ctx)


def _revisar_enlaces_pdf(enlaces: list[tuple[str, str]], ctx: _Contexto) -> None:
    de_red = [destino for _, destino in enlaces if ofimatica.ruta_de_red(destino)]
    if de_red:
        ctx.agregar("pdf_enlace_de_red", "bloqueante", f"{len(de_red)} enlaces a rutas de red: {enmascarar(de_red[0])}")
    _revisar_urls((d for a, d in enlaces if a == "uri" or ofimatica.origen_remoto(d)), ctx)


def _revisar_embebidos(embebidos, ctx: _Contexto, profundidad: int) -> None:
    """Cada archivo embebido se valida como un anexo; uno que no se pudo extraer no está inspeccionado."""
    if profundidad + 1 > ctx.cfg.max_profundidad_contenedores:
        ctx.agregar("profundidad_de_contenedores", "bloqueante", "PDF con archivos embebidos demasiado anidado")
        return
    for archivo in embebidos:
        if archivo.datos is None:
            ctx.agregar(f"pdf_embebido_{archivo.motivo}", "bloqueante", archivo.nombre[:120])
        else:
            _validar_contenido(archivo.nombre, archivo.datos, ctx, profundidad + 1)


def texto_oculto_pdf(contenido: bytes, max_paginas: int | None = MAX_PAGINAS_TEXTO_OCULTO) -> str:
    from radicacion.p1_recepcion.formatos import pdf

    return pdf.inspeccionar(contenido, MAX_OBJETOS_PDF, max_paginas).texto_oculto


def _accion_automatica_cruda(nombres: set[str], ctx: _Contexto) -> None:
    if "/OpenAction" in nombres or "/AA" in nombres:
        ctx.agregar("pdf_accion_automatica", "bloqueante", "acción automática en un PDF no inspeccionable")


def _revisar_firmado(nombre: str, contenido: bytes, ctx: _Contexto, profundidad: int) -> None:
    from radicacion.p1_recepcion.formatos import firmados
    from radicacion.p1_recepcion.formatos.base import (
        Danado,
        Excedido,
        NoSoportado,
        Protegido,
        SinContenido,
    )

    try:
        interno, _ = firmados.desenvolver(contenido)
    except Protegido:
        ctx.agregar("cms_cifrado", "advertencia", "contenido CMS cifrado: no se puede leer")
        return
    except SinContenido:
        ctx.agregar("firma_desacoplada_sin_contenido", "advertencia", "firma sin el documento firmado")
        return
    except (Danado, Excedido, NoSoportado) as e:
        ctx.agregar("firmado_ilegible", "bloqueante", f"contenedor firmado no inspeccionable ({e})")
        return
    _validar_contenido(firmados.nombre_interno(nombre), interno, ctx, profundidad)


def _revisar_correo(contenido: bytes, mime: str, ctx: _Contexto, profundidad: int) -> None:
    from radicacion.p1_recepcion.correo import CorreoNoProcesable, MensajeDanado, parsear_correo, parsear_msg

    if ctx.tiempo_de_inspeccion() is None:
        return
    try:
        correo = parsear_msg(contenido) if mime == MIME_MSG else parsear_correo(contenido)
    except (CorreoNoProcesable, MensajeDanado) as e:
        ctx.agregar("correo_no_inspeccionable", "bloqueante", str(e))
        return
    except Exception as e:  # noqa: BLE001 - olefile lanza tipos variados ante un MSG dañado
        ctx.agregar("correo_no_inspeccionable", "bloqueante", type(e).__name__)
        return
    _revisar_mensaje(correo, ctx, profundidad)


def _revisar_mensaje(correo: CorreoParseado, ctx: _Contexto, profundidad: int) -> None:
    _revisar_cuerpo_correo(correo.cuerpo, correo.cuerpo_html, ctx)
    hijos = len(correo.adjuntos) + len(correo.incrustados)
    if hijos > MAX_ENTRADAS_ZIP:
        ctx.agregar("correo_demasiados_adjuntos", "bloqueante", f"{hijos} adjuntos")
        return
    if hijos and profundidad + 1 > ctx.cfg.max_profundidad_contenedores:
        ctx.agregar("profundidad_de_contenedores", "bloqueante", "correo adjunto demasiado anidado")
        return
    for adjunto in correo.adjuntos:
        if ctx.sin_tiempo():
            return
        _validar_contenido(adjunto.nombre, adjunto.contenido, ctx, profundidad + 1)
    for _, interno in correo.incrustados:
        if ctx.sin_tiempo():
            return
        _revisar_mensaje(interno, ctx, profundidad + 1)
    for nombre, motivo in correo.omitidos:
        if motivo == "profundidad_de_contenedores":
            ctx.agregar("profundidad_de_contenedores", "bloqueante", "mensaje incrustado demasiado anidado")
        elif motivo == "adjunto_por_referencia":
            ctx.agregar("correo_adjunto_por_referencia", "advertencia", nombre[:80])
        else:
            ctx.agregar("correo_no_inspeccionable", "bloqueante", f"{motivo}: {nombre[:80]}")


def _revisar_cuerpo_correo(cuerpo: str, html_cuerpo: str | None, ctx: _Contexto) -> None:
    urls = extraer_urls(cuerpo)
    revisado = _con_limites(ctx, cuerpo_html_de_correo, html_cuerpo) if html_cuerpo else None
    if revisado is not None:
        urls += revisado[0]
        if revisado[1]:
            ctx.agregar("correo_html_activo", "advertencia",
                        "HTML del cuerpo con script, eventos, marcos, objetos o formularios")
    _revisar_urls(urls, ctx)


def cuerpo_html_de_correo(html_cuerpo: str) -> tuple[list[str], bool]:
    texto, _ = texto_de_html(html_cuerpo)
    urls = extraer_urls(texto) + enlaces_de_html(html_cuerpo)
    activo = bool(_RE_ACTIVO_MARCADO.search(html_cuerpo.encode("utf-8", errors="replace"))) or \
        _ArbolMarcado(html_cuerpo).activo
    return list(dict.fromkeys(urls)), activo


_MIMES_CABECERA_SIMPLE = ("image/png", "image/jpeg", "image/gif")


def dimensiones_imagen(contenido: bytes, mime: str) -> tuple[int, int] | None:
    """Ancho y alto declarados en la cabecera de un PNG, JPEG o GIF (lectura de bytes, sin decodificar)."""
    if mime == "image/png" and len(contenido) >= 24:
        return int.from_bytes(contenido[16:20], "big"), int.from_bytes(contenido[20:24], "big")
    if mime == "image/gif" and len(contenido) >= 10:
        return int.from_bytes(contenido[6:8], "little"), int.from_bytes(contenido[8:10], "little")
    if mime == "image/jpeg":
        return imagenes.dimensiones_jpeg(contenido)
    return None


def _marcos_simples(contenido: bytes, mime: str) -> tuple[list[tuple[int, int]], int | None]:
    if mime == "image/gif":
        return imagenes.estructura_gif(contenido)
    dimensiones = dimensiones_imagen(contenido, mime)
    fin = imagenes.fin_png(contenido) if mime == "image/png" else imagenes.fin_jpeg(contenido)
    return ([dimensiones] if dimensiones else []), fin


class _BombaDeImagen(Exception):
    """Pillow rechazó la cabecera por declarar demasiados píxeles."""


def marcos_imagen(contenido: bytes, maximo: int) -> list[tuple[int, int]]:
    from PIL import Image

    from radicacion.p1_recepcion.ocr.preprocesamiento import registrar_heif

    registrar_heif()
    try:
        with Image.open(io.BytesIO(contenido)) as imagen:
            marcos = [imagen.size]
            while len(marcos) < maximo:
                try:
                    imagen.seek(len(marcos))
                except EOFError:
                    break
                marcos.append(imagen.size)
            return marcos
    except Image.DecompressionBombError as e:
        raise _BombaDeImagen(str(e)) from e
    except Exception:  # noqa: BLE001 - cabecera ilegible o formato sin decodificador: la lectura lo informa
        return []


def _revisar_dimensiones(contenido: bytes, mime: str, ctx: _Contexto) -> None:
    from radicacion.p1_recepcion.formatos import aislamiento

    paginas = True
    fin = imagenes.fin_riff_o_bmp(contenido, mime)
    if mime in _MIMES_CABECERA_SIMPLE:
        marcos, fin = _marcos_simples(contenido, mime)
        paginas = False
    if fin is not None:
        _revisar_cola(contenido, fin, ctx)
    if mime not in _MIMES_CABECERA_SIMPLE:
        tiempo = ctx.tiempo_de_inspeccion()
        if tiempo is None:
            return
        try:
            marcos = aislamiento.ejecutar_aislado(ctx.cfg, marcos_imagen, contenido, ctx.cfg.max_paginas_pdf + 1,
                                                  tiempo_maximo=tiempo)
        except _BombaDeImagen as e:
            ctx.agregar("imagen_demasiado_grande", "bloqueante", f"bomba de descompresión ({str(e)[:80]})")
            return
        except aislamiento.LimiteExcedido as e:
            ctx.agregar("imagen_inspeccion_excedida", "bloqueante",
                        f"cabecera de imagen no inspeccionable dentro de los límites ({e})")
            return
    if paginas and len(marcos) > ctx.cfg.max_paginas_pdf:
        ctx.agregar("imagen_demasiadas_paginas", "advertencia", f"más de {ctx.cfg.max_paginas_pdf} páginas")
    for ancho, alto in marcos:
        if ancho * alto > MAX_MEGAPIXELES * 1_000_000:
            ctx.agregar("imagen_demasiado_grande", "bloqueante", f"{ancho}x{alto} píxeles (bomba de descompresión)")
            return


_MIMES_COLA_ACTIVA = MIMES_PELIGROSOS | frozenset({MIME_PDF, MIME_MSG}) | MIMES_PAQUETE_ZIP | \
    MIMES_ARCHIVO_COMPRIMIDO


def _revisar_cola(contenido: bytes, fin: int, ctx: _Contexto) -> None:
    cola = contenido[fin:]
    if _cola_activa(cola):
        ctx.agregar("imagen_poliglota", "bloqueante",
                    f"{len(cola)} bytes con marcado activo, un ejecutable o un contenedor después del final de la imagen")
    elif cola.strip(b"\x00 \t\r\n"):
        ctx.agregar("datos_tras_fin_de_imagen", "informativo", f"{len(cola)} bytes después del final de la imagen")


def _cola_activa(cola: bytes) -> bool:
    if not cola.strip(b"\x00 \t\r\n"):
        return False
    if detectar_mime(cola, "") in _MIMES_COLA_ACTIVA:
        return True
    return _parece_texto(cola[:4096]) and bool(_RE_ACTIVO_MARCADO.search(cola))


_COLA_TRAS_ZIP = 64


def _revisar_zip_anexado(contenido: bytes, ctx: _Contexto, profundidad: int) -> None:
    fin = contenido.rfind(b"PK\x05\x06", max(0, len(contenido) - 0xFFFF - 22))
    if fin == -1 or fin + 22 + int.from_bytes(contenido[fin + 20:fin + 22], "little") < len(contenido) - _COLA_TRAS_ZIP:
        return
    try:
        z = zipfile.ZipFile(io.BytesIO(contenido))
        entradas = z.infolist()
    except (zipfile.BadZipFile, OSError, RuntimeError, ValueError, NotImplementedError, EOFError):
        return
    with z:
        if not entradas:
            return
        ctx.agregar("zip_anexado", "advertencia", f"comprimido de {len(entradas)} entradas al final del archivo")
        if profundidad >= ctx.cfg.max_profundidad_zip:
            ctx.agregar("zip_anidado", "bloqueante", "comprimido anexado dentro de otro contenedor")
            return
        if not _estructura_zip_segura(entradas, ctx):
            return
        try:
            _revisar_entradas(_contenidos(z, [i for i in entradas if not i.is_dir() and not (
                i.flag_bits & 0x1 or stat.S_ISLNK(i.external_attr >> 16))], ctx), ctx, profundidad)
        except (zipfile.BadZipFile, OSError, RuntimeError, ValueError, NotImplementedError, EOFError) as e:
            ctx.agregar("zip_corrupto", "bloqueante", f"comprimido anexado: {type(e).__name__}")


def _revisar_office_antiguo(contenido: bytes, mime: str, ctx: _Contexto) -> None:
    ctx.agregar("office_antiguo", "bloqueante", "Office 97-2003: se lee el texto; el original no se sube")
    for codigo, detalle in sorted(set(ole.contenido_activo(contenido, mime))):
        ctx.agregar(codigo, "bloqueante", detalle)


_RE_ACTIVO_MARCADO = re.compile(
    rb"<script|[\s/\"'`]on[a-z]+\s*=|javascript:|vbscript:|<i?frame|<object|<embed|<applet|<form\b|<foreignobject|"
    rb"<meta[^<>]+http-equiv\s*=\s*(?:[\"']\s*)?(?:refresh|set-cookie)", re.IGNORECASE)
_RE_ENTIDAD_EXTERNA = re.compile(r"<!ENTITY\s+(?:%\s+)?[^\s\"'<>]+\s+(?:SYSTEM|PUBLIC)\s")
_ELEMENTOS_ACTIVOS = frozenset({"script", "iframe", "frame", "frameset", "object", "embed", "applet", "form",
                                "foreignobject"})
_ESQUEMAS_ACTIVOS = ("javascript:", "vbscript:", "data:text/html", "data:application/xhtml")
_RE_ESPACIOS_URL = re.compile(r"[\x00-\x20\x7f]+")
_OPCIONES_MARCADO = {"encoding": "utf-8", "no_network": True, "huge_tree": True, "remove_comments": True,
                     "remove_pis": True}
MAX_BYTES_MARCADO = 64 * 1024 * 1024
MAX_MARCADO_EN_LINEA = 256 * 1024


def _con_limites(ctx: _Contexto, funcion, contenido: bytes | str, *argumentos):
    from radicacion.p1_recepcion.formatos import aislamiento

    try:
        if len(contenido) <= MAX_MARCADO_EN_LINEA:
            return funcion(contenido, *argumentos)
        tiempo = ctx.tiempo_de_inspeccion()
        if tiempo is None:
            return None
        return aislamiento.ejecutar_aislado(ctx.cfg, funcion, contenido, *argumentos, tiempo_maximo=tiempo)
    except (aislamiento.LimiteExcedido, MemoryError) as e:
        ctx.agregar("marcado_inspeccion_excedida", "bloqueante",
                    f"marcado no inspeccionable dentro de los límites ({e or type(e).__name__})")
        return None


def _revisar_marcado(contenido: bytes, mime: str, ctx: _Contexto) -> None:
    revisado = _con_limites(ctx, analizar_marcado, contenido, mime)
    if revisado is None:
        return
    estructura, urls, texto = revisado
    for hallazgo in estructura:
        ctx.agregar(*hallazgo)
    _revisar_urls(urls, ctx)
    for hallazgo in texto:
        ctx.agregar(*hallazgo)


_Hallazgos = list[tuple[str, str, str]]


def analizar_marcado(contenido: bytes, mime: str) -> tuple[_Hallazgos, list[str], _Hallazgos]:
    from radicacion.p1_recepcion.formatos.texto import decodificar

    texto_completo = decodificar(contenido)
    arbol = _ArbolMarcado(texto_completo)
    estructura: _Hallazgos = []
    if _RE_ACTIVO_MARCADO.search(contenido) or arbol.activo:
        estructura.append(("contenido_activo", "bloqueante",
                           f"{mime} con script, eventos, marcos, objetos o formularios"))
    if arbol.truncado:
        estructura.append(("marcado_demasiado_anidado", "bloqueante",
                           "más niveles de etiquetas anidadas de los que se pueden inspeccionar"))
    if _RE_ENTIDAD_EXTERNA.search(texto_completo):
        estructura.append(("xml_con_entidades", "bloqueante", "declara entidades externas (archivos o direcciones)"))
    if _utf7(contenido):
        estructura.append(("html_utf7", "bloqueante", "marcado declarado en UTF-7 (puede ocultar scripts)"))
    if mime != MIME_HTML:
        return estructura, [], []
    if arbol.base:
        estructura.append(("html_base", "advertencia", "<base> cambia el destino de todos los enlaces relativos"))
    texto, detecciones = texto_de_html(texto_completo[:MAX_BYTES_MARCADO])
    del_texto = [(d.codigo, "advertencia", d.extracto) for d in detecciones]
    del_texto += [("instruccion_oculta", "advertencia", f"{codigo} en el HTML")
                  for codigo in detectar_instrucciones_ocultas(texto)]
    return estructura, list(dict.fromkeys(arbol.urls)), del_texto


def marcado_activo(contenido: bytes) -> bool:
    from radicacion.p1_recepcion.formatos.texto import decodificar

    return bool(_RE_ACTIVO_MARCADO.search(contenido)) or _utf7(contenido) or _ArbolMarcado(decodificar(contenido)).activo


_RE_UTF7 = re.compile(rb"charset\s*=\s*(?:[\"']\s*)?(?:x-)?utf-?7(?![0-9])", re.IGNORECASE)
_BOM_UTF7 = (b"+/v8", b"+/v9", b"+/v+", b"+/v/")


def _utf7(contenido: bytes) -> bool:
    return contenido.lstrip()[:4] in _BOM_UTF7 or bool(_RE_UTF7.search(contenido))


_ATRIBUTOS_URL = frozenset({"href", "src", "action", "formaction", "data", "background", "poster"})


class _ArbolMarcado:
    def __init__(self, texto: str) -> None:
        self.activo = self.base = self.truncado = False
        self.urls: list[str] = []
        parser = lxml_html.HTMLParser(**_OPCIONES_MARCADO)
        try:
            raiz = lxml_html.document_fromstring(texto.encode("utf-8", errors="replace"), parser=parser)
        except (etree.LxmlError, ValueError):
            return
        self.truncado = ofimatica.anidamiento_excesivo(parser.error_log)
        for elemento in raiz.iter():
            if isinstance(elemento.tag, str):
                self._elemento(elemento)

    def _elemento(self, elemento) -> None:
        etiqueta = elemento.tag.lower().rsplit("}", 1)[-1].rsplit(":", 1)[-1]
        if etiqueta in _ELEMENTOS_ACTIVOS or (
                etiqueta == "meta" and (elemento.get("http-equiv") or "").strip().lower() in ("refresh", "set-cookie")):
            self.activo = True
        self.base = self.base or etiqueta == "base"
        for atributo, valor in elemento.attrib.items():
            nombre = atributo.lower().rsplit(":", 1)[-1]
            if nombre.startswith("on"):
                self.activo = True
            url = _RE_ESPACIOS_URL.sub("", html.unescape(valor)).lower()
            if any(esquema in url for esquema in _ESQUEMAS_ACTIVOS):
                self.activo = True
            if nombre in _ATRIBUTOS_URL and valor.strip():
                self.urls.append(valor.strip())


_RE_RTF_OBJETO = re.compile(rb"\\obj[a-z]*")
_RE_RTF_CAMPO_ACTIVO = re.compile(rb"^\s*(?:INCLUDEPICTURE|INCLUDETEXT|IMPORT|LINK)\b|\bDDE(?:AUTO)?\b",
                                  re.IGNORECASE)


def _revisar_rtf(contenido: bytes, ctx: _Contexto) -> None:
    if _RE_RTF_OBJETO.search(contenido):
        ctx.agregar("rtf_objeto_incrustado", "bloqueante", "RTF con objeto OLE incrustado o vinculado")
    if any(_RE_RTF_CAMPO_ACTIVO.search(i) for i in ofimatica.instrucciones_rtf(contenido, ctx.sin_tiempo)):
        ctx.agregar("rtf_campo_activo", "bloqueante", "campo DDE, INCLUDE, IMPORT o LINK")


def _revisar_zip(nombre: str, contenido: bytes, mime: str, ctx: _Contexto, profundidad: int) -> None:
    try:
        with zipfile.ZipFile(io.BytesIO(contenido)) as z:
            entradas = z.infolist()
            if not _estructura_zip_segura(entradas, ctx):
                return
            archivos = [i for i in entradas if not i.is_dir()]
            archivos = [i for i in archivos if not (i.flag_bits & 0x1 or stat.S_ISLNK(i.external_attr >> 16))]
            propio = mime != MIME_ZIP and (_extension_coincide(_extension(nombre), mime) or _paquete_valido(z, mime))
            if mime in MIMES_ODF:
                _revisar_odf(z, archivos, mime, ctx, profundidad, propio)
            elif mime == MIME_IWORK:
                _revisar_iwork(z, archivos, mime, ctx, profundidad, propio)
            elif mime != MIME_ZIP:
                _revisar_ooxml(z, archivos, mime, ctx, profundidad, propio)
            if propio:
                archivos = [i for i in archivos if _entrada_ajena(i.filename, mime)]
                if archivos:
                    ctx.agregar("paquete_con_entradas_ajenas", "advertencia",
                                ", ".join(i.filename[:60] for i in archivos[:5]))
            _revisar_entradas(_contenidos(z, archivos, ctx), ctx, profundidad)
    except (zipfile.BadZipFile, OSError, RuntimeError, ValueError, NotImplementedError, EOFError) as e:
        ctx.agregar("zip_corrupto", "bloqueante", type(e).__name__)


def _contenidos(z: zipfile.ZipFile, entradas: list[zipfile.ZipInfo], ctx: _Contexto) -> Iterable[tuple[str, bytes]]:
    for info in entradas:
        datos = _leer_entrada(z, info, ctx)
        if datos is not None:
            yield nombre_entrada(info), datos


def _leer_entrada(z: zipfile.ZipFile, info: zipfile.ZipInfo, ctx: _Contexto, avisar: bool = True) -> bytes | None:
    if info.file_size > ctx.cfg.tamano_maximo_anexo_mb * 1024 * 1024:
        if avisar:
            ctx.agregar("tamano_excedido", "bloqueante", f"entrada de {info.file_size} bytes")
        return None
    with z.open(info) as f:
        return f.read(info.file_size)


_PARTES_PRINCIPALES = {
    MIME_DOCX: ("word/document.xml", ("wordprocessingml.document.main+xml", "wordprocessingml.template.main+xml")),
    MIME_XLSX: ("xl/workbook.xml", ("spreadsheetml.sheet.main+xml", "spreadsheetml.template.main+xml")),
    MIME_PPTX: ("ppt/presentation.xml", ("presentationml.presentation.main+xml", "presentationml.slideshow.main+xml",
                                         "presentationml.template.main+xml")),
    MIME_DOCM: ("word/document.xml", ("document.macroenabled.main+xml", "template.macroenabledtemplate.main+xml")),
    MIME_XLSM: ("xl/workbook.xml", ("sheet.macroenabled.main+xml", "template.macroenabled.main+xml")),
    MIME_PPTM: ("ppt/presentation.xml", ("presentation.macroenabled.main+xml", "slideshow.macroenabled.main+xml",
                                         "template.macroenabled.main+xml")),
    MIME_XLSB: ("xl/workbook.bin", ("sheet.binary.macroenabled.main",)),
}


def _paquete_valido(z: zipfile.ZipFile, mime: str) -> bool:
    nombres = {n.lower() for n in z.namelist()}
    if mime in MIMES_ODF:
        return {"content.xml", "meta-inf/manifest.xml"} <= nombres
    if mime == MIME_IWORK:
        return _tipo_zip_nombres(nombres) == MIME_IWORK
    principal = _PARTES_PRINCIPALES.get(mime)
    if principal is None or not {"[content_types].xml", "_rels/.rels"} <= nombres:
        return False
    raiz = ofimatica.arbol_xml(_leer_limitado(z, "[Content_Types].xml", 512 * 1024))
    parte, tipos = principal
    return raiz is not None and any(
        (o.get("PartName") or "").lstrip("/").lower() == parte and (o.get("ContentType") or "").lower().endswith(tipos)
        for o in raiz.iter("{*}Override"))


_RE_PROPIA_ODF = re.compile(r"^(?:mimetype$|meta-inf/|(?:content|styles|meta|settings)\.xml$|manifest\.rdf$|"
                            r"layout-cache$|(?:pictures|thumbnails|configurations2|objectreplacements|basic|scripts|"
                            r"dialogs|media)/|object \d+(?:/|$))")
_RE_PROPIA_OOXML = re.compile(r"^(?:\[content_types\]\.xml$|(?:_rels|docprops|docmetadata|customxml|customui|"
                              r"_xmlsignatures|\[trash\])/)")
_DIRECTORIOS_OOXML = {MIME_DOCX: ("word/",), MIME_XLSX: ("xl/",), MIME_PPTX: ("ppt/",), MIME_DOCM: ("word/",),
                      MIME_XLSM: ("xl/",), MIME_PPTM: ("ppt/",), MIME_XLSB: ("xl/",)}
_RE_PROPIA_IWORK = re.compile(r"^(?:index/|metadata/|data/|quicklook/|preview[\w-]*\.(?:jpg|jpeg|png)$|"
                              r"index\.(?:xml|apxl)(?:\.gz)?$|thumbs/|buildversionhistory\.plist$|"
                              r"(?:contents|thumbnails)/|documentidentifier$|metadata\.plist$)")


def _entrada_ajena(ruta: str, mime: str) -> bool:
    ruta = ruta.lower()
    if mime in MIMES_ODF:
        return not _RE_PROPIA_ODF.match(ruta)
    if mime == MIME_IWORK:
        return not _RE_PROPIA_IWORK.match(ruta)
    return not (_RE_PROPIA_OOXML.match(ruta) or ruta.startswith(_DIRECTORIOS_OOXML[mime]))


def nombre_entrada(info: zipfile.ZipInfo) -> str:
    if info.flag_bits & 0x800:
        return info.filename
    crudo = info.filename.encode("cp437", errors="replace")
    try:
        return crudo.decode("utf-8")
    except UnicodeDecodeError:
        return crudo.decode("cp850", errors="replace")


def _estructura_zip_segura(entradas: list[zipfile.ZipInfo], ctx: _Contexto) -> bool:
    """Revisa metadatos (sin descomprimir). Devuelve False si no se debe seguir leyendo el contenido."""
    if not ctx.contar_entradas(len(entradas)):
        return False
    seguro = _tamanos_zip_seguros(entradas, ctx)
    desplazamientos: set[int] = set()
    for info in entradas:
        seguro &= _entrada_zip_segura(info, ctx)
        if info.header_offset in desplazamientos:
            ctx.agregar("zip_entradas_solapadas", "bloqueante", "varias entradas comparten datos (bomba no recursiva)")
            seguro = False
        desplazamientos.add(info.header_offset)
    return seguro


def _tamanos_zip_seguros(entradas: list[zipfile.ZipInfo], ctx: _Contexto) -> bool:
    total = sum(i.file_size for i in entradas)
    if not ctx.descomprimir(total, "zip"):
        return False
    for info in entradas:
        ratio = info.file_size / max(info.compress_size, 1)
        if info.file_size >= MIN_BYTES_PARA_RATIO and ratio > MAX_RATIO_COMPRESION:
            ctx.agregar("zip_bomba", "bloqueante", f"ratio de compresión {ratio:.0f}:1")
            return False
    return True


_DISPOSITIVOS_WINDOWS = frozenset({"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} | {
    f"{puerto}{numero}" for puerto in ("COM", "LPT") for numero in "123456789"})
_MAX_BYTES_SEGMENTO = 255


def _ruta_insegura(ruta: str) -> bool:
    return _ruta_no_admitida(ruta) or _ruta_no_admitida(unicodedata.normalize("NFKC", ruta))


def _ruta_no_admitida(ruta: str) -> bool:
    if ruta.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", ruta) or "\x00" in ruta:
        return True
    return any(segmento == ".." or len(segmento.encode("utf-8", errors="replace")) > _MAX_BYTES_SEGMENTO
               or segmento.split(".", 1)[0].rstrip().upper() in _DISPOSITIVOS_WINDOWS
               for segmento in re.split(r"[\\/]", ruta))


def _entrada_zip_segura(info: zipfile.ZipInfo, ctx: _Contexto) -> bool:
    """Rutas absolutas o con '..'."""
    if _ruta_insegura(info.filename):
        ctx.agregar("zip_ruta_insegura", "bloqueante", info.filename[:200])
    if stat.S_ISLNK(info.external_attr >> 16):
        ctx.agregar("zip_enlace_simbolico", "bloqueante", info.filename[:200])
    if info.flag_bits & 0x1:
        ctx.agregar("zip_cifrado", "bloqueante", "entrada cifrada: no se puede inspeccionar")
    return True


def _revisar_entradas(entradas: Iterable[tuple[str, bytes]], ctx: _Contexto, profundidad: int) -> None:
    """Cada entrada se valida como si fuera un anexo, en memoria (acotada: el total declarado ya se verificó)."""
    for nombre, datos in entradas:
        if ctx.sin_tiempo():
            return
        mime = detectar_mime(datos, nombre)
        if mime in MIMES_ARCHIVO_COMPRIMIDO or _extension(nombre) in {"zip", "rar", "7z", "gz", "tar", "tgz"}:
            if profundidad + 1 >= ctx.cfg.max_profundidad_zip:
                ctx.agregar("zip_anidado", "bloqueante", nombre[:200])
                continue
        _validar_contenido(nombre, datos, ctx, profundidad + 1)


def _revisar_archivo(contenido: bytes, ctx: _Contexto, profundidad: int, formato: str) -> None:
    from radicacion.p1_recepcion.formatos import aislamiento, comprimidos
    from radicacion.p1_recepcion.formatos.base import ErrorFormato, Excedido

    maximo_total = MAX_BYTES_DESCOMPRIMIDOS
    tiempo = ctx.tiempo_de_inspeccion()
    if tiempo is None:
        return
    try:
        listado = aislamiento.ejecutar_aislado(ctx.cfg, comprimidos.listar, formato, contenido, tiempo_maximo=tiempo)
    except (aislamiento.LimiteExcedido, ErrorFormato) as e:
        ctx.agregar("zip_corrupto", "bloqueante", f"{formato} no inspeccionable ({e})")
        return
    if listado.cifrado:
        ctx.agregar("zip_cifrado", "bloqueante", f"{formato} cifrado: no se puede inspeccionar")
        return
    if not ctx.contar_entradas(len(listado.entradas)):
        return
    total = sum(tamano for _, tamano, _ in listado.entradas)
    if not ctx.descomprimir(total, formato):
        return
    if total > maximo_total or (total >= MIN_BYTES_PARA_RATIO and total / max(len(contenido), 1) > MAX_RATIO_COMPRESION):
        ctx.agregar("zip_bomba", "bloqueante", f"{formato} declara {total} bytes descomprimidos")
        return
    for nombre, _, no_regular in listado.entradas:
        if _ruta_insegura(nombre):
            ctx.agregar("zip_ruta_insegura", "bloqueante", nombre[:200])
        if no_regular:
            ctx.agregar("zip_enlace_simbolico", "bloqueante", f"enlace o dispositivo: {nombre[:180]}")
    tiempo = ctx.tiempo_de_inspeccion()
    if tiempo is None:
        return
    try:
        entradas = aislamiento.ejecutar_aislado(ctx.cfg, comprimidos.leer, formato, contenido, maximo_total,
                                                ctx.cfg.tamano_maximo_anexo_mb * 1024 * 1024, tiempo_maximo=tiempo)
    except Excedido:
        ctx.agregar("zip_bomba", "bloqueante", f"{formato}: el contenido real pasa los límites declarados")
        return
    except (aislamiento.LimiteExcedido, ErrorFormato) as e:
        ctx.agregar("zip_corrupto", "bloqueante", f"{formato} no inspeccionable ({e})")
        return
    grandes = [n for n, datos in entradas if datos is None]
    if grandes:
        ctx.agregar("tamano_excedido", "bloqueante", f"entrada de más de {ctx.cfg.tamano_maximo_anexo_mb} MB")
    _revisar_entradas(((n, d) for n, d in entradas if d is not None), ctx, profundidad)


def _revisar_flujo_comprimido(nombre: str, contenido: bytes, mime: str, ctx: _Contexto, profundidad: int) -> None:
    from radicacion.p1_recepcion.formatos import aislamiento, comprimidos
    from radicacion.p1_recepcion.formatos.base import ErrorFormato, Excedido

    maximo = ctx.cfg.tamano_maximo_anexo_mb * 1024 * 1024
    tiempo = ctx.tiempo_de_inspeccion()
    if tiempo is None:
        return
    try:
        interno = aislamiento.ejecutar_aislado(ctx.cfg, comprimidos.descomprimir_flujo, contenido, mime, maximo,
                                               tiempo_maximo=tiempo)
    except Excedido:
        ctx.agregar("zip_bomba", "bloqueante", f"se expande a más de {ctx.cfg.tamano_maximo_anexo_mb} MB")
        return
    except (aislamiento.LimiteExcedido, ErrorFormato) as e:
        ctx.agregar("zip_corrupto", "bloqueante", f"comprimido no inspeccionable ({e})")
        return
    if not ctx.descomprimir(len(interno), mime):
        return
    if len(interno) >= MIN_BYTES_PARA_RATIO and len(interno) / max(len(contenido), 1) > MAX_RATIO_COMPRESION:
        ctx.agregar("zip_bomba", "bloqueante", f"proporción de compresión {len(interno) // max(len(contenido), 1)}:1")
        return
    _revisar_entradas([(comprimidos.nombre_descomprimido(nombre), interno)], ctx, profundidad)


_EXTENSIONES_XML = frozenset({"xml", "rels", "vml"})
_MIMES_OPACOS = frozenset({MIME_BINARIO, MIME_TEXTO, MIME_EML, "application/gzip", "application/x-bzip2",
                           "application/x-xz"})


def _parece_xml(ruta: str, datos: bytes) -> bool:
    return _extension(ruta) in _EXTENSIONES_XML and (
        datos.lstrip(b"\xef\xbb\xbf \t\r\n")[:1] == b"<" or datos[:2] in (b"\xff\xfe", b"\xfe\xff"))


def _partes(z: zipfile.ZipFile, archivos: list[zipfile.ZipInfo], mime: str, ctx: _Contexto, profundidad: int,
            propio: bool) -> Iterable[tuple[str, ofimatica.ParteXML]]:
    avisos: set[str] = set()
    for info in archivos:
        if ctx.sin_tiempo():
            return
        ruta = info.filename.lower()
        de_paquete = propio and not _entrada_ajena(ruta, mime)
        datos = _leer_entrada(z, info, ctx, avisar=de_paquete)
        if datos is None:
            continue
        if _parece_xml(ruta, datos):
            parte = ofimatica.analizar_parte(datos, ctx.sin_tiempo)
            if parte is not None:
                _revisar_xml(parte, avisos, ctx)
                yield ruta, parte
        elif de_paquete:
            _revisar_parte(nombre_entrada(info), datos, ctx, profundidad)


def _revisar_xml(parte: ofimatica.ParteXML, avisos: set[str], ctx: _Contexto) -> None:
    if parte.entidades and "xml_con_entidades" not in avisos:
        ctx.agregar("xml_con_entidades", "bloqueante", "parte XML que declara entidades (DTD)")
        avisos.add("xml_con_entidades")
    if parte.anidamiento_excesivo and "marcado_demasiado_anidado" not in avisos:
        ctx.agregar("marcado_demasiado_anidado", "bloqueante",
                    "parte XML con más niveles anidados de los que se pueden inspeccionar")
        avisos.add("marcado_demasiado_anidado")


def _revisar_parte(nombre: str, datos: bytes, ctx: _Contexto, profundidad: int) -> None:
    mime = detectar_mime(datos, nombre)
    if mime in _MIMES_OPACOS:
        return
    if mime == MIME_OLE:
        ctx.agregar("ole_objeto_incrustado", "bloqueante", f"objeto OLE o proyecto VBA: {nombre[:120]}")
        return
    if mime == MIME_SVG:
        _revisar_marcado(datos, mime, ctx)
        return
    if mime in MIMES_ARCHIVO_COMPRIMIDO and profundidad + 1 >= ctx.cfg.max_profundidad_zip:
        ctx.agregar("zip_anidado", "bloqueante", nombre[:200])
        return
    _revisar_por_tipo(nombre, datos, mime, ctx, profundidad + 1)


def _revisar_ooxml(z: zipfile.ZipFile, archivos: list[zipfile.ZipInfo], mime: str, ctx: _Contexto, profundidad: int,
                   propio: bool) -> None:
    nombres = [i.filename.lower() for i in archivos]
    if any(n.endswith("vbaproject.bin") for n in nombres):
        ctx.agregar("macros", "bloqueante", "proyecto VBA (vbaProject.bin)")
    if any(re.search(r"(embeddings/oleobject[^/]*\.bin|activex/)", n) for n in nombres):
        ctx.agregar("ooxml_objeto_activo", "bloqueante", "objeto OLE incrustado o control ActiveX")
    hallados: set[tuple[str, str]] = set()
    if any(ofimatica.es_macrohoja(n) for n in nombres):
        hallados.add(_MACROHOJA)
    for ruta, parte in _partes(z, archivos, mime, ctx, profundidad, propio):
        hallados |= _activo_ooxml(ruta, parte)
    for codigo, detalle in sorted(hallados):
        ctx.agregar(codigo, "bloqueante", detalle)


_MACROHOJA = ("macros", "hoja de macros de Excel 4.0")


def _activo_ooxml(ruta: str, parte: ofimatica.ParteXML) -> set[tuple[str, str]]:
    hallados: set[tuple[str, str]] = set()
    if ruta.endswith(".rels"):
        if parte.relacion_peligrosa:
            hallados.add(("ooxml_referencia_externa", "plantilla, objeto o recurso externo que se carga al abrir"))
        if parte.relacion_a_macrohoja:
            hallados.add(_MACROHOJA)
        return hallados
    if ruta == "[content_types].xml":
        return {_MACROHOJA} if parte.tipo_de_macrohoja else hallados
    if ofimatica.es_macrohoja(parte.raiz):
        hallados.add(_MACROHOJA)
    if "dde" in parte.campos:
        hallados.add(("ooxml_dde", "campo DDE (ejecución de comandos)"))
    if "remoto" in parte.campos:
        hallados.add(("ooxml_campo_remoto", "campo que incluye contenido remoto o de una ruta de red"))
    if "dde" in parte.formulas:
        hallados.add(("ooxml_dde", "fórmula DDE (ejecución de comandos)"))
    if "funcion" in parte.formulas:
        hallados.add(("ooxml_funcion_peligrosa", "fórmula con WEBSERVICE, CALL, REGISTER o EXEC"))
    if parte.elementos & {"ddelink", "olelink"}:
        hallados.add(("ooxml_dde", "vínculo DDE u OLE en un libro externo"))
    if parte.accion_ejecutable:
        hallados.add(("ooxml_accion_ejecutable", "acción de diapositiva que ejecuta un programa o macro"))
    return hallados


def _revisar_iwork(z: zipfile.ZipFile, archivos: list[zipfile.ZipInfo], mime: str, ctx: _Contexto, profundidad: int,
                   propio: bool) -> None:
    """Pages, Numbers y Keynote: no tienen macros."""
    for _ in _partes(z, archivos, mime, ctx, profundidad, propio):
        pass


_RE_ODF_OLE = re.compile(r"^object \d+$")
_DETALLES_ODF = {
    "macros": "evento o enlace que ejecuta una macro o script",
    "odf_dde": "enlace o función DDE (ejecución de comandos)",
    "odf_referencia_externa": "sección o tabla que se carga de una fuente externa",
}


def _revisar_odf(z: zipfile.ZipFile, archivos: list[zipfile.ZipInfo], mime: str, ctx: _Contexto, profundidad: int,
                 propio: bool) -> None:
    nombres = [i.filename.lower() for i in archivos]
    if any(n.startswith(("basic/", "scripts/")) for n in nombres):
        ctx.agregar("macros", "bloqueante", "documento OpenDocument con macros o scripts")
    if any(_RE_ODF_OLE.match(n) for n in nombres):
        ctx.agregar("odf_objeto_activo", "bloqueante", "objeto OLE incrustado")
    manifiesto = _leer_limitado(z, "META-INF/manifest.xml", 1024 * 1024) if "meta-inf/manifest.xml" in nombres else b""
    if b"encryption-data" in manifiesto:
        ctx.agregar("office_con_clave", "advertencia", "documento OpenDocument con contraseña: no se puede leer")
        return
    codigos: set[str] = set()
    for _, parte in _partes(z, archivos, mime, ctx, profundidad, propio):
        codigos |= ofimatica.activo_odf(parte)
    for codigo in sorted(codigos):
        ctx.agregar(codigo, "bloqueante", _DETALLES_ODF[codigo])
