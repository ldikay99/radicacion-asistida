from __future__ import annotations

import logging
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import FIRST_COMPLETED, Future, wait

from radicacion.app.exclusion import PresupuestoExclusivo, corrida_exclusiva
from radicacion.dominio.modelos import Caso, Desenlace, EstadoSolicitud
from radicacion.p2_analisis import conciliacion
from radicacion.p2_analisis.pipeline import EN_FORMULARIO
from radicacion.puertos import FiltroCaso, PendienteAnalisis
from radicacion.transversal.cupos import Cupos, Turno, lanzar
from radicacion.transversal.observabilidad import (
    ALERTA_FORMULARIO_NO_CONFIGURADO,
    ALERTA_P2_CORRIDA,
    ALERTA_P2_FASE,
    CONTADORES,
    LLAMADAS_IA,
    en_fase,
    registrar_resumen_p2,
)
from radicacion.transversal.registro_logs import configurar_logging, contexto_corrida
from radicacion.transversal.resiliencia import Presupuesto, es_falla_transitoria

log = logging.getLogger(__name__)

ALERTA_ERROR_CASO = "RAD-P2-ERROR"
ALERTA_CONFIGURACION = "RAD-SGDEA-CONFIGURACION"
ALERTA_AMBIGUA = "RAD-RADICACION-AMBIGUA"
ALERTA_ADJUNTOS = "RAD-ADJUNTOS-INCOMPLETOS"

CLAVES_ANALISIS = ("atendidas", "radicadas", "al_formulario", "aplazadas", "error_caso", "omitidas",
                   "errores", "sin_tiempo", "detenida_por_fallas", "formulario_no_configurado", "propuestas",
                   "cerradas")
CLAVES_PENDIENTES = ("aplazadas", "por_verificar", "adjuntos", "formularios", "radicadas", "siguen_aplazadas",
                     "al_formulario", "adjuntos_completos", "adjuntos_pendientes", "adjuntos_incompletos",
                     "formularios_enviados", "formulario_no_configurado", "omitidas", "errores", "sin_tiempo")


