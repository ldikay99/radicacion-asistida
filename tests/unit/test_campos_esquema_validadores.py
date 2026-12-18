"""Esquema de campos y validadores de la solicitud: fechas, siniestro, radicado, género, sí/no, códigos SGDEA."""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from radicacion.campos import cargar_esquema, si_no, validar, valor_en_cita
from radicacion.campos.esquema import DOCUMENTO, INSTITUCIONAL, REGISTRO_PUBLICO
from radicacion.campos.validadores import VALIDADORES, codigo_sgdea, genero_informado
from radicacion.dominio.modelos import TipoGestion

ESQUEMA = cargar_esquema()
CONTACTO = ("correo", "telefono", "direccion", "pais", "departamento", "municipio")
CONTACTO_FUERA_DEL_TEXTO = {"correo_remitente", "pais_remitente", "pais_afectado"}


def test_27_campos_sgdea_y_auxiliares():
    sgdea = [d for d in ESQUEMA.campos.values() if d.sgdea]
    assert len(sgdea) == 27 and len({d.sgdea for d in sgdea}) == 27
    assert {d.grupo for d in sgdea} == {"remitente", "afectado", "solicitud"}
    assert all(d.validador in VALIDADORES for d in ESQUEMA.campos.values())


def test_obligatoriedad_por_tipo_de_gestion():
    ml = ESQUEMA.obligatorios(TipoGestion.MEDICINA_LABORAL)
    assert len(ml) == 22
    assert {"fecha_dictamen", "radicado_referenciado", "constancia_ejecutoria", "numero_siniestro",
            "telefono_remitente"}.isdisjoint(ml)
    assert ESQUEMA.obligatorios(TipoGestion.PQRD) == ["documento_afectado"]
    assert ESQUEMA.obligatorios(TipoGestion.TUTELA) == ["radicado_judicial"]
    assert ESQUEMA.obligatorios(TipoGestion.ENTE_CONTROL) == []


def test_contacto_y_genero_tambien_salen_del_documento_y_el_nombre_de_la_fuente_va_de_ultimo():
    """."""
    externas = {INSTITUCIONAL, REGISTRO_PUBLICO}
    for nombre, d in ESQUEMA.campos.items():
        if nombre.startswith(CONTACTO) or nombre == "genero_afectado":
            assert (DOCUMENTO in d.fuentes) == (nombre not in CONTACTO_FUERA_DEL_TEXTO), nombre
        if nombre.startswith("nombre_") and externas & set(d.fuentes):
            propias = [f for f in d.fuentes if f not in externas]
            assert list(d.fuentes[:len(propias)]) == propias, nombre


def test_campos_para_la_ia_dependen_del_tipo():
    ml = ESQUEMA.del_documento(TipoGestion.MEDICINA_LABORAL)
    tutela = ESQUEMA.del_documento(TipoGestion.TUTELA)
    assert "fecha_dictamen" in ml and "fecha_dictamen" not in tutela and "radicado_judicial" in tutela
    assert {c for c in ml if c.startswith(CONTACTO)} and not CONTACTO_FUERA_DEL_TEXTO & set(ml)


def test_resolucion_de_nombres_y_claves_de_formulario():
    assert ESQUEMA.canonico("documento_identidad") == "documento_afectado"
    assert ESQUEMA.por_presencia("firmeza_ejecutoria") == "constancia_ejecutoria"
    assert ESQUEMA.por_formulario("Número documento") == "documento_afectado"
    assert ESQUEMA.por_formulario("correo") == "correo_afectado"
    assert ESQUEMA.por_formulario("tipo_solicitud") is None


HOY = date(2026, 12, 2)


@pytest.mark.parametrize("valor, esperado, normalizado", [
    ("15/01/2025", True, "2025-01-15"), ("15 de enero de 2025", True, "2025-01-15"), ("2025-01-15", True, "2025-01-15"),
    ("1° de septiembre del 2025", True, "2025-09-01"), ("31/02/2025", False, None), ("15/01/1900", False, None),
    ("15/01/2030", False, None), ("15/01/2025 y 16/01/2025", False, None),
])
def test_fechas(valor, esperado, normalizado):
    r = validar("fecha", valor, {"hoy": HOY.isoformat()})
    assert r.valido is esperado and (normalizado is None or r.normalizado == normalizado), r


def test_fecha_futura_contra_hoy_real():
    assert validar("fecha", (date.today() + timedelta(days=30)).strftime("%d/%m/%Y")).motivo == "fecha_futura"


@pytest.mark.parametrize("valor, esperado, motivo", [
    ("501234567", "ok", None), ("51234567890", "ok", None), ("5012 345 67", "ok", None),
    ("202500012343", "ok", None), ("590123456789012", "ok", None),
    ("5901234567890123", "revision", "formato_no_confirmado"), ("3001234567", "revision", "parece_celular"),
    ("12345678", "revision", "formato_no_confirmado"), ("000000000", "rechazo", "solo_ceros"),
    ("12a456789", "revision", "caracteres_no_numericos"), ("1234", "rechazo", "longitud_invalida"),
])
def test_siniestro(valor, esperado, motivo):
    r = validar("siniestro", valor)
    assert ("ok" if r.valido else r.severidad) == esperado and r.motivo == motivo, r


