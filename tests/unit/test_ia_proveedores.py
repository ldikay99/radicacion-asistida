"""IA de producción: Gemini en Vertex AI con la identidad de la máquina (datos ficticios, sin red)."""
from __future__ import annotations

import json
from datetime import date
from types import SimpleNamespace

import pytest
from p2_apoyo import CATALOGO, KBMemoria, registrar

from radicacion.adaptadores.cliente_genai import crear_cliente
from radicacion.adaptadores.ia_fabrica import construir_ia
from radicacion.adaptadores.ia_gemini import IAGemini
from radicacion.adaptadores.protegidos import IAProtegida
from radicacion.config import Config
from radicacion.p2_analisis.recuperacion import armar_contexto
from radicacion.p2_analisis.sugerencia import sugerir
from radicacion.p2_analisis.validacion import EntradaValidacion, Validador
from radicacion.transversal.resiliencia import causa_de_falla


class _GenAI:
    def __init__(self):
        self.pedidos = []
        self.Client = lambda **opciones: self.pedidos.append(opciones) or SimpleNamespace(opciones=opciones)


def test_el_cliente_va_a_vertex_con_la_identidad_de_la_maquina():
    genai = _GenAI()
    crear_cliente(genai, proyecto="p", region="global", http_options="h")
    assert genai.pedidos == [{"vertexai": True, "project": "p", "location": "global", "http_options": "h"}]


def test_gemini_y_sus_variantes_comparten_el_cliente_de_vertex():
    genai, tipos = _GenAI(), SimpleNamespace(HttpOptions=lambda **o: o)
    ia = IAGemini("modelo", "p", "us-east1", timeout_s=12)
    cliente = ia._obtener_cliente(genai, tipos)
    assert ia.con_semilla(1)._cliente is cliente
    assert genai.pedidos == [{"vertexai": True, "project": "p", "location": "us-east1",
                              "http_options": {"timeout": 12000}}]


def test_los_casos_comparten_un_cliente_por_proceso_y_configuracion():
    genai, tipos = _GenAI(), SimpleNamespace(HttpOptions=lambda **o: o)
    una, otra = IAGemini("modelo", "p", "us-east1", timeout_s=12), IAGemini("modelo", "p", "us-east1", timeout_s=12)
    assert una._obtener_cliente(genai, tipos) is otra._obtener_cliente(genai, tipos)
    assert IAGemini("modelo", "p", "global", timeout_s=12)._obtener_cliente(genai, tipos) is not una._cliente
    assert len(genai.pedidos) == 2


@pytest.mark.parametrize("valor", ["gemini", " Vertex "])
def test_la_fabrica_arma_gemini_en_vertex(tmp_path, valor):
    pytest.importorskip("google.genai")
    cfg = Config(_env_file=None, dir_datos=tmp_path, proveedor_ia=valor, proyecto_gcp="p", region_gcp="global")
    assert cfg.proveedor_ia == "gemini" and cfg.ia_configurada
    ia = construir_ia(cfg)
    assert isinstance(ia, IAProtegida) and ia.nombre == "gemini"
    assert (ia._ia._proyecto, ia._ia._region, ia._circuito.nombre) == ("p", "global", "ia")


def test_un_proveedor_desconocido_o_sin_proyecto_no_arranca(monkeypatch, tmp_path):
    monkeypatch.delenv("RAD_PROYECTO_GCP", raising=False)
    for valor in ("otro", "", "simulado,gemini", "vertex,gemini"):
        with pytest.raises(ValueError, match="RAD_PROVEEDOR_IA"):
            Config(_env_file=None, proveedor_ia=valor)
    cfg = Config(_env_file=None, dir_datos=tmp_path, proveedor_ia="gemini")
    assert not cfg.ia_configurada
    with pytest.raises(ValueError, match="RAD_PROYECTO_GCP"):
        construir_ia(cfg)
    with pytest.raises(ValueError, match="RAD_PROYECTO_GCP"):
        cfg.model_copy(update={"proveedor_ia": "vertex"}).exigir_ia()


class _ErrorAPI(Exception):
    def __init__(self, code):
        super().__init__(f"error {code}")
        self.code = code


@pytest.mark.parametrize("error,causa", [
    (_ErrorAPI(400), "pedido_rechazado"), (_ErrorAPI(403), "clave_rechazada"), (_ErrorAPI(404), "modelo_no_disponible"),
    (_ErrorAPI(429), "sin_cupo"), (_ErrorAPI(503), "servicio_caido"), (ConnectionError(), "sin_conexion"),
    (TimeoutError(), "sin_respuesta")])
def test_la_causa_de_la_falla_se_reconoce(error, causa):
    assert causa_de_falla(error) == causa


class _IAQueBusca:
    nombre = "falsa"

    def __init__(self, respuesta):
        self.respuesta = respuesta

    def generar_con_herramientas(self, _sistema, _usuario, herramientas):
        assert "ESTATURA" in herramientas.ejecutar("buscar", {"consulta": "sexo"})
        return json.dumps(self.respuesta)

    def generar(self, *_):
        raise AssertionError("se esperaba la consulta con herramientas")

    def con_semilla(self, _):
        return self


def test_un_correo_con_dieciseis_anexos_conserva_los_datos_de_la_cedula():
    kb = KBMemoria()
    anexos = [f"Historia clínica, hoja {i}. Control por ortopedia." for i in range(1, 16)]
    cedula = "REPUBLICA DE COLOMBIA NUMERO 1.000.234.567 PRUEBA SINTETICA ANA 1.72 O+ M ESTATURA G.S. RH SEXO"
    sid = registrar(kb, ["Remito soportes del trabajador para calificación de origen."] + anexos[:9] + [cedula] + anexos[9:])
    fragmento = next(f for f in kb.fragmentos(sid) if "SEXO" in f.texto)
    respuesta = {"tipo_gestion": "Medicina Laboral", "confianza": "0,9", "observaciones": "clave que nadie pidió",
                 "datos": [{"campo": "documento_afectado", "valor": 1000234567, "fragmento_id": fragmento.id,
                            "cita": "NUMERO 1.000.234.567", "confianza": 0.99},
                           {"campo": "genero_afectado", "valor": "M", "fragmento_id": fragmento.id, "cita": "M"}]}
    sugerencia = sugerir(_IAQueBusca(respuesta), armar_contexto(kb, sid, CATALOGO, Config()), CATALOGO, votos=3)
    resultado = Validador(kb, CATALOGO, None, hoy=date(2026, 12, 2)).validar(
        EntradaValidacion(solicitud_id=sid, sugerencia=sugerencia, datos_p1=[], lectura_completa=True))
    valores = {c.campo: c.valor for c in resultado.campos}
    assert (valores["documento_afectado"], valores["genero_afectado"]) == ("1000234567", "HOMBRE")
