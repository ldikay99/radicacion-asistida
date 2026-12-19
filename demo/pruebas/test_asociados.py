from __future__ import annotations

import json
import shutil
from email.message import EmailMessage
from email.policy import SMTP

import pytest

from demo.pruebas.test_buzon import _completar, _demo, _escrituras, _hasta, _rechaza
from radicacion.campos import contacto
from tests.unit import sgdea_apoyo as apoyo

pytestmark = pytest.mark.skipif(shutil.which("tesseract") is None, reason="requiere Tesseract (OCR real)")

_INTERNO = "interno.ficticio.example"
_ASUNTO = "Notificación dictamen sintético 2026-90"
_REENVIADO = f"RV: {_ASUNTO}"
_TEXTO = "Remitimos el dictamen de Luisa Sintética, C.C. 1000000012."
_DICTAMEN = ("dictamen.txt", b"Dictamen sintetico de Luisa Sintetica, C.C. 1000000012")
_CERTIFICADO = ("certificado.txt", b"Certificado sintetico del dictamen 2026-90")
_SUBIDAS = f"/radicados/{apoyo.ID_RADICADO}/adjuntos"


@pytest.fixture()
def operacion(tmp_path, monkeypatch):
    propios = contacto.propios
    monkeypatch.setattr(contacto, "propios", lambda: {
        **propios(), "dominios_correo": propios()["dominios_correo"] | {_INTERNO}})
    yield from _demo(tmp_path, con_clave=True)


def _mensaje(remitente: str, asunto: str, fecha: str, cuerpo: str, *adjuntos: tuple[str, bytes]) -> bytes:
    m = EmailMessage(policy=SMTP)
    m["From"], m["To"], m["Subject"], m["Date"] = remitente, "ml@ficticio.example", asunto, fecha
    m.set_content(cuerpo)
    for nombre, contenido in adjuntos:
        m.add_attachment(contenido, maintype="text", subtype="plain", filename=nombre)
    return m.as_bytes()


def _directo(falso) -> None:
    falso.llega("d", _mensaje("Junta Sintética <junta@ficticio.example>", _ASUNTO, "Thu, 03 Dec 2026 10:00:00 -0500",
                              _TEXTO, _DICTAMEN), asunto=_ASUNTO, fecha="2026-12-03T15:00:05Z", adjuntos=("dictamen.txt",))


def _reenvio(falso, *adjuntos: tuple[str, bytes]) -> None:
    cuerpo = ("From: Junta Sintética <junta@ficticio.example>\nSent: Thursday, 03 December 2026 10:00:00\n"
              f"To: Buzón Sintético <ml@ficticio.example>\nSubject: {_ASUNTO}\n\n{_TEXTO}")
    falso.llega("f", _mensaje(f"Reenvíos Sintéticos <reenvios@{_INTERNO}>", _REENVIADO,
                              "Thu, 03 Dec 2026 10:04:00 -0500", cuerpo, *adjuntos),
                asunto=_REENVIADO, fecha="2026-12-03T15:04:10Z", adjuntos=tuple(n for n, _ in adjuntos))


def _llegado(pedir, asunto: str) -> str:
    _hasta(lambda: any(m["asunto"] == asunto for m in pedir("/api/estado")["bandeja"]))
    return next(m["id"] for m in pedir("/api/estado")["bandeja"] if m["asunto"] == asunto)


def _procesar(motor, pedir, caso: str) -> str:
    corrida = pedir(f"/api/procesar/{caso}", "POST")["corrida"]
    motor.gestor.esperar(motor.corridas[corrida].trabajo_id, 120)
    return corrida


def _radicado(motor, pedir, caso: str) -> str:
    corrida = _procesar(motor, pedir, caso)
    _completar(motor, corrida)
    pedir("/api/llaves/radicar?activa=si", "POST")
    assert pedir(f"/api/corridas/{corrida}/radicar", "POST")["estado"] == "radicado"
    return corrida


def test_el_anexo_nuevo_de_un_reenvio_posterior_sube_al_radicado_solo_con_radicar_encendido(operacion):
    falso, motor, pedir, _ = operacion
    _hasta(lambda: motor.buzon.activo.completa)
    _directo(falso)
    radicada = _radicado(motor, pedir, _llegado(pedir, _ASUNTO))
    pedir("/api/llaves/radicar?activa=no", "POST")
    gestor = motor.gestor_falso
    assert gestor.a("POST", _SUBIDAS) == []

    _reenvio(falso, _DICTAMEN, _CERTIFICADO)
    complemento = _procesar(motor, pedir, _llegado(pedir, _REENVIADO))
    hecha = pedir(f"/api/corridas/{complemento}")
    assert complemento != radicada and hecha["estado"] == "terminada"
    assert hecha["radicacion"]["anexos_pendientes"] == 1 and "certificado.txt" in json.dumps(hecha["resultado"])
    _rechaza(pedir, f"/api/corridas/{complemento}/radicar", "está apagado")
    assert gestor.a("POST", _SUBIDAS) == []

    pedir("/api/llaves/radicar?activa=si", "POST")
    hecho = pedir(f"/api/corridas/{complemento}/radicar", "POST")
    assert (hecho["estado"], hecho["numero"], hecho["anexos_pendientes"]) == ("radicado", apoyo.NUMERO, 0)
    subidos = [n for r in gestor.a("POST", _SUBIDAS) for n, _ in apoyo.partes(r)[1]]
    assert subidos == ["certificado.txt"] and len(gestor.a("POST", apoyo.RUTA_RADICAR)) == 1
    assert _escrituras(falso) == []


def test_si_ya_hay_uno_radicado_ese_es_el_primero_aunque_otro_tenga_fecha_anterior(operacion):
    falso, motor, pedir, _ = operacion
    _hasta(lambda: motor.buzon.activo.completa)
    _reenvio(falso, _DICTAMEN)
    f = _llegado(pedir, _REENVIADO)
    _radicado(motor, pedir, f)

    _directo(falso)
    d = _llegado(pedir, _ASUNTO)
    corrida = _procesar(motor, pedir, d)
    assert motor.corridas[corrida].caso_id == f
    assert motor.primero(d) == f and motor.asociados(f) == [d] and motor.asociados(d) == []
    assert next(m for m in pedir("/api/estado")["bandeja"] if m["id"] == d)["asociado_a"]["id"] == f
    _rechaza(pedir, f"/api/corridas/{corrida}/radicar", "ya se radicó")
    assert len(motor.gestor_falso.a("POST", apoyo.RUTA_RADICAR)) == 1


def test_al_radicar_con_mover_encendido_tambien_salen_del_buzon_las_copias_asociadas(operacion):
    falso, motor, pedir, _ = operacion
    _hasta(lambda: motor.buzon.activo.completa)
    _directo(falso)
    _reenvio(falso, _DICTAMEN, _CERTIFICADO)
    d, f = _llegado(pedir, _ASUNTO), _llegado(pedir, _REENVIADO)
    pedir("/api/buzon/destino?id=c-ml", "POST")
    pedir("/api/llaves/mover?activa=si", "POST")
    _procesar(motor, pedir, f)
    corrida = _radicado(motor, pedir, d)
    assert motor.corridas[corrida].asociados == (f,)
    assert falso._ubicar("d")[0] == falso._ubicar("f")[0] == "c-ml" and len(_escrituras(falso)) == 2
    assert pedir(f"/api/corridas/{corrida}")["radicacion"]["sin_mover"] is None
