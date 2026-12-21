"""Cliente SGDEA: token en caché y renovación, reintentos de conexión, errores sin datos y configuración."""
from __future__ import annotations

import logging

import httpx
import pytest

from radicacion.adaptadores.sgdea_cliente import (
    ALERTA_CONFIGURACION,
    ErrorConfiguracion,
    RespuestaIncierta,
    SinConexion,
)
from radicacion.app.contenedor import ConfiguracionIncompleta, config_sgdea, construir_p2, construir_sgdea
from radicacion.config import Config
from sgdea_apoyo import (
    SECRETO,
    TOKEN_URL,
    URL,
    Reloj,
    SGDEAFalso,
    cliente,
    config,
    falla,
    respuesta,
)


def _ping(servidor: SGDEAFalso, *respuestas) -> None:
    servidor.en("GET", "/ping", *respuestas)


def test_token_en_cache_y_renovado_al_vencer():
    servidor, reloj = SGDEAFalso(), Reloj()
    _ping(servidor, respuesta(200))
    c = cliente(servidor, reloj=reloj)
    c.solicitar("GET", f"{URL}/ping", operacion="ping")
    c.solicitar("GET", f"{URL}/ping", operacion="ping")
    assert servidor.tokens == 1
    reloj.t += 300
    c.solicitar("GET", f"{URL}/ping", operacion="ping")
    assert servidor.tokens == 2
    assert [r.headers["Authorization"] for r in servidor.llamadas] == [
        "Bearer tok-1-sintetico", "Bearer tok-1-sintetico", "Bearer tok-2-sintetico"]


def test_401_renueva_el_token_una_vez():
    servidor = SGDEAFalso()
    _ping(servidor, respuesta(401), respuesta(200))
    assert cliente(servidor).solicitar("GET", f"{URL}/ping", operacion="ping").status_code == 200
    assert servidor.tokens == 2 and len(servidor.llamadas) == 2


def test_401_persistente_o_403_es_error_de_configuracion():
    servidor = SGDEAFalso()
    _ping(servidor, respuesta(401))
    with pytest.raises(ErrorConfiguracion):
        cliente(servidor).solicitar("GET", f"{URL}/ping", operacion="ping")
    assert len(servidor.llamadas) == 2
    servidor = SGDEAFalso()
    _ping(servidor, respuesta(403))
    with pytest.raises(ErrorConfiguracion):
        cliente(servidor).solicitar("GET", f"{URL}/ping", operacion="ping")
    assert len(servidor.llamadas) == 1


def test_grants_client_credentials_y_password():
    servidor = SGDEAFalso()
    _ping(servidor, respuesta(200))
    cliente(servidor).solicitar("GET", f"{URL}/ping", operacion="ping")
    cliente(servidor, grant="password", client_secret=None, usuario="radicador-sintetico",
            contrasena="clave-sintetica").solicitar("GET", f"{URL}/ping", operacion="ping")
    primero, segundo = servidor.datos_token
    assert primero == {"grant_type": "client_credentials", "client_id": "radicacion-sintetico", "client_secret": SECRETO}
    assert segundo["grant_type"] == "password" and segundo["username"] == "radicador-sintetico"
    assert "client_secret" not in segundo


@pytest.mark.parametrize("cambios", [
    {"url": "http://sgdea.ejemplo.test"}, {"token_url": "https://usuario:clave@auth.ejemplo.test/t"},
    {"grant": "implicit"}, {"client_secret": None}, {"grant": "password", "usuario": None},
])
def test_configuracion_invalida(cambios):
    with pytest.raises(ValueError):
        config(**cambios)


def test_token_rechazado_no_expone_cuerpo_ni_secretos(caplog):
    caplog.set_level(logging.DEBUG)
    servidor = SGDEAFalso()
    servidor.respuesta_token = respuesta(401, texto='{"error":"invalid_client","detalle":"tok-filtrado"}')
    _ping(servidor, respuesta(200))
    with pytest.raises(ErrorConfiguracion) as error:
        cliente(servidor).solicitar("GET", f"{URL}/ping", operacion="ping")
    assert "tok-filtrado" not in str(error.value) and SECRETO not in str(error.value)
    assert "tok-filtrado" not in caplog.text and SECRETO not in caplog.text
    assert "sgdea.error_configuracion" in caplog.text
    assert any(getattr(r, "alerta", None) == ALERTA_CONFIGURACION for r in caplog.records)


