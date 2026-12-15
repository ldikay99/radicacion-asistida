from __future__ import annotations

import hashlib
from types import SimpleNamespace

import pytest

from radicacion.adaptadores.almacen_gcs import AlmacenDocumentosGCS
from radicacion.puertos import AlmacenDocumentos


class BlobFalso:
    def __init__(self, almacen: dict, ruta: str) -> None:
        self.almacen, self.ruta = almacen, ruta

    def exists(self) -> bool:
        return self.ruta in self.almacen

    def upload_from_string(self, datos: bytes, content_type: str, if_generation_match: int) -> None:
        assert if_generation_match == 0
        self.almacen[self.ruta] = datos

    def download_as_bytes(self) -> bytes:
        return self.almacen[self.ruta]


class ClienteGCSFalso:
    def __init__(self) -> None:
        self.objetos: dict[str, bytes] = {}

    def bucket(self, _nombre: str):
        return SimpleNamespace(blob=lambda ruta: BlobFalso(self.objetos, ruta))


def test_gcs_guarda_por_identificadores_sin_sobrescribir_y_lee():
    cliente = ClienteGCSFalso()
    almacen = AlmacenDocumentosGCS("bucket", cliente)
    assert isinstance(almacen, AlmacenDocumentos)
    ruta = almacen.guardar("sol_1", "anx_0123456789abcdef", b"contenido")
    assert ruta == f"documentos/sol_1/{hashlib.sha256(b'contenido').hexdigest()}_anx_0123456789abcdef"
    assert almacen.guardar("sol_1", "anx_0123456789abcdef", b"contenido") == ruta
    assert almacen.leer(ruta) == b"contenido"
    assert ".." not in almacen.guardar("../../sol", "../../etc/passwd", b"x")


def test_gcs_lee_objetos_escritos_con_el_nombre_del_anexo():
    cliente = ClienteGCSFalso()
    anterior = f"documentos/sol_1/{'0' * 64}_informe final.pdf"
    cliente.objetos[anterior] = b"original"
    assert AlmacenDocumentosGCS("bucket", cliente).leer(anterior) == b"original"


@pytest.mark.parametrize("ruta", ["../secreto", "documentos/../x/y", "otra/sol/archivo", "documentos/sol"])
def test_gcs_rechaza_rutas_fuera_del_almacen(ruta):
    with pytest.raises(PermissionError):
        AlmacenDocumentosGCS("bucket", ClienteGCSFalso()).leer(ruta)
