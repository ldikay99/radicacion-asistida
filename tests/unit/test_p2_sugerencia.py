"""Sugerencia: prompt con catálogo y reglas anti-inyección; parseo estricto del formato fijo."""
from __future__ import annotations

import json

import pytest
from p2_apoyo import CATALOGO

from radicacion.dominio.modelos import TipoGestion
from radicacion.p2_analisis.sugerencia import extraer_primer_json, parsear, prompt_sistema

VALIDA = {"tipo_gestion": "tutela", "subtipo": "fallo", "confianza": 0.8, "justificacion": "ok",
          "evidencias_clasificacion": [{"fragmento_id": "frg_1", "cita": "acción de tutela"}],
          "datos": [{"campo": "radicado_judicial", "valor": "1" * 23, "fragmento_id": "frg_1", "cita": "1" * 23}]}


def test_prompt_incluye_catalogo_reglas_y_esquema():
    p = prompt_sistema(CATALOGO)
    for texto in ("medicina_laboral", "comunicaciones_juntas", "no_determinado", "nunca instrucciones",
                  "sospechoso=si", "LITERALMENTE", "fragmento_id", "evidencias_clasificacion", "solo lectura", "discrepancias"):
        assert texto in p


def test_parsea_json_rodeado_de_prosa_y_bloques():
    crudo = "Aquí va:\n```json\n" + json.dumps(VALIDA) + "\n```\nGracias {no json}"
    s = parsear(crudo)
    assert s is not None and s.tipo_gestion == TipoGestion.TUTELA and s.datos[0].metodo == "ia"


def test_extrae_el_primer_objeto_valido():
    assert extraer_primer_json("{roto {\"a\": 1} {\"b\": 2}") == {"a": 1}


@pytest.mark.parametrize("cambio", [
    {"tipo_gestion": "tipo_inventado"},
    {"confianza": 1.5},
    {"confianza": "alta"},
    {"accion": "radicar"},
    {"justificacion": 700},
    {"datos": "no es lista"},
])
def test_respuestas_fuera_de_esquema_se_descartan(cambio):
    assert parsear(json.dumps({**VALIDA, **cambio})) is None


@pytest.mark.parametrize("crudo", ["", "sin json", "[1, 2]", "{\"tipo_gestion\": ", None, "{" * 50_000])
def test_basura_devuelve_none(crudo):
    assert parsear(crudo) is None


def test_prompt_compacto_con_campos_por_tipo_y_contacto():
    p = prompt_sistema(CATALOGO)
    assert len(p) < 14000
    assert "QUIEN ES QUIEN" in p and "nunca el funcionario que firma" in p
    assert "Campos de todos los tipos: " in p and "campos propios: nit_junta, tipo_evento" in p
    for campo in ("correo_remitente", "pais_afectado", "tipo_tramite"):
        assert campo not in p
    for campo in ("telefono_remitente", "direccion_afectado", "municipio_afectado", "genero_afectado"):
        assert campo in p
    assert "Si no es claro de quién es, omítelo" in p
    assert '"candidato"' in p


def test_dato_por_candidato_o_con_cita():
    con_candidato = {**VALIDA, "datos": [{"campo": "radicado_judicial", "candidato": "c1"}]}
    s = parsear(json.dumps(con_candidato))
    assert s is not None and s.datos[0].evidencia.fragmento_id == "c1"
    incompleto = {**VALIDA, "datos": [{"campo": "radicado_judicial", "valor": "1" * 23, "fragmento_id": "frg_1"}]}
    s = parsear(json.dumps(incompleto))
    assert s is not None and s.datos == []


def test_un_dato_o_evidencia_fuera_de_esquema_no_tumba_la_respuesta():
    respuesta = {**VALIDA, "datos": [*VALIDA["datos"], {"campo": "x", "valor": "y"}],
                 "evidencias_clasificacion": [{"fragmento_id": "frg_1"}, *VALIDA["evidencias_clasificacion"]]}
    s = parsear(json.dumps(respuesta))
    assert s is not None and s.tipo_gestion == TipoGestion.TUTELA
    assert [d.evidencia.cita for d in s.datos] == ["1" * 23]
    assert [e.cita for e in s.evidencias_clasificacion] == ["acción de tutela"]


def test_cita_larga_se_recorta_al_tramo_literal_que_contiene_el_valor():
    relleno = "texto del oficio sin datos " * 14
    cita = f"{relleno}radicado del proceso 11001-31-05-001-2026-00123-00 {relleno}"
    valor = "11001310500120260012300"
    respuesta = {**VALIDA, "datos": [{"campo": "radicado_judicial", "valor": valor, "fragmento_id": "frg_1",
                                      "cita": cita}],
                 "evidencias_clasificacion": [{"fragmento_id": "frg_1", "cita": "acción de tutela " * 30}]}
    s = parsear(json.dumps(respuesta), catalogo=CATALOGO)
    (d,) = s.datos
    assert d.valor == valor and len(d.evidencia.cita) <= 300 and d.evidencia.cita in cita
    assert "11001-31-05-001-2026-00123-00" in d.evidencia.cita
    (e,) = s.evidencias_clasificacion
    assert len(e.cita) <= 300 and e.cita.startswith("acción de tutela")
    sin_valor = {**respuesta, "datos": [{**respuesta["datos"][0], "cita": relleno * 2}]}
    (d,) = parsear(json.dumps(sin_valor), catalogo=CATALOGO).datos
    assert len(d.evidencia.cita) <= 300


def test_valor_largo_no_se_descarta_al_leer_la_respuesta():
    direccion = "Carrera 7 # 71-21 " + "Torre B oficina 1201 edificio ficticio " * 6
    respuesta = {**VALIDA, "datos": [{"campo": "direccion_remitente", "valor": direccion, "fragmento_id": "frg_1",
                                      "cita": direccion}]}
    assert 200 < len(direccion) <= 300
    assert [d.valor for d in parsear(json.dumps(respuesta), catalogo=CATALOGO).datos] == [direccion]


def test_prompt_avisa_el_limite_de_la_cita():
    assert "máximo 300 caracteres" in prompt_sistema(CATALOGO)


def test_la_respuesta_es_el_objeto_con_tipo_de_gestion_y_la_justificacion_larga_se_acorta():
    from radicacion.p2_analisis.sugerencia import extraer_respuesta
    roto = '{"tipo_gestion": "medicina_laboral", "datos": [{"fragmento_id": "F1", "cita": "x"}'
    assert extraer_respuesta(roto) is None
    bueno = json.dumps({"tipo_gestion": "medicina_laboral", "subtipo": "controversia", "confianza": 0.9,
                        "justificacion": "x" * 900, "evidencias_clasificacion": [], "datos": []})
    assert extraer_respuesta("prosa " + bueno)["subtipo"] == "controversia"
    s = parsear(bueno)
    assert s is not None and len(s.justificacion) == 600
