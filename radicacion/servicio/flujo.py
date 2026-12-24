from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterator
from uuid import uuid4

from radicacion.app.exclusion import PresupuestoExclusivo
from radicacion.app.job_p1 import ProcesadorRecepcion
from radicacion.app.job_p2 import CLAVES_ANALISIS, CLAVES_PENDIENTES, CorridaP2, _fase
from radicacion.base_conocimiento.consultas_bigquery import motivo_error
from radicacion.config import Config
from radicacion.dominio.modelos import EventoAuditoria
from radicacion.p2_analisis import conciliacion
from radicacion.puertos import CandadoCorridas, FuenteRecepcion, MensajeEntrada
from radicacion.transversal.cupos import Cupos
from radicacion.transversal.observabilidad import (
    ALERTA_SERVICIO_CICLO,
    CONTADORES,
    LLAMADAS_IA,
    registrar_resumen_p1,
    registrar_resumen_p2,
)
from radicacion.transversal.registro_logs import contexto_tarea
from radicacion.transversal.resiliencia import Presupuesto

log = logging.getLogger(__name__)

ALERTA_CICLO = ALERTA_SERVICIO_CICLO
VIGENCIA_PARAMETROS_S = 30.0
ESPERA_APAGADO_S = 4.0
MOTIVO_APAGADO = "apagado_del_servicio"
Vuelta = Callable[[Presupuesto], bool]


class _Detenible(Presupuesto):

    def __init__(self, detenido: threading.Event) -> None:
        super().__init__()
        self._detenido = detenido
        self.consultado = time.monotonic()

    @property
    def vigente(self) -> bool:
        return not self._detenido.is_set()

    def restante(self) -> float:
        # Cada mensaje y cada caso consultan el tiempo antes de empezar: es la señal de que la vuelta avanza.
        self.consultado = time.monotonic()
        return 0.0 if self._detenido.is_set() else super().restante()


class Ciclo:

    def __init__(self, nombre: str, job: str, candado: CandadoCorridas, vuelta: Vuelta, intervalo_s: float,
                 ttl_s: float, *, al_observar: Callable[[bool], None] = lambda bien: None,
                 al_fallar: Callable[[str], None] = lambda error: None, atasco_s: float = 0.0) -> None:
        self.nombre, self.job = nombre, job
        self._atasco_s = atasco_s
        self._avance: _Detenible | None = None
        self._atasco_avisado = False
        self._candado, self._vuelta, self._intervalo, self._ttl = candado, vuelta, intervalo_s, ttl_s
        self._al_observar, self._al_fallar = al_observar, al_fallar
        self._detenido = threading.Event()
        self._despierto = threading.Event()
        self._mutex = threading.Lock()
        self._corrida: str | None = None
        self._presupuesto: PresupuestoExclusivo | None = None
        self._hilo: threading.Thread | None = None
        self.vueltas = 0
        self.ultima_vuelta: float | None = None
        self.ultima_falla: float | None = None
        self.fallando = False

    @property
    def con_turno(self) -> bool:
        return self._corrida is not None

    @property
    def vivo(self) -> bool:
        return self._hilo is not None and self._hilo.is_alive()

    @property
    def atascado(self) -> bool:
        avance = self._avance
        if not self._atasco_s or avance is None or time.monotonic() - avance.consultado < self._atasco_s:
            return False
        if not self._atasco_avisado:
            self._atasco_avisado = True
            log.error("la tarea no avanza y el servicio deja de reportarse disponible tarea=%s segundos=%.0f",
                      self.nombre, time.monotonic() - avance.consultado, extra={"alerta": ALERTA_CICLO})
        return True

    def iniciar(self) -> None:
        self._hilo = threading.Thread(target=self._ciclo, name=f"ciclo-{self.nombre}", daemon=True)
        self._hilo.start()

    def despertar(self) -> None:
        self._despierto.set()

    def interrumpir(self) -> None:
        self._detenido.set()
        self._despierto.set()

    def esperar(self, limite_s: float) -> bool:
        if self._hilo is not None:
            self._hilo.join(max(0.0, limite_s))
        return not self.vivo

    def soltar_turno(self) -> None:
        with self._mutex:
            corrida, self._corrida = self._corrida, None
            presupuesto, self._presupuesto = self._presupuesto, None
        if corrida is None:
            return
        if presupuesto is not None:
            presupuesto.detener()
        try:
            self._candado.liberar_candado(self.job, corrida)
        except Exception as error:
            log.warning("no se pudo liberar el candado; vencerá solo tarea=%s error=%s", self.nombre,
                        type(error).__name__)

    def _esperar(self) -> None:
        self._despierto.wait(self._intervalo)
        self._despierto.clear()

    def _ciclo(self) -> None:
        while not self._detenido.is_set():
            try:
                self._intentar_turno()
            except Exception as error:
                self._falla("la tarea se recupera de una falla", error)
                self._esperar()

    def _intentar_turno(self) -> None:
        corrida = f"{self.job}_{uuid4().hex[:16]}"
        try:
            propia = self._candado.adquirir_candado(self.job, corrida, self._ttl)
        except Exception as error:
            self._al_observar(False)
            self._falla("no se pudo consultar el candado", error)
            self._esperar()
            return
        self._al_observar(True)
        if propia:
            self._turno(corrida)
        else:
            self._esperar()

    def _falla(self, mensaje: str, error: Exception) -> None:
        self.fallando, self.ultima_falla = True, time.time()
        log.error("%s tarea=%s motivo=%s", mensaje, self.nombre, motivo_error(error), exc_info=True,
                  extra={"alerta": ALERTA_CICLO})
        try:
            self._al_fallar(motivo_error(error))
        except Exception as otro:
            log.warning("falla de la tarea sin anotar en la auditoría error=%s", type(otro).__name__)

    def _turno(self, corrida: str) -> None:
        avance = _Detenible(self._detenido)
        presupuesto = PresupuestoExclusivo(avance, self._candado, self.job, corrida, self._ttl)
        with self._mutex:
            self._corrida, self._presupuesto = corrida, presupuesto
        log.info("la instancia toma el turno tarea=%s corrida=%s", self.nombre, corrida)
        try:
            with contexto_tarea(self.job, corrida):
                self._vueltas(presupuesto, avance)
        finally:
            self._avance = None
            self.soltar_turno()

    def _vueltas(self, presupuesto: PresupuestoExclusivo, avance: _Detenible) -> None:
        while not self._detenido.is_set() and not presupuesto.perdido:
            seguir = False
            avance.consultado = time.monotonic()
            self._avance = avance
            try:
                seguir = self._vuelta(presupuesto)
                self.fallando = False
            except Exception as error:
                self._falla("vuelta interrumpida", error)
            finally:
                # La espera entre vueltas no es trabajo: solo cuenta como atasco lo que pasa dentro de una vuelta.
                self._avance = None
            self.vueltas += 1
            self.ultima_vuelta = time.time()
            if not seguir:
                self._esperar()


