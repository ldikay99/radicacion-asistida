"""Documentos de identidad y NIT: validación por tipo, DV, pistas sin etiqueta, etiquetas en texto y claves."""
from __future__ import annotations

from datetime import date

import pytest

from radicacion.campos import clave_documento, menciones, normalizar_tipo, pista_numero, separar_nit, tipo_en_cita
from radicacion.campos.documentos import (
    digito_verificacion_nit,
    es_monto,
    exige_numero,
    validar_documento,
    validar_nit,
)

OK, REVISION, RECHAZO = "ok", "revision", "rechazo"


def estado(r) -> str:
    return OK if r.valido else r.severidad


@pytest.mark.parametrize("tipo, numero, esperado, normalizado", [
    ("CC", "123", OK, "123"), ("CC", "4567", OK, "4567"), ("CC", "1234567", OK, "1234567"),
    ("CC", "52.123.456", OK, "52123456"), ("CC", "1.012.345.678", OK, "1012345678"),
    ("CC", "2012345678", OK, "2012345678"), ("CC", "52,123,456", OK, "52123456"), ("CC", "52 123 456", OK, "52123456"),
    ("CC", "0052123456", OK, "52123456"),
    ("CC", "523456789", REVISION, "523456789"), ("CC", "3001234567", REVISION, "3001234567"),
    ("CC", "12", RECHAZO, "12"), ("CC", "12345678901", RECHAZO, "12345678901"),
    ("CC", "1O23456789", RECHAZO, None), ("CC", "11111111", REVISION, "11111111"), ("CC", "1234567890", REVISION, "1234567890"),
    ("CC", "12345678", REVISION, "12345678"), ("CC", "11111111111", RECHAZO, None),
    ("TI", "1098765432", OK, "1098765432"), ("TI", "05031212345", OK, "05031212345"),
    ("TI", "05133112345", REVISION, "05133112345"), ("TI", "5098765432", REVISION, "5098765432"),
    ("TI", "123456", RECHAZO, "123456"), ("TI", "ABC1234567", OK, "ABC1234567"),
    ("RC", "1098765432", OK, "1098765432"), ("RC", "10987654321", OK, "10987654321"),
    ("CE", "456789", OK, "456789"), ("CE", "AB12345", OK, "AB12345"), ("CE", "E-12345", OK, "E12345"),
    ("CE", "O123456", OK, "O123456"), ("CE", "AB123456789", REVISION, "AB123456789"), ("CE", "12", RECHAZO, None),
    ("PA", "AB123456", OK, "AB123456"), ("PA", "PE1234567890123456", RECHAZO, None),
    ("PE", "123456789012345", OK, "123456789012345"), ("PE", "12345678901234", RECHAZO, None),
    ("PT", "45678912", OK, "45678912"), ("PT", "4567891", OK, "4567891"), ("PT", "456789", REVISION, "456789"),
    ("PT", "123456789", RECHAZO, None),
    ("PC", "1234567", OK, "1234567"), ("PC", "123456789", RECHAZO, None),
    ("SC", "12345", OK, "12345"), ("CD", "AB1234", OK, "AB1234"),
    ("CN", "523456781", OK, "523456781"), ("CN", "1234567890", RECHAZO, None),
    ("AS", "08001S8125", OK, "08001S8125"), ("MS", "99999A1234", REVISION, "99999A1234"),
])
def test_documento_por_tipo(tipo, numero, esperado, normalizado):
    r = validar_documento(numero, tipo)
    assert estado(r) == esperado, r
    if normalizado:
        assert r.normalizado == normalizado


def test_nip_se_cruza_con_fecha_de_nacimiento_y_genero():
    assert validar_documento("05031212345", "TI").detalle["fecha_nacimiento"] == "2005-03-12"
    assert validar_documento("05031212345", "TI", fecha_nacimiento=date(2005, 3, 13)).motivo == \
        "nip_no_coincide_fecha_nacimiento"
    assert validar_documento("05031212345", "TI", genero="MUJER").motivo == "nip_no_coincide_genero"
    assert validar_documento("05031212355", "TI", genero="MUJER").valido


def test_tipo_en_el_valor_y_sin_tipo():
    assert validar_documento("CC 52123456").detalle["tipo"] == "CC"
    assert validar_documento("ND 1012345678").valido
    assert validar_documento("no-es-numero").severidad == RECHAZO


@pytest.mark.parametrize("numero, motivo", [
    ("3001234567", "parece_telefono"), ("6015550201", "parece_telefono"), ("8001972684", "parece_nit"),
    ("900123456", "parece_nit"), ("52123456", "tipo_documento_ambiguo"), ("1234567", "tipo_documento_ambiguo"),
    ("2012345678", "tipo_documento_ambiguo"), ("123456789012345", "tipo_documento_ambiguo"),
    ("20252026", "parece_dos_anios"), ("4567", "tipo_documento_ambiguo"),
])
def test_sin_etiqueta_lo_ambiguo_va_a_revision(numero, motivo):
    r = validar_documento(numero)
    assert (r.severidad, r.motivo) == (REVISION, motivo)


