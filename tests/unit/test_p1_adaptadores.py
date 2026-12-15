"""P1 · Adaptadores locales: almacén, fuente de carpeta y OCR simulado."""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from email.message import EmailMessage

import pytest

from radicacion.adaptadores.almacen_local import AlmacenDocumentosLocal, sanear_nombre
from radicacion.adaptadores.fuente_carpeta import FuenteCarpeta
from radicacion.adaptadores.ocr_simulado import OCRSimulado
from radicacion.dominio.modelos import Anexo, Canal, Solicitud
from radicacion.p1_recepcion.registro import registrar
from radicacion.puertos import OCR, AlmacenDocumentos, Cierre, FuenteRecepcion, TipoIngreso


def test_adaptadores_cumplen_sus_puertos(tmp_path):
    assert isinstance(AlmacenDocumentosLocal(tmp_path), AlmacenDocumentos)
    assert isinstance(FuenteCarpeta(tmp_path), FuenteRecepcion)
    assert isinstance(OCRSimulado(tmp_path), OCR)


@pytest.mark.parametrize("nombre,esperado", [
    ("../../etc/passwd", "passwd"), ("..\\..\\windows\\evil.exe", "evil.exe"), ("a..b.pdf", "a_b.pdf"),
    ("CON.txt", "_CON.txt"), ("", "anexo"), ("..", "anexo"), ("factura<>:\"|?*.pdf", "factura_______.pdf"),
    ("Cédula Ana.pdf", "Cédula Ana.pdf"),
])
def test_sanear_nombre(nombre, esperado):
    assert sanear_nombre(nombre) == esperado


def test_sanear_nombre_largo_conserva_extension():
    s = sanear_nombre("x" * 300 + ".pdf")
    assert len(s) == 120 and s.endswith(".pdf")


def test_almacen_guarda_por_identificadores_y_lee(tmp_path):
    almacen = AlmacenDocumentosLocal(tmp_path)
    ruta = almacen.guardar("sol_1", "anx_0123456789abcdef", b"contenido")
    huella = hashlib.sha256(b"contenido").hexdigest()
    assert ruta == f"documentos/sol_1/{huella}_anx_0123456789abcdef"
    assert (tmp_path / ruta).is_file()
    assert almacen.leer(ruta) == b"contenido"
    assert almacen.guardar("sol_1", "anx_0123456789abcdef", b"contenido") == ruta


def test_registro_no_lleva_el_nombre_del_anexo_a_la_ruta(tmp_path):
    solicitud = Solicitud(canal=Canal.CORREO, anexos=[Anexo(nombre="Historia clínica Laura Sintética.pdf")])
    registrada, _ = registrar(solicitud, {solicitud.anexos[0].id: b"%PDF-1.4"}, AlmacenDocumentosLocal(tmp_path))
    anexo = registrada.anexos[0]
    assert anexo.ruta_almacen.endswith(f"_{anexo.id}") and "Laura" not in anexo.ruta_almacen
    assert anexo.nombre == "Historia clínica Laura Sintética.pdf"


def test_almacen_lee_rutas_escritas_con_el_nombre_del_anexo(tmp_path):
    anterior = tmp_path / "documentos" / "sol_1" / ("0" * 64 + "_informe final.pdf")
    anterior.parent.mkdir(parents=True)
    anterior.write_bytes(b"original")
    assert AlmacenDocumentosLocal(tmp_path).leer(f"documentos/sol_1/{'0' * 64}_informe final.pdf") == b"original"


@pytest.mark.parametrize("ruta", ["../fuera.txt", "documentos/../../fuera.txt", "/etc/passwd", "C:/Windows/win.ini",
                                  "."])
def test_almacen_bloquea_path_traversal(tmp_path, ruta):
    (tmp_path / "fuera.txt").write_bytes(b"secreto")
    almacen = AlmacenDocumentosLocal(tmp_path / "base")
    with pytest.raises(PermissionError):
        almacen.leer(ruta)


def test_almacen_solicitud_id_malicioso_no_escapa(tmp_path):
    almacen = AlmacenDocumentosLocal(tmp_path / "base")
    ruta = almacen.guardar("../../otra", "a.txt", b"x")
    assert (tmp_path / "base" / ruta).resolve().is_relative_to((tmp_path / "base").resolve())


def _eml() -> bytes:
    m = EmailMessage()
    m["From"] = "Remitente Ejemplo <remitente@correo-ejemplo.co>"
    m["Subject"] = "Solicitud por correo"
    m.set_content("Cuerpo del correo.")
    m.add_attachment(b"adjunto", maintype="text", subtype="plain", filename="adjunto.txt")
    return m.as_bytes()


