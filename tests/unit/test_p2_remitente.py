from __future__ import annotations

import pytest

from datetime import date

from p2_apoyo import CATALOGO, KBMemoria, registrar
from test_p2_validacion import campos, dato, sugerencia, validar

from radicacion.adaptadores.fuente_institucional_local import FuenteInstitucionalLocal
from radicacion.p2_analisis.validacion import EntradaValidacion, Validador

CITA = "controversia del dictamen junta regional"


def _preparar(texto: str, remitente: str | None = None, nombre: str | None = None):
    kb = KBMemoria()
    sid = registrar(kb, [texto])
    solicitud = kb.obtener_solicitud(sid)
    kb.guardar_solicitud(solicitud.model_copy(update={"remitente": remitente, "remitente_nombre": nombre}))
    return kb, sid, kb.fragmentos(sid)[0]


def _fuente(tmp_path, contenido: str) -> FuenteInstitucionalLocal:
    ruta = tmp_path / "fuente.yaml"
    ruta.write_text(contenido, encoding="utf-8")
    return FuenteInstitucionalLocal(ruta)


REENVIO = ("Cordial saludo, remito comunicado para el trámite correspondiente.\n\n"
           "De: Analista Ficticia <analista@empresa-sintetica-a.example>\n"
           "Enviado: martes, 8 de septiembre de 2026 11:33\n"
           "Para: Servicio al cliente <servicio@positiva.gov.co>\n"
           "Asunto: pruebas del trabajador\n\n"
           "Afectada Laura Sintética Uno, cédula 1012345678, siniestro 501234563. " + CITA)


def test_reenvio_interno_toma_el_correo_del_remitente_original_con_su_cita():
    kb, sid, f = _preparar(REENVIO, "servicio@positiva.gov.co", "Servicio al cliente")
    c = campos(validar(kb, sid, sugerencia(f.id, cita=CITA)))
    assert c["correo_remitente"].valor == "analista@empresa-sintetica-a.example"
    assert c["correo_remitente"].fuente == "canal"
    assert c["correo_remitente"].evidencia.fragmento_id == f.id
    assert c["correo_remitente"].evidencia.cita.startswith("De: Analista Ficticia")


def test_reenvio_interno_sin_remitente_externo_no_usa_el_buzon_interno():
    texto = "Remito comunicado. Afectada Laura Sintética Uno, cédula 1012345678, siniestro 501234563. " + CITA
    kb, sid, f = _preparar(texto, "servicio@positiva.gov.co", "Servicio al cliente")
    assert campos(validar(kb, sid, sugerencia(f.id, cita=CITA)))["correo_remitente"].valor is None


def test_canal_externo_se_conserva_aunque_la_cadena_traiga_otros_remitentes():
    kb, sid, f = _preparar(REENVIO, "otra.persona@empresa-sintetica-a.example")
    c = campos(validar(kb, sid, sugerencia(f.id, cita=CITA)))
    assert c["correo_remitente"].valor == "otra.persona@empresa-sintetica-a.example"


CARTA_PROPIA = ("Envío los documentos solicitados de la señora Laura Sintética Uno, identificada con CC 1012345678, "
                "siniestro 501234563. " + CITA)


def _datos_afectado(f):
    return [dato("documento_afectado", "1012345678", f.id, "CC 1012345678"),
            dato("nombre_afectado", "Laura Sintética Uno", f.id, "señora Laura Sintética Uno"),
            dato("numero_siniestro", "501234563", f.id, "siniestro 501234563")]


def test_buzon_con_el_nombre_abreviado_del_afectado_es_el_afectado_en_revision():
    kb, sid, f = _preparar(CARTA_PROPIA, "laura.uno@correo.example", "Laura Uno")
    r = validar(kb, sid, sugerencia(f.id, cita=CITA, datos=_datos_afectado(f)))
    c = campos(r)
    assert c["documento_remitente"].valor == "1012345678" and c["tipo_remitente"].valor == "afectado"
    assert "remitente_por_nombre_del_buzon" in c["documento_remitente"].advertencias
    assert r.frenos


def test_afectado_que_escribe_desde_el_buzon_de_su_empleador_con_su_membrete_es_el_afectado():
    texto = "Empresa Sintética A S.A.S., NIT 860.069.804-2. " + CARTA_PROPIA
    kb, sid, f = _preparar(texto, "laura.uno@empresa-sintetica-a.example", "Laura Uno")
    datos = [*_datos_afectado(f), dato("nit_remitente", "860.069.804-2", f.id, "NIT 860.069.804-2"),
             dato("nombre_remitente", "Empresa Sintética A S.A.S.", f.id, "Empresa Sintética A S.A.S.")]
    c = campos(validar(kb, sid, sugerencia(f.id, cita=CITA, datos=datos)))
    assert c["documento_remitente"].valor == "1012345678" and c["tipo_remitente"].valor == "afectado"
    assert "remitente_por_nombre_del_buzon" in c["documento_remitente"].advertencias


def test_buzon_de_otra_persona_no_se_toma_como_el_afectado():
    for nombre in ("Marta Uno", "Uno Laura", "Laura", "Empresa Sintética A S.A.S."):
        kb, sid, f = _preparar(CARTA_PROPIA, "buzon@correo.example", nombre)
        c = campos(validar(kb, sid, sugerencia(f.id, cita=CITA, datos=_datos_afectado(f))))
        assert c["documento_remitente"].valor is None, nombre


def test_nombre_del_buzon_en_el_formulario_web_no_cuenta():
    from radicacion.dominio.modelos import Canal
    kb, sid, f = _preparar(CARTA_PROPIA, "laura.uno@correo.example", "Laura Uno")
    kb.guardar_solicitud(kb.obtener_solicitud(sid).model_copy(update={"canal": Canal.FORMULARIO_WEB}))
    assert campos(validar(kb, sid, sugerencia(f.id, cita=CITA, datos=_datos_afectado(f))))[
        "documento_remitente"].valor is None


def test_entidad_registrada_sin_nit_escrito_se_identifica_por_su_razon_social():
    texto = "La Empresa Sintética A S.A.S. remite las pruebas. " + CARTA_PROPIA
    kb, sid, f = _preparar(texto, "radicacion@empresa-sintetica-a.example")
    s = sugerencia(f.id, cita=CITA, datos=[*_datos_afectado(f), dato(
        "nombre_remitente", "Empresa Sintética A S.A.S.", f.id, "La Empresa Sintética A S.A.S. remite")])
    r = validar(kb, sid, s)
    c = campos(r)
    assert c["documento_remitente"].valor == "860069804" and c["tipo_documento_remitente"].valor == "NIT"
    assert c["telefono_remitente"].fuente == "institucional"
    assert c["correo_remitente"].valor == "radicacion@empresa-sintetica-a.example"
    assert not any(o.startswith(("discrepancia_nit", "fuente:identidad_no_confirmada")) for o in r.observaciones)