@pytest.mark.parametrize("numero, pista", [
    ("1012345678", "documento"), ("2012345678", "ambiguo"), ("3001234567", "celular"), ("573001234567", "celular"),
    ("6015550201", "fijo"), ("6095550201", "desconocido"), ("8001972684", "nit"), ("8001972685", "desconocido"),
    ("900123456", "nit"), ("52123456", "ambiguo"), ("1234567", "ambiguo"), ("123456789012345", "ambiguo"),
    ("20252026", "anios"), ("123456", "desconocido"),
])
def test_pista_de_numero_sin_etiqueta(numero, pista):
    assert pista_numero(numero) == pista


def test_la_pista_no_filtra_documentos_con_etiqueta():
    assert validar_documento("52123456", "CC").valido and validar_documento("1234567", "CC").valido


@pytest.mark.parametrize("base, dv", [("860324218", 1), ("800197268", 4), ("860069804", 2), ("830106999", None)])
def test_digito_de_verificacion_dian(base, dv):
    calculado = digito_verificacion_nit(base)
    assert dv is None or calculado == dv
    assert 0 <= calculado <= 9


@pytest.mark.parametrize("valor, esperado, motivo", [
    ("800.197.268-4", OK, None), ("860.324.218-1", OK, None), ("800197268", OK, None), ("8001972684", OK, None),
    ("Nit. 800 197 268 - 4", OK, None), ("800197268-5", REVISION, "dv_invalido"),
    ("8001972685", REVISION, "nit_dv_no_confirmado"),
    ("52.123.456-1", REVISION, "dv_invalido"), ("222222222222", RECHAZO, "nit_generico"), ("12", RECHAZO, None),
    ("12345678901", RECHAZO, "longitud_invalida"), ("90012345A", RECHAZO, None), ("123456789", REVISION, "nit_fuera_de_rango"),
])
def test_nit(valor, esperado, motivo):
    r = validar_nit(valor)
    assert estado(r) == esperado, r
    assert motivo is None or r.motivo == motivo


def test_nit_sin_dv_lo_calcula_y_clasifica():
    r = validar_nit("800197268")
    assert (r.normalizado, r.detalle["dv"], r.detalle["dv_calculado"], r.detalle["clase"]) == \
        ("800197268", "4", "si", "juridica")
    assert validar_nit("700123456").detalle.get("clase") in ("natural_extranjera", None)
    assert validar_nit("52123456").detalle["clase"] == "natural"


def test_separar_nit():
    assert separar_nit("8600698042") == ("860069804", "2")
    assert separar_nit("3001234567") == ("3001234567", None)
    assert separar_nit("1012345678") == ("1012345678", None)
    assert separar_nit("NIT 900.123.456-7") == ("900123456", "7")


def test_el_dv_pegado_se_separa_por_su_calculo_y_no_por_la_longitud():
    cedula = "1012345678"
    dv = str(digito_verificacion_nit(cedula))
    assert separar_nit(cedula + dv) == (cedula, dv)
    juridica = "86006980"
    coincide = juridica + str(digito_verificacion_nit(juridica))
    assert separar_nit(coincide) == (coincide, None)
    base = "860069804"
    errado = str((digito_verificacion_nit(base) + 1) % 10)
    assert separar_nit(base + errado) == (base + errado, None)


@pytest.mark.parametrize("texto, tipo, numero", [
    ("C.C. 52.123.456", "CC", "52123456"), ("CC#1012345678", "CC", "1012345678"), ("cc. 80123456", "CC", "80123456"),
    ("cédula de ciudadanía No. 52.345.678", "CC", "52345678"), ("CÉDULA DE CIUDADANÍA NÚMERO 79123456", "CC", "79123456"),
    ("identificada con C.C. 1.020.304.050 de Bogotá", "CC", "1020304050"), ("identificado con 52123456", None, "52123456"),
    ("Nº 1", None, None), ("PPT 12345678", "PT", "12345678"), ("P.E.P. 123456789012345", "PE", "123456789012345"),
    ("PEP tutor 1234567", "PC", "1234567"), ("Nit: 830106999", "NIT", "830106999"), ("RUT 900123456", "NIT", "900123456"),
])
def test_menciones(texto, tipo, numero):
    halladas = menciones(texto)
    if numero is None:
        assert halladas == []
        return
    assert [(m.tipo, m.numero) for m in halladas] == [(tipo, numero)]
    assert texto[halladas[0].inicio:halladas[0].fin].strip()


def test_leyenda_de_formulario_y_montos():
    assert [m.tipo for m in menciones("CC PEP CE PA PPT 1012345678")] == [None]
    assert menciones("valor $ 1.234.567") == []
    assert es_monto("pago por $1.234.567 de la incapacidad", "1234567")
    assert not es_monto("CC 1.234.567", "1234567")


