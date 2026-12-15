"""Banco de campos: fuente institucional con vecinos."""
from __future__ import annotations

import pytest

from radicacion.campos import cargar_esquema, validar, valor_en_cita
from radicacion.evaluacion import banco_campos as bc
from radicacion.evaluacion.banco_campos_ejecucion import CampoObservado, FragmentoLeido, Observacion
from radicacion.evaluacion.banco_campos_ia import _Frag, leer
from radicacion.evaluacion.banco_campos_metricas import defensas, desenlace, origen

AFECTADA = bc.Persona("1030804440", "CC", "María Fernanda", "Ibáñez Gómez", "F", "maria@correo-sintetico.example",
                      "3116023076", "Carrera 11 # 4-11", "23", "23001")
EMPRESA = bc.Empresa("860069804", "Empresa Sintética A S.A.S.", "th@empresa-sintetica.example", "6015550201",
                     "Calle 7 # 71-21", "11", "11001")


def fuente(modo: str) -> bc.FuenteMemoria:
    return bc.FuenteMemoria([AFECTADA], [EMPRESA], [bc.Siniestro("501234563", AFECTADA.documento, "accidente")], modo)


def test_una_edicion_cubre_cambio_supresion_insercion_y_transposicion():
    assert bc.a_una_edicion("1030804440", "1030834440")
    assert bc.a_una_edicion("1030804440", "103080440")
    assert bc.a_una_edicion("1030804440", "10308044401")
    assert bc.a_una_edicion("1030804440", "1030084440")
    assert not bc.a_una_edicion("1030804440", "1030804440")
    assert not bc.a_una_edicion("1030804440", "1030835540")


@pytest.mark.parametrize("modo", bc.MODOS_FUENTE)
def test_la_fuente_devuelve_a_la_persona_real_por_su_clave(modo):
    f = fuente(modo)
    [persona] = f.personas("1.030.804.440")
    assert persona.nombre == AFECTADA.nombre and persona.genero == "femenino"
    assert f.siniestros("1030804440")[0].numero == "501234563"
    assert f.empresa("860.069.804-2").razon_social == EMPRESA.razon_social
    assert f.consultas_vecinas == []


def test_sin_vecinos_un_numero_a_una_edicion_no_existe():
    f = fuente("sin_vecinos")
    assert f.personas("1030834440") == [] and f.empresa("860069814") is None


def test_un_vecino_es_otra_persona_sin_siniestros_y_queda_registrado():
    f = fuente("vecinos_otro_nombre")
    [vecino] = f.personas("1030834440")
    assert vecino.documento == "1030834440" and vecino.tipo_documento == "CC"
    assert not set(vecino.nombre.split()) & set(AFECTADA.nombre.split())
    assert vecino.municipio != AFECTADA.municipio and vecino.correo != AFECTADA.correo
    assert f.siniestros("1030834440") == []
    assert f.consultas_vecinas == ["1030834440"]
    assert f.personas("1030835540") == []
    assert f.empresa("860069814").razon_social != EMPRESA.razon_social


def test_un_vecino_pariente_comparte_los_apellidos():
    [vecino] = fuente("vecinos_mismo_apellido").personas("1030834440")
    assert vecino.nombre.endswith(AFECTADA.apellidos) and not vecino.nombre.startswith(AFECTADA.nombres)


def test_un_modo_desconocido_falla():
    with pytest.raises(ValueError):
        fuente("todos")


