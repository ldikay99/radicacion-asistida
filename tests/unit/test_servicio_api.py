"""El servicio por fuera: recibir, seguir en vivo, reprocesar, entregar y quién puede ver qué."""
from __future__ import annotations

import hashlib
import io
import json
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from radicacion.app.contenedor import ConfiguracionIncompleta
from radicacion.config import Config
from radicacion.servicio.api import Servicio, ServicioMalConfigurado, crear_api
from radicacion.servicio.entregas import MAX_INTENTOS, DestinoInvalido, firmar
from radicacion.servicio.solicitudes import _ruta, nombre_de_archivo
from radicacion.transversal import avance

LLAVE = "llave-de-firma-de-prueba-0123456789"
CORREO = b"From: a@empresa.example\r\nSubject: Prueba\r\n\r\nBuenos dias\r\n"


class _Falso:
    """Procesamiento de mentira: cuenta las veces que corre y deja un resultado por trabajo."""

    def __init__(self) -> None:
        self.veces, self.resultados, self.seguir = Counter(), {}, threading.Event()
        self.seguir.set()

    def atender(self, trabajo) -> None:
        self.veces[trabajo.clave] += 1
        avance.emitir("pagina", pagina=1, texto="línea\nuno")
        while not self.seguir.wait(0.01):
            avance.emitir("espera")

    def publicar(self, trabajo) -> None:
        self.resultados[trabajo.id] = {"decision": "revision", "corrida": self.veces[trabajo.clave]}

    def resultado(self, trabajo):
        return self.resultados.get(trabajo.id)

    def olvidar(self, trabajo_id) -> None:
        self.resultados.pop(trabajo_id, None)

    def limpiar(self, vigente) -> None:
        self.vigente = vigente


TODOS_LOS_FLUJOS = "medicina_laboral,pqrd,tutela,ente_control,notificacion_judicial,denuncia"


def _cfg(tmp_path, **cambios) -> Config:
    return Config(dir_datos=tmp_path / "datos", proveedor_ocr="simulado", proveedor_ia="simulado", **cambios)


@pytest.fixture()
def api(servicio_en, tmp_path):
    cfg = _cfg(tmp_path, servicio_claves={n: hashlib.sha256(f"clave-{n}".encode()).hexdigest() for n in ("a", "b")})
    falso = _Falso()
    servicio = Servicio(cfg, procesador=falso)
    with TestClient(crear_api(cfg, servicio), headers={"Authorization": "Bearer clave-a"}) as cliente:
        yield cliente, falso, servicio


def _enviar(cliente, contenido=CORREO, **opciones) -> httpx.Response:
    return cliente.post("/v1/solicitudes", files={"mensaje": ("m.eml", contenido)}, **opciones)


def _hasta_el_fin(cliente, trabajo: str) -> list[dict]:
    texto = cliente.get(f"/v1/trabajos/{trabajo}/eventos").text
    return [dict(linea.split(": ", 1) for linea in bloque.splitlines()) for bloque in texto.strip().split("\n\n")]


def test_lo_mismo_enviado_muchas_veces_se_procesa_una_vez(api):
    cliente, falso, _ = api
    falso.seguir.clear()
    with ThreadPoolExecutor(20) as hilos:
        respuestas = list(hilos.map(lambda _: _enviar(cliente), range(40)))
    cuerpos = [r.json() for r in respuestas]
    assert {r.status_code for r in respuestas} == {202} and len({c["trabajo"] for c in cuerpos}) == 1
    assert sum(c["nuevo"] for c in cuerpos) == 1
    falso.seguir.set()
    _hasta_el_fin(cliente, cuerpos[0]["trabajo"])
    repetida = _enviar(cliente)
    assert repetida.status_code == 200 and not repetida.json()["nuevo"] and set(falso.veces.values()) == {1}


def test_reprocesar_repetido_es_un_solo_proceso_y_el_resultado_anterior_sigue_visible(api):
    cliente, falso, _ = api
    primera = _enviar(cliente).json()
    _hasta_el_fin(cliente, primera["trabajo"])
    ruta = f"/v1/solicitudes/{primera['solicitud']}"
    falso.seguir.clear()
    with ThreadPoolExecutor(10) as hilos:
        pedidos = list(hilos.map(lambda _: cliente.post(f"{ruta}/reprocesar", json={"despues_de": primera["trabajo"]}).json(),
                                 range(20)))
    assert len({p["trabajo"] for p in pedidos}) == 1 and pedidos[0]["trabajo"] != primera["trabajo"]
    assert cliente.get(f"{ruta}/resultado").json()["trabajo"] == primera["trabajo"]
    falso.seguir.set()
    _hasta_el_fin(cliente, pedidos[0]["trabajo"])
    assert cliente.get(f"{ruta}/resultado").json()["resultado"]["corrida"] == 2


