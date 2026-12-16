"""Buzones conectados: cada uno se mantiene al día por su cuenta y la bandeja muestra el que la persona elige."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

from demo import bandeja
from demo.llaves import MOVER, Llaves
from radicacion.adaptadores.buzon_lectura import (
    BuzonLectura,
    BuzonNoDisponible,
    IngresoRequerido,
    MarcadorVencido,
    Sesion,
    SesionAplicacion,
    SesionMicrosoft,
)
from radicacion.adaptadores.buzon_movimiento import BuzonMovimiento
from radicacion.texto import reparar_codificacion

log = logging.getLogger(__name__)

REVISAR_S = 10.0
ORIGEN = "buzon"
PRINCIPAL = "principal"
PROCEDENCIA = "procedencia.json"
_ID = re.compile(r"^[0-9a-f]{12}$")


def desde_entorno(dir_trabajo: Path, llaves: Llaves) -> Buzones | None:
    """Los buzones configurados en `RAD_BUZON_*`; None si no hay organización."""
    def valor(nombre: str) -> str:
        return os.environ.get(f"RAD_BUZON_{nombre}", "").strip()

    if not valor("ORGANIZACION"):
        return None
    buzones = Buzones(valor("ORGANIZACION"), tuple(a.strip() for a in valor("APLICACIONES").split(",") if a.strip()),
                      Path.home() / ".config" / "radicacion" / "buzones", dir_trabajo / "buzon", llaves)
    clave = Path(valor("CLAVE_ARCHIVO")).expanduser() if valor("CLAVE_ARCHIVO") else None
    if valor("PRINCIPAL") and clave and clave.is_file():
        buzones.con_clave(valor("PRINCIPAL"), valor("APLICACION_CLAVE"), clave.read_text(encoding="utf-8").strip())
    return buzones


class Buzon:
    """Un buzón: sus carpetas, la que se está viendo y sus mensajes, al día por cambios."""

    def __init__(self, buzon_id: str, cuenta: str, sesion: Sesion, dir_casos: Path, *, direccion: str | None = None,
                 http: httpx.Client | None = None, pausado: bool = False, revisar_s: float = REVISAR_S) -> None:
        self.id, self.cuenta, self.sesion = buzon_id, cuenta, sesion
        self._direccion, self._http = direccion, http
        self._lectura = BuzonLectura(sesion, direccion, http=http)
        self._dir, self._revisar_s = dir_casos, revisar_s
        self._candado = threading.RLock()
        self._despertar = threading.Event()
        self._fin = threading.Event()
        self._por_caso: dict[str, threading.Lock] = {}
        self._detalles = ThreadPoolExecutor(4, thread_name_prefix="adjuntos")
        self._pedidos: set[str] = set()
        self._llegados: dict[str, dict[str, Any]] = {}
        self._entrada: str | None = None
        self.pausado = pausado
        self.error: str | None = None
        self.carpetas: list[dict[str, Any]] = []
        self._elegida: str | None = None
        self._vaciar()

    def iniciar(self) -> None:
        threading.Thread(target=self._ciclo, name=f"buzon-{self.id}", daemon=True).start()

    def detener(self) -> None:
        self._fin.set()
        self._despertar.set()
        self._detalles.shutdown(wait=False, cancel_futures=True)

    @property
    def conectado(self) -> bool:
        return self.sesion.abierta and not self.pausado

    @property
    def con_clave(self) -> bool:
        return isinstance(self.sesion, SesionAplicacion)

    def entrar(self, sesion: Sesion | None = None) -> None:
        """Reanuda el buzón, con un permiso nuevo si se entrega."""
        with self._candado:
            if sesion is not None:
                self.sesion, self._lectura = sesion, BuzonLectura(sesion, self._direccion, http=self._http)
            self.pausado, self.error = False, None
        self._despertar.set()

    def desconectar(self) -> None:
        with self._candado:
            self.pausado, self.error = True, None
            if isinstance(self.sesion, SesionMicrosoft):
                self.sesion.cerrar()
            self.carpetas, self._elegida, self._entrada = [], None, None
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
        return {"id": self.id, "cuenta": self.cuenta, "conectado": self.conectado, "con_clave": self.con_clave,
                "error": self.error, "carpetas": self.carpetas, "carpeta": self._elegida, "completa": self.completa}

    def lista(self) -> list[dict[str, Any]]:
        """Los más recientes primero."""
        with self._candado:
            return sorted(({"id": k, **m} for k, m in self.mensajes.items()), key=lambda m: m["fecha"] or "", reverse=True)

    def llegados(self, desde: datetime) -> list[str]:
        """Lo que ha llegado a la bandeja de entrada desde ese momento, sin importar qué carpeta se esté viendo."""
        if self._entrada is None:
            self._entrada = self._lectura.entrada()
        nuevos = {_identificador(m["id"]): _resumen(m) for m in self._lectura.recibidos(self._entrada, desde)}
        with self._candado:
            self._llegados = nuevos
        return list(nuevos)

    def mensaje(self, caso: str) -> dict[str, Any] | None:
        return self.mensajes.get(caso) or self._llegados.get(caso)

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
                        {"nombre": reparar_codificacion(a.get("name") or "adjunto"), "tipo": a.get("contentType") or "",
                         "tamano_kb": max(1, round((a.get("size") or 0) / 1024))} for a in adjuntos if not a.get("isInline")]
        except (BuzonNoDisponible, KeyError):
            pass
        finally:
            with self._candado:
                self._pedidos.discard(caso)

    def traer(self, caso: str, guardado: Callable[[str], bool], guardar: Callable[[bandeja.CasoBandeja], None]) -> None:
        """Descarga y guarda el correo original una sola vez. No hace nada si ya estaba o si no es de esta bandeja."""
        with self._candado:
            mensaje = self.mensaje(caso)
            candado = self._por_caso.setdefault(caso, threading.Lock())
        with candado:
            if mensaje is None or guardado(caso):
                return
            carpeta = self._dir / caso
            carpeta.mkdir(parents=True, exist_ok=True)
            (carpeta / PROCEDENCIA).write_text(json.dumps({"buzon": self.id, "graph": mensaje["graph"]}), encoding="utf-8")
            temporal = carpeta / ".parcial"
            temporal.write_bytes(self._lectura.mensaje(mensaje["graph"]))
            temporal.replace(carpeta / bandeja.MENSAJE)
            guardar(bandeja.uno(carpeta, caso, ORIGEN))


class Buzones:
    """Los buzones de la persona y el ingreso con código para agregar otro o renovar el permiso de uno."""

    def __init__(self, organizacion: str, aplicaciones: tuple[str, ...], dir_permisos: Path, dir_casos: Path,
                 llaves: Llaves, *, http: httpx.Client | None = None, revisar_s: float = REVISAR_S) -> None:
        self._organizacion, self._aplicaciones = organizacion, aplicaciones
        self._permisos, self._casos, self._llaves = dir_permisos, dir_casos, llaves
        self._http, self._revisar_s = http, revisar_s
        self._candado = threading.RLock()
        self._iniciado = False
        self.ingreso: dict[str, Any] | None = None
        self.error: str | None = None
        self._vuelta = self._forma = 0
        self._preferencias = self._leer_preferencias()
        self.buzones: dict[str, Buzon] = {}
        for archivo in sorted(dir_permisos.glob("*.json")) if dir_permisos.is_dir() else ():
            if _ID.match(archivo.stem):
                sesion = SesionMicrosoft(organizacion, aplicaciones, archivo, http=http)
                if sesion.cuenta:
                    self._sumar(Buzon(archivo.stem, sesion.cuenta, sesion, dir_casos, http=http, revisar_s=revisar_s))

    def con_clave(self, direccion: str, aplicacion: str, clave: str) -> None:
        """El buzón de la operación: la aplicación entra con su clave, sin código."""
        sesion = SesionAplicacion(self._organizacion, aplicacion, clave, http=self._http)
        principal = Buzon(PRINCIPAL, direccion, sesion, self._casos, direccion=direccion, http=self._http,
                          pausado=PRINCIPAL in self._preferencias.get("pausados", []), revisar_s=self._revisar_s)
        self.buzones = {PRINCIPAL: principal, **self.buzones}
        self._mudanza = BuzonMovimiento(sesion, direccion, lambda: self._llaves.exigir(MOVER), http=self._http)
        self._revisar_mover()

    _mudanza: BuzonMovimiento | None = None

    def iniciar(self) -> None:
        self._iniciado = True
        for b in self.buzones.values():
            b.iniciar()

    def detener(self) -> None:
        self._vuelta += 1
        for b in list(self.buzones.values()):
            b.detener()

    @property
    def activo(self) -> Buzon | None:
        elegido = self.buzones.get(self._preferencias.get("activo", ""))
        return elegido or next(iter(self.buzones.values()), None)

    @property
    def conectado(self) -> bool:
        return self.activo is not None and self.activo.conectado

    def ver(self, buzon_id: str) -> None:
        self._guardar_preferencias(activo=self._uno(buzon_id).id)

    def agregar(self) -> None:
        """Pide un código a Microsoft. Pedirlo otra vez mientras uno está vigente no lo cambia."""
        with self._candado:
            if not self.ingreso or self.ingreso["vence_en"] <= time.time():
                self._pedir_codigo()

    def otra_forma(self) -> None:
        with self._candado:
            self._forma = (self._forma + 1) % max(1, len(self._aplicaciones))
            self._pedir_codigo()

    def cancelar(self) -> None:
        with self._candado:
            self._vuelta += 1
            self.ingreso = self.error = None

    def reconectar(self, buzon_id: str) -> None:
        """El que entra con clave se reanuda; los demás piden un código nuevo, que renueva su permiso."""
        b = self._uno(buzon_id)
        if b.con_clave:
            b.entrar()
            self._guardar_pausados()
        else:
            self.agregar()

    def desconectar(self, buzon_id: str) -> None:
        self._uno(buzon_id).desconectar()
        self._guardar_pausados()

    def quitar(self, buzon_id: str) -> None:
        with self._candado:
            b = self._uno(buzon_id)
            if b.con_clave:
                raise KeyError(buzon_id)
            b.detener()
            b.desconectar()
            (self._permisos / f"{b.id}.json").unlink(missing_ok=True)
            self.buzones = {k: v for k, v in self.buzones.items() if k != b.id}

    def elegir(self, carpeta: str) -> None:
        if self.activo:
            self.activo.elegir(carpeta)

    def destino(self, carpeta: str) -> None:
        """Carpeta del buzón de la operación a la que van los correos radicados."""
        elegida = next(c for c in self._uno(PRINCIPAL).carpetas if c["id"] == carpeta) if carpeta else None
        self._guardar_preferencias(destino=elegida and {"id": elegida["id"], "nombre": elegida["nombre"]})
        self._revisar_mover()

    def _revisar_mover(self) -> None:
        motivo = None if self._preferencias.get("destino") else "Elija primero la carpeta a la que van los correos."
        self._llaves.impedimentos.pop(MOVER, None)
        if motivo:
            self._llaves.poner(MOVER, False)
            self._llaves.impedimentos[MOVER] = motivo

    def estado(self) -> dict[str, Any]:
        activo = self.activo
        return {"lista": [{**b.estado(), "carpetas": None, "total": len(b.mensajes)} for b in self.buzones.values()],
                "conectado": self.conectado, "activo": activo.estado() if activo else None,
                "ingreso": self.ingreso, "error": self.error, "formas": len(self._aplicaciones),
                "destino": self._preferencias.get("destino"),
                "destinos": self.buzones[PRINCIPAL].carpetas if PRINCIPAL in self.buzones else []}

    def lista(self) -> list[dict[str, Any]]:
        return self.activo.lista() if self.activo else []

    def detallar(self, casos: list[str]) -> None:
        if self.activo:
            self.activo.detallar(casos)

    def traer(self, caso: str, guardado: Callable[[str], bool], guardar: Callable[[bandeja.CasoBandeja], None]) -> None:
        if dueno := next((b for b in self._por_turno() if b.mensaje(caso)), None):
            dueno.traer(caso, guardado, guardar)

    def llegados(self, desde: datetime) -> list[str]:
        """Lo recibido desde ese momento en el buzón de la operación; si no hay, en el que se está viendo."""
        vigilado = self.buzones.get(PRINCIPAL) or self.activo
        if vigilado is None or not vigilado.conectado:
            raise BuzonNoDisponible("El buzón está desconectado: el proceso automático sigue cuando vuelva.")
        return vigilado.llegados(desde)

    def guardados(self) -> list[bandeja.CasoBandeja]:
        return list(bandeja.externa(self._casos, ORIGEN).values()) if self._casos.is_dir() else []

    def movimiento(self, caso: str) -> dict[str, Any]:
        """Dónde se puede mover el correo de un caso y de dónde salió, si ya se movió."""
        datos = self._procedencia(caso)
        return {"se_puede": datos.get("buzon") == PRINCIPAL and self._mudanza is not None,
                "destino": (self._preferencias.get("destino") or {}).get("nombre"), "movido_a": datos.get("movido_a"),
                "de": datos.get("de", {}).get("nombre")}

    def mover(self, caso: str) -> None:
        destino = self._preferencias.get("destino")
        if not destino:
            raise BuzonNoDisponible("Elija primero la carpeta a la que van los correos.")
        datos, mudanza = self._del_principal(caso)
        self._llaves.exigir(MOVER)
        origen = mudanza.carpeta_de(datos["graph"])
        if origen == destino["id"]:
            raise BuzonNoDisponible(f"El correo ya está en «{destino['nombre']}».")
        nombre = next((c["nombre"] for c in self.buzones[PRINCIPAL].carpetas if c["id"] == origen), "su carpeta")
        mudanza.mover(datos["graph"], destino["id"])
        self._anotar(caso, {**datos, "movido_a": destino["nombre"], "de": {"id": origen, "nombre": nombre}})

    def devolver(self, caso: str) -> None:
        datos, mudanza = self._del_principal(caso)
        if not datos.get("movido_a"):
            raise BuzonNoDisponible("Este correo no se ha movido desde aquí.")
        mudanza.mover(datos["graph"], datos["de"]["id"])
        self._anotar(caso, {k: v for k, v in datos.items() if k not in ("movido_a", "de")})

    def _del_principal(self, caso: str) -> tuple[dict[str, Any], BuzonMovimiento]:
        datos = self._procedencia(caso)
        if datos.get("buzon") != PRINCIPAL or self._mudanza is None:
            raise BuzonNoDisponible("Este correo es de un buzón conectado solo para leer.")
        return datos, self._mudanza

    def _procedencia(self, caso: str) -> dict[str, Any]:
        try:
            return json.loads((self._casos / caso / PROCEDENCIA).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _anotar(self, caso: str, datos: dict[str, Any]) -> None:
        _escribir(self._casos / caso / PROCEDENCIA, datos)

    def _pedir_codigo(self) -> None:
        self._vuelta += 1
        self.ingreso = self.error = None
        sesion = SesionMicrosoft(self._organizacion, self._aplicaciones, http=self._http)
        try:
            c = sesion.pedir_codigo(self._forma)
        except BuzonNoDisponible as error:
            self.error = str(error)
            return
        self.ingreso = {"codigo": c.codigo, "direccion": c.direccion, "vence_en": c.vence_en}
        threading.Thread(target=self._esperar_ingreso, args=(sesion, self._vuelta), name="ingreso", daemon=True).start()

    def _esperar_ingreso(self, sesion: SesionMicrosoft, vuelta: int) -> None:
        try:
            entro = sesion.esperar_ingreso(lambda: vuelta == self._vuelta)
            if entro and not sesion.cuenta:
                raise BuzonNoDisponible("Microsoft no dijo qué cuenta entró. Pruebe otra forma de ingreso.")
        except BuzonNoDisponible as error:
            with self._candado:
                if vuelta == self._vuelta:
                    self.ingreso, self.error = None, str(error)
            return
        with self._candado:
            if not entro or vuelta != self._vuelta:
                return
            self.ingreso = None
            buzon_id = hashlib.sha256(sesion.cuenta.encode()).hexdigest()[:12]
            sesion.guardar_en(self._permisos / f"{buzon_id}.json")
            if buzon_id in self.buzones:
                self.buzones[buzon_id].entrar(sesion)
            else:
                self._sumar(Buzon(buzon_id, sesion.cuenta, sesion, self._casos, http=self._http, revisar_s=self._revisar_s))
            self._guardar_preferencias(activo=buzon_id)

    def _sumar(self, b: Buzon) -> None:
        self.buzones = {**self.buzones, b.id: b}
        if self._iniciado:
            b.iniciar()

    def _uno(self, buzon_id: str) -> Buzon:
        return self.buzones[buzon_id]

    def _por_turno(self) -> Iterator[Buzon]:
        activo = self.activo
        if activo:
            yield activo
        yield from (b for b in list(self.buzones.values()) if b is not activo)

    def _guardar_pausados(self) -> None:
        self._guardar_preferencias(pausados=[b.id for b in self.buzones.values() if b.con_clave and b.pausado])

    def _leer_preferencias(self) -> dict[str, Any]:
        try:
            return json.loads((self._permisos / "preferencias.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _guardar_preferencias(self, **cambios: Any) -> None:
        with self._candado:
            self._preferencias = {**self._preferencias, **cambios}
            _escribir(self._permisos / "preferencias.json", self._preferencias)


def _escribir(archivo: Path, datos: dict[str, Any]) -> None:
    archivo.parent.mkdir(parents=True, exist_ok=True)
    temporal = archivo.with_suffix(".tmp")
    temporal.write_text(json.dumps(datos, ensure_ascii=False), encoding="utf-8")
    temporal.replace(archivo)


def _identificador(mensaje_id: str) -> str:
    return "correo-" + hashlib.sha256(mensaje_id.encode()).hexdigest()[:24]


def _resumen(m: dict[str, Any]) -> dict[str, Any]:
    datos: dict[str, Any] = {"graph": m["id"]}
    if "from" in m:
        de = (m["from"] or {}).get("emailAddress") or {}
        datos["de"] = {"nombre": reparar_codificacion(de.get("name") or de.get("address") or ""), "correo": de.get("address") or ""}
    for clave, campo in (("asunto", "subject"), ("fecha", "receivedDateTime"), ("extracto", "bodyPreview"),
                         ("con_adjuntos", "hasAttachments")):
        if campo in m:
            datos[clave] = reparar_codificacion(m[campo]) if isinstance(m[campo], str) else m[campo]
    if "extracto" in datos:
        datos["extracto"] = bandeja.correo.extracto(datos["extracto"] or "")
    return {"de": {"nombre": "", "correo": ""}, "asunto": "", "fecha": None, "extracto": "", "con_adjuntos": False,
            **datos} if "receivedDateTime" in m else datos
