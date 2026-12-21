"""Radicación real de un correo del buzón: la pide una persona, solo con el interruptor encendido y una sola vez."""
from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from demo.edicion import aplicar
from demo.llaves import RADICAR, LlaveApagada, Llaves
from radicacion.adaptadores.sgdea_cliente import ClienteSGDEA, ConfigSGDEA
from radicacion.adaptadores.sgdea_radicacion import (
    ParametrosRadicacion,
    RadicacionSGDEA,
    motivos_bloqueo_desde_auditoria,
)
from radicacion.campos.sgdea import cargar_catalogo_sgdea
from radicacion.dominio.modelos import DecisionPersona, Desenlace, EstadoSolicitud, ResultadoRadicacion, TipoGestion
from radicacion.p2_analisis.radicador import (
    FALTA_TIPO_SOLICITUD,
    TIPO_SOLICITUD_DESCONOCIDO,
    TRAMITE_SIN_RADICACION,
    EleccionNoValida,
    clasificacion_final,
    datos_finales,
    decision_persona,
    ia_no_corresponde,
)

ENVIANDO, RADICADO, POR_VERIFICAR, SIN_RADICAR = "enviando", "radicado", "por_verificar", "sin_radicar"
CERRADO = "cerrado"
EN_EL_GESTOR = (ENVIANDO, RADICADO, POR_VERIFICAR)
_PASADAS_ADJUNTOS = 3


_SOPORTES, _COMPLETA = "soportes", "completa"
_ELECCION = {FALTA_TIPO_SOLICITUD: "Elija el tipo de solicitud de Medicina Laboral para radicarlo.",
             TIPO_SOLICITUD_DESCONOCIDO: "Ese tipo de solicitud no existe en el catálogo.",
             TRAMITE_SIN_RADICACION: "El gestor documental no tiene servicio de radicación para ese trámite: elija un "
                                     "tipo de solicitud de Medicina Laboral."}


class NoSeRadica(RuntimeError):
    """El mensaje se le muestra a la persona."""


class SalidaConLlave(httpx.BaseTransport):
    """Última puerta antes de la red: empezar exige el interruptor; lo ya empezado termina aunque se apague."""

    def __init__(self, llaves: Llaves, rutas_radicar: frozenset[str], url_token: str,
                 interno: httpx.BaseTransport | None = None, *, ruta_reserva: str | None = None,
                 ruta_confirmacion: str | None = None) -> None:
        self._llaves, self._rutas, self._token = llaves, rutas_radicar, httpx.URL(url_token)
        self._reserva, self._confirmacion = ruta_reserva, ruta_confirmacion
        self._interno = interno or httpx.HTTPTransport()
        self._hilo = threading.local()

    def empezar(self, completando: bool = False) -> None:
        self._llaves.exigir(RADICAR)
        self._hilo.modo = _COMPLETA if completando else None

    def terminar(self) -> None:
        self._hilo.modo = None

    def handle_request(self, solicitud: httpx.Request) -> httpx.Response:
        if solicitud.method != "GET" and solicitud.url != self._token:
            ruta, modo = solicitud.url.path, getattr(self._hilo, "modo", None)
            if ruta.endswith(tuple(self._rutas)):
                self._llaves.exigir(RADICAR)
                self._hilo.modo = _COMPLETA
            elif self._reserva and ruta.endswith(self._reserva):
                self._llaves.exigir(RADICAR)
                self._hilo.modo = _SOPORTES
            elif modo == _SOPORTES and (solicitud.method == "PUT" or
                                        (self._confirmacion and ruta.endswith(self._confirmacion))):
                pass
            elif modo != _COMPLETA:
                raise LlaveApagada("Envío sin una radicación en curso.")
        return self._interno.handle_request(solicitud)


