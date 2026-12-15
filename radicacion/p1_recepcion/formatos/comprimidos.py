"""ZIP."""
from __future__ import annotations

import bz2
import io
import lzma
import tarfile
import zipfile
import zlib
from dataclasses import dataclass

from radicacion.p1_recepcion.formatos.base import (
    Aviso,
    Contexto,
    Danado,
    DocumentoExtraido,
    ErrorFormato,
    Excedido,
    Formato,
    Protegido,
)
from radicacion.p1_recepcion.formatos.despacho import extraer_hijo, incorporar_hijo
from radicacion.p1_recepcion.formatos.firmados import FirmasDeHijos

MIME_ZIP = "application/zip"
MIME_7Z = "application/x-7z-compressed"
MIME_RAR = "application/vnd.rar"
MIME_TAR = "application/x-tar"
MIME_GZIP = "application/gzip"
MIME_BZIP2 = "application/x-bzip2"
MIME_XZ = "application/x-xz"
MIMES_FLUJO = frozenset({MIME_GZIP, MIME_BZIP2, MIME_XZ})
_BLOQUE = 1024 * 1024
_ERRORES_ZIP = (zipfile.BadZipFile, OSError, RuntimeError, ValueError, NotImplementedError, EOFError)


def extraer_zip(contenido: bytes, ctx: Contexto) -> DocumentoExtraido:
    from radicacion.seguridad.archivos import MAX_BYTES_DESCOMPRIMIDOS, MAX_ENTRADAS_ZIP, nombre_entrada

    maximo_entrada = ctx.cfg.tamano_maximo_anexo_mb * 1024 * 1024
    firmas_hijos = FirmasDeHijos(ctx)
    try:
        with zipfile.ZipFile(io.BytesIO(contenido)) as z:
            entradas = [i for i in z.infolist() if not i.is_dir()]
            if len(entradas) > MAX_ENTRADAS_ZIP:
                raise Excedido("zip_demasiadas_entradas")
            if sum(i.file_size for i in entradas) > MAX_BYTES_DESCOMPRIMIDOS:
                raise Excedido("zip_tamano_total")
            resultado = DocumentoExtraido()
            for indice, info in enumerate(entradas, start=1):
                sufijo, nombre = str(indice), nombre_entrada(info)
                if info.flag_bits & 0x1:
                    if ctx.inicio:
                        resultado.avisos.append(Aviso("protegido", "comprimido_con_clave", sufijo))
                    continue
                datos = _leer_acotado(z, info, maximo_entrada)
                if datos is None:
                    if ctx.inicio:
                        resultado.avisos.append(Aviso("excedido", "entrada_demasiado_grande", sufijo))
                    continue
                hijo = extraer_hijo(nombre, datos, ctx)
                incorporar_hijo(resultado, hijo, sufijo, nombre, ctx)
                firmas_hijos.agregar(sufijo, nombre, datos, hijo)
    except _ERRORES_ZIP as e:
        raise Danado("zip_danado") from e
    resultado.avisos += firmas_hijos.avisos()
    return resultado


def _leer_acotado(z: zipfile.ZipFile, info: zipfile.ZipInfo, maximo: int) -> bytes | None:
    """Nunca lee más de lo declarado ni del máximo por anexo (tamaños declarados falsos)."""
    limite = min(info.file_size, maximo)
    with z.open(info) as f:
        datos = f.read(limite + 1)
    return None if len(datos) > limite else datos


@dataclass
class Listado:
    entradas: list[tuple[str, int, bool]]
    cifrado: bool = False


def listar_7z(contenido: bytes, clave: str | None = None) -> Listado:
    """Encabezado de un 7z sin descomprimir entradas. Un encabezado cifrado cuenta como archivo cifrado."""
    import py7zr

    try:
        with py7zr.SevenZipFile(io.BytesIO(contenido), password=clave) as archivo:
            return Listado([(i.filename, i.uncompressed, i.is_symlink) for i in archivo.list() if not i.is_directory],
                           archivo.needs_password())
    except py7zr.PasswordRequired:
        return Listado([], cifrado=True)
    except Exception as e:  # noqa: BLE001 - py7zr lanza tipos variados ante un archivo dañado
        raise Danado("7z_danado") from e


