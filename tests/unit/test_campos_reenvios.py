"""Correos reenviados: encabezados pegados en el cuerpo y remitente original (datos inventados)."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from radicacion.campos.reenvios import BUZON_INTERNO, IA_PQRD, encabezados, fecha_de_encabezado, remitente_original, traslado

REENVIO_INTERNO = """Cordial saludo

Remito comunicado para el trámite correspondiente.

Cordialmente,
Grupo de Atención al Ciudadano

________________________________________
De: SG-SST Alcaldía Ficticia <sst.alcaldia.ficticia@ficticio.example>
Enviado: domingo, 20 de septiembre de 2026 16:39
Para: Servicio Al cliente <servicioalcliente@positiva.gov.co>
Cc: Indemnizaciones <indemnizaciones@positiva.gov.co>
Asunto: Solicitud de adición de diagnóstico – PERSONA FICTICIA UNO

Señores ARL ..."""


def test_remitente_original_de_un_reenvio_desde_un_buzon_interno():
    original = remitente_original(REENVIO_INTERNO, "servicioalcliente@positiva.gov.co")
    assert original is not None
    assert original.correo == "sst.alcaldia.ficticia@ficticio.example"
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
    assert cadena == [{"De": "SG-SST Alcaldía Ficticia <sst.alcaldia.ficticia@ficticio.example>",
                       "Fecha": "domingo, 20 de septiembre de 2026 16:39",
                       "Para": "Servicio Al cliente <servicioalcliente@positiva.gov.co>",
                       "CC": "Indemnizaciones <indemnizaciones@positiva.gov.co>",
                       "Asunto": "Solicitud de adición de diagnóstico – PERSONA FICTICIA UNO"}]


_BOGOTA = ZoneInfo("America/Bogota")
_DE_LA_IA = """REENVIO ELECTRONICO AUTOMATICO CON IA
Comunicacion derivada automaticamente al area de Medicina Laboral.

From: Junta Ficticia <junta@ficticio.example>
Sent: Thursday, 03 December 2026 20:05:00
To: Servicio al cliente <servicioalcliente@positiva.gov.co>
Subject: Notificación dictamen caso 2026-77

Remitimos el dictamen."""


def test_traslado_de_la_ia_lleva_remitente_asunto_y_hora_del_original_que_cita_en_utc():
    t = traslado("servicioalcliente@positiva.gov.co", "FW: Notificación dictamen caso 2026-77", _DE_LA_IA)
    assert (t.origen, t.remitente, t.asunto) == (IA_PQRD, "junta@ficticio.example", "Notificación dictamen caso 2026-77")
    assert t.fecha == datetime(2026, 12, 3, 15, 5, tzinfo=_BOGOTA)
    otra = _DE_LA_IA.replace("REENVIO ELECTRONICO AUTOMATICO CON IA\nComunicacion derivada automaticamente",
                             "CORREO ELECTRONICO AUTOMATICO CON IA\nComunicación trasladada")
    assert traslado("servicioalcliente@positiva.gov.co", "Notificación", otra).origen == IA_PQRD


def test_reenvio_manual_de_otro_buzon_y_lo_que_no_es_traslado():
    t = traslado("servicioalcliente@positiva.gov.co", "RV: Solicitud de adición de diagnóstico", REENVIO_INTERNO)
    assert (t.origen, t.remitente) == (BUZON_INTERNO, "sst.alcaldia.ficticia@ficticio.example")
    assert t.fecha == datetime(2026, 9, 20, 16, 39, tzinfo=_BOGOTA)
    assert traslado("junta@ficticio.example", "FW: algo", _DE_LA_IA) is None
    assert traslado("servicioalcliente@positiva.gov.co", "Respuesta a su solicitud", REENVIO_INTERNO) is None
    assert traslado("servicioalcliente@positiva.gov.co", "RV: sin cita", "Remito para su gestión.") is None


@pytest.mark.parametrize("valor, esperado", [
    ("Thu, 03 Dec 2026 15:05:00 -0500", datetime(2026, 12, 3, 15, 5, tzinfo=_BOGOTA)),
    ("Thursday, December 3, 2026 3:05 PM", datetime(2026, 12, 3, 15, 5, tzinfo=_BOGOTA)),
    ("jueves, 3 de diciembre de 2026 3:05 p. m.", datetime(2026, 12, 3, 15, 5, tzinfo=_BOGOTA)),
    ("jueves, 3 de diciembre de 2026 12:10 a. m.", datetime(2026, 12, 3, 0, 10, tzinfo=_BOGOTA)),
    ("03/12/2026 15:05", datetime(2026, 12, 3, 15, 5, tzinfo=_BOGOTA)),
    ("12/18/2026 2:59 PM", datetime(2026, 12, 18, 14, 59, tzinfo=_BOGOTA)),
    ("05/12/2026 2:59 PM", datetime(2026, 5, 12, 14, 59, tzinfo=_BOGOTA)),
    ("05/12/2026 2:59 p. m.", datetime(2026, 12, 5, 14, 59, tzinfo=_BOGOTA)),
    ("2026-12-03 15:05", datetime(2026, 12, 3, 15, 5, tzinfo=_BOGOTA)),
    ("", None), ("mañana en la tarde", None), ("3 de diciembre de 2026", None),
])
def test_fecha_de_encabezado(valor, esperado):
    assert fecha_de_encabezado(valor) == esperado
