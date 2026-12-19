from __future__ import annotations

import http.client
import json
import re
import socket
import threading
from types import SimpleNamespace

import pytest

from demo import servidor as modulo
from demo.motor import Motor
from demo.servidor import ENCABEZADO_SESION, ESTATICOS, SoloEsteEquipo, crear_manejador, crear_servidor


@pytest.fixture(scope="module")
def local():
    parche = pytest.MonkeyPatch()
    parche.setenv("RAD_AMBIENTE", "local")
    parche.setenv("RAD_PROVEEDOR_IA", "simulado")
    parche.delenv("RAD_PROYECTO_GCP", raising=False)
    yield parche
    parche.undo()


@pytest.fixture(scope="module")
def demo(local, tmp_path_factory):
    motor = Motor(tmp_path_factory.mktemp("seg") / "t")
    motor.llaves.impedimentos.clear()
    servidor = crear_servidor(motor, "127.0.0.1", 0)
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    yield motor, servidor
    servidor.shutdown()
    servidor.server_close()
    motor.gestor.detener()


def _pedir(servidor, metodo: str, ruta: str, cuerpo: bytes | None = None, **encabezados: str):
    puerto = servidor.server_address[1]
    conexion = http.client.HTTPConnection("127.0.0.1", puerto, timeout=30)
    try:
        conexion.putrequest(metodo, ruta, skip_host=True, skip_accept_encoding=True)
        for nombre, valor in {"Host": f"127.0.0.1:{puerto}", **encabezados}.items():
            conexion.putheader(nombre.replace("_", "-"), valor)
        if cuerpo is not None:
            conexion.putheader("Content-Length", str(len(cuerpo)))
        conexion.endheaders(cuerpo)
        respuesta = conexion.getresponse()
        return respuesta.status, dict(respuesta.getheaders()), respuesta.read()
    finally:
        conexion.close()


def _encendidas(motor) -> list[str]:
    return [n for n, e in motor.llaves.estado().items() if e["activa"]]


def test_solo_escucha_en_este_equipo(local, demo, capsys):
    from demo.__main__ import main

    motor, _ = demo
    for host in ("0.0.0.0", "::", "192.168.1.10", "equipo.example", ""):
        with pytest.raises(SoloEsteEquipo):
            crear_servidor(motor, host, 0)
        assert main(["--host", host, "--puerto", "0", "--sin-navegador"]) == 2
    assert "solo escucha en este equipo" in capsys.readouterr().err


def test_cada_respuesta_lleva_las_cabeceras_de_seguridad(demo):
    _, servidor = demo
    sesion = {ENCABEZADO_SESION: servidor.sesion}
    pedidos = [("GET", "/", {}, 200), ("GET", "/static/app.js", {}, 200), ("GET", "/static/estilos.css", {}, 200),
               ("GET", "/static/marca/icono.svg", {}, 200), ("GET", "/favicon.ico", {}, 200),
               ("GET", "/api/estado", {}, 200), ("GET", "/api/llaves", {}, 200), ("GET", "/no-existe", {}, 404),
               ("GET", "/api/estado", {"Host": "otro.example"}, 403), ("PUT", "/api/llaves/radicar", {}, 405),
               ("POST", "/api/no-existe", sesion, 404), ("GET", "/api/corridas/no-existe", {}, 404)]
    for metodo, ruta, encabezados, esperado in pedidos:
        estado, cabeceras, _ = _pedir(servidor, metodo, ruta, **encabezados)
        assert estado == esperado, ruta
        assert cabeceras["X-Content-Type-Options"] == "nosniff", ruta
        assert cabeceras["X-Frame-Options"] == "DENY", ruta
        assert cabeceras["Referrer-Policy"] == "no-referrer", ruta
        assert cabeceras["Cache-Control"] == "no-store", ruta
        assert cabeceras["Cross-Origin-Resource-Policy"] == "same-origin", ruta
        assert "frame-ancestors 'none'" in cabeceras["Content-Security-Policy"], ruta
        assert cabeceras["Server"] == "Demostracion", ruta
    csp = dict(parte.strip().split(" ", 1) for parte in _pedir(servidor, "GET", "/")[1]["Content-Security-Policy"].split(";")
               if " " in parte.strip())
    assert csp["default-src"] == "'none'" and csp["script-src"] == "'self'" and csp["style-src"] == "'self'"
    assert csp["connect-src"] == "'self'" and csp["base-uri"] == "'none'" and csp["form-action"] == "'none'"
    assert "script-src-attr" not in csp and "unsafe-eval" not in str(csp)


