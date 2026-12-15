"""Un nombre de persona nunca lleva el tipo ni el número de documento (datos inventados)."""
from __future__ import annotations

import pytest

from radicacion.campos.personas import limpiar_nombre, validar_nombre_o_razon_social, validar_nombre_persona


@pytest.mark.parametrize("sucio,limpio", [
    ("Laura Sintética Rincón Ávila, C.C. 1.000.456.123", "Laura Sintética Rincón Ávila"),
    ("Laura Sintética Rincón Ávila CC 1000456123", "Laura Sintética Rincón Ávila"),
    ("Laura Sintética Rincón Ávila identificada con cédula de ciudadanía No. 1.000.456.123",
     "Laura Sintética Rincón Ávila"),
    ("Mario Ficticio Uno T.I. 1012345678", "Mario Ficticio Uno"),
    ("Mario Ficticio Uno (C.E. 456789)", "Mario Ficticio Uno"),
    ("Mario Ficticio Uno Nº 1012345678", "Mario Ficticio Uno"),
    ("Mario Ficticio Uno 1012345678", "Mario Ficticio Uno"),
    ("Mario Ficticio Uno, C.C.", "Mario Ficticio Uno"),
    ("Mario Ficticio Uno", "Mario Ficticio Uno"),
    ("Ana Nora Ficticia", "Ana Nora Ficticia"),
])
def test_limpiar_nombre_quita_tipo_y_numero(sucio, limpio):
    assert limpiar_nombre(sucio) == limpio
    assert validar_nombre_persona(limpiar_nombre(sucio)).utilizable


@pytest.mark.parametrize("valor", ["Laura Rincón Ávila, C.C. 1.000.456.123", "Laura Rincón 123"])
def test_el_validador_rechaza_un_nombre_con_el_numero_de_documento(valor):
    assert not validar_nombre_persona(valor).utilizable
    assert not validar_nombre_o_razon_social(valor).utilizable


@pytest.mark.parametrize("valor", ["Laura Rincón Ávila CC", "Rosa Pa Gómez", "ROSA GÓMEZ PA", "Laura Gómez No"])
def test_posible_sigla_de_documento_en_el_nombre_va_a_revision_con_el_valor(valor):
    for r in (validar_nombre_persona(valor), validar_nombre_o_razon_social(valor)):
        assert (r.severidad, r.motivo, r.normalizado) == ("revision", "contiene_tipo_documento", valor), r


@pytest.mark.parametrize("sucio,limpio", [
    ("Rosa Gómez Pa", "Rosa Gómez Pa"),
    ("ROSA GÓMEZ PA", "ROSA GÓMEZ PA"),
    ("ROSA GÓMEZ C.C.", "ROSA GÓMEZ"),
    ("Rosa Gómez PA", "Rosa Gómez"),
])
def test_limpiar_nombre_solo_quita_al_final_lo_escrito_como_sigla(sucio, limpio):
    assert limpiar_nombre(sucio) == limpio


def test_razon_social_con_numeros_sigue_siendo_valida():
    assert validar_nombre_o_razon_social("Transportes 2000 S.A.S.").utilizable
    assert validar_nombre_o_razon_social("Empresa Ficticia 45", "NIT").utilizable