def test_el_mismo_identificador_con_otro_contenido_reemplaza_lo_que_estaba_en_curso(api):
    cliente, falso, _ = api
    falso.seguir.clear()
    clave = {"Idempotency-Key": "correo-1"}
    uno, otro = _enviar(cliente, headers=clave).json(), _enviar(cliente, CORREO + b"mas", headers=clave).json()
    assert uno["solicitud"] == otro["solicitud"] and uno["trabajo"] != otro["trabajo"]
    assert cliente.get(f"/v1/trabajos/{uno['trabajo']}").json()["estado"] == "reemplazado"
    falso.seguir.set()
    _hasta_el_fin(cliente, otro["trabajo"])
    assert cliente.get(f"/v1/solicitudes/{otro['solicitud']}").json()["trabajo"] == otro["trabajo"]


def test_el_avance_se_puede_retomar_desde_el_ultimo_evento(api):
    cliente, _, _ = api
    trabajo = _enviar(cliente).json()["trabajo"]
    eventos = _hasta_el_fin(cliente, trabajo)
    assert [e["event"] for e in eventos] == ["inicio", "pagina", "fin"]
    assert json.loads(eventos[1]["data"])["texto"] == "línea\nuno" and json.loads(eventos[2]["data"])["estado"] == "terminado"
    resto = cliente.get(f"/v1/trabajos/{trabajo}/eventos", headers={"Last-Event-ID": eventos[1]["id"]}).text
    assert "event: pagina" not in resto and "event: fin" in resto


def test_cada_sistema_solo_ve_lo_suyo(api):
    cliente, _, _ = api
    propia = _enviar(cliente).json()
    ajeno = {"Authorization": "Bearer clave-b"}
    for ruta in (f"/v1/solicitudes/{propia['solicitud']}", f"/v1/solicitudes/{propia['solicitud']}/resultado",
                 f"/v1/trabajos/{propia['trabajo']}", f"/v1/trabajos/{propia['trabajo']}/eventos"):
        assert cliente.get(ruta, headers=ajeno).status_code == 404
        assert cliente.get(ruta, headers={"Authorization": "Bearer otra"}).status_code == 401
    assert cliente.post(f"/v1/trabajos/{propia['trabajo']}/cancelar", headers=ajeno).status_code == 404
    assert _enviar(cliente, headers=ajeno).json()["solicitud"] != propia["solicitud"]
    assert cliente.get("/salud", headers={"Authorization": ""}).json() == {"estado": "disponible"}


def test_lo_que_no_se_puede_procesar_se_rechaza_con_su_motivo(api):
    cliente, falso, servicio = api
    datos = {"datos": json.dumps({"asunto": "x"})}
    assert cliente.post("/v1/solicitudes", data={"prioridad": "persona"}).status_code == 422
    assert _enviar(cliente, data=datos).status_code == 422
    malo = cliente.post("/v1/solicitudes", data={"datos": json.dumps({"canal": "fax", "secreto": "123456"})})
    assert malo.status_code == 422 and "123456" not in malo.text
    for interno in ("reclasificacion_pqrd", "hilo_cerrado_sin_radicar"):
        datos_internos = {"datos": json.dumps({"canal": interno, "asunto": "x", "cuerpo": "Solicito calificación."})}
        assert cliente.post("/v1/solicitudes", data=datos_internos).status_code == 422
    assert cliente.post("/v1/solicitudes", data={**datos, "destino": "http://169.254.169.254/"}).status_code == 422
    assert not falso.veces


def test_una_peticion_demasiado_grande_se_corta(tmp_path):
    cfg = _cfg(tmp_path, tamano_maximo_total_mb=1)
    with TestClient(crear_api(cfg, Servicio(cfg, procesador=_Falso()))) as cliente:
        assert _enviar(cliente, b"x" * (2 * 1024 * 1024)).status_code == 413

        def por_partes():
            for _ in range(40):
                yield b"x" * 65536
        assert cliente.post("/v1/solicitudes", content=por_partes(),
                            headers={"Content-Type": "multipart/form-data; boundary=z"}).status_code in (400, 413)


def test_cancelar_detiene_el_trabajo(api):
    cliente, falso, _ = api
    falso.seguir.clear()
    trabajo = _enviar(cliente).json()["trabajo"]
    assert cliente.post(f"/v1/trabajos/{trabajo}/cancelar").json()["estado"] == "cancelado"
    assert json.loads(_hasta_el_fin(cliente, trabajo)[-1]["data"])["estado"] == "cancelado"
    assert trabajo not in falso.resultados