def test_fuente_lee_json_y_eml_y_no_repite(tmp_path):
    (tmp_path / "anexos").mkdir()
    (tmp_path / "anexos" / "a.txt").write_bytes(b"anexo json")
    (tmp_path / "1.json").write_text(json.dumps({
        "canal": "formulario_web", "remitente": "x@correo-ejemplo.co", "asunto": "Queja", "cuerpo": "Texto",
        "campos": {"nombre": "Ana"}, "anexos": ["anexos/a.txt", "../fuera.txt", "anexos/no_existe.txt"],
        "id_externo": "web-1"}), encoding="utf-8")
    (tmp_path / "2.eml").write_bytes(_eml())
    (tmp_path / "ignorar.txt").write_text("no es solicitud")
    (tmp_path.parent / "fuera.txt").write_bytes(b"secreto")

    fuente = FuenteCarpeta(tmp_path)
    mensajes = list(fuente.pendientes())
    lote = [fuente.descargar(m) for m in mensajes]
    assert len(lote) == 2
    (s1, c1), (s2, c2) = lote
    assert s1.canal == Canal.FORMULARIO_WEB and s1.campos == {"nombre": "Ana"} and s1.id_externo == "web-1"
    assert [a.nombre for a in s1.anexos] == ["a.txt"] and list(c1.values()) == [b"anexo json"]
    assert s2.canal == Canal.CORREO and s2.remitente == "remitente@correo-ejemplo.co"
    assert s2.asunto == "Solicitud por correo" and "Cuerpo del correo." in s2.cuerpo
    assert [a.nombre for a in s2.anexos] == ["adjunto.txt"] and c2[s2.anexos[0].id] == b"adjunto"

    assert len(list(fuente.pendientes(limite=1))) == 1
    fuente.cerrar(fuente.reclamar(mensajes[0]), Cierre(TipoIngreso.NUEVA))
    assert [m.id_externo for m in fuente.pendientes()] == ["archivo:2.eml"]
    assert [m.id_externo for m in FuenteCarpeta(tmp_path).pendientes()] == ["archivo:2.eml"]


def test_fuente_json_invalido_conserva_su_id_y_no_se_descarga(tmp_path):
    (tmp_path / "malo.json").write_text("{no es json", encoding="utf-8")
    fuente = FuenteCarpeta(tmp_path)
    [mensaje] = fuente.pendientes()
    assert mensaje.id_externo == "archivo:malo.json"
    with pytest.raises(ValueError):
        fuente.descargar(mensaje)
    assert list(FuenteCarpeta(tmp_path / "no_existe").pendientes()) == []


def test_ocr_simulado_usa_sidecar_registrado(tmp_path):
    imagen = tmp_path / "foto.png"
    imagen.write_bytes(b"\x89PNG\r\n\x1a\nbytes")
    (tmp_path / "foto.png.ocr.txt").write_text("Texto reconocido", encoding="utf-8")
    ocr = OCRSimulado(tmp_path)
    assert ocr.leer_imagen(imagen.read_bytes(), "image/png").texto == "Texto reconocido"
    assert ocr.leer_imagen(b"otra imagen", "image/png").texto == ""


def test_ocr_simulado_registro_manual(tmp_path):
    ocr = OCRSimulado(tmp_path)
    ocr.registrar(b"img", "hola")
    assert ocr.leer_imagen(b"img", "image/jpeg").texto == "hola"
    assert ocr.registrar_sidecar(tmp_path / "no_existe.png") is False


def test_carpeta_fecha_de_recepcion_es_la_de_llegada_al_canal(tmp_path):
    llegada = datetime(2026, 11, 28, 23, 50, tzinfo=timezone.utc)
    m = EmailMessage()
    m["From"], m["Subject"] = "remitente@ejemplo.co", "Solicitud"
    m.set_content("Cuerpo sintético")
    correo = tmp_path / "correo.eml"
    correo.write_bytes(m.as_bytes())
    os.utime(correo, (llegada.timestamp(), llegada.timestamp()))
    (tmp_path / "formulario.json").write_text(json.dumps({"canal": "formulario_web", "cuerpo": "x",
                                                          "recibido_en": "2026-11-27T10:00:00"}), encoding="utf-8")
    fuente = FuenteCarpeta(tmp_path)
    por_id = {s.id_externo: s for s, _ in (fuente.descargar(m) for m in fuente.pendientes())}
    assert por_id["archivo:correo.eml"].recibido_en == llegada
    assert por_id["archivo:formulario.json"].recibido_en == datetime(2026, 11, 27, 10, tzinfo=timezone.utc)
