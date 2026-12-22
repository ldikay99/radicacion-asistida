"""Nivel de confianza: AUTOMATICA solo si se cumplen todas las condiciones."""
from __future__ import annotations

import pytest

from radicacion.dominio.modelos import (
    Canal,
    EstadoLecturaAnexo,
    MotivoRevision,
    ResultadoValidacion,
    SugerenciaIA,
    TipoGestion,
)
from radicacion.p1_recepcion.registro import crear_solicitud
from radicacion.p2_analisis.confianza import causa_documento, motivos_radicador
from radicacion.parametros import Parametros, ParametrosFijos

CFG = Parametros(ParametrosFijos({"umbral_confianza": 0.9}))


def sug(tipo=TipoGestion.MEDICINA_LABORAL):
    return SugerenciaIA(tipo_gestion=tipo, subtipo="controversia" if tipo == TipoGestion.MEDICINA_LABORAL else None,
                        confianza=1.0, justificacion="j")


def val(confianza, pendientes=None, observaciones=None):
    return ResultadoValidacion(valido=True, confianza_ajustada=confianza, datos_pendientes=pendientes or [],
                               observaciones=observaciones or [])


@pytest.mark.parametrize("confianza, automatica", [(0.95, True), (0.90, True), (0.89, False)])
def test_umbral(confianza, automatica):
    assert (motivos_radicador(val(confianza), sug(), CFG) == []) is automatica


def test_el_minimo_por_dato_es_independiente_del_porcentaje_del_caso():
    debil = val(0.95).model_copy(update={"minima": 0.8})
    assert motivos_radicador(debil, sug(), CFG) == ["dato_bajo_el_minimo"]
    assert motivos_radicador(debil, sug(), Parametros(ParametrosFijos({"minimo_dato": 0.75}))) == []
    exigente = Parametros(ParametrosFijos({"umbral_confianza": 0.99, "minimo_dato": 0.5}))
    assert motivos_radicador(debil, sug(), exigente) == ["confianza_bajo_umbral"]


def test_umbral_configurable():
    assert motivos_radicador(val(0.8), sug(), Parametros(ParametrosFijos({"umbral_confianza": 0.75}))) == []


@pytest.mark.parametrize("validacion, sugerencia, motivo", [
    (val(0.99, pendientes=["documento_afectado"]), sug(), "datos_pendientes"),
    (val(0.99), sug(TipoGestion.NO_DETERMINADO), "tipo_no_determinado"),
    (val(0.99, observaciones=["cita_sospechosa:frg_1"]), sug(), "cita_fragmento_sospechoso"),
    (val(0.99), None, "sin_sugerencia"),
])
def test_cualquier_condicion_lleva_al_radicador(validacion, sugerencia, motivo):
    assert motivo in motivos_radicador(validacion, sugerencia, CFG)


def test_interruptor_apagado_lleva_todo_al_radicador():
    apagado = Parametros(ParametrosFijos({"asignacion_automatica_activa": False}))
    assert "asignacion_automatica_desactivada" in motivos_radicador(val(0.99), sug(), apagado)


@pytest.mark.parametrize("lectura, esperado", [
    (EstadoLecturaAnexo.INCOMPLETO, None), (EstadoLecturaAnexo.LEIDO, None),
    (EstadoLecturaAnexo.ILEGIBLE, MotivoRevision.DOCUMENTO_ILEGIBLE),
])
def test_anexo_leido_en_parte_no_se_toma_como_documento_faltante(lectura, esperado):
    solicitud, _ = crear_solicitud(Canal.CORREO, cuerpo="Adjunto el dictamen", anexos=[("escaneo.tif", b"x", None)])
    solicitud.anexos[0].lectura = lectura
    pendiente = val(0.5, observaciones=["requerido_pendiente:documento_afectado"])
    assert causa_documento(pendiente, sug(), solicitud, lectura_completa=True) == esperado
