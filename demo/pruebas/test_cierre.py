from __future__ import annotations

import shutil
import urllib.error

import pytest

from demo.pruebas.test_buzon import _corregir, _demo, _escrituras, _procesado, _rechaza
from radicacion.dominio.modelos import EstadoSolicitud

pytestmark = pytest.mark.skipif(shutil.which("tesseract") is None, reason="requiere Tesseract (OCR real)")


@pytest.fixture()
def operacion(tmp_path):
    yield from _demo(tmp_path, con_clave=True)


def _cerrar(pedir, corrida: str, categoria: str = "") -> dict:
    return pedir(f"/api/corridas/{corrida}/cerrar" + (f"?categoria={categoria}" if categoria else ""), "POST")


def test_se_cierra_sin_radicar_con_los_interruptores_apagados_y_sin_tocar_el_gestor(operacion):
    falso, motor, pedir, abrir = operacion
    caso, corrida = _procesado(falso, motor, pedir)
    _rechaza(pedir, f"/api/corridas/{corrida}/cerrar?categoria=determinacion_origen", "no existe")
    assert motor.radicaciones.de(caso) is None
    hecho = _cerrar(pedir, corrida, "reporte_desplazamiento")
    assert hecho["estado"] == "cerrado" and hecho["numero"] is None
    assert hecho["cierre"] == "No corresponde a Medicina Laboral — reporte de desplazamiento de trabajadores"
    assert not any(v["activa"] for v in pedir("/api/llaves").values())
    assert motor.gestor_falso.llamadas == [] and _escrituras(falso) == []

    contexto = motor._contexto(motor.corridas[corrida])
    guardado = contexto["ensamblado"].kb.obtener_caso(contexto["solicitud_id"])
    assert guardado.estado == EstadoSolicitud.CERRADA_SIN_RADICAR and guardado.cierre.subtipo == "reporte_desplazamiento"
    completa = pedir(f"/api/corridas/{corrida}")
    assert any(p["titulo"] == "Cerrado sin radicar" for p in completa["pasos"])
    assert completa["resultado"]["presentacion"]["porcentajes"] and completa["resultado"]["analisis"]["campos"]
    item = next(m for m in pedir("/api/estado")["bandeja"] if m["id"] == caso)
    assert item["cerrado"] == hecho["cierre"]

    _rechaza(pedir, f"/api/corridas/{corrida}/cerrar", "ya se cerró")
    pedir("/api/llaves/radicar?activa=si", "POST")
    _rechaza(pedir, f"/api/corridas/{corrida}/radicar", "se cerró sin radicar")
    assert _corregir(pedir.base, corrida, "telefono_afectado", "3001234567")[0] == 409
    assert motor.gestor_falso.llamadas == []
    reinicio = abrir()
    assert reinicio.radicaciones.de(caso)["estado"] == "cerrado"
    reinicio.buzon.detener()
    reinicio.gestor.detener()


def test_cerrar_no_mueve_el_correo_y_moverlo_sigue_siendo_a_mano(operacion):
    falso, motor, pedir, _ = operacion
    caso, corrida = _procesado(falso, motor, pedir)
    pedir("/api/buzon/destino?id=c-ml", "POST")
    pedir("/api/llaves/mover?activa=si", "POST")
    hecho = _cerrar(pedir, corrida)
    assert hecho["estado"] == "cerrado" and not hecho["correo"]["movido_a"] and _escrituras(falso) == []
    pedir(f"/api/corridas/{corrida}/mover", "POST")
    assert falso._ubicar("m119")[0] == "c-ml" and motor.gestor_falso.llamadas == []
    with pytest.raises(urllib.error.HTTPError):
        pedir(f"/api/corridas/{corrida}/radicar", "POST")
