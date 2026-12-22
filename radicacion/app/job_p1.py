"""Punto de entrada de P1 (Cloud Run Job programado): reclama, recibe, valida y lee los mensajes nuevos de la fuente."""
from __future__ import annotations

import logging
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import FIRST_COMPLETED, Future, wait
from dataclasses import dataclass

from radicacion.app.exclusion import PresupuestoExclusivo, corrida_exclusiva
from radicacion.p1_recepcion.correo import CorreoNoProcesable
from radicacion.p1_recepcion.pipeline import RELECTURA_OMITIDA
from radicacion.puertos import Cierre, FuenteRecepcion, MensajeEntrada, MensajeNoDisponible, TipoIngreso
from radicacion.transversal.observabilidad import (
    ALERTA_P1_CIERRE,
    ALERTA_P1_CORRIDA,
    ALERTA_P1_FUENTE,
    ALERTA_P1_PRESUPUESTO,
    en_fase,
    registrar_resumen_p1,
)
from radicacion.transversal.cupos import Cupos, Turno, lanzar
from radicacion.transversal.registro_logs import configurar_logging, contexto_corrida
from radicacion.transversal.resiliencia import Presupuesto, es_falla_transitoria

log = logging.getLogger(__name__)

CLAVES_RESUMEN = ("recibidas", "nuevas", "complementos", "duplicadas", "complementos_radicado", "reanudadas",
                  "leidas", "releidas", "aplazadas", "revision", "omitidas", "errores", "sin_tiempo",
                  "detenida_por_fallas")
_CLAVE_INGRESO = {TipoIngreso.NUEVA: "nuevas", TipoIngreso.COMPLEMENTO: "complementos",
                  TipoIngreso.DUPLICADO: "duplicadas", TipoIngreso.COMPLEMENTO_DE_RADICADO: "complementos_radicado"}


def _nada() -> None:
    ...


@dataclass(frozen=True)
class Atencion:
    claves: tuple[str, ...]
    solicitud_id: str | None = None
    transitoria: bool = False


