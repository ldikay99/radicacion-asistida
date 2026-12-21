from __future__ import annotations

import io
import json
import logging
import sys
import threading
from email.message import EmailMessage

import pytest

from radicacion.app import job_p1, job_p2
from radicacion.app.contenedor import construir_p1, construir_p2
from radicacion.config import Config
from radicacion.transversal.registro_logs import configurar_logging

CEDULA = "1023456789"
CORREO = "ana.sintetica@correo-ejemplo.co"


@pytest.fixture()
def registros():
    flujo = io.StringIO()
    previos = (sys.excepthook, threading.excepthook)
    handler = configurar_logging("INFO", flujo)
    yield lambda: [json.loads(linea) for linea in flujo.getvalue().splitlines()]
    logging.getLogger().removeHandler(handler)
    logging.captureWarnings(False)
    sys.excepthook, threading.excepthook = previos


def _correo() -> bytes:
    m = EmailMessage()
    m["From"] = f"Ana Sintetica <{CORREO}>"
    m["Subject"] = f"Controversia dictamen cedula {CEDULA}"
    m.set_content(f"Solicito controversia del dictamen. Cédula {CEDULA}.")
    m.add_attachment(f"Dictamen de calificacion de la cedula {CEDULA}.".encode(), maintype="text", subtype="plain",
                     filename="dictamen.txt")
    return m.as_bytes()


def test_cada_etapa_deja_su_registro_sin_datos_personales(tmp_path, registros):
    (tmp_path / "entrada").mkdir()
    (tmp_path / "entrada" / "m1.eml").write_bytes(_correo())
    cfg = Config(dir_datos=tmp_path / "datos", dir_entrada=tmp_path / "entrada", proveedor_ocr="simulado")
    c1 = construir_p1(cfg)
    job_p1.ejecutar(c1, c1.fuente, limite=5)
    c2 = construir_p2(cfg)
    job_p2.ejecutar(c2)
    [sid] = [linea["solicitud_id"] for linea in registros() if linea.get("evento") == "p1.registro.registrada"]
    c2.p2._auditar(sid, "p2.radicacion", "radicada", desenlace="radicado")

    lineas = [linea for linea in registros() if linea.get("evento") and linea.get("solicitud_id") == sid]
    eventos = {linea["evento"] for linea in lineas}
    for etapa in ("p1.registro.", "p1.seguridad.", "p1.lectura.fase_", "p1.lectura.anexo", "p2.sugerencia.",
                  "p2.validacion.", "p2.radicador.", "p2.radicacion."):
        assert any(e.startswith(etapa) for e in eventos), etapa
    assert all(linea.get("resultado") for linea in lineas)
    [anexo] = [linea for linea in lineas if linea["evento"] == "p1.lectura.anexo"]
    assert anexo["anexo_id"] and anexo["metodo"] and anexo["resultado"] == "leido"
    texto = json.dumps(registros(), ensure_ascii=False)
    assert CEDULA not in texto and CORREO not in texto