def _con_destino(tmp_path, responder, **cambios) -> Servicio:
    cfg = _cfg(tmp_path, servicio_destinos={"gestor": "https://gestor.example/resultados"},
               servicio_llave_firma=SecretStr(LLAVE), **cambios)
    return Servicio(cfg, procesador=_Falso(), http=httpx.Client(transport=httpx.MockTransport(responder)))


def _procesar(servicio: Servicio) -> str:
    recibida = servicio.solicitudes.guardar("local", mensaje=io.BytesIO(CORREO), datos=None, anexos=[], id_externo=None, destino="gestor")
    trabajo, _ = servicio.gestor.solicitar(recibida.id, recibida.huella)
    assert servicio.gestor.esperar(trabajo.id, 10).estado.value == "terminado"
    return trabajo.id


def test_el_resultado_se_entrega_firmado_y_se_reintenta(servicio_en, tmp_path):
    recibidos, codigos = [], [503, 302, 200]

    def responder(peticion: httpx.Request) -> httpx.Response:
        recibidos.append(peticion)
        return httpx.Response(codigos[len(recibidos) - 1], headers={"Location": "http://interno.example/"})
    servicio = _con_destino(tmp_path, responder)
    trabajo = _procesar(servicio)
    hora = [time.time()]
    servicio.entregas._reloj = lambda: hora[0]
    for intentos in (1, 2, 3):
        assert servicio.entregas.entregar_una() and len(recibidos) == intentos
        assert not servicio.entregas.entregar_una()
        hora[0] += 3600
    assert servicio._entregas.estado(trabajo) == "entregada" and not servicio.entregas.entregar_una()
    assert {str(p.url) for p in recibidos} == {"https://gestor.example/resultados"}
    ultimo = recibidos[-1]
    assert ultimo.headers["X-Radicacion-Firma"] == firmar(LLAVE.encode(), ultimo.headers["X-Radicacion-Momento"], ultimo.content)
    assert json.loads(ultimo.content)["resultado"]["decision"] == "revision"
    assert {p.headers["X-Radicacion-Entrega"] for p in recibidos} == {trabajo}
    servicio.detener()


def test_un_destino_caido_se_abandona_con_aviso(tmp_path, caplog):
    def caido(_):
        raise httpx.ConnectError("x")
    servicio = _con_destino(tmp_path, caido)
    trabajo = _procesar(servicio)
    hora = [time.time()]
    servicio.entregas._reloj = lambda: hora[0]
    for _ in range(MAX_INTENTOS):
        assert servicio.entregas.entregar_una()
        hora[0] += 7200
    assert servicio._entregas.estado(trabajo) == "agotada" and not servicio.entregas.entregar_una()
    assert any(getattr(r, "alerta", "") == "RAD-SERVICIO-ENTREGA-AGOTADA" for r in caplog.records)
    servicio.detener()


def test_reenviar_lo_mismo_conserva_la_fecha_y_el_destino(servicio_en, tmp_path):
    servicio = _con_destino(tmp_path, lambda _: httpx.Response(200))
    primera, _ = [servicio.solicitudes.guardar("local", mensaje=io.BytesIO(CORREO), datos=None, anexos=[], id_externo=None,
                                               destino=destino) for destino in ("gestor", None)]
    vigente = servicio.solicitudes.obtener(primera.id)
    assert (vigente.recibida_en, vigente.destino) == (primera.recibida_en, "gestor")
    servicio.detener()


def test_solo_se_limpian_las_corridas_que_nadie_atiende(tmp_path):
    servicio = Servicio(_cfg(tmp_path))
    corridas = tmp_path / "datos/servicio/corridas"
    for nombre in ("viva-1", "cortada-2"):
        (corridas / nombre).mkdir()
    servicio.procesador.limpiar(lambda t: t == "viva")
    assert [c.name for c in corridas.iterdir()] == ["viva-1"]
    servicio.detener()


def test_la_purga_borra_lo_viejo_y_deja_lo_que_esta_en_uso(servicio_en, tmp_path):
    servicio = _con_destino(tmp_path, lambda _: httpx.Response(200))
    trabajo = _procesar(servicio)
    servicio.purgar()
    assert servicio.registro.trabajo(trabajo)
    servicio.cfg.servicio_retencion_dias = -1
    recibida = servicio.solicitudes.obtener(servicio.registro.trabajo(trabajo).clave)
    assert servicio.solicitudes._archivos.existe(_ruta(recibida))
    servicio.purgar()
    assert servicio.registro.trabajo(trabajo) is None and servicio.solicitudes.obtener(recibida.id) is None
    assert servicio.registro.eventos(trabajo) == [] and not servicio.solicitudes._archivos.existe(_ruta(recibida))
    servicio.detener()


