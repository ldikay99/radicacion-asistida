"""P1 · Extracción por reglas de datos clave con evidencia literal."""
from __future__ import annotations

import pytest

from radicacion.dominio.modelos import Fragmento, TipoDocumento, TipoFragmento
from radicacion.p1_recepcion.extraccion import CAMPOS, cargar_juntas, extraer_datos, extraer_de_fragmento


def frag(texto: str, tipo: TipoFragmento = TipoFragmento.PARRAFO, pagina: int | None = 2) -> Fragmento:
    return Fragmento(solicitud_id="sol_1", documento_id="anx_1", documento_nombre="anexo.pdf",
                     tipo_documento=TipoDocumento.ANEXO, pagina=pagina, tipo=tipo, texto=texto)


def valores(texto: str, campo: str, tipo: TipoFragmento = TipoFragmento.PARRAFO) -> list[str]:
    return [d.valor for d in extraer_de_fragmento(frag(texto, tipo)) if d.campo == campo]


@pytest.mark.parametrize("texto,esperado", [
    ("identificado con C.C. 1.020.304.050 de Bogotá", "CC 1020304050"),
    ("CC 1020304050", "CC 1020304050"),
    ("cédula de ciudadanía No. 52.345.678", "CC 52345678"),
    ("Cedula 79123456", "CC 79123456"),
    ("T.I. 1.098.765.432", "TI 1098765432"),
    ("tarjeta de identidad número 1098765432", "TI 1098765432"),
    ("C.E. 456789", "CE 456789"),
    ("cédula de extranjería: 987654", "CE 987654"),
    ("pasaporte AB123456", "PA AB123456"),
    ("PA 7654321", "PA 7654321"),
    ("NIT 900.123.456-7", "NIT 900123456"),
    ("CC#52123456", "CC 52123456"), ("c.c 52,123,456", "CC 52123456"), ("CC No. 4567", "CC 4567"),
    ("C.C. N° 1.234.567", "CC 1234567"), ("céd. 79 123 456", "CC 79123456"), ("cc. 80123456", "CC 80123456"),
    ("identificado con 52.123.456", "ND 52123456"), ("documento de identidad: 1012345678", "ND 1012345678"),
    ("PPT 12345678", "PT 12345678"), ("PEP 123456789012345", "PE 123456789012345"),
    ("PEP-TUTOR 1234567", "PC 1234567"), ("registro civil 1098765432", "RC 1098765432"),
    ("NUIP 1098765432", "RC 1098765432"), ("T. de I. 1098765432", "TI 1098765432"),
    ("C.E. AB12345", "CE AB12345"), ("cédula de extranjería E-123456", "CE E123456"),
    ("Nit: 830106999", "NIT 830106999"),
])
def test_documentos_con_etiqueta(texto, esperado):
    assert valores(texto, "documento_identidad") == [esperado]


@pytest.mark.parametrize("texto", ["SUCCESO 1234567", "telefono 3001234567", "la cuenta 123456789", "ACCESO 99999",
                                   "cc 1234567", "pa 123456", "pago de $ 1.234.567 pesos"])
def test_numeros_sin_etiqueta_no_son_documento(texto):
    assert valores(texto, "documento_identidad") == []


@pytest.mark.parametrize("texto,esperado", [
    ("NIT 900.123.456-7", "900123456"), ("NIT: 900123456", "900123456"), ("nit No. 900123456-1", "900123456"),
    ("N.I.T. 811044203", "811044203"), ("NIT 12345678", "12345678"),
])
def test_nit_con_y_sin_digito_de_verificacion(texto, esperado):
    assert valores(texto, "nit") == [esperado]


def test_nit_demasiado_largo_no_se_extrae():
    assert valores("NIT 12345678901", "nit") == []


@pytest.mark.parametrize("texto,esperado", [
    ("Siniestro:503464970", "503464970"), ("siniestro No. 590123456789", "590123456789"),
    ("N° siniestro 123456789012345", "123456789012345"), ("número de siniestro\n590111222333", "590111222333"),
])
def test_siniestro_cerca_de_la_palabra(texto, esperado):
    assert valores(texto, "numero_siniestro") == [esperado]


