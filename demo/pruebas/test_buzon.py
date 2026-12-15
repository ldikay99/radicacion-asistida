"""La bandeja conectada al buzón: lista al día, trae el correo al procesarlo y no mezcla los casos guardados."""
from __future__ import annotations

import json
import shutil
import threading
import time
import urllib.error
import urllib.request
from email.message import EmailMessage
from email.policy import SMTP

import pytest

from demo.buzon import Buzon
from demo.motor import Motor
from demo.servidor import crear_servidor
from radicacion.adaptadores.buzon_lectura import BuzonLectura, SesionMicrosoft
from tests.microsoft_falso import MicrosoftFalso

pytestmark = pytest.mark.skipif(shutil.which("tesseract") is None, reason="requiere Tesseract (OCR real)")


def _correo(asunto: str) -> bytes:
    m = EmailMessage(policy=SMTP)
    m["From"], m["To"], m["Subject"] = "Ana Ficticia <ana@ficticio.example>", "radicacion@ficticio.example", asunto
    m["Date"] = "Tue, 01 Dec 2026 10:00:00 -0500"
    m.set_content("Solicito la calificación de Luisa Rincón, C.C. 1000456123, siniestro 601248753.")
    m.add_attachment(b"Siniestro 601248753", maintype="text", subtype="plain", filename="soporte.txt")
    return m.as_bytes()


def _hasta(condicion, limite: float = 20) -> None:
    fin = time.monotonic() + limite
    while not condicion():
        assert time.monotonic() < fin
        time.sleep(0.02)


@pytest.fixture()
def conectado(tmp_path):
    falso = MicrosoftFalso(por_pagina=40)
    for k in range(120):
        falso.llega(f"m{k}", _correo(f"Solicitud {k}"), asunto=f"Solicitud {k}", adjuntos=("soporte.txt",),
                    fecha=f"2026-12-01T{k // 60:02d}:{k % 60:02d}:00Z")
    falso.llega("ml", _correo("Otra carpeta"), carpeta="c-ml", asunto="Otra carpeta")
    casos = tmp_path / "casos"
    (casos / "guardado").mkdir(parents=True)
    (casos / "guardado" / "mensaje.eml").write_bytes(_correo("Guardado"))

    def abrir() -> Motor:
        sesion = SesionMicrosoft("org", ("a", "b"), tmp_path / "permiso.json", http=falso.http)
        buzon = Buzon(sesion, BuzonLectura(sesion, http=falso.http), tmp_path / "trabajo" / "buzon", revisar_s=0.05)
        motor = Motor(tmp_path / "trabajo", casos_externos=casos, buzon=buzon)
        buzon.iniciar()
        return motor
    motor = abrir()
    servidor = crear_servidor(motor, "127.0.0.1", 0)
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{servidor.server_address[1]}"

    def pedir(ruta: str, metodo: str = "GET", **encabezados) -> dict:
        with urllib.request.urlopen(urllib.request.Request(base + ruta, method=metodo, headers=encabezados), timeout=60) as r:
            return json.load(r)
    yield falso, motor, pedir, abrir
    servidor.shutdown()
    motor.buzon.detener()
    motor.gestor.detener()


def test_del_ingreso_a_procesar_un_correo_real(conectado):
    falso, motor, pedir, abrir = conectado
    antes = pedir("/api/estado")
    assert [m["asunto"] for m in antes["bandeja"]] == ["Guardado"] and not antes["buzon"]["conectado"]
    ingreso = pedir("/api/buzon/conectar", "POST")["ingreso"]
    assert ingreso["codigo"] == "COD-A" and pedir("/api/buzon/conectar", "POST")["ingreso"] == ingreso
    assert pedir("/api/buzon/otra", "POST")["ingreso"]["codigo"] == "COD-B"
    falso.entro.set()
    _hasta(lambda: motor.buzon.completa)
    _hasta(lambda: all(m["adjuntos"] for m in pedir("/api/estado")["bandeja"]))
    g = pedir("/api/estado")
    assert (len(g["bandeja"]), g["coinciden"], g["resumen"]["total"], g["resumen"]["con_anexos"]) == (50, 120, 120, 120)
    assert g["bandeja"][0]["asunto"] == "Solicitud 119" and g["bandeja"][0]["adjuntos"][0]["nombre"] == "soporte.txt"
    assert len(pedir("/api/estado?cantidad=500")["bandeja"]) == 120
    assert [m["asunto"] for m in pedir("/api/estado?buscar=solicitud%20107")["bandeja"]] == ["Solicitud 107"]

    falso.llega("nuevo", _correo("Recién llegado"), asunto="Recién llegado", fecha="2026-12-02T10:00:00Z")
    falso.sale("m5")
    _hasta(lambda: pedir("/api/estado")["bandeja"][0]["asunto"] == "Recién llegado")
    assert pedir("/api/estado")["resumen"]["total"] == 120

    caso = pedir("/api/estado")["bandeja"][0]["id"]
    corridas = []
    hilos = [threading.Thread(target=lambda: corridas.append(pedir(f"/api/procesar/{caso}", "POST")["corrida"])) for _ in range(10)]
    [h.start() for h in hilos]
    [h.join() for h in hilos]
    assert len(set(corridas)) == 1 and sum(u.endswith("/nuevo/$value") for _, u in falso.peticiones) == 1
    motor.gestor.esperar(motor.corridas[corridas[0]].trabajo_id, 120)
    hecha = pedir(f"/api/corridas/{corridas[0]}")
    assert hecha["estado"] == "terminada" and hecha["mensaje"]["asunto"] == "Recién llegado"
    assert hecha["resultado"]["correo"]["adjuntos"][0]["nombre"] == "soporte.txt"
    assert pedir("/api/estado")["bandeja"][0]["corrida"] == corridas[0]
    assert {m for m, u in falso.peticiones if "graph" in u} == {"GET"}

    ml = next(c["id"] for c in g["buzon"]["carpetas"] if "Radicación" in c["nombre"])
    pedir(f"/api/buzon/carpeta?id={ml}", "POST")
    _hasta(lambda: motor.buzon.completa)
    assert [m["asunto"] for m in pedir("/api/estado")["bandeja"]] == ["Otra carpeta"]

    otro = abrir()
    assert caso in otro.casos and otro.buzon.conectado
    otro.buzon.detener()
    otro.gestor.detener()
    assert not pedir("/api/buzon/desconectar", "POST")["conectado"]
    assert [m["asunto"] for m in pedir("/api/estado")["bandeja"]] == ["Guardado"]


def test_si_el_permiso_vence_o_el_marcador_caduca_se_recupera_o_lo_dice(conectado):
    falso, motor, pedir, _ = conectado
    pedir("/api/buzon/conectar", "POST")
    falso.entro.set()
    _hasta(lambda: motor.buzon.completa)
    falso.mensajes["c-entrada"].pop()
    falso.marcador_vencido = True
    _hasta(lambda: pedir("/api/estado")["resumen"]["total"] == 119)
    falso.permiso_vencido = True
    falso.accesos += 1
    _hasta(lambda: not motor.buzon.conectado)
    _hasta(lambda: "conectar el buzón de nuevo" in (pedir("/api/estado")["buzon"]["error"] or ""))


def test_otra_pagina_del_navegador_no_puede_leer_la_bandeja(conectado):
    _, _, pedir, _ = conectado
    for encabezados in ({"Host": "otro.example"}, {"Sec-Fetch-Site": "cross-site"}):
        with pytest.raises(urllib.error.HTTPError) as error:
            pedir("/api/estado", **encabezados)
        assert error.value.code == 403