def test_razon_social_parecida_no_identifica_a_ninguna_entidad():
    texto = "La Empresa Sintética A Servicios remite las pruebas. " + CARTA_PROPIA
    kb, sid, f = _preparar(texto, "radicacion@otra-empresa-ficticia.example")
    s = sugerencia(f.id, cita=CITA, datos=[*_datos_afectado(f), dato(
        "nombre_remitente", "Empresa Sintética A Servicios", f.id, "La Empresa Sintética A Servicios remite")])
    assert campos(validar(kb, sid, s))["documento_remitente"].valor is None


def test_entidad_identificada_por_nit_se_radica_con_la_razon_social_del_registro():
    texto = "EMPRESA SINTETICA A, NIT 860.069.804-2, remite las pruebas. " + CARTA_PROPIA
    kb, sid, f = _preparar(texto, "radicacion@empresa-sintetica-a.example")
    s = sugerencia(f.id, cita=CITA, datos=[*_datos_afectado(f),
                                           dato("nit_remitente", "860.069.804-2", f.id, "NIT 860.069.804-2"),
                                           dato("nombre_remitente", "EMPRESA SINTETICA A", f.id, "EMPRESA SINTETICA A")])
    r = validar(kb, sid, s)
    assert campos(r)["nombre_remitente"].valor == "Empresa Sintética A S.A.S."
    assert "fuente:nombre_de_la_fuente:nombre_remitente:razon_social" in r.observaciones


def test_junta_nombrada_sin_regional_ni_nit_se_identifica_por_el_catalogo(tmp_path):
    fuente = _fuente(tmp_path, """
empresas:
  - {nit: "805012111", razon_social: Junta Regional de Calificación de Invalidez del Valle del Cauca,
     correo: notificaciones@junta-ficticia.example, telefono: "6025550000", departamento: "76", municipio: "76001"}
""")
    texto = "La Junta de Calificación de Invalidez del Valle del Cauca informa. " + CARTA_PROPIA
    kb, sid, f = _preparar(texto, "notificaciones@junta-ficticia.example")
    s = sugerencia(f.id, cita=CITA, datos=[*_datos_afectado(f), dato(
        "nombre_remitente", "Junta de Calificación de Invalidez del Valle del Cauca", f.id,
        "La Junta de Calificación de Invalidez del Valle del Cauca")])
    c = campos(validar(kb, sid, s, fuente=fuente))
    assert c["documento_remitente"].valor == "805012111"
    assert c["nombre_remitente"].valor == "Junta Regional de Calificación de Invalidez del Valle del Cauca"
    assert c["municipio_remitente"].valor == "76001"


def test_nit_de_la_junta_por_la_mencion_de_la_junta_en_la_cita():
    texto = "Notificaciones Jrci Del Valle. " + CARTA_PROPIA
    kb, sid, f = _preparar(texto, "notificaciones@junta-ficticia.example", "Notificaciones Jrci Del Valle")
    s = sugerencia(f.id, cita=CITA, datos=[*_datos_afectado(f),
                                           dato("nit_junta", "805012111", f.id, "Jrci Del Valle")])
    r = validar(kb, sid, s)
    assert not any(o.startswith("ia:valor_no_esta_en_cita:nit_junta") for o in r.observaciones), r.observaciones
    assert campos(r)["documento_remitente"].valor == "805012111"
    s = sugerencia(f.id, cita=CITA, datos=[*_datos_afectado(f),
                                           dato("nit_junta", "811044203", f.id, "Jrci Del Valle")])
    assert "ia:valor_no_esta_en_cita:nit_junta" in validar(kb, sid, s).observaciones


def test_numero_rotulado_como_dictamen_no_es_siniestro():
    texto = "El dictamen #09209900001 de la señora Laura Sintética Uno, CC 1012345678. " + CITA
    kb, sid, f = _preparar(texto)
    s = sugerencia(f.id, cita=CITA, datos=[dato("documento_afectado", "1012345678", f.id, "CC 1012345678"),
                                           dato("numero_siniestro", "09209900001", f.id, "dictamen #09209900001")])
    r = validar(kb, sid, s)
    assert "ia:numero_con_etiqueta_de_otro_dato:numero_siniestro" in r.observaciones
    assert campos(r)["numero_siniestro"].valor is None


def test_nombre_con_las_mismas_palabras_se_radica_como_esta_en_la_fuente():
    texto = "Afectada UNO LAURA SINTETICA, cédula 1012345678, siniestro 501234563. " + CITA
    kb, sid, f = _preparar(texto)
    s = sugerencia(f.id, cita=CITA, datos=[
        dato("documento_afectado", "1012345678", f.id, "cédula 1012345678"),
        dato("nombre_afectado", "UNO LAURA SINTETICA", f.id, "Afectada UNO LAURA SINTETICA"),
        dato("numero_siniestro", "501234563", f.id, "siniestro 501234563")])
    c = campos(validar(kb, sid, s))
    assert c["nombre_afectado"].valor == "Laura Sintética Uno" and c["nombre_afectado"].fuente == "institucional"


def test_siniestro_propio_se_confirma_aunque_la_persona_no_este_en_la_fuente(tmp_path):
    fuente = _fuente(tmp_path, """
siniestros:
  - {numero: "501234563", documento_afectado: "1012345678", tipo_evento: enfermedad}
""")
    kb, sid, f = _preparar(CARTA_PROPIA)
    r = Validador(kb, CATALOGO, fuente, hoy=date(2026, 12, 2)).validar(EntradaValidacion(
        solicitud_id=sid, sugerencia=sugerencia(f.id, cita=CITA, datos=_datos_afectado(f))))
    c = campos(r)
    assert "fuente:persona_no_encontrada" in r.observaciones
    assert c["tipo_evento"].valor == "enfermedad" and c["tipo_evento"].fuente == "institucional"
    assert "fuente:siniestro_no_corresponde" not in r.observaciones


def test_el_nombre_de_un_buzon_citado_del_encabezado_no_es_el_nombre_del_remitente():
    texto = "De: Servicio al Cliente Ficticio <servicio@empresa-sintetica-a.example>\n\n" + CARTA_PROPIA
    kb, sid, f = _preparar(texto, "servicio@empresa-sintetica-a.example", "Servicio al Cliente Ficticio")
    s = sugerencia(f.id, cita=CITA, datos=[*_datos_afectado(f), dato(
        "nombre_remitente", "Servicio al Cliente Ficticio", f.id,
        "De: Servicio al Cliente Ficticio <servicio@empresa-sintetica-a.example>")])
    assert campos(validar(kb, sid, s))["nombre_remitente"].valor is None