class Registro:
    """Lo radicado de cada correo. Se anota antes de enviar: un corte deja el caso por verificar, nunca por repetir."""

    def __init__(self, archivo: Path) -> None:
        self._archivo = archivo
        self._candado = threading.Lock()
        try:
            self._datos: dict[str, dict[str, Any]] = json.loads(archivo.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self._datos = {}
        for r in self._datos.values():
            if r["estado"] == ENVIANDO:
                r["estado"] = POR_VERIFICAR

    def de(self, caso_id: str) -> dict[str, Any] | None:
        return self._datos.get(caso_id)

    def apartar(self, caso_id: str, huella: str | None = None) -> dict[str, Any] | None:
        """Falla si ya se envía o puede estar radicado, también por otra copia del mismo correo (`huella`)."""
        with self._candado:
            previo = self._libre(caso_id, huella)
            self._guardar(caso_id, {**(previo or {}), "estado": ENVIANDO, "momento": _ahora(), "huella": huella})
            return previo

    def exigir_libre(self, caso_id: str, huella: str | None = None) -> None:
        with self._candado:
            self._libre(caso_id, huella)

    def _libre(self, caso_id: str, huella: str | None) -> dict[str, Any] | None:
        previo = self._datos.get(caso_id)
        self._sin_copia_decidida(caso_id, huella)
        if previo and previo["estado"] == CERRADO:
            raise NoSeRadica("Este correo se cerró sin radicar: no corresponde a Medicina Laboral.")
        if previo and previo["estado"] == ENVIANDO:
            raise NoSeRadica("Este correo ya se está radicando.")
        if previo and previo["estado"] == POR_VERIFICAR:
            raise NoSeRadica("El envío anterior quedó sin respuesta y el caso pudo quedar radicado: búsquelo en el "
                             "gestor documental antes de radicarlo de nuevo.")
        if previo and previo["estado"] == RADICADO and not previo["resultado"].get("adjuntos_pendientes"):
            raise NoSeRadica(f"Este correo ya se radicó con el número {previo['numero']}.")
        return previo

    def cerrar(self, caso_id: str, huella: str | None, cierre: dict[str, Any]) -> dict[str, Any] | None:
        with self._candado:
            previo = self._datos.get(caso_id)
            if previo and previo["estado"] == CERRADO:
                raise NoSeRadica("Este correo ya se cerró sin radicar.")
            if previo and previo["estado"] in EN_EL_GESTOR:
                raise NoSeRadica("Este correo ya se envió al gestor documental: no se cierra sin radicar.")
            self._sin_copia_decidida(caso_id, huella)
            self._guardar(caso_id, {"estado": CERRADO, "resultado": {}, "numero": None, "momento": _ahora(),
                                    "huella": huella, "cierre": cierre})
            return previo

    def revertir(self, caso_id: str, previo: dict[str, Any] | None) -> None:
        with self._candado:
            self._guardar(caso_id, previo)

    def _sin_copia_decidida(self, caso_id: str, huella: str | None) -> None:
        copia = next((r for c, r in self._datos.items() if huella and c != caso_id and r.get("huella") == huella
                      and r["estado"] != SIN_RADICAR), None)
        if copia is None:
            return
        if copia["estado"] == RADICADO:
            raise NoSeRadica(f"Este mismo correo ya se radicó con el número {copia['numero']}, desde otra copia.")
        if copia["estado"] == CERRADO:
            raise NoSeRadica("Otra copia de este mismo correo se cerró sin radicar.")
        raise NoSeRadica("Otra copia de este mismo correo se está radicando o está por verificar.")

    def liberar(self, caso_id: str) -> None:
        """La persona buscó el caso en el gestor documental y no está: se puede volver a enviar."""
        with self._candado:
            if (self._datos.get(caso_id) or {}).get("estado") != POR_VERIFICAR:
                raise NoSeRadica("Este correo no está por verificar.")
            self._guardar(caso_id, {"estado": SIN_RADICAR, "resultado": {}, "numero": None, "momento": _ahora()})

    def anotar(self, caso_id: str, datos: dict[str, Any]) -> dict[str, Any]:
        with self._candado:
            huella = (self._datos.get(caso_id) or {}).get("huella")
            self._guardar(caso_id, {"momento": _ahora(), "huella": huella, **datos})
            return self._datos[caso_id]

    def _guardar(self, caso_id: str, datos: dict[str, Any] | None) -> None:
        nuevos = {k: v for k, v in {**self._datos, caso_id: datos}.items() if v is not None}
        temporal = self._archivo.with_suffix(".tmp")
        self._archivo.parent.mkdir(parents=True, exist_ok=True)
        with temporal.open("w", encoding="utf-8") as f:
            json.dump(nuevos, f, ensure_ascii=False, default=str)
            f.flush()
            os.fsync(f.fileno())
        temporal.replace(self._archivo)
        self._datos = nuevos


def _ahora() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def desde_configuracion(cfg, llaves: Llaves, dir_trabajo: Path) -> RadicacionReal | None:
    """Con las `RAD_SGDEA_*` completas; None si falta alguna."""
    from radicacion.app.contenedor import ConfiguracionIncompleta, config_sgdea

    try:
        config = config_sgdea(cfg)
    except ConfiguracionIncompleta:
        return None
    return RadicacionReal(llaves, Registro(dir_trabajo / "radicaciones.json"), config, cfg.sgdea_usuario_creador,
                          activos=cfg.tipos_activos)


class RadicacionReal:
    def __init__(self, llaves: Llaves, registro: Registro, config: ConfigSGDEA, usuario_creador: int, *,
                 transporte: httpx.BaseTransport | None = None,
                 activos: frozenset[TipoGestion] = frozenset({TipoGestion.MEDICINA_LABORAL})) -> None:
        self.registro = registro
        self._activos = activos
        self._usuario = usuario_creador
        self._catalogo = cargar_catalogo_sgdea()
        rutas = self._catalogo.rutas
        self._salida = SalidaConLlave(llaves, frozenset(t.radicar for t in self._catalogo.tramites.values()),
                                      config.token_url, transporte, ruta_reserva=rutas.presign,
                                      ruta_confirmacion=rutas.confirmar_documento)
        self._cliente = ClienteSGDEA(config, catalogo=self._catalogo, http=httpx.Client(
            transport=self._salida, timeout=config.timeout_s, follow_redirects=False))

    def radicar(self, caso_id: str, ensamblado, solicitud_id: str, asignar: Callable[..., Any],
                huella: str | None = None, ediciones: dict[str, str] | None = None,
                tipo_solicitud: str | None = None, persona: str = "radicador") -> dict[str, Any]:
        e = ensamblado
        caso, solicitud = e.kb.obtener_caso(solicitud_id), e.kb.obtener_solicitud(solicitud_id)
        if caso is None or solicitud is None:
            raise NoSeRadica("El análisis de este correo no está disponible: reprocéselo.")
        if caso.estado == EstadoSolicitud.CERRADA_SIN_RADICAR:
            raise NoSeRadica("Este correo se cerró sin radicar: no corresponde a Medicina Laboral.")
        caso = caso.model_copy(deep=True)
        corregidos = aplicar(caso, ediciones or {})
        self.registro.exigir_libre(caso_id, huella)
        try:
            decision = decision_persona(caso, persona, e.catalogo, tipo_solicitud)
        except EleccionNoValida as error:
            raise NoSeRadica(_ELECCION.get(str(error), str(error))) from None
        elegido = (decision.tipo_gestion, decision.subtipo) != clasificacion_final(caso)
        caso.decision_persona = decision
        if caso.asignacion is None or corregidos or elegido:
            tipo, subtipo = clasificacion_final(caso)
            texto = "\n".join(f.texto for f in e.kb.fragmentos(solicitud_id) if not f.sospechoso)
            datos = {**datos_finales(caso), **{c.campo: c.valor for c in caso.validacion.campos
                                               if c.campo in corregidos and c.valor}}
            caso.asignacion = asignar(tipo, subtipo, datos, texto)
        conector = RadicacionSGDEA(self._cliente, e.originales, e.catalogo, ParametrosRadicacion(self._usuario),
                                   motivos_bloqueo=motivos_bloqueo_desde_auditoria(e.auditoria), activos=self._activos)
        self._salida.empezar()
        previo = self.registro.apartar(caso_id, huella)
        caso.radicacion = ResultadoRadicacion.model_validate(previo["resultado"]) \
            if previo and previo["estado"] == RADICADO else None
        try:
            if caso.radicacion:
                self._salida.empezar(completando=True)
            for _ in range(_PASADAS_ADJUNTOS):
                caso.radicacion = conector.radicar(caso, solicitud)
                if not (caso.radicacion.exitoso and caso.radicacion.adjuntos_pendientes):
                    break
        except LlaveApagada:
            self.registro.anotar(caso_id, previo or {"estado": SIN_RADICAR, "resultado": {}, "numero": None,
                                                     "motivo": "El interruptor se apagó antes de radicar: no se creó ningún radicado."})
            raise
        except Exception:
            self.registro.anotar(caso_id, _anotacion(caso.radicacion) if caso.radicacion and caso.radicacion.exitoso
                                 else {"estado": POR_VERIFICAR, "resultado": {}, "numero": None})
            raise
        finally:
            self._salida.terminar()
        if caso.radicacion.exitoso and caso.radicacion.anexos_incluidos is None:
            caso.radicacion = caso.radicacion.model_copy(update={"anexos_incluidos": [a.id for a in solicitud.anexos]})
        return self.registro.anotar(caso_id, {**_anotacion(caso.radicacion), "corregidos": corregidos,
                                              "decision": _decision(decision, ia_no_corresponde(caso, self._activos))})


def _decision(d: DecisionPersona, no_corresponde: bool) -> dict[str, Any]:
    return {"persona": d.actor, "decision": "radicar", "tipo_gestion": d.tipo_gestion.value, "subtipo": d.subtipo,
            "ia_tipo_gestion": d.ia_tipo_gestion.value if d.ia_tipo_gestion else None, "ia_subtipo": d.ia_subtipo,
            "ia_no_corresponde": no_corresponde}


def _anotacion(r: ResultadoRadicacion) -> dict[str, Any]:
    estado = RADICADO if r.exitoso and r.numero_radicado else \
        POR_VERIFICAR if r.desenlace in (Desenlace.POR_VERIFICAR, Desenlace.RADICACION_AMBIGUA) else SIN_RADICAR
    return {"estado": estado, "numero": r.numero_radicado, "resultado": r.model_dump(mode="json")}