@pytest.mark.parametrize("cambios, error", [
    ({"ambiente": "prd"}, ConfiguracionIncompleta),
    ({"servicio_claves": {"a": "clave-en-claro"}}, ServicioMalConfigurado),
    ({"servicio_destinos": {"g": "https://g.example/"}}, ServicioMalConfigurado),
    ({"ambiente": "dev", "servicio_claves": {"a": "0" * 64}, "servicio_registro": "firestore"}, ServicioMalConfigurado),
    ({"servicio_destinos": {"g": "ftp://g.example/"}}, DestinoInvalido),
    ({"servicio_destinos": {"g": "https://u:c@g.example/"}}, DestinoInvalido),
])
def test_no_arranca_con_una_configuracion_insegura(tmp_path, cambios, error):
    with pytest.raises(error):
        Servicio(_cfg(tmp_path, **cambios), procesador=_Falso())


def test_fuera_de_local_exige_al_arrancar_lo_que_usa_al_atender(tmp_path):
    base = {"ambiente": "dev", "dir_datos": tmp_path / "datos", "servicio_claves": {"a": "0" * 64}}
    with pytest.raises(ConfiguracionIncompleta, match="RAD_PROVEEDOR_OCR"):
        Servicio(Config(**base, proveedor_ocr="simulado", proveedor_ia="gemini"), procesador=_Falso())
    with pytest.raises(ConfiguracionIncompleta, match="RAD_PROVEEDOR_IA"):
        Servicio(Config(**base, proveedor_ocr="tesseract", proveedor_ia="simulado"), procesador=_Falso())
    with pytest.raises(ConfiguracionIncompleta, match="RAD_SGDEA_URL"):
        Servicio(Config(**base, proveedor_ocr="tesseract", proveedor_ia="gemini", proyecto_gcp="proyecto-sintetico"),
                 procesador=_Falso())


@pytest.mark.parametrize("recibido, limpio", [
    ("../../etc/passwd", "passwd"), ("C:\\x\\dictamen.pdf", "dictamen.pdf"), ("a\x00b\n.pdf", "ab.pdf"), ("..", "anexo"),
    (None, "anexo"), ("ñ" * 200 + ".pdf", "ñ" * 73 + ".pdf"),
])
def test_nombres_de_anexo_seguros(recibido, limpio):
    assert nombre_de_archivo(recibido) == limpio


def test_de_punta_a_punta_con_la_lectura_y_el_analisis_reales(servicio_en, tmp_path):
    """Dos solicitudes a la vez, cada una con su anexo: cada resultado trae lo suyo y ninguna se radica."""
    cfg = _cfg(tmp_path, flujos_activos=TODOS_LOS_FLUJOS)
    with TestClient(crear_api(cfg)) as cliente:
        def recibir(n: int) -> dict:
            datos = {"canal": "formulario_web", "asunto": "Calificación", "cuerpo": "Solicito la calificación de PCL.",
                     "campos": {"documento": f"100000001{n}", "nombre": "Luisa Sintética Uno"}}
            return cliente.post("/v1/solicitudes", data={"datos": json.dumps(datos)},
                                files=[("anexos", ("soporte.txt", f"Siniestro No. 60000001{n}".encode()))]).json()
        pedidos = [recibir(n) for n in (1, 2)]
        for n, pedido in enumerate(pedidos, start=1):
            eventos = _hasta_el_fin(cliente, pedido["trabajo"])
            paginas = [json.loads(e["data"])["texto"] for e in eventos if e["event"] == "pagina"]
            assert paginas[-1] == f"Siniestro No. 60000001{n}" and len(paginas) == 2 and paginas[0].startswith("Asunto: ")
            contenido = cliente.get(f"/v1/solicitudes/{pedido['solicitud']}/resultado").json()
            r = contenido["resultado"]
            assert contenido["estado"] == "terminado" and [a["nombre"] for a in r["anexos"]] == ["soporte.txt"]
            assert r["decision"] in ("automatica", "revision") and "asignacion_automatica_desactivada" not in r["motivos_revision"]
            otro = str(60124875) + str(3 - n)
            assert otro not in json.dumps(r) and r["campos"]
        assert not list((tmp_path / "datos/servicio/corridas").iterdir())