def test_nit_escrito_y_buzon_del_dominio_de_la_entidad_registrada_la_identifican():
    texto = "Atentamente, Área de Medicina Laboral. NIT 860.069.804-2. " + CARTA_PROPIA
    kb, sid, f = _preparar(texto, "medicina@empresa-sintetica-a.example", "Medicina Laboral")
    s = sugerencia(f.id, cita=CITA, datos=[*_datos_afectado(f),
                                           dato("nit_remitente", "860.069.804-2", f.id, "NIT 860.069.804-2")])
    r = validar(kb, sid, s)
    c = campos(r)
    assert "fuente:identidad_no_confirmada:remitente" not in r.observaciones
    assert c["nombre_remitente"].valor == "Empresa Sintética A S.A.S." and c["telefono_remitente"].valor


def test_el_dominio_sin_nit_escrito_no_identifica():
    texto = "Atentamente, Área de Medicina Laboral. " + CARTA_PROPIA
    kb, sid, f = _preparar(texto, "medicina@empresa-sintetica-a.example", "Medicina Laboral")
    c = campos(validar(kb, sid, sugerencia(f.id, cita=CITA, datos=_datos_afectado(f))))
    assert c["documento_remitente"].valor is None and c["telefono_remitente"].valor is None


def test_junta_con_nombre_incompleto_nit_escrito_y_su_buzon_se_identifica_en_revision(tmp_path):
    fuente = _fuente(tmp_path, """
empresas:
  - {nit: "805012111", razon_social: Junta Regional de Calificación de Invalidez del Valle del Cauca,
     correo: notificaciones@junta-ficticia.example, telefono: "6025550000", departamento: "76", municipio: "76001"}
""")
    texto = "La Junta Regional de Calificación de Invalidez, NIT 805.012.111-0, informa. " + CARTA_PROPIA
    def con(f):
        return sugerencia(f.id, cita=CITA, datos=[
            *_datos_afectado(f), dato("nit_remitente", "805.012.111-0", f.id, "NIT 805.012.111-0"),
            dato("nombre_remitente", "Junta Regional de Calificación de Invalidez", f.id,
                 "La Junta Regional de Calificación de Invalidez")])
    kb, sid, f = _preparar(texto, "notificaciones@junta-ficticia.example")
    r = validar(kb, sid, con(f), fuente=fuente)
    c = campos(r)
    assert "fuente:identidad_no_confirmada:remitente" not in r.observaciones
    assert c["nombre_remitente"].valor == "Junta Regional de Calificación de Invalidez del Valle del Cauca"
    assert "nombre_junta_incompleto" in c["nombre_remitente"].advertencias and r.frenos
    kb, sid, f = _preparar(texto, "otra@correo.example")
    assert "fuente:identidad_no_confirmada:remitente" in validar(kb, sid, con(f), fuente=fuente).observaciones


def test_razon_social_escrita_junto_al_nit():
    texto = "Atentamente, EMPRESA DE PRUEBA FICTICIA S.A.S. NIT: 900.123.456-7 Dir: Calle 1. " + CARTA_PROPIA
    kb, sid, f = _preparar(texto, "radicacion@otra-ficticia.example")
    s = sugerencia(f.id, cita=CITA, datos=[*_datos_afectado(f), dato(
        "nit_remitente", "900.123.456-7", f.id, "EMPRESA DE PRUEBA FICTICIA S.A.S. NIT: 900.123.456-7")])
    c = campos(validar(kb, sid, s))
    assert c["nombre_remitente"].valor == "EMPRESA DE PRUEBA FICTICIA S.A.S."
    assert c["nombre_remitente"].evidencia.cita.startswith("EMPRESA DE PRUEBA FICTICIA")
    assert "razon_social_junto_al_nit" in c["nombre_remitente"].advertencias


def test_razon_social_larga_junto_al_nit_se_toma_entera_desde_la_linea_o_el_rotulo():
    razon = ("COOPERATIVA MULTIACTIVA DE TRABAJADORES Y PROVEEDORES DEL SECTOR DE LA CONSTRUCCIÓN Y EL TRANSPORTE "
             "FICTICIA DEL SUROCCIDENTE COLOMBIANO S.A.S.")
    assert len(razon) > 80
    for cita in (f"Entidad: {razon} NIT 900.123.456-7", f"cordial saludo\n{razon} NIT 900.123.456-7"):
        kb, sid, f = _preparar(cita.replace("\n", " ") + ". " + CARTA_PROPIA, "radicacion@otra-ficticia.example")
        datos = [*_datos_afectado(f), dato("nit_remitente", "900.123.456-7", f.id, cita)]
        c = campos(validar(kb, sid, sugerencia(f.id, cita=CITA, datos=datos)))
        assert c["nombre_remitente"].valor == razon, cita
        assert "razon_social_junto_al_nit" in c["nombre_remitente"].advertencias


def test_razon_social_junto_al_nit_confirmada_por_la_fuente_no_va_a_revision():
    texto = "Remite: Empresa Sintética A S.A.S. NIT 860.069.804-2. " + CARTA_PROPIA
    kb, sid, f = _preparar(texto, "notificaciones@empresa-sintetica-a.example")
    s = sugerencia(f.id, cita=CITA, datos=[*_datos_afectado(f), dato(
        "nit_remitente", "860.069.804-2", f.id, "Remite: Empresa Sintética A S.A.S. NIT 860.069.804-2")])
    nombre = campos(validar(kb, sid, s))["nombre_remitente"]
    assert nombre.valor == "Empresa Sintética A S.A.S." and "razon_social_junto_al_nit" not in nombre.advertencias


def test_entidad_registrada_por_su_dominio_y_su_razon_social_escrita():
    texto = "Reciba un cordial saludo de Empresa Sintética A. Remitimos el concepto. " + CARTA_PROPIA
    kb, sid, f = _preparar(texto, "medicina@empresa-sintetica-a.example", "Área Médica")
    r = validar(kb, sid, sugerencia(f.id, cita=CITA, datos=_datos_afectado(f)))
    c = campos(r)
    assert c["documento_remitente"].valor == "860069804"
    assert c["nombre_remitente"].valor == "Empresa Sintética A S.A.S."
    kb, sid, f = _preparar(texto, "medicina@otra-empresa.example", "Área Médica")
    assert campos(validar(kb, sid, sugerencia(f.id, cita=CITA, datos=_datos_afectado(f))))[
        "documento_remitente"].valor is None


def test_persona_sin_documento_desde_su_buzon_registra_al_afectado_en_revision():
    kb, sid, f = _preparar(CARTA_PROPIA, "marta.ficticia@gmail.com", "Marta Ficticia Dos")
    r = validar(kb, sid, sugerencia(f.id, cita=CITA, datos=_datos_afectado(f)))
    c = campos(r)
    assert c["documento_remitente"].valor == "1012345678" and c["tipo_remitente"].valor == "tercero"
    assert c["nombre_remitente"].valor == "Laura Sintética Uno"
    assert "remitente_registrado_como_afectado" in c["documento_remitente"].advertencias
    assert r.frenos
    for remitente, nombre in (("area@empresa-ficticia.example", "Marta Ficticia Dos"),
                              ("alcaldia.ficticia@gmail.com", "Alcaldía de Ficticia")):
        kb, sid, f = _preparar(CARTA_PROPIA, remitente, nombre)
        assert campos(validar(kb, sid, sugerencia(f.id, cita=CITA, datos=_datos_afectado(f))))[
            "documento_remitente"].valor is None, nombre


