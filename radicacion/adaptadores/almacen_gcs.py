"""Documentos originales en Cloud Storage."""
from __future__ import annotations

from pathlib import PurePosixPath

from radicacion.adaptadores.almacen_local import ruta_objeto

PREFIJO = "documentos"


class AlmacenDocumentosGCS:
    """Implementa `AlmacenDocumentos`. El bucket debe tener cifrado, versionado y retención definidos por el cliente."""

    def __init__(self, bucket: str, cliente=None) -> None:
        if cliente is None:
            from google.cloud import storage
            cliente = storage.Client()
        self._bucket = cliente.bucket(bucket)

    def guardar(self, solicitud_id: str, anexo_id: str, contenido: bytes) -> str:
        ruta = ruta_objeto(solicitud_id, anexo_id, contenido)
        blob = self._bucket.blob(ruta)
        if not blob.exists():
            blob.upload_from_string(contenido, content_type="application/octet-stream", if_generation_match=0)
        return ruta

    def leer(self, ruta: str) -> bytes:
        partes = PurePosixPath(ruta).parts
        if len(partes) != 3 or partes[0] != PREFIJO or ".." in partes:
            raise PermissionError("ruta fuera del almacén")
        return self._bucket.blob(ruta).download_as_bytes()