def test_un_correo_que_no_se_puede_procesar_dice_por_que(tmp_path):
    cfg = _cfg(tmp_path)
    anidado = b"From: a@empresa.example\r\nMIME-Version: 1.0\r\n" + b"".join(
        b"Content-Type: multipart/mixed; boundary=b%d\r\n\r\n--b%d\r\n" % (k, k) for k in range(80)) + b"\r\nfin\r\n"
    with TestClient(crear_api(cfg)) as cliente:
        fin = json.loads(_hasta_el_fin(cliente, _enviar(cliente, anidado).json()["trabajo"])[-1]["data"])
    assert (fin["estado"], fin["error"]) == ("fallido", "mime_demasiado_profundo")


def test_pedir_el_envio_de_algo_ya_procesado_tambien_lo_entrega(servicio_en, tmp_path):
    servicio = _con_destino(tmp_path, lambda _: httpx.Response(200))
    envios = []
    for destino in (None, "gestor"):
        recibida = servicio.solicitudes.guardar("local", mensaje=io.BytesIO(CORREO), datos=None, anexos=[], id_externo=None,
                                                destino=destino)
        trabajo, _ = servicio.gestor.solicitar(recibida.id, recibida.huella)
        servicio.gestor.esperar(trabajo.id, 10)
        envios.append((trabajo.id, servicio.entregas.entregar_una(), servicio._entregas.estado(trabajo.id)))
    assert envios == [(trabajo.id, False, None), (trabajo.id, True, "entregada")]
    servicio.detener()


def test_otra_instancia_muestra_el_avance_y_el_resultado_de_la_que_procesa(servicio_en, tmp_path):
    cfg = _cfg(tmp_path)
    falso = _Falso()
    falso.seguir.clear()
    una, otra = Servicio(cfg, procesador=falso), Servicio(cfg, procesador=falso)
    otra.gestor.detener()
    otra.gestor._detenido.clear()
    with TestClient(crear_api(cfg, una)) as a, TestClient(crear_api(cfg, otra)) as b:
        pedido = _enviar(a).json()
        assert _enviar(b).json()["trabajo"] == pedido["trabajo"]
        threading.Timer(0.3, falso.seguir.set).start()
        eventos = [e["event"] for e in _hasta_el_fin(b, pedido["trabajo"])]
        assert eventos[:2] == ["inicio", "pagina"] and eventos[-1] == "fin" and set(falso.veces.values()) == {1}
        assert b.get(f"/v1/solicitudes/{pedido['solicitud']}/resultado").json()["resultado"]["corrida"] == 1


def test_los_trabajos_comparten_la_ia_y_los_indices_de_historicos(tmp_path, monkeypatch):
    from radicacion.app import contenedor
    from radicacion.servicio.procesador import Procesador

    armados, recibidos = [], []

    class Corte(Exception):
        pass

    def construir(cfg, fuente, compartidos=None):
        recibidos.append(compartidos)
        raise Corte

    monkeypatch.setattr(contenedor, "construir_fuente_institucional", lambda cfg: object())
    monkeypatch.setattr(contenedor, "componentes_compartidos", lambda cfg: armados.append(1) or {"ia": object()})
    monkeypatch.setattr(contenedor, "construir_propuesta", construir)
    procesador = Procesador(_cfg(tmp_path), None, None, tmp_path)
    for n in range(2):
        with pytest.raises(Corte):
            procesador._procesar(tmp_path / f"corrida{n}")
    assert armados == [1] and recibidos[0] is recibidos[1] and "ia" in recibidos[0]


@pytest.mark.parametrize("canal", ["formulario_web", "ventanilla", "otro"])
def test_un_canal_de_un_flujo_no_activo_se_rechaza_sin_guardarse(tmp_path, canal):
    datos = {"datos": json.dumps({"canal": canal, "asunto": "x", "cuerpo": "Solicito calificación."})}
    falso = _Falso()
    with TestClient(crear_api(_cfg(tmp_path), Servicio(_cfg(tmp_path), procesador=falso))) as cliente:
        rechazada = cliente.post("/v1/solicitudes", data=datos)
        correo = _enviar(cliente)
    assert rechazada.status_code == 403 and rechazada.json()["detail"].startswith("flujo no activo")
    assert correo.status_code == 202 and sum(falso.veces.values()) <= 1
    todos = _cfg(tmp_path / "todos", flujos_activos=TODOS_LOS_FLUJOS)
    with TestClient(crear_api(todos, Servicio(todos, procesador=_Falso()))) as cliente:
        assert cliente.post("/v1/solicitudes", data=datos).status_code == 202