def test_el_afectado_que_firma_con_su_nombre_corto_se_radica_con_el_completo():
    texto = CARTA_PROPIA + " Atentamente, Laura Uno. CC 1012345678"
    kb, sid, f = _preparar(texto, "laura@correo.example")
    s = sugerencia(f.id, cita=CITA, datos=[*_datos_afectado(f),
                                           dato("documento_remitente", "1012345678", f.id, "CC 1012345678"),
                                           dato("nombre_remitente", "Laura Uno", f.id, "Atentamente, Laura Uno")])
    assert campos(validar(kb, sid, s))["nombre_remitente"].valor == "Laura Sintética Uno"


def test_nombre_parcial_de_la_ia_con_buzon_y_mencion_de_la_entidad_registrada():
    texto = "Cordial saludo de Empresa Sintética A. Remitimos el concepto. " + CARTA_PROPIA
    kb, sid, f = _preparar(texto, "medicina@empresa-sintetica-a.example", "Área Médica")
    s = sugerencia(f.id, cita=CITA, datos=[*_datos_afectado(f), dato(
        "nombre_remitente", "Empresa Sintética A Regional", f.id, "Empresa Sintética A")])
    c = campos(validar(kb, sid, s))
    assert c["documento_remitente"].valor == "860069804"
    assert c["nombre_remitente"].valor == "Empresa Sintética A S.A.S." and c["telefono_remitente"].valor


def test_nit_de_junta_del_catalogo_escrito_sin_nombre_identifica_a_la_junta(tmp_path):
    fuente = _fuente(tmp_path, """
empresas:
  - {nit: "805012111", razon_social: Junta Regional de Calificación de Invalidez del Valle del Cauca,
     correo: junta.ficticia@hotmail.com, telefono: "6025550000", departamento: "76", municipio: "76001"}
""")
    texto = "Notificación del dictamen. NIT 805.012.111-0. " + CARTA_PROPIA
    kb, sid, f = _preparar(texto, "notificaciones@otro-dominio-ficticio.example")
    s = sugerencia(f.id, cita=CITA, datos=[*_datos_afectado(f),
                                           dato("nit_remitente", "805.012.111-0", f.id, "NIT 805.012.111-0")])
    c = campos(validar(kb, sid, s, fuente=fuente))
    assert c["nombre_remitente"].valor == "Junta Regional de Calificación de Invalidez del Valle del Cauca"


def test_sin_ia_un_nit_no_es_el_documento_del_afectado():
    from p2_apoyo import dato_p1
    texto = "Solicitud de la empresa NIT 860.069.804-2 por la trabajadora. " + CARTA_PROPIA
    kb, sid, f = _preparar(texto)
    p1 = [dato_p1(kb, sid, "documento_identidad", "NIT 860069804", "NIT 860.069.804-2")]
    from radicacion.p2_analisis.validacion import EntradaValidacion, Validador
    from radicacion.adaptadores.fuente_institucional_local import FuenteInstitucionalLocal
    r = Validador(kb, CATALOGO, FuenteInstitucionalLocal(), hoy=date(2026, 12, 2)).validar(
        EntradaValidacion(solicitud_id=sid, sugerencia=None, datos_p1=p1))
    assert campos(r)["documento_afectado"].valor != "860069804"


def test_desde_el_buzon_de_una_entidad_registrada_una_persona_citada_no_es_el_remitente():
    texto = ("Empresa Sintética A informa la respuesta. De su mensaje: soy Marta Ficticia Dos, CC 52000111. "
             + CARTA_PROPIA)
    kb, sid, f = _preparar(texto, "notificaciones@empresa-sintetica-a.example", "Notificaciones")
    s = sugerencia(f.id, cita=CITA, datos=[*_datos_afectado(f),
                                           dato("documento_remitente", "52000111", f.id, "CC 52000111"),
                                           dato("nombre_remitente", "Marta Ficticia Dos", f.id, "Marta Ficticia Dos")])
    r = validar(kb, sid, s)
    c = campos(r)
    assert c["documento_remitente"].valor == "860069804" and "remitente_es_la_entidad_del_buzon" in r.observaciones
    assert c["nombre_remitente"].valor == "Empresa Sintética A S.A.S."


def test_correo_de_la_entidad_que_envia_por_un_operador_sale_de_la_solicitud_o_del_registro():
    base = "La Empresa Sintética A S.A.S. remite las pruebas. "
    for extra, esperado, fuente in (
            ("Para responder escriba a atencion@empresa-sintetica-a.example. ", "atencion@empresa-sintetica-a.example",
             "documento"),
            ("", "notificaciones@empresa-sintetica-a.example", "institucional")):
        texto = base + extra + CARTA_PROPIA
        kb, sid, f = _preparar(texto, "envios@operador-ficticio.example", "Operador de correspondencia")
        s = sugerencia(f.id, cita=CITA, datos=[*_datos_afectado(f), dato(
            "nombre_remitente", "Empresa Sintética A S.A.S.", f.id, "La Empresa Sintética A S.A.S. remite")])
        r = validar(kb, sid, s)
        c = campos(r)
        assert c["documento_remitente"].valor == "860069804"
        assert (c["correo_remitente"].valor, c["correo_remitente"].fuente) == (esperado, fuente)
        assert "correo_del_canal_es_de_un_tercero" in r.observaciones


def test_correo_personal_de_quien_firma_cuando_lo_reenvia_otra_entidad():
    texto = ("Yo, Laura Sintética Uno, identificada con CC 1012345678, solicito copia del dictamen. Recibo respuesta en "
             "laura.sintetica@correo-personal.example. " + CITA)
    datos = lambda f: [*_datos_afectado(f), dato("documento_remitente", "1012345678", f.id, "CC 1012345678"),  # noqa: E731
                       dato("nombre_remitente", "Laura Sintética Uno", f.id, "Yo, Laura Sintética Uno")]
    kb, sid, f = _preparar(texto, "sst.alcaldia.ficticia@gmail.com", "Alcaldía de Ficticia")
    r = validar(kb, sid, sugerencia(f.id, cita=CITA, datos=datos(f)))
    correo = campos(r)["correo_remitente"]
    assert (correo.valor, correo.fuente) == ("laura.sintetica@correo-personal.example", "documento")
    assert correo.evidencia.cita == "laura.sintetica@correo-personal.example"
    kb, sid, f = _preparar(texto, "laura.uno.sintetica@gmail.com", "Laura")
    assert campos(validar(kb, sid, sugerencia(f.id, cita=CITA, datos=datos(f))))[
        "correo_remitente"].valor == "laura.uno.sintetica@gmail.com"