@pytest.mark.parametrize("texto", [
    "siniestro 12345678", "siniestro 1234567890123456", "radicado 590123456789", "siniestro 000000000",
    "siniestro del 15 de marzo, radicado 590123456789",
])
def test_siniestro_invalido_o_sin_contexto(texto):
    assert valores(texto, "numero_siniestro") == []


def test_siniestro_en_columna_de_tabla():
    tabla = "Consumidor | Documento | Siniestro\nAna Ejemplo | CC 1000000001 | 590444555666"
    datos = [d for d in extraer_de_fragmento(frag(tabla, TipoFragmento.TABLA)) if d.campo == "numero_siniestro"]
    assert [d.valor for d in datos] == ["590444555666"]
    assert datos[0].evidencia.cita == "Ana Ejemplo | CC 1000000001 | 590444555666"


@pytest.mark.parametrize("texto,esperado", [
    ("el 15/03/2026", "15/03/2026"), ("el 5-3-2026", "05/03/2026"), ("fecha 2026-03-15", "15/03/2026"),
    ("15 de marzo de 2026", "15/03/2026"), ("1° de septiembre del 2025", "01/09/2025"),
    ("3 de Setiembre de 2025", "03/09/2025"), ("15 DE MARZO DE 2026", "15/03/2026"),
])
def test_fechas_en_varios_formatos(texto, esperado):
    assert valores(texto, "fecha") == [esperado]


@pytest.mark.parametrize("texto", ["31/02/2026", "2026-13-01", "45 de marzo de 2026", "12/2026",
                                   "01/04/0905", "3 de mayo de 0026", "1899-12-31"])
def test_fechas_invalidas_se_descartan(texto):
    assert valores(texto, "fecha") == []


def test_fecha_extraida_siempre_con_anio_de_cuatro_digitos():
    assert valores("nacido el 01/04/1905", "fecha") == ["01/04/1905"]


def test_fecha_dictamen_es_la_que_sigue_a_dictamen():
    texto = ("Constancia: el dictamen No. 05202600123 de 15 de enero de 2026 está en firme. "
             "Dado en Medellín el 20/02/2026.")
    datos = [d for d in extraer_de_fragmento(frag(texto)) if d.campo == "fecha_dictamen"]
    assert [d.valor for d in datos] == ["15/01/2026"]
    assert datos[0].evidencia.cita == "dictamen No. 05202600123 de 15 de enero de 2026"
    assert sorted(valores(texto, "fecha")) == ["15/01/2026", "20/02/2026"]


def test_correos():
    assert valores("Escribir a Ana.Perez@Correo-Ejemplo.com.co o notificaciones@juzgado.gov.co.", "correo") == [
        "ana.perez@correo-ejemplo.com.co", "notificaciones@juzgado.gov.co"]


@pytest.mark.parametrize("texto,esperado", [
    ("respuesta SAL20260001234567", "SAL20260001234567"), ("radicado ENT-2026-0001234567", "ENT20260001234567"),
    ("ENT 2026 0001234567", "ENT20260001234567"), ("(SAL-2025 6836899)", "SAL20256836899"),
])
def test_radicados_referenciados(texto, esperado):
    assert valores(texto, "radicado_referenciado") == [esperado]


@pytest.mark.parametrize("texto", ["SALUD 2026", "SAL123", "PERSONAL20260001", "ENTREGA 2026-0001",
                                   "su oficio 2026-EE-123456"])
def test_no_son_radicados(texto):
    assert valores(texto, "radicado_referenciado") == []


def test_catalogo_tiene_19_juntas_con_nit_de_9_digitos():
    juntas = cargar_juntas()
    assert len(juntas) == 19
    assert all(len(j.nit) == 9 and j.nit.isdigit() for j in juntas)
    assert len({j.nit for j in juntas}) == 19


