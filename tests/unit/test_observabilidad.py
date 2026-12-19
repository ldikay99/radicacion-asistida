"""Observabilidad: registros JSON con contexto de corrida."""
from __future__ import annotations

import ast
import io
import json
import logging
import re
from pathlib import Path

import pytest

from radicacion.adaptadores.fuente_carpeta import FuenteCarpeta
from radicacion.app import job_p1, job_p2
from radicacion.app.contenedor import ConfiguracionIncompleta, construir_p1, construir_p2
from radicacion.config import Config
from radicacion.transversal.observabilidad import (
    ALERTA_P2_FASE,
    CATALOGO,
    CONTADORES,
    EVENTO_RESUMEN_P1,
    EVENTO_RESUMEN_P2,
    LLAMADAS_IA,
    registrar_resumen_p1,
    registrar_resumen_p2,
)
from radicacion.transversal.registro_logs import configurar_logging, contexto_corrida
from radicacion.transversal.resiliencia import CortaCircuitos, es_falla_transitoria

NOMBRE = "Valentina Quiroga Sintética"
CEDULA = "1.098.765.432"
CEDULA_DIGITOS = "1098765432"
CORREO = "valentina.quiroga@correo-sintetico.example"


@pytest.fixture()
def registros():
    """Captura los registros JSON del logger raíz y restaura su configuración."""
    raiz = logging.getLogger()
    handlers, nivel = list(raiz.handlers), raiz.level
    flujo = io.StringIO()
    configurar_logging("DEBUG", flujo)

    def leer() -> list[dict]:
        return [json.loads(linea) for linea in flujo.getvalue().splitlines() if linea.strip()]

    leer.texto = flujo.getvalue
    yield leer
    raiz.handlers[:] = handlers
    raiz.setLevel(nivel)


@pytest.fixture()
def cfg(tmp_path):
    return Config(dir_datos=tmp_path / "datos", proveedor_ocr="simulado", aislar_lectura=False)


def test_registros_llevan_job_corrida_y_evento_de_la_alerta(registros):
    log = logging.getLogger("radicacion.prueba.contexto")
    with contexto_corrida("p2") as corrida_id:
        log.warning("formulario no enviado solicitud=%s", "sol_abc", extra={"alerta": "RAD-FORMULARIO-NO-ENVIADO",
                                                                            "solicitud_id": "sol_abc"})
    log.info("fuera de la corrida")
    dentro, fuera = registros()
    assert dentro["severity"] == "WARNING" and dentro["job"] == "p2" and dentro["corrida_id"] == corrida_id
    assert dentro["evento"] == dentro["alerta"] == "RAD-FORMULARIO-NO-ENVIADO" and dentro["solicitud_id"] == "sol_abc"
    assert re.fullmatch(r"p2_[0-9a-f]{16}", corrida_id)
    assert "job" not in fuera and "corrida_id" not in fuera and "evento" not in fuera


def test_resumen_p1_con_contadores_y_alertas_derivadas(registros):
    conteos = dict.fromkeys(job_p1.CLAVES_RESUMEN, 0) | {"recibidas": 3, "nuevas": 2, "duplicadas": 1,
                                                         "revision": 1, "sin_tiempo": 1}
    with contexto_corrida("p1"):
        registrar_resumen_p1(logging.getLogger("radicacion.app.job_p1"), conteos, 12.3456)
    resumen, *alertas = registros()
    assert resumen["evento"] == EVENTO_RESUMEN_P1 and resumen["severity"] == "INFO" and resumen["job"] == "p1"
    assert {k: resumen["resumen"][k] for k in ("recibidas", "nuevas", "duplicadas", "complementos", "aplazadas",
                                               "revision", "errores")} == {
        "recibidas": 3, "nuevas": 2, "duplicadas": 1, "complementos": 0, "aplazadas": 0, "revision": 1, "errores": 0}
    assert resumen["resumen"]["duracion_s"] == 12.346
    assert {(a["alerta"], a["severity"]) for a in alertas} == {("RAD-P1-REVISION", "WARNING"),
                                                              ("RAD-P1-SIN-TIEMPO", "WARNING")}