def test_un_pedido_que_no_sale_de_la_pagina_no_enciende_ni_cambia_nada(demo):
    motor, servidor = demo
    puerto = servidor.server_address[1]
    propio, sesion = f"http://127.0.0.1:{puerto}", servidor.sesion
    encender = "/api/llaves/radicar?activa=si"
    ataques = [
        {},
        {ENCABEZADO_SESION: "otra"},
        {ENCABEZADO_SESION: sesion, "Origin": "http://otro.example"},
        {ENCABEZADO_SESION: sesion, "Origin": "null"},
        {ENCABEZADO_SESION: sesion, "Origin": f"http://localhost:{puerto + 1}"},
        {ENCABEZADO_SESION: sesion, "Origin": f"https://127.0.0.1:{puerto}"},
        {ENCABEZADO_SESION: sesion, "Sec_Fetch_Site": "cross-site"},
        {ENCABEZADO_SESION: sesion, "Sec_Fetch_Site": "same-site"},
        {ENCABEZADO_SESION: sesion, "Sec_Fetch_Site": "none"},
        {ENCABEZADO_SESION: sesion, "Host": "otro.example"},
        {ENCABEZADO_SESION: sesion, "Host": f"127.0.0.1.otro.example:{puerto}"},
        {"Origin": propio, "Sec_Fetch_Site": "same-origin"},
        {"Content_Type": "text/plain", "Origin": "http://otro.example", "Sec_Fetch_Site": "cross-site"},
    ]
    for encabezados in ataques:
        for ruta in (encender, "/api/llaves/mover?activa=si", "/api/llaves/automatico?activa=si",
                     "/api/procesar/formulario-web", "/api/buzon/agregar"):
            estado, _, cuerpo = _pedir(servidor, "POST", ruta, b"", **encabezados)
            assert estado == 403 and json.loads(cuerpo) == {"error": "no permitido"}, (ruta, encabezados)
    for metodo in ("GET", "HEAD", "PUT", "DELETE", "OPTIONS"):
        estado, cabeceras, _ = _pedir(servidor, metodo, encender, **{ENCABEZADO_SESION: sesion})
        assert estado in (404, 405) and "Access-Control-Allow-Origin" not in cabeceras, metodo
    assert _encendidas(motor) == [] and not motor.corridas

    estado, _, cuerpo = _pedir(servidor, "POST", encender, b"", Origin=propio, Sec_Fetch_Site="same-origin",
                               **{ENCABEZADO_SESION: sesion})
    assert estado == 200 and json.loads(cuerpo)["radicar"]["activa"] and _encendidas(motor) == ["radicar"]
    assert _pedir(servidor, "POST", "/api/llaves/radicar?activa=no", b"", **{ENCABEZADO_SESION: sesion})[0] == 200
    assert _encendidas(motor) == []


