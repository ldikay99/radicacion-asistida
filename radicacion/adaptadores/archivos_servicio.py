"""Contenido de las solicitudes y resultados del servicio: en disco o en Cloud Storage."""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import BinaryIO
from uuid import uuid4


class ArchivosDisco:
    def __init__(self, carpeta: Path) -> None:
        self._dir = carpeta
        carpeta.mkdir(parents=True, exist_ok=True)

    def guardar(self, ruta: str, origen: BinaryIO) -> None:
        destino = self._dir / ruta
        destino.parent.mkdir(parents=True, exist_ok=True)
        temporal = destino.with_name(f".{uuid4().hex}")
        try:
            with temporal.open("wb") as f:
                shutil.copyfileobj(origen, f, 1 << 20)
            temporal.replace(destino)
        finally:
            temporal.unlink(missing_ok=True)

    def existe(self, ruta: str) -> bool:
        return (self._dir / ruta).is_file()

    def abrir(self, ruta: str) -> BinaryIO | None:
        try:
            return (self._dir / ruta).open("rb")
        except FileNotFoundError:
            return None

    def borrar(self, prefijo: str) -> None:
        carpeta, _, inicio = prefijo.rpartition("/")
        if not inicio:
            shutil.rmtree(self._dir / carpeta, ignore_errors=True)
            return
        for archivo in (self._dir / carpeta).glob(f"{inicio}*"):
            archivo.unlink(missing_ok=True)


class ArchivosGCS:
    def __init__(self, bucket: str, cliente=None) -> None:
        if cliente is None:
            from google.cloud import storage
            cliente = storage.Client()
        self._bucket = cliente.bucket(bucket)

    def guardar(self, ruta: str, origen: BinaryIO) -> None:
        self._bucket.blob(ruta).upload_from_file(origen, content_type="application/octet-stream")

    def existe(self, ruta: str) -> bool:
        return self._bucket.blob(ruta).exists()

    def abrir(self, ruta: str) -> BinaryIO | None:
        blob = self._bucket.get_blob(ruta)
        return blob.open("rb") if blob is not None else None

    def borrar(self, prefijo: str) -> None:
        for blob in self._bucket.list_blobs(prefix=prefijo):
            blob.delete()
