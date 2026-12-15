"""Correos reenviados: encabezados pegados en el cuerpo y remitente original (datos inventados)."""
from __future__ import annotations

from radicacion.campos.reenvios import encabezados, remitente_original

REENVIO_INTERNO = """Cordial saludo

Remito comunicado para el trámite correspondiente.

Cordialmente,
Grupo de Atención al Ciudadano

________________________________________
De: SG-SST Alcaldía Ficticia <sst.alcaldia.ficticia@gmail.com>
Enviado: domingo, 20 de septiembre de 2026 16:39
Para: Servicio Al cliente <servicioalcliente@positiva.gov.co>
Cc: Indemnizaciones <indemnizaciones@positiva.gov.co>
Asunto: Solicitud de adición de diagnóstico – PERSONA FICTICIA UNO

Señores ARL ..."""


def test_remitente_original_de_un_reenvio_desde_un_buzon_interno():
    original = remitente_original(REENVIO_INTERNO, "servicioalcliente@positiva.gov.co")
    assert original is not None
    assert original.correo == "sst.alcaldia.ficticia@gmail.com"
    assert original.nombre == "SG-SST Alcaldía Ficticia"
    assert original.cita in REENVIO_INTERNO and original.cita.startswith("De:")


def test_canal_externo_no_se_reemplaza():
    assert remitente_original(REENVIO_INTERNO, "persona.ficticia@empresa-ficticia.example") is None


def test_cadena_con_varios_internos_toma_el_primer_externo():
    texto = """Comparto pruebas enviadas por el empleador.

De: Analista Ficticia <analista.ficticia@empresa-ficticia.example>
Enviado el: viernes, 16 de octubre de 2026 7:52
Para: Calificadora Interna <calificadora@positiva.gov.co>
Asunto: ADJUNTO PRUEBAS

From: Calificadora Interna <calificadora@positiva.gov.co>
Sent: Thursday, 15 October 2026 10:00
To: Analista Ficticia <analista.ficticia@empresa-ficticia.example>
Subject: Solicitud de pruebas"""
    lista = encabezados(texto)
    assert [e.correo for e in lista] == ["analista.ficticia@empresa-ficticia.example", "calificadora@positiva.gov.co"]
    assert [e.interno for e in lista] == [False, True]
    assert remitente_original(texto, "otra.interna@positiva.gov.co").correo == "analista.ficticia@empresa-ficticia.example"


def test_formatos_mailto_solo_correo_negritas_y_respuesta_web():
    texto = """**De:** Persona Ficticia [mailto:persona.ficticia@correo.example]
**Enviado:** lunes, 2 de marzo de 2026 9:15
**Para:** buzon@positiva.gov.co

De: otra.ficticia@correo.example
Fecha: 01/03/2026
Asunto: x

El mié, 30 sept 2026 a las 11:35, Servicio Interno (<servicio@positiva.gov.co>) escribió:
> texto"""
    lista = encabezados(texto)
    assert [(e.nombre, e.correo) for e in lista] == [("Persona Ficticia", "persona.ficticia@correo.example"),
                                                      (None, "otra.ficticia@correo.example"),
                                                      ("Servicio Interno", "servicio@positiva.gov.co")]


def test_una_mencion_de_correo_sin_fecha_no_es_un_encabezado():
    texto = "De: este modo le informamos que puede escribir a contacto@ficticia.example\nGracias."
    assert encabezados(texto) == []
    assert remitente_original(texto, "buzon@positiva.gov.co") is None


def test_cadena_de_mensajes_con_sus_encabezados():
    from radicacion.campos.reenvios import mensajes
    cadena = mensajes(REENVIO_INTERNO)
    assert cadena == [{"De": "SG-SST Alcaldía Ficticia <sst.alcaldia.ficticia@gmail.com>",
                       "Fecha": "domingo, 20 de septiembre de 2026 16:39",
                       "Para": "Servicio Al cliente <servicioalcliente@positiva.gov.co>",
                       "CC": "Indemnizaciones <indemnizaciones@positiva.gov.co>",
                       "Asunto": "Solicitud de adición de diagnóstico – PERSONA FICTICIA UNO"}]
