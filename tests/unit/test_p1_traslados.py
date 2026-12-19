from __future__ import annotations

import threading
import time
from datetime import UTC, datetime, timedelta

import pytest

from radicacion.app import job_p2
from radicacion.app.contenedor import construir_p1, construir_p2
from radicacion.config import Config
from radicacion.dominio.modelos import Canal, Caso, EstadoSolicitud, ResultadoRadicacion
from radicacion.p1_recepcion.registro import CAPA_TRASLADO, crear_solicitud
from radicacion.puertos import MensajeEntrada, TipoIngreso

JUNTA = "junta.ficticia@ejemplo.co"
ASUNTO = "Notificación dictamen caso 2026-77"
LLEGADA = datetime(2026, 12, 18, 14, 59, 20, tzinfo=UTC)
DICTAMEN = ("dictamen.pdf", b"%PDF-1.4 dictamen ficticio 2026-77", "application/pdf")
SOPORTE = ("soporte.txt", b"Soporte ficticio del caso 2026-77", "text/plain")
CUERPO = "Señores Positiva:\nRemitimos el dictamen del caso 2026-77 para su conocimiento."


def _reenvio(aviso: str = "REENVIO ELECTRONICO AUTOMATICO CON IA\nComunicacion derivada automaticamente al area de "
                          "Medicina Laboral.", enviado: str = "Friday, 18 December 2026 14:59:00") -> str:
    return (f"{aviso}\n\n________________________________\n"
            f"From: Junta Ficticia <{JUNTA}>\nSent: {enviado}\n"
            "To: Servicio Al cliente <servicioalcliente@positiva.gov.co>\n"
            f"Subject: {ASUNTO}\n\n{CUERPO}")


def _directo(id_externo: str, llegada: datetime = LLEGADA, anexos=(DICTAMEN,), asunto: str = ASUNTO,
             enviado: datetime | None = None):
    return crear_solicitud(Canal.CORREO, remitente=JUNTA, asunto=asunto, cuerpo=CUERPO, anexos=list(anexos),
                           id_externo=id_externo, recibido_en=llegada, enviado_en=enviado)


def _trasladado(id_externo: str, llegada: datetime = LLEGADA + timedelta(minutes=4), anexos=(),
                remitente: str = "servicioalcliente@positiva.gov.co", **kw):
    return crear_solicitud(Canal.CORREO, remitente=remitente, asunto=f"FW: {ASUNTO}", cuerpo=_reenvio(**kw),
                           anexos=list(anexos), id_externo=id_externo, recibido_en=llegada)


@pytest.fixture()
def c(tmp_path):
    return construir_p1(Config(dir_datos=tmp_path / "datos", proveedor_ocr="simulado", aislar_lectura=False))


def _ingresar(c, par, hilo: str):
    solicitud, contenidos = par
    return solicitud, c.p1.ingresar(solicitud, contenidos, MensajeEntrada(solicitud.id_externo, hilo=hilo))


def test_reenvio_de_la_ia_de_pqrd_despues_del_directo_queda_asociado_y_suma_lo_que_falta(c):
    directo, primero = _ingresar(c, _directo("graph:a"), "conv-a")
    assert primero.tipo == TipoIngreso.NUEVA
    reenvio, segundo = _ingresar(c, _trasladado("graph:b", anexos=(DICTAMEN, SOPORTE)), "conv-b")
    assert (segundo.tipo, segundo.solicitud_id, segundo.asociada_a) == (TipoIngreso.DUPLICADO, reenvio.id, directo.id)
    assert c.kb.obtener_solicitud(reenvio.id).duplicado_de == directo.id
    assert [a.nombre for a in c.kb.obtener_solicitud(directo.id).anexos] == ["dictamen.pdf", "soporte.txt"]
    registro = next(e for e in c.auditoria.eventos(reenvio.id) if e.accion == "registrada")
    assert registro.detalle["capa_duplicado"] == CAPA_TRASLADO
    asociado = next(e for e in c.auditoria.eventos(reenvio.id) if e.accion == "traslado_asociado")
    assert asociado.detalle == {"asociada_a": directo.id, "reenvio": "ia_pqrd", "anexos_unidos": 1,
                                "segundos_entre_llegadas": 240}
    assert c.p1.reanudar("graph:b").tipo == TipoIngreso.DUPLICADO


