"""Comprimidos y documentos de Office con contraseña: se abren con los documentos y NIT del caso."""
from __future__ import annotations

import io
import time
import zipfile
from collections.abc import Iterable

from radicacion.p1_recepcion.formatos.base import Danado, Excedido, Protegido
from radicacion.p1_recepcion.formatos.comprimidos import MIME_7Z, MIME_ZIP, leer_7z, listar_7z

MIME_OFFICE_CIFRADO = "application/x-office-cifrado"
MIMES_OFFICE_BINARIO = frozenset({"application/msword", "application/vnd.ms-excel", "application/vnd.ms-powerpoint"})
TIEMPO_MAXIMO_S = 60.0
_CLAVE_DE_EXCEL = "VelvetSweatshop"


def abrir(contenido: bytes, mime: str, claves: Iterable[str],
          tiempo_maximo: float = TIEMPO_MAXIMO_S) -> tuple[bytes, str] | None:
    """(copia sin contraseña, clave), o None si el archivo no tiene contraseña o ninguna clave lo abre."""
    intento = {MIME_ZIP: _zip, MIME_7Z: _7z}.get(mime) or (
        _office if mime == MIME_OFFICE_CIFRADO or mime in MIMES_OFFICE_BINARIO else None)
    if intento is None or not _cerrado(contenido, mime):
        return None
    limite = time.monotonic() + tiempo_maximo
    for clave in (*claves, *((_CLAVE_DE_EXCEL,) if intento is _office else ())):
        abierto = intento(contenido, clave)
        if abierto is not None:
            return abierto, clave
        if time.monotonic() >= limite:
            break
    return None


def _cerrado(contenido: bytes, mime: str) -> bool:
    try:
        if mime == MIME_ZIP:
            with zipfile.ZipFile(io.BytesIO(contenido)) as z:
                return any(i.flag_bits & 0x1 for i in z.infolist())
        if mime == MIME_7Z:
            return listar_7z(contenido).cifrado
        import msoffcrypto
        return msoffcrypto.OfficeFile(io.BytesIO(contenido)).is_encrypted()
    except Exception:  # noqa: BLE001 - un archivo dañado o de otro tipo sigue su lectura normal, que informa el motivo
        return False


def _empaquetar(entradas: Iterable[tuple[str, bytes]]) -> bytes:
    """ZIP sin comprimir, en memoria, con las mismas entradas y en el mismo orden."""
    memoria = io.BytesIO()
    with zipfile.ZipFile(memoria, "w", zipfile.ZIP_STORED) as z:
        for nombre, datos in entradas:
            z.writestr(zipfile.ZipInfo(nombre), datos)
    return memoria.getvalue()


def _zip(contenido: bytes, clave: str) -> bytes | None:
    import libarchive

    from radicacion.seguridad.archivos import MAX_BYTES_DESCOMPRIMIDOS, MAX_ENTRADAS_ZIP

    entradas: list[tuple[str, bytes]] = []
    total = 0
    try:
        with libarchive.memory_reader(contenido, format_name="zip", filter_name="none", passphrase=clave) as archivo:
            for entrada in archivo:
                if not entrada.isreg:
                    continue
                if len(entradas) >= MAX_ENTRADAS_ZIP:
                    raise Excedido("zip_demasiadas_entradas")
                partes: list[bytes] = []
                for bloque in entrada.get_blocks():
                    total += len(bloque)
                    if total > MAX_BYTES_DESCOMPRIMIDOS:
                        raise Excedido("zip_tamano_total")
                    partes.append(bloque)
                entradas.append((entrada.pathname or "", b"".join(partes)))
    except libarchive.ArchiveError:
        return None
    return _empaquetar(entradas)


def _7z(contenido: bytes, clave: str) -> bytes | None:
    from radicacion.seguridad.archivos import MAX_BYTES_DESCOMPRIMIDOS, MAX_ENTRADAS_ZIP

    try:
        listado = listar_7z(contenido, clave)
        if len(listado.entradas) > MAX_ENTRADAS_ZIP:
            raise Excedido("zip_demasiadas_entradas")
        return _empaquetar(leer_7z(contenido, MAX_BYTES_DESCOMPRIMIDOS,
                                   [n for n, _, no_regular in listado.entradas if not no_regular], clave))
    except (Danado, Protegido):
        return None


def _office(contenido: bytes, clave: str) -> bytes | None:
    import msoffcrypto

    salida = io.BytesIO()
    try:
        archivo = msoffcrypto.OfficeFile(io.BytesIO(contenido))
        archivo.load_key(password=clave)
        archivo.decrypt(salida)
    except Exception:  # noqa: BLE001 - msoffcrypto lanza tipos variados ante una clave que no es
        return None
    return salida.getvalue()
