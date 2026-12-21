"""Historial de decisiones: solo agregar, con hash encadenado para detectar cualquier alteración."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from radicacion.dominio.modelos import EventoAuditoria
from radicacion.seguridad.pii import enmascarar, enmascarar_dict

HASH_INICIAL = "0" * 64
_COLA_BYTES = 1024 * 1024
_CLAVES_RESULTADO = ("desenlace", "motivo", "decision", "estado", "tipo_gestion")
log_eventos = logging.getLogger("radicacion.eventos")


def registrar_en_log(evento: EventoAuditoria) -> None:
    resultado = next((v for k in _CLAVES_RESULTADO if isinstance(v := evento.detalle.get(k), str) and v), evento.accion)
    log_eventos.info("evento %s.%s", evento.etapa, evento.accion,
                     extra={"solicitud_id": evento.solicitud_id, "evento": f"{evento.etapa}.{evento.accion}",
                            "resultado": resultado,
                            "actor": evento.actor if evento.actor in ("sistema", "ia") else "persona"})


def registrar_evento(auditoria, evento: EventoAuditoria) -> None:
    auditoria.registrar(evento)
    registrar_en_log(evento)


@contextmanager
def _exclusivo(archivo) -> Iterator[None]:
    try:
        import fcntl
    except ImportError:
        yield
        return
    fcntl.flock(archivo.fileno(), fcntl.LOCK_EX)
    try:
        yield
    finally:
        fcntl.flock(archivo.fileno(), fcntl.LOCK_UN)


def _canonico(datos: Any) -> str:
    return json.dumps(datos, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def calcular_hash(hash_anterior: str, secuencia: int, evento: dict[str, Any]) -> str:
    return hashlib.sha256(f"{hash_anterior}|{secuencia}|{_canonico(evento)}".encode("utf-8")).hexdigest()


def preparar_evento(evento: EventoAuditoria) -> dict[str, Any]:
    """Evento serializable con detalle y acción enmascarados (el actor se conserva: es responsabilidad)."""
    datos = evento.model_dump(mode="json")
    datos["detalle"] = enmascarar_dict(datos.get("detalle", {}))
    datos["accion"] = enmascarar(datos.get("accion", ""))
    return datos


def _nuevo_registro(secuencia: int, hash_anterior: str, evento: dict[str, Any]) -> dict[str, Any]:
    return {"seq": secuencia, "evento": evento, "hash_anterior": hash_anterior,
            "hash": calcular_hash(hash_anterior, secuencia, evento)}


def verificar_cadena(registros: list[dict[str, Any]], ancla: str | None = None) -> bool:
    """True si la cadena está intacta y, si se da un ancla (hash publicado antes), esta sigue en la cadena."""
    anterior = HASH_INICIAL
    vistos: set[str] = set()
    for posicion, registro in enumerate(registros):
        try:
            esperado = calcular_hash(anterior, posicion, registro["evento"])
            if registro["seq"] != posicion or registro["hash_anterior"] != anterior or registro["hash"] != esperado:
                return False
        except (KeyError, TypeError):
            return False
        anterior = registro["hash"]
        vistos.add(anterior)
    return ancla is None or ancla == HASH_INICIAL or ancla in vistos


class AuditoriaJSONL:
    def __init__(self, ruta: str | Path) -> None:
        self.ruta = Path(ruta)
        self.ruta.parent.mkdir(parents=True, exist_ok=True)
        self._candado = threading.Lock()
        self._ancla_sesion: str | None = None

    def _estado_actual(self) -> tuple[int, str]:
        """Secuencia siguiente y último hash, leídos del final del archivo (otra instancia pudo escribir)."""
        if not self.ruta.exists() or self.ruta.stat().st_size == 0:
            return 0, HASH_INICIAL
        with self.ruta.open("rb") as f:
            f.seek(max(0, self.ruta.stat().st_size - _COLA_BYTES))
            lineas = [x for x in f.read().splitlines() if x.strip()]
        try:
            ultimo = json.loads(lineas[-1])
            return int(ultimo["seq"]) + 1, str(ultimo["hash"])
        except (IndexError, KeyError, ValueError, TypeError):
            raise RuntimeError("auditoría corrupta: no se puede encadenar un nuevo evento") from None

    def _leer(self) -> list[dict[str, Any]]:
        if not self.ruta.exists():
            return []
        registros: list[dict[str, Any]] = []
        with self.ruta.open("r", encoding="utf-8") as f:
            for linea in f:
                if linea.strip():
                    try:
                        registros.append(json.loads(linea))
                    except json.JSONDecodeError:
                        registros.append({"corrupto": linea[:80]})
        return registros

    def registrar(self, evento: EventoAuditoria) -> None:
        with self._candado, self.ruta.open("a", encoding="utf-8") as f, _exclusivo(f):
            secuencia, anterior = self._estado_actual()
            registro = _nuevo_registro(secuencia, anterior, preparar_evento(evento))
            f.write(_canonico(registro) + "\n")
            f.flush()
            os.fsync(f.fileno())
            self._ancla_sesion = registro["hash"]

    def eventos(self, solicitud_id: str) -> list[EventoAuditoria]:
        with self._candado:
            registros = self._leer()
        return [EventoAuditoria.model_validate(r["evento"]) for r in registros
                if isinstance(r.get("evento"), dict) and r["evento"].get("solicitud_id") == solicitud_id]

    @property
    def ultimo_hash(self) -> str:
        """Ancla para publicar fuera del archivo (detecta truncamiento del final)."""
        with self._candado:
            return self._estado_actual()[1]

    def verificar_integridad(self, ancla: str | None = None) -> bool:
        """Recorre todo el archivo. Sin ancla explícita usa la última escrita por esta instancia."""
        with self._candado:
            return verificar_cadena(self._leer(), ancla or self._ancla_sesion)


class AuditoriaMemoria:
    def __init__(self) -> None:
        self._candado = threading.Lock()
        self.registros: list[dict[str, Any]] = []

    def registrar(self, evento: EventoAuditoria) -> None:
        with self._candado:
            anterior = self.registros[-1]["hash"] if self.registros else HASH_INICIAL
            self.registros.append(_nuevo_registro(len(self.registros), anterior, preparar_evento(evento)))

    def eventos(self, solicitud_id: str) -> list[EventoAuditoria]:
        with self._candado:
            return [EventoAuditoria.model_validate(r["evento"]) for r in self.registros
                    if r["evento"].get("solicitud_id") == solicitud_id]

    @property
    def ultimo_hash(self) -> str:
        return self.registros[-1]["hash"] if self.registros else HASH_INICIAL

    def verificar_integridad(self, ancla: str | None = None) -> bool:
        with self._candado:
            return verificar_cadena(self.registros, ancla)