def test_la_sesion_solo_la_recibe_la_pagina_y_cambia_en_cada_arranque(demo):
    motor, servidor = demo
    assert len(servidor.sesion) >= 43
    estado, _, pagina = _pedir(servidor, "GET", "/", Sec_Fetch_Site="none")
    assert estado == 200 and f'<meta name="sesion" content="{servidor.sesion}">' in pagina.decode()
    assert "__SESION__" in (ESTATICOS / "index.html").read_text(encoding="utf-8")
    assert _pedir(servidor, "GET", "/static/index.html")[0] == 404
    for encabezados in ({"Sec_Fetch_Site": "cross-site", "Sec_Fetch_Mode": "no-cors", "Sec_Fetch_Dest": "script"},
                        {"Sec_Fetch_Site": "cross-site", "Sec_Fetch_Mode": "navigate", "Sec_Fetch_Dest": "iframe"},
                        {"Sec_Fetch_Site": "same-site", "Sec_Fetch_Mode": "cors", "Sec_Fetch_Dest": "empty"},
                        {"Origin": "http://otro.example"}, {"Host": "otro.example"}):
        estado, _, cuerpo = _pedir(servidor, "GET", "/", **encabezados)
        assert estado == 403 and servidor.sesion.encode() not in cuerpo, encabezados
    assert _pedir(servidor, "GET", "/", Sec_Fetch_Site="cross-site", Sec_Fetch_Mode="navigate",
                  Sec_Fetch_Dest="document")[0] == 200
    for encabezados in ({"Sec_Fetch_Site": "cross-site"}, {"Sec_Fetch_Site": "same-site"},
                        {"Origin": "http://otro.example"}, {"Origin": "null"}, {"Host": "localhost.otro.example"}):
        assert _pedir(servidor, "GET", "/api/estado", **encabezados)[0] == 403, encabezados
        assert _pedir(servidor, "GET", "//api/estado", **encabezados)[0] == 403, encabezados
    otro = crear_servidor(motor, "127.0.0.1", 0)
    try:
        assert otro.sesion != servidor.sesion
    finally:
        otro.server_close()


def test_la_ruta_de_un_estatico_no_sale_de_su_carpeta(demo):
    _, servidor = demo
    assert (ESTATICOS.parent / "servidor.py").is_file()
    for ruta in ("/static/../servidor.py", "/static/../llaves.py", "/static/marca/../app.js", "/static/..",
                 "/static/marca/..", "/static/.%2e/servidor.py", "/static/..%2Fservidor.py", "/static/%2e%2e/servidor.py",
                 "/static/..\\servidor.py", "/static/index.html", "/static/marca", "/static/marca/"):
        estado, _, cuerpo = _pedir(servidor, "GET", ruta)
        assert estado == 404 and b"import" not in cuerpo, ruta
    assert _pedir(servidor, "GET", "/static/marca/icono.svg")[0] == 200


def test_los_pedidos_mal_formados_se_rechazan_sin_detalles(demo):
    _, servidor = demo
    sesion = {ENCABEZADO_SESION: servidor.sesion}
    assert _pedir(servidor, "GET", "/api/corridas/x/pagina?documento=a&numero=%C2%B2")[0] == 404
    for metodo in ("PUT", "DELETE", "PATCH", "OPTIONS", "TRACE", "HEAD"):
        estado, cabeceras, _ = _pedir(servidor, metodo, "/api/estado")
        assert estado == 405 and cabeceras["Allow"] == "GET, POST", metodo
    estado, cabeceras, cuerpo = _pedir(servidor, "INVENTADO", "/")
    assert estado == 501 and cabeceras["Content-Type"].startswith("application/json") and b"<" not in cuerpo
    for ruta in ("/api/corridas/..%2F..%2Fx", "/no-existe"):
        cuerpo = _pedir(servidor, "GET", ruta)[2]
        assert set(json.loads(cuerpo)) == {"error"} and b"Traceback" not in cuerpo and b"File " not in cuerpo
    assert _pedir(servidor, "POST", "/api/no-existe", b"x" * 100, **sesion)[0] == 404


