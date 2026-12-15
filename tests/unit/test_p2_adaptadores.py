"""Adaptadores locales de P2: formulario."""
from __future__ import annotations

import json

import pytest
from p2_apoyo import CATALOGO

from radicacion.adaptadores.conciliacion_local import ConciliacionSimulada
from radicacion.adaptadores.formulario_local import FormularioLocal
from radicacion.adaptadores.fuente_institucional_local import FuenteInstitucionalLocal
from radicacion.adaptadores.ia_gemini import IAGemini
from radicacion.adaptadores.ia_simulada import IASimulada
from radicacion.adaptadores.sgdea_simulado import SGDEASimulado
from radicacion.dominio.modelos import (
    Asignacion,
    Canal,
    Caso,
    Desenlace,
    EstadoSolicitud,
    ResultadoRadicacion,
    Solicitud,
    ahora,
)
from radicacion.p2_analisis.fuentes import FuenteInstitucional
from radicacion.puertos import (
    ConciliacionRadicacion,
    ConsultaConciliacion,
    FormularioValidacion,
    ProveedorIA,
    RadicadoExistente,
    SistemaRadicacion,
)


def test_formulario_local_envia_y_reemplaza(tmp_path):
    f = FormularioLocal(tmp_path)
    assert isinstance(f, FormularioValidacion) and not hasattr(f, "decision") and f.configurado
    caso = Caso(solicitud_id="sol_abc", estado=EstadoSolicitud.ENVIADA_FORMULARIO)
    solicitud = Solicitud(id="sol_abc", canal=Canal.CORREO)
    f.enviar(caso, solicitud, {"tipo_gestion": {"valor": "pqrd"}})
    f.enviar(caso, solicitud, {"tipo_gestion": {"valor": "tutela"}})
    enviado = json.loads((tmp_path / "bandeja" / "sol_abc.json").read_text(encoding="utf-8"))
    assert enviado["resumen"] == {"tipo_gestion": {"valor": "tutela"}}
    assert f.resumen("sol_abc")["estado"] == "enviada_formulario" and f.resumen("sol_otro") is None


def test_formulario_local_rechaza_rutas(tmp_path):
    f = FormularioLocal(tmp_path)
    with pytest.raises(ValueError):
        f.resumen("../../etc/passwd")
    with pytest.raises(ValueError):
        f.enviar(Caso(solicitud_id="../x", estado=EstadoSolicitud.ENVIADA_FORMULARIO),
                 Solicitud(id="../x", canal=Canal.CORREO), {})


def test_conciliacion_simulada_persiste_y_filtra_por_numero_o_documento(tmp_path):
    ruta = tmp_path / "radicados.json"
    c = ConciliacionSimulada(ruta)
    assert isinstance(c, ConciliacionRadicacion) and c.habilitada
    resumen = {"referencia": "[RAD-IA:sol_1]", "asunto": "Queja",
               "campos": [{"campo": "documento_afectado", "valor": "80999888"}, {"campo": "correo_afectado"}]}
    radicado = c.radicar_desde_formulario(resumen)
    c.registrar(RadicadoExistente(numero_radicado="OTRO-1", documento="111", radicado_en=ahora()))
    otra = ConciliacionSimulada(ruta)
    assert otra.radicados == c.radicados and radicado.valores == {"documento_afectado": "80999888"}
    consulta = ConsultaConciliacion(solicitud_id="sol_1", referencia="[RAD-IA:sol_1]", recibido_en=ahora(),
                                    documento="80999888")
    assert [r.numero_radicado for r in otra.consultar(consulta)] == [radicado.numero_radicado]
    otra.fallar = True
    with pytest.raises(ConnectionError):
        otra.consultar(consulta)