@pytest.mark.parametrize("texto,nit", [
    ("Junta Regional de Calificación de Invalidez de Bogotá y Cundinamarca", "830106999"),
    ("JUNTA REGIONAL DE CALIFICACION DE INVALIDEZ DE BOGOTA", "830106999"),
    ("la Junta Regional del Huila", "813008428"),
    ("Junta Regional de Calificación de Invalidez de Norte de Santander", "807007370"),
    ("Junta Regional de Calificación de Invalidez de Santander", "804000705"),
    ("Junta Regional de Calificación de Invalidez del Valle del Cauca", "805012111"),
    ("Junta Regional de Calificación de Invalidez del Cauca", "817006483"),
    ("JRCI de Nariño", "900587628"),
    ("junta regional de calificacion de invalidez de narino", "900587628"),
])
def test_junta_regional_y_su_nit(texto, nit):
    assert valores(texto, "nit_junta") == [nit]
    assert len(valores(texto, "junta_regional")) == 1


def test_junta_nacional_no_es_regional():
    assert valores("Junta Nacional de Calificación de Invalidez", "junta_regional") == []
    assert valores("Junta Regional de Calificación de Invalidez de Metales", "junta_regional") == []


@pytest.mark.parametrize("texto,esperado", [
    ("CONSTANCIA DE EJECUTORIA", "constancia de ejecutoria"), ("el dictamen quedó en firme", "en firme"),
    ("constancia de firmeza", "constancia de firmeza"), ("se encuentra ejecutoriado", "ejecutoriado"),
    ("acta de ejecutoria", "acta de ejecutoria"),
])
def test_firmeza_y_ejecutoria(texto, esperado):
    assert valores(texto, "firmeza_ejecutoria") == [esperado]


def test_reposicion():
    assert valores("interpone recurso de reposición", "mencion_reposicion") == ["recurso de reposición"]


def test_documento_desde_campos_del_formulario_con_su_tipo():
    campos = [frag("tipo_documento: Cédula de ciudadanía", TipoFragmento.CAMPO, None),
              frag("numero_documento: 1.000.345.678", TipoFragmento.CAMPO, None)]
    datos = [d for d in extraer_datos(campos) if d.campo == "documento_identidad"]
    assert [d.valor for d in datos] == ["CC 1000345678"]
    assert datos[0].evidencia.cita == "numero_documento: 1.000.345.678"


def test_documento_del_formulario_sin_tipo_queda_nd():
    datos = extraer_datos([frag("identificacion: 1000345678", TipoFragmento.CAMPO, None)])
    assert [d.valor for d in datos if d.campo == "documento_identidad"] == ["ND 1000345678"]


TEXTOS_VARIADOS = [
    "El afectado C.C. No. 1.020.304.050, siniestro No.\n590123456, NIT 900.123.456-7.",
    "Dictamen 11202600063 de 15\nde enero de 2026; radicado SAL-2025-6836899; correo a.b@c-d.co",
    "JUNTA REGIONAL DE CALIFICACIÓN\nDE INVALIDEZ DE ANTIOQUIA. CONSTANCIA DE EJECUTORIA. En  firme.",
    "Nombre | Documento | Siniestro\nAna | CC 1000000001 | 590444555666",
]


@pytest.mark.parametrize("texto", TEXTOS_VARIADOS)
def test_la_cita_siempre_es_subcadena_literal_del_fragmento(texto):
    tipo = TipoFragmento.TABLA if "|" in texto else TipoFragmento.PARRAFO
    f = frag(texto, tipo, pagina=7)
    datos = extraer_de_fragmento(f)
    assert datos
    for d in datos:
        assert d.evidencia.cita and d.evidencia.cita in f.texto
        assert d.evidencia.fragmento_id == f.id
        assert d.evidencia.documento_nombre == "anexo.pdf" and d.evidencia.pagina == 7
        assert d.metodo == "regla" and d.verificado is True
        assert d.campo in CAMPOS


def test_extraer_datos_deduplica_por_campo_y_valor_y_respeta_ya_extraidos():
    f1, f2 = frag("siniestro 590123456 y CC 1000000001"), frag("Reitero siniestro 590123456")
    vistos: set[tuple[str, str]] = set()
    primera = extraer_datos([f1, f2], vistos)
    assert [d.valor for d in primera if d.campo == "numero_siniestro"] == ["590123456"]
    assert next(d for d in primera if d.campo == "numero_siniestro").evidencia.fragmento_id == f1.id
    assert extraer_datos([f2], vistos) == []
    assert ("documento_identidad", "CC 1000000001") in vistos