def test_entidad_identificada_se_radica_con_su_razon_social_aunque_firme_una_persona_o_escriba_una_sigla():
    for citado, cita in (("Marta Ficticia Dos", "Firma: Marta Ficticia Dos"), ("Seguridad y Salud ESA", "Seguridad y Salud ESA")):
        texto = f"{cita}. NIT 860.069.804-2. " + CARTA_PROPIA
        kb, sid, f = _preparar(texto, "medicina@empresa-sintetica-a.example", "Medicina Laboral")
        s = sugerencia(f.id, cita=CITA, datos=[*_datos_afectado(f),
                                               dato("nit_remitente", "860.069.804-2", f.id, "NIT 860.069.804-2"),
                                               dato("nombre_remitente", citado, f.id, cita)])
        r = validar(kb, sid, s)
        assert campos(r)["nombre_remitente"].valor == "Empresa Sintética A S.A.S.", citado
        assert "fuente:nombre_citado_distinto:nombre_remitente" in r.observaciones


def test_el_nombre_que_propone_la_ia_con_el_documento_pegado_se_radica_limpio():
    texto = "Yo, Laura Sintética Uno, C.C. 1.012.345.678, solicito copia del dictamen. " + CITA
    kb, sid, f = _preparar(texto, "laura.uno@correo.example", "Laura Uno")
    s = sugerencia(f.id, cita=CITA, datos=[
        dato("documento_afectado", "1012345678", f.id, "C.C. 1.012.345.678"),
        dato("nombre_afectado", "Laura Sintética Uno, C.C. 1.012.345.678", f.id, "Laura Sintética Uno, C.C. 1.012.345.678"),
        dato("nombre_remitente", "Laura Sintética Uno C.C. 1.012.345.678", f.id, "Laura Sintética Uno, C.C. 1.012.345.678")])
    c = campos(validar(kb, sid, s))
    assert c["nombre_afectado"].valor == "Laura Sintética Uno"
    assert c["nombre_remitente"].valor == "Laura Sintética Uno"


def test_cita_con_una_errata_del_ocr_corregida_por_la_ia_se_toma_con_el_texto_literal():
    leido = "Nombre: Clínica Ficticia dle Occidente S.A.S. remite las pruebas. " + CARTA_PROPIA
    for origen, aceptada in (("ocr", True), ("nativo", False)):
        kb, sid, f = _preparar(leido, "radicacion@clinica-ficticia.example")
        kb.frags[f.id] = f.model_copy(update={"origen_texto": origen})
        s = sugerencia(f.id, cita=CITA, datos=[*_datos_afectado(f), dato(
            "nombre_remitente", "Clínica Ficticia de Occidente S.A.S.", f.id,
            "Nombre: Clínica Ficticia de Occidente S.A.S.")])
        r = validar(kb, sid, s)
        assert ("ia:cita_inexistente:nombre_remitente" not in r.observaciones) is aceptada, origen
        if aceptada:
            assert campos(r)["nombre_remitente"].evidencia.cita == "Nombre: Clínica Ficticia dle Occidente S.A.S."


def test_entidad_que_envia_por_un_operador_con_su_nit_y_su_correo_escritos_se_identifica():
    texto = ("Empresa Sintética A, NIT 860.069.804-2, remite las pruebas. Respuestas a atencion@empresa-sintetica-a.example. "
             + CARTA_PROPIA)
    kb, sid, f = _preparar(texto, "envios@operador-ficticio.example", "Operador de correspondencia")
    s = sugerencia(f.id, cita=CITA, datos=[*_datos_afectado(f),
                                           dato("nit_remitente", "860.069.804-2", f.id, "NIT 860.069.804-2")])
    r = validar(kb, sid, s)
    c = campos(r)
    assert "fuente:identidad_no_confirmada:remitente" not in r.observaciones
    assert c["nombre_remitente"].valor == "Empresa Sintética A S.A.S."
    assert c["correo_remitente"].valor == "atencion@empresa-sintetica-a.example"
    kb, sid, f = _preparar(texto.replace("atencion@empresa-sintetica-a.example", "atencion@otra-empresa.example"),
                           "envios@operador-ficticio.example")
    assert "fuente:identidad_no_confirmada:remitente" in validar(kb, sid, s.model_copy(update={"datos": [
        *_datos_afectado(kb.fragmentos(sid)[0]),
        dato("nit_remitente", "860.069.804-2", kb.fragmentos(sid)[0].id, "NIT 860.069.804-2")]})).observaciones


ASEGURADORA = """
empresas:
  - {nit: "860002400", razon_social: Aseguradora Ficticia Riesgos Laborales S.A.,
     correo: servicio@aseguradora-ficticia.example, telefono: "6015550000", departamento: "11", municipio: "11001"}
"""


def test_entidad_del_buzon_por_su_nombre_corto_si_es_la_unica_del_dominio(tmp_path):
    texto = "Aseguradora Ficticia remite los soportes del caso. " + CARTA_PROPIA
    kb, sid, f = _preparar(texto, "servicio@aseguradora-ficticia.example", "Servicio al cliente")
    s = sugerencia(f.id, cita=CITA, datos=_datos_afectado(f))
    c = campos(validar(kb, sid, s, fuente=_fuente(tmp_path, ASEGURADORA)))
    assert c["documento_remitente"].valor == "860002400"
    assert c["nombre_remitente"].valor == "Aseguradora Ficticia Riesgos Laborales S.A."
    dos = ASEGURADORA + """  - {nit: "860002401", razon_social: Aseguradora Ficticia de Vida S.A.,
     correo: vida@aseguradora-ficticia.example, telefono: "6015550001", departamento: "11", municipio: "11001"}
"""
    kb, sid, f = _preparar(texto, "servicio@aseguradora-ficticia.example", "Servicio al cliente")
    c = campos(validar(kb, sid, sugerencia(f.id, cita=CITA, datos=_datos_afectado(f)), fuente=_fuente(tmp_path, dos)))
    assert c["documento_remitente"].valor is None


def test_cita_que_une_dos_fragmentos_se_corrige_al_valor_literal():
    kb = KBMemoria()
    sid = registrar(kb, [CARTA_PROPIA + " ENTIDAD FICTICIA DE TRANSPORTE", "N.I.T. 899999055 Versión 01"])
    f = next(x for x in kb.fragmentos(sid) if "ENTIDAD" in x.texto)
    s = sugerencia(f.id, cita=CITA, datos=[*_datos_afectado(f), dato(
        "nombre_remitente", "ENTIDAD FICTICIA DE TRANSPORTE", f.id, "ENTIDAD FICTICIA DE TRANSPORTE N.I.T. 899999055")])
    r = validar(kb, sid, s)
    assert "ia:cita_inexistente:nombre_remitente" not in r.observaciones
    assert campos(r)["nombre_remitente"].evidencia.cita == "ENTIDAD FICTICIA DE TRANSPORTE"