class ProcesadorRecepcion:
    """Consume una `FuenteRecepcion` en flujo con presupuesto de tiempo y concurrencia acotada."""

    def __init__(self, p1, fuente: FuenteRecepcion, *, presupuesto_solicitud_s: float = 0.0,
                 presupuesto: Presupuesto | None = None, concurrencia: int = 1, max_fallas_seguidas: int = 5,
                 al_avanzar: Callable[[str], None] | None = None, cupos: Cupos | None = None,
                 renovar_s: float = 0.0, renovar_maximo_s: float = 0.0) -> None:
        self.p1 = p1
        self.fuente = fuente
        self.presupuesto_solicitud_s = presupuesto_solicitud_s
        self.presupuesto = presupuesto or Presupuesto()
        self.concurrencia = max(1, concurrencia)
        self.max_fallas_seguidas = max(1, max_fallas_seguidas)
        self.al_avanzar = al_avanzar
        self.cupos = cupos
        self.renovar_s, self.renovar_maximo_s = renovar_s, renovar_maximo_s
        self.solicitudes: list[str] = []
        self._en_curso: dict[str, MensajeEntrada] = {}
        self._mutex = threading.Lock()

    def en_curso(self) -> list[MensajeEntrada]:
        with self._mutex:
            return list(self._en_curso.values())

    def soltar_en_curso(self, motivo: str) -> list[str]:
        soltados = []
        for mensaje in self.en_curso():
            try:
                self.fuente.aplazar(mensaje, motivo)
                soltados.append(mensaje.id_externo)
            except Exception as error:
                log.warning("no se pudo soltar el mensaje id_externo=%s error=%s", mensaje.id_externo,
                            type(error).__name__)
        return soltados

    def ejecutar(self, limite: int, releer: bool = True) -> dict[str, int]:
        with en_fase("recepcion"):
            resumen = self._ejecutar(limite)
        if releer:
            with en_fase("relectura"):
                self._releer(resumen)
        return {clave: resumen.get(clave, 0) for clave in CLAVES_RESUMEN}

    def _releer(self, resumen: Counter[str]) -> None:
        """Relee las solicitudes de corridas anteriores con partes sin leer por tiempo."""
        if resumen["detenida_por_fallas"] or resumen["sin_tiempo"]:
            return
        try:
            candidatas = [s for s in self.p1.solicitudes_por_releer(self.p1.cfg.lote_relectura)
                          if s not in self.solicitudes]
        except Exception as error:
            resumen["errores"] += 1
            log.warning("listado de relecturas fallido error=%s", type(error).__name__)
            return
        for solicitud_id in candidatas:
            if not self.presupuesto.alcanza(self.presupuesto_solicitud_s):
                resumen["sin_tiempo"] = 1
                return
            try:
                if self.p1.releer(solicitud_id) != RELECTURA_OMITIDA:
                    resumen["releidas"] += 1
            except Exception as error:
                resumen["errores"] += 1
                transitoria = es_falla_transitoria(error)
                log.warning("relectura fallida solicitud=%s error=%s", solicitud_id, type(error).__name__,
                            exc_info=not transitoria, extra={"solicitud_id": solicitud_id})
                if transitoria:
                    return
            finally:
                self._avanzar(solicitud_id)

    def _ejecutar(self, limite: int) -> Counter[str]:
        resumen: Counter[str] = Counter()
        self._fallas_seguidas = 0
        en_vuelo: dict[Future[Atencion], str | None] = {}
        a_la_vez = self.concurrencia > 1
        try:
            for mensaje in self._mensajes(limite, en_vuelo, resumen):
                if a_la_vez:
                    mismo_hilo = {f for f, hilo in en_vuelo.items() if mensaje.hilo and hilo == mensaje.hilo}
                    if mismo_hilo:
                        self._recoger(en_vuelo, resumen, mismo_hilo)
                    while len(en_vuelo) >= self.concurrencia:
                        self._recoger(en_vuelo, resumen, set(wait(en_vuelo, return_when=FIRST_COMPLETED).done))
                if self._fallas_seguidas >= self.max_fallas_seguidas:
                    resumen["detenida_por_fallas"] = 1
                    break
                if not self.presupuesto.alcanza(self.presupuesto_solicitud_s):
                    resumen["sin_tiempo"] = 1
                    break
                soltar = self.cupos.tomar(Turno.LECTURA, lambda: self.presupuesto.vigente) if self.cupos else _nada
                if soltar is None:
                    resumen["sin_tiempo"] = 1
                    break
                try:
                    reclamado = self._reclamar(mensaje, resumen)
                except BaseException:
                    soltar()
                    raise
                if reclamado is None:
                    soltar()
                elif a_la_vez:
                    en_vuelo[lanzar("recepcion", self._atender, reclamado, al_terminar=soltar)] = reclamado.hilo
                else:
                    try:
                        self._contar(self._atender(reclamado), resumen)
                    finally:
                        soltar()
        except Exception as error:
            resumen["errores"] += 1
            log.error("listado de la fuente interrumpido error=%s", type(error).__name__,
                      extra={"alerta": ALERTA_P1_FUENTE})
        finally:
            self._recoger(en_vuelo, resumen, set(en_vuelo))
        return resumen

    def _mensajes(self, limite: int, en_vuelo: dict[Future[Atencion], str | None],
                  resumen: Counter[str]) -> Iterator[MensajeEntrada]:
        """Los pendientes y, mientras alguno siga en lectura, los que van llegando: uno pesado no frena a los demás."""
        vistos: set[str] = set()
        hasta = time.monotonic() + self.renovar_maximo_s
        while True:
            for mensaje in self.fuente.pendientes(limite):
                if mensaje.id_externo not in vistos:
                    vistos.add(mensaje.id_externo)
                    yield mensaje
            if not self.renovar_s or not en_vuelo:
                return
            self._recoger(en_vuelo, resumen, set(wait(en_vuelo, self.renovar_s, FIRST_COMPLETED).done))
            if not en_vuelo or not self.presupuesto.vigente or time.monotonic() >= hasta:
                return

    def _reclamar(self, mensaje: MensajeEntrada, resumen: Counter[str]) -> MensajeEntrada | None:
        try:
            reclamado = self.fuente.reclamar(mensaje)
        except Exception as error:
            transitoria = es_falla_transitoria(error)
            self._fallas_seguidas += transitoria
            resumen["errores"] += 1
            log.warning("reclamo fallido id_externo=%s error=%s", mensaje.id_externo, type(error).__name__)
            return None
        if reclamado is None:
            resumen["omitidas"] += 1
        return reclamado

    def _atender(self, mensaje: MensajeEntrada) -> Atencion:
        with self._mutex:
            self._en_curso[mensaje.id_externo] = mensaje
        try:
            return self._atender_mensaje(mensaje)
        finally:
            with self._mutex:
                self._en_curso.pop(mensaje.id_externo, None)

    def _atender_mensaje(self, mensaje: MensajeEntrada) -> Atencion:
        inicio = time.monotonic()
        solicitud_id: str | None = None
        retenidas: set[str] = set()
        try:
            ingreso = self.p1.reanudar(mensaje.id_externo)
            if ingreso is None:
                solicitud, contenidos = self.fuente.descargar(mensaje)
                solicitud_id = solicitud.id
                retenidas.add(solicitud_id)
                ingreso = self.p1.ingresar(solicitud, contenidos, mensaje)
                del solicitud, contenidos
            solicitud_id = ingreso.solicitud_id
            self._avanzar(solicitud_id)
            leida = False
            if ingreso.por_leer:
                self.p1.leer(solicitud_id)
                self._avanzar(solicitud_id)
                leida = True
        except MensajeNoDisponible:
            return Atencion(("omitidas",))
        except Exception as error:
            return self._fallo(mensaje, error, solicitud_id)
        finally:
            for retenida in retenidas:
                self.p1.originales.descartar(retenida)
            duracion = time.monotonic() - inicio
            if self.presupuesto_solicitud_s and duracion > self.presupuesto_solicitud_s:
                log.warning("mensaje excedió su presupuesto id_externo=%s segundos=%.0f", mensaje.id_externo, duracion,
                            extra={"alerta": ALERTA_P1_PRESUPUESTO, "solicitud_id": solicitud_id})

        claves = ["recibidas", _CLAVE_INGRESO[ingreso.tipo]] + ["reanudadas"] * ingreso.reanudada + ["leidas"] * leida
        cierre = Cierre(ingreso.tipo, solicitud_id=solicitud_id, asociada_a=ingreso.asociada_a,
                        numero_radicado=ingreso.numero_radicado)
        return self._cerrar(mensaje, cierre, Atencion(tuple(claves), solicitud_id))

    def _fallo(self, mensaje: MensajeEntrada, error: Exception, solicitud_id: str | None) -> Atencion:
        transitoria = es_falla_transitoria(error)
        motivo = error.motivo if isinstance(error, CorreoNoProcesable) else type(error).__name__
        log.warning("falla %s id_externo=%s error=%s", "transitoria" if transitoria else "del caso",
                    mensaje.id_externo, motivo, exc_info=not transitoria)
        try:
            asociada = solicitud_id if solicitud_id and self.p1.kb.obtener_solicitud(solicitud_id) else None
        except Exception:
            asociada = None
        try:
            if transitoria:
                aplazado = self.fuente.aplazar(mensaje, motivo)
                return Atencion(("aplazadas",) if aplazado else ("revision",), asociada, transitoria=True)
            return self._cerrar(mensaje, Cierre.revision(motivo, asociada), Atencion(("revision",), asociada))
        except Exception as segundo:
            log.error("no se pudo marcar el mensaje id_externo=%s error=%s", mensaje.id_externo, type(segundo).__name__,
                      extra={"alerta": ALERTA_P1_CIERRE, "solicitud_id": asociada})
            return Atencion(("errores",), asociada, transitoria=transitoria)

    def _cerrar(self, mensaje: MensajeEntrada, cierre: Cierre, atencion: Atencion) -> Atencion:
        try:
            final = self.fuente.cerrar(mensaje, cierre)
        except Exception as error:
            log.error("cierre fallido id_externo=%s error=%s", mensaje.id_externo, type(error).__name__,
                      extra={"alerta": ALERTA_P1_CIERRE, "solicitud_id": atencion.solicitud_id})
            return Atencion((*atencion.claves, "errores"), atencion.solicitud_id, es_falla_transitoria(error))
        if final is None:
            log.info("cierre no aplicado: el mensaje ya no es de este proceso id_externo=%s", mensaje.id_externo)
        return atencion

    def _avanzar(self, solicitud_id: str) -> None:
        if self.al_avanzar is not None:
            self.al_avanzar(solicitud_id)

    def _contar(self, atencion: Atencion, resumen: Counter[str]) -> None:
        resumen.update(atencion.claves)
        self._fallas_seguidas = self._fallas_seguidas + 1 if atencion.transitoria else 0
        if atencion.solicitud_id and atencion.solicitud_id not in self.solicitudes:
            self.solicitudes.append(atencion.solicitud_id)

    def _recoger(self, en_vuelo: dict[Future[Atencion], str | None], resumen: Counter[str],
                 futuros: set[Future[Atencion]]) -> None:
        """Espera los futuros indicados y agrega su resultado. Los mensajes de un mismo hilo no se atienden a la vez."""
        for futuro in futuros:
            self._contar(futuro.result(), resumen)
            en_vuelo.pop(futuro, None)


