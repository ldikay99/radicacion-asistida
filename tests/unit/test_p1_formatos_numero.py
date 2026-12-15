"""P1: variantes de formato de un documento rotulado (datos inventados). Nunca un valor parcial."""
from __future__ import annotations

import pytest
from test_p1_extraccion import valores

from radicacion.campos.documentos import menciones, numero_corregido_en, validar_nit

@pytest.mark.parametrize("texto,esperado", [
    ("C.C. 1.000.456.123", "CC 1000456123"),
    ("CC 1,000,456,123", "CC 1000456123"),
    ("cédula No. 1 000 456 123", "CC 1000456123"),
    ("C.C. N° 1000456123", "CC 1000456123"),
    ("identificada con C.C. 1.000.456.123 de Bogotá", "CC 1000456123"),
    ("T.I. 1.012.345.678", "TI 1012345678"),
    ("C.E. 456789", "CE 456789"),
    ("identificada con C.C. 1'000.456.123", "CC 1000456123"),
    ("identificada con C.C. 1’000.456.123", "CC 1000456123"),
    ("C.C. 1 . 000 . 456 . 123", "CC 1000456123"),
    ("C.C. 1-000-456-123", "CC 1000456123"),
])
def test_documento_con_separadores(texto, esperado):
    assert valores(texto, "documento_identidad") == [esperado]


@pytest.mark.parametrize("texto", ["NIT No. 900-456-781-6", "NIT 900.456.781-6", "NIT 900456781-6", "NIT 900 456 781 - 6",
                                   "NIT 9004567816"])
def test_nit_con_dv_da_el_mismo_numero_en_los_dos_datos(texto):
    from radicacion.campos.documentos import digito_verificacion_nit
    assert digito_verificacion_nit("900456781") == 6
    assert valores(texto, "nit") == ["900456781"]
    assert valores(texto, "documento_identidad") == ["NIT 900456781"]


def test_nit_de_diez_digitos_con_dv_que_no_cuadra_queda_completo_y_en_revision():
    assert valores("NIT 9004567812", "nit") == ["9004567812"]
    assert valores("NIT 9004567812", "documento_identidad") == ["NIT 9004567812"]
    assert validar_nit("9004567812").motivo == "nit_dv_no_confirmado"


@pytest.mark.parametrize("texto,esperado", [
    ("C.C. 1.OOO.456.123", "CC 1000456123"),
    ("C.C. l.000.456.123", "CC 1000456123"),
    ("C.C. 1.000.4S6.123", "CC 1000456123"),
    ("C.C. 1.000.456.l23", "CC 1000456123"),
])
def test_confusiones_del_ocr_en_un_numero_rotulado_se_corrigen_como_lectura_dudosa(texto, esperado):
    assert valores(texto, "documento_identidad") == [esperado]
    assert numero_corregido_en(texto, esperado)
    assert not numero_corregido_en("C.C. 1.000.456.123", esperado)


@pytest.mark.parametrize("texto", [
    "C.C. 1.000.456.12345",
    "NIT 900-4567-81",
    "C.C. 1012345678-3001234567",
    "C.C. lo.ooo.isb.sss",
])
def test_nunca_un_valor_parcial(texto):
    for v in valores(texto, "documento_identidad") + valores(texto, "nit"):
        numero = v.split(" ")[-1]
        assert len(numero) >= 9 and numero in texto.replace(".", "").replace("-", ""), (texto, v)


def test_numeros_separados_por_espacio_y_guion_se_leen_cada_uno():
    assert [m.numero for m in menciones("C.C. 52.123.456 - celular 3001234567")] == ["52123456"]
