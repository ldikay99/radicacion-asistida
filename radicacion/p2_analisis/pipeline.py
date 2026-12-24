from __future__ import annotations

import hashlib
import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import timedelta
from typing import Any

from radicacion.campos import clave_documento, separar_tipo
from radicacion.campos.documentos import NIT
from radicacion.campos.personas import a_una_edicion
from radicacion.campos.sgdea import documento_busqueda
from radicacion.campos.reenvios import remitente_confiable
from radicacion.config import Config
from radicacion.dominio.modelos import (
    Canal,
    Caso,
    CierreSinRadicar,
    DatoExtraido,
    DecisionPersona,
    Desenlace,
    EstadoConciliacion,
    EstadoLecturaAnexo,
    EstadoSolicitud,
    EventoAuditoria,
    Fragmento,
    MotivoRevision,
    OrigenDecision,
    PertinenciaReclasificacion,
    ResultadoRadicacion,
    ResultadoValidacion,
    Solicitud,
    SugerenciaIA,
    TipoGestion,
    ahora,
    nuevo_id,
    referencia_solicitud,
)
from radicacion.p2_analisis import conciliacion
from radicacion.p2_analisis import radicador as formulario_radicador
from radicacion.p2_analisis.casos import ConflictoVersion, RegistroCasos, transicion
from radicacion.p2_analisis.confianza import (
    SIN_ESPERA,
    causa_documento,
    como_respuesta_automatica,
    motivos_radicador,
    no_corresponde_al_area,
    subtipo_sin_uso,
)
from radicacion.p2_analisis.contraste import PRECEDENTES
from radicacion.p2_analisis.fuentes import FuenteInstitucional
from radicacion.p2_analisis.radicacion import (
    cerrado_sin_radicar,
    en_curso,
    envio_pendiente,
    por_verificar,
    radicar,
    trabajo_pendiente,
    ya_radicado,
)
from radicacion.p2_analisis.reclasificacion import avisar_radicado_por_correo, proponer, tramites
from radicacion.p2_analisis.recuperacion import Contexto, armar_contexto
from radicacion.p2_analisis.sugerencia import sugerir
from radicacion.p2_analisis.validacion import EntradaValidacion, Topes, Validador
from radicacion.p2_analisis.verificacion import VerificacionExterna
from radicacion.parametros import Parametros, ParametrosFijos
from radicacion.puertos import (
    ORIGINALES_NO_DISPONIBLES,
    BaseConocimiento,
    EjemploClasificacion,
    EjemplosClasificacion,
    FormularioValidacion,
    ProveedorIA,
    RadicadosFormularioWeb,
    RegistroAuditoria,
    SistemaRadicacion,
)
from radicacion.reglas.catalogo import Catalogo, cargar_catalogo
from radicacion.reglas.motor import MotorReglas
from radicacion.seguridad import enmascarar
from radicacion.seguridad.urls import extraer_urls
from radicacion.transversal import avance
from radicacion.transversal.auditoria import registrar_en_log
from radicacion.transversal.resiliencia import causa_de_falla, es_falla_transitoria

log = logging.getLogger(__name__)

ALERTA_ERROR_CASO = "RAD-P2-ERROR-CASO"
RECLAMO_CASO = timedelta(seconds=900)
ESPERA_PRECARGA_S = 20.0
FALLAS_IA_DEL_CASO = 3
ALERTA_FORMULARIO = "RAD-FORMULARIO-NO-ENVIADO"
ALERTA_FORMULARIO_AGOTADO = "RAD-FORMULARIO-AGOTADO"
OBSERVACION_OTRA_PERSONA = "complemento_de_otra_persona"
_CAMPOS_DE_IDENTIDAD = frozenset({"documento_afectado", "documento_remitente"})
_CLAVES_SIN_ENMASCARAR = {"numero_radicado", "regla_aplicada", "codigo_oficina", "radicados_web"}
OBS_RADICADO_WEB = "radicado_web"
EN_FORMULARIO = frozenset({EstadoSolicitud.ENVIADA_FORMULARIO, EstadoSolicitud.ESPERANDO_DOCUMENTO})
CAUSA_CIERRE = MotivoRevision.NO_CORRESPONDE_AL_AREA.value
_MOTIVO_POR_DESENLACE = {Desenlace.RECHAZO_DATO: MotivoRevision.RECHAZO_DATO_SGDEA,
                         Desenlace.RADICACION_AMBIGUA: MotivoRevision.RADICACION_AMBIGUA}


def _motivo_por_desenlace(r: ResultadoRadicacion) -> MotivoRevision | None:
    if r.desenlace == Desenlace.RECHAZO_DATO and r.rechazos and \
            all(x.motivo in ORIGINALES_NO_DISPONIBLES for x in r.rechazos):
        return MotivoRevision.ANEXO_ORIGINAL_NO_DISPONIBLE
    return _MOTIVO_POR_DESENLACE.get(r.desenlace)


class NoPermitido(RuntimeError):

    @property
    def motivo(self) -> str:
        return str(self)


class CierreNoPermitido(NoPermitido):
    """El caso no está en manos del radicador (radicado, en envío, propuesta o en proceso): no se cierra."""