def test_tipo_de_documento_no_escrito_se_infiere_en_revision():
    texto = "Envío los documentos de la señora Laura Sintética Uno, número 1012345678, siniestro 501234563. " + CITA
    kb, sid, f = _preparar(texto, "laura.uno@correo.example", "Laura Uno")
    s = sugerencia(f.id, cita=CITA, datos=[dato("documento_afectado", "1012345678", f.id, "número 1012345678"),
                                           dato("nombre_afectado", "Laura Sintética Uno", f.id, "señora Laura Sintética Uno")])
    r = validar(kb, sid, s, fuente=None)
    c = campos(r)
    assert c["tipo_documento_afectado"].valor == "CC"
    assert "tipo_documento_inferido" in c["tipo_documento_afectado"].advertencias
    assert any(o.startswith("revision:tipo_documento_afectado:tipo_documento_inferido") for o in r.observaciones)


def test_tipo_de_documento_escrito_no_se_reemplaza_por_inferencia():
    kb, sid, f = _preparar(CARTA_PROPIA, "laura.uno@correo.example", "Laura Uno")
    c = campos(validar(kb, sid, sugerencia(f.id, cita=CITA, datos=_datos_afectado(f))))
    assert "tipo_documento_inferido" not in c["tipo_documento_afectado"].advertencias


def test_nit_de_junta_no_es_del_remitente_si_la_ia_nombra_a_otro(tmp_path):
    fuente = _fuente(tmp_path, """
empresas:
  - {nit: "805012111", razon_social: Junta Regional de Calificación de Invalidez del Valle del Cauca,
     correo: notificaciones@junta-ficticia.example, telefono: "6025550000", departamento: "76", municipio: "76001"}
""")
    junta = "Junta Regional de Calificación de Invalidez del Valle del Cauca"
    texto = (f"Remitimos el expediente a la {junta}, NIT 805.012.111-0. Atentamente, Fondo Ficticio de Pensiones "
             "S.A. " + CARTA_PROPIA)

    def correr(nombre):
        kb, sid, f = _preparar(texto, "avisos@operador-ficticio.example", "Avisos")
        datos = [*_datos_afectado(f), dato("nit_junta", "805.012.111-0", f.id, "NIT 805.012.111-0")]
        if nombre:
            datos.append(dato("nombre_remitente", nombre, f.id, nombre))
        r = validar(kb, sid, sugerencia(f.id, cita=CITA, datos=datos), fuente=fuente)
        return r, campos(r)

    r, c = correr("Fondo Ficticio de Pensiones S.A.")
    assert c["documento_remitente"].valor is None
    assert c["nombre_remitente"].valor == "Fondo Ficticio de Pensiones S.A."
    assert "nit_junta_no_es_del_remitente" in r.observaciones
    r, c = correr(junta)
    assert c["documento_remitente"].valor == "805012111"
    assert "nit_junta_no_es_del_remitente" not in r.observaciones
    r, c = correr(None)
    assert c["documento_remitente"].valor is None and c["nombre_remitente"].valor != junta
    assert "nit_junta_no_es_del_remitente" in r.observaciones
    c = correr("Fondo Ficticio de Pensiones S.A.")[1]
    assert c["tipo_documento_remitente"].valor == "NIT" and c["tipo_remitente"].valor == "tercero"
    assert "tipo_documento_inferido" in c["tipo_documento_remitente"].advertencias
    assert "remitente_sin_documento" in c["tipo_remitente"].advertencias


def test_persona_sin_documento_no_infiere_nit():
    kb, sid, f = _preparar(CARTA_PROPIA + " Atentamente, Marta Ficticia Dos.", "marta@empresa-ficticia.example")
    s = sugerencia(f.id, cita=CITA, datos=[*_datos_afectado(f), dato(
        "nombre_remitente", "Marta Ficticia Dos", f.id, "Atentamente, Marta Ficticia Dos")])
    c = campos(validar(kb, sid, s))
    assert c["documento_remitente"].valor is None and c["tipo_documento_remitente"].valor is None


def test_la_aseguradora_destinataria_no_es_el_remitente():
    texto = "Señores POSITIVA COMPAÑÍA DE SEGUROS S.A. " + CARTA_PROPIA
    kb, sid, f = _preparar(texto, "avisos@operador-ficticio.example", "Avisos")
    s = sugerencia(f.id, cita=CITA, datos=[*_datos_afectado(f), dato(
        "nombre_remitente", "POSITIVA COMPAÑÍA DE SEGUROS S.A.", f.id, "POSITIVA COMPAÑÍA DE SEGUROS S.A.")])
    r = validar(kb, sid, s)
    assert campos(r)["nombre_remitente"].valor is None
    assert "ia:formato_invalido:nombre_remitente" in r.observaciones


def test_buzon_de_entidad_sin_otro_nombre_no_infiere_que_escribe_la_entidad():
    encabezado = "De: FONDO FICTICIO DE PENSIONES <avisos@operador-ficticio.example>"
    kb, sid, f = _preparar(encabezado + "\n" + CARTA_PROPIA, "avisos@operador-ficticio.example")
    s = sugerencia(f.id, cita=CITA, datos=[*_datos_afectado(f), dato(
        "nombre_remitente", "FONDO FICTICIO DE PENSIONES", f.id, encabezado)])
    c = campos(validar(kb, sid, s))
    assert c["nombre_remitente"].valor is None
    assert c["tipo_documento_remitente"].valor is None and c["tipo_remitente"].valor is None


def test_junta_mencionada_como_destino_sin_nombre_de_remitente_no_es_el_remitente(tmp_path):
    fuente = _fuente(tmp_path, """
empresas:
  - {nit: "805012111", razon_social: Junta Regional de Calificación de Invalidez del Valle del Cauca,
     correo: notificaciones@junta-ficticia.example, telefono: "6025550000", departamento: "76", municipio: "76001"}
""")
    texto = ("Solicito remitir mi expediente a la Junta Regional de Calificación de Invalidez del Valle del Cauca, "
             "NIT 805.012.111-0, para la calificación. " + CARTA_PROPIA)

    def correr(canal, nombre):
        kb, sid, f = _preparar(texto, canal, nombre)
        s = sugerencia(f.id, cita=CITA, datos=[*_datos_afectado(f),
                                               dato("nit_junta", "805.012.111-0", f.id, "NIT 805.012.111-0")])
        r = validar(kb, sid, s, fuente=fuente)
        return r, campos(r)

    r, c = correr("persona.ficticia@correo-ficticio.example", "Persona Ficticia")
    assert c["documento_remitente"].valor is None and c["tipo_documento_remitente"].valor != "NIT"
    assert "nit_junta_no_es_del_remitente" in r.observaciones
    for canal, nombre in (("notificaciones@junta-ficticia.example", "Notificaciones"),
                          ("avisos@operador-ficticio.example", "Junta Regional del Valle")):
        r, c = correr(canal, nombre)
        assert c["documento_remitente"].valor == "805012111", canal
        assert "nit_junta_no_es_del_remitente" not in r.observaciones