class _Vigilada:

    def __init__(self, fuente: FuenteRecepcion, al_observar: Callable[[bool], None]) -> None:
        self._fuente, self._al_observar = fuente, al_observar

    def pendientes(self, limite: int = 20) -> Iterator[MensajeEntrada]:
        try:
            yield from self._fuente.pendientes(limite)
        except Exception:
            self._al_observar(False)
            raise
        self._al_observar(True)

    def __getattr__(self, nombre: str):
        return getattr(self._fuente, nombre)


class Flujo:

    def __init__(self, cfg: Config, *, p1=None, p2=None, parametros=None, cupos: Cupos | None = None,
                 al_observar: Callable[[str, bool], None] = lambda nombre, bien: None,
                 al_tocar_pendientes: Callable[[], None] = lambda: None) -> None:
        if p1 is None or p2 is None:
            from radicacion.app.contenedor import construir_p1, construir_p2, infraestructura, parametros_de_negocio
            parametros = parametros or parametros_de_negocio(cfg, VIGENCIA_PARAMETROS_S)
            infra = infraestructura(cfg)
            p1 = p1 or construir_p1(cfg, parametros, infra=infra)
            p2 = p2 or construir_p2(cfg, parametros, infra=infra, interruptores=True)
        self.cfg, self.p1, self.p2 = cfg, p1, p2
        p2.p2.reintentar_sin_ia = True
        self.cupos = cupos or Cupos(cfg.casos_a_la_vez)
        self.parametros = parametros or p2.parametros
        self._al_observar = al_observar
        self._al_tocar_pendientes = al_tocar_pendientes
        self.buzon = _Vigilada(p1.fuente, lambda bien: al_observar("buzon", bien))
        self._en_curso: list[ProcesadorRecepcion] = []
        self._mutex = threading.Lock()
        self._pendientes_en: dict[str, float] = {}
        observar_kb = lambda bien: al_observar("base_conocimiento", bien)  # noqa: E731
        self.recepcion = Ciclo("recepcion", "p1", p1.kb, self.recibir, cfg.recepcion_intervalo_s,
                               cfg.candado_corrida_s, al_observar=observar_kb,
                               al_fallar=lambda error: self._anotar_falla("recepcion", error),
                               atasco_s=cfg.servicio_atasco_s)
        self.analisis = Ciclo("analisis", "p2", p2.kb, self.analizar, cfg.recepcion_intervalo_s,
                              cfg.candado_corrida_s, al_observar=observar_kb,
                              al_fallar=lambda error: self._anotar_falla("analisis", error),
                              atasco_s=cfg.servicio_atasco_s)
        self.ciclos = (self.recepcion, self.analisis)

    def iniciar(self) -> None:
        for ciclo in self.ciclos:
            ciclo.iniciar()

    def interrumpir(self) -> None:
        for ciclo in self.ciclos:
            ciclo.interrumpir()

    def detener(self, espera_s: float = ESPERA_APAGADO_S) -> None:
        self.interrumpir()
        limite = time.monotonic() + espera_s
        terminados = [ciclo.esperar(limite - time.monotonic()) for ciclo in self.ciclos]
        with self._mutex:
            procesadores = list(self._en_curso)
        soltados = [m for p in procesadores for m in p.soltar_en_curso(MOTIVO_APAGADO)]
        casos = self.p2.p2.casos.soltar_todos()
        for ciclo in self.ciclos:
            ciclo.soltar_turno()
        log.info("flujo detenido tareas_terminadas=%s mensajes_devueltos=%d casos_devueltos=%d",
                 all(terminados), len(soltados), len(casos))

    def procesador(self, fuente: FuenteRecepcion, *, del_buzon: bool = False) -> ProcesadorRecepcion:
        """El del buzón toma un cupo por correo; el que pide una persona ya lo tiene."""
        cfg = self.cfg
        varios = {"concurrencia": cfg.casos_a_la_vez, "cupos": self.cupos, "renovar_s": cfg.recepcion_intervalo_s,
                  "renovar_maximo_s": cfg.pendientes_intervalo_s,
                  "al_avanzar": lambda _: self.analisis.despertar()} if del_buzon else {}
        return ProcesadorRecepcion(self.p1.p1, fuente, presupuesto_solicitud_s=cfg.presupuesto_solicitud_s,
                                   max_fallas_seguidas=cfg.fallas_para_abrir_circuito, **varios)

    def leyendo(self) -> list[MensajeEntrada]:
        with self._mutex:
            procesadores = list(self._en_curso)
        return [m for p in procesadores for m in p.en_curso()]

    def recibir_de(self, fuente: FuenteRecepcion, limite: int, presupuesto: Presupuesto | None = None, *,
                   releer: bool = True, del_buzon: bool = False) -> tuple[dict[str, int], list[str]]:
        procesador = self.procesador(fuente, del_buzon=del_buzon)
        if presupuesto is not None:
            procesador.presupuesto = presupuesto
        with self._mutex:
            self._en_curso.append(procesador)
        try:
            return procesador.ejecutar(limite, releer=releer), procesador.solicitudes
        finally:
            with self._mutex:
                self._en_curso.remove(procesador)

    def recibir(self, presupuesto: Presupuesto) -> bool:
        if self._toca("p1"):
            self._al_tocar_pendientes()
        inicio = time.monotonic()
        resumen, _ = self.recibir_de(self.buzon, self.cfg.lote_recepcion, presupuesto, del_buzon=True)
        if resumen["recibidas"]:
            self.analisis.despertar()
        if any(resumen.values()) and presupuesto.restante() > 0:
            registrar_resumen_p1(log, resumen, time.monotonic() - inicio)
        intentados = sum(resumen[k] for k in ("recibidas", "aplazadas", "revision", "omitidas", "errores"))
        return intentados >= self.cfg.lote_recepcion and not resumen["detenida_por_fallas"]

    def analizar(self, presupuesto: Presupuesto) -> bool:
        inicio, llamadas = time.monotonic(), CONTADORES.valor(LLAMADAS_IA)
        c = self.p2
        corrida = CorridaP2(c.p2, c.kb, c.conciliador, self.cfg, presupuesto, cupos=self.cupos,
                            renovar_s=self.cfg.recepcion_intervalo_s, renovar_maximo_s=self.cfg.pendientes_intervalo_s)
        resumen = {"analisis": _fase("analisis", corrida.analizar, CLAVES_ANALISIS),
                   "pendientes": dict.fromkeys(CLAVES_PENDIENTES, 0),
                   "conciliacion": dict.fromkeys(conciliacion.CLAVES_RESUMEN, 0)}
        self._al_observar("base_conocimiento", not resumen["analisis"]["fase_interrumpida"])
        if self._toca("p2"):
            resumen["pendientes"] = _fase("pendientes", corrida.pendientes, CLAVES_PENDIENTES)
            resumen["conciliacion"] = _fase("conciliacion", lambda: c.conciliador.ejecutar(
                self.cfg.lote_conciliacion, presupuesto), conciliacion.CLAVES_RESUMEN)
        if presupuesto.restante() > 0 and any(v for fase in resumen.values() for k, v in fase.items()
                                              if k != "fase_interrumpida"):
            registrar_resumen_p2(log, resumen, time.monotonic() - inicio, CONTADORES.valor(LLAMADAS_IA) - llamadas)
        return resumen["analisis"]["atendidas"] >= self.cfg.lote_analisis

    def _anotar_falla(self, tarea: str, error: str) -> None:
        self.p2.auditoria.registrar(EventoAuditoria(solicitud_id="", etapa="servicio.flujo", accion="tarea_interrumpida",
                                                    detalle={"tarea": tarea, "error": error}))

    def _toca(self, etapa: str) -> bool:
        ahora = time.monotonic()
        with self._mutex:
            if ahora - self._pendientes_en.get(etapa, -float("inf")) < self.cfg.pendientes_intervalo_s:
                return False
            self._pendientes_en[etapa] = ahora
            return True
