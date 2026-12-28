"""La bandeja en memoria: se responde sin consultar la base, y un hilo trae aparte lo que cambió."""
from __future__ import annotations

import logging
import threading
import time
from collections import Counter, OrderedDict
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import wait as esperar
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from radicacion.dominio.modelos import Caso, Fragmento, Solicitud
from radicacion.puertos import FilaCaso

log = logging.getLogger(__name__)

INTERVALO_S, MINIMO_ENTRE_VUELTAS_S = 15.0, 2.0
EN_USO_S = 120.0            # sin nadie mirando no se consulta la base
COMPLETA_S = 3600.0
ESPERA_PRIMERA_S, ESPERA_APARTE_S = 25.0, 3.0
SOLAPE = timedelta(minutes=2)
PRECARGADOS, LOTE, MAXIMO_ABIERTOS = 200, 25, 300


class TableroNoDisponible(RuntimeError):
    pass


@dataclass(frozen=True)
class Ficha:
    caso_id: str
    version: int
    solicitud: Solicitud    # con el cuerpo recortado
    escaneada: bool
    item: dict[str, Any]
    buscable: str
    tomado_hasta: datetime | None


@dataclass(frozen=True)
class Abierto:
    """Lo que se lee de un caso para mostrarlo completo."""
    solicitud: Solicitud
    caso: Caso | None
    escaneada: bool
    fragmentos: list[Fragmento]
    eventos: list[dict[str, Any]]


