from __future__ import annotations

import re
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
_ADD = re.compile(r"ADD --chmod=644 --checksum=sha256:([0-9a-f]{64}) \\\s*\n\s*(https://\S+) /opt/tessdata/(\S+)")
_LOCAL = re.compile(r'"(\S+\.traineddata) (https://\S+) ([0-9a-f]{64})"')


def test_script_local_y_dockerfile_instalan_los_mismos_modelos():
    imagen = {(nombre, url, suma) for suma, url, nombre in _ADD.findall((RAIZ / "Dockerfile").read_text("utf-8"))}
    local = set(_LOCAL.findall((RAIZ / "infra" / "tessdata.sh").read_text("utf-8")))
    assert {n for n, _, _ in imagen} == {"spa.traineddata", "osd.traineddata"}
    assert local == imagen
    assert "ENV TESSDATA_PREFIX=/opt/tessdata" in (RAIZ / "Dockerfile").read_text("utf-8")


def test_la_integracion_continua_prueba_con_los_modelos_de_la_imagen():
    pipeline = (RAIZ / "azure-pipelines.yml").read_text("utf-8")
    assert "bash infra/tessdata.sh" in pipeline and "variable=TESSDATA_PREFIX]" in pipeline
    assert "tesseract-ocr-spa" not in pipeline
