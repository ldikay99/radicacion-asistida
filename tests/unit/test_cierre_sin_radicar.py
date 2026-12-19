from __future__ import annotations

import json
from datetime import timedelta

import pytest
from p2_apoyo import TEXTO_ML_CONTROVERSIA, entorno, registrar

from radicacion.app.contenedor import construir_p1
from radicacion.app.job_p2 import CLAVES_ANALISIS
from radicacion.config import Config
from radicacion.dominio.modelos import (
    Canal,
    Caso,
    EstadoSolicitud,
    MotivoRevision,
    OrigenDecision,
    TipoGestion,
    ahora,
)
from radicacion.p1_recepcion.registro import crear_solicitud
from radicacion.p2_analisis.pipeline import EN_FORMULARIO, CierreNoPermitido
from radicacion.p2_analisis.radicacion import radicar, trabajo_pendiente
from radicacion.puertos import FiltroCaso, MensajeEntrada, TipoIngreso

CERRADA = EstadoSolicitud.CERRADA_SIN_RADICAR
TEXTO_DESPLAZAMIENTO = (
    "Asunto: reporte de desplazamiento ARL\n"
    "Remito el formato de desplazamiento del trabajador Luis Sintético Siete, cédula 1019870000, que viaja a otra "
    "ciudad del 9 al 11 de diciembre, para su cobertura. Empresa Sintética C S.A.S."
)


def _no_corresponde(e, sid):
    frag = e.kb.fragmentos(sid)[0]
    e.ia.respuesta_fija = json.dumps({
        "tipo_gestion": "no_corresponde", "subtipo": "reporte_desplazamiento", "confianza": 0.99,
        "justificacion": "Aviso de viaje.", "datos": [],
        "evidencias_clasificacion": [{"fragmento_id": frag.id, "cita": "Remito el formato de desplazamiento"}]})


@pytest.fixture
def en_formulario(tmp_path):
    e = entorno(tmp_path)
    sid = registrar(e.kb, [TEXTO_DESPLAZAMIENTO])
    _no_corresponde(e, sid)
    caso = e.p2.analizar(sid)
    assert caso.estado == EstadoSolicitud.ENVIADA_FORMULARIO and caso.formulario_enviado_en is not None
    assert caso.conciliacion is not None and caso.conciliacion.estado.value == "pendiente"
    return e, sid


def test_el_radicador_cierra_sin_radicar_con_la_causa_en_la_auditoria(en_formulario):
    e, sid = en_formulario
    caso = e.p2.cerrar_sin_radicar(sid, "radicador.uno")
    assert caso.estado == CERRADA and caso.reclamado_por is None
    c = caso.cierre
    assert (c.causa, c.tipo_gestion, c.subtipo, c.actor) == (
        MotivoRevision.NO_CORRESPONDE_AL_AREA.value, TipoGestion.NO_CORRESPONDE, "reporte_desplazamiento",
        "radicador.uno")
    assert c.estado_previo == EstadoSolicitud.ENVIADA_FORMULARIO
    assert caso.conciliacion is None and caso.proximo_envio_formulario is None
    evento = next(x for x in e.auditoria.eventos(sid) if x.accion == "cerrada_sin_radicar")
    assert evento.etapa == "p2.radicador" and evento.actor == "radicador.uno"
    assert evento.detalle["causa"] == "no_corresponde_al_area" and evento.detalle["conciliacion_cancelada"]
    assert e.sgdea.llamadas == 0


def test_cerrado_no_entra_a_pendientes_reintentos_ni_conciliacion(en_formulario):
    e, sid = en_formulario
    formulario = e.formulario.bandeja / f"{sid}.json"
    antes = formulario.read_text(encoding="utf-8")
    e.p2.cerrar_sin_radicar(sid, "radicador.uno")
    lejos = ahora() + timedelta(days=60)
    assert e.kb.casos_por_conciliar(lejos) == []
    assert e.kb.casos_por_estado(list(EN_FORMULARIO)) == []
    assert e.kb.casos_por_estado(list(EN_FORMULARIO), filtro=FiltroCaso.FORMULARIO_SIN_ENVIAR) == []
    resumen = e.corrida().ejecutar()
    assert resumen["pendientes"]["formularios"] == resumen["conciliacion"]["consultadas"] == 0
    assert e.kb.obtener_caso(sid).estado == CERRADA and e.sgdea.llamadas == 0
    assert formulario.read_text(encoding="utf-8") == antes
    assert not trabajo_pendiente(e.kb.obtener_caso(sid))
    assert radicar(e.kb.obtener_caso(sid), e.kb.obtener_solicitud(sid), e.sgdea).estado == CERRADA
    assert e.sgdea.llamadas == 0