class Tablero:
    def __init__(self, kb, auditoria, parametros, armar: Callable[[Solicitud, Caso | None, bool], tuple[dict, str]],
                 aparte: Sequence[Callable[[], None]] = ()) -> None:
        self._kb, self._auditoria, self._parametros = kb, auditoria, parametros
        self._armar, self._aparte = armar, tuple(aparte)
        self._mutex = threading.Lock()
        self._vuelta_unica = threading.Lock()
        self._fichas: dict[str, Ficha] = {}
        self._abiertos: OrderedDict[str, Abierto] = OrderedDict()
        self._cambios: Counter[str] = Counter()
        self._escritas: set[str] = set()
        self._corte: datetime | None = None
        self._completa_en = self._ultima_en = self._usado_en = float("-inf")
        self._metas: tuple | None = None
        self._listo, self._despierto, self._fin = threading.Event(), threading.Event(), threading.Event()
        self._hilo: threading.Thread | None = None
        self._lectores = ThreadPoolExecutor(3, thread_name_prefix="tablero-lee")
        self._aparte_lee = ThreadPoolExecutor(1, thread_name_prefix="tablero-aparte")
        self._aparte_va: Future | None = None
        self._avisa_eventos = hasattr(auditoria, "al_registrar")
        kb.al_guardar_caso = self._al_guardar
        if self._avisa_eventos:
            auditoria.al_registrar = self._olvidar

    # ------------------------------------------------------------------ consulta

    def fichas(self) -> list[Ficha]:
        self._en_uso()
        if not self._listo.wait(ESPERA_PRIMERA_S):
            raise TableroNoDisponible
        with self._mutex:
            return list(self._fichas.values())

    def abrir(self, solicitud_id: str) -> Abierto | None:
        self._en_uso()
        self._listo.wait(ESPERA_PRIMERA_S)
        with self._mutex:
            guardado = self._vigente(solicitud_id)
        return guardado or self._leer([solicitud_id]).get(solicitud_id)

    def _vigente(self, solicitud_id: str) -> Abierto | None:
        abierto, ficha = self._abiertos.get(solicitud_id), self._fichas.get(solicitud_id)
        if abierto is None or ficha is None or abierto.caso is None or abierto.caso.version != ficha.version:
            return None
        self._abiertos.move_to_end(solicitud_id)
        return abierto

    def _en_uso(self) -> None:
        self._usado_en = time.monotonic()
        self.iniciar()
        if self._usado_en - self._ultima_en > INTERVALO_S or self._metas != self._metas_vigentes():
            self._despierto.set()

    # ------------------------------------------------------------------ hilo

    def iniciar(self) -> None:
        with self._mutex:
            if self._hilo is None and not self._fin.is_set():
                self._hilo = threading.Thread(target=self._ciclo, name="tablero", daemon=True)
                self._hilo.start()

    def detener(self) -> None:
        self._fin.set()
        self._despierto.set()
        self._lectores.shutdown(wait=False, cancel_futures=True)
        self._aparte_lee.shutdown(wait=False, cancel_futures=True)

    def _ciclo(self) -> None:
        while not self._fin.is_set():
            if not self._listo.is_set() or time.monotonic() - self._usado_en < EN_USO_S:
                try:
                    self.actualizar()
                except Exception as error:
                    log.warning("la bandeja conserva lo último leído error=%s", type(error).__name__)
            self._despierto.wait(INTERVALO_S if self._listo.is_set() else MINIMO_ENTRE_VUELTAS_S)
            self._fin.wait(max(0.0, self._ultima_en + MINIMO_ENTRE_VUELTAS_S - time.monotonic()))
            self._despierto.clear()

    def actualizar(self) -> None:
        with self._vuelta_unica:
            self._ultima_en = time.monotonic()
            self._parametros.releer()
            # Un buzón lento no demora los casos: se le espera poco y termina por su lado.
            if self._aparte_va is None or self._aparte_va.done():
                self._aparte_va = self._aparte_lee.submit(self._hacer_aparte)
            self._traer()
            esperar([self._aparte_va], ESPERA_APARTE_S)
            self._listo.set()
            if self._avisa_eventos:
                self._precargar()

    def _hacer_aparte(self) -> None:
        for tarea in self._aparte:
            try:
                tarea()
            except Exception as error:
                log.warning("la bandeja conserva lo último leído error=%s", type(error).__name__)

    def _metas_vigentes(self) -> tuple:
        return self._parametros.conocido("umbral_confianza"), self._parametros.conocido("minimo_dato")

    def _traer(self) -> None:
        inicio, metas = time.monotonic(), self._metas_vigentes()
        completa = self._corte is None or metas != self._metas or inicio - self._completa_en > COMPLETA_S
        with self._mutex:
            self._escritas.clear()
        filas = self._kb.filas_de_casos(None if completa else self._corte - SOLAPE)
        for fila in filas:
            self._poner(fila)
        if completa:
            vistas = {f.solicitud.id for f in filas}
            with self._mutex:
                for sobra in self._fichas.keys() - vistas - self._escritas:
                    del self._fichas[sobra]
            self._completa_en, self._metas = inicio, metas
        self._corte = max((f.actualizado_en for f in filas if f.actualizado_en), default=self._corte)

    def _precargar(self) -> None:
        with self._mutex:
            recientes = sorted(self._fichas.values(), key=lambda f: f.item["recibido"], reverse=True)[:PRECARGADOS]
            faltan = [f.caso_id for f in recientes if self._vigente(f.caso_id) is None]
        for k in range(0, len(faltan), LOTE):
            if self._fin.is_set():
                return
            self._leer(faltan[k:k + LOTE])

    # ------------------------------------------------------------------ memoria

    def _poner(self, fila: FilaCaso) -> None:
        caso, solicitud = fila.caso, fila.solicitud
        if caso is None:
            return
        item, buscable = self._armar(solicitud, caso, fila.escaneada)
        ficha = Ficha(caso.solicitud_id, caso.version, solicitud.model_copy(update={"cuerpo": solicitud.cuerpo[:2000]}),
                      fila.escaneada, item, buscable, caso.reclamado_hasta if caso.reclamado_por else None)
        with self._mutex:
            previa = self._fichas.get(ficha.caso_id)
            if previa is None or ficha.version >= previa.version:
                self._fichas[ficha.caso_id] = ficha

    def _al_guardar(self, caso: Caso) -> None:
        """Lo que escribe este servicio se ve enseguida, sin esperar la siguiente vuelta."""
        if self._hilo is None:
            return
        try:
            self._olvidar(caso.solicitud_id)
            with self._mutex:
                self._escritas.add(caso.solicitud_id)
                previa = self._fichas.get(caso.solicitud_id)
            for fila in [FilaCaso(previa.solicitud, caso, previa.escaneada, None)] if previa else \
                    self._kb.filas_por_id([caso.solicitud_id]):
                self._poner(fila)
        except Exception as error:
            log.warning("el cambio se verá en la siguiente vuelta error=%s", type(error).__name__)

    def _olvidar(self, solicitud_id: str) -> None:
        with self._mutex:
            self._cambios[solicitud_id] += 1
            self._abiertos.pop(solicitud_id, None)

    def _leer(self, ids: list[str]) -> dict[str, Abierto]:
        with self._mutex:
            antes = {i: self._cambios[i] for i in ids}
        filas, fragmentos, eventos = (self._lectores.submit(f, ids) for f in (
            self._kb.filas_por_id, self._kb.fragmentos_de, self._eventos_de))
        por_id, historia = fragmentos.result(), eventos.result()
        leidos = {f.solicitud.id: Abierto(f.solicitud, f.caso, f.escaneada, por_id.get(f.solicitud.id, []),
                                          historia.get(f.solicitud.id, [])) for f in filas.result()}
        for abierto in leidos.values():
            self._poner(FilaCaso(abierto.solicitud, abierto.caso, abierto.escaneada, None))
        with self._mutex:
            for i, abierto in leidos.items():
                # Si algo cambió mientras se leía, no se guarda: la próxima apertura lo lee de nuevo.
                if self._avisa_eventos and self._cambios[i] == antes[i]:
                    self._abiertos[i] = abierto
            while len(self._abiertos) > MAXIMO_ABIERTOS:
                self._abiertos.popitem(last=False)
        return leidos

    def _eventos_de(self, ids: list[str]) -> dict[str, list[dict[str, Any]]]:
        varios, uno = getattr(self._auditoria, "eventos_de", None), getattr(self._auditoria, "eventos", None)
        por_id = varios(ids) if varios else {i: uno(i) for i in ids} if uno else {}
        return {i: [e.model_dump(mode="json") for e in sorted(lista, key=lambda e: e.momento)]
                for i, lista in por_id.items()}
