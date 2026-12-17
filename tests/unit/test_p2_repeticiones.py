"""Un dato repetido en varios documentos gana confianza (datos ficticios)."""
from __future__ import annotations

from datetime import date

import pytest
from p2_apoyo import CATALOGO, KBMemoria, fragmento, registrar
from test_p2_validacion import dato, sugerencia

from radicacion.p2_analisis.repeticiones import Repeticiones, documentos
from radicacion.p2_analisis.validacion import EntradaValidacion, Validador

CITA = "Presento controversia y apelación frente al dictamen de la junta regional"
PERSONA = "Afectada Ana Prueba Sintética, cédula 1.000.234.567"


def _campo(textos, campo, valor, cita, dudosos=()):
    kb = KBMemoria()
    sid = registrar(kb, [f"{CITA}. {PERSONA}"] + textos)
    frags = kb.fragmentos(sid)
    for i in dudosos:
        frags[i].requiere_revision = True
    origen = next(f for f in frags if cita in f.texto)
    datos = [dato("documento_afectado", "1000234567", frags[0].id, "cédula 1.000.234.567"),
             dato("nombre_afectado", "Ana Prueba Sintética", frags[0].id, "Ana Prueba Sintética")]
    datos = [d for d in datos if d.campo != campo] + [dato(campo, valor, origen.id, cita)]
    r = Validador(kb, CATALOGO, None, hoy=date(2026, 12, 2)).validar(EntradaValidacion(
        solicitud_id=sid, sugerencia=sugerencia(frags[0].id, datos=datos, cita=CITA), datos_p1=[], lectura_completa=True))
    return next(c for c in r.campos if c.campo == campo)


def test_el_contacto_repetido_en_varios_documentos_no_va_a_revision():
    una = _campo(["Celular 311 222 3344"], "telefono_afectado", "3112223344", "Celular 311 222 3344")
    varias = _campo(["Celular 311 222 3344", "Tel. (311) 222-3344", "Contacto: +57 3112223344"], "telefono_afectado",
                    "3112223344", "Celular 311 222 3344")
    assert una.advertencias == ["contacto_solo_en_la_solicitud"] and una.confianza <= 0.6
    assert not varias.advertencias and varias.confianza == 0.98
    assert varias.documentos == ["anexo_1.pdf", "anexo_2.pdf", "anexo_3.pdf"]


def test_otro_contacto_igual_de_repetido_lo_decide_una_persona():
    textos = [f"{PERSONA}. Celular 311 222 3344 o 300 555 0101", "Celular 311 222 3344 y 300 555 0101"]
    c = _campo(textos, "telefono_afectado", "3112223344", "Celular 311 222 3344")
    assert "contacto_solo_en_la_solicitud" in c.advertencias


def test_el_mismo_anexo_dos_veces_no_confirma():
    c = _campo(["Celular 311 222 3344", "Celular  311 222 3344"], "telefono_afectado", "3112223344", "Celular 311 222 3344")
    assert len(c.documentos) == 1 and c.advertencias


def test_una_lectura_dudosa_se_resuelve_con_otra_pagina():
    cita = "NUMERO 1.000.234.567"
    textos = [f"REPUBLICA DE COLOMBIA {cita}", "Formulario CC 1000234567"]
    c = _campo(textos, "documento_afectado", "1000234567", cita, dudosos=(1,))
    assert not c.advertencias and c.confianza == 0.98


def test_una_lectura_dudosa_sin_respaldo_sigue_en_revision():
    c = _campo(["SINIESTRO 501234563"], "numero_siniestro", "501234563", "SINIESTRO 501234563", dudosos=(1,))
    assert "lectura_dudosa" in c.advertencias and c.confianza <= 0.6


@pytest.mark.parametrize("validador,valor,texto,esta", [
    ("documento", "CC 1000234567", "C.C. 1.000.234.567 de Bogotá", True),
    ("documento", "1000234567", "radicado 91000234567", False),
    ("telefono", "3112223344", "+57 311 222 3344", True), ("telefono", "3112223344", "cuenta 31122233445", False),
    ("correo", "ana@correo.example", "Correo: ANA@correo.example.", True),
    ("correo", "ana@correo.example", "mariana@correo.example", False),
    ("nombre_persona", "Ana Prueba Sintética", "señora ANA  PRUEBA SINTETICA, identificada", True),
    ("nombre_persona", "Ana Prueba", "Mariana Prueba", False),
    ("direccion", "Calle 10 No. 20-30", "reside en la CL 10 # 20 - 30 de Cali", True),
    ("direccion", "CL 10 20 30", "Vive en la Calle 10 No. 20-30, Cali", True),
    ("direccion", "CL 10 20 30", "Vive en la Calle 10 No. 20-301, Cali", False),
    ("fecha", "2026-03-05", "5 de marzo de 2026", True), ("municipio", "11001", "Bogotá", False)])