def test_original_que_llega_despues_del_reenvio_se_asocia_al_primero_y_le_da_sus_anexos(c):
    reenvio, primero = _ingresar(c, _trasladado("graph:a", llegada=LLEGADA), "conv-a")
    assert primero.tipo == TipoIngreso.NUEVA
    directo, segundo = _ingresar(c, _directo("graph:b", llegada=LLEGADA + timedelta(hours=3),
                                             anexos=(DICTAMEN, SOPORTE), enviado=LLEGADA), "conv-b")
    assert (segundo.tipo, segundo.asociada_a) == (TipoIngreso.DUPLICADO, reenvio.id)
    assert [a.nombre for a in c.kb.obtener_solicitud(reenvio.id).anexos] == ["dictamen.pdf", "soporte.txt"]
    assert [a.nombre for a in c.kb.obtener_solicitud(directo.id).anexos] == ["dictamen.pdf", "soporte.txt"]


def test_sin_anexos_nuevos_no_se_agrega_nada_al_primero(c):
    directo, _ = _ingresar(c, _directo("graph:a"), "conv-a")
    _, segundo = _ingresar(c, _trasladado("graph:b", anexos=(DICTAMEN,)), "conv-b")
    assert segundo.asociada_a == directo.id
    assert [a.nombre for a in c.kb.obtener_solicitud(directo.id).anexos] == ["dictamen.pdf"]
    assert not [e for e in c.auditoria.eventos(directo.id) if e.accion == "anexos_agregados"]


def test_primero_radicado_recibe_los_anexos_y_el_segundo_lleva_su_numero(c):
    directo, _ = _ingresar(c, _directo("graph:a"), "conv-a")
    c.kb.guardar_caso(Caso(solicitud_id=directo.id, estado=EstadoSolicitud.RADICADA,
                           radicacion=ResultadoRadicacion(exitoso=True, numero_radicado="ENT20260000000077")))
    _, segundo = _ingresar(c, _trasladado("graph:b", anexos=(DICTAMEN, SOPORTE)), "conv-b")
    assert (segundo.tipo, segundo.asociada_a, segundo.numero_radicado) == \
        (TipoIngreso.COMPLEMENTO_DE_RADICADO, directo.id, "ENT20260000000077")
    agregado = next(e for e in c.auditoria.eventos(directo.id) if e.accion == "anexos_agregados")
    assert agregado.detalle["numero_radicado"] == "ENT20260000000077"


def test_traslado_a_un_radicado_con_anexo_nuevo_es_complemento_de_radicado_y_el_anexo_se_sube(c):
    directo, _ = _ingresar(c, _directo("graph:a"), "conv-a")
    c.p1.leer(directo.id)
    incluidos = [a.id for a in c.kb.obtener_solicitud(directo.id).anexos]
    c.kb.guardar_caso(Caso(solicitud_id=directo.id, estado=EstadoSolicitud.RADICADA,
                           radicacion=ResultadoRadicacion(exitoso=True, numero_radicado="ENT20260000000077",
                                                          anexos_incluidos=incluidos)))
    _, igual = _ingresar(c, _trasladado("graph:b", anexos=(DICTAMEN,)), "conv-b")
    assert (igual.tipo, igual.por_leer) == (TipoIngreso.DUPLICADO, True)
    reenvio, segundo = _ingresar(c, _trasladado("graph:c", anexos=(DICTAMEN, SOPORTE),
                                                llegada=LLEGADA + timedelta(minutes=6)), "conv-c")
    assert (segundo.tipo, segundo.solicitud_id, segundo.asociada_a, segundo.numero_radicado) == \
        (TipoIngreso.COMPLEMENTO_DE_RADICADO, reenvio.id, directo.id, "ENT20260000000077")
    assert segundo.por_leer and c.kb.obtener_solicitud(reenvio.id).duplicado_de == directo.id
    c2 = construir_p2(c.cfg)
    job_p2.ejecutar(c2)
    pendiente = next(e for e in c2.auditoria.eventos(directo.id) if e.accion == "complemento_registrado")
    assert pendiente.detalle["por_subir"] == 1


