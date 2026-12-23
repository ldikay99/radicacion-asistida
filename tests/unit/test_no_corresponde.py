from __future__ import annotations

import json

import pytest
from p2_apoyo import CATALOGO, TEXTO_ML_CONTROVERSIA, entorno, registrar
from test_p2_pendientes import ML_SIN_AFECTADO, con_anexo

from radicacion.dominio.modelos import (
    EstadoLecturaAnexo,
    EstadoSolicitud,
    MotivoRevision,
    OrigenDecision,
    ResultadoValidacion,
    SugerenciaIA,
    TipoGestion,
)
from radicacion.p2_analisis import pertinencia
from radicacion.p2_analisis.clasificacion import (
    DISCREPANCIA_CLASIFICACION,
    combinar,
    prompt_clasificacion,
)
from radicacion.p2_analisis.confianza import (
    SIN_ESPERA,
    motivos_radicador,
    no_corresponde_al_area,
)
from radicacion.p2_analisis.radicador import armar_resumen
from radicacion.p2_analisis.sugerencia import prompt_sistema
from radicacion.parametros import Parametros, ParametrosFijos
from radicacion.reglas.catalogo import Catalogo

CFG = Parametros(ParametrosFijos({"umbral_confianza": 0.9}))
NO_ML = MotivoRevision.NO_CORRESPONDE_AL_AREA.value
TEXTO_DESPLAZAMIENTO = (
    "Asunto: reporte de desplazamiento ARL\n"
    "Remito el formato de desplazamiento de la trabajadora Ana Sintética Cuatro, cédula 1019876543, que viaja a otra "
    "ciudad del 3 al 5 de diciembre, para su cobertura. Empresa Sintética B S.A.S., NIT 900.123.456-7."
)


def sug(tipo, subtipo=None, confianza=0.99):
    return SugerenciaIA(tipo_gestion=tipo, subtipo=subtipo, confianza=confianza, justificacion="j")


def val(confianza=0.99):
    return ResultadoValidacion(valido=True, confianza_ajustada=confianza)


def test_el_catalogo_trae_las_categorias_fuera_de_los_tipos():
    definicion = CATALOGO.tipo(TipoGestion.NO_CORRESPONDE)
    assert definicion is not None and TipoGestion.NO_CORRESPONDE not in CATALOGO.tipos
    assert {"reporte_desplazamiento", "reembolso_gastos", "cuenta_cobro", "reporte_accidente",
            "prestacion_economica", "informativo"} <= set(definicion.subtipos)
    assert CATALOGO.subtipo_valido(TipoGestion.NO_CORRESPONDE, "reporte_desplazamiento")
    assert not CATALOGO.subtipo_valido(TipoGestion.NO_CORRESPONDE, "determinacion_origen")
    assert all(s.codigo_sgdea is None for s in definicion.subtipos.values())


def test_no_corresponde_no_se_define_como_un_tipo_mas():
    datos = CATALOGO.model_dump()
    datos["tipos"][TipoGestion.NO_CORRESPONDE] = datos["no_corresponde"]
    with pytest.raises(ValueError, match="no_corresponde"):
        Catalogo.model_validate(datos)


def test_la_clasificacion_ofrece_las_categorias_y_la_extraccion_no_cambia():
    clasificacion = prompt_clasificacion(CATALOGO)
    assert "- no_corresponde:" in clasificacion and "reporte_desplazamiento" in clasificacion
    assert pertinencia.GESTIONA in clasificacion and pertinencia.NO_GESTIONA in clasificacion
    assert "honorarios que cobra una junta" in clasificacion
    assert "no_corresponde" not in prompt_sistema(CATALOGO)


def test_un_solo_criterio_con_la_reclasificacion():
    assert pertinencia.GESTIONA in pertinencia.PROMPT and pertinencia.NO_GESTIONA in pertinencia.PROMPT


@pytest.mark.parametrize("sugerencia, frena", [
    (sug(TipoGestion.NO_CORRESPONDE, "reporte_desplazamiento"), True),
    (sug(TipoGestion.NO_CORRESPONDE, None), True),
    (sug(TipoGestion.PQRD), True),
    (sug(TipoGestion.TUTELA), True),
    (sug(TipoGestion.MEDICINA_LABORAL, "otro"), False),   # es del área: su motivo es subtipo_sin_uso
    (sug(TipoGestion.MEDICINA_LABORAL, "controversia"), False),
    (sug(TipoGestion.NO_DETERMINADO), False),
    (None, False),
])
def test_cuando_no_corresponde_al_area(sugerencia, frena):
    assert no_corresponde_al_area(sugerencia) is frena


