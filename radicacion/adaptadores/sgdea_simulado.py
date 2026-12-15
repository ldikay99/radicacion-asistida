"""SGDEA simulado: numera ENT-LOCAL-000001, ENT-LOCAL-000002... y guarda lo radicado en memoria."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

from radicacion.dominio.modelos import Caso, Desenlace, ResultadoRadicacion, Solicitud

log = logging.getLogger(__name__)


@dataclass
class SGDEASimulado:
    """Implementa `SistemaRadicacion`."""
    prefijo: str = "ENT-LOCAL-"
    fallar: bool = False
    fallar_adjuntos: bool = False
    max_intentos_adjuntos: int = 3
    max_verificaciones: int = 3
    radicados: dict[str, dict] = field(default_factory=dict)
    radicaciones: list[tuple[str, str]] = field(default_factory=list)
    llamadas: int = 0
    _consecutivo: int = 0

    def radicar(self, caso: Caso, solicitud: Solicitud) -> ResultadoRadicacion:
        self.llamadas += 1
        previo = caso.radicacion
        radicado = previo is not None and previo.exitoso and bool(previo.numero_radicado)
        por_verificar = previo is not None and previo.desenlace == Desenlace.POR_VERIFICAR
        if self.fallar:
            if radicado or por_verificar:
                return previo
            return ResultadoRadicacion(exitoso=False, error=Desenlace.APLAZADO.value, desenlace=Desenlace.APLAZADO,
                                       motivo="sin_conexion:radicar")
        if radicado:
            return self._completar_adjuntos(previo, solicitud)
        if por_verificar:
            return self._verificar(previo, solicitud)
        if caso.asignacion is None:
            return ResultadoRadicacion(exitoso=False, error="caso_sin_asignacion")
        self._consecutivo += 1
        numero = f"{self.prefijo}{self._consecutivo:06d}"
        self.radicaciones.append((solicitud.id, numero))
        self.radicados[solicitud.id] = {
            "numero_radicado": numero,
            "area": caso.asignacion.area,
            "codigo_oficina": caso.asignacion.codigo_oficina,
            "regla_aplicada": caso.asignacion.regla_aplicada,
            "origen_decision": caso.origen_decision.value if caso.origen_decision else None,
            "anexos": [a.id for a in solicitud.anexos],
            "adjuntos": [],
        }
        log.info("radicado simulado %s", numero)
        return ResultadoRadicacion(exitoso=True, numero_radicado=numero)

    def _verificar(self, previo: ResultadoRadicacion, solicitud: Solicitud) -> ResultadoRadicacion:
        intentos = previo.intentos_verificacion + 1
        registrado = self.radicados.get(solicitud.id)
        if registrado is not None:
            return ResultadoRadicacion(exitoso=True, numero_radicado=registrado["numero_radicado"],
                                       desenlace=Desenlace.RADICADO, intentos_verificacion=intentos,
                                       observaciones=[*previo.observaciones, "verificado_tras_respuesta_ambigua"])
        desenlace = Desenlace.RADICACION_AMBIGUA if intentos >= self.max_verificaciones else Desenlace.POR_VERIFICAR
        return previo.model_copy(update={"intentos_verificacion": intentos, "desenlace": desenlace})

    def _completar_adjuntos(self, previo: ResultadoRadicacion, solicitud: Solicitud) -> ResultadoRadicacion:
        """Misma política que el adaptador real: una pasada por llamada hasta el máximo de intentos."""
        if not previo.adjuntos_pendientes:
            return previo
        if previo.intentos_adjuntos >= self.max_intentos_adjuntos:
            return previo.model_copy(update={
                "adjuntos_pendientes": [], "motivo": "adjuntos_incompletos",
                "observaciones": [*previo.observaciones, f"adjuntos_no_confirmados:{len(previo.adjuntos_pendientes)}"]})
        intentos = previo.intentos_adjuntos + 1
        if self.fallar_adjuntos:
            return previo.model_copy(update={"intentos_adjuntos": intentos})
        self.radicados.setdefault(solicitud.id, {"numero_radicado": previo.numero_radicado, "adjuntos": []})
        self.radicados[solicitud.id].setdefault("adjuntos", []).extend(previo.adjuntos_pendientes)
        return previo.model_copy(update={"adjuntos_pendientes": [], "intentos_adjuntos": intentos, "motivo": None})