def test_resumen_p2_agrega_las_fases(registros):
    fases = {
        "analisis": dict.fromkeys(job_p2.CLAVES_ANALISIS, 0) | {"atendidas": 5, "radicadas": 2, "al_formulario": 2,
                                                                "aplazadas": 1, "fase_interrumpida": 0},
        "pendientes": dict.fromkeys(job_p2.CLAVES_PENDIENTES, 0) | {"radicadas": 1, "siguen_aplazadas": 1,
                                                                    "errores": 1, "fase_interrumpida": 0},
        "conciliacion": {"conciliadas": 3, "sin_conciliar": 1, "errores": 0, "deshabilitada": 0,
                         "detenida_por_fallas": 1, "fase_interrumpida": 0},
    }
    with contexto_corrida("p2"):
        registrar_resumen_p2(logging.getLogger("radicacion.app.job_p2"), fases, 4.0, 7)
    resumen, alerta = registros()
    r = resumen["resumen"]
    assert resumen["evento"] == EVENTO_RESUMEN_P2
    assert (r["analizados"], r["radicados"], r["enviados_formulario"], r["aplazados"], r["conciliados"],
            r["sin_conciliar"], r["errores"], r["llamadas_ia"], r["duracion_s"]) == (5, 3, 2, 2, 3, 1, 1, 7, 4.0)
    assert alerta["alerta"] == "RAD-P2-DETENIDA" and alerta["severity"] == "ERROR"


def test_catalogo_cubre_todos_los_codigos_de_alerta():
    import radicacion.app.job_p1 as m1
    import radicacion.app.job_p2 as m2
    import radicacion.p2_analisis.conciliacion as m3
    import radicacion.p2_analisis.pipeline as m4
    import radicacion.p2_analisis.verificacion as m6
    import radicacion.transversal.observabilidad as m5

    codigos = {v for m in (m1, m2, m3, m4, m5, m6) for k, v in vars(m).items()
               if (k.startswith("ALERTA_") or k.startswith("EVENTO_")) and isinstance(v, str)}
    assert codigos and codigos <= set(CATALOGO)
    for e in CATALOGO.values():
        assert re.fullmatch(r"RAD-[A-Z0-9-]+", e.codigo) and e.job in ("p1", "p2", "servicio")
        assert e.severidad in ("INFO", "WARNING", "ERROR", "CRITICAL") and e.descripcion and e.accion
        assert e.alerta == (e.severidad != "INFO")


def test_toda_alerta_escrita_en_el_codigo_esta_en_el_catalogo():
    raiz = Path(__file__).resolve().parents[2] / "radicacion"
    codigo = re.compile(r"RAD-[A-Z0-9]+(?:-[A-Z0-9]+)+")
    escritos = {nodo.value for ruta in raiz.rglob("*.py") for nodo in ast.walk(ast.parse(ruta.read_text("utf-8")))
                if isinstance(nodo, ast.Constant) and isinstance(nodo.value, str) and codigo.fullmatch(nodo.value)}
    assert {"RAD-P1-ORIGINAL-ALTERADO", "RAD-SERVICIO-ENTREGA-AGOTADA"} <= escritos
    assert escritos <= set(CATALOGO), sorted(escritos - set(CATALOGO))


def test_corta_circuitos_cuenta_las_llamadas_hechas():
    circuito = CortaCircuitos(1, 60.0, nombre="prueba_conteo")
    antes = CONTADORES.valor("llamadas_prueba_conteo")
    circuito.llamar(lambda: "ok")
    with pytest.raises(ValueError):
        circuito.llamar(lambda: (_ for _ in ()).throw(ValueError("x")))
    with pytest.raises(RuntimeError):
        circuito.llamar(lambda: "no se llama")
    assert CONTADORES.valor("llamadas_prueba_conteo") - antes == 2


def test_conflicto_de_escritura_concurrente_de_bigquery_es_transitorio():
    class BadRequest(Exception):
        code = 400

    mensaje = ("400 Could not serialize access to table proyecto-ejemplo:radicacion.casos due to concurrent "
               "update")
    assert es_falla_transitoria(BadRequest(mensaje))
    assert not es_falla_transitoria(BadRequest("400 Invalid field name"))


def test_falla_al_listar_el_analisis_no_impide_pendientes_ni_conciliacion(cfg, registros, monkeypatch):
    c = construir_p2(cfg)
    llamadas: list[str] = []
    casos_por_estado, casos_por_conciliar = c.kb.casos_por_estado, c.kb.casos_por_conciliar

    def caida(*_a, **_k):
        raise ConnectionError("503 servicio no disponible")

    monkeypatch.setattr(c.kb, "solicitudes_por_analizar", caida)
    monkeypatch.setattr(c.kb, "casos_por_estado",
                        lambda *a, **k: llamadas.append("pendientes") or casos_por_estado(*a, **k))
    monkeypatch.setattr(c.kb, "casos_por_conciliar",
                        lambda *a, **k: llamadas.append("conciliacion") or casos_por_conciliar(*a, **k))
    with contexto_corrida("p2"):
        resumen = job_p2.ejecutar(c)
    assert resumen["analisis"]["fase_interrumpida"] == 1 and resumen["analisis"]["errores"] == 1
    assert resumen["pendientes"]["fase_interrumpida"] == 0 and resumen["conciliacion"]["fase_interrumpida"] == 0
    assert "pendientes" in llamadas and "conciliacion" in llamadas
    alerta = next(r for r in registros() if r.get("alerta") == ALERTA_P2_FASE)
    assert alerta["fase"] == "analisis" and alerta["transitoria"] is True and alerta["job"] == "p2"
    assert "503" not in alerta["message"]