def test_original_y_reenvio_atendidos_a_la_vez_quedan_asociados(c):
    indice = c.p1.indice_duplicados
    buscar = indice.buscar_referencias

    def lento(referencias):
        encontradas = buscar(referencias)
        time.sleep(0.3)
        return encontradas

    indice.buscar_referencias = lento
    salida = {}

    def ingresar(par, hilo):
        salida[hilo] = _ingresar(c, par, hilo)[1]

    hilos = [threading.Thread(target=ingresar, args=(_directo("graph:a"), "conv-a")),
             threading.Thread(target=ingresar, args=(_trasladado("graph:b", anexos=(DICTAMEN,)), "conv-b"))]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join()
    assert sorted(i.tipo.value for i in salida.values()) == ["duplicado", "nueva"]


def test_reenvio_manual_de_otro_buzon_propio_tambien_se_asocia(c):
    directo, _ = _ingresar(c, _directo("graph:a"), "conv-a")
    _, segundo = _ingresar(c, _trasladado("graph:b", remitente="notificacionesjudiciales@positiva.gov.co",
                                          aviso="Buen día, se remite por competencia.",
                                          enviado="jueves, 18 de diciembre de 2026 9:59 a. m."), "conv-b")
    assert (segundo.tipo, segundo.asociada_a) == (TipoIngreso.DUPLICADO, directo.id)
    asociado = next(e for e in c.auditoria.eventos(segundo.solicitud_id) if e.accion == "traslado_asociado")
    assert asociado.detalle["reenvio"] == "buzon_interno"


def test_tercera_copia_se_asocia_a_la_raiz(c):
    directo, _ = _ingresar(c, _directo("graph:a"), "conv-a")
    _ingresar(c, _trasladado("graph:b"), "conv-b")
    _, tercero = _ingresar(c, _trasladado("graph:c", remitente="notificacionesjudiciales@positiva.gov.co",
                                          llegada=LLEGADA + timedelta(minutes=9)), "conv-c")
    assert (tercero.tipo, tercero.asociada_a) == (TipoIngreso.DUPLICADO, directo.id)


@pytest.mark.parametrize("caso", ["fuera_de_ventana", "otra_fecha", "otro_asunto", "sin_fecha"])
def test_no_se_asocia_sin_el_mismo_original_y_dentro_de_la_ventana(c, caso):
    llegada = LLEGADA + (timedelta(hours=169) if caso == "fuera_de_ventana" else timedelta(minutes=4))
    enviado = {"otra_fecha": "Friday, 18 December 2026 9:59:00", "sin_fecha": "pronto"}.get(
        caso, "Friday, 18 December 2026 14:59:00")
    asunto = "Notificación dictamen caso 2026-78" if caso == "otro_asunto" else ASUNTO
    _ingresar(c, _directo("graph:a", asunto=asunto), "conv-a")
    _, segundo = _ingresar(c, _trasladado("graph:b", llegada=llegada, enviado=enviado), "conv-b")
    assert (segundo.tipo, segundo.asociada_a) == (TipoIngreso.NUEVA, None)


_INGLES, _ESPANOL, _MEZCLADO = ("From", "Sent", "To", "Subject"), ("De", "Enviado", "Para", "Asunto"), \
    ("De", "Date", "Para", "Subject")


@pytest.mark.parametrize("claves, enviado, original, asociado", [
    (_INGLES, "12/18/2026 2:59 PM", datetime(2026, 12, 18, 14, 59, tzinfo=UTC), True),
    (_INGLES, "05/12/2026 2:59 PM", datetime(2026, 5, 12, 14, 59, tzinfo=UTC), True),
    (_ESPANOL, "05/12/2026 14:59", datetime(2026, 12, 5, 14, 59, tzinfo=UTC), True),
    (_ESPANOL, "05/12/2026 14:59", datetime(2026, 5, 12, 14, 59, tzinfo=UTC), False),
    (_MEZCLADO, "05/12/2026 14:59", datetime(2026, 5, 12, 14, 59, tzinfo=UTC), True),
    (_MEZCLADO, "05/12/2026 14:59", datetime(2026, 12, 5, 14, 59, tzinfo=UTC), True),
])
def test_fecha_numerica_del_reenvio_se_lee_segun_el_idioma_del_encabezado(c, claves, enviado, original, asociado):
    de, fecha, para, asunto = claves
    cuerpo = ("REENVIO ELECTRONICO AUTOMATICO CON IA\n\n"
              f"{de}: Junta Ficticia <{JUNTA}>\n{fecha}: {enviado}\n"
              f"{para}: Servicio Al cliente <servicioalcliente@positiva.gov.co>\n{asunto}: {ASUNTO}\n\n{CUERPO}")
    directo, _ = _ingresar(c, _directo("graph:a", llegada=original), "conv-a")
    reenvio = crear_solicitud(Canal.CORREO, remitente="servicioalcliente@positiva.gov.co", asunto=f"FW: {ASUNTO}",
                              cuerpo=cuerpo, anexos=[], id_externo="graph:b",
                              recibido_en=original + timedelta(minutes=4))
    _, segundo = _ingresar(c, reenvio, "conv-b")
    assert segundo.asociada_a == (directo.id if asociado else None)