def leer_7z(contenido: bytes, maximo_total: int, nombres: list[str] | None = None,
            clave: str | None = None) -> list[tuple[str, bytes]]:
    """Entradas descomprimidas en memoria (todas o solo `nombres`); `Excedido` si superan `maximo_total`."""
    import py7zr
    from py7zr.io import BytesIOFactory

    fabrica = BytesIOFactory(maximo_total)
    try:
        with py7zr.SevenZipFile(io.BytesIO(contenido), password=clave, max_extract_size=maximo_total) as archivo:
            archivo.extract(targets=nombres, factory=fabrica)
    except py7zr.DecompressionBombError as e:
        raise Excedido("zip_tamano_total") from e
    except py7zr.PasswordRequired as e:
        raise Protegido("comprimido_con_clave") from e
    except Exception as e:  # noqa: BLE001 - py7zr lanza tipos variados ante un archivo dañado
        raise Danado("7z_danado") from e
    entradas = []
    for nombre, producto in fabrica.products.items():
        producto.seek(0)
        entradas.append((nombre, producto.read()))
    return entradas


def extraer_7z(contenido: bytes, ctx: Contexto) -> DocumentoExtraido:
    from radicacion.seguridad.archivos import MAX_BYTES_DESCOMPRIMIDOS, MAX_ENTRADAS_ZIP

    listado = listar_7z(contenido)
    if listado.cifrado:
        raise Protegido("comprimido_con_clave")
    if len(listado.entradas) > MAX_ENTRADAS_ZIP:
        raise Excedido("zip_demasiadas_entradas")
    maximo_total = MAX_BYTES_DESCOMPRIMIDOS
    if sum(tamano for _, tamano, _ in listado.entradas) > maximo_total:
        raise Excedido("zip_tamano_total")
    maximo_entrada = ctx.cfg.tamano_maximo_anexo_mb * 1024 * 1024
    resultado = DocumentoExtraido()
    grandes = [n for n, tamano, _ in listado.entradas if tamano > maximo_entrada]
    leidas = leer_7z(contenido, maximo_total, [n for n, _, enlace in listado.entradas if n not in grandes and not enlace])
    firmas_hijos = FirmasDeHijos(ctx)
    for indice, (nombre, datos) in enumerate(leidas, start=1):
        hijo = extraer_hijo(nombre, datos, ctx)
        incorporar_hijo(resultado, hijo, str(indice), nombre, ctx)
        firmas_hijos.agregar(str(indice), nombre, datos, hijo)
    resultado.avisos += firmas_hijos.avisos()
    if ctx.inicio:
        for indice, nombre in enumerate(grandes, start=len(leidas) + 1):
            resultado.avisos.append(Aviso("excedido", "entrada_demasiado_grande", str(indice)))
    return resultado


def _formato_rar(contenido: bytes) -> str:
    return "rar5" if contenido.startswith(b"Rar!\x1a\x07\x01\x00") else "rar"


def listar_rar(contenido: bytes) -> Listado:
    """Encabezados de un RAR sin descomprimir. Un encabezado cifrado (sin clave no hay listado) cuenta como cifrado."""
    import libarchive

    entradas: list[tuple[str, int, bool]] = []
    try:
        with libarchive.memory_reader(contenido, format_name=_formato_rar(contenido), filter_name="none") as archivo:
            for entrada in archivo:
                if entrada.isdir:
                    continue
                entradas.append((entrada.pathname or "", entrada.size or 0, not entrada.isreg))
    except libarchive.ArchiveError as e:
        if "encrypt" in str(e).lower() or "passphrase" in str(e).lower():
            return Listado([], cifrado=True)
        raise Danado("rar_danado") from e
    return Listado(entradas)


def leer_rar(contenido: bytes, maximo_total: int, maximo_entrada: int) -> list[tuple[str, bytes | None]]:
    """Entradas regulares en memoria; None si una pasa `maximo_entrada`."""
    import libarchive

    salida: list[tuple[str, bytes | None]] = []
    total = 0
    try:
        with libarchive.memory_reader(contenido, format_name=_formato_rar(contenido), filter_name="none") as archivo:
            for entrada in archivo:
                if not entrada.isreg:
                    continue
                partes: list[bytes] = []
                leido = 0
                for bloque in entrada.get_blocks():
                    leido += len(bloque)
                    total += len(bloque)
                    if total > maximo_total:
                        raise Excedido("zip_tamano_total")
                    if leido <= maximo_entrada:
                        partes.append(bloque)
                salida.append((entrada.pathname or "", b"".join(partes) if leido <= maximo_entrada else None))
    except libarchive.ArchiveError as e:
        if "encrypt" in str(e).lower() or "passphrase" in str(e).lower():
            raise Protegido("comprimido_con_clave") from e
        raise Danado("rar_danado") from e
    return salida