@pytest.mark.parametrize("valor, esperado, normalizado", [
    ("ENT20260001234567", "ok", "ENT20260001234567"), ("SAL-2026 0001234567", "ok", "SAL20260001234567"),
    ("ENT 2026 0001234567", "ok", "ENT20260001234567"), ("ENT20260001234", "revision", "ENT20260001234"),
    ("20260001234567", "revision", "20260001234567"), ("2026-EE-123456", "rechazo", None),
    ("EXP20260000098765", "ok", "EXP20260000098765"), ("EXP 2026 0098765", "revision", "EXP20260098765"), ("RAD-123", "rechazo", None),
])
def test_radicado_relacionado(valor, esperado, normalizado):
    r = validar("radicado", valor)
    assert ("ok" if r.valido else r.severidad) == esperado and (normalizado is None or r.normalizado == normalizado), r


def test_radicado_judicial_23_digitos():
    assert validar("radicado_judicial", "11001-31-05-003-2025-00123-00").normalizado == "11001310500320250012300"
    assert not validar("radicado_judicial", "1100131050032025").valido


@pytest.mark.parametrize("valor, origen, esperado", [
    ("F", None, "MUJER"), ("femenino", None, "MUJER"), ("Masculino", None, "HOMBRE"), ("H", None, "HOMBRE"),
    ("NB", None, "NO_BINARIO"), ("no binario", None, "NO_BINARIO"), ("intersexual", None, "INDETERMINADO"),
    ("trans", None, "TRANS"), ("M", "sispro", "MUJER"), ("M", "adres", "HOMBRE"),
    ("2", "sgdea", "MUJER"), ("3", "sgdea", "HOMBRE"), ("4", "sgdea", "TRANS"), ("5", "sgdea", "NO_BINARIO"),
    ("6", "sgdea", "OTRO"), ("2", "sgdea_personas", "MUJER"), ("3", "sgdea_personas", "HOMBRE"),
])
def test_genero_con_valor_interno_explicito(valor, origen, esperado):
    assert validar("genero", valor, {"catalogo_genero": origen} if origen else {}).normalizado == esperado


@pytest.mark.parametrize("valor", ["M", "1", "2"])
def test_genero_ambiguo_sin_catalogo_de_origen(valor):
    assert validar("genero", valor).motivo == "genero_ambiguo_sin_catalogo_de_origen"


@pytest.mark.parametrize("origen", ["sgdea", "sgdea_personas"])
def test_genero_ninguno_de_sgdea_es_sin_dato(origen):
    r = validar("genero", "1", {"catalogo_genero": origen})
    assert (r.utilizable, r.motivo) == (False, "sin_dato") and not genero_informado("1", origen)
    assert genero_informado("3", origen) and genero_informado("F", None)


def test_valores_de_catalogo_y_si_no():
    assert validar("tipo_evento", "Accidente de trabajo").normalizado == "accidente"
    assert validar("tipo_evento", "incapacidad").severidad == "rechazo"
    assert validar("tipo_remitente", "Apoderado").normalizado == "apoderado"
    assert validar("tipo_remitente", "apoderada").normalizado == "apoderado"
    assert validar("tipo_remitente", "esposa").normalizado == "familiar"
    assert validar("tipo_gestion", "medicina_laboral").valido and not validar("tipo_gestion", "no_determinado").valido
    assert si_no("Sí") is True and si_no("no") is False and si_no("quizá") is None


def test_caracteres_invisibles_van_a_revision():
    r = validar("documento", "52\u200b123456", {"tipo_documento": "CC"})
    assert (r.normalizado, r.motivo) == ("52123456", "caracteres_invisibles")


def test_valor_en_cita_por_validador():
    assert valor_en_cita("documento", "1.012.345.678", "CC 1012345678")
    assert valor_en_cita("documento", "CC 1012345678", "C.C. 1.012.345.678 de Bogotá")
    assert not valor_en_cita("documento", "101234567", "CC 1012345678")
    assert valor_en_cita("nit", "860069804", "NIT 860.069.804-2")
    assert valor_en_cita("fecha", "15/01/2025", "dictamen del 15 de enero de 2025")
    assert valor_en_cita("radicado", "ENT20260001234567", "radicado ENT-2026-0001234567")
    assert valor_en_cita("tipo_evento", "accidente", "por el accidente de trabajo del 3 de marzo")
    assert not valor_en_cita("tipo_evento", "enfermedad", "por el accidente de trabajo")
    assert valor_en_cita("tipo_evento", "accidente", "Causa externa: Accidente_de_trabajo")
    assert valor_en_cita("correo", "laura.uno@correo.example", "Correo: laura.uno@\ncorreo.example")
    assert not valor_en_cita("correo", "laura.dos@correo.example", "Correo: laura.uno@\ncorreo.example")
    assert valor_en_cita("nombre_persona", "Laura Sintética Uno", "Afectada LAURA SINTETICA UNO, con cédula")