@pytest.mark.parametrize("original", [datetime(2026, 5, 12, 14, 59, tzinfo=UTC), datetime(2026, 12, 5, 14, 59, tzinfo=UTC)])
def test_reenvio_con_fecha_ambigua_que_llega_primero_lo_halla_el_original_con_cualquier_lectura(c, original):
    de, fecha, para, asunto = _MEZCLADO
    cuerpo = ("REENVIO ELECTRONICO AUTOMATICO CON IA\n\n"
              f"{de}: Junta Ficticia <{JUNTA}>\n{fecha}: 05/12/2026 14:59\n"
              f"{para}: Servicio Al cliente <servicioalcliente@positiva.gov.co>\n{asunto}: {ASUNTO}\n\n{CUERPO}")
    reenvio, _ = _ingresar(c, crear_solicitud(Canal.CORREO, remitente="servicioalcliente@positiva.gov.co",
                                              asunto=f"FW: {ASUNTO}", cuerpo=cuerpo, anexos=[], id_externo="graph:a",
                                              recibido_en=original), "conv-a")
    _, segundo = _ingresar(c, _directo("graph:b", llegada=original + timedelta(minutes=4), enviado=original), "conv-b")
    assert (segundo.tipo, segundo.asociada_a) == (TipoIngreso.DUPLICADO, reenvio.id)


def test_dos_correos_directos_iguales_en_asunto_no_se_asocian_por_esta_via(c):
    _ingresar(c, _directo("graph:a"), "conv-a")
    _, segundo = _ingresar(c, _directo("graph:b", llegada=LLEGADA + timedelta(minutes=3),
                                       anexos=(SOPORTE,)), "conv-b")
    assert segundo.tipo == TipoIngreso.NUEVA


def test_mismo_remitente_asunto_y_hora_con_otros_documentos_u_otro_texto_no_se_asocian(c):
    _ingresar(c, _directo("graph:a"), "conv-a")
    otro = ("dictamen.pdf", b"%PDF-1.4 dictamen ficticio de otra persona", "application/pdf")
    _, segundo = _ingresar(c, _trasladado("graph:b", anexos=(otro,)), "conv-b")
    assert segundo.tipo == TipoIngreso.NUEVA


def test_sin_documentos_decide_el_texto(c):
    otra = crear_solicitud(Canal.CORREO, remitente=JUNTA, asunto=ASUNTO, id_externo="graph:a",
                           cuerpo="Comunicamos la fecha de la cita de valoración de otra persona.",
                           recibido_en=LLEGADA, enviado_en=LLEGADA)
    _ingresar(c, otra, "conv-a")
    _, segundo = _ingresar(c, _trasladado("graph:b"), "conv-b")
    assert segundo.tipo == TipoIngreso.NUEVA
    directo, _ = _ingresar(c, _directo("graph:c", llegada=LLEGADA + timedelta(minutes=8), anexos=(),
                                       enviado=LLEGADA), "conv-c")
    assert c.kb.obtener_solicitud(directo.id).duplicado_de == segundo.solicitud_id


def test_la_ventana_se_configura(tmp_path):
    c = construir_p1(Config(dir_datos=tmp_path / "datos", proveedor_ocr="simulado", aislar_lectura=False,
                            traslado_ventana_horas=1))
    _ingresar(c, _directo("graph:a"), "conv-a")
    _, segundo = _ingresar(c, _trasladado("graph:b", llegada=LLEGADA + timedelta(hours=2)), "conv-b")
    assert segundo.tipo == TipoIngreso.NUEVA