class ProyectoAnalisis:
    """Orquesta P2 para una solicitud. Toda la infraestructura entra por puertos."""

    def __init__(self, cfg: Config, kb: BaseConocimiento, ia: ProveedorIA, formulario: FormularioValidacion,
                 sgdea: SistemaRadicacion, fuente: FuenteInstitucional, auditoria: RegistroAuditoria,
                 motor: MotorReglas, catalogo: Catalogo | None = None, topes: Topes | None = None,
                 parametros: Parametros | None = None, *, leer_radicado_final: bool = False,
                 proceso: str | None = None, ejemplos: EjemplosClasificacion | None = None,
                 verificacion: VerificacionExterna | None = None,
                 reclasificaciones: EjemplosClasificacion | None = None,
                 radicados_web: RadicadosFormularioWeb | None = None) -> None:
        self._cfg = cfg
        self._activos = cfg.tipos_activos
        self._parametros = parametros or Parametros(ParametrosFijos())
        self._kb = kb
        self._ia = ia
        self._formulario = formulario
        self._sgdea = sgdea
        self._auditoria = auditoria
        self._motor = motor
        self._catalogo = catalogo or cargar_catalogo(cfg.dir_catalogos)
        self._validador = Validador(kb, self._catalogo, fuente, topes, verificacion=verificacion,
                                    al_verificar=self._auditar_verificacion)
        self._leer_radicado_final = leer_radicado_final
        self._ejemplos = ejemplos
        self._seudonimizar = None
        self._reclasificaciones = reclasificaciones
        self._seudonimizar_reclasificaciones = None
        self._radicados_web = radicados_web
        self.casos = RegistroCasos(kb, proceso or nuevo_id("p2"), RECLAMO_CASO)
        self.reintentar_sin_ia = False
        self._respuestas_ia = 0
        self._sin_ia: dict[str, set[int]] = {}

    @property
    def parametros(self) -> Parametros:
        return self._parametros

    @property
    def formulario_configurado(self) -> bool:
        return self._formulario.configurado

    def analizar(self, solicitud_id: str, lectura_version: int | None = None) -> Caso | None:
        previo = self.casos.reclamar(solicitud_id)
        if previo is None:
            self._auditar(solicitud_id, "p2.analisis", "caso_reclamado_por_otro")
            return self._kb.obtener_caso(solicitud_id)
        try:
            self._analizar(previo)
        except avance.Interrumpido:
            self.casos.liberar(solicitud_id)
            raise
        except Exception as error:
            if es_falla_transitoria(error):
                self.casos.liberar(solicitud_id)
                raise
            self._error_del_caso(solicitud_id, error)
        return self.casos.liberar(solicitud_id, lectura_version)

    def continuar(self, solicitud_id: str) -> Caso | None:
        """Retoma lo pendiente sin reevaluar ni llamar a la IA: radicación aplazada o por verificar."""
        if self._kb.obtener_caso(solicitud_id) is None:
            return None
        caso = self.casos.reclamar(solicitud_id)
        if caso is None:
            self._auditar(solicitud_id, "p2.analisis", "caso_reclamado_por_otro")
            return None
        try:
            self._continuar(caso)
        finally:
            caso = self.casos.liberar(solicitud_id)
        return caso

    def reanalizar(self, solicitud_id: str, actor: str) -> Caso | None:
        previo = self._kb.obtener_caso(solicitud_id)
        if previo is None and self._kb.obtener_solicitud(solicitud_id) is None:
            raise NoPermitido("caso_inexistente")
        if previo is not None and (cerrado_sin_radicar(previo) or _decidido(previo) or por_verificar(previo)):
            raise NoPermitido(f"estado_{previo.estado.value}")
        caso = self.casos.reclamar(solicitud_id)
        if caso is None:
            raise NoPermitido("caso_en_proceso")
        self._auditar(solicitud_id, "p2.analisis", "reanalisis_pedido", actor=actor)
        caso.huella_entrada = None
        try:
            self._analizar(caso)
        except avance.Interrumpido:
            self.casos.liberar(solicitud_id)
            raise
        except Exception as error:
            if es_falla_transitoria(error):
                self.casos.liberar(solicitud_id)
                raise
            self._error_del_caso(solicitud_id, error)
        return self.casos.liberar(solicitud_id)

    def radicar_confirmado(self, solicitud_id: str, actor: str, correcciones: dict[str, str | None],
                           tipo_solicitud: str | None = None, tipo_gestion: TipoGestion | None = None) -> Caso:
        from radicacion.p2_analisis import correcciones as reglas_correccion

        previo = self._kb.obtener_caso(solicitud_id)
        if previo is None:
            raise NoPermitido("caso_inexistente")
        if ya_radicado(previo):
            return previo
        _exigir_confirmable(previo)
        validas = reglas_correccion.validar(correcciones, previo)
        self._decision_persona(previo, actor, tipo_solicitud, tipo_gestion)
        if not self._parametros.vigente("radicar_activo"):
            raise NoPermitido("radicacion_apagada")
        caso = self.casos.reclamar(solicitud_id)
        if caso is None:
            raise NoPermitido("caso_en_proceso")
        try:
            if ya_radicado(caso):
                return caso
            _exigir_confirmable(caso)
            solicitud = self._solicitud(solicitud_id)
            corregidos = reglas_correccion.aplicar(caso, validas)
            faltan = sorted(c.campo for c in caso.validacion.campos if c.obligatorio and not c.valor)
            if faltan:
                raise NoPermitido("faltan_datos:" + ",".join(faltan))
            caso.decision_persona = self._decision_persona(caso, actor, tipo_solicitud, tipo_gestion)
            tipo, subtipo = formulario_radicador.clasificacion_final(caso)
            datos = {**formulario_radicador.datos_finales(caso),
                     **{c.campo: c.valor for c in caso.validacion.campos if c.campo in corregidos and c.valor}}
            caso.asignacion = self._motor.asignar(tipo, subtipo, datos, self._texto_para_reglas(solicitud_id))
            caso.origen_decision = OrigenDecision.RADICADOR
            if caso.radicacion is not None and caso.radicacion.desenlace == Desenlace.RECHAZO_DATO:
                caso.radicacion = None
            caso.conciliacion = None
            caso.proximo_envio_formulario = None
            transicion(caso, EstadoSolicitud.ASIGNADA)
            self.casos.guardar(caso)
            d = caso.decision_persona
            self._auditar(solicitud_id, "p2.radicador", "radicacion_confirmada", actor=actor, corregidos=corregidos,
                          regla_aplicada=caso.asignacion.regla_aplicada, codigo_oficina=caso.asignacion.codigo_oficina,
                          tipo_gestion=d.tipo_gestion.value, subtipo=d.subtipo,
                          ia_tipo_gestion=d.ia_tipo_gestion.value if d.ia_tipo_gestion else None,
                          ia_subtipo=d.ia_subtipo,
                          ia_no_corresponde=formulario_radicador.ia_no_corresponde(caso, self._activos),
                          decision="radicar")
            caso = self._radicar(caso, solicitud)
        except ConflictoVersion:
            raise NoPermitido("caso_en_proceso") from None
        finally:
            caso = self.casos.liberar(solicitud_id) or caso
        return caso

    def _analizar(self, previo: Caso) -> Caso:
        solicitud_id = previo.solicitud_id
        if cerrado_sin_radicar(previo):
            self._auditar(solicitud_id, "p2.analisis", "omitido_cerrado_sin_radicar")
            return previo
        if _decidido(previo):
            return self._continuar(previo)
        fragmentos = self._kb.fragmentos(solicitud_id)
        solicitud = self._solicitud(solicitud_id)
        huella = _huella(solicitud, fragmentos, self._kb.datos(solicitud_id), self._kb.lectura_completa(solicitud_id))
        if previo.huella_entrada == huella:
            self._auditar(solicitud_id, "p2.analisis", "reevaluacion_omitida", motivo="sin_informacion_nueva")
            return previo
        contexto = armar_contexto(self._kb, solicitud_id, self._catalogo, self._cfg)
        reevaluacion = previo.huella_entrada is not None
        self._auditar(solicitud_id, "p2.recuperacion", "contexto_armado", fragmentos=len(contexto.fragmentos),
                      datos_p1=len(contexto.datos_p1), lectura_completa=contexto.lectura_completa,
                      reevaluacion=reevaluacion)
        caso = self._evaluar(solicitud, contexto, fragmentos, previo)
        caso.huella_entrada = huella
        try:
            if solicitud.canal == Canal.RECLASIFICACION_PQRD:
                return self._proponer(caso, solicitud)
            if caso.origen_decision == OrigenDecision.AUTOMATICA and not _en_formulario(previo):
                return self._asignar_y_radicar(caso, solicitud)
            caso.origen_decision = OrigenDecision.RADICADOR
            return self._enviar_a_radicador(caso, solicitud, contexto.lectura_completa)
        except ConflictoVersion:
            return self._tras_conflicto(solicitud_id, caso)

    def _evaluar(self, solicitud: Solicitud, contexto: Contexto, fragmentos: list[Fragmento], previo: Caso) -> Caso:
        solicitud_id = solicitud.id
        # Lo que la fuente puede responder sin la IA se consulta mientras la IA responde; la validación lo halla en caché.
        hilo = ThreadPoolExecutor(max_workers=1, thread_name_prefix="precarga")
        precarga = hilo.submit(avance.enlazar(self._precargar), solicitud_id, contexto.datos_p1)
        try:
            sugerencia, ia_no_disponible = self._sugerir(solicitud, contexto)
        finally:
            hilo.shutdown(wait=False)
        if solicitud.respuesta_automatica and not solicitud.duplicado_de:
            sugerencia = como_respuesta_automatica(sugerencia, solicitud.respuesta_automatica)
            self._auditar(solicitud_id, "p2.sugerencia", "respuesta_automatica",
                          encabezado=solicitud.respuesta_automatica)
        wait([precarga], timeout=ESPERA_PRECARGA_S)
        validacion = self._validador.validar(EntradaValidacion(
            solicitud_id=solicitud_id, sugerencia=sugerencia, datos_p1=contexto.datos_p1,
            lectura_completa=contexto.lectura_completa))
        avance.emitir("datos", campos=[
            {"campo": c.campo, "valor": c.valor, "confianza": c.confianza, "fuente": c.fuente,
             "documento": c.evidencia.documento_nombre if c.evidencia else None,
             "pagina": c.evidencia.pagina if c.evidencia else None} for c in validacion.campos if c.valor])
        self._auditar(solicitud_id, "p2.validacion", "validada", valido=validacion.valido,
                      confianza_ajustada=validacion.confianza_ajustada,
                      datos_verificados=[d.campo for d in validacion.datos_verificados],
                      fuentes={c.campo: c.fuente for c in validacion.campos if c.fuente},
                      confianza_campos={c.campo: c.confianza for c in validacion.campos if c.valor},
                      datos_pendientes=validacion.datos_pendientes, observaciones=validacion.observaciones)
        motivos = motivos_radicador(validacion, sugerencia, self._parametros,
                                    _hallazgos_seguridad(solicitud, fragmentos),
                                    duplicado=bool(solicitud.duplicado_de), ia_no_disponible=ia_no_disponible,
                                    activos=self._activos)
        if documentos_solo_por_enlace(solicitud) and MotivoRevision.DOCUMENTOS_SOLO_POR_ENLACE.value not in motivos:
            motivos.append(MotivoRevision.DOCUMENTOS_SOLO_POR_ENLACE.value)
        if anexos_sin_lectura_completa(solicitud):
            motivos.append(MotivoRevision.ANEXO_SIN_LECTURA_COMPLETA.value)
        if solicitud.hilo_cerrado:
            motivos.append(MotivoRevision.HILO_CERRADO_SIN_RADICAR.value)
        motivos += [m for m in self._cruce_formulario_web(solicitud, validacion, sugerencia) if m not in motivos]
        if solicitud.hilo_ajeno:
            motivos.append(MotivoRevision.HILO_DE_OTRO_REMITENTE.value)
        if not remitente_confiable(solicitud.remitente, solicitud.autenticacion_remitente):
            motivos.append(MotivoRevision.REMITENTE_NO_AUTENTICADO.value)
        cambiados = _identidad_cambiada(previo, validacion)
        if cambiados:
            motivos.append(MotivoRevision.IDENTIDAD_CAMBIADA.value)
            self._auditar(solicitud_id, "p2.validacion", "identidad_cambiada", campos=cambiados)
        origen = OrigenDecision.RADICADOR if motivos else OrigenDecision.AUTOMATICA
        self._auditar(solicitud_id, "p2.confianza", origen.value, umbral=self._parametros.umbral_confianza,
                      minimo_dato=self._parametros.minimo_dato,
                      confianza_ajustada=validacion.confianza_ajustada, motivos=motivos)
        return previo.model_copy(deep=True, update={"sugerencia": sugerencia, "validacion": validacion,
                                                    "origen_decision": origen, "motivos_revision": motivos,
                                                    "decision_persona": None})

    def _cruce_formulario_web(self, solicitud: Solicitud, validacion: ResultadoValidacion,
                              sugerencia: SugerenciaIA | None) -> list[str]:
        if solicitud.canal != Canal.CORREO or solicitud.duplicado_de:
            return []
        valores = {c.campo: c.valor for c in validacion.campos if c.valor}
        documento = valores.get("documento_afectado")
        clave = documento_busqueda(documento, valores.get("tipo_documento_afectado")) if documento else ""
        tipo_solicitud = self._codigo_tipo_solicitud(sugerencia)
        # Sin tipo de solicitud de Medicina Laboral el caso no se radica solo ni se puede comparar el pedido.
        if not clave or tipo_solicitud is None:
            return []
        if self._radicados_web is None:
            self._auditar(solicitud.id, "p2.duplicados", "formulario_web_sin_consultar", motivo="replica_no_configurada")
            return []
        try:
            encontrados = self._radicados_web.del_afectado(clave, solicitud.recibido_en, tipo_solicitud)
        except Exception as error:  # noqa: BLE001 - el análisis sigue; sin el cruce no se radica solo
            log.warning("radicados del formulario web no disponibles solicitud=%s error=%s", solicitud.id,
                        type(error).__name__)
            self._auditar(solicitud.id, "p2.duplicados", "formulario_web_no_disponible", error=type(error).__name__)
            return [MotivoRevision.FUENTE_NO_DISPONIBLE.value]
        numeros = [r.numero for r in encontrados]
        self._auditar(solicitud.id, "p2.duplicados", "formulario_web_consultado", radicados_web=numeros,
                      tipo_solicitud=tipo_solicitud)
        if not numeros:
            return []
        validacion.observaciones.extend(f"{OBS_RADICADO_WEB}:{n}" for n in numeros)
        return [MotivoRevision.DUPLICADO.value]

    def _codigo_tipo_solicitud(self, sugerencia: SugerenciaIA | None) -> int | None:
        definicion = self._catalogo.tipo(sugerencia.tipo_gestion) if sugerencia else None
        subtipo = definicion.subtipos.get(sugerencia.subtipo) if definicion and sugerencia.subtipo else None
        return subtipo.codigo_sgdea if subtipo else None

    def _precargar(self, solicitud_id: str, datos_p1: list[DatoExtraido]) -> None:
        try:
            self._validador.precargar(solicitud_id, datos_p1)
        except Exception as error:  # noqa: BLE001 - sin precarga, la validación consulta por su cuenta
            log.warning("precarga de la fuente fallida solicitud=%s error=%s", solicitud_id, type(error).__name__)

    def _sugerir(self, solicitud: Solicitud, contexto: Contexto) -> tuple[SugerenciaIA | None, bool]:
        nombre = getattr(self._ia, "nombre", "ia")
        solicitud_id = solicitud.id
        if solicitud.duplicado_de:
            self._auditar(solicitud_id, "p2.sugerencia", "omitida_duplicado", duplicado_de=solicitud.duplicado_de)
            return None, False
        try:
            sugerencia = sugerir(self._ia, contexto, self._catalogo, ejemplos=lambda: self._parecidos(solicitud),
                                 en_el_pedido=self._cfg.ejemplos_clasificacion_k)
        except Exception as error:
            causa = causa_de_falla(error)
            log.warning("fallo IA solicitud=%s causa=%s error=%s", solicitud_id, causa, type(error).__name__)
            self._auditar(solicitud_id, "p2.sugerencia", "falla_ia", actor="ia", proveedor=nombre, causa=causa,
                          error=type(error).__name__)
            if self.reintentar_sin_ia and es_falla_transitoria(error) and not self._falla_solo_este(solicitud_id):
                raise
            return None, True
        self._respuestas_ia += 1
        self._sin_ia.pop(solicitud_id, None)
        if sugerencia is None:
            self._auditar(solicitud_id, "p2.sugerencia", "descartada_formato", actor="ia", proveedor=nombre)
            return None, False
        self._auditar(solicitud_id, "p2.sugerencia", "recibida", actor="ia", proveedor=nombre,
                      tipo_gestion=sugerencia.tipo_gestion.value, subtipo=sugerencia.subtipo,
                      confianza_ia=sugerencia.confianza, datos=[d.campo for d in sugerencia.datos])
        return sugerencia, False

    def _falla_solo_este(self, solicitud_id: str) -> bool:
        """La IA siguió respondiendo a otros casos entre las fallas de este: no es una caída, lo ve una persona."""
        momentos = self._sin_ia.setdefault(solicitud_id, set())
        momentos.add(self._respuestas_ia)
        return len(momentos) > FALLAS_IA_DEL_CASO

    def _parecidos(self, solicitud: Solicitud) -> list[EjemploClasificacion]:
        """Radicados históricos parecidos para la clasificación (sin índice, ninguno)."""
        if self._ejemplos is None:
            return []
        from radicacion.base_conocimiento.ejemplos import Seudonimizador, texto_de_consulta

        if self._seudonimizar is None:
            lexico = getattr(self._ejemplos, "lexico", None)
            self._seudonimizar = Seudonimizador(lexico() if callable(lexico) else ())
        try:
            ejemplos = self._ejemplos.parecidos(texto_de_consulta(solicitud, self._seudonimizar),
                                                max(PRECEDENTES, self._cfg.ejemplos_clasificacion_k))
        except Exception as error:  # noqa: BLE001 - sin ejemplos, la clasificación sigue
            log.warning("ejemplos de clasificacion no disponibles solicitud=%s error=%s", solicitud.id,
                        type(error).__name__)
            self._auditar(solicitud.id, "p2.sugerencia", "ejemplos_no_disponibles", error=type(error).__name__)
            return []
        self._auditar(solicitud.id, "p2.sugerencia", "ejemplos_recuperados", cantidad=len(ejemplos),
                      subtipos=[e.subtipo for e in ejemplos])
        return ejemplos

    def _pertinencia(self, solicitud: Solicitud) -> PertinenciaReclasificacion | None:
        from radicacion.base_conocimiento.ejemplos import Seudonimizador
        from radicacion.p2_analisis import pertinencia

        ejemplos: list[EjemploClasificacion] = []
        try:
            if self._reclasificaciones is not None:
                if self._seudonimizar_reclasificaciones is None:
                    lexico = getattr(self._reclasificaciones, "lexico", None)
                    self._seudonimizar_reclasificaciones = Seudonimizador(lexico() if callable(lexico) else ())
                ejemplos = pertinencia.parecidas(self._reclasificaciones, solicitud,
                                                 self._seudonimizar_reclasificaciones)
        except Exception as error:  # noqa: BLE001 - sin casos parecidos decide solo con los criterios
            log.warning("reclasificaciones parecidas no disponibles solicitud=%s error=%s", solicitud.id,
                        type(error).__name__)
        try:
            resultado = pertinencia.evaluar(self._ia, solicitud, ejemplos, tramites(self._catalogo))
        except Exception as error:  # noqa: BLE001 - sin IA la propuesta queda en aprobar, por confirmar
            log.warning("pertinencia no disponible solicitud=%s error=%s", solicitud.id, type(error).__name__)
            return None
        self._auditar(solicitud.id, "p2.reclasificacion", "pertinencia", corresponde=resultado.corresponde,
                      confianza=resultado.confianza, parecidas=resultado.parecidas,
                      parecidas_rechazadas=resultado.parecidas_rechazadas)
        return resultado

    def _proponer(self, caso: Caso, solicitud: Solicitud) -> Caso:
        # Nunca se radica ni se publica: el radicador aprueba o rechaza la reclasificación en SGDEA.
        caso.propuesta = proponer(caso, solicitud, self._catalogo, self._pertinencia(solicitud),
                                  self._radicados_por_correo(solicitud))
        caso.origen_decision = OrigenDecision.RADICADOR
        if MotivoRevision.RECLASIFICACION_PQRD.value not in caso.motivos_revision:
            caso.motivos_revision.append(MotivoRevision.RECLASIFICACION_PQRD.value)
        transicion(caso, EstadoSolicitud.PROPUESTA)
        self.casos.guardar(caso)
        p = caso.propuesta
        self._auditar(caso.solicitud_id, "p2.reclasificacion", "propuesta", decision=p.decision.value,
                      numero_pqrd=p.numero_pqrd, duplicados=[r.numero for r in p.duplicados], correos=p.correos,
                      radicados_por_correo=p.radicados_por_correo, cambios=[c.campo for c in p.cambios],
                      completados=p.completados, faltantes=p.faltantes)
        return caso

    def avisar_reclasificaciones(self, correo: Solicitud, numero: str) -> None:
        for reclasificacion_id in avisar_radicado_por_correo(self._kb, self.casos, correo, numero):
            self._auditar(reclasificacion_id, "p2.reclasificacion", "propuesta_con_radicado_por_correo",
                          correo=correo.id, numero_radicado=numero)

    def _radicados_por_correo(self, solicitud: Solicitud) -> list[str]:
        numeros = []
        for correo_id in solicitud.reclasificacion.correos if solicitud.reclasificacion else []:
            caso = self._kb.obtener_caso(correo_id)
            if caso is not None and ya_radicado(caso) and caso.radicacion.numero_radicado:
                numeros.append(caso.radicacion.numero_radicado)
        return list(dict.fromkeys(numeros))

    def _enviar_a_radicador(self, caso: Caso, solicitud: Solicitud, lectura_completa: bool) -> Caso:
        causa = None
        if caso.validacion is not None and not SIN_ESPERA & set(caso.motivos_revision):
            causa = causa_documento(caso.validacion, caso.sugerencia, solicitud, lectura_completa)
        if causa is not None and causa.value not in caso.motivos_revision:
            caso.motivos_revision.append(causa.value)
        transicion(caso, EstadoSolicitud.ESPERANDO_DOCUMENTO if causa else EstadoSolicitud.ENVIADA_FORMULARIO)
        _envio_pendiente(caso)
        self.casos.guardar(caso)
        return self._publicar_formulario(caso, solicitud)

    def _publicar_formulario(self, caso: Caso, solicitud: Solicitud) -> Caso:
        if not self._formulario.configurado or cerrado_sin_radicar(caso):
            return caso
        referencia = referencia_solicitud(caso.solicitud_id)
        try:
            self._formulario.enviar(caso, solicitud, formulario_radicador.armar_resumen(
                caso, solicitud, self._catalogo, referencia, self._activos))
        except Exception as error:
            return self._envio_fallido(caso, error)
        momento = ahora()
        caso.formulario_enviado_en = momento
        caso.intentos_formulario = 0
        caso.proximo_envio_formulario = None
        caso.anexos_formulario = [a.id for a in solicitud.anexos]
        if caso.conciliacion is None or caso.conciliacion.estado != EstadoConciliacion.PENDIENTE:
            caso.conciliacion = conciliacion.pendiente(momento, self._cfg, OrigenDecision.RADICADOR)
        self.casos.guardar(caso)
        self._auditar(caso.solicitud_id, "p2.radicador", "enviado_formulario", motivos=list(caso.motivos_revision),
                      estado=caso.estado.value, version=caso.version)
        return caso

    def _envio_fallido(self, caso: Caso, error: Exception) -> Caso:
        cfg = self._cfg
        caso.intentos_formulario += 1
        agotado = caso.intentos_formulario >= cfg.formulario_max_intentos
        caso.proximo_envio_formulario = None if agotado else ahora() + conciliacion.espera(
            caso.intentos_formulario - 1, cfg.formulario_espera_inicial_s, cfg.formulario_espera_maxima_s)
        self.casos.guardar(caso)
        if agotado:
            log.error("formulario no enviado tras el maximo de intentos solicitud=%s intentos=%d error=%s",
                      caso.solicitud_id, caso.intentos_formulario, type(error).__name__,
                      extra={"alerta": ALERTA_FORMULARIO_AGOTADO, "solicitud_id": caso.solicitud_id})
        else:
            log.warning("formulario no enviado solicitud=%s intentos=%d error=%s", caso.solicitud_id,
                        caso.intentos_formulario, type(error).__name__,
                        extra={"alerta": ALERTA_FORMULARIO, "solicitud_id": caso.solicitud_id})
        self._auditar(caso.solicitud_id, "p2.radicador", "falla_envio_formulario", error=type(error).__name__,
                      intentos=caso.intentos_formulario, agotado=agotado)
        return caso

    def _asignar_y_radicar(self, caso: Caso, solicitud: Solicitud) -> Caso:
        tipo = formulario_radicador.clasificacion_final(caso)[0]
        if tipo not in self._activos and not ya_radicado(caso) and not por_verificar(caso):
            return self._flujo_no_activo(caso, solicitud, tipo)
        if caso.asignacion is None:
            tipo, subtipo = formulario_radicador.clasificacion_final(caso)
            caso.asignacion = self._motor.asignar(tipo, subtipo, formulario_radicador.datos_finales(caso),
                                                  self._texto_para_reglas(caso.solicitud_id))
            transicion(caso, EstadoSolicitud.ASIGNADA)
            self.casos.guardar(caso)
            self._auditar(caso.solicitud_id, "p2.asignacion", "asignada", regla_aplicada=caso.asignacion.regla_aplicada,
                          area=caso.asignacion.area, codigo_oficina=caso.asignacion.codigo_oficina,
                          detalle=caso.asignacion.detalle,
                          origen=caso.origen_decision.value if caso.origen_decision else None)
        if not trabajo_pendiente(caso):
            return caso
        return self._radicar(caso, solicitud)

    def _decision_persona(self, caso: Caso, actor: str, tipo_solicitud: str | None,
                          tipo_gestion: TipoGestion | None) -> DecisionPersona:
        try:
            return formulario_radicador.decision_persona(caso, actor, self._catalogo, tipo_solicitud, tipo_gestion)
        except formulario_radicador.EleccionNoValida as error:
            raise NoPermitido(str(error)) from None

    def _flujo_no_activo(self, caso: Caso, solicitud: Solicitud, tipo: TipoGestion) -> Caso:
        self._auditar(caso.solicitud_id, "p2.radicacion", "omitida_flujo_no_activo", tipo_gestion=tipo.value)
        causa = MotivoRevision.NO_CORRESPONDE_AL_AREA.value
        caso.motivos_revision = [causa, *(m for m in caso.motivos_revision if m != causa)]
        caso.origen_decision = OrigenDecision.RADICADOR
        return self._enviar_a_radicador(caso, solicitud, self._kb.lectura_completa(caso.solicitud_id))

    def _radicar(self, caso: Caso, solicitud: Solicitud) -> Caso:
        previo, estado_previo = caso.radicacion, caso.estado
        if envio_pendiente(caso):
            self._marcar_en_curso(caso)
        caso = radicar(caso, solicitud, self._sgdea)
        if caso.estado != estado_previo:
            caso.estado_desde = ahora()
        r = caso.radicacion
        recien_radicado = ya_radicado(caso) and not (previo and previo.exitoso and previo.numero_radicado)
        if recien_radicado:
            self._numero_recibido(caso)
        motivo = _motivo_por_desenlace(r) if r is not None and caso.estado == EstadoSolicitud.ENVIADA_FORMULARIO \
            else None
        if motivo is not None:
            caso.motivos_revision = [motivo.value]
            _envio_pendiente(caso)
        if ya_radicado(caso) and caso.conciliacion is None:
            momento = ahora()
            caso.conciliacion = conciliacion.pendiente(momento, self._cfg, OrigenDecision.AUTOMATICA) \
                if self._leer_radicado_final else conciliacion.por_respuesta(caso, momento)
        self.casos.guardar(caso)
        if recien_radicado:
            self.avisar_reclasificaciones(solicitud, r.numero_radicado)
        if r is None or r is previo:
            return caso
        self._auditar(caso.solicitud_id, "p2.radicacion", "radicada" if ya_radicado(caso) else "fallo_radicacion",
                      exitoso=r.exitoso, numero_radicado=r.numero_radicado, error=r.error,
                      desenlace=r.desenlace.value if r.desenlace else None, motivo=r.motivo,
                      rechazos=[c.model_dump() for c in r.rechazos], observaciones=list(r.observaciones),
                      adjuntos_pendientes=len(r.adjuntos_pendientes), intentos_adjuntos=r.intentos_adjuntos,
                      intentos_verificacion=r.intentos_verificacion)
        if motivo is not None:
            return self._publicar_formulario(caso, solicitud)
        return caso

    def _marcar_en_curso(self, caso: Caso) -> None:
        marcado = caso.model_copy(deep=True)
        marcado.radicacion = en_curso()
        transicion(marcado, EstadoSolicitud.APLAZADA)
        try:
            self.casos.guardar(marcado)
        except ConflictoVersion:
            raise
        except Exception as error:
            self._confirmar_marca(marcado, error)
        caso.version = marcado.version

    def _confirmar_marca(self, marcado: Caso, error: Exception) -> None:
        guardado = self._kb.obtener_caso(marcado.solicitud_id)
        version = guardado.version if guardado else 0
        if version == marcado.version and por_verificar(guardado) and \
                guardado.radicacion.motivo == marcado.radicacion.motivo:
            self._auditar(marcado.solicitud_id, "p2.radicacion", "marca_confirmada_al_releer",
                          error=type(error).__name__)
            return
        if version != marcado.version - 1:
            raise ConflictoVersion(marcado.solicitud_id) from error
        marcado.version = version
        self.casos.guardar(marcado)
        self._auditar(marcado.solicitud_id, "p2.radicacion", "marca_reescrita", error=type(error).__name__)

    def _numero_recibido(self, caso: Caso) -> None:
        r = caso.radicacion
        log.info("radicacion: numero recibido solicitud=%s numero=%s", caso.solicitud_id, r.numero_radicado,
                 extra={"solicitud_id": caso.solicitud_id, "numero_radicado": r.numero_radicado,
                        "id_sgdea": r.id_sgdea})
        self._auditar(caso.solicitud_id, "p2.radicacion", "radicado_recibido", numero_radicado=r.numero_radicado,
                      desenlace=r.desenlace.value if r.desenlace else None)

    def _continuar(self, caso: Caso) -> Caso:
        """Caso ya decidido o en el formulario: no se reevalúa. Se retoma lo pendiente con SGDEA."""
        try:
            if cerrado_sin_radicar(caso):
                return caso
            if ya_radicado(caso):
                caso = self._registrar_complemento(caso)
                if not caso.radicacion.adjuntos_pendientes:
                    self._auditar(caso.solicitud_id, "p2.analisis", "omitido_ya_radicado")
                    return caso
                return self._radicar(caso, self._solicitud(caso.solicitud_id))
            if caso.estado in EN_FORMULARIO:
                if _conciliada(caso):
                    if caso.proximo_envio_formulario is not None:
                        caso.proximo_envio_formulario = None
                        self.casos.guardar(caso)
                        self._auditar(caso.solicitud_id, "p2.radicador", "envio_formulario_omitido",
                                      motivo="conciliado")
                    return caso
                if caso.formulario_enviado_en is None and _envio_vencido(caso):
                    return self._publicar_formulario(caso, self._solicitud(caso.solicitud_id))
                return caso
            if caso.asignacion is None:
                return caso
            return self._asignar_y_radicar(caso, self._solicitud(caso.solicitud_id))
        except ConflictoVersion:
            return self._tras_conflicto(caso.solicitud_id, caso)

    def cerrar_sin_radicar(self, solicitud_id: str, actor: str = "radicador", categoria: str | None = None,
                           motivo: str | None = None) -> Caso:
        """El radicador confirma que no corresponde a ML: estado final, la causa en la auditoría y nada al gestor."""
        previo = self._kb.obtener_caso(solicitud_id)
        if previo is None:
            raise CierreNoPermitido("caso_inexistente")
        if cerrado_sin_radicar(previo):
            return previo
        tipo, subtipo = self._categoria_cierre(previo, categoria)
        caso = self.casos.reclamar(solicitud_id)
        if caso is None:
            raise CierreNoPermitido("caso_en_proceso")
        try:
            if caso.estado not in EN_FORMULARIO or ya_radicado(caso) or _conciliada(caso):
                raise CierreNoPermitido(f"estado_{caso.estado.value}")
            anterior = caso.estado
            conciliacion_pendiente = caso.conciliacion is not None
            caso.cierre = CierreSinRadicar(causa=CAUSA_CIERRE, tipo_gestion=tipo, subtipo=subtipo, actor=actor,
                                           estado_previo=anterior)
            transicion(caso, EstadoSolicitud.CERRADA_SIN_RADICAR)
            caso.proximo_envio_formulario = None
            caso.conciliacion = None
            self.casos.guardar(caso)
        finally:
            caso = self.casos.liberar(solicitud_id) or caso
        self._auditar(solicitud_id, "p2.radicador", "cerrada_sin_radicar", actor=actor, causa=CAUSA_CIERRE,
                      tipo_gestion=tipo.value if tipo else None, subtipo=subtipo, estado_previo=anterior.value,
                      conciliacion_cancelada=conciliacion_pendiente, **({"motivo": motivo} if motivo else {}))
        return caso

    def _categoria_cierre(self, caso: Caso, categoria: str | None) -> tuple[TipoGestion | None, str | None]:
        if categoria is not None:
            opciones = self._catalogo.no_corresponde.subtipos if self._catalogo.no_corresponde else {}
            if categoria not in opciones:
                raise CierreNoPermitido("categoria_desconocida")
            return TipoGestion.NO_CORRESPONDE, categoria
        s = caso.sugerencia
        return (s.tipo_gestion, s.subtipo) if no_corresponde_al_area(s, self._activos) or subtipo_sin_uso(s) \
            else (None, None)

    def _registrar_complemento(self, caso: Caso) -> Caso:
        r = caso.radicacion
        if r is None or r.anexos_incluidos is None:
            return caso
        incluidos = set(r.anexos_incluidos)
        nuevos = [a for a in self._solicitud(caso.solicitud_id).anexos if a.id not in incluidos]
        if not nuevos:
            return caso
        subir = [a.id for a in nuevos if not a.bloqueado and not a.id_sgdea]
        cuarentena = [a.id for a in nuevos if a.bloqueado]
        observaciones = [*r.observaciones, f"complemento:{len(nuevos)}"]
        de_otra_persona = self._de_otra_persona(caso, set(subir))
        if de_otra_persona:
            subir = [a for a in subir if a not in de_otra_persona]
            observaciones.append(f"{OBSERVACION_OTRA_PERSONA}:{len(de_otra_persona)}")
            log.warning("complemento retenido: trae el documento de otra persona solicitud=%s anexos=%d",
                        caso.solicitud_id, len(de_otra_persona),
                        extra={"alerta": conciliacion.ALERTA_RETENIDOS, "solicitud_id": caso.solicitud_id})
        if subir and conciliacion.asociacion_sin_marca(caso):
            observaciones.append(f"{conciliacion.OBSERVACION_RETENIDO}:{len(subir)}")
            log.warning("complemento retenido: radicado asociado sin marca solicitud=%s anexos=%d", caso.solicitud_id,
                        len(subir), extra={"alerta": conciliacion.ALERTA_RETENIDOS, "solicitud_id": caso.solicitud_id})
            subir = []
        pendientes = list(dict.fromkeys([*r.adjuntos_pendientes, *subir]))
        if cuarentena:
            observaciones.append(f"complemento_en_cuarentena:{len(cuarentena)}")
        caso.radicacion = r.model_copy(update={
            "anexos_incluidos": [*r.anexos_incluidos, *(a.id for a in nuevos)], "adjuntos_pendientes": pendientes,
            "intentos_adjuntos": 0 if subir else r.intentos_adjuntos,
            "motivo": "adjuntos_pendientes" if pendientes else r.motivo, "observaciones": observaciones})
        self.casos.guardar(caso)
        self._auditar(caso.solicitud_id, "p2.radicacion", "complemento_registrado", numero_radicado=r.numero_radicado,
                      anexos=[a.id for a in nuevos], por_subir=len(subir), en_cuarentena=cuarentena,
                      de_otra_persona=sorted(de_otra_persona))
        return caso

    def _de_otra_persona(self, caso: Caso, anexos: set[str]) -> set[str]:
        """Anexos nuevos con el documento de alguien que no es el afectado ni quien envía: los confirma una persona."""
        if not anexos:
            return set()
        valores = [c.valor for c in (caso.validacion.campos if caso.validacion else [])
                   if c.campo in _CAMPOS_DE_IDENTIDAD and c.valor]
        if caso.conciliacion is not None:
            valores += [v for k, v in caso.conciliacion.valores_finales.items() if k in _CAMPOS_DE_IDENTIDAD and v]
        propios = {clave_documento(v) for v in valores}
        documento_de = {f.id: f.documento_id.split(":", 1)[0] for f in self._kb.fragmentos(caso.solicitud_id)}
        otros: set[str] = set()
        for dato in self._kb.datos(caso.solicitud_id):
            anexo = documento_de.get(dato.evidencia.fragmento_id)
            tipo, numero = separar_tipo(dato.valor)
            clave = clave_documento(numero)
            if anexo not in anexos or dato.campo != "documento_identidad" or tipo == NIT or len(clave) < 5:
                continue
            if not any(clave == p or a_una_edicion(clave, p) for p in propios):
                otros.add(anexo)
        return otros

    def _tras_conflicto(self, solicitud_id: str, caso: Caso) -> Caso:
        self._auditar(solicitud_id, "p2.analisis", "conflicto_version", version=caso.version)
        return self._kb.obtener_caso(solicitud_id) or caso

    def _error_del_caso(self, solicitud_id: str, error: Exception) -> None:
        log.error("analisis: error del caso solicitud=%s error=%s", solicitud_id, type(error).__name__,
                  exc_info=True, extra={"alerta": ALERTA_ERROR_CASO, "solicitud_id": solicitud_id})
        self._auditar(solicitud_id, "p2.analisis", "error_del_caso", error=type(error).__name__)
        caso = self._kb.obtener_caso(solicitud_id)
        if caso is None or por_verificar(caso) or ya_radicado(caso) or cerrado_sin_radicar(caso):
            return
        transicion(caso, EstadoSolicitud.ERROR)
        caso.motivos_revision = [MotivoRevision.ERROR_ANALISIS.value]
        try:
            self.casos.guardar(caso)
        except ConflictoVersion:
            log.info("analisis: el caso cambio antes de marcar el error solicitud=%s", solicitud_id)

    def _solicitud(self, solicitud_id: str) -> Solicitud:
        solicitud = self._kb.obtener_solicitud(solicitud_id)
        if solicitud is None:
            raise LookupError("solicitud no registrada en la base de conocimiento")
        return solicitud

    def _texto_para_reglas(self, solicitud_id: str) -> str:
        """Texto para las palabras de grupo de ML. Los fragmentos sospechosos no influyen en la asignación."""
        return "\n".join(f.texto for f in self._kb.fragmentos(solicitud_id) if not f.sospechoso)

    def _auditar_verificacion(self, solicitud_id: str, consultas: list[dict]) -> None:
        self._auditar(solicitud_id, "p2.verificacion", "registros_publicos", consultas=consultas)

    def _auditar(self, solicitud_id: str, etapa: str, accion: str, actor: str = "sistema", **detalle: Any) -> None:
        evento = EventoAuditoria(solicitud_id=solicitud_id, etapa=etapa, accion=accion, actor=actor,
                                 detalle={k: _sin_pii(k, v) for k, v in detalle.items()})
        self._auditoria.registrar(evento)
        registrar_en_log(evento)
        avance.emitir("paso", solicitud_id=solicitud_id, etapa=etapa, accion=accion, detalle=evento.detalle)


