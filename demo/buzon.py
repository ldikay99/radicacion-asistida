"""Bandeja conectada al buzón real: lista los mensajes de una carpeta al día y trae cada correo al procesarlo."""
from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from demo import bandeja
from radicacion.adaptadores.buzon_lectura import (
    BuzonLectura,
    BuzonNoDisponible,
    IngresoRequerido,
    MarcadorVencido,
    SesionMicrosoft,
)

log = logging.getLogger(__name__)

REVISAR_S = 10.0
ORIGEN = "buzon"


def desde_entorno(dir_trabajo: Path) -> Buzon | None:
    """El buzón de `RAD_BUZON_ORGANIZACION` y `RAD_BUZON_APLICACIONES`; None si no están configurados."""
    organizacion = os.environ.get("RAD_BUZON_ORGANIZACION", "").strip()
    aplicaciones = tuple(a.strip() for a in os.environ.get("RAD_BUZON_APLICACIONES", "").split(",") if a.strip())
    if not organizacion or not aplicaciones:
        return None
    compartido = os.environ.get("RAD_BUZON_COMPARTIDO", "").strip() or None
    sesion = SesionMicrosoft(organizacion, aplicaciones, Path.home() / ".config" / "radicacion" / "buzon.json",
                             compartido=bool(compartido))
    return Buzon(sesion, BuzonLectura(sesion, compartido), dir_trabajo / "buzon")