class CorridaP2:
    def __init__(self, p2, kb, conciliador, cfg, presupuesto: Presupuesto | None = None, *,
                 cupos: Cupos | None = None, renovar_s: float = 0.0, renovar_maximo_s: float = 0.0) -> None:
        self.p2 = p2
        self.kb = kb
        self.conciliador = conciliador
        self.cfg = cfg
        self.presupuesto = presupuesto or Presupuesto()
        self.cupos = cupos
        self.renovar_s, self.renovar_maximo_s = renovar_s, renovar_maximo_s
        self._avisado_sin_formulario = False

    def _sin_formulario(self, casos: int, resumen: Counter[str]) -> None:
        """Casos con el envío al formulario pendiente porque no hay ruta configurada: una alerta por corrida."""
        resumen["formulario_no_configurado"] += casos
        if casos and not self._avisado_sin_formulario:
            self._avisado_sin_formulario = True
            log.warning("formulario de validacion no configurado: casos con envio pendiente=%d", casos,
                        extra={"alerta": ALERTA_FORMULARIO_NO_CONFIGURADO})

    def ejecutar(self) -> dict[str, dict[str, int]]:
        return {
            "analisis": _fase("analisis", self.analizar, CLAVES_ANALISIS),
            "pendientes": _fase("pendientes", self.pendientes, CLAVES_PENDIENTES),
            "conciliacion": _fase("conciliacion",
                                  lambda: self.conciliador.ejecutar(self.cfg.lote_conciliacion, self.presupuesto),
                                  conciliacion.CLAVES_RESUMEN),
        }

    def analizar(self) -> dict[str, int]:
        """Con cupos, varios casos a la vez: casi todo el tiempo de cada uno es espera de la IA."""
        resumen: Counter[str] = Counter()
        self._fallas = 0
        en_vuelo: dict[Future, str] = {}
        try:
            for pendiente in self._por_analizar(en_vuelo, resumen):
                self._recoger_analisis(en_vuelo, resumen, {f for f in en_vuelo if f.done()})
                if self._fallas >= self.cfg.fallas_para_abrir_circuito:
                    resumen["detenida_por_fallas"] = 1
                    break
                if not self.presupuesto.alcanza(self.cfg.presupuesto_caso_s):
                    resumen["sin_tiempo"] = 1
                    break
                sid = pendiente.solicitud_id
                if self.cupos is None:
                    resumen["atendidas"] += 1
                    self._anotar_analisis(sid, lambda p=pendiente: self.p2.analizar(p.solicitud_id, p.lectura_version), resumen)
                    continue
                soltar = self.cupos.tomar(Turno.ANALISIS, lambda: self.presupuesto.vigente)
                if soltar is None:
                    resumen["sin_tiempo"] = 1
                    break
                resumen["atendidas"] += 1
                en_vuelo[lanzar("analisis", self.p2.analizar, sid, pendiente.lectura_version,
                                al_terminar=soltar)] = sid
        finally:
            self._recoger_analisis(en_vuelo, resumen, set(en_vuelo))
        return {clave: resumen.get(clave, 0) for clave in CLAVES_ANALISIS}

    def _por_analizar(self, en_vuelo: dict[Future, str], resumen: Counter[str]) -> Iterator[PendienteAnalisis]:
        """La cola y, mientras algún caso siga en análisis, lo que se va terminando de leer."""
        vistos: set[tuple[str, int]] = set()
        hasta = time.monotonic() + self.renovar_maximo_s
        while True:
            for pendiente in self.kb.solicitudes_por_analizar(self.cfg.lote_analisis):
                clave = (pendiente.solicitud_id, pendiente.lectura_version)
                if clave not in vistos and pendiente.solicitud_id not in en_vuelo.values():
                    vistos.add(clave)
                    yield pendiente
            if not self.renovar_s or not en_vuelo:
                return
            self._recoger_analisis(en_vuelo, resumen, set(wait(en_vuelo, self.renovar_s, FIRST_COMPLETED).done))
            if not en_vuelo or not self.presupuesto.vigente or time.monotonic() >= hasta:
                return

    def _recoger_analisis(self, en_vuelo: dict[Future, str], resumen: Counter[str], futuros: set[Future]) -> None:
        for futuro in futuros:
            self._anotar_analisis(en_vuelo[futuro], futuro.result, resumen)
            del en_vuelo[futuro]

    def _anotar_analisis(self, solicitud_id: str, terminar: Callable[[], Caso | None], resumen: Counter[str]) -> None:
        try:
            caso = terminar()
        except Exception as error:
            self._fallas += es_falla_transitoria(error)
            resumen["errores"] += 1
            log.error("analisis: caso no atendido solicitud=%s error=%s", solicitud_id, type(error).__name__,
                      extra={"alerta": ALERTA_ERROR_CASO, "solicitud_id": solicitud_id})
            return
        self._fallas = 0
        resultado = self._resultado(caso)
        resumen[resultado] += 1
        if resultado == "al_formulario" and caso.formulario_enviado_en is None and \
                not self.p2.formulario_configurado:
            self._sin_formulario(1, resumen)

    def _resultado(self, caso: Caso | None) -> str:
        if caso is None or caso.reclamado_por not in (None, self.p2.casos.proceso):
            return "omitidas"
        if caso.estado == EstadoSolicitud.RADICADA:
            return "radicadas"
        if caso.estado in EN_FORMULARIO:
            return "al_formulario"
        if caso.estado == EstadoSolicitud.ERROR:
            return "error_caso"
        if caso.estado == EstadoSolicitud.PROPUESTA:
            return "propuestas"
        if caso.estado == EstadoSolicitud.CERRADA_SIN_RADICAR:
            return "cerradas"
        return "aplazadas"

    def pendientes(self) -> dict[str, int]:
        resumen: Counter[str] = Counter()
        lote = self.cfg.lote_pendientes
        grupos = (
            (self.kb.casos_por_estado([EstadoSolicitud.APLAZADA], lote), None),
            (self.kb.casos_por_estado([EstadoSolicitud.RADICADA], lote, filtro=FiltroCaso.ADJUNTOS_PENDIENTES),
             "adjuntos"),
            (self.kb.casos_por_estado(list(EN_FORMULARIO), lote, filtro=FiltroCaso.FORMULARIO_SIN_ENVIAR),
             "formularios"),
        )
        for casos, grupo in grupos:
            if grupo == "formularios" and not self.p2.formulario_configurado:
                self._sin_formulario(len(casos), resumen)
                continue
            for previo in casos:
                if not self.presupuesto.alcanza(self.cfg.presupuesto_caso_s):
                    resumen["sin_tiempo"] = 1
                    return {clave: resumen.get(clave, 0) for clave in CLAVES_PENDIENTES}
                resumen[grupo or ("por_verificar" if _desenlace(previo) == Desenlace.POR_VERIFICAR
                                  else "aplazadas")] += 1
                self._continuar(previo, resumen)
        return {clave: resumen.get(clave, 0) for clave in CLAVES_PENDIENTES}

    def _continuar(self, previo: Caso, resumen: Counter[str]) -> None:
        sid = previo.solicitud_id
        try:
            caso = self.p2.continuar(sid)
        except Exception as error:
            resumen["errores"] += 1
            log.error("pendientes: caso no atendido solicitud=%s error=%s", sid, type(error).__name__,
                      extra={"alerta": ALERTA_ERROR_CASO, "solicitud_id": sid})
            return
        if caso is None:
            resumen["omitidas"] += 1
            return
        self._contar(previo, caso, resumen)

    @staticmethod
    def _contar(previo: Caso, caso: Caso, resumen: Counter[str]) -> None:
        sid, r = caso.solicitud_id, caso.radicacion
        if previo.estado in EN_FORMULARIO:
            resumen["formularios_enviados"] += caso.formulario_enviado_en is not None
            return
        if previo.estado == EstadoSolicitud.RADICADA:
            if r is not None and r.adjuntos_pendientes:
                resumen["adjuntos_pendientes"] += 1
            elif r is not None and r.motivo == "adjuntos_incompletos":
                resumen["adjuntos_incompletos"] += 1
                log.error("pendientes: adjuntos sin confirmar tras el máximo de intentos solicitud=%s radicado=%s",
                          sid, r.numero_radicado, extra={"alerta": ALERTA_ADJUNTOS, "solicitud_id": sid})
            else:
                resumen["adjuntos_completos"] += 1
            return
        if caso.estado == EstadoSolicitud.RADICADA:
            resumen["radicadas"] += 1
        elif caso.estado in EN_FORMULARIO:
            resumen["al_formulario"] += 1
            if _desenlace(caso) == Desenlace.RADICACION_AMBIGUA:
                log.warning("pendientes: radicación sin confirmar enviada al formulario solicitud=%s", sid,
                            extra={"alerta": ALERTA_AMBIGUA, "solicitud_id": sid})
        else:
            resumen["siguen_aplazadas"] += 1
            if _desenlace(caso) == Desenlace.ERROR_CONFIGURACION:
                log.error("pendientes: SGDEA rechaza la configuración solicitud=%s motivo=%s", sid,
                          r.motivo if r else None, extra={"alerta": ALERTA_CONFIGURACION, "solicitud_id": sid})


