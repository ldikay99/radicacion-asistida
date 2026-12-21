from __future__ import annotations

import pytest
from p2_apoyo import CATALOGO, MOTOR, TEXTO_PQRD, TEXTO_TUTELA, entorno, registrar
from sgdea_apoyo import SGDEAFalso, almacen, caso, radicacion, solicitud

from radicacion.app.contenedor import construir_reclasificaciones
from radicacion.config import Config
from radicacion.dominio.modelos import (
    Canal,
    DecisionPersona,
    Desenlace,
    EstadoSolicitud,
    MotivoRevision,
    OrigenDecision,
    TipoGestion,
)
from radicacion.p2_analisis.radicador import armar_resumen

NO_ML = MotivoRevision.NO_CORRESPONDE_AL_AREA.value
CON_PQRD = "medicina_laboral,pqrd,tutela"
TODOS = "medicina_laboral,pqrd,tutela,ente_control,notificacion_judicial,denuncia"


def test_por_defecto_solo_medicina_laboral_y_validada_contra_el_catalogo():
    assert Config().tipos_activos == {TipoGestion.MEDICINA_LABORAL}
    assert Config(flujos_activos=" PQRD, medicina_laboral,pqrd ").flujos_activos == "pqrd,medicina_laboral"
    for invalido in ("", "no_corresponde", "no_determinado", "pqr", "medicina_laboral;pqrd"):
        with pytest.raises(ValueError, match="RAD_FLUJOS_ACTIVOS"):
            Config(flujos_activos=invalido)


def test_solo_el_correo_entra_por_defecto():
    cfg = Config()
    assert cfg.canal_activo(Canal.CORREO) and cfg.canal_activo(Canal.HILO_CERRADO_SIN_RADICAR)
    assert not any(cfg.canal_activo(c) for c in (Canal.RECLASIFICACION_PQRD, Canal.FORMULARIO_WEB, Canal.VENTANILLA,
                                                  Canal.OTRO))
    assert Config(flujos_activos="medicina_laboral,pqrd").canal_activo(Canal.RECLASIFICACION_PQRD)
    assert not Config(flujos_activos="medicina_laboral,pqrd").canal_activo(Canal.FORMULARIO_WEB)
    assert Config(flujos_activos=TODOS).canal_activo(Canal.FORMULARIO_WEB)


def test_la_ingesta_de_reclasificaciones_queda_apagada(monkeypatch):
    import radicacion.adaptadores.fuente_reclasificaciones as fuente

    monkeypatch.setattr(fuente, "FuenteReclasificacionesSGDEA", lambda *a, **k: "fuente")
    assert construir_reclasificaciones(Config(replica_sgdea_proyecto="replica-sintetica")) is None
    assert construir_reclasificaciones(Config(replica_sgdea_proyecto="replica-sintetica",
                                              flujos_activos="medicina_laboral,pqrd")) == "fuente"


@pytest.mark.parametrize("texto, tipo", [(TEXTO_PQRD, TipoGestion.PQRD), (TEXTO_TUTELA, TipoGestion.TUTELA)])
def test_un_correo_de_otro_flujo_se_analiza_completo_y_nunca_se_radica_solo(tmp_path, texto, tipo):
    e = entorno(tmp_path)
    sid = registrar(e.kb, [texto])
    analizado = e.p2.analizar(sid)
    assert analizado.sugerencia.tipo_gestion == tipo and analizado.sugerencia.confianza >= 0.9
    assert analizado.validacion.confianza_ajustada >= 0.9
    datos = {c.campo: (c.valor, c.confianza) for c in analizado.validacion.campos if c.valor}
    assert {"documento_afectado", "nombre_afectado", "tipo_solicitud"} <= set(datos)
    assert all(confianza for _, confianza in datos.values())
    assert analizado.motivos_revision == [NO_ML] and analizado.origen_decision == OrigenDecision.RADICADOR
    assert analizado.estado == EstadoSolicitud.ENVIADA_FORMULARIO and e.sgdea.llamadas == 0
    assert e.formulario.resumen(sid)["resumen"]["confianza_ajustada"] == analizado.validacion.confianza_ajustada

    sin_compuerta = entorno(tmp_path / "sin_compuerta", flujos_activos=CON_PQRD)
    radicado = sin_compuerta.p2.analizar(registrar(sin_compuerta.kb, [texto]))
    assert radicado.estado == EstadoSolicitud.RADICADA and sin_compuerta.sgdea.llamadas == 1


def _decidido_antes_de_la_compuerta(e, sid):
    previo = e.kb.obtener_caso(sid)
    previo.motivos_revision, previo.origen_decision = [], OrigenDecision.AUTOMATICA
    previo.asignacion = MOTOR.asignar(previo.sugerencia.tipo_gestion, previo.sugerencia.subtipo, {})
    previo.estado, previo.radicacion, previo.conciliacion = EstadoSolicitud.APLAZADA, None, None
    e.p2.casos.guardar(previo)


