"""Pruebas de la demostración: candado de ambiente, cero envíos, cada caso de la bandeja y el servidor."""
from __future__ import annotations

import json
import shutil
import socket
import threading
import time
import urllib.request

import httpx
import pytest

from demo import casos, entorno
from demo.motor import Motor
from demo.radicacion_demo import MOTIVO_DEMO, RadicacionDemostracion, SalidaNoPermitida

pytestmark = pytest.mark.skipif(shutil.which("tesseract") is None, reason="requiere Tesseract (OCR real)")


@pytest.fixture(scope="module")
def entorno_local():
    parche = pytest.MonkeyPatch()
    parche.setenv("RAD_AMBIENTE", "local")
    parche.setenv("RAD_PROVEEDOR_IA", "simulado")
    parche.delenv("RAD_PROYECTO_GCP", raising=False)
    yield parche
    parche.undo()


class _RedBloqueada:
    """Registra y rechaza cualquier intento de abrir una conexión de red."""

    def __init__(self, parche: pytest.MonkeyPatch) -> None:
        self.intentos: list[str] = []
        original_connect = socket.socket.connect

        def connect(sock, direccion):
            if sock.family == socket.AF_UNIX:
                return original_connect(sock, direccion)
            self.intentos.append(f"connect {direccion}")
            raise OSError("red bloqueada en la prueba")

        def create_connection(direccion, *a, **k):
            self.intentos.append(f"create_connection {direccion}")
            raise OSError("red bloqueada en la prueba")

        def getaddrinfo(host, *a, **k):
            self.intentos.append(f"getaddrinfo {host}")
            raise OSError("red bloqueada en la prueba")

        parche.setattr(socket.socket, "connect", connect)
        parche.setattr(socket, "create_connection", create_connection)
        parche.setattr(socket, "getaddrinfo", getaddrinfo)


@pytest.fixture(scope="module")
def procesados(entorno_local, tmp_path_factory):
    """Todos los casos de la bandeja procesados una vez, con la red bloqueada."""
    parche = pytest.MonkeyPatch()
    red = _RedBloqueada(parche)
    try:
        motor = Motor(tmp_path_factory.mktemp("demo"))
        corridas = {c.id: motor.procesar(c.id, esperar=True) for c in casos.CASOS}
    finally:
        parche.undo()
    return motor, corridas, red


@pytest.mark.parametrize("ambiente", ["dev", "uat", "prd"])
def test_se_niega_a_arrancar_fuera_de_local(monkeypatch, tmp_path, ambiente):
    monkeypatch.setenv("RAD_AMBIENTE", ambiente)
    with pytest.raises(entorno.AmbienteNoPermitido):
        entorno.exigir_local()
    with pytest.raises(entorno.AmbienteNoPermitido):
        Motor(tmp_path)
    from demo.__main__ import main
    assert main(["--sin-navegador"]) == 2


def test_las_pruebas_usan_la_ia_simulada(entorno_local):
    assert entorno.ia_real() is False


def test_la_radicacion_nunca_hace_una_llamada_de_red(procesados):
    motor, corridas, red = procesados
    assert red.intentos == []
    automatica = corridas["remision-empleador"]
    e = automatica.contexto["ensamblado"]
    assert isinstance(e.radicacion, RadicacionDemostracion)
    assert isinstance(e.radicacion.transporte, httpx.MockTransport)
    assert e.radicacion.intentos_de_salida == 0
    carga = e.radicacion.carga(automatica.contexto["solicitud_id"])
    assert carga is not None and carga.ruta == "/medicina/radicar-entrada"
    assert carga.archivos and all(a["campo"] == "storageIds" and a.get("sha256") for a in carga.archivos)
    assert "storageIds" not in carga.campos
    caso = e.kb.obtener_caso(automatica.contexto["solicitud_id"])
    assert caso.radicacion.motivo == MOTIVO_DEMO and not caso.radicacion.exitoso
    assert caso.radicacion.numero_radicado is None


def test_el_transporte_rechaza_cualquier_otro_destino(procesados):
    motor, corridas, _ = procesados
    e = corridas["remision-empleador"].contexto["ensamblado"]
    with pytest.raises(SalidaNoPermitida):
        httpx.Client(transport=e.radicacion.transporte).get("https://sgdea.ejemplo.invalid/api/x")


def test_cada_caso_de_la_bandeja_termina_sin_errores(procesados):
    _, corridas, _ = procesados
    for caso_id, corrida in corridas.items():
        assert corrida.estado == "terminada", (caso_id, corrida.error)
        r = corrida.resultado
        assert r["analisis"] and r["decision"], caso_id
        assert any(p.get("clave") == "lectura_completa" for p in r["linea_de_tiempo"]), caso_id