@pytest.mark.parametrize("texto, tipo", [
    ("Rosa Pa CC 1012345678", "CC"),
    ("Afectada Ana Pe Ruiz, C.C. 1012345678", "CC"),
    ("c.c. p.a. CC 1012345678", None),
    ("ROSA PA CC 1012345678", None),
    ("EMPRESA FICTICIA S.A. NIT 900123456", "NIT"),
])
def test_leyenda_solo_en_mayusculas_o_con_puntos(texto, tipo):
    assert [m.tipo for m in menciones(texto)] == [tipo]


def test_tipo_en_cita():
    assert tipo_en_cita("Afectada con cédula 1012345678", "1012345678") == "CC"
    assert tipo_en_cita("NIT 860.069.804-2", "860.069.804-2") == "NIT"
    assert tipo_en_cita("documento de identidad 80999888", "80999888") is None


@pytest.mark.parametrize("texto, tipo", [
    ("C.C.", "CC"), ("Cédula de ciudadanía", "CC"), ("cédula de extranjería", "CE"), ("PPT", "PT"), ("PEP", "PE"),
    ("PEP-TUTOR", "PC"), ("NUIP", "RC"), ("NI", "NIT"), ("Pasaporte", "PA"), ("ND", None), ("xyz", None), (None, None),
])
def test_normalizar_tipo(texto, tipo):
    assert normalizar_tipo(texto) == tipo


def test_clave_documento_para_comparar_con_la_fuente():
    assert clave_documento("0072.345.678") == clave_documento("72345678") == "72345678"
    assert clave_documento("CC 1.012.345.678") == "1012345678"
    assert clave_documento("ab-12345") == "AB12345"


@pytest.mark.parametrize("tipo, numero, esperado, motivo", [
    ("PT", "4567812", OK, None),
    ("PT", "45678123", OK, None),
    ("PE", "456781", REVISION, "longitud_no_confirmada"),
    ("PE", "4567812", REVISION, "longitud_no_confirmada"),
    ("RC", "109876543", REVISION, "longitud_no_confirmada"),
    ("PE", "45678", RECHAZO, "longitud_invalida"), ("RC", "10987654", RECHAZO, "longitud_invalida"),
])
def test_longitudes_reales_de_ppt_pep_y_nuip(tipo, numero, esperado, motivo):
    r = validar_documento(numero, tipo)
    assert estado(r) == esperado and r.motivo == motivo, r


@pytest.mark.parametrize("tipo, numero", [("PA", "AB12345678901234"), ("DE", "X1234567890123456"),
                                          ("SX", "SOC1234567890123")])
def test_documento_mas_largo_que_sgdea_va_a_revision(tipo, numero):
    r = validar_documento(numero, tipo)
    assert (r.severidad, r.motivo, r.normalizado) == (REVISION, "excede_longitud_sgdea", numero), r
    assert r.detalle["longitud_maxima"] == "15" and r.detalle["tipo"] == tipo


def test_documento_de_15_caracteres_cabe_en_sgdea():
    assert validar_documento("AB1234567890123", "PA").valido
    assert validar_documento("123456789012345", "PE").valido


def test_tipo_ninguno_en_el_catalogo():
    assert normalizar_tipo("Ninguno") == "NG" and normalizar_tipo("NG") == "NG"
    assert not exige_numero("NG") and exige_numero("CC") and exige_numero(None)
    assert menciones("ninguno 1012345678") == []


@pytest.mark.parametrize("numero", ["0", "000", "NA", "N/A", "1111111"])
def test_tipo_ninguno_sin_numero_no_se_valida_como_documento(numero):
    r = validar_documento(numero, "NG")
    assert (r.severidad, r.motivo) == (RECHAZO, "tipo_sin_numero"), r


def test_tipo_ninguno_con_numero_real_va_a_revision():
    r = validar_documento("52123456", "NG")
    assert (r.severidad, r.motivo, r.normalizado) == (REVISION, "numero_con_tipo_sin_numero", "52123456")


def test_nit_de_10_digitos_con_dv_pegado_que_cuadra_es_base_mas_dv():
    base = "860069804"
    r = validar_nit(base + str(digito_verificacion_nit(base)))
    assert r.valido and r.normalizado == base and r.detalle["dv_calculado"] == "no"


def test_nit_de_10_digitos_cuyo_ultimo_digito_no_cuadra_va_a_revision_completo():
    base = "860069804"
    errado = str((digito_verificacion_nit(base) + 1) % 10)
    r = validar_nit(base + errado)
    assert (r.severidad, r.motivo, r.normalizado) == (REVISION, "nit_dv_no_confirmado", base + errado)
    assert (r.detalle["base_si_dv"], r.detalle["dv_leido"]) == (base, errado)
    assert r.detalle["dv_esperado"] == str(digito_verificacion_nit(base))


def test_nit_con_guion_y_dv_errado_sigue_siendo_dv_invalido():
    base = "860069804"
    errado = str((digito_verificacion_nit(base) + 1) % 10)
    r = validar_nit(f"{base}-{errado}")
    assert (r.motivo, r.normalizado) == ("dv_invalido", base)