def test_correo_del_cuerpo_con_parte_del_nombre_puede_ser_de_un_homonimo_y_va_a_revision():
    texto = ("Yo, Laura Sintética Uno, identificada con CC 1012345678, solicito copia del dictamen. Recibo respuesta en "
             "{correo}. " + CITA)

    def correr(correo):
        kb, sid, f = _preparar(texto.format(correo=correo), "sst.alcaldia.ficticia@gmail.com", "Alcaldía de Ficticia")
        s = sugerencia(f.id, cita=CITA, datos=[*_datos_afectado(f),
                                               dato("documento_remitente", "1012345678", f.id, "CC 1012345678"),
                                               dato("nombre_remitente", "Laura Sintética Uno", f.id,
                                                    "Yo, Laura Sintética Uno")])
        return campos(validar(kb, sid, s))["correo_remitente"]

    correo = correr("laura.sintetica.perez@correo-personal.example")
    assert correo.valor == "laura.sintetica.perez@correo-personal.example"
    assert "correo_con_parte_del_nombre" in correo.advertencias
    correo = correr("laura.sintetica.uno@correo-personal.example")
    assert correo.valor == "laura.sintetica.uno@correo-personal.example" and not correo.advertencias


@pytest.mark.parametrize("buzon,nombre_visible", [
    ("lasintep@correo-ficticio.example", "Buzón"), ("lsinteticau@correo-ficticio.example", ""),
    ("l.sintetica@correo-ficticio.example", "Buzón"), ("buzon2024@correo-ficticio.example", "Laura Sintética Uno")])
def test_el_buzon_de_la_persona_con_el_nombre_abreviado_no_es_de_un_tercero(buzon, nombre_visible):
    texto = ("Yo, Laura Sintética Uno, identificada con CC 1012345678, solicito copia del dictamen. Recibo respuesta en "
             "laura.sintetica.otra@correo-personal.example. " + CITA)
    nombre = "Laura Andrea Sintética Prueba" if buzon.startswith("lasintep") else "Laura Sintética Uno"
    texto = texto.replace("Laura Sintética Uno", nombre)
    kb, sid, f = _preparar(texto, buzon, nombre_visible)
    s = sugerencia(f.id, cita=CITA, datos=[*_datos_afectado(f),
                                           dato("documento_remitente", "1012345678", f.id, "CC 1012345678"),
                                           dato("nombre_remitente", nombre, f.id, f"Yo, {nombre}")])
    r = validar(kb, sid, s)
    assert campos(r)["correo_remitente"].valor == buzon
    assert "correo_del_canal_es_de_un_tercero" not in r.observaciones


@pytest.mark.parametrize("correo,esperado", [
    ("lasintep", True), ("laurasintetica", True), ("l.sintetica", True), ("sinteticaprueba", True),
    ("lara", False), ("lu", False), ("lr", False), ("sst.alcaldia", False), ("laura", False)])
def test_correo_abreviado(correo, esperado):
    from radicacion.p2_analisis.capas import _correo_abreviado
    assert _correo_abreviado(f"{correo}@x.example", ["laura", "andrea", "sintetica", "prueba"]) is esperado


@pytest.mark.parametrize("a, b, esperado", [
    ("radicacion@entidad.com", "radicacion@entidad.co", True),
    ("a@entidad.gov.co", "b@entidad.com", True),
    ("a@entidad.example", "b@otra-entidad.example", False),
    ("a@entidad.example", "b@entidad-sa.example", False),
    ("a@gmail.com", "b@gmail.co", False),
])
def test_misma_raiz_de_dominio(a, b, esperado):
    from radicacion.campos.contacto import misma_raiz
    assert misma_raiz(a, b) is esperado


def test_membrete_con_otra_direccion_y_otro_telefono_quedan_como_opciones_sin_bajar_el_registro():
    texto = ("Empresa remitente Empresa Sintética A S.A.S., NIT 860.069.804-2. Dirección: Carrera 15 # 90-10. "
             "Teléfono 6015559999. Afectada Laura Sintética Uno, cédula 1012345678, siniestro 501234563. " + CITA)
    kb, sid, f = _preparar(texto, "notificaciones@empresa-sintetica-a.example")
    s = sugerencia(f.id, cita=CITA)
    s = s.model_copy(update={"datos": [*s.datos, dato("direccion_remitente", "Carrera 15 # 90-10", f.id, "Carrera 15 # 90-10"),
                                       dato("telefono_remitente", "6015559999", f.id, "Teléfono 6015559999")]})
    r = validar(kb, sid, s)
    c = campos(r)
    assert (c["direccion_remitente"].valor, c["direccion_remitente"].fuente) == ("Carrera 7 # 71-21 Piso 5", "institucional")
    assert c["direccion_remitente"].opciones == ["Carrera 7 # 71-21 Piso 5", "Carrera 15 # 90-10"]
    assert c["telefono_remitente"].opciones == ["6015550201", "6015559999"]
    assert "fuente:contacto_distinto:direccion_remitente" in r.observaciones
    assert c["direccion_remitente"].confianza == 0.7 and not c["direccion_remitente"].advertencias


def test_direccion_registrada_escrita_de_otra_forma_no_es_distinta_y_lleva_la_cita_del_documento():
    texto = ("Empresa remitente Empresa Sintética A S.A.S., NIT 860.069.804-2. Carrera 7 No. 71 - 21, piso 5. "
             "Afectada Laura Sintética Uno, cédula 1012345678, siniestro 501234563. " + CITA)
    kb, sid, f = _preparar(texto, "notificaciones@empresa-sintetica-a.example")
    s = sugerencia(f.id, cita=CITA)
    s = s.model_copy(update={"datos": [*s.datos, dato("direccion_remitente", "Carrera 7 No. 71 - 21, piso 5", f.id,
                                                          "Carrera 7 No. 71 - 21, piso 5")]})
    r = validar(kb, sid, s)
    assert "fuente:contacto_distinto:direccion_remitente" not in r.observaciones
    assert campos(r)["direccion_remitente"].evidencia.fragmento_id == f.id


@pytest.mark.parametrize("campo, cita, valor, otro", [
    ("correo_afectado", "Correo: laura.sint@correo.example; laura.trabajo@correo.example",
     "laura.sint@correo.example", "laura.trabajo@correo.example"),
    ("telefono_afectado", "Celular 3005550909 - 3105550808", "3005550909", "3105550808"),
])
def test_dos_contactos_en_la_misma_cita_el_otro_queda_como_opcion(campo, cita, valor, otro):
    texto = f"Afectada Laura Sintética Uno, cédula 1012345678, siniestro 501234563. {cita}. " + CITA
    kb, sid, f = _preparar(texto, "laura.sint@correo.example")
    c = campos(validar(kb, sid, sugerencia(f.id, cita=CITA, datos=[*_datos_afectado(f), dato(campo, valor, f.id, cita)]),
                       fuente=None))[campo]
    assert c.valor == valor and otro in c.opciones