def test_desenlaces_esperados(procesados):
    _, corridas, _ = procesados
    rutas = {c: corrida.resultado["decision"]["ruta"] for c, corrida in corridas.items()}
    assert rutas["remision-empleador"] == "automatica"
    assert all(ruta == "radicador" for c, ruta in rutas.items() if c != "remision-empleador")
    auto = corridas["remision-empleador"].resultado
    assert auto["decision"]["envio"]["campos"] and auto["decision"]["detenida"]
    firma = next(d["firma"] for d in auto["documentos"].values() if d.get("firma"))
    assert firma["codigo"] == "firma_valida"
    assert auto["decision"]["incompleto"] is None
    foto = corridas["foto-celular"].resultado["decision"]
    assert {"obligatorio_sin_evidencia", "datos_pendientes"} <= set(foto["motivos_codigos"])
    assert 0 < foto["confianza"] < foto["umbral"] and foto["incompleto"] is None
    assert any(c["obligatorio"] and c["valor"] is None for c in foto["formulario"]["campos"])
    ambigua = corridas["consulta-ambigua"].resultado["decision"]
    assert ambigua["confianza"] < ambigua["umbral"] and ambigua["formulario"]
    seguridad = corridas["manipulacion"].resultado["recepcion"]["seguridad"]["hallazgos"]
    assert any(h["codigo"] == "instruccion_oculta" for h in seguridad)
    escaneo = corridas["dictamen-escaneado"].resultado["documentos"]
    assert any(p["es_imagen"] for d in escaneo.values() for p in d["paginas"])


def test_cada_cita_del_documento_existe_en_el_texto_leido(procesados):
    """Lo que se muestra como cita sale literal del texto que leyó el sistema."""
    _, corridas, _ = procesados
    for corrida in corridas.values():
        r = corrida.resultado
        for campo in r["analisis"]["campos"]:
            if not campo["cita"]:
                continue
            ub = campo["ubicacion"]
            pagina = next(p for p in r["documentos"][ub["documento"]]["paginas"] if p["numero"] == ub["pagina"])
            textos = " ".join(" ".join(f["texto"].split()) for f in pagina["fragmentos"])
            assert " ".join(campo["cita"].split()) in textos


def _get(url: str) -> tuple[int, bytes]:
    with urllib.request.urlopen(url, timeout=30) as r:
        return r.status, r.read()


def _post(url: str) -> dict:
    with urllib.request.urlopen(urllib.request.Request(url, method="POST"), timeout=60) as r:
        return json.loads(r.read())


def test_el_servidor_arranca_y_responde(procesados):
    motor, _, _ = procesados
    from demo.servidor import crear_servidor
    servidor = crear_servidor(motor, "127.0.0.1", 0)
    hilo = threading.Thread(target=servidor.serve_forever, daemon=True)
    hilo.start()
    base = f"http://127.0.0.1:{servidor.server_address[1]}"
    try:
        estado, html = _get(base + "/")
        assert estado == 200 and b"Radicaci" in html
        assert _get(base + "/static/app.js")[0] == 200
        datos = json.loads(_get(base + "/api/estado")[1])
        assert len(datos["bandeja"]) == len(casos.CASOS) and datos["ia"]["real"] is False
        corrida = _post(base + "/api/procesar/formulario-web")["corrida"]
        limite = time.monotonic() + 120
        vivo = _get(f"{base}/api/corridas/{corrida}/eventos")[1].decode()
        assert vivo.startswith("id: ") and vivo.rstrip().splitlines()[-2] == "event: fin" and '"tipo": "datos"' in vivo
        while True:
            avance = json.loads(_get(f"{base}/api/corridas/{corrida}")[1])
            if avance["estado"] != "en_curso" or time.monotonic() > limite:
                break
            time.sleep(0.5)
        assert avance["estado"] == "terminada" and avance["resultado"]["decision"]["formulario"]
        despues = _post(f"{base}/api/corridas/{corrida}/despues")
        assert despues["aplica"] and despues["conciliada"] and despues["numero"]
        assert despues["corregidos"] and despues["acierto"] < 100
        with pytest.raises(urllib.error.HTTPError):
            _get(base + "/static/..%2F..%2Fmotor.py")
    finally:
        servidor.shutdown()
        servidor.server_close()


def test_cada_imagen_de_la_marca_que_pide_la_pagina_existe_y_lleva_su_tipo(tmp_path):
    import re

    from demo.motor import Motor
    from demo.servidor import ESTATICOS, crear_servidor

    pagina = (ESTATICOS / "index.html").read_text(encoding="utf-8")
    manifiesto = json.loads((ESTATICOS / "marca" / "aplicacion.webmanifest").read_text(encoding="utf-8"))
    rutas = set(re.findall(r'(?:href|src|content)="(/[^"]+)"', pagina)) | {i["src"] for i in manifiesto["icons"]}
    assert {"/favicon.ico", "/static/marca/icono.svg", "/static/marca/banner.png"} <= rutas
    tipos = {".svg": "image/svg+xml", ".ico": "image/x-icon", ".png": "image/png", ".webmanifest": "application/manifest+json"}
    servidor = crear_servidor(Motor(tmp_path / "t"), "127.0.0.1", 0)
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    try:
        for ruta in rutas:
            with urllib.request.urlopen(f"http://127.0.0.1:{servidor.server_address[1]}{ruta}", timeout=30) as r:
                assert r.status == 200 and r.read()
                extension = "." + ruta.rsplit(".", 1)[1]
                assert r.headers["Content-Type"] == tipos.get(extension, r.headers["Content-Type"]), ruta
    finally:
        servidor.shutdown()
