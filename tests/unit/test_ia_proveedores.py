"""Cadena de proveedores de IA con los clientes oficiales contra un servidor local (datos ficticios)."""
from __future__ import annotations

import json
import threading
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from p2_apoyo import CATALOGO, KBMemoria, registrar

from radicacion.adaptadores.consumo_ia import consumo_del_hilo
from radicacion.adaptadores.ia_anthropic import IAAnthropic
from radicacion.adaptadores.ia_cadena import IACadena
from radicacion.adaptadores.ia_fabrica import construir_ia
from radicacion.adaptadores.ia_openai import IAOpenAI
from radicacion.config import Config
from radicacion.dominio.modelos import Fragmento, TipoDocumento
from radicacion.p2_analisis.herramientas import HerramientasCaso
from radicacion.p2_analisis.recuperacion import armar_contexto
from radicacion.p2_analisis.sugerencia import parsear, sugerir
from radicacion.p2_analisis.validacion import EntradaValidacion, Validador
from radicacion.puertos import RespuestaIAInutil
from radicacion.transversal.resiliencia import causa_de_falla

FRAGMENTO = Fragmento(id="f-real", solicitud_id="s", documento_id="d", documento_nombre="cedula.pdf", tipo_documento=TipoDocumento.ANEXO, orden=0, pagina=1,
                      texto="NUMERO 1.000.234.567 SEXO M")
RESPUESTA = json.dumps({"tipo_gestion": "medicina_laboral", "subtipo": None, "confianza": 0.9, "justificacion": "j",
                        "evidencias_clasificacion": [], "discrepancias": [],
                        "datos": [{"campo": "genero_afectado", "candidato": None, "valor": "M", "fragmento_id": "F1",
                                   "cita": "SEXO M"}]})


@pytest.fixture
def servidor():
    """Responde en orden lo que se le encargue (estado, cuerpo) y guarda lo que recibió."""
    class Manejador(BaseHTTPRequestHandler):
        def do_POST(self):
            cuerpo = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            s.recibidos.append((self.path, cuerpo))
            estado, respuesta = s.responder(cuerpo) if s.responder else s.respuestas.pop(0)
            datos = json.dumps(respuesta).encode()
            self.send_response(estado)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(datos)))
            self.end_headers()
            self.wfile.write(datos)

        def log_message(self, *_):
            pass

    s = ThreadingHTTPServer(("127.0.0.1", 0), Manejador)
    s.recibidos, s.respuestas, s.responder = [], [], None
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield s
    s.shutdown()
    s.server_close()


def _openai(servidor, **opciones):
    sdk = pytest.importorskip("openai")
    url = f"http://127.0.0.1:{servidor.server_port}/v1"
    return IAOpenAI("modelo-o", "clave", cliente=sdk.OpenAI(api_key="clave", base_url=url, max_retries=0), **opciones)


def _anthropic(servidor, **opciones):
    sdk = pytest.importorskip("anthropic")
    url = f"http://127.0.0.1:{servidor.server_port}"
    return IAAnthropic("modelo-a", "clave", cliente=sdk.Anthropic(api_key="clave", base_url=url, max_retries=0), **opciones)