def test_reconoce_el_dato_escrito_de_otra_forma(validador, valor, texto, esta):
    assert bool(Repeticiones([fragmento("s", texto)]).de(validador, valor)) is esta


def test_cuenta_documentos_no_parrafos():
    frags = [fragmento("s", f"cédula 1000234567 hoja {i}", documento=d) for i, d in enumerate("aab")]
    assert documentos(Repeticiones(frags).de("documento", "1000234567")) == ["a", "b"]


def test_en_una_tabla_el_nombre_sale_de_la_fila_del_documento():
    fila = ("Nombre Funcionario: Ana Prueba Sintética | Número de Cédula: 1000234567 | Vinculación: Planta\n"
            "Nombre Funcionario: Otra Persona Ficticia | Número de Cédula: 1000999888 | Vinculación: Planta")
    kb = KBMemoria()
    sid = registrar(kb, [CITA, fila])
    frags = kb.fragmentos(sid)
    datos = [dato("documento_afectado", "1000234567", frags[1].id, "Número de Cédula: 1000234567")]
    r = Validador(kb, CATALOGO, None, hoy=date(2026, 12, 2)).validar(EntradaValidacion(
        solicitud_id=sid, sugerencia=sugerencia(frags[0].id, datos=datos, cita=CITA), datos_p1=[], lectura_completa=True))
    nombre = next(c for c in r.campos if c.campo == "nombre_afectado")
    assert nombre.valor == "Ana Prueba Sintética" and nombre.evidencia.cita == "Nombre Funcionario: Ana Prueba Sintética"


def test_en_una_tabla_el_tipo_sale_de_la_etiqueta_del_mismo_numero():
    tabla = ("Nombre Funcionario | Número de Cédula | Vinculación\nAna Prueba Sintética | 1000234567 | Planta\n"
             "Nombre Funcionario: Ana Prueba Sintética | Número de Cédula: 1000234567 | Vinculación: Planta")
    kb = KBMemoria()
    sid = registrar(kb, [CITA, tabla])
    frags = kb.fragmentos(sid)
    datos = [dato("documento_afectado", "1000234567", frags[1].id, "Ana Prueba Sintética | 1000234567 | Planta")]
    r = Validador(kb, CATALOGO, None, hoy=date(2026, 12, 2)).validar(EntradaValidacion(
        solicitud_id=sid, sugerencia=sugerencia(frags[0].id, datos=datos, cita=CITA), datos_p1=[], lectura_completa=True))
    c = {x.campo: x for x in r.campos}
    assert c["tipo_documento_afectado"].valor == "CC" and not c["tipo_documento_afectado"].advertencias
    assert not c["documento_afectado"].advertencias


def test_el_correo_que_lleva_el_nombre_de_la_persona_es_suyo():
    encabezado = ("Para: Bienestar <bienestar@entidad-ficticia.example>; Cc: Otra Persona Ficticia "
                  "<otra@entidad-ficticia.example>; Ana Prueba Sintética <aprueba@entidad-ficticia.example>")
    kb = KBMemoria()
    sid = registrar(kb, [f"{CITA}. {PERSONA}", encabezado])
    frags = kb.fragmentos(sid)
    datos = [dato("documento_afectado", "1000234567", frags[0].id, "cédula 1.000.234.567"),
             dato("nombre_afectado", "Ana Prueba Sintética", frags[0].id, "Ana Prueba Sintética")]
    r = Validador(kb, CATALOGO, None, hoy=date(2026, 12, 2)).validar(EntradaValidacion(
        solicitud_id=sid, sugerencia=sugerencia(frags[0].id, datos=datos, cita=CITA), datos_p1=[], lectura_completa=True))
    correo = next(c for c in r.campos if c.campo == "correo_afectado")
    assert correo.valor == "aprueba@entidad-ficticia.example" and not correo.advertencias