def listar_tar(contenido: bytes) -> Listado:
    try:
        with tarfile.open(fileobj=io.BytesIO(contenido), mode="r:") as archivo:
            return Listado([(m.name, m.size, not m.isreg()) for m in archivo.getmembers() if not m.isdir()])
    except (tarfile.TarError, OSError, ValueError, EOFError) as e:
        raise Danado("tar_danado") from e


def leer_tar(contenido: bytes, maximo_total: int, maximo_entrada: int) -> list[tuple[str, bytes | None]]:
    salida: list[tuple[str, bytes | None]] = []
    total = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(contenido), mode="r:") as archivo:
            for miembro in archivo:
                if not miembro.isreg():
                    continue
                total += miembro.size
                if total > maximo_total:
                    raise Excedido("zip_tamano_total")
                if miembro.size > maximo_entrada:
                    salida.append((miembro.name, None))
                    continue
                flujo = archivo.extractfile(miembro)
                salida.append((miembro.name, flujo.read(miembro.size) if flujo else b""))
    except (tarfile.TarError, OSError, ValueError, EOFError) as e:
        raise Danado("tar_danado") from e
    return salida


def nombre_descomprimido(nombre: str) -> str:
    """`informe.pdf.gz` → `informe.pdf`; `datos.tgz` → `datos.tar`; sin extensión de compresor, el nombre tal cual."""
    base = nombre.rsplit("/", 1)[-1]
    minusculas = base.lower()
    for sufijo, reemplazo in ((".tgz", ".tar"), (".tbz2", ".tar"), (".tbz", ".tar"), (".txz", ".tar"),
                              (".gz", ""), (".bz2", ""), (".xz", "")):
        if minusculas.endswith(sufijo) and len(base) > len(sufijo):
            return base[: len(base) - len(sufijo)] + reemplazo
    return base or "contenido"


_MAGIA_FLUJO = {MIME_GZIP: b"\x1f\x8b", MIME_BZIP2: b"BZh", MIME_XZ: b"\xfd7zXZ\x00"}


def _descompresor(mime: str):
    if mime == MIME_GZIP:
        return zlib.decompressobj(wbits=47)
    if mime == MIME_BZIP2:
        return bz2.BZ2Decompressor()
    return lzma.LZMADecompressor(format=lzma.FORMAT_XZ)


def descomprimir_flujo(contenido: bytes, mime: str, maximo: int) -> bytes:
    """Contenido de un GZ, BZ2 o XZ (también varios flujos seguidos), por bloques de 1 MB."""
    salida = bytearray()
    datos = contenido
    try:
        while datos.startswith(_MAGIA_FLUJO[mime]):
            descompresor = _descompresor(mime)
            entrada = datos
            while not descompresor.eof:
                parte = descompresor.decompress(entrada, _BLOQUE)
                entrada = descompresor.unconsumed_tail if mime == MIME_GZIP else b""
                salida += parte
                if len(salida) > maximo:
                    raise Excedido("zip_tamano_total")
                if not parte and not entrada and not descompresor.eof and (
                        mime == MIME_GZIP or descompresor.needs_input):
                    raise Danado("comprimido_danado")
            datos = descompresor.unused_data.lstrip(b"\x00")
    except (zlib.error, OSError, lzma.LZMAError, EOFError, ValueError) as e:
        raise Danado("comprimido_danado") from e
    return bytes(salida)


def listar(formato: str, contenido: bytes) -> Listado:
    """Listado de un 7z, RAR o TAR (`formato`: "7z", "rar" o "tar")."""
    return {"7z": listar_7z, "rar": listar_rar, "tar": listar_tar}[formato](contenido)


def leer(formato: str, contenido: bytes, maximo_total: int, maximo_entrada: int) -> list[tuple[str, bytes | None]]:
    """Entradas regulares de un 7z, RAR o TAR en memoria (None: entrada de más de `maximo_entrada`)."""
    if formato != "7z":
        return {"rar": leer_rar, "tar": leer_tar}[formato](contenido, maximo_total, maximo_entrada)
    listado = listar_7z(contenido)
    regulares = [n for n, tamano, enlace in listado.entradas if not enlace and tamano <= maximo_entrada]
    grandes = [(n, None) for n, tamano, enlace in listado.entradas if not enlace and tamano > maximo_entrada]
    return [*leer_7z(contenido, maximo_total, regulares), *grandes]