def test_correo_con_el_nombre_del_apoderado_no_se_toma_como_del_afectado_en_firme():
    texto = ("Carlos Ficticio Pérez, apoderado de la señora Laura Sintética Uno, CC 1012345678, siniestro 501234563. "
             "Notificaciones: carlos.ficticio@abogados.example. " + CITA)
    kb, sid, f = _preparar(texto, "carlos.ficticio@abogados.example")
    datos = [*_datos_afectado(f), dato("nombre_remitente", "Carlos Ficticio Pérez", f.id, "Carlos Ficticio Pérez"),
             dato("correo_afectado", "carlos.ficticio@abogados.example", f.id, "carlos.ficticio@abogados.example")]
    c = campos(validar(kb, sid, sugerencia(f.id, cita=CITA, datos=datos), fuente=None))["correo_afectado"]
    assert "correo_de_otra_persona" in c.advertencias and c.confianza <= 0.6


@pytest.mark.parametrize("cita, regla", [
    ("CC 1012345678", "tipo_escrito_con_el_numero"),
    ("identificada con el número 1012345678", "tipo_dado_con_el_numero"),
])
def test_escrito_junto_al_numero_solo_si_la_sigla_esta_en_la_cita(cita, regla):
    texto = f"Afectada Laura Sintética Uno, {cita}, siniestro 501234563. " + CITA
    kb, sid, f = _preparar(texto, "buzon@correo.example")
    datos = [dato("documento_afectado", "CC 1012345678", f.id, cita),
             dato("nombre_afectado", "Laura Sintética Uno", f.id, "Laura Sintética Uno")]
    c = campos(validar(kb, sid, sugerencia(f.id, cita=CITA, datos=datos)))
    assert c["tipo_documento_afectado"].regla == regla


def test_junta_nombrada_solo_en_el_encabezado_se_identifica_sin_radicar_ese_nombre(tmp_path):
    fuente = _fuente(tmp_path, """
empresas:
  - {nit: "805012111", razon_social: Junta Regional de Calificación de Invalidez del Valle del Cauca,
     correo: notificaciones@junta-ficticia.example, telefono: "6025550000", departamento: "76", municipio: "76001"}
""")
    encabezado = "De: Junta de Calificación de Invalidez del Valle del Cauca <correo@junta-ficticia.example>"
    kb, sid, f = _preparar(encabezado + "\n" + CARTA_PROPIA, "correo@junta-ficticia.example")
    s = sugerencia(f.id, cita=CITA, datos=[*_datos_afectado(f), dato(
        "nombre_remitente", "Junta de Calificación de Invalidez del Valle del Cauca", f.id, encabezado)])
    c = campos(validar(kb, sid, s, fuente=fuente))
    assert c["documento_remitente"].valor == "805012111" and c["municipio_remitente"].valor == "76001"
    assert c["nombre_remitente"].valor == "Junta Regional de Calificación de Invalidez del Valle del Cauca"


def test_nit_de_junta_desde_un_buzon_que_la_junta_ya_uso_es_del_remitente(tmp_path):
    fuente = _fuente(tmp_path, """
empresas:
  - {nit: "805012111", razon_social: Junta Regional de Calificación de Invalidez del Valle del Cauca,
     correo: notificaciones@junta-ficticia.example, correos_registrados: [secretaria@otra-junta-ficticia.example],
     telefono: "6025550000", departamento: "76", municipio: "76001"}
""")
    encabezado = "De: Operador Ficticio S.A.S. <secretaria@otra-junta-ficticia.example>"
    texto = encabezado + "\nSecretaría. NIT 805.012.111-0. " + CARTA_PROPIA
    kb, sid, f = _preparar(texto, "secretaria@otra-junta-ficticia.example", "Operador Ficticio S.A.S.")
    s = sugerencia(f.id, cita=CITA, datos=[*_datos_afectado(f),
                                           dato("nit_junta", "805.012.111-0", f.id, "NIT 805.012.111-0"),
                                           dato("nombre_remitente", "Operador Ficticio S.A.S.", f.id, encabezado)])
    r = validar(kb, sid, s, fuente=fuente)
    c = campos(r)
    assert "nit_junta_no_es_del_remitente" not in r.observaciones
    assert not any(o.startswith(("discrepancia_nit", "fuente:identidad_no_confirmada")) for o in r.observaciones)
    assert c["documento_remitente"].valor == "805012111" and c["municipio_remitente"].fuente == "institucional"


def test_nit_con_el_dv_pegado_y_sin_tipo_se_consulta_como_nit():
    texto = "Empresa Sintética A, identificación 8600698042. " + CARTA_PROPIA
    kb, sid, f = _preparar(texto, "radicacion@empresa-sintetica-a.example")
    s = sugerencia(f.id, cita=CITA, datos=[*_datos_afectado(f), dato(
        "documento_remitente", "8600698042", f.id, "identificación 8600698042")])
    c = campos(validar(kb, sid, s))
    assert c["tipo_documento_remitente"].valor == "NIT" and c["telefono_remitente"].fuente == "institucional"


def test_el_nombre_de_quien_envia_leido_en_un_solo_documento_y_sin_su_numero_queda_por_confirmar():
    texto = ("Envía Marta Sintética Ocho, coordinadora. Afectada señora Laura Sintética Uno, CC 1012345678, "
             "siniestro 501234563. " + CITA)
    kb, sid, f = _preparar(texto, "buzon@empresa-sintetica-z.example")
    datos = [*_datos_afectado(f), dato("nombre_remitente", "Marta Sintética Ocho", f.id, "Envía Marta Sintética Ocho")]
    r = validar(kb, sid, sugerencia(f.id, cita=CITA, datos=datos))
    nombre = campos(r)["nombre_remitente"]
    assert nombre.valor and "nombre_sin_su_documento" in nombre.advertencias and nombre.confianza <= 0.6
    assert "revision:nombre_remitente:nombre_sin_su_documento" in r.frenos


def test_el_nombre_de_quien_envia_con_su_documento_escrito_no_se_marca():
    texto = ("Envía Marta Sintética Ocho, CC 1019876543. Afectada señora Laura Sintética Uno, CC 1012345678, "
             "siniestro 501234563. " + CITA)
    kb, sid, f = _preparar(texto, "buzon@empresa-sintetica-z.example")
    datos = [*_datos_afectado(f), dato("nombre_remitente", "Marta Sintética Ocho", f.id, "Envía Marta Sintética Ocho"),
             dato("documento_remitente", "1019876543", f.id, "CC 1019876543")]
    nombre = campos(validar(kb, sid, sugerencia(f.id, cita=CITA, datos=datos)))["nombre_remitente"]
    assert "nombre_sin_su_documento" not in nombre.advertencias