def test_lectura_nueva_no_reabre_el_caso_cerrado(en_formulario):
    e, sid = en_formulario
    e.p2.cerrar_sin_radicar(sid, "radicador.uno")
    llamadas = e.ia.llamadas
    e.kb.marcar_lectura_nueva(sid)
    analisis = e.corrida().analizar()
    assert "cerradas" in CLAVES_ANALISIS and analisis["cerradas"] == 1
    caso = e.kb.obtener_caso(sid)
    assert caso.estado == CERRADA and e.ia.llamadas == llamadas and e.sgdea.llamadas == 0
    assert any(x.accion == "omitido_cerrado_sin_radicar" for x in e.auditoria.eventos(sid))
    assert e.kb.solicitudes_por_analizar() == []


def test_cierre_con_la_categoria_que_elige_el_radicador_y_repetido(en_formulario):
    e, sid = en_formulario
    with pytest.raises(CierreNoPermitido, match="categoria_desconocida"):
        e.p2.cerrar_sin_radicar(sid, "radicador.uno", "determinacion_origen")
    assert e.kb.obtener_caso(sid).estado == EstadoSolicitud.ENVIADA_FORMULARIO
    caso = e.p2.cerrar_sin_radicar(sid, "radicador.uno", "cuenta_cobro")
    assert (caso.cierre.tipo_gestion, caso.cierre.subtipo) == (TipoGestion.NO_CORRESPONDE, "cuenta_cobro")
    otra = e.p2.cerrar_sin_radicar(sid, "radicador.dos", "informativo")
    assert otra.cierre.subtipo == "cuenta_cobro" and otra.version == caso.version
    assert sum(x.accion == "cerrada_sin_radicar" for x in e.auditoria.eventos(sid)) == 1


def test_lo_que_ya_radico_no_se_cierra(tmp_path):
    e = entorno(tmp_path)
    sid = registrar(e.kb, [TEXTO_ML_CONTROVERSIA])
    assert e.p2.analizar(sid).estado == EstadoSolicitud.RADICADA
    with pytest.raises(CierreNoPermitido, match="estado_radicada"):
        e.p2.cerrar_sin_radicar(sid, "radicador.uno")
    assert e.kb.obtener_caso(sid).estado == EstadoSolicitud.RADICADA
    with pytest.raises(CierreNoPermitido, match="caso_inexistente"):
        e.p2.cerrar_sin_radicar("sol_no_existe", "radicador.uno")


def test_lo_cerrado_por_el_radicador_aunque_la_ia_dijera_ml_queda_sin_categoria(tmp_path):
    e = entorno(tmp_path, umbral=1.0)
    sid = registrar(e.kb, [TEXTO_ML_CONTROVERSIA])
    assert e.p2.analizar(sid).estado == EstadoSolicitud.ENVIADA_FORMULARIO
    caso = e.p2.cerrar_sin_radicar(sid, "radicador.uno")
    assert caso.estado == CERRADA and (caso.cierre.tipo_gestion, caso.cierre.subtipo) == (None, None)


def test_correo_del_hilo_de_un_caso_cerrado_va_al_radicador_aunque_sea_ml(tmp_path):
    e = entorno(tmp_path)
    sid = registrar(e.kb, [TEXTO_ML_CONTROVERSIA])
    solicitud = e.kb.obtener_solicitud(sid)
    solicitud.hilo_cerrado = "sol_cerrada"
    e.kb.guardar_solicitud(solicitud)
    caso = e.p2.analizar(sid)
    assert caso.origen_decision == OrigenDecision.RADICADOR and e.sgdea.llamadas == 0
    assert MotivoRevision.HILO_CERRADO_SIN_RADICAR.value in caso.motivos_revision
    assert caso.estado == EstadoSolicitud.ENVIADA_FORMULARIO