def test_va_al_radicador_con_ese_motivo_primero_aunque_todo_este_completo():
    apagado = Parametros(ParametrosFijos({"umbral_confianza": 0.9, "asignacion_automatica_activa": False}))
    for parametros in (CFG, apagado):
        motivos = motivos_radicador(val(1.0), sug(TipoGestion.NO_CORRESPONDE, "cuenta_cobro", 1.0), parametros)
        assert motivos[0] == NO_ML
    assert motivos_radicador(val(1.0), sug(TipoGestion.MEDICINA_LABORAL, "controversia", 1.0), CFG) == []
    assert NO_ML in SIN_ESPERA


def test_sin_la_clasificacion_el_area_queda_en_duda():
    extraccion = sug(TipoGestion.MEDICINA_LABORAL, "determinacion_origen")
    assert DISCREPANCIA_CLASIFICACION in combinar(extraccion, None).discrepancias
    combinada = combinar(extraccion, sug(TipoGestion.NO_CORRESPONDE, "reporte_desplazamiento", 0.95))
    assert combinada.tipo_gestion == TipoGestion.NO_CORRESPONDE and combinada.subtipo == "reporte_desplazamiento"
    assert DISCREPANCIA_CLASIFICACION in combinada.discrepancias


def _respuesta(tipo, subtipo, cita):
    return json.dumps({"tipo_gestion": tipo, "subtipo": subtipo, "confianza": 0.99, "justificacion": "Aviso de viaje.",
                       "evidencias_clasificacion": [{"fragmento_id": "{F0}", "cita": cita}], "datos": []})


def test_un_reporte_de_desplazamiento_nunca_se_radica_y_no_espera_documentos(tmp_path):
    e = entorno(tmp_path)
    sid = registrar(e.kb, [TEXTO_DESPLAZAMIENTO])
    frag = e.kb.fragmentos(sid)[0]
    e.ia.respuesta_fija = _respuesta("no_corresponde", "reporte_desplazamiento",
                                     "Remito el formato de desplazamiento").replace("{F0}", frag.id)
    caso = e.p2.analizar(sid)
    assert caso.sugerencia.tipo_gestion == TipoGestion.NO_CORRESPONDE
    assert caso.origen_decision == OrigenDecision.RADICADOR and caso.motivos_revision[0] == NO_ML
    assert caso.estado == EstadoSolicitud.ENVIADA_FORMULARIO and e.sgdea.llamadas == 0
    resumen = armar_resumen(caso, e.kb.obtener_solicitud(sid), CATALOGO, "ref")
    assert resumen["tipo_gestion"]["nombre"] == "No corresponde a Medicina Laboral"
    assert resumen["subtipo"]["nombre"] == "Reporte de desplazamiento de trabajadores"
    assert "no_corresponde" in resumen["opciones"]["tipos_gestion"]


def test_un_tramite_de_medicina_laboral_sigue_radicandose_solo(tmp_path):
    e = entorno(tmp_path)
    caso = e.p2.analizar(registrar(e.kb, [TEXTO_ML_CONTROVERSIA]))
    assert caso.origen_decision == OrigenDecision.AUTOMATICA and caso.estado == EstadoSolicitud.RADICADA
    assert NO_ML not in caso.motivos_revision


@pytest.mark.parametrize(("asunto", "cuerpo", "anexos", "acuse"), [
    ("Dictamen", "Buen día. Hemos recibido su comunicación y será atendida.", False, True),
    ("Dictamen", "Su solicitud con número 123 fue recibida exitosamente.", False, True),
    ("Acuse de recibo", "Cordial saludo.", False, True),
    ("RE: dictamen", "Respuesta automática: estaré fuera de la oficina.", False, True),
    ("Dictamen", "Hemos recibido su comunicación.", True, False),
    ("Controversia", "Presento controversia frente al dictamen. Solicito acuse de recibo.", False, False),
    ("Controversia", "Presento controversia frente al dictamen que fue recibido el lunes.", False, False),
    ("Controversia", "Presento controversia. " * 40 + "Hemos recibido su comunicación.", False, False),
])
def test_un_mensaje_que_parece_acuse_lo_decide_una_persona(tmp_path, asunto, cuerpo, anexos, acuse):
    from radicacion.dominio.modelos import Anexo
    from radicacion.p2_analisis.validacion import parece_acuse

    e = entorno(tmp_path)
    sid = registrar(e.kb, [TEXTO_ML_CONTROVERSIA])
    s = e.kb.obtener_solicitud(sid).model_copy(update={
        "asunto": asunto, "cuerpo": cuerpo,
        "anexos": [Anexo.model_construct(id="a", nombre="dictamen.pdf")] if anexos else []})
    assert parece_acuse(s) is acuse
    if not anexos:
        e.kb.guardar_solicitud(s)
        caso = e.p2.analizar(sid)
        assert ("posible_acuse_automatico" in caso.motivos_revision) is acuse
        assert (caso.origen_decision == OrigenDecision.AUTOMATICA) is not acuse and e.sgdea.llamadas == (0 if acuse else 1)


