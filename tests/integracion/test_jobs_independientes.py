from __future__ import annotations

import json

import pytest

from radicacion.adaptadores.fuente_carpeta import FuenteCarpeta
from radicacion.app import job_p1, job_p2
from radicacion.app.contenedor import construir_p1, construir_p2
from radicacion.config import Config
from radicacion.dominio.modelos import EstadoSolicitud


@pytest.fixture()
def cfg(tmp_path):
    return Config(dir_datos=tmp_path / "datos", proveedor_ocr="simulado", aislar_lectura=False)


def _mensajes(carpeta, prefijo: str, n: int = 2) -> FuenteCarpeta:
    carpeta.mkdir(exist_ok=True)
    for i in range(n):
        (carpeta / f"{prefijo}{i}.json").write_text(json.dumps({
            "canal": "correo", "remitente": f"{prefijo}{i}@ejemplo.co", "asunto": f"Queja {prefijo}{i}",
            "cuerpo": f"Presento queja número {prefijo}{i} por la demora en el pago de mi incapacidad.",
            "id_externo": f"web-{prefijo}{i}"}), encoding="utf-8")
    return FuenteCarpeta(carpeta)


def test_falla_de_p2_no_afecta_a_p1(cfg, tmp_path):
    p1 = construir_p1(cfg)
    assert job_p1.ejecutar(p1, _mensajes(tmp_path / "e1", "a"), 10)["leidas"] == 2
    caido = construir_p2(cfg)
    caido.kb.solicitudes_por_analizar = lambda limite=50: (_ for _ in ()).throw(ConnectionError("P2 sin base"))
    assert job_p2.ejecutar(caido)["analisis"]["fase_interrumpida"] == 1
    assert job_p1.ejecutar(p1, _mensajes(tmp_path / "e2", "b"), 10)["leidas"] == 2
    assert len(p1.kb.solicitudes_por_analizar(10)) == 4
    resumen = job_p2.ejecutar(construir_p2(cfg))
    assert resumen["analisis"]["atendidas"] == 4 and resumen["analisis"]["errores"] == 0


def test_falla_de_p1_no_afecta_a_p2(cfg, tmp_path, monkeypatch):
    p1 = construir_p1(cfg)
    job_p1.ejecutar(p1, _mensajes(tmp_path / "e1", "a"), 10)
    monkeypatch.setattr(p1.p1, "leer", lambda solicitud_id: (_ for _ in ()).throw(RuntimeError("lectura caída")))
    resumen_p1 = job_p1.ejecutar(p1, _mensajes(tmp_path / "e2", "b"), 10)
    assert (resumen_p1["recibidas"], resumen_p1["leidas"], resumen_p1["revision"]) == (0, 0, 2)
    c2 = construir_p2(cfg)
    resumen = job_p2.ejecutar(c2)
    assert resumen["analisis"]["atendidas"] == 2 and resumen["analisis"]["errores"] == 0
    casos = c2.kb.casos_por_estado(list(EstadoSolicitud), 10)
    assert {c2.kb.obtener_solicitud(c.solicitud_id).id_externo for c in casos} == {"web-a0", "web-a1"}