def test_sqlite_deja_fuera_de_las_colas_lo_cerrado(tmp_path):
    from radicacion.adaptadores.embeddings_local import EmbeddingsLocal
    from radicacion.base_conocimiento.sqlite_local import BaseConocimientoSQLite
    from radicacion.dominio.modelos import CierreSinRadicar, Conciliacion

    kb = BaseConocimientoSQLite(tmp_path / "kb.db", EmbeddingsLocal(dimension=16))
    antes = ahora() - timedelta(hours=1)
    kb.guardar_caso(Caso(solicitud_id="sol_abierta", estado=EstadoSolicitud.ENVIADA_FORMULARIO,
                         proximo_envio_formulario=antes, conciliacion=Conciliacion(desde=antes, proxima_consulta=antes)))
    kb.guardar_caso(Caso(solicitud_id="sol_cerrada", estado=CERRADA,
                         cierre=CierreSinRadicar(causa="no_corresponde_al_area")))
    assert kb.casos_por_conciliar(ahora()) == ["sol_abierta"]
    assert [c.solicitud_id for c in kb.casos_por_estado(list(EN_FORMULARIO))] == ["sol_abierta"]
    assert [c.solicitud_id for c in kb.casos_por_estado(list(EN_FORMULARIO), filtro=FiltroCaso.FORMULARIO_SIN_ENVIAR)] \
        == ["sol_abierta"]
    assert [c.solicitud_id for c in kb.casos_por_estado([CERRADA])] == ["sol_cerrada"]
    assert kb.obtener_caso("sol_cerrada").cierre.causa == "no_corresponde_al_area"


def _correo(id_externo, cuerpo, adjunto):
    return crear_solicitud(Canal.CORREO, remitente="empresa@ejemplo.co", asunto="Reporte de desplazamiento",
                           cuerpo=cuerpo, anexos=[(f"{adjunto}.txt", adjunto.encode(), "text/plain")],
                           id_externo=id_externo)


def test_recepcion_no_reabre_el_hilo_cerrado_y_sigue_con_el_abierto(tmp_path):
    c = construir_p1(Config(dir_datos=tmp_path / "datos", proveedor_ocr="simulado", aislar_lectura=False))
    s1, c1 = _correo("graph:a", "Viaja del 3 al 5.", "formato uno")
    c.p1.ingresar(s1, c1, MensajeEntrada("graph:a", hilo="conv-1"))
    c.kb.guardar_caso(Caso(solicitud_id=s1.id, estado=CERRADA))
    anexos = len(c.kb.obtener_solicitud(s1.id).anexos)
    s2, c2 = _correo("graph:b", "Ahora viaja del 9 al 11.", "formato dos")
    ingreso = c.p1.ingresar(s2, c2, MensajeEntrada("graph:b", hilo="conv-1"))
    assert ingreso.tipo == TipoIngreso.NUEVA and ingreso.solicitud_id == s2.id
    assert c.kb.obtener_solicitud(s2.id).hilo_cerrado == s1.id
    assert len(c.kb.obtener_solicitud(s1.id).anexos) == anexos and c.kb.obtener_caso(s1.id).estado == CERRADA
    s3, c3 = _correo("graph:c", "Se me olvidó el soporte.", "formato tres")
    ingreso = c.p1.ingresar(s3, c3, MensajeEntrada("graph:c", hilo="conv-1"))
    assert ingreso.tipo == TipoIngreso.COMPLEMENTO and ingreso.asociada_a == s2.id
    c.kb.guardar_caso(Caso(solicitud_id=s2.id, estado=CERRADA))
    s4, c4 = _correo("graph:d", "Otro viaje.", "formato cuatro")
    ingreso = c.p1.ingresar(s4, c4, MensajeEntrada("graph:d", hilo="conv-1"))
    assert ingreso.tipo == TipoIngreso.NUEVA and c.kb.obtener_solicitud(s4.id).hilo_cerrado == s2.id