@pytest.mark.parametrize("validador, valor, codigo", [
    ("tipo_documento", "CC", 1), ("tipo_documento", "CE", 2), ("tipo_documento", "CD", 3), ("tipo_documento", "PT", 4),
    ("tipo_documento", "PE", 5), ("tipo_documento", "TI", 6), ("tipo_documento", "RC", 7), ("tipo_documento", "NIT", 10),
    ("tipo_documento", "PA", 11), ("tipo_documento", "PC", None), ("genero", "HOMBRE", 3), ("genero", "MUJER", 2),
    ("genero", "TRANS", 4), ("genero", "NO_BINARIO", 5), ("genero", "OTRO", 6), ("genero", "INDETERMINADO", 6),
    ("tipo_documento", "NG", 12), ("pais", "CO", 425), ("departamento", "11", 6), ("municipio", "11001", 149),
    ("departamento", "05", 2), ("municipio", "05001", 1), ("municipio", "27493", None),
])
def test_codigos_sgdea(validador, valor, codigo):
    assert codigo_sgdea(validador, valor) == codigo


ML, PQRD = TipoGestion.MEDICINA_LABORAL, TipoGestion.PQRD


@pytest.mark.parametrize("valor, ml, pqrd", [
    ("afectado", 1, 3), ("apoderado", 2, 1), ("tercero", 3, 2), ("familiar", 3, 2),
])
def test_tipo_remitente_usa_el_catalogo_de_cada_tramite(valor, ml, pqrd):
    assert codigo_sgdea("tipo_remitente", valor, ML) == ml
    assert codigo_sgdea("tipo_remitente", valor, PQRD) == pqrd
    assert codigo_sgdea("tipo_remitente", valor, "pqrd") == pqrd


@pytest.mark.parametrize("tramite", [None, TipoGestion.TUTELA, TipoGestion.ENTE_CONTROL, TipoGestion.DENUNCIA])
def test_tipo_remitente_sin_tramite_o_de_otro_tramite_no_tiene_codigo(tramite):
    assert all(codigo_sgdea("tipo_remitente", v, tramite) is None for v in ("afectado", "apoderado", "tercero"))


@pytest.mark.parametrize("tipo, comun, ente_control", [
    ("CC", 1, 1), ("CE", 2, 2), ("CD", 3, 3), ("PT", 4, 4), ("PE", 5, 5), ("PA", 11, 6), ("TI", 6, 7), ("SX", 8, 8),
    ("RC", 7, 9), ("FI", 9, 10), ("NIT", 10, 11), ("NG", 12, 12),
])
def test_tipo_de_documento_con_la_numeracion_de_entes_de_control(tipo, comun, ente_control):
    assert codigo_sgdea("tipo_documento", tipo) == comun
    assert codigo_sgdea("tipo_documento", tipo, ML) == comun and codigo_sgdea("tipo_documento", tipo, PQRD) == comun
    assert codigo_sgdea("tipo_documento", tipo, TipoGestion.ENTE_CONTROL) == ente_control


def test_codigos_por_tramite_de_los_catalogos_usan_tramites_conocidos():
    from radicacion.campos.documentos import catalogo_tipos
    from radicacion.campos.validadores import _valores
    tramites = {t.value for t in TipoGestion}
    usados = {t for d in catalogo_tipos().tipos.values() for t in d.codigo_sgdea_por_tramite}
    usados |= {t for catalogo in _valores().values() if isinstance(catalogo, dict)
               for d in catalogo.values() if isinstance(d, dict) for t in d.get("codigo_sgdea_por_tramite") or {}}
    assert usados and usados <= tramites


def test_genero_por_la_casilla_o_el_trato_nunca_por_una_plantilla():
    from radicacion.campos.validadores import valor_en_cita
    for valor, cita in (("MUJER", "la señora Ana Ficticia"), ("MUJER", "Ana Ficticia, identificada con CC 1"),
                        ("HOMBRE", "el señor Luis Ficticio"), ("HOMBRE", "Sexo: Masculino"), ("F", "Género: Femenino")):
        assert valor_en_cita("genero", valor, cita), (valor, cita)
    for valor, cita in (("HOMBRE", "identificado(a) con CC 1"), ("HOMBRE", "Luis Ficticio"), ("HOMBRE", "Señores Aseguradora"),
                        ("HOMBRE", "la señora Ana Ficticia"), ("MUJER", "el señor o la señora que firma")):
        assert not valor_en_cita("genero", valor, cita), (valor, cita)


def test_un_correo_dentro_de_otro_no_cuenta_como_citado():
    assert valor_en_cita("correo", "ana@x.co", "Escribir a: ana@x.\nco por favor")
    assert not valor_en_cita("correo", "ana@x.co", "Escribir a juana@x.com")
    assert not valor_en_cita("correo", "ana@x.co", "Escribir a ana@x.com.co")