def test_token_no_disponible_es_sin_conexion():
    servidor = SGDEAFalso()
    servidor.respuesta_token = respuesta(503)
    with pytest.raises(SinConexion):
        cliente(servidor).solicitar("GET", f"{URL}/ping", operacion="ping")


def test_conexion_antes_de_enviar_se_reintenta_y_luego_falla():
    servidor = SGDEAFalso()
    _ping(servidor, falla(httpx.ConnectError), respuesta(200))
    assert cliente(servidor).solicitar("GET", f"{URL}/ping", operacion="ping").status_code == 200
    servidor = SGDEAFalso()
    _ping(servidor, falla(httpx.ConnectTimeout))
    with pytest.raises(SinConexion):
        cliente(servidor).solicitar("GET", f"{URL}/ping", operacion="ping")
    assert len(servidor.llamadas) == 2


def test_timeout_de_lectura_no_se_reintenta():
    servidor = SGDEAFalso()
    _ping(servidor, falla(httpx.ReadTimeout), respuesta(200))
    with pytest.raises(RespuestaIncierta):
        cliente(servidor).solicitar("GET", f"{URL}/ping", operacion="ping")
    assert len(servidor.llamadas) == 1


def test_urls_por_servicio_y_parametros_codificados():
    c = cliente(SGDEAFalso(), url_personas="https://personas.ejemplo.test/")
    assert c.url("personas", "/personas") == "https://personas.ejemplo.test/personas"
    assert c.url("empresas", "/e/{nit}", nit="86/0") == f"{URL}/e/86%2F0"


def test_documentos_de_un_radicado():
    servidor = SGDEAFalso()
    servidor.documentos["991"] = ["ENT20269900000001.pdf", "acta.pdf"]
    assert [d.nombre for d in cliente(servidor).documentos_radicado("991")] == ["ENT20269900000001.pdf", "acta.pdf"]


def _cfg(tmp_path, **cambios) -> Config:
    base = dict(ambiente="dev", dir_datos=tmp_path, sgdea_url=URL, sgdea_token_url=TOKEN_URL,
                sgdea_client_id="radicacion-sintetico", sgdea_client_secret=SECRETO,
                sgdea_usuario_creador=77)
    return Config(**{**base, **cambios})


def test_contenedor_construye_los_adaptadores_sgdea(tmp_path):
    from radicacion.adaptadores.originales import OriginalesEfimeros
    from radicacion.p2_analisis.fuentes import FuenteInstitucional
    from radicacion.puertos import ConciliacionRadicacion, FormularioValidacion, SistemaRadicacion
    radicacion, fuente, conciliacion, formulario = construir_sgdea(
        _cfg(tmp_path), OriginalesEfimeros(dir_temporal=tmp_path), http=httpx.Client(transport=httpx.MockTransport(SGDEAFalso())))
    assert isinstance(radicacion, SistemaRadicacion) and isinstance(fuente, FuenteInstitucional)
    assert isinstance(conciliacion, ConciliacionRadicacion) and conciliacion.habilitada is False
    assert isinstance(formulario, FormularioValidacion) and formulario.configurado is False


def test_contenedor_rechaza_configuracion_sgdea_incompleta_o_insegura(tmp_path):
    with pytest.raises(ConfiguracionIncompleta, match="RAD_SGDEA_USUARIO_CREADOR"):
        config_sgdea(_cfg(tmp_path, sgdea_usuario_creador=None))
    with pytest.raises(ConfiguracionIncompleta, match="https"):
        config_sgdea(_cfg(tmp_path, sgdea_url="http://sgdea.ejemplo.test"))
    with pytest.raises(ConfiguracionIncompleta, match="RAD_SGDEA_URL"):
        construir_p2(Config(ambiente="dev", dir_datos=tmp_path))


def test_secretos_sgdea_no_aparecen_en_la_configuracion(tmp_path):
    cfg = _cfg(tmp_path, sgdea_contrasena="clave-sintetica")
    assert SECRETO not in repr(cfg) and "clave-sintetica" not in repr(cfg)
    assert SECRETO not in repr(config_sgdea(cfg))