def _fase(nombre: str, paso: Callable[[], dict[str, int]], claves: tuple[str, ...]) -> dict[str, int]:
    """Ejecuta una fase; si falla fuera de los casos (p. ej. al listar), la registra sin detener la corrida."""
    try:
        with en_fase(nombre):
            return {**paso(), "fase_interrumpida": 0}
    except Exception as error:
        log.error("corrida P2: fase interrumpida fase=%s error=%s", nombre, type(error).__name__,
                  extra={"alerta": ALERTA_P2_FASE, "fase": nombre, "transitoria": es_falla_transitoria(error)})
        return {**{clave: 0 for clave in claves}, "errores": 1, "fase_interrumpida": 1}


def _desenlace(caso: Caso) -> Desenlace | None:
    return caso.radicacion.desenlace if caso.radicacion else None


def ejecutar(contenedor, presupuesto: Presupuesto | None = None) -> dict[str, dict[str, int]]:
    return CorridaP2(contenedor.p2, contenedor.kb, contenedor.conciliador, contenedor.cfg, presupuesto).ejecutar()


def main() -> int:
    from radicacion.app.contenedor import construir_p2
    from radicacion.config import cargar

    configurar_logging("INFO")
    with contexto_corrida("p2") as corrida_id:
        inicio, llamadas = time.monotonic(), CONTADORES.valor(LLAMADAS_IA)
        try:
            cfg = cargar()
            base = Presupuesto(cfg.timeout_corrida_s - cfg.margen_corrida_s)
            contenedor = construir_p2(cfg)
            with corrida_exclusiva(contenedor.kb, "p2", corrida_id, cfg.candado_corrida_s) as propia:
                if not propia:
                    return 0
                presupuesto = PresupuestoExclusivo(base, contenedor.kb, "p2", corrida_id, cfg.candado_corrida_s)
                resumen = ejecutar(contenedor, presupuesto)
        except Exception as error:
            log.critical("corrida P2 interrumpida error=%s", type(error).__name__, exc_info=True,
                         extra={"alerta": ALERTA_P2_CORRIDA})
            return 1
        registrar_resumen_p2(log, resumen, time.monotonic() - inicio, CONTADORES.valor(LLAMADAS_IA) - llamadas)
    errores = sum(r["errores"] for r in resumen.values())
    atendidos = (resumen["analisis"]["atendidas"] + sum(resumen["pendientes"][g] for g in
                 ("aplazadas", "por_verificar", "adjuntos", "formularios")) + resumen["conciliacion"]["consultadas"])
    return 1 if errores and errores >= atendidos else 0


if __name__ == "__main__":
    sys.exit(main())
