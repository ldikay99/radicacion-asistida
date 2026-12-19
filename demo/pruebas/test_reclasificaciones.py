from __future__ import annotations

import json
import shutil
import threading
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

import pytest

from demo.motor import Motor
from demo.reclasificaciones import Reclasificaciones
from demo.servidor import ENCABEZADO_SESION, crear_servidor
from radicacion.adaptadores.fuente_reclasificaciones import id_externo
from radicacion.dominio.modelos import Canal, DocumentoOrigen, OrigenReclasificacion, RadicadoRelacionado
from radicacion.p1_recepcion.registro import crear_solicitud
from radicacion.puertos import MensajeEntrada, MensajeNoDisponible

pytestmark = pytest.mark.skipif(shutil.which("tesseract") is None, reason="requiere Tesseract (OCR real)")
CUERPO = ("Solicito la calificación de pérdida de capacidad laboral de Luisa Sintética Uno, C.C. 1000000012, "
          "por enfermedad laboral, siniestro 600000012.")


class _Replica:
    def __init__(self) -> None:
        self.descargas = 0
        self.duplicado = False

    def pendientes(self, limite=20):
        yield MensajeEntrada(id_externo(41))
        yield MensajeEntrada(id_externo(42))

    def descargar(self, mensaje):
        self.descargas += 1
        if mensaje.id_externo.endswith(":42"):
            raise MensajeNoDisponible(mensaje.id_externo)
        solicitud, contenidos = crear_solicitud(
            Canal.RECLASIFICACION_PQRD, remitente="ana@ficticio.example", remitente_nombre="Ana Ficticia",
            asunto="Calificación de PCL", cuerpo=CUERPO, id_externo=mensaje.id_externo,
            campos={"documento_afectado": "1000000012", "tipo_documento_afectado": "CC",
                    "nombre_afectado": "Luisa Sintética Uno"},
            recibido_en=datetime(2026, 12, 2, tzinfo=UTC), enviado_en=datetime(2026, 12, 1, 15, tzinfo=UTC))
        radicados = [RadicadoRelacionado(numero="ENT-ML-9", fecha="2026-12-01", tipo_solicitud=3, horas=2,
                                         mismo_correo=True)] if self.duplicado else []
        solicitud.reclasificacion = OrigenReclasificacion(
            id=41, estado="EN_PROCESO", numero_pqrd="ENT-PQRD-41", fecha_pqrd=datetime(2026, 12, 1, 15, tzinfo=UTC),
            motivo="Es de Medicina Laboral", tipo_solicitud_prellenado=3,
            documentos=[DocumentoOrigen(nombre="dictamen.pdf", formato="pdf", tamano_bytes=60000)],
            radicados_ml=radicados)
        return solicitud, contenidos


@pytest.fixture()
def demo(tmp_path):
    casos = tmp_path / "casos"
    (casos / "guardado").mkdir(parents=True)
    shutil.copy(_eml(tmp_path), casos / "guardado" / "mensaje.eml")
    motor = Motor(tmp_path / "trabajo", casos_externos=casos)
    replica = _Replica()
    motor.reclasificaciones = Reclasificaciones(motor, replica, motor.dir / "reclasificaciones")
    servidor = crear_servidor(motor, "127.0.0.1", 0)
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{servidor.server_address[1]}"

    def pedir(ruta: str, metodo: str = "GET") -> dict:
        pedido = urllib.request.Request(base + ruta, method=metodo, headers={ENCABEZADO_SESION: servidor.sesion})
        with urllib.request.urlopen(pedido, timeout=60) as r:
            return json.load(r)
    yield motor, replica, pedir
    servidor.shutdown()
    motor.gestor.detener()


def _eml(tmp_path) -> Path:
    ruta = tmp_path / "guardado.eml"
    ruta.write_bytes(b"From: Ana <ana@ficticio.example>\r\nSubject: Guardado\r\nDate: Tue, 01 Dec 2026 10:00:00 -0500\r\n\r\nHola")
    return ruta


def _procesar(motor, pedir, caso: str) -> dict:
    corrida = pedir(f"/api/procesar/{caso}", "POST")["corrida"]
    motor.gestor.esperar(motor.corridas[corrida].trabajo_id, 120)
    return pedir(f"/api/corridas/{corrida}")


def test_la_reclasificacion_se_ve_aparte_se_analiza_y_solo_propone(demo):
    motor, replica, pedir = demo
    vacia = pedir("/api/estado")["reclasificaciones"]
    assert vacia["lista"] == [] and not vacia["al_dia"]
    motor.reclasificaciones.refrescar()
    g = pedir("/api/estado")
    r = g["reclasificaciones"]
    assert [m["pqrd"]["numero_pqrd"] for m in r["lista"]] == ["ENT-PQRD-41"] and r["al_dia"] and not r["error"]
    assert all(m["origen"] != "reclasificacion" for m in g["bandeja"])
    caso = r["lista"][0]["id"]
    hecha = _procesar(motor, pedir, caso)
    assert hecha["estado"] == "terminada" and hecha["mensaje"]["origen"] == "reclasificacion"
    o = hecha["resultado"]["reclasificacion"]
    assert o["numero_pqrd"] == "ENT-PQRD-41" and o["documentos"][0]["nombre"] == "dictamen.pdf"
    assert o["propuesta"]["decision"] == "aprobar" and "Fecha del dictamen" in o["propuesta"]["faltantes"]
    assert "campos" in hecha["resultado"]["documentos"]
    fuentes = {c["campo"]: c.get("fuente") for c in hecha["resultado"]["analisis"]["campos"] if c.get("valor")}
    assert fuentes.get("documento_afectado") in ("prellenado", "documento")
    en_bandeja = pedir("/api/estado")["reclasificaciones"]["lista"][0]["resultado"]["propuesta"]
    assert en_bandeja["decision"] == "aprobar" and en_bandeja["ya_recibida"] is False
    assert pedir("/api/reintentar/reclasificaciones", "POST")["lista"][0]["id"] == caso
    assert motor.radicaciones.de(caso) is None
    with pytest.raises(urllib.error.HTTPError) as error:
        pedir(f"/api/corridas/{hecha['id']}/radicar", "POST")
    assert error.value.code == 404


def test_un_radicado_del_mismo_remitente_queda_como_aviso_con_enlace(demo):
    motor, replica, pedir = demo
    replica.duplicado = True
    motor.reclasificaciones.refrescar()
    caso = pedir("/api/estado")["reclasificaciones"]["lista"][0]["id"]
    p = _procesar(motor, pedir, caso)["resultado"]["reclasificacion"]["propuesta"]
    assert p["decision"] == "aprobar" and p["duplicados"][0]["numero"] == "ENT-ML-9"
    en_bandeja = pedir("/api/estado")["reclasificaciones"]["lista"][0]["resultado"]["propuesta"]
    assert en_bandeja["ya_recibida"] and en_bandeja["decision"] == "aprobar"
    descargas = replica.descargas
    motor.reclasificaciones.refrescar()
    assert replica.descargas == descargas + 1