def ejecutar(contenedor, fuente: FuenteRecepcion, limite: int, presupuesto: Presupuesto | None = None) -> dict[str, int]:
    cfg = contenedor.cfg
    procesador = ProcesadorRecepcion(
        contenedor.p1, fuente, presupuesto_solicitud_s=cfg.presupuesto_solicitud_s, presupuesto=presupuesto,
        concurrencia=cfg.casos_a_la_vez, cupos=Cupos(cfg.casos_a_la_vez), max_fallas_seguidas=cfg.fallas_para_abrir_circuito)
    return procesador.ejecutar(limite)


def main() -> int:
    from radicacion.app.contenedor import construir_p1
    from radicacion.config import cargar

    configurar_logging("INFO")
    with contexto_corrida("p1") as corrida_id:
        inicio = time.monotonic()
        try:
            cfg = cargar()
            base = Presupuesto(cfg.timeout_corrida_s - cfg.margen_corrida_s)
            contenedor = construir_p1(cfg)
            with corrida_exclusiva(contenedor.kb, "p1", corrida_id, cfg.candado_corrida_s) as propia:
                if not propia:
                    return 0
                presupuesto = PresupuestoExclusivo(base, contenedor.kb, "p1", corrida_id, cfg.candado_corrida_s)
                resumen = ejecutar(contenedor, contenedor.fuente, cfg.lote_recepcion, presupuesto)
                if contenedor.reclasificaciones is not None:
                    otro = ejecutar(contenedor, contenedor.reclasificaciones, cfg.lote_recepcion, presupuesto)
                    resumen = {k: resumen.get(k, 0) + otro.get(k, 0) for k in {*resumen, *otro}}
        except Exception as error:
            log.critical("corrida P1 interrumpida error=%s", type(error).__name__, exc_info=True,
                         extra={"alerta": ALERTA_P1_CORRIDA})
            return 1
        registrar_resumen_p1(log, resumen, time.monotonic() - inicio)
    return 1 if resumen["errores"] and not resumen["recibidas"] else 0


if __name__ == "__main__":
    sys.exit(main())
