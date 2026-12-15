from __future__ import annotations

import shutil
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest

from radicacion.adaptadores.conciliacion_local import ConciliacionSimulada
from radicacion.adaptadores.fuente_carpeta import FuenteCarpeta
from radicacion.adaptadores.sgdea_simulado import SGDEASimulado
from radicacion.app import job_p2
from radicacion.app.contenedor import construir_p1, construir_p2
from radicacion.app.job_p1 import ProcesadorRecepcion
from radicacion.config import RAIZ, Config
from radicacion.dominio.modelos import (
    EstadoConciliacion,
    EstadoSolicitud,
    OrigenDecision,
    TipoGestion,
    ahora,
)
from radicacion.parametros import Parametros, ParametrosFijos


@pytest.fixture()
def entorno(tmp_path: Path):
    muestras = tmp_path / "muestras"
    subprocess.run([sys.executable, str(RAIZ / "muestras" / "generar_muestras.py"), str(muestras)],
                   check=True, capture_output=True)
    if not any(muestras.glob("*.json")):
        shutil.copytree(RAIZ / "muestras", muestras, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns(".procesadas", "*.py", "__pycache__"))
    (muestras / ".procesadas").unlink(missing_ok=True)

    def crear(umbral: float):
        cfg = Config(dir_datos=tmp_path / f"datos_{umbral}", proveedor_ocr="simulado")
        p1 = ProcesadorRecepcion(construir_p1(cfg).p1, FuenteCarpeta(muestras))
        p1.ejecutar(20)
        c = construir_p2(cfg, Parametros(ParametrosFijos(), defectos={"umbral_confianza": umbral}),
                         sgdea=SGDEASimulado(), conciliacion=ConciliacionSimulada())
        job_p2.ejecutar(c)
        (muestras / ".procesadas").unlink(missing_ok=True)
        (muestras / ".desenlaces.jsonl").unlink(missing_ok=True)
        ids = p1.solicitudes
        return c, [c.kb.obtener_caso(i) for i in ids], [c.kb.obtener_solicitud(i) for i in ids]
    return crear


def _hallazgo(c, sol) -> bool:
    return any(a.bloqueado for a in sol.anexos) or any(f.sospechoso for f in c.kb.fragmentos(sol.id))


def test_umbral_conservador_todo_va_al_formulario(entorno):
    c, casos, _ = entorno(0.90)
    assert len(casos) == 6
    espera = {EstadoSolicitud.ENVIADA_FORMULARIO, EstadoSolicitud.ESPERANDO_DOCUMENTO}
    assert all(k.estado in espera and k.motivos_revision and k.formulario_enviado_en for k in casos)
    assert all(k.conciliacion.estado == EstadoConciliacion.PENDIENTE for k in casos)
    for k in casos:
        if k.estado == EstadoSolicitud.ESPERANDO_DOCUMENTO:
            assert {"documento_protegido", "documento_danado", "documento_ilegible", "documento_faltante"} \
                & set(k.motivos_revision)
    tipos = {k.sugerencia.tipo_gestion for k in casos if k.sugerencia}
    assert {TipoGestion.MEDICINA_LABORAL, TipoGestion.PQRD, TipoGestion.TUTELA, TipoGestion.ENTE_CONTROL} <= tipos


def test_solicitud_con_hallazgos_de_seguridad_nunca_es_automatica(entorno):
    c, casos, sols = entorno(0.10)
    con_hallazgo = [(k, s) for k, s in zip(casos, sols) if _hallazgo(c, s)]
    assert con_hallazgo, "la muestra con instrucción oculta y ejecutable disfrazado debe tener hallazgos"
    for caso, _ in con_hallazgo:
        assert caso.origen_decision == OrigenDecision.RADICADOR
        assert caso.radicacion is None


def test_radicador_radica_en_sgdea_y_la_conciliacion_trae_el_radicado(entorno):
    c, casos, _ = entorno(0.90)
    caso = next(k for k in casos if k.sugerencia and k.sugerencia.tipo_gestion == TipoGestion.PQRD)
    resumen = c.formulario.resumen(caso.solicitud_id)["resumen"]
    radicado = c.conciliacion.radicar_desde_formulario(resumen)
    momento = ahora() + timedelta(seconds=c.cfg.conciliacion_espera_inicial_s)
    assert c.conciliador.ejecutar(10, momento=momento)["conciliadas"] == 1
    final = c.kb.obtener_caso(caso.solicitud_id)
    assert final.estado == EstadoSolicitud.RADICADA
    assert final.radicacion.numero_radicado == radicado.numero_radicado
    assert final.conciliacion.metodo == "referencia" and final.conciliacion.origen == OrigenDecision.RADICADOR
    again = c.p2.analizar(caso.solicitud_id)
    assert again.radicacion.numero_radicado == radicado.numero_radicado
    assert c.sgdea.llamadas == 0
    assert c.auditoria.verificar_integridad()