class Buzon:
    def __init__(self, sesion: SesionMicrosoft, lectura: BuzonLectura, carpeta: Path, *, revisar_s: float = REVISAR_S) -> None:
        self._sesion, self._lectura, self._dir, self._revisar_s = sesion, lectura, carpeta, revisar_s
        self._candado = threading.RLock()
        self._despertar = threading.Event()
        self._fin = threading.Event()
        self._por_caso: dict[str, threading.Lock] = {}
        self._detalles = ThreadPoolExecutor(4, thread_name_prefix="adjuntos")
        self._pedidos: set[str] = set()
        self.codigo: dict[str, Any] | None = None
        self.error: str | None = None
        self.carpetas: list[dict[str, Any]] = []
        self._elegida: str | None = None
        self._vuelta = self._forma = 0
        self._vaciar()

    def iniciar(self) -> None:
        threading.Thread(target=self._ciclo, name="buzon", daemon=True).start()

    def detener(self) -> None:
        self._fin.set()
        self._despertar.set()
        self._detalles.shutdown(wait=False, cancel_futures=True)

    @property
    def conectado(self) -> bool:
        return self._sesion.abierta

    def conectar(self) -> None:
        """Pide un código a Microsoft. Pedirlo otra vez mientras uno está vigente no lo cambia."""
        with self._candado:
            if self.conectado or self.codigo and self.codigo["vence_en"] > time.time():
                return
            self._vuelta += 1
            self._pedir_codigo(self._forma, self._vuelta)

    def _pedir_codigo(self, aplicacion: int, vuelta: int) -> None:
        self.error = None
        try:
            c = self._sesion.pedir_codigo(aplicacion)
        except BuzonNoDisponible as error:
            self.codigo, self.error = None, str(error)
            return
        self.codigo = {"codigo": c.codigo, "direccion": c.direccion, "vence_en": c.vence_en}
        threading.Thread(target=self._esperar_ingreso, args=(vuelta,), name="ingreso", daemon=True).start()

    def _esperar_ingreso(self, vuelta: int) -> None:
        try:
            entro = self._sesion.esperar_ingreso(lambda: not self._fin.is_set() and vuelta == self._vuelta)
            if entro:
                self.codigo = None
                self._despertar.set()
        except BuzonNoDisponible as error:
            with self._candado:
                if vuelta == self._vuelta:
                    self.codigo, self.error = None, str(error)

    def otra_forma(self) -> None:
        """Pide el código con la siguiente aplicación configurada."""
        with self._candado:
            self._vuelta += 1
            self._forma = (self._forma + 1) % self._sesion.formas
            self._pedir_codigo(self._forma, self._vuelta)

    def desconectar(self) -> None:
        with self._candado:
            self._vuelta += 1
            self._sesion.cerrar()
            self.codigo = self.error = None
            self.carpetas, self._elegida = [], None
            self._vaciar()

    def elegir(self, carpeta: str) -> None:
        with self._candado:
            if carpeta not in {c["id"] for c in self.carpetas}:
                raise KeyError(carpeta)
            if carpeta != self._elegida:
                self._elegida = carpeta
                self._vaciar()
        self._despertar.set()

    def _vaciar(self) -> None:
        self.mensajes: dict[str, dict[str, Any]] = {}
        self._marcador: str | None = None
        self.completa = False

    def _ciclo(self) -> None:
        while not self._fin.is_set():
            self._despertar.clear()
            if self.conectado:
                try:
                    self._poner_al_dia()
                    self.error = None
                except MarcadorVencido:
                    with self._candado:
                        self._marcador, self.completa = None, False
                    continue
                except IngresoRequerido as error:
                    with self._candado:
                        self.error = str(error)
                        self._vaciar()
                except BuzonNoDisponible as error:
                    self.error = str(error)
                except Exception as error:
                    log.error("buzón sin actualizar error=%s", type(error).__name__)
                    self.error = "No se pudo actualizar la bandeja. Se intenta de nuevo en unos segundos."
            self._despertar.wait(self._revisar_s)

    def _poner_al_dia(self) -> None:
        if not self.carpetas:
            self.carpetas = self._lectura.carpetas()
            if self._elegida is None:
                self._elegida = self._lectura.entrada()
        carpeta, desde = self._elegida, self._marcador
        vistos: set[str] = set()
        cambio = False
        for lote, marcador in self._lectura.cambios(carpeta, desde):
            with self._candado:
                if carpeta != self._elegida:
                    return
                for m in lote:
                    caso = _identificador(m["id"])
                    if "@removed" in m:
                        self.mensajes.pop(caso, None)
                    else:
                        vistos.add(caso)
                        self.mensajes[caso] = {**self.mensajes.get(caso, {}), **_resumen(m)}
                if marcador:
                    if desde is None:
                        for caso in set(self.mensajes) - vistos:
                            del self.mensajes[caso]
                    self._marcador, self.completa = marcador, True
            if self._fin.is_set():
                return
            cambio = cambio or bool(lote)
        if cambio and desde is not None:
            self.carpetas = self._lectura.carpetas()

    def estado(self) -> dict[str, Any]:
        return {"conectado": self.conectado, "ingreso": self.codigo, "error": self.error, "carpetas": self.carpetas,
                "carpeta": self._elegida, "completa": self.completa, "formas": self._sesion.formas}

    def lista(self) -> list[dict[str, Any]]:
        """Los más recientes primero."""
        with self._candado:
            return sorted(({"id": k, **m} for k, m in self.mensajes.items()), key=lambda m: m["fecha"] or "", reverse=True)

    def detallar(self, casos: list[str]) -> None:
        """Busca los nombres de los adjuntos de los mensajes que se están viendo."""
        with self._candado:
            faltan = [c for c in casos if c not in self._pedidos and self.mensajes.get(c, {}).get("con_adjuntos")
                      and "adjuntos" not in self.mensajes[c]]
            self._pedidos.update(faltan)
        for caso in faltan:
            self._detalles.submit(self._detalle, caso)

    def _detalle(self, caso: str) -> None:
        try:
            adjuntos = self._lectura.adjuntos(self.mensajes[caso]["graph"])
            with self._candado:
                if caso in self.mensajes:
                    self.mensajes[caso]["adjuntos"] = [
                        {"nombre": a.get("name") or "adjunto", "tipo": a.get("contentType") or "",
                         "tamano_kb": max(1, round((a.get("size") or 0) / 1024))} for a in adjuntos if not a.get("isInline")]
        except (BuzonNoDisponible, KeyError):
            pass
        finally:
            with self._candado:
                self._pedidos.discard(caso)

    def traer(self, caso: str, guardado: Callable[[str], bool]) -> bandeja.CasoBandeja | None:
        """Descarga el correo original una sola vez. None si ya estaba o si no es de esta bandeja."""
        with self._candado:
            mensaje = self.mensajes.get(caso)
            candado = self._por_caso.setdefault(caso, threading.Lock())
        with candado:
            if mensaje is None or guardado(caso):
                return None
            carpeta = self._dir / caso
            carpeta.mkdir(parents=True, exist_ok=True)
            temporal = carpeta / ".parcial"
            temporal.write_bytes(self._lectura.mensaje(mensaje["graph"]))
            temporal.replace(carpeta / bandeja.MENSAJE)
            return bandeja.uno(carpeta, caso, ORIGEN)

    def guardados(self) -> list[bandeja.CasoBandeja]:
        return list(bandeja.externa(self._dir, ORIGEN).values()) if self._dir.is_dir() else []


def _identificador(mensaje_id: str) -> str:
    return "correo-" + hashlib.sha256(mensaje_id.encode()).hexdigest()[:24]


def _resumen(m: dict[str, Any]) -> dict[str, Any]:
    datos: dict[str, Any] = {"graph": m["id"]}
    if "from" in m:
        de = (m["from"] or {}).get("emailAddress") or {}
        datos["de"] = {"nombre": de.get("name") or de.get("address") or "", "correo": de.get("address") or ""}
    for clave, campo in (("asunto", "subject"), ("fecha", "receivedDateTime"), ("extracto", "bodyPreview"),
                         ("con_adjuntos", "hasAttachments")):
        if campo in m:
            datos[clave] = m[campo]
    if "extracto" in datos:
        datos["extracto"] = bandeja.correo.extracto(datos["extracto"] or "")
    return {"de": {"nombre": "", "correo": ""}, "asunto": "", "fecha": None, "extracto": "", "con_adjuntos": False,
            **datos} if "receivedDateTime" in m else datos
