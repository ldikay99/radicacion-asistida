"""P1 · Registro de entrada y deduplicación."""
from __future__ import annotations

import hashlib

from radicacion.adaptadores.almacen_local import AlmacenDocumentosLocal
from radicacion.dominio.modelos import Anexo, Canal, Solicitud
from radicacion.p1_recepcion.registro import (
    IndiceDeduplicacion,
    _normalizar_para_clave,
    clave_deduplicacion,
    contenidos_por_id,
    crear_solicitud,
    normalizar_asunto,
    normalizar_solicitud,
    registrar,
)

PDF_MINIMO = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"


def _solicitud(asunto: str = "Solicitud de calificación", cuerpo: str = "Texto del caso", anexos=()):
    return crear_solicitud(Canal.CORREO, remitente="Persona.Ejemplo@correo-ejemplo.co", asunto=asunto,
                           cuerpo=cuerpo, anexos=anexos)


def test_normalizar_asunto_quita_prefijos_de_respuesta_y_reenvio():
    assert normalizar_asunto("RE: RV: FW:  Solicitud   de Calificación ") == "solicitud de calificación"
    assert normalizar_asunto("Fwd: re: Asunto") == "asunto"
    assert normalizar_asunto("RES: Asunto") == "asunto"
    assert normalizar_asunto(None) == ""


def test_normalizar_solicitud_limpia_texto_y_campos():
    s = Solicitud(canal=Canal.FORMULARIO_WEB, remitente="  USUARIO@Ejemplo.CO ", asunto="  Hola\r\n",
                  cuerpo="Línea 1\r\nLínea 2  ", campos={" nombre ": " Ana ", "  ": "x"})
    n = normalizar_solicitud(s)
    assert n.remitente == "usuario@ejemplo.co"
    assert n.asunto == "Hola"
    assert n.cuerpo == "Línea 1\nLínea 2"
    assert n.campos == {"nombre": "Ana"}
    assert n.id == s.id


def test_crear_solicitud_indexa_contenidos_por_id_y_canal_desconocido_es_otro():
    s, contenidos = crear_solicitud("fax", anexos=[("a.pdf", PDF_MINIMO, "application/pdf")])
    assert s.canal == Canal.OTRO
    assert list(contenidos) == [s.anexos[0].id]


def test_clave_dedupe_ignora_prefijos_mayusculas_espacios_e_ids():
    s1, c1 = _solicitud("Solicitud de calificación", "Texto  del caso", [("a.pdf", PDF_MINIMO, None)])
    s2, c2 = _solicitud("RV: SOLICITUD DE CALIFICACIÓN", "texto del\ncaso", [("otro_nombre.pdf", PDF_MINIMO, None)])
    assert s1.id != s2.id and s1.anexos[0].id != s2.anexos[0].id
    assert clave_deduplicacion(s1, c1) == clave_deduplicacion(s2, c2)


def test_clave_dedupe_no_depende_del_orden_de_anexos():
    s1, c1 = _solicitud(anexos=[("a.txt", b"uno", None), ("b.txt", b"dos", None)])
    s2, c2 = _solicitud(anexos=[("b.txt", b"dos", None), ("a.txt", b"uno", None)])
    assert clave_deduplicacion(s1, c1) == clave_deduplicacion(s2, c2)


def test_clave_dedupe_cambia_con_contenido_canal_o_remitente():
    base, cb = _solicitud(anexos=[("a.txt", b"uno", None)])
    otro_anexo, co = _solicitud(anexos=[("a.txt", b"uno modificado", None)])
    otro_cuerpo, cc = _solicitud(cuerpo="Otro texto", anexos=[("a.txt", b"uno", None)])
    otro_canal = base.model_copy(update={"canal": Canal.FORMULARIO_WEB})
    otro_remitente = base.model_copy(update={"remitente": "otra@correo-ejemplo.co"})
    clave = clave_deduplicacion(base, cb)
    assert clave != clave_deduplicacion(otro_anexo, co)
    assert clave != clave_deduplicacion(otro_cuerpo, cc)
    assert clave != clave_deduplicacion(otro_canal, cb)
    assert clave != clave_deduplicacion(otro_remitente, cb)