def test_falla_al_listar_pendientes_no_impide_la_conciliacion(cfg, registros, monkeypatch):
    c = construir_p2(cfg)
    conciliar = c.kb.casos_por_conciliar
    llamadas: list[str] = []
    monkeypatch.setattr(c.kb, "casos_por_estado", lambda *a, **k: (_ for _ in ()).throw(TimeoutError("lento")))
    monkeypatch.setattr(c.kb, "casos_por_conciliar", lambda *a, **k: llamadas.append("c") or conciliar(*a, **k))
    resumen = job_p2.ejecutar(c)
    assert resumen["pendientes"]["fase_interrumpida"] == 1 and llamadas == ["c"]
    assert resumen["conciliacion"]["fase_interrumpida"] == 0


def test_main_registra_la_corrida_fallida_al_arrancar(monkeypatch, capsys):
    import radicacion.app.contenedor as contenedor

    def incompleta(*_a, **_k):
        raise ConfiguracionIncompleta("faltan parámetros: RAD_SGDEA_URL")

    raiz = logging.getLogger()
    handlers, nivel = list(raiz.handlers), raiz.level
    monkeypatch.setattr(contenedor, "construir_p2", incompleta)
    try:
        assert job_p2.main() == 1
    finally:
        raiz.handlers[:] = handlers
        raiz.setLevel(nivel)
    registro = json.loads(capsys.readouterr().err.strip().splitlines()[-1])
    assert registro["severity"] == "CRITICAL" and registro["alerta"] == "RAD-P2-CORRIDA-FALLIDA"
    assert registro["job"] == "p2" and "RAD_SGDEA_URL" in registro["exception"]


def test_logs_de_p1_y_p2_sin_nombre_cedula_ni_correo(cfg, registros, tmp_path):
    entrada = tmp_path / "entrada"
    entrada.mkdir()
    (entrada / "pqrd.json").write_text(json.dumps({
        "canal": "formulario_web", "remitente": CORREO, "asunto": f"Queja de {NOMBRE}",
        "cuerpo": f"Mi nombre es {NOMBRE}, cédula {CEDULA}, correo {CORREO}. Presento una queja por la demora "
                  "en el pago de mi incapacidad y solicito respuesta.",
        "campos": {"nombres": NOMBRE, "numero_documento": CEDULA, "correo": CORREO, "tipo_solicitud": "Queja"},
        "id_externo": "web-pii-0001"}, ensure_ascii=False), encoding="utf-8")
    llamadas = CONTADORES.valor(LLAMADAS_IA)
    with contexto_corrida("p1"):
        conteos = job_p1.ejecutar(construir_p1(cfg), FuenteCarpeta(entrada), 5)
        registrar_resumen_p1(logging.getLogger("radicacion.app.job_p1"), conteos, 1.0)
    with contexto_corrida("p2"):
        fases = job_p2.ejecutar(construir_p2(cfg))
        resumen = registrar_resumen_p2(logging.getLogger("radicacion.app.job_p2"), fases, 1.0,
                                       CONTADORES.valor(LLAMADAS_IA) - llamadas)
    texto = registros.texto()
    for dato in (NOMBRE, "Valentina", "Quiroga", CEDULA, CEDULA_DIGITOS, CORREO, "valentina.quiroga"):
        assert dato not in texto, dato
    lineas = registros()
    assert conteos["nuevas"] == 1 and resumen["analizados"] == 1 and resumen["llamadas_ia"] >= 1
    assert {r["evento"] for r in lineas if r.get("evento", "").endswith("RESUMEN")} == {EVENTO_RESUMEN_P1,
                                                                                         EVENTO_RESUMEN_P2}
    assert all(r["job"] in ("p1", "p2") and r["corrida_id"].startswith(r["job"] + "_") for r in lineas)


def test_el_numero_de_radicado_no_se_enmascara_y_el_resto_si(registros):
    logging.getLogger("radicacion.prueba").info("radicacion: numero recibido", extra={
        "numero_radicado": "ENT-2026-000123456", "id_sgdea": "9876543210", "dato": "cédula 1012345678"})
    linea = registros()[-1]
    assert linea["numero_radicado"] == "ENT-2026-000123456" and linea["id_sgdea"] == "9876543210"
    assert "1012345678" not in linea["dato"]
