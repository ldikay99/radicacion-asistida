"""El municipio escrito junto a la dirección, y el país y el lugar que se deducen sin él (datos ficticios)."""
from __future__ import annotations

import pytest
from p2_apoyo import KBMemoria, registrar
from test_p2_validacion import campos, dato, sugerencia, validar

CITA = "Presento controversia y apelación frente al dictamen de la junta regional"
PERSONA = "Afectada Ana Prueba Sintética, cédula 1.000.234.567"


def _caso(texto, extra=(), aparte=()):
    kb = KBMemoria()
    sid = registrar(kb, [f"{CITA}. {PERSONA}", *aparte] if aparte else [f"{CITA}. {PERSONA}\n{texto}"])
    f = kb.fragmentos(sid)[0]
    datos = [dato("documento_afectado", "1000234567", f.id, "cédula 1.000.234.567"),
             dato("nombre_afectado", "Ana Prueba Sintética", f.id, "Ana Prueba Sintética"),
             *(dato(c, v, f.id, ct) for c, v, ct in extra)]
    return campos(validar(kb, sid, sugerencia(f.id, datos=datos, cita=CITA)))


def _direccion(texto, escrita="Calle 10 No. 20-30", extra=()):
    return _caso(texto, [("direccion_afectado", escrita, escrita), *extra])


@pytest.mark.parametrize("texto,municipio,cita", [
    ("Vive en Calle 10 No. 20-30, Medellín", "05001", "Medellín"),
    ("Vive en Calle 10 No. 20-30, Medellín, Antioquia. Teléfono: 3112223344", "05001", "Medellín"),
    ("Vive en Calle 10 No. 20-30 Bogotá D.C.", "11001", "Bogotá D.C"),
    ("Vive en Calle 10 No. 20-30 Barrio Centro, Sincelejo Teléfono: 3112223344", "70001", "Sincelejo"),
])
def test_la_ciudad_junto_a_la_direccion_llena_municipio_departamento_y_pais(texto, municipio, cita):
    c = _direccion(texto)
    assert c["municipio_afectado"].valor == municipio and c["departamento_afectado"].valor == municipio[:2]
    assert c["pais_afectado"].valor == "CO"
    assert (c["municipio_afectado"].fuente, c["municipio_afectado"].evidencia.cita) == ("documento", cita)


def test_un_nombre_compartido_por_dos_municipios_sin_departamento_queda_vacio():
    assert not _direccion("Vive en Calle 10 No. 20-30, Rionegro")["municipio_afectado"].valor


def test_el_departamento_escrito_resuelve_el_nombre_compartido():
    c = _direccion("Vive en Calle 10 No. 20-30, Rionegro, Antioquia")
    assert c["municipio_afectado"].valor == "05615" and c["departamento_afectado"].valor == "05"


def test_una_ciudad_lejos_de_la_direccion_no_se_usa():
    assert not _direccion("Vive en Calle 10 No. 20-30 y su casa tiene vista al mar de la región; trabaja en Medellín")[
        "municipio_afectado"].valor
    assert not _direccion("Vive en Calle 10 No. 20-30.\nMedellín")["municipio_afectado"].valor


def test_dos_ciudades_junto_a_la_direccion_no_se_deciden():
    assert not _direccion("Vive en Calle 10 No. 20-30, Medellín, Sincelejo")["municipio_afectado"].valor


def test_un_municipio_ya_dado_no_se_cambia():
    c = _direccion("Vive en Calle 10 No. 20-30, Medellín. Nació en Sincelejo",
                   extra=[("municipio_afectado", "Sincelejo", "Sincelejo")])
    assert c["municipio_afectado"].valor == "70001"


REMITENTE = [("municipio_remitente", "Medellín", "Medellín")]


def test_el_pais_de_la_persona_es_el_de_quien_envia():
    c = _caso("Escribe desde Medellín", REMITENTE)
    assert (c["pais_afectado"].valor, c["pais_afectado"].regla) == ("CO", "pais_del_remitente")


def test_el_pais_sale_del_documento_colombiano_si_no_hay_mas():
    c = _caso("Sin ubicación")
    assert c["pais_afectado"].valor == "CO" and c["pais_afectado"].regla == "pais_por_el_documento"


def test_la_ubicacion_de_quien_envia_se_propone_y_queda_por_confirmar():
    c = _caso("Escribe desde Medellín", REMITENTE)
    for campo, valor in (("municipio_afectado", "05001"), ("departamento_afectado", "05")):
        assert (c[campo].valor, c[campo].regla) == (valor, "ubicacion_de_quien_envia")
        assert "ubicacion_de_quien_envia" in c[campo].advertencias


def test_si_quien_envia_es_la_persona_la_ubicacion_no_es_propuesta():
    c = _caso("Escribe la afectada desde Medellín", REMITENTE + [("tipo_remitente", "afectado", "afectada")])
    assert c["municipio_afectado"].valor == "05001"
    assert "ubicacion_de_quien_envia" not in c["municipio_afectado"].advertencias


def test_el_unico_municipio_del_departamento_se_deduce_sin_advertencia():
    c = _caso("Vive en Bogotá D.C.", [("departamento_afectado", "Bogotá D.C.", "Bogotá D.C.")])
    assert (c["municipio_afectado"].valor, c["municipio_afectado"].regla) == ("11001", "municipio_unico_del_departamento")
    assert not c["municipio_afectado"].advertencias
    assert not _caso("Vive en Antioquia", [("departamento_afectado", "Antioquia", "Antioquia")])["municipio_afectado"].valor


def test_la_direccion_de_quien_envia_tambien_se_propone():
    c = _caso("Escribe desde Medellín, Calle 10 No. 20-30", REMITENTE + [
        ("direccion_remitente", "Calle 10 No. 20-30", "Calle 10 No. 20-30")])
    assert c["direccion_afectado"].valor and c["direccion_afectado"].regla == "ubicacion_de_quien_envia"
    assert "ubicacion_de_quien_envia" in c["direccion_afectado"].advertencias


def test_el_telefono_de_quien_envia_se_propone_para_la_persona():
    c = _caso("Escribe la entidad. Teléfono: 6012170100", [("telefono_remitente", "6012170100", "6012170100")])
    t = c["telefono_afectado"]
    assert t.valor == "6012170100" and t.regla == "contacto_de_quien_envia"
    assert "contacto_de_quien_envia" in t.advertencias


def test_el_telefono_propio_de_la_persona_no_se_reemplaza():
    c = _caso("Teléfono: 6012170100. Celular de la afectada: 3112223344",
              [("telefono_remitente", "6012170100", "6012170100"), ("telefono_afectado", "3112223344", "3112223344")])
    assert c["telefono_afectado"].valor == "3112223344" and c["telefono_afectado"].regla is None