def test_formularios_web_con_campos_distintos_no_son_duplicados():
    """Misma persona y mismo asunto, pero otro afectado u otro siniestro: dos solicitudes distintas."""
    base = Solicitud(canal=Canal.FORMULARIO_WEB, remitente="usuario@correo-ejemplo.co", asunto="Solicitud de calificación",
                     campos={"documento_afectado": "1000000001", "numero_siniestro": "600000001"})
    otro = base.model_copy(update={"campos": {**base.campos, "documento_afectado": "1000000002"}})
    mismo_desordenado = base.model_copy(update={"campos": dict(reversed(list(base.campos.items())))})
    assert clave_deduplicacion(base, {}) != clave_deduplicacion(otro, {})
    assert clave_deduplicacion(base, {}) == clave_deduplicacion(mismo_desordenado, {})


def test_la_clave_de_un_correo_sin_campos_no_cambia():
    """Los correos no traen campos: su clave sigue siendo la de siempre (los registros existentes siguen sirviendo)."""
    s, c = _solicitud()
    partes = [s.canal.value, _normalizar_para_clave(s.remitente), normalizar_asunto(s.asunto),
              _normalizar_para_clave(s.cuerpo), ""]
    assert clave_deduplicacion(s, c) == hashlib.sha256("".join(partes).encode("utf-8")).hexdigest()


def test_registrar_guarda_originales_con_sha_tamano_y_tipo_real(tmp_path):
    almacen = AlmacenDocumentosLocal(tmp_path)
    s, contenidos = _solicitud(anexos=[("informe.pdf", PDF_MINIMO, "application/octet-stream"),
                                       ("nota.txt", "texto plano".encode(), "text/plain")])
    registrada, por_id = registrar(s, contenidos, almacen)
    pdf, txt = registrada.anexos
    assert pdf.sha256 == hashlib.sha256(PDF_MINIMO).hexdigest()
    assert pdf.tamano_bytes == len(PDF_MINIMO)
    assert pdf.tipo_mime_real == "application/pdf"
    assert pdf.tipo_mime_declarado == "application/octet-stream"
    assert txt.tipo_mime_real == "text/plain"
    assert almacen.leer(pdf.ruta_almacen) == PDF_MINIMO
    assert por_id == contenidos


def test_contenidos_por_nombre_tambien_se_aceptan():
    s = Solicitud(canal=Canal.CORREO, anexos=[Anexo(nombre="a.txt")])
    assert contenidos_por_id(s, {"a.txt": b"x"}) == {s.anexos[0].id: b"x"}


def test_indice_marca_duplicado_y_devuelve_original():
    indice = IndiceDeduplicacion()
    assert indice.registrar("k", "sol_1") is None
    assert indice.registrar("k", "sol_2") == "sol_1"
    assert indice.registrar("k", "sol_1") is None
    assert indice.registrar("otra", "sol_3") is None


def test_campos_volatiles_del_formulario_no_cambian_la_clave():
    """."""
    from radicacion.dominio.modelos import Canal, Solicitud
    from radicacion.p1_recepcion.registro import clave_deduplicacion
    base = {"numero_documento": "1012345678", "nombres": "Laura Sintética Uno"}
    a = Solicitud(canal=Canal.FORMULARIO_WEB, asunto="Solicitud", campos={**base, "ID de envío": "1",
                                                                         "Fecha de envío": "2026-12-01 10:00",
                                                                         "g-recaptcha-response": "xyz"})
    b = Solicitud(canal=Canal.FORMULARIO_WEB, asunto="Solicitud", campos={**base, "ID de envío": "2",
                                                                         "Fecha de envío": "2026-12-01 10:05",
                                                                         "g-recaptcha-response": "abc"})
    assert clave_deduplicacion(a, {}) == clave_deduplicacion(b, {})
    assert clave_deduplicacion(a, {}, volatiles=()) != clave_deduplicacion(b, {}, volatiles=())
