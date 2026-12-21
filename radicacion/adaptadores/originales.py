from __future__ import annotations

import hashlib
import os
import re
import shutil
import tempfile
import threading
import weakref
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from contextvars import ContextVar
from pathlib import Path

from radicacion.dominio.modelos import Anexo, ProcedenciaAnexo, Solicitud
from radicacion.p1_recepcion.registro import texto_propio
from radicacion.puertos import ORIGINAL_DISTINTO, OriginalNoDisponible, RelecturaMensajes
from radicacion.transversal.memoria import MemoriaEfimera

_SEGURO = re.compile(r"[^A-Za-z0-9_.-]")
MEMORIA_MB = 512
MEMORIA_S = 300.0
_APERTURA: ContextVar[Callable[[], AbstractContextManager[None]] | None] = ContextVar("apertura", default=None)


@contextmanager
def aperturas_de(abrir: Callable[[], AbstractContextManager[None]]) -> Iterator[None]:
    marca = _APERTURA.set(abrir)
    try:
        yield
    finally:
        _APERTURA.reset(marca)


def parte_del_mensaje(solicitud: Solicitud, contenidos: dict[str, bytes], posicion: int | None) -> bytes | None:
    if posicion is None:
        propio = texto_propio(solicitud.cuerpo)
        return propio.encode("utf-8") if propio else None
    if not 0 <= posicion < len(solicitud.anexos):
        return None
    return contenidos.get(solicitud.anexos[posicion].id)


class OriginalesEfimeros:

    def __init__(self, canales: Sequence[tuple[str, RelecturaMensajes]] = (), dir_temporal: Path | str | None = None,
                 memoria: MemoriaEfimera | None = None) -> None:
        self._canales = tuple(canales)
        self.memoria = memoria if memoria is not None else MemoriaEfimera(MEMORIA_MB * 1024 * 1024, MEMORIA_S)
        if dir_temporal is not None:
            Path(dir_temporal).mkdir(parents=True, exist_ok=True)
        self._raiz = Path(tempfile.mkdtemp(prefix="originales-", dir=dir_temporal))
        weakref.finalize(self, shutil.rmtree, self._raiz, True)
        self._usos: dict[str, int] = {}
        self._candado = threading.Lock()

    def retener(self, solicitud_id: str, contenidos: Iterable[bytes]) -> None:
        carpeta = self._carpeta(solicitud_id)
        carpeta.mkdir(parents=True, exist_ok=True)
        for contenido in contenidos:
            _escribir(carpeta / hashlib.sha256(contenido).hexdigest(), contenido)

    def obtener(self, solicitud_id: str, anexo: Anexo) -> bytes:
        if not anexo.sha256:
            raise OriginalNoDisponible(anexo.id)
        carpeta = self._carpeta(solicitud_id)
        try:
            retenido = (carpeta / anexo.sha256).read_bytes()
        except OSError:
            retenido = None
        if retenido is not None and hashlib.sha256(retenido).hexdigest() == anexo.sha256:
            return retenido
        contenido = self._del_canal(solicitud_id, anexo)
        if hashlib.sha256(contenido).hexdigest() != anexo.sha256:
            raise OriginalNoDisponible(anexo.id, ORIGINAL_DISTINTO)
        return contenido

    @contextmanager
    def en_uso(self, solicitud_id: str) -> Iterator[None]:
        with self._candado:
            self._usos[solicitud_id] = self._usos.get(solicitud_id, 0) + 1
        self._carpeta(solicitud_id).mkdir(parents=True, exist_ok=True)
        try:
            yield
        finally:
            with self._candado:
                self._usos[solicitud_id] -= 1
                if not self._usos[solicitud_id]:
                    del self._usos[solicitud_id]
            self.descartar(solicitud_id)

    def descartar(self, solicitud_id: str) -> None:
        with self._candado:
            if solicitud_id in self._usos:
                return
            shutil.rmtree(self._carpeta(solicitud_id), ignore_errors=True)

    def _del_canal(self, solicitud_id: str, anexo: Anexo) -> bytes:
        procedencia: ProcedenciaAnexo | None = anexo.procedencia
        canal = next((c for prefijo, c in self._canales
                      if procedencia and procedencia.id_externo.startswith(prefijo)), None)
        if canal is None or procedencia is None:
            raise OriginalNoDisponible(anexo.id)
        llave, bajado = ("mensaje", procedencia.id_externo), []

        def bajar() -> dict[int | None, tuple[str, bytes]] | None:
            bajado.append(True)
            return _partes(canal, procedencia.id_externo)
        partes = self.memoria.tomar(llave, bajar)
        parte = partes.get(procedencia.posicion) if partes is not None else None
        if not bajado and (parte is None or parte[0] != anexo.sha256):
            # Lo que no coincide se confirma contra el buzón: la memoria nunca decide un rechazo.
            self.memoria.olvidar(llave)
            partes = self.memoria.tomar(llave, bajar)
            parte = partes.get(procedencia.posicion) if partes is not None else None
        if partes is None:
            raise OriginalNoDisponible(anexo.id)
        with self._candado:
            en_uso = solicitud_id in self._usos
        if en_uso:
            self.retener(solicitud_id, [c for _, c in partes.values()])
        if parte is None:
            raise OriginalNoDisponible(anexo.id, ORIGINAL_DISTINTO)
        return parte[1]

    def _carpeta(self, solicitud_id: str) -> Path:
        return self._raiz / (_SEGURO.sub("_", solicitud_id)[:120] or "_")


def _partes(canal: RelecturaMensajes, id_externo: str) -> dict[int | None, tuple[str, bytes]] | None:
    abrir = _APERTURA.get()
    with abrir() if abrir is not None else nullcontext():
        mensaje = canal.releer_mensaje(id_externo)
    if mensaje is None:
        return None
    solicitud, contenidos = mensaje
    partes = {i: parte_del_mensaje(solicitud, contenidos, i) for i in range(len(solicitud.anexos))}
    partes[None] = parte_del_mensaje(solicitud, {}, None)
    return {i: (hashlib.sha256(c).hexdigest(), c) for i, c in partes.items() if c is not None}


def _escribir(destino: Path, contenido: bytes) -> None:
    if destino.exists():
        return
    fd, temporal = tempfile.mkstemp(dir=destino.parent, prefix=".tmp_")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(contenido)
        os.replace(temporal, destino)
    except BaseException:
        Path(temporal).unlink(missing_ok=True)
        raise