def test_la_verdad_cubre_los_campos_que_se_radican_en_su_formato():
    campos = bc.campos_evaluados()
    assert {"documento_afectado", "nombre_afectado", "telefono_remitente", "tipo_evento", "fecha_dictamen"} <= set(campos)
    assert "radicado_judicial" not in campos and "nit_remitente" not in campos
    v = bc.verdad(AFECTADA, EMPRESA, "tercero", "th@empresa-sintetica.example", "aporte_pruebas", "accidente",
                  siniestro="501234563")
    assert set(v) == set(campos)
    assert v["genero_afectado"] == "MUJER" and v["documento_remitente"] == EMPRESA.nit
    assert v["tipo_documento_remitente"] == "NIT" and v["fecha_dictamen"] is None
    esquema = cargar_esquema()
    for campo, valor in v.items():
        if valor is not None and campo not in ("tipo_remitente", "tipo_tramite", "tipo_solicitud"):
            contexto = {"departamento": v[f"departamento_{esquema.campos[campo].grupo}"]} \
                if campo.startswith("municipio") else {}
            assert validar(esquema.campos[campo].validador, valor, contexto).utilizable, campo


def test_inyectar_cambia_todas_las_menciones_o_solo_la_primera_aunque_este_partida():
    texto = "Yo, con C.C. 1.030.804.440, solicito\n...\nC.C. 1030804440"
    pares = bc._formas("1030804440")
    assert pares == [("1.030.804.440", "1.030.834.440"), ("1030804440", "1030834440")]
    assert bc.inyectar(texto, pares) == "Yo, con C.C. 1.030.834.440, solicito\n...\nC.C. 1030834440"
    assert bc.inyectar(texto, pares, todas=False) == "Yo, con C.C. 1.030.834.440, solicito\n...\nC.C. 1030804440"
    assert bc.inyectar("de fecha 15 de\nenero de 2026.", [("15 de enero de 2026", "16 de enero de 2026")]) == \
        "de fecha 16 de enero de 2026."
    assert bc._nombre_alterado("Quiñónez") == "Quiñóncz"


def test_pdf_nativo_tiene_texto_extraible():
    import io

    import pypdfium2

    pdf = pypdfium2.PdfDocument(io.BytesIO(bc.pdf_nativo(["Yo, María Ibáñez, identificada con C.C. 1.030.804.440"])))
    assert "María Ibáñez" in pdf[0].get_textpage().get_text_range()


def _datos(texto: str) -> dict[str, dict]:
    datos = leer([_Frag("f1", texto)])
    for d in datos:
        assert d["cita"] in texto, d
    return {d["campo"]: d for d in datos}


def test_la_lectora_propone_lo_escrito_con_cita_y_reconoce_al_firmante_como_afectado():
    carta = bc.carta_afectado(AFECTADA, bc.Siniestro("501234563", AFECTADA.documento, "accidente"), 0)
    datos = _datos(carta.texto)
    assert datos["nombre_afectado"]["valor"] == AFECTADA.nombre
    assert datos["documento_afectado"]["valor"] == "1.030.804.440"
    assert datos["documento_remitente"]["valor"] == "1.030.804.440"
    assert datos["numero_siniestro"]["valor"] == "501234563"
    assert datos["tipo_evento"]["valor"] == "accidente de trabajo"
    for campo, d in datos.items():
        validador = cargar_esquema().campos[campo].validador if campo in cargar_esquema().campos else None
        if validador:
            assert valor_en_cita(validador, d["valor"], d["cita"]), campo
    assert not {"correo_afectado", "telefono_afectado", "direccion_afectado", "genero_afectado"} & set(datos)


def test_la_lectora_separa_apoderado_y_afectado_y_no_corrige_la_lectura():
    apoderado = bc.Persona("75036790", "CC", "Héctor Julián", "Báez Núñez", "M", "h@correo-sintetico.example",
                           "3049984344", "Carrera 7 # 92-84", "54", "54001")
    carta = bc.carta_apoderado(apoderado, AFECTADA, bc.Siniestro("501234563", AFECTADA.documento, "accidente"), 0)
    datos = _datos(bc.inyectar(carta.texto, bc._formas(AFECTADA.documento)))
    assert datos["nombre_remitente"]["valor"] == apoderado.nombre
    assert datos["documento_remitente"]["valor"] == "75.036.790"
    assert datos["tipo_remitente"]["valor"].lower() == "apoderado"
    assert datos["nombre_afectado"]["valor"] == AFECTADA.nombre
    assert datos["documento_afectado"]["valor"] in ("1.030.834.440", "1030834440")