def test_el_cuerpo_de_una_correccion_tiene_tope_y_tipo():
    cuerpos = {"grande": (json.dumps({"campo": "c", "valor": "x" * 5000}).encode(), "application/json", 413),
               "texto": (b'{"campo": "c", "valor": "x"}', "text/plain", 400),
               "profundo": (b"[" * 3000, "application/json", 400),
               "bien": (b'{"campo": "c", "valor": "x"}', "application/json", 200)}
    editados = []
    motor = SimpleNamespace(corrida=lambda i: SimpleNamespace(id=i, caso_id="caso"), radicaciones=SimpleNamespace(de=lambda _: None),
                            editar=lambda *a: editados.append(a), ediciones=SimpleNamespace(de=lambda _: {}),
                            ubicar=lambda *_: {})
    servidor = modulo.ThreadingHTTPServer(("127.0.0.1", 0), crear_manejador(motor, 0.9, False, None, "sesion-de-prueba"))
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    try:
        for nombre, (cuerpo, tipo, esperado) in cuerpos.items():
            estado, _, _ = _pedir(servidor, "POST", "/api/corridas/c1/campo", cuerpo, Content_Type=tipo,
                                  **{ENCABEZADO_SESION: "sesion-de-prueba"})
            assert estado == esperado, nombre
        assert editados == [("c1", "c", "x")]
        for ruta, encabezados in (("/api/corridas/c1/cita?pagina=abc", {}), ("/api/corridas/c1/cita?pagina=-1", {}),
                                  ("/api/corridas/c1/eventos", {"Last-Event-ID": "abc"})):
            estado, _, cuerpo = _pedir(servidor, "GET", ruta, **encabezados)
            assert estado == 400 and json.loads(cuerpo) == {"error": "pedido no válido"}, ruta
    finally:
        servidor.shutdown()
        servidor.server_close()