def test_los_reintentos_no_radican_un_tipo_no_activo(tmp_path):
    e = entorno(tmp_path)
    sid = registrar(e.kb, [TEXTO_PQRD])
    e.p2.analizar(sid)
    _decidido_antes_de_la_compuerta(e, sid)
    caso_final = e.p2.continuar(sid)
    assert e.sgdea.llamadas == 0 and caso_final.estado == EstadoSolicitud.ENVIADA_FORMULARIO
    assert caso_final.motivos_revision[0] == NO_ML and caso_final.origen_decision == OrigenDecision.RADICADOR
    assert any(ev.accion == "omitida_flujo_no_activo" for ev in e.auditoria.eventos(sid))

    sin_compuerta = entorno(tmp_path / "sin_compuerta", flujos_activos=CON_PQRD)
    otra = registrar(sin_compuerta.kb, [TEXTO_PQRD])
    sin_compuerta.p2.analizar(otra)
    sin_compuerta.sgdea.llamadas = 0
    _decidido_antes_de_la_compuerta(sin_compuerta, otra)
    assert sin_compuerta.p2.continuar(otra).estado == EstadoSolicitud.RADICADA and sin_compuerta.sgdea.llamadas == 1


def test_lo_automatico_no_hereda_la_decision_de_una_persona(tmp_path):
    e = entorno(tmp_path)
    sid = registrar(e.kb, [TEXTO_PQRD])
    e.p2.analizar(sid)
    _decidido_antes_de_la_compuerta(e, sid)
    previo = e.kb.obtener_caso(sid)
    previo.decision_persona = DecisionPersona(actor="otro", tipo_gestion=TipoGestion.PQRD, subtipo="peticion")
    e.p2.casos.guardar(previo)
    assert e.p2.continuar(sid).estado == EstadoSolicitud.ENVIADA_FORMULARIO and e.sgdea.llamadas == 0

    otra = registrar(e.kb, [TEXTO_PQRD])
    e.p2.analizar(otra)
    previo = e.kb.obtener_caso(otra)
    previo.decision_persona = DecisionPersona(actor="otro", tipo_gestion=TipoGestion.MEDICINA_LABORAL,
                                              subtipo="controversia")
    e.p2.casos.guardar(previo)
    reevaluado = e.p2.reanalizar(otra, "radicador")
    assert reevaluado.decision_persona is None and reevaluado.motivos_revision[0] == NO_ML
    assert reevaluado.estado == EstadoSolicitud.ENVIADA_FORMULARIO and e.sgdea.llamadas == 0


def test_el_formulario_solo_ofrece_los_tipos_activos(tmp_path):
    e = entorno(tmp_path)
    sid = registrar(e.kb, [TEXTO_PQRD])
    analizado = e.p2.analizar(sid)
    assert e.formulario.resumen(sid)["resumen"]["opciones"]["tipos_gestion"] == ["medicina_laboral", "no_corresponde"]
    abierto = armar_resumen(analizado, e.kb.obtener_solicitud(sid), CATALOGO, "ref",
                            frozenset({TipoGestion.MEDICINA_LABORAL, TipoGestion.PQRD}))
    assert set(abierto["opciones"]["tipos_gestion"]) == {"pqrd", "medicina_laboral", "no_corresponde"}


def test_el_gestor_documental_no_recibe_un_tipo_no_activo(tmp_path):
    servidor, a = SGDEAFalso(), almacen(tmp_path)
    resultado = radicacion(servidor, a).radicar(caso(tipo=TipoGestion.PQRD, subtipo="peticion"), solicitud(a))
    assert resultado.desenlace == Desenlace.RECHAZO_DATO and servidor.llamadas == []
    assert [(c.campo, c.motivo) for c in resultado.rechazos] == [("tipo_tramite", "flujo_no_activo")]


def test_la_ultima_barrera_deja_pasar_solo_lo_que_confirmo_una_persona(tmp_path):
    a = almacen(tmp_path)
    sin_persona, con_persona = caso(tipo=TipoGestion.NO_CORRESPONDE, subtipo="atencion_salud"), \
        caso(tipo=TipoGestion.NO_CORRESPONDE, subtipo="atencion_salud")
    con_persona.decision_persona = DecisionPersona(actor="operador/persona", tipo_gestion=TipoGestion.MEDICINA_LABORAL,
                                                   subtipo="controversia", ia_tipo_gestion=TipoGestion.NO_CORRESPONDE)
    servidor = SGDEAFalso()
    rechazado = radicacion(servidor, a).radicar(sin_persona, solicitud(a))
    assert [(c.campo, c.motivo) for c in rechazado.rechazos] == [("tipo_tramite", "flujo_no_activo")]
    assert servidor.llamadas == []
    radicado = radicacion(servidor, a).radicar(con_persona, solicitud(a))
    assert radicado.desenlace == Desenlace.RADICADO and radicado.numero_radicado

    servidor = SGDEAFalso()
    pqrd = caso(tipo=TipoGestion.PQRD, subtipo="peticion")
    pqrd.decision_persona = DecisionPersona(actor="operador/persona", tipo_gestion=TipoGestion.PQRD, subtipo="peticion")
    sin_servicio = radicacion(servidor, a).radicar(pqrd, solicitud(a))
    assert [(c.campo, c.motivo) for c in sin_servicio.rechazos] == [("tipo_tramite", "tramite_sin_radicacion_sgdea")]
    assert servidor.llamadas == []


def test_solo_medicina_laboral_muestra_la_revision_web_y_oculta_las_reclasificaciones():
    cfg = Config()
    assert cfg.revision_activa("formulario_web") and not cfg.revision_activa("reclasificaciones")
    assert not cfg.canal_activo(Canal.FORMULARIO_WEB)
    con_pqrd = Config(flujos_activos="medicina_laboral,pqrd")
    assert con_pqrd.revision_activa("reclasificaciones") and con_pqrd.revision_activa("formulario_web")