def _crudo(encabezados: str = "", remitente: str = "notificaciones@junta.example.co",
           tipo: str = "text/plain; charset=utf-8", cuerpo: str = TEXTO_ML_CONTROVERSIA) -> bytes:
    return f"From: {remitente}\r\nSubject: Dictamen\r\n{encabezados}Content-Type: {tipo}\r\n\r\n{cuerpo}\r\n".encode()


@pytest.mark.parametrize("crudo, motivo", [
    (_crudo("Auto-Submitted: auto-replied\r\n"), "auto_submitted"),
    (_crudo("X-Auto-Response-Suppress: All\r\n"), "x_auto_response_suppress"),
    (_crudo("Precedence: bulk\r\n"), "precedence"),
    (_crudo("X-Autoreply: yes\r\n"), "x_autoreply"),
    (_crudo(tipo='multipart/report; report-type=delivery-status; boundary="b"',
            cuerpo=f"--b\r\nContent-Type: text/plain\r\n\r\n{TEXTO_ML_CONTROVERSIA}\r\n--b--"), "informe_de_entrega"),
    (_crudo(remitente="MAILER-DAEMON@correo.example.co"), "remitente_de_sistema"),
    (_crudo("Auto-Submitted: no\r\nPrecedence: list\r\n"), None),
    (_crudo(), None),
])
def test_una_respuesta_automatica_por_sus_encabezados_nunca_se_radica_sola(tmp_path, crudo, motivo):
    from radicacion.p1_recepcion.correo import parsear_correo
    from radicacion.p1_recepcion.registro import crear_solicitud

    correo = parsear_correo(crudo)
    assert correo.respuesta_automatica == motivo
    e = entorno(tmp_path)
    sid = registrar(e.kb, [TEXTO_ML_CONTROVERSIA])
    marcada = crear_solicitud("correo", cuerpo=correo.cuerpo, respuesta_automatica=correo.respuesta_automatica)[0]
    e.kb.guardar_solicitud(e.kb.obtener_solicitud(sid).model_copy(
        update={"respuesta_automatica": marcada.respuesta_automatica}))
    caso = e.p2.analizar(sid)
    if motivo is None:
        assert caso.estado == EstadoSolicitud.RADICADA and caso.sugerencia.tipo_gestion == TipoGestion.MEDICINA_LABORAL
        return
    assert (caso.sugerencia.tipo_gestion, caso.sugerencia.subtipo) == (TipoGestion.NO_CORRESPONDE, "respuesta_automatica")
    assert caso.origen_decision == OrigenDecision.RADICADOR and caso.motivos_revision[0] == NO_ML
    assert e.sgdea.llamadas == 0 and "respuesta_automatica" not in prompt_clasificacion(CATALOGO)
    resumen = armar_resumen(caso, e.kb.obtener_solicitud(sid), CATALOGO, "ref")
    assert resumen["subtipo"]["nombre"] == "Respuesta automática"


def test_medicina_laboral_sin_tipo_de_solicitud_no_se_radica_pero_espera_el_documento_con_clave(tmp_path):
    e = entorno(tmp_path)
    sid = registrar(e.kb, [ML_SIN_AFECTADO])
    con_anexo(e, sid, "dictamen_con_clave.pdf", EstadoLecturaAnexo.PROTEGIDO)
    frag = e.kb.fragmentos(sid)[0]
    e.ia.respuesta_fija = _respuesta("medicina_laboral", "otro", "Presento controversia").replace("{F0}", frag.id)
    caso = e.p2.analizar(sid)
    sin_uso = MotivoRevision.SUBTIPO_SIN_USO.value
    assert caso.motivos_revision[0] == sin_uso and NO_ML not in caso.motivos_revision and sin_uso not in SIN_ESPERA
    assert caso.origen_decision == OrigenDecision.RADICADOR and e.sgdea.llamadas == 0
    assert caso.estado == EstadoSolicitud.ESPERANDO_DOCUMENTO
    assert MotivoRevision.DOCUMENTO_PROTEGIDO.value in caso.motivos_revision