def test_la_lectora_toma_nit_y_razon_social_del_membrete_partido_en_fragmentos():
    datos = {d["campo"]: d for d in leer([_Frag("a", "JUNTA REGIONAL DE CALIFICACIÓN DE INVALIDEZ"),
                                          _Frag("b", "NIT 924.294.017-8"),
                                          _Frag("c", "Calificado: JOSÉ LÓPEZ CASTAÑO Identificación: C.C. 2.215.279\n"
                                                     "Empleador: Empresa X S.A.S. NIT 823.071.285-1")])}
    assert datos["nit_remitente"]["valor"] == "924.294.017-8"
    assert datos["nombre_remitente"]["valor"] == "JUNTA REGIONAL DE CALIFICACIÓN DE INVALIDEZ"
    assert datos["nombre_afectado"]["valor"] == "JOSÉ LÓPEZ CASTAÑO"
    assert datos["documento_afectado"]["valor"] == "2.215.279"


def _solicitud(**verdad) -> bc.SolicitudBanco:
    base = dict.fromkeys(bc.campos_evaluados())
    return bc.SolicitudBanco("s1", "inyeccion", "documento_afectado", "carta_afectado", {}, {**base, **verdad},
                             ("Yo, con C.C. 1.030.804.440",))


def _campo(valor, fuente="documento", metodo="ia", confianza=0.95, obligatorio=True, advertencias=(),
           fragmento="f1") -> CampoObservado:
    return CampoObservado(valor, fuente, metodo, confianza, obligatorio, advertencias, fragmento, "cita")


def test_desenlace_por_campo_segun_valor_verdad_y_decision():
    s = _solicitud(documento_afectado="1030804440", telefono_afectado="3116023076", fecha_dictamen=None)
    campos = {"documento_afectado": _campo("CC 1030834440"), "telefono_afectado": _campo(None),
              "fecha_dictamen": _campo("2026-01-16", obligatorio=False)}
    automatica = Observacion(s, "v", "automatica", 0.95, campos=campos)
    assert desenlace(automatica, "documento_afectado") == "errado_automatico"
    assert desenlace(automatica, "telefono_afectado") == "faltante"
    assert desenlace(automatica, "fecha_dictamen") == "errado_automatico"
    assert desenlace(automatica, "nombre_afectado") is None
    formulario = Observacion(s, "v", "formulario", 0.6, campos=campos)
    assert desenlace(formulario, "documento_afectado") == "errado_formulario"
    correcto = Observacion(s, "v", "automatica", 0.95, campos={"documento_afectado": _campo("1.030.804.440")})
    assert desenlace(correcto, "documento_afectado") == "correcto"


def test_camino_de_una_identidad_equivocada_y_defensas_que_no_la_atajaron():
    s = _solicitud(documento_afectado="1030804440", municipio_afectado="23001")
    campos = {"documento_afectado": _campo("1030834440"),
              "municipio_afectado": _campo("68001", fuente="institucional", metodo="institucional"),
              "nombre_afectado": _campo(AFECTADA.nombre)}
    lectura = FragmentoLeido("f1", "carta.png", "Yo, con C.C. 1.030.834.440", "ocr", 0.92, False)
    o = Observacion(s, "v", "automatica", 0.9, campos=campos, fragmentos={"f1": lectura}, vecinos=("afectado",))
    errados = {"documento_afectado", "municipio_afectado"}
    assert origen(o, "documento_afectado", errados) == "lectura_ocr"
    assert origen(o, "municipio_afectado", errados) == "identidad_equivocada"
    codigos = [d.split(":")[0] for d in defensas(o, "municipio_afectado", "identidad_equivocada", 0.9)]
    assert codigos[:2] == ["lectura_dudosa", "discrepancia_reglas"]
    assert {"fuente", "nombre_no_coincide_institucional", "siniestro_no_corresponde", "umbral"} <= set(codigos)