def interno(contenido: bytes, mime: str, nombre: str, indice: int, maximo: int) -> tuple[str, bytes] | None:
    """Nombre y contenido del archivo número `indice` de un comprimido (la numeración con que se lee)."""
    from radicacion.seguridad.archivos import MAX_BYTES_DESCOMPRIMIDOS, nombre_entrada

    try:
        if mime in MIMES_FLUJO:
            return (nombre_descomprimido(nombre), descomprimir_flujo(contenido, mime, maximo)) if indice == 1 else None
        if mime in (MIME_7Z, MIME_RAR, MIME_TAR):
            formato = {MIME_7Z: "7z", MIME_RAR: "rar", MIME_TAR: "tar"}[mime]
            entradas = leer(formato, contenido, MAX_BYTES_DESCOMPRIMIDOS, maximo)
            hallada = entradas[indice - 1] if 0 < indice <= len(entradas) else ("", None)
            return None if hallada[1] is None else (hallada[0], hallada[1])
        if mime != MIME_ZIP:
            return None
        with zipfile.ZipFile(io.BytesIO(contenido)) as z:
            infos = [i for i in z.infolist() if not i.is_dir()]
            if not 0 < indice <= len(infos) or infos[indice - 1].flag_bits & 0x1:
                return None
            datos = _leer_acotado(z, infos[indice - 1], maximo)
            return None if datos is None else (nombre_entrada(infos[indice - 1]), datos)
    except (ErrorFormato, *_ERRORES_ZIP):
        return None


def _extraer_listado(contenido: bytes, ctx: Contexto, listar, leer) -> DocumentoExtraido:
    """RAR y TAR: entradas regulares como hijos; cifradas, demasiado grandes o no regulares, con su aviso."""
    from radicacion.seguridad.archivos import MAX_BYTES_DESCOMPRIMIDOS, MAX_ENTRADAS_ZIP

    listado = listar(contenido)
    if listado.cifrado:
        raise Protegido("comprimido_con_clave")
    if len(listado.entradas) > MAX_ENTRADAS_ZIP:
        raise Excedido("zip_demasiadas_entradas")
    if sum(tamano for _, tamano, _ in listado.entradas) > MAX_BYTES_DESCOMPRIMIDOS:
        raise Excedido("zip_tamano_total")
    leidas = leer(contenido, MAX_BYTES_DESCOMPRIMIDOS, ctx.cfg.tamano_maximo_anexo_mb * 1024 * 1024)
    resultado = DocumentoExtraido()
    firmas_hijos = FirmasDeHijos(ctx)
    for indice, (nombre, datos) in enumerate(leidas, start=1):
        if datos is None:
            if ctx.inicio:
                resultado.avisos.append(Aviso("excedido", "entrada_demasiado_grande", str(indice)))
            continue
        hijo = extraer_hijo(nombre, datos, ctx)
        incorporar_hijo(resultado, hijo, str(indice), nombre, ctx)
        firmas_hijos.agregar(str(indice), nombre, datos, hijo)
    resultado.avisos += firmas_hijos.avisos()
    if ctx.inicio and any(no_regular for _, _, no_regular in listado.entradas):
        resultado.avisos.append(Aviso("entradas_no_regulares", "enlaces o dispositivos: no se leen"))
    return resultado


def extraer_rar(contenido: bytes, ctx: Contexto) -> DocumentoExtraido:
    return _extraer_listado(contenido, ctx, listar_rar, leer_rar)


def extraer_tar(contenido: bytes, ctx: Contexto) -> DocumentoExtraido:
    return _extraer_listado(contenido, ctx, listar_tar, leer_tar)


def extraer_flujo(contenido: bytes, ctx: Contexto) -> DocumentoExtraido:
    from radicacion.seguridad import detectar_mime

    mime = detectar_mime(contenido, ctx.nombre)
    interno = descomprimir_flujo(contenido, mime, ctx.cfg.tamano_maximo_anexo_mb * 1024 * 1024)
    nombre = nombre_descomprimido(ctx.nombre)
    resultado = DocumentoExtraido()
    hijo = extraer_hijo(nombre, interno, ctx)
    incorporar_hijo(resultado, hijo, "1", nombre, ctx)
    firmas_hijos = FirmasDeHijos(ctx)
    firmas_hijos.agregar("1", nombre, interno, hijo)
    resultado.avisos += firmas_hijos.avisos()
    return resultado


FORMATOS = (
    Formato("zip", frozenset({MIME_ZIP}), extraer_zip, paginado=True),
    Formato("7z", frozenset({MIME_7Z}), extraer_7z, paginado=True),
    Formato("rar", frozenset({MIME_RAR}), extraer_rar, paginado=True),
    Formato("tar", frozenset({MIME_TAR}), extraer_tar, paginado=True),
    Formato("flujo_comprimido", MIMES_FLUJO, extraer_flujo, paginado=True),
)