_ENLACE_A_DOCUMENTOS = re.compile(r"ver contenido|haga cl[ií]c|hacer cl[ií]c|dar cl[ií]c|click|enlace|link|descarg"
                                  r"|consultar (?:el )?radicado", re.IGNORECASE)
_LEGIBLES = frozenset({EstadoLecturaAnexo.LEIDO, EstadoLecturaAnexo.INCOMPLETO})
_SIN_LECTURA_COMPLETA = frozenset({EstadoLecturaAnexo.INCOMPLETO, EstadoLecturaAnexo.PROTEGIDO,
                                   EstadoLecturaAnexo.DANADO, EstadoLecturaAnexo.NO_SOPORTADO,
                                   EstadoLecturaAnexo.ERROR})


def anexos_sin_lectura_completa(solicitud: Solicitud) -> list[str]:
    return [a.id for a in solicitud.anexos if not a.bloqueado and a.lectura in _SIN_LECTURA_COMPLETA]


def documentos_solo_por_enlace(solicitud: Solicitud) -> bool:
    if any(not a.bloqueado and (a.lectura is None or a.lectura in _LEGIBLES) for a in solicitud.anexos):
        return False
    texto = f"{solicitud.asunto or ''}\n{solicitud.cuerpo or ''}"
    return bool(_ENLACE_A_DOCUMENTOS.search(texto)) and (bool(extraer_urls(texto)) or "ver contenido" in texto.lower())


