"""Una respuesta bien leída pero con otra forma no puede perder los datos (datos ficticios)."""
from __future__ import annotations

import json

import pytest

from radicacion.campos import valor_en_cita
from radicacion.campos.validadores import casilla_de_sexo, genero_en_casilla
from radicacion.dominio.modelos import TipoGestion
from radicacion.p2_analisis.sugerencia import parsear

CEDULA = {"campo": "documento_afectado", "valor": "1000234567", "fragmento_id": "f1", "cita": "NUMERO 1.000.234.567"}
SEXO = {"campo": "genero_afectado", "valor": "MUJER", "fragmento_id": "f1", "cita": "SEXO F"}


def _respuesta(**cambios):
    base = {"tipo_gestion": "medicina_laboral", "subtipo": None, "confianza": 0.9, "justificacion": "j",
            "evidencias_clasificacion": [], "datos": [CEDULA, SEXO], "discrepancias": []}
    return json.dumps({k: v for k, v in {**base, **cambios}.items() if v is not ...})


@pytest.mark.parametrize("cambios", [
    {}, {"notas": "sobra"}, {"datos": [{**CEDULA, "confianza": 0.9, "pagina": 2}, {**SEXO, "tipo": "x"}]},
    {"datos": [{**CEDULA, "valor": 1000234567}, SEXO]},
    {"datos": {d["campo"]: {k: v for k, v in d.items() if k != "campo"} for d in (CEDULA, SEXO)}},
    {"discrepancias": [{"campo": "nombre_afectado", "detalle": "x"}]}, {"discrepancias": None},
    {"discrepancias": [f"c{i}" for i in range(40)]},
    {"evidencias_clasificacion": [{"fragmento_id": "f1", "cita": "c"}] * 25},
    {"justificacion": ...}, {"justificacion": 7}, {"justificacion": "j" * 5000}, {"confianza": "alta"},
    {"confianza": ...}, {"confianza": None}, {"confianza": "0,9"}, {"confianza": 90}, {"subtipo": "null"},
    {"tipo_gestion": "Medicina Laboral"}, {"tipo_gestion": "otro_tramite"}, {"tipo_gestion": None},
])
def test_los_datos_no_se_pierden_por_la_forma(cambios):
    sugerencia = parsear(_respuesta(**cambios))
    assert [(d.campo, d.valor) for d in sugerencia.datos] == [("documento_afectado", "1000234567"),
                                                             ("genero_afectado", "MUJER")]


def test_mas_de_cuarenta_datos_se_conservan():
    assert len(parsear(_respuesta(datos=[CEDULA] * 60)).datos) == 60


@pytest.mark.parametrize("valor,esperada", [(0.9, 0.9), ("0,9", 0.9), ("90 %", 0.9), (90, 0.9), ("alta", 0), (1.5, 0),
                                            (-1, 0), (True, 0), (None, 0), ("nan", 0)])
def test_la_confianza_que_no_se_entiende_es_cero(valor, esperada):
    assert parsear(_respuesta(confianza=valor)).confianza == pytest.approx(esperada)


def test_un_tipo_inventado_queda_sin_determinar():
    assert parsear(_respuesta(tipo_gestion="Medicina Laboral")).tipo_gestion == TipoGestion.MEDICINA_LABORAL
    assert parsear(_respuesta(tipo_gestion="radicar_ya")).tipo_gestion == TipoGestion.NO_DETERMINADO


@pytest.mark.parametrize("cita,genero", [
    ("SEXO M", "HOMBRE"), ("SEXO: F", "MUJER"), ("1.72 O+ M ESTATURA G.S. RH SEXO", "HOMBRE"), ("GENERO (M)", "HOMBRE"),
    ("1.60 A- F ESTATURA G.S. RH SEXO", "MUJER"), ("Sexo: M X F", "HOMBRE"), ("Sexo: M F X", "MUJER"),
    ("SEXO H M X", "MUJER"), ("SEXO H X M", "HOMBRE"), ("SEXO M F", None), ("Sexo H / M", None), ("M", None),
    ("Sexo femenino", None), ("SEXO 12 M NAC", None), ("Edad/Sexo: 60a/M", "HOMBRE"), ("Edad/Sexo: 45a/íF", "MUJER"),
    ("Edad/Sexo: 60a/|M", "HOMBRE")])
def test_sexo_por_la_casilla(cita, genero):
    assert genero_en_casilla(cita) == genero


def test_el_sexo_se_comprueba_contra_la_casilla():
    assert valor_en_cita("genero", "HOMBRE", "SEXO M") and valor_en_cita("genero", "M", "SEXO M")
    assert valor_en_cita("genero", "MUJER", "SEXO F") and valor_en_cita("genero", "F", "SEXO F")
    assert valor_en_cita("genero", "MUJER", "Sexo: femenino") and valor_en_cita("genero", "MUJER", "la señora Ana")
    assert not valor_en_cita("genero", "MUJER", "SEXO M") and not valor_en_cita("genero", "MUJER", "Sexo: M X F")
    assert not valor_en_cita("genero", "MUJER", "SEXO M F") and not valor_en_cita("genero", "HOMBRE", "M")


@pytest.mark.parametrize("texto,letra,casilla", [
    ("FECHA 01-ENE-1980\n1.72   O+  M\nESTATURA G.S. RH SEXO", "M", "M ESTATURA G.S. RH SEXO"),
    ("Nombre: Ana Sexo: F Edad 40", "F", "Sexo: F"), ("SEXO M ... SEXO F", "X", None), ("Sexo: M F", "F", None),
    ("sin rotulo M", "M", None)])
def test_la_letra_suelta_se_cita_con_su_casilla(texto, letra, casilla):
    assert casilla_de_sexo(texto, letra) == casilla