def test_fragmentos_con_el_mismo_texto_dan_cada_dato_una_vez_con_la_primera_evidencia():
    repetidos = [frag("Siniestro 590123456 de la C.C. 1020304050.", pagina=p) for p in (1, 2, 3)]
    tabla = frag("Siniestro 590123456 de la C.C. 1020304050.", TipoFragmento.TABLA, pagina=4)
    datos = extraer_datos([*repetidos, tabla])
    assert sorted((d.campo, d.valor) for d in datos) == [("documento_identidad", "CC 1020304050"),
                                                          ("numero_siniestro", "590123456")]
    assert {d.evidencia.pagina for d in datos} == {1}


def test_leyenda_de_formulario_no_define_el_tipo():
    assert valores("Tipo: CC PEP CE PA PPT  1012345678", "documento_identidad") == ["ND 1012345678"]
    assert valores("Documento: CC / CE / PA 52.123.456", "documento_identidad") == ["ND 52123456"]


def test_etiqueta_y_numero_en_celdas_distintas():
    tabla = "Nombre | Cédula | Valor\nAna Ejemplo | 52.123.456 | 1.234.567"
    datos = [d for d in extraer_de_fragmento(frag(tabla, TipoFragmento.TABLA)) if d.campo == "documento_identidad"]
    assert [d.valor for d in datos] == ["CC 52123456"]
    assert datos[0].evidencia.cita == "Ana Ejemplo | 52.123.456 | 1.234.567"


def test_expediente_exp_es_radicado_referenciado():
    assert valores("expediente EXP 2026 0098765", "radicado_referenciado") == ["EXP20260098765"]


def test_junta_nombrada_sin_regional_como_firman_varias_juntas():
    from radicacion.dominio.modelos import TipoDocumento
    f = Fragmento(solicitud_id="s", documento_id="d", documento_nombre="cuerpo", tipo_documento=TipoDocumento.CUERPO,
                  orden=0, texto="JUNTA DE CALIFICACIÓN DE INVALIDEZ DEL META\nCalle 1 # 2-3")
    datos = {(d.campo, d.valor) for d in extraer_de_fragmento(f)}
    assert ("nit_junta", "822001390") in datos
    f2 = f.model_copy(update={"texto": "Junta Nacional de Calificación de Invalidez"})
    assert not [d for d in extraer_de_fragmento(f2) if d.campo == "nit_junta"]


@pytest.mark.parametrize("texto, esperado", [
    ("Origen: Accidente de trabajo ocurrido el 12 de agosto", ["accidente"]),
    ("calificó el origen como ENFERMEDAD LABORAL del túnel del carpo", ["enfermedad"]),
    ("Pérdida de capacidad laboral por Enfermedad Común", ["enfermedad"]),
    ("la ARL cubre los accidentes de trabajo y las enfermedades laborales", []),
    ("en caso de accidente de trabajo o enfermedad laboral comuníquese", []),
    ("reporte de enfermedad laboral / accidente de trabajo", []),
])
def test_tipo_de_evento_por_mencion_singular(texto, esperado):
    f = Fragmento(solicitud_id="s", documento_id="d", documento_nombre="cuerpo", tipo_documento=TipoDocumento.CUERPO,
                  orden=0, texto=texto)
    assert [d.valor for d in extraer_de_fragmento(f) if d.campo == "tipo_evento"] == esperado


def test_junta_con_la_l_leida_como_i_mayuscula():
    from radicacion.dominio.modelos import TipoDocumento
    f = Fragmento(solicitud_id="s", documento_id="d", documento_nombre="cuerpo", tipo_documento=TipoDocumento.CUERPO,
                  orden=0, texto="Junta Regional De Calificación De Invalidez Del HuiIa")
    assert ("nit_junta", "813008428") in {(d.campo, d.valor) for d in extraer_de_fragmento(f)}


def test_siniestro_con_la_palabra_partida_por_la_extraccion_del_pdf():
    from radicacion.dominio.modelos import TipoDocumento
    f = Fragmento(solicitud_id="s", documento_id="d", documento_nombre="anexo", tipo_documento=TipoDocumento.ANEXO,
                  orden=0, texto="Sini estro 501234563 – Fecha del evento: 20/11/2026")
    assert ("numero_siniestro", "501234563") in {(d.campo, d.valor) for d in extraer_de_fragmento(f)}