def _identidad_cambiada(previo: Caso, validacion: ResultadoValidacion) -> list[str]:
    if previo.validacion is None:
        return []
    antes = {c.campo: c.valor for c in previo.validacion.campos if c.campo in _CAMPOS_DE_IDENTIDAD and c.valor}
    ahora_ = {c.campo: c for c in validacion.campos if c.campo in _CAMPOS_DE_IDENTIDAD}
    cambiados = []
    for campo, valor in antes.items():
        nuevo = ahora_.get(campo)
        if nuevo is None or not nuevo.valor or clave_documento(nuevo.valor) == clave_documento(valor):
            continue
        cambiados.append(campo)
        nuevo.opciones = list(dict.fromkeys([nuevo.valor, valor, *nuevo.opciones]))
    return cambiados


def _exigir_confirmable(caso: Caso) -> None:
    if cerrado_sin_radicar(caso):
        raise NoPermitido("estado_cerrada_sin_radicar")
    r = caso.radicacion
    if por_verificar(caso) or (r is not None and r.desenlace == Desenlace.RADICACION_AMBIGUA):
        raise NoPermitido("por_verificar")
    if _conciliada(caso):
        raise NoPermitido("ya_conciliado")
    if caso.estado not in EN_FORMULARIO or caso.validacion is None:
        raise NoPermitido(f"estado_{caso.estado.value}")


