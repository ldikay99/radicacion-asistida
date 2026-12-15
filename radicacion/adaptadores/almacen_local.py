from __future__ import annotations

import hashlib
import os
import re
import tempfile
from pathlib import Path, PurePosixPath

MAX_NOMBRE = 120
_RESERVADOS_WINDOWS = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
_NO_PERMITIDOS = re.compile(r"[^\w.\- ]", re.UNICODE)


def sanear_nombre(nombre: str, maximo: int = MAX_NOMBRE) -> str:
    """Nombre seguro: sin rutas, sin '..', sin caracteres de control y con máximo `maximo` caracteres."""
    base = re.split(r"[\\/]", nombre or "")[-1]
    base = _NO_PERMITIDOS.sub("_", base).replace("..", "_").strip(" .")
    if not any(c.isalnum() for c in base):
        base = "anexo"
    elif base.split(".")[0].upper() in _RESERVADOS_WINDOWS:
        base = f"_{base}"
    if len(base) > maximo:
        raiz, punto, ext = base.rpartition(".")
        ext = ext[:10] if punto and raiz else ""
        base = (base if not ext else raiz)[: maximo - len(ext) - (1 if ext else 0)] + (f".{ext}" if ext else "")
    return base


def ruta_objeto(solicitud_id: str, anexo_id: str, contenido: bytes) -> str:
    """`documentos/<solicitud>/<sha256>_<anexo>`, con los identificadores saneados."""
    huella = hashlib.sha256(contenido).hexdigest()
    return str(PurePosixPath("documentos", sanear_nombre(solicitud_id, 80), sanear_nombre(f"{huella}_{anexo_id}")))


class AlmacenDocumentosLocal:

    def __init__(self, dir_base: Path | str) -> None:
        self.dir_base = Path(dir_base).resolve()
        self.dir_base.mkdir(parents=True, exist_ok=True)

    def guardar(self, solicitud_id: str, anexo_id: str, contenido: bytes) -> str:
        relativa = ruta_objeto(solicitud_id, anexo_id, contenido)
        destino = self._dentro(relativa)
        if not destino.exists():
            destino.parent.mkdir(parents=True, exist_ok=True)
            self._escribir_atomico(destino, contenido)
        return relativa

    def leer(self, ruta: str) -> bytes:
        return self._dentro(ruta).read_bytes()

    def _dentro(self, ruta: str) -> Path:
        """Resuelve la ruta y garantiza que quede dentro de `dir_base` (previene path traversal)."""
        if "\\" in ruta or ":" in ruta:
            raise PermissionError("ruta fuera del almacén")
        candidata = Path(ruta)
        destino = (candidata if candidata.is_absolute() else self.dir_base / candidata).resolve()
        if not destino.is_relative_to(self.dir_base) or destino == self.dir_base:
            raise PermissionError("ruta fuera del almacén")
        return destino

    @staticmethod
    def _escribir_atomico(destino: Path, contenido: bytes) -> None:
        fd, temporal = tempfile.mkstemp(dir=destino.parent, prefix=".tmp_")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(contenido)
            os.replace(temporal, destino)
        except BaseException:
            Path(temporal).unlink(missing_ok=True)
            raise