def _de_openai(salida, estado="completed", detalle=None):
    return {"id": "r", "object": "response", "created_at": 1, "status": estado, "model": "modelo-o", "output": salida,
            "incomplete_details": detalle, "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
            "usage": {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120,
                      "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 5}}}


def _texto_openai(texto):
    return {"type": "message", "id": "m", "role": "assistant", "status": "completed",
            "content": [{"type": "output_text", "text": texto, "annotations": []}]}


def _de_anthropic(contenido, parada="end_turn"):
    return {"id": "m", "type": "message", "role": "assistant", "model": "modelo-a", "content": contenido,
            "stop_reason": parada, "stop_sequence": None,
            "usage": {"input_tokens": 10, "output_tokens": 20, "cache_read_input_tokens": 90,
                      "cache_creation_input_tokens": 0}}


def _leer(ia):
    herramientas = HerramientasCaso("s", [FRAGMENTO])
    return parsear(ia.generar_con_herramientas("sistema", "usuario", herramientas), [FRAGMENTO], reales=herramientas.real)


def _valida(sugerencia):
    dato, = sugerencia.datos
    assert (dato.campo, dato.valor, dato.evidencia.fragmento_id) == ("genero_afectado", "M", "f-real")


def test_openai_consulta_los_documentos_y_devuelve_los_datos(servidor):
    servidor.respuestas += [
        (200, _de_openai([{"type": "reasoning", "id": "rs", "summary": [], "encrypted_content": "cifrado"},
                          {"type": "function_call", "id": "fc", "call_id": "c1", "name": "leer",
                           "arguments": '{"documento": "D1"}', "status": "completed"}])),
        (200, _de_openai([_texto_openai(RESPUESTA)]))]
    consumo_del_hilo(reiniciar=True)
    _valida(_leer(_openai(servidor)))
    (ruta, primero), (_, segundo) = servidor.recibidos
    assert ruta == "/v1/responses" and primero["tool_choice"] == "required" and primero["store"] is False
    assert "temperature" not in primero and primero["text"]["format"]["strict"] is True
    assert [x.get("type") for x in segundo["input"]] == [None, "reasoning", "function_call", "function_call_output"]
    assert segundo["input"][1]["encrypted_content"] == "cifrado" and "SEXO M" in segundo["input"][-1]["output"]
    assert consumo_del_hilo() == {"llamadas": 2, "entrada": 200, "salida": 40, "razonamiento": 10}


def test_anthropic_consulta_los_documentos_y_devuelve_los_datos(servidor):
    servidor.respuestas += [
        (200, _de_anthropic([{"type": "thinking", "thinking": "", "signature": "firma"},
                             {"type": "tool_use", "id": "t1", "name": "leer", "input": {"documento": "D1"}},
                             {"type": "tool_use", "id": "t2", "name": "buscar", "input": {"consulta": "sexo"}}], "tool_use")),
        (200, _de_anthropic([{"type": "text", "text": RESPUESTA}]))]
    consumo_del_hilo(reiniciar=True)
    _valida(_leer(_anthropic(servidor)))
    (ruta, primero), (_, segundo) = servidor.recibidos
    assert ruta == "/v1/messages" and primero["tool_choice"] == {"type": "auto"}
    assert not {"temperature", "top_p", "top_k", "thinking"} & set(primero)
    assert primero["output_config"]["format"]["type"] == "json_schema"
    asistente, resultados = segundo["messages"][1:]
    assert asistente["content"][0]["signature"] == "firma"
    assert [r["tool_use_id"] for r in resultados["content"]] == ["t1", "t2"]
    assert consumo_del_hilo()["entrada"] == 200


@pytest.mark.parametrize("crear,pide,responde", [
    (_openai, lambda: _de_openai([{"type": "function_call", "id": "fc", "call_id": "c", "name": "buscar",
                                   "arguments": "no es json", "status": "completed"}]),
     lambda: _de_openai([_texto_openai(RESPUESTA)])),
    (_anthropic, lambda: _de_anthropic([{"type": "tool_use", "id": "t", "name": "buscar", "input": {}}], "tool_use"),
     lambda: _de_anthropic([{"type": "text", "text": RESPUESTA}]))])
def test_si_no_deja_de_consultar_se_le_pide_la_respuesta(servidor, crear, pide, responde):
    servidor.respuestas += [(200, pide()), (200, pide()), (200, responde())]
    herramientas = HerramientasCaso("s", [FRAGMENTO])
    assert crear(servidor).generar_con_herramientas("s", "u", herramientas, max_llamadas=2) == RESPUESTA
    ultimo = servidor.recibidos[-1][1]
    assert ultimo["tool_choice"] in ("none", {"type": "none"}) and "Se agotaron" in json.dumps(ultimo)


@pytest.mark.parametrize("crear,cuerpo", [
    (_openai, _de_openai([], "incomplete", {"reason": "max_output_tokens"})),
    (_anthropic, _de_anthropic([], "refusal")), (_anthropic, _de_anthropic([], "max_tokens"))])
def test_una_respuesta_vacia_se_reporta(servidor, crear, cuerpo):
    servidor.respuestas.append((200, cuerpo))
    with pytest.raises(RespuestaIAInutil):
        crear(servidor).generar("s", "u")


@pytest.mark.parametrize("estado,causa", [(400, "pedido_rechazado"), (401, "clave_rechazada"), (404, "modelo_no_disponible"),
                                          (429, "sin_cupo"), (500, "servicio_caido")])
@pytest.mark.parametrize("crear", [_openai, _anthropic])
def test_la_causa_de_la_falla_se_reconoce(servidor, crear, estado, causa):
    servidor.respuestas.append((estado, {"error": {"type": "e", "message": "m"}}))
    with pytest.raises(Exception) as falla:
        crear(servidor).generar("s", "u")
    assert causa_de_falla(falla.value) == causa


@pytest.mark.parametrize("crear", [_openai, _anthropic])
def test_sin_conexion_se_reconoce(servidor, crear):
    ia = crear(servidor)
    servidor.shutdown()
    servidor.server_close()
    with pytest.raises(Exception) as falla:
        ia.generar("s", "u")
    assert causa_de_falla(falla.value) == "sin_conexion"


class _IA:
    def __init__(self, nombre, respuesta):
        self.nombre, self.respuesta, self.llamadas = nombre, respuesta, 0

    def generar_con_herramientas(self, *_):
        self.llamadas += 1
        if isinstance(self.respuesta, Exception):
            raise self.respuesta
        return self.respuesta

    def con_semilla(self, _):
        return self


def test_la_cadena_sigue_con_el_siguiente_si_falla_o_no_entrega_json():
    caida, muda, buena, sobra = _IA("a", ConnectionError()), _IA("b", "no puedo"), _IA("c", RESPUESTA), _IA("d", RESPUESTA)
    cadena = IACadena([caida, muda, buena, sobra])
    assert cadena.nombre == "a,b,c,d"
    assert cadena.con_semilla(1).generar_con_herramientas("s", "u", None) == RESPUESTA
    assert [x.llamadas for x in (caida, muda, buena, sobra)] == [1, 1, 1, 0]


def test_si_toda_la_cadena_falla_se_conoce_la_ultima_causa():
    with pytest.raises(RespuestaIAInutil):
        IACadena([_IA("a", ConnectionError()), _IA("b", "no puedo")]).generar_con_herramientas("s", "u", None)


def test_la_fabrica_respeta_el_orden(tmp_path):
    cfg = Config(_env_file=None, dir_datos=tmp_path, proveedor_ia=" Vertex, openai ,anthropic,openai", proyecto_gcp="p",
                 openai_api_key="o", anthropic_api_key="a")
    assert cfg.cadena_ia == ("vertex", "openai", "anthropic") and cfg.ia_configurada
    assert construir_ia(cfg).nombre == "gemini,openai,anthropic"


def test_un_proveedor_desconocido_o_sin_clave_no_arranca(monkeypatch, tmp_path):
    for variable in ("ANTHROPIC_API_KEY", "RAD_ANTHROPIC_API_KEY"):
        monkeypatch.delenv(variable, raising=False)
    for valor in ("claude", "", "simulado,openai"):
        with pytest.raises(ValueError, match="RAD_PROVEEDOR_IA"):
            Config(_env_file=None, proveedor_ia=valor)
    cfg = Config(_env_file=None, dir_datos=tmp_path, proveedor_ia="anthropic")
    assert not cfg.ia_configurada
    with pytest.raises(ValueError, match="ANTHROPIC_API_KEY"):
        construir_ia(cfg)


def test_un_correo_con_dieciseis_anexos_conserva_los_datos_de_la_cedula(servidor):
    kb = KBMemoria()
    anexos = [f"Historia clínica, hoja {i}. Control por ortopedia." for i in range(1, 16)]
    cedula = "REPUBLICA DE COLOMBIA NUMERO 1.000.234.567 PRUEBA SINTETICA ANA 1.72 O+ M ESTATURA G.S. RH SEXO"
    sid = registrar(kb, ["Remito soportes del trabajador para calificación de origen."] + anexos[:9] + [cedula] + anexos[9:])
    fragmento = next(f for f in kb.fragmentos(sid) if "SEXO" in f.texto)
    respuesta = {"tipo_gestion": "Medicina Laboral", "confianza": "0,9", "observaciones": "clave que nadie pidió",
                 "datos": [{"campo": "documento_afectado", "valor": 1000234567, "fragmento_id": fragmento.id,
                            "cita": "NUMERO 1.000.234.567", "confianza": 0.99},
                           {"campo": "genero_afectado", "valor": "M", "fragmento_id": fragmento.id, "cita": "M"}]}

    def responder(cuerpo):
        if len(cuerpo["messages"]) == 1:
            return 200, _de_anthropic([{"type": "tool_use", "id": "t", "name": "buscar", "input": {"consulta": "sexo"}}],
                                      "tool_use")
        assert "ESTATURA" in json.dumps(cuerpo["messages"][-1])
        return 200, _de_anthropic([{"type": "text", "text": json.dumps(respuesta)}])

    servidor.responder = responder
    sugerencia = sugerir(_anthropic(servidor), armar_contexto(kb, sid, CATALOGO, Config()), CATALOGO, votos=3)
    resultado = Validador(kb, CATALOGO, None, hoy=date(2026, 12, 2)).validar(
        EntradaValidacion(solicitud_id=sid, sugerencia=sugerencia, datos_p1=[], lectura_completa=True))
    valores = {c.campo: c.valor for c in resultado.campos}
    assert (valores["documento_afectado"], valores["genero_afectado"]) == ("1000234567", "HOMBRE")