def test_las_paginas_de_un_documento_solo_salen_como_imagen_y_sin_guardarse(tmp_path):
    (tmp_path / "anexo-1.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
    (tmp_path / "anexo-1.html").write_text("<script>alert(1)</script>", encoding="utf-8")
    (tmp_path / "anexo-1.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg' onload='alert(1)'/>", encoding="utf-8")
    entrega = {"ruta": tmp_path / "anexo-1.png"}
    motor = SimpleNamespace(corrida=lambda i: SimpleNamespace(id=i), imagen=lambda *_: entrega["ruta"],
                            pagina=lambda *_: entrega["ruta"])
    servidor = modulo.ThreadingHTTPServer(("127.0.0.1", 0), crear_manejador(motor, 0.9, False, None, "sesion-de-prueba"))
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    try:
        for ruta in ("/api/corridas/c1/imagen/anexo-1.png", "/api/corridas/c1/pagina?documento=anexo&numero=1"):
            estado, cabeceras, cuerpo = _pedir(servidor, "GET", ruta)
            assert estado == 200 and cuerpo.startswith(b"\x89PNG") and cabeceras["Content-Type"] == "image/png"
            assert cabeceras["Cache-Control"] == "no-store" and cabeceras["X-Content-Type-Options"] == "nosniff"
            assert "sandbox" in cabeceras["Content-Security-Policy"] and "default-src 'none'" in cabeceras["Content-Security-Policy"]
        for otro in ("anexo-1.html", "anexo-1.svg"):
            entrega["ruta"] = tmp_path / otro
            for ruta in ("/api/corridas/c1/imagen/anexo-1.png", "/api/corridas/c1/pagina?documento=anexo&numero=1"):
                estado, cabeceras, cuerpo = _pedir(servidor, "GET", ruta)
                assert estado == 404 and b"alert" not in cuerpo and cabeceras["Content-Type"].startswith("application/json")
    finally:
        servidor.shutdown()
        servidor.server_close()


def test_una_conexion_que_no_envia_nada_se_cierra(monkeypatch):
    monkeypatch.setattr(modulo, "_SIN_DATOS_S", 0.3)
    servidor = modulo.ThreadingHTTPServer(("127.0.0.1", 0), crear_manejador(SimpleNamespace(), 0.9, False))
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    try:
        for inicio in (b"", b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\n", b"POST /api/x HTTP/1.1\r\nContent-Length: 10\r\n\r\n"):
            with socket.create_connection(servidor.server_address, timeout=5) as conexion:
                conexion.sendall(inicio)
                conexion.settimeout(3)
                try:
                    recibido = conexion.recv(65536)
                except TimeoutError:
                    pytest.fail("la conexión sigue abierta sin enviar nada")
                assert b"200 OK" not in recibido
    finally:
        servidor.shutdown()
        servidor.server_close()


_APP = (ESTATICOS / "app.js").read_text(encoding="utf-8")


def test_la_pagina_no_lleva_codigo_en_atributos_ni_en_enlaces():
    pagina = (ESTATICOS / "index.html").read_text(encoding="utf-8")
    for nombre, texto in (("app.js", _APP), ("index.html", pagina)):
        assert not re.search(r"""[\s"'`]on[a-z]+\s*=\s*["'`$\\]""", texto), nombre
        assert not re.search(r"javascript:|document\.write|\beval\(|new Function|\.outerHTML|insertAdjacentHTML|srcdoc", texto), nombre
    assert re.findall(r"<script\b[^>]*>", pagina) == ['<script src="/static/app.js">']
    assert "<style" not in pagina and "<iframe" not in pagina and " style=" not in pagina
    assert not re.search(r"""(?:src|href)=["'](?!/static/|/favicon\.ico)""", pagina)


def test_cada_accion_de_la_pagina_esta_en_la_lista_de_las_permitidas():
    permitidas = {tipo: set(re.findall(r"\w+", nombres))
                  for tipo, nombres in re.findall(r"^  (\w+): \{([^}]*)\},?$", _APP.split("const ACCIONES = {")[1].split("\n};")[0], re.M)}
    usadas = re.findall(r"""\bal\("(\w+)", "(\w+)\"""", _APP)
    assert len(usadas) > 70 and set(permitidas) == {"click", "input", "change", "keydown", "mousedown", "mousemove"}
    for tipo, accion in usadas:
        assert accion in permitidas[tipo], (tipo, accion)
        assert re.search(rf"^(?:async )?function {accion}\(", _APP, re.M), accion
    assert not {"ponerLlave", "api", "fetch", "eval"} & set().union(*permitidas.values())
    assert permitidas["mousemove"] == {"elegirMarcar"} and "error" not in permitidas


# Estos arman un texto que después se escapa al escribirlo en la página, o son el número de página que pone el servidor.
_SOLO_ARMAN_TEXTO = {"c.nombre", "l.firma.texto", "x.nombre", "x.correo", "a.tipo.nombre", "e.linea", "num.valor_mostrar",
                     "e.texto", "p.numero", "x.numero"}


def test_lo_que_llega_por_la_direccion_o_del_servidor_no_se_escribe_sin_escapar():
    assert """partes[0] === "caso" && /^[a-z0-9-]{1,80}$/.test(partes[1] || "")""" in _APP
    assert 'JSON.stringify([accion, ...datos])' in _APP and "esc(JSON.stringify(" in _APP
    assert re.search(r'headers: \{ \.\.\.opciones\.headers, "X-Sesion": SESION \}', _APP)
    assert 'href="${esc(/^https:\\/\\//.test(i.direccion) ? i.direccion : "#")}"' in _APP
    directos = set(re.findall(r"\$\{((?:\w+\.)+(?:error|asunto|nombre|remitente|cuerpo|extracto|texto|motivo|cita|valor|"
                              r"valor_mostrar|etiqueta|correo|titulo|justificacion|descripcion|rotulo|linea|numero|codigo))\}", _APP))
    assert directos <= _SOLO_ARMAN_TEXTO, directos - _SOLO_ARMAN_TEXTO
