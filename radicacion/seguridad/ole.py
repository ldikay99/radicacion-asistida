from __future__ import annotations

import io
import struct

MIME_OLE = "application/x-ole-storage"
MIME_MSG = "application/vnd.ms-outlook"
MIME_OFFICE_CIFRADO = "application/x-office-cifrado"
MIME_DOC = "application/msword"
MIME_XLS = "application/vnd.ms-excel"
MIME_PPT = "application/vnd.ms-powerpoint"

_ALMACENES_VBA = frozenset({"macros", "_vba_project_cur", "vba"})
_FLUJOS_OBJETO = frozenset({"\x01ole10native", "equation native", "\x01ole", "package"})
_REGISTRO_BOUNDSHEET = 0x0085
_REGISTRO_EXOLEOBJSTG = 0x1011
_MAX_REGISTROS = 2_000_000


def tipo(contenido: bytes) -> str:
    """Tipo real del contenedor OLE según sus flujos (OLE no reconocido si no se puede leer)."""
    try:
        import olefile

        with olefile.OleFileIO(io.BytesIO(contenido)) as ole:
            rutas = ole.listdir(streams=True, storages=True)
    except Exception:  # noqa: BLE001 - OLE ilegible: no reconocido (se bloquea)
        return MIME_OLE
    raiz = {r[0] for r in rutas}
    if {"EncryptionInfo", "EncryptedPackage"} <= raiz:
        return MIME_OFFICE_CIFRADO
    if "__properties_version1.0" in raiz and any(n.startswith("__substg1.0_") for n in raiz):
        return MIME_MSG
    if "WordDocument" in raiz:
        return MIME_DOC
    if raiz & {"Workbook", "Book"}:
        return MIME_XLS
    if "PowerPoint Document" in raiz:
        return MIME_PPT
    return MIME_OLE


def contenido_activo(contenido: bytes, mime: str) -> list[tuple[str, str]]:
    """(código, detalle) de cada clase de contenido activo hallada en un DOC, XLS o PPT."""
    import olefile

    hallados: list[tuple[str, str]] = []
    try:
        with olefile.OleFileIO(io.BytesIO(contenido)) as ole:
            rutas = [[parte.lower() for parte in r] for r in ole.listdir(streams=True, storages=True)]
            principal = {MIME_XLS: "Workbook" if ole.exists("Workbook") else "Book",
                         MIME_PPT: "PowerPoint Document"}.get(mime)
            datos = ole.openstream(principal).read() if principal and ole.exists(principal) else b""
    except Exception:  # noqa: BLE001 - OLE dañado: la lectura lo informa; no se marca activo sin evidencia
        return hallados
    if any(_ALMACENES_VBA & set(r) for r in rutas):
        hallados.append(("macros", "proyecto VBA"))
    if any(len(r) > 1 and (r[-1] in _FLUJOS_OBJETO or r[0] == "objectpool" or r[0].startswith("mbd"))
           for r in rutas):
        hallados.append(("ole_objeto_incrustado", "objeto OLE incrustado"))
    if mime == MIME_XLS and _hojas_de_macros_xls(datos):
        hallados.append(("macros", "hoja de macros de Excel 4.0"))
    if mime == MIME_PPT and _registro_ppt(datos, _REGISTRO_EXOLEOBJSTG):
        hallados.append(("ole_objeto_incrustado", "objeto OLE o proyecto VBA en la presentación"))
    if mime == MIME_DOC:
        hallados += _campos_word(contenido)
    return hallados


def _hojas_de_macros_xls(datos: bytes) -> bool:
    """BOUNDSHEET (BIFF8) con tipo de hoja de macros (1) o módulo VB (6)."""
    posicion, vistos = 0, 0
    while posicion + 4 <= len(datos) and vistos < _MAX_REGISTROS:
        registro, largo = struct.unpack_from("<HH", datos, posicion)
        if registro == _REGISTRO_BOUNDSHEET and largo >= 6 and posicion + 10 <= len(datos):
            if datos[posicion + 4 + 5] in (0x01, 0x06):
                return True
        posicion += 4 + largo
        vistos += 1
    return False


def _registro_ppt(datos: bytes, buscado: int) -> bool:
    """Algún registro de tipo `buscado` en el árbol de registros de PowerPoint."""
    pendientes = [(0, len(datos))]
    vistos = 0
    while pendientes and vistos < _MAX_REGISTROS:
        inicio, fin = pendientes.pop()
        posicion = inicio
        while posicion + 8 <= fin and vistos < _MAX_REGISTROS:
            version, registro, largo = struct.unpack_from("<HHI", datos, posicion)
            vistos += 1
            if registro == buscado:
                return True
            if posicion + 8 + largo > fin:
                break
            if version & 0x000F == 0x000F:
                pendientes.append((posicion + 8, posicion + 8 + largo))
            posicion += 8 + largo
    return False


def _campos_word(contenido: bytes) -> list[tuple[str, str]]:
    from radicacion.p1_recepcion.formatos.base import ErrorFormato
    from radicacion.p1_recepcion.formatos.office_antiguo import texto_y_campos_doc
    from radicacion.seguridad.ofimatica import campo_activo

    try:
        _, instrucciones = texto_y_campos_doc(contenido)
    except ErrorFormato:
        return []
    tipos = {campo_activo(i) for i in instrucciones}
    hallados = []
    if "dde" in tipos:
        hallados.append(("ole_dde", "campo DDE (ejecución de comandos)"))
    if "remoto" in tipos:
        hallados.append(("ole_campo_remoto", "campo que incluye contenido remoto o de una ruta de red"))
    return hallados