def _decidido(caso: Caso) -> bool:
    return ya_radicado(caso) or caso.asignacion is not None


def _en_formulario(caso: Caso) -> bool:
    return caso.estado in EN_FORMULARIO or caso.formulario_enviado_en is not None


def _envio_pendiente(caso: Caso) -> None:
    caso.formulario_enviado_en = None
    caso.intentos_formulario = 0
    caso.proximo_envio_formulario = ahora()


def _envio_vencido(caso: Caso) -> bool:
    """Le toca el envío: su próximo envío ya pasó, o nunca se intentó (casos guardados sin próximo envío)."""
    if caso.proximo_envio_formulario is None:
        return caso.intentos_formulario == 0
    return caso.proximo_envio_formulario <= ahora()


def _conciliada(caso: Caso) -> bool:
    return caso.conciliacion is not None and caso.conciliacion.estado == EstadoConciliacion.CONCILIADA


def _hallazgos_seguridad(solicitud: Solicitud, fragmentos: list[Fragmento]) -> bool:
    return any(a.bloqueado or a.hallazgo_firma or a.texto_oculto for a in solicitud.anexos) \
        or solicitud.instruccion_oculta or any(f.sospechoso for f in fragmentos)


def _huella(solicitud: Solicitud, fragmentos: list[Fragmento], datos: list[DatoExtraido], completa: bool) -> str:
    partes = {
        "fragmentos": sorted(f.id for f in fragmentos),
        "datos": sorted([d.campo, d.valor, d.evidencia.fragmento_id] for d in datos),
        "anexos": sorted([a.id, a.bloqueado, a.lectura.value if a.lectura else "", a.hallazgo_firma,
                          *([True] if a.texto_oculto else [])] for a in solicitud.anexos),
        "completa": completa, "duplicado_de": solicitud.duplicado_de,
        **({"instruccion_oculta": True} if solicitud.instruccion_oculta else {}),
    }
    return hashlib.sha256(json.dumps(partes, ensure_ascii=False).encode("utf-8")).hexdigest()


def _sin_pii(clave: str, valor: Any) -> Any:
    """Enmascara cualquier texto libre antes de llevarlo a la auditoría."""
    if clave in _CLAVES_SIN_ENMASCARAR:
        return valor
    if isinstance(valor, str):
        return enmascarar(valor)
    if isinstance(valor, list):
        return [_sin_pii(clave, v) for v in valor]
    if isinstance(valor, dict):
        return {k: _sin_pii(k, v) for k, v in valor.items()}
    return valor
