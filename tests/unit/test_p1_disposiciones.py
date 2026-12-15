"""P1: el rótulo y el valor se relacionan en cualquier orden y disposición (datos inventados)."""
from __future__ import annotations

import pytest
from test_p1_extraccion import valores

from radicacion.campos import valor_en_cita
from radicacion.campos.documentos import etiqueta_contradice


@pytest.mark.parametrize("texto,esperado", [
    ("NOMBRE | TIPO DOC | NÚMERO\nAna Ficticia Pérez | CC | 1.000.456.123", "CC 1000456123"),
    ("NOMBRE\tTIPO DOC\tNÚMERO\nAna Ficticia Pérez\tCC\t1.000.456.123", "CC 1000456123"),
    ("NOMBRE      TIPO DOC      NÚMERO\nAna Ficticia Pérez      CC      1.000.456.123", "CC 1000456123"),
    ("Ana Ficticia Pérez 1.000.456.123 C.C.", "CC 1000456123"),
    ("documento 1.000.456.123 (cédula de ciudadanía)", "CC 1000456123"),
    ("Número de documento\n1.000.456.123\nTipo de documento\nCédula de ciudadanía", "CC 1000456123"),
    ("Tipo de documento: Cédula de ciudadanía\nNúmero de documento: 1.000.456.123", "CC 1000456123"),
])
def test_documento_en_cualquier_disposicion(texto, esperado):
    assert valores(texto, "documento_identidad") == [esperado]


def test_siniestro_en_tabla():
    assert valores("Siniestro | Fecha\n601248753 | 14/08/2025", "numero_siniestro") == ["601248753"]


def test_nit_con_dv_en_un_membrete_es_candidato_sin_rotulo():
    texto = "EMPRESA FICTICIA DE SERVICIOS S.A.S.\n900.456.781-6\nCalle 1 # 2-3"
    assert valores(texto, "nit_sin_rotulo") == ["900456781"]
    assert valores(texto, "nit") == []
    assert valores("Factura 900.456.781-5", "nit_sin_rotulo") == []


@pytest.mark.parametrize("cita", [
    "C.C. 1.000.456.123", "C.C. 1'000.456.123", "C.C. 1’000.456.123", "C.C. 1 . 000 . 456 . 123", "C.C. 1-000-456-123",
    "C.C. 1.OOO.456.123", "C.C. l.000.456.123", "Ana Ficticia Pérez 1.000.456.123 C.C.",
    "NOMBRE | TIPO DOC | NÚMERO\nAna Ficticia Pérez | CC | 1.000.456.123",
])
def test_el_valor_correcto_esta_en_la_cita_con_cualquier_formato(cita):
    assert valor_en_cita("documento", "CC 1000456123", cita)
    assert etiqueta_contradice("documento", "CC 1000456123", cita) is None


@pytest.mark.parametrize("cita", ["NIT No. 900-456-781-6", "NIT 900.456.781-6", "900 456 781 - 6", "NIT 9004567816"])
def test_el_nit_correcto_esta_en_la_cita_con_cualquier_formato(cita):
    assert valor_en_cita("nit", "900456781", cita)


def test_siniestro_rotulado_como_documento_se_sigue_detectando():
    assert etiqueta_contradice("siniestro", "601248753", "C.C. 601.248.753") == "numero_con_etiqueta_de_documento"


@pytest.mark.parametrize("texto", ["Fecha 2026\n123 456 789", "Valor 1.000\n456", "C.C. 1 000\n456 123", "12\n\n345 - 6\n"])
def test_un_numero_nunca_se_une_a_traves_de_un_salto_de_linea_ni_falla(texto):
    from radicacion.campos.documentos import menciones, normalizar_numeros, numeros_en
    numeros_en(texto)
    normalizar_numeros(texto)
    assert all("\n" not in texto[m.inicio:m.fin].strip() or m.numero.isdigit() for m in menciones(texto))
    assert valor_en_cita("documento", "CC 1000456123", texto) is False


def test_la_sigla_at_soporta_accidente_de_trabajo():
    assert valor_en_cita("tipo_evento", "accidente", "Respuesta secuelas AT del trabajador ficticio")
    assert not valor_en_cita("tipo_evento", "enfermedad", "Respuesta secuelas AT del trabajador ficticio")


@pytest.mark.parametrize("cita,evento", [
    ("patología M771 EPICONDILITIS LATERAL BILATERAL", "enfermedad"),
    ("SÍNDROME DE TÚNEL CARPIANO DERECHO ORIGEN COMÚN", "enfermedad"),
    ("Diagnóstico S82.1 fractura de la tibia", "accidente"),
    ("contusión de rodilla", "accidente"),
])
def test_el_diagnostico_soporta_el_tipo_de_evento(cita, evento):
    otro = "accidente" if evento == "enfermedad" else "enfermedad"
    assert valor_en_cita("tipo_evento", evento, cita)
    assert not valor_en_cita("tipo_evento", otro, cita)


def test_diagnostico_con_senales_de_los_dos_tipos_no_soporta_ninguno():
    cita = "fractura S82 y síndrome M54"
    assert not valor_en_cita("tipo_evento", "accidente", cita) and not valor_en_cita("tipo_evento", "enfermedad", cita)