def test_sgdea_simulado_numera_cada_envio_sin_deduplicar_y_verifica_sin_reenviar():
    s = SGDEASimulado(max_verificaciones=2)
    assert isinstance(s, SistemaRadicacion)
    caso = Caso(solicitud_id="x", estado=EstadoSolicitud.ASIGNADA,
                asignacion=Asignacion(area="A", regla_aplicada="AREA-PQRD"))
    sol1, sol2 = Solicitud(canal=Canal.CORREO), Solicitud(canal=Canal.CORREO)
    assert s.radicar(caso, sol1).numero_radicado == "ENT-LOCAL-000001"
    assert s.radicar(caso, sol2).numero_radicado == "ENT-LOCAL-000002"
    assert s.radicar(caso, sol1).numero_radicado == "ENT-LOCAL-000003"
    assert [sid for sid, _ in s.radicaciones] == [sol1.id, sol2.id, sol1.id]
    caso.radicacion = ResultadoRadicacion(exitoso=False, desenlace=Desenlace.POR_VERIFICAR)
    verificado = s.radicar(caso, sol2)
    assert (verificado.desenlace, verificado.numero_radicado) == (Desenlace.RADICADO, "ENT-LOCAL-000002")
    sin_rastro = s.radicar(caso, Solicitud(canal=Canal.CORREO))
    assert (sin_rastro.desenlace, sin_rastro.intentos_verificacion) == (Desenlace.POR_VERIFICAR, 1)
    assert len(s.radicaciones) == 3
    s.fallar = True
    assert s.radicar(caso, sol1) is caso.radicacion
    caso.radicacion = None
    assert s.radicar(caso, sol1).desenlace == Desenlace.APLAZADO


def test_fuente_institucional_local():
    fuente = FuenteInstitucionalLocal()
    assert isinstance(fuente, FuenteInstitucional)
    assert fuente.personas("1.012.345.678")[0].telefono == "3005550101"
    assert [s.numero for s in fuente.siniestros("1012345678")] == ["501234563"]
    assert fuente.empresa("860.069.804-2").proveedor == "GESTAR"
    assert fuente.empresa("8600698042").correo
    assert fuente.personas("1") == [] and fuente.personas("") == []


@pytest.mark.parametrize("consulta, documento", [
    ("72345678", "0072345678"),
    ("0072.345.678", "0072345678"),
    ("4567", "4567"),
    ("1.234.567", "1234567"),
    ("ab-12345", "AB12345"),
    ("1023456789", "1023456789"),
])
def test_fuente_institucional_compara_por_clave_normalizada(consulta, documento):
    assert [p.documento for p in FuenteInstitucionalLocal().personas(consulta)] == [documento]


def test_fuente_institucional_ce_alfanumerica_no_coincide_por_digitos():
    assert FuenteInstitucionalLocal().personas("12345") == []


def test_ia_simulada_cumple_el_puerto_y_valida_modo():
    assert isinstance(IASimulada(CATALOGO), ProveedorIA)
    with pytest.raises(ValueError):
        IASimulada(CATALOGO, modo="otro")


def test_ia_gemini_no_requiere_el_sdk_hasta_usarse():
    ia = IAGemini("gemini-2.5-flash", "proyecto-dev", "us-central1")
    assert isinstance(ia, ProveedorIA) and ia.nombre == "gemini"
    try:
        import google.genai  # noqa: F401
    except ImportError:
        with pytest.raises(ImportError):
            ia.generar("sistema", "usuario")


def test_ia_gemini_deja_margen_al_json_y_avisa_si_la_respuesta_llega_cortada(caplog):
    """El tope de salida incluye el razonamiento del modelo: se acota el razonamiento y se avisa un corte."""
    from types import SimpleNamespace
    pytest.importorskip("google.genai")
    from google.genai import types

    enviados = {}

    class Modelos:
        def generate_content(self, model, contents, config):
            enviados["config"] = config
            return SimpleNamespace(text='{"a": [1', candidates=[SimpleNamespace(finish_reason="FinishReason.MAX_TOKENS")])

    ia = IAGemini("gemini-2.5-flash", "proyecto-dev", "us-central1")
    ia._cliente = SimpleNamespace(models=Modelos())
    with caplog.at_level("WARNING"):
        assert ia.generar("sistema", "usuario") == '{"a": [1'
    config = enviados["config"]
    assert isinstance(config, types.GenerateContentConfig)
    assert config.max_output_tokens >= 8192 and config.thinking_config.thinking_budget <= 1024
    assert config.response_mime_type == "application/json"
    assert "cortada" in caplog.text
