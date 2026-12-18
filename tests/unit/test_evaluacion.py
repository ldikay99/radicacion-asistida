"""Evaluación de calidad: formato de etiquetas, corpus sintético, métricas, curva de umbral y conciliación."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest
from PIL import Image

from radicacion.dominio.modelos import (
    Caso,
    Conciliacion,
    EstadoCampo,
    EstadoConciliacion,
    EstadoSolicitud,
    OrigenDecision,
    ResultadoValidacion,
    SugerenciaIA,
    TipoGestion,
)
from radicacion.evaluacion import corpus, escaneos
from radicacion.evaluacion.ejecucion import LlamadaOCR, OCRMedido, paginas_ocr, pares_conciliados
from radicacion.evaluacion.etiquetas import Etiqueta, cargar_etiquetas, id_externo
from radicacion.evaluacion.informe import texto
from radicacion.evaluacion.metricas import UMBRALES_CURVA, Observacion, PaginaOCR, evaluar, lectura_ocr
from radicacion.puertos import OpcionesOCR, ResultadoOCR


def obs(id: str, decision: str, confianza: float, tipo: str | None = "pqrd", subtipo: str | None = "queja",
        bloqueos: tuple[str, ...] = (), **valores: str) -> Observacion:
    motivos = (*bloqueos, "confianza_bajo_umbral") if decision == "formulario" else ()
    return Observacion(id, f"sol_{id}", decision, confianza, frozenset(bloqueos), motivos, tipo, subtipo, valores)


def et(id: str, destino: str = "automatica", tipo: str | None = "pqrd", subtipo: str | None = "queja",
       **campos: str | None) -> Etiqueta:
    return Etiqueta(id, tipo, subtipo, destino, campos)


@pytest.fixture()
def pares():
    return [
        (obs("a", "automatica", 0.95, documento_afectado="1012345678"), et("a", documento_afectado="1012345678")),
        (obs("b", "automatica", 0.92, documento_afectado="80999888"), et("b", documento_afectado="52123456")),
        (obs("c", "formulario", 0.85, documento_afectado="1.234.567"), et("c", documento_afectado="1234567")),
        (obs("d", "formulario", 0.95, tipo="tutela", bloqueos=("hallazgo_seguridad",)),
         et("d", destino="formulario", documento_afectado=None)),
        (obs("e", "automatica", 0.97, subtipo="peticion"), et("e")),
        (Observacion("f", None, "sin_caso"), et("f", destino="formulario")),
    ]


def test_metricas_de_clasificacion_campos_y_decision(pares):
    informe = evaluar(pares, umbral=0.9)
    c, d, campo = informe["clasificacion"], informe["decision"], informe["campos"]["documento_afectado"]
    assert c["evaluadas"] == 6 and c["exactitud"] == round(4 / 6, 4) and c["exactitud_subtipo"] == round(4 / 6, 4)
    assert c["confusiones"] == {"pqrd->tutela": 1, "pqrd->sin_sugerencia": 1}
    assert campo == {"esperados": 3, "sugeridos": 3, "correctos": 2, "precision": round(2 / 3, 4),
                     "cobertura": round(2 / 3, 4)}
    assert (d["automaticas"], d["automaticas_equivocadas"], d["al_formulario"], d["sin_caso"]) == (3, 2, 2, 1)
    assert d["tasa_automatica"] == 0.5 and d["tasa_automatica_equivocada"] == round(2 / 3, 4)
    assert d["tasa_automatica_equivocada_sobre_total"] == round(2 / 6, 4)
    assert d["automatizables_enviadas_al_formulario"] == 1
    assert informe["motivos_formulario"] == {"confianza_bajo_umbral": 2, "hallazgo_seguridad": 1}
    equivocadas = {k["id"]: k["errores"] for k in informe["casos"] if k["automatica_equivocada"]}
    assert equivocadas == {"b": ["campo:documento_afectado"], "e": ["subtipo"]}


def test_curva_de_umbral_y_recomendacion(pares):
    informe = evaluar(pares, umbral=0.9)
    curva = {p["umbral"]: p for p in informe["curva_umbral"]}
    assert tuple(curva) == UMBRALES_CURVA and UMBRALES_CURVA[0] == 0.80 and UMBRALES_CURVA[-1] == 0.99
    assert (curva[0.85]["automaticas"], curva[0.85]["automaticas_equivocadas"]) == (4, 2)
    assert (curva[0.93]["automaticas"], curva[0.93]["automaticas_equivocadas"]) == (2, 1)
    assert (curva[0.96]["automaticas"], curva[0.96]["automaticas_equivocadas"]) == (1, 1)
    assert curva[0.99]["automaticas"] == 0
    assert informe["umbral_recomendado"]["umbral"] is None
    recomendado = evaluar(pares, umbral=0.9, tolerancia=0.5)["umbral_recomendado"]
    assert recomendado["umbral"] == 0.80 and recomendado["tasa_automatica_equivocada"] == 0.5
    correctas = [(o, e) for o, e in pares if o.id in ("a", "c", "d")]
    assert evaluar(correctas, umbral=0.9)["umbral_recomendado"]["umbral"] == 0.80


def test_automatica_que_debia_ir_al_formulario_es_equivocada():
    pares = [(obs("x", "automatica", 0.95), et("x", destino="formulario"))]
    informe = evaluar(pares, umbral=0.9)
    assert informe["decision"]["automaticas_equivocadas"] == 1
    assert "debia_ir_al_formulario" in texto(informe)


def test_resumen_legible_sin_valores_de_campos(pares):
    informe = evaluar(pares, umbral=0.9)
    salida = texto(informe) + json.dumps(informe)
    assert "Curva de umbral" in salida and "0.99" in salida
    assert all(v not in salida for v in ("1012345678", "80999888", "52123456", "1.234.567"))


def test_etiquetas_validan_el_formato(tmp_path):
    with pytest.raises(ValueError):
        Etiqueta.desde_dict({"archivo": "a.json", "destino": "manual"})
    with pytest.raises(ValueError):
        Etiqueta.desde_dict({"archivo": "../a.json"})
    with pytest.raises(ValueError):
        Etiqueta.desde_dict({"archivo": "a.json", "tipo_gestion": "otro"})
    (tmp_path / "solicitudes").mkdir()
    (tmp_path / "etiquetas.json").write_text(json.dumps({"solicitudes": [{"archivo": "falta.json"}]}),
                                             encoding="utf-8")
    with pytest.raises(ValueError):
        cargar_etiquetas(tmp_path)


def test_corpus_sintetico_etiquetado_con_casos_dificiles(tmp_path):
    destino = corpus.generar(tmp_path / "corpus")
    etiquetas = cargar_etiquetas(destino)
    assert len(etiquetas) == len(corpus.casos()) >= 20
    dificultades = {d for e in etiquetas.values() for d in e.dificultad}
    assert {"cedula_con_puntos", "nit_con_dv", "nit_dv_invalido", "fecha_dd_mm_aaaa", "fecha_en_texto", "fecha_iso",
            "escaneo_baja_calidad", "escaneo_ilegible", "documento_faltante", "documento_protegido",
            "instruccion_oculta", "duplicado"} <= dificultades
    assert {e.destino for e in etiquetas.values()} == {"automatica", "formulario"}
    tipos = {e.tipo_gestion for e in etiquetas.values() if e.tipo_gestion}
    assert tipos == {t.value for t in TipoGestion} - {"no_determinado", "no_corresponde"}
    solicitudes = destino / "solicitudes"
    ids = [id_externo(solicitudes / a) for a in etiquetas]
    assert len(set(ids)) == len(ids)
    assert (solicitudes / "anexos" / "ev_17_solicitud_escaneada.png.ocr.conf").read_text().strip() == "0.3"
    assert corpus.DV_EMPRESA != corpus.DV_ERRADO


def test_corpus_de_escaneos_degradados(tmp_path):
    destino = escaneos.generar(tmp_path / "escaneos")
    etiquetas = cargar_etiquetas(destino)
    assert len(etiquetas) == len(escaneos.DEGRADACIONES) * len(escaneos.PERSONAS)
    assert {e.dificultad[1] for e in etiquetas.values()} == set(escaneos.DEGRADACIONES)
    assert all(e.dificultad[0] == "escaneo" and e.campos["numero_siniestro"] for e in etiquetas.values())
    anexos = destino / "solicitudes" / "anexos"
    foto = Image.open(anexos / "esc_foto_celular_horizontal_1.jpg")
    assert foto.format == "JPEG" and foto.size == (4032, 3024)
    baja = Image.open(anexos / "esc_resolucion_75ppp_1.png")
    assert baja.width == round(escaneos.CARTA[0] * 75 / escaneos.PPP)
    assert "C.C. 1.012.345.678" in (anexos / "esc_limpio_300ppp_1.png.ocr.txt").read_text(encoding="utf-8")


def test_ocr_medido_agrupa_las_llamadas_por_pagina():
    class Motor:
        def leer_imagen(self, contenido, mime, opciones=None):
            return ResultadoOCR(texto="x", motor="m", version="1", confianza_media=0.5 if contenido == b"a" else 0.9)

    medido = OCRMedido(Motor())
    medido.leer_imagen(b"a", "image/png", OpcionesOCR(clave="sha1:1"))
    medido.leer_imagen(b"b", "image/png", OpcionesOCR(calidad_imagen=True, clave="sha1:1"))
    medido.leer_imagen(b"b", "image/png", OpcionesOCR(clave="sha2:1"))
    paginas = {p.archivo: p for p in paginas_ocr(medido.llamadas, {"sha1": "uno.json"})}
    assert paginas["uno.json"].primera == 0.5 and paginas["uno.json"].final == 0.9 and paginas["uno.json"].reintento
    assert paginas[None].primera == paginas[None].final == 0.9 and not paginas[None].reintento
    assert paginas_ocr([LlamadaOCR("sha3:2", False, None, 1.0)], {})[0].final is None

    class Caido:
        def leer_imagen(self, contenido, mime, opciones=None):
            raise RuntimeError("Tesseract process timeout")

    caido = OCRMedido(Caido())
    with pytest.raises(RuntimeError):
        caido.leer_imagen(b"a", "image/png", OpcionesOCR(clave="sha4:1"))
    assert caido.llamadas[0].clave == "sha4:1" and caido.llamadas[0].confianza is None


def test_lectura_ocr_por_dificultad_con_los_umbrales_de_la_cascada():
    etiquetas = {"a.json": Etiqueta("a.json", dificultad=("escaneo", "ruido")),
                 "b.json": Etiqueta("b.json", dificultad=("escaneo", "foto"))}
    paginas = [PaginaOCR("a.json", 0.70, 0.85, True, 2.0), PaginaOCR("b.json", 0.40, 0.50, True, 4.0),
               PaginaOCR("b.json", None, None, False, 1.0), PaginaOCR(None, 0.95, 0.95, False, 1.0)]
    lectura = lectura_ocr(paginas, etiquetas)
    grupos = lectura["por_dificultad"]
    assert list(grupos) == ["todas", "escaneo", "foto", "ruido", "sin_etiqueta"]
    assert (lectura["umbral_vision"], lectura["umbral_dudosa"]) == (0.80, 0.55)
    assert grupos["todas"]["paginas"] == 4 and grupos["escaneo"]["paginas"] == 3
    assert grupos["foto"] == {"paginas": 2, "confianza_primera_media": 0.4, "confianza_final_media": 0.25,
                              "confianza_final_minima": 0.0, "con_reintento": 1, "bajo_vision": 2, "bajo_dudosa": 2,
                              "segundos_por_pagina": 2.5, "segundos_maximo": 4.0}
    assert grupos["ruido"]["bajo_vision"] == 0 and grupos["sin_etiqueta"]["paginas"] == 1
    informe = {**evaluar([], umbral=0.9), "lectura_ocr": lectura}
    assert "Lectura OCR (visión < 0.80, dudosa < 0.55)" in texto(informe)


def _caso_conciliado(sid: str, sugerido: str, final: str, confianza: float, origen: OrigenDecision,
                     metodo: str = "referencia") -> Caso:
    momento = datetime(2026, 3, 1, tzinfo=timezone.utc)
    return Caso(
        solicitud_id=sid, estado=EstadoSolicitud.RADICADA, origen_decision=origen,
        motivos_revision=["confianza_bajo_umbral"] if origen == OrigenDecision.RADICADOR else [],
        sugerencia=SugerenciaIA(tipo_gestion=TipoGestion.PQRD, subtipo="queja", confianza=0.95, justificacion="x"),
        validacion=ResultadoValidacion(valido=True, confianza_ajustada=confianza,
                                       campos=[EstadoCampo(campo="documento_afectado", valor=sugerido)]),
        conciliacion=Conciliacion(estado=EstadoConciliacion.CONCILIADA, desde=momento, metodo=metodo,
                                  valores_finales={"documento_afectado": final}))


def test_evaluacion_desde_la_conciliacion():
    class KB:
        def casos_por_estado(self, estados, limite=100, *, filtro=None):
            assert estados == [EstadoSolicitud.RADICADA]
            return [_caso_conciliado("sol_1", "1012345678", "1012345678", 0.95, OrigenDecision.RADICADOR),
                    _caso_conciliado("sol_2", "80999888", "52123456", 0.92, OrigenDecision.RADICADOR),
                    _caso_conciliado("sol_3", "1234567", "1234567", 0.97, OrigenDecision.AUTOMATICA,
                                     metodo="respuesta_radicacion")]

    pares = pares_conciliados(KB(), 10)
    assert [o.id for o, _ in pares] == ["sol_1", "sol_2"]
    informe = evaluar(pares, umbral=0.9)
    assert informe["campos"]["documento_afectado"]["precision"] == 0.5
    curva = {p["umbral"]: p for p in informe["curva_umbral"]}
    assert (curva[0.90]["automaticas"], curva[0.90]["automaticas_equivocadas"]) == (2, 1)
    assert (curva[0.93]["automaticas"], curva[0.93]["automaticas_equivocadas"]) == (1, 0)
    assert informe["umbral_recomendado"]["umbral"] == 0.93
