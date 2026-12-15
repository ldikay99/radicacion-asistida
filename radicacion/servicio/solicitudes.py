"""Solicitudes recibidas por el servicio: su contenido, su huella y de quién son."""
from __future__ import annotations

import hashlib
import io
import json
import re
import tarfile
import tempfile
import time
import unicodedata
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, BinaryIO

from radicacion.servicio.trabajos import Archivos, RegistroSolicitudes, SolicitudRecibida

LARGO_NOMBRE = 150


class SolicitudInvalida(ValueError):
    """Lo recibido no se puede procesar; el mensaje se le muestra a quien la envió."""


def nombre_de_archivo(nombre: str | None) -> str:
    """El nombre recibido sin carpetas ni caracteres de control; conserva la extensión al acortarlo."""
    base = re.split(r"[/\\]", unicodedata.normalize("NFC", nombre or ""))[-1]
    base = "".join(c for c in base if unicodedata.category(c)[0] != "C" and c not in '<>:"|?*').strip(" .") or "anexo"
    if len(base.encode()) <= LARGO_NOMBRE:
        return base
    raiz, punto, extension = base.rpartition(".")
    extension = f".{extension}" if punto and len(extension) <= 10 else ""
    raiz = raiz if extension else base
    return raiz.encode()[:LARGO_NOMBRE - len(extension.encode())].decode(errors="ignore") + extension


class _ConHuella:
    """Lector que agrega a la huella lo que pasa por él."""

    def __init__(self, origen: BinaryIO, huella) -> None:
        self._origen, self._huella = origen, huella

    def read(self, n: int = -1) -> bytes:
        datos = self._origen.read(n)
        self._huella.update(datos)
        return datos


class Solicitudes:
    def __init__(self, registro: RegistroSolicitudes, archivos: Archivos) -> None:
        self._registro = registro
        self._archivos = archivos

    def guardar(self, cliente: str, *, mensaje: BinaryIO | None, datos: dict[str, Any] | None,
                anexos: Sequence[tuple[str | None, BinaryIO]], id_externo: str | None,
                destino: str | None) -> SolicitudRecibida:
        """Guarda el contenido una sola vez por huella. El mismo `id_externo` del mismo cliente es la misma solicitud."""
        contenido = self._contenido(mensaje, datos, anexos)
        with tempfile.TemporaryFile() as paquete:
            huella = _empacar(paquete, contenido)
            identidad = hashlib.sha256(f"{cliente}\0{id_externo or huella}".encode()).hexdigest()
            recibida = SolicitudRecibida(f"sol_{identidad[:24]}", cliente, huella, destino, time.time())
            if not self._archivos.existe(_ruta(recibida)):
                paquete.seek(0)
                self._archivos.guardar(_ruta(recibida), paquete)
        self._registro.registrar(recibida)
        return recibida

    @staticmethod
    def _contenido(mensaje: BinaryIO | None, datos: dict[str, Any] | None,
                   anexos: Sequence[tuple[str | None, BinaryIO]]) -> list[tuple[str, BinaryIO]]:
        if (mensaje is None) == (datos is None):
            raise SolicitudInvalida("envíe el correo completo en 'mensaje' o los datos de la solicitud en 'datos'")
        if mensaje is not None:
            if anexos:
                raise SolicitudInvalida("los anexos de un correo van dentro de 'mensaje'")
            return [("mensaje.eml", mensaje)]
        archivos = [(f"anexos/{k:03d}/{nombre_de_archivo(nombre)}", contenido)
                    for k, (nombre, contenido) in enumerate(anexos, start=1)]
        cuerpo = json.dumps({**datos, "anexos": [nombre for nombre, _ in archivos]}, ensure_ascii=False, sort_keys=True)
        return [("solicitud.json", io.BytesIO(cuerpo.encode("utf-8"))), *archivos]

    def sacar(self, solicitud: SolicitudRecibida, carpeta: Path) -> bool:
        """Deja el contenido en `carpeta`; False si ya no está."""
        paquete = self._archivos.abrir(_ruta(solicitud))
        if paquete is None:
            return False
        with paquete, tarfile.open(fileobj=paquete, mode="r|") as tar:
            tar.extractall(carpeta, filter="data")
        return True

    def obtener(self, solicitud_id: str) -> SolicitudRecibida | None:
        return self._registro.obtener(solicitud_id)

    def purgar(self, antes_de: float, en_uso: Callable[[str], bool]) -> None:
        """Borra las recibidas antes de ese momento que no estén en uso."""
        for solicitud_id in self._registro.anteriores(antes_de):
            if not en_uso(solicitud_id):
                self._archivos.borrar(f"entradas/{solicitud_id}/")
                self._registro.borrar(solicitud_id)


def _ruta(solicitud: SolicitudRecibida) -> str:
    return f"entradas/{solicitud.id}/{solicitud.huella}.tar"


def _empacar(paquete: BinaryIO, contenido: list[tuple[str, BinaryIO]]) -> str:
    huella = hashlib.sha256()
    with tarfile.open(fileobj=paquete, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for nombre, origen in contenido:
            info = tarfile.TarInfo(nombre)
            info.size = origen.seek(0, io.SEEK_END)
            origen.seek(0)
            huella.update(f"{len(nombre)}:{nombre}:{info.size}:".encode())
            tar.addfile(info, _ConHuella(origen, huella))
    return huella.hexdigest()
