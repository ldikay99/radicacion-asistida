from __future__ import annotations

from pathlib import Path

import pytest

from radicacion.adaptadores.originales import OriginalesEfimeros
from radicacion.adaptadores.embeddings_local import EmbeddingsLocal
from radicacion.adaptadores.formulario_local import FormularioLocal
from radicacion.adaptadores.fuente_institucional_local import FuenteInstitucionalLocal
from radicacion.adaptadores.ia_simulada import IASimulada
from radicacion.adaptadores.ocr_simulado import OCRSimulado
from radicacion.adaptadores.sgdea_simulado import SGDEASimulado
from radicacion.base_conocimiento.sqlite_local import BaseConocimientoSQLite
from radicacion.config import Config
from radicacion.dominio.modelos import Canal, EstadoSolicitud, OrigenDecision, Solicitud
from radicacion.p1_recepcion.pipeline import ProyectoRecepcion
from radicacion.p2_analisis.pipeline import ProyectoAnalisis
from radicacion.reglas.catalogo import cargar_catalogo
from radicacion.reglas.motor import MotorReglas
from radicacion.transversal.auditoria import AuditoriaMemoria

CUERPO_ML = (
    "Buenos días. Presento controversia y apelación frente al dictamen de la junta regional de calificación.\n"
    "Afectada Laura Sintética Uno, con cédula 1012345678, siniestro 501234563.\n"
    "Empresa remitente Empresa Sintética A S.A.S., NIT 860.069.804-2."
)


@pytest.fixture
def sistema(tmp_path: Path):
    cfg = Config(dir_datos=tmp_path)
    kb = BaseConocimientoSQLite(tmp_path / "kb.sqlite", EmbeddingsLocal())
    auditoria = AuditoriaMemoria()
    p1 = ProyectoRecepcion(cfg, kb, OriginalesEfimeros(dir_temporal=tmp_path / "docs"), OCRSimulado(), auditoria)
    catalogo = cargar_catalogo(cfg.dir_catalogos)

    def p2(modo: str = "normal") -> tuple[ProyectoAnalisis, SGDEASimulado]:
        sgdea = SGDEASimulado()
        return ProyectoAnalisis(cfg, kb, IASimulada(catalogo, modo=modo), FormularioLocal(tmp_path), sgdea,
                                FuenteInstitucionalLocal(), auditoria, MotorReglas(cfg.dir_catalogos), catalogo), sgdea

    def recibir(cuerpo: str) -> str:
        solicitud = Solicitud(canal=Canal.CORREO, remitente="remitente@empresa-sintetica-a.example", asunto="Controversia",
                              cuerpo=cuerpo)
        p1.recibir(solicitud, {})
        p1.leer(solicitud.id)
        return solicitud.id

    return recibir, p2, kb, auditoria


def test_punta_a_punta_automatico(sistema):
    recibir, p2, kb, auditoria = sistema
    sid = recibir(CUERPO_ML)
    analisis, sgdea = p2()
    assert [p.solicitud_id for p in kb.solicitudes_por_analizar(5)] == [sid]
    caso = analisis.analizar(sid, 1)
    assert caso.origen_decision == OrigenDecision.AUTOMATICA, caso.validacion.observaciones
    assert caso.asignacion.codigo_oficina == "11" and caso.estado == EstadoSolicitud.RADICADA
    assert kb.obtener_caso(sid).radicacion.numero_radicado == "ENT-LOCAL-000001"
    assert kb.solicitudes_por_analizar(5) == [] and caso.conciliacion.estado == "conciliada"
    analisis.analizar(sid)
    assert sgdea.llamadas == 1
    assert {e.etapa for e in auditoria.eventos(sid)} >= {"p2.validacion", "p2.radicacion"}


def test_falla_ia_usa_datos_de_p1_y_va_al_formulario(sistema):
    recibir, p2, kb, _ = sistema
    sid = recibir(CUERPO_ML)
    analisis, sgdea = p2("falla")
    [pendiente] = kb.solicitudes_por_analizar(5)
    assert pendiente.solicitud_id == sid
    caso = analisis.analizar(sid, pendiente.lectura_version)
    assert caso.estado == EstadoSolicitud.ENVIADA_FORMULARIO and caso.formulario_enviado_en is not None
    campos = {d.campo for d in caso.validacion.datos_verificados}
    assert {"documento_afectado", "numero_siniestro", "nit_remitente"} <= campos
    assert sgdea.llamadas == 0 and kb.solicitudes_por_analizar(5) == []
