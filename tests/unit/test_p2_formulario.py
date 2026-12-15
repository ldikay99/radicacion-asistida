"""P2 · envío al formulario de SGDEA: sin ruta configurada (degradación)."""
from __future__ import annotations

import logging
from types import SimpleNamespace
from datetime import timedelta

from p2_apoyo import TEXTO_TUTELA, AuditoriaMemoria, KBMemoria, entorno, registrar

from radicacion.app import contenedor
from radicacion.app.job_p2 import ALERTA_FORMULARIO_NO_CONFIGURADO
from radicacion.p2_analisis.pipeline import ALERTA_FORMULARIO_AGOTADO
from radicacion.config import Config
from radicacion.dominio.modelos import Conciliacion, EstadoConciliacion, EstadoSolicitud, ahora
from radicacion.parametros import Parametros, ParametrosFijos
from radicacion.transversal.observabilidad import CATALOGO


class FormularioFalso:
    def __init__(self, configurado: bool = True, fallar: bool = False) -> None:
        self.configurado, self.fallar, self.envios = configurado, fallar, []

    def enviar(self, caso, solicitud, resumen) -> None:
        if not self.configurado:
            raise AssertionError("no se debe enviar sin ruta configurada")
        if self.fallar:
            raise ConnectionError("formulario caído")
        self.envios.append((caso.solicitud_id, solicitud.id, resumen["referencia"]))


def _con_formulario(tmp_path, formulario: FormularioFalso, **cfg):
    e = entorno(tmp_path, umbral=0.99, **cfg)
    e.p2._formulario = e.formulario = formulario
    return e


def _alertas(caplog, codigo):
    return [r for r in caplog.records if getattr(r, "alerta", None) == codigo]


def _vencer(e, sid) -> None:
    caso = e.kb.obtener_caso(sid)
    caso.proximo_envio_formulario = ahora() - timedelta(seconds=1)
    e.kb.guardar_caso(caso)


def test_sin_formulario_configurado_queda_pendiente_sin_consumir_intentos_y_alerta_una_vez(tmp_path, caplog):
    formulario = FormularioFalso(configurado=False)
    e = _con_formulario(tmp_path, formulario)
    ids = [registrar(e.kb, [TEXTO_TUTELA]) for _ in range(2)]
    corrida = e.corrida()
    with caplog.at_level(logging.WARNING):
        analisis = corrida.analizar()
        pendientes = corrida.pendientes()
    assert (analisis["al_formulario"], analisis["formulario_no_configurado"]) == (2, 2)
    assert pendientes["formulario_no_configurado"] == 2 and pendientes["formularios_enviados"] == 0
    assert len(_alertas(caplog, ALERTA_FORMULARIO_NO_CONFIGURADO)) == 1
    assert ALERTA_FORMULARIO_NO_CONFIGURADO in CATALOGO
    versiones = {}
    for sid in ids:
        caso = e.kb.obtener_caso(sid)
        assert caso.formulario_enviado_en is None and caso.intentos_formulario == 0 and caso.conciliacion is None
        versiones[sid] = caso.version
    e.corrida().pendientes()
    assert {sid: e.kb.obtener_caso(sid).version for sid in ids} == versiones
    formulario.configurado = True
    assert e.corrida().pendientes()["formularios_enviados"] == 2
    assert {s for s, _, _ in formulario.envios} == set(ids)
    assert all(e.kb.obtener_caso(sid).conciliacion.estado == EstadoConciliacion.PENDIENTE for sid in ids)


def test_contenedor_en_la_nube_arranca_sin_ruta_del_formulario(tmp_path, monkeypatch):
    from radicacion.adaptadores.almacen_local import AlmacenDocumentosLocal
    monkeypatch.setattr(contenedor, "_gcp", lambda cfg, job: (KBMemoria(), AlmacenDocumentosLocal(tmp_path),
                                                         AuditoriaMemoria()))
    monkeypatch.setattr("radicacion.adaptadores.ia_gemini.IAGemini", lambda **kw: SimpleNamespace(nombre="gemini-sintetico"))
    cfg = Config(ambiente="dev", proveedor_ia="gemini", dir_datos=tmp_path, proyecto_gcp="proyecto-sintetico", dataset_bigquery="kb",
                 bucket_documentos="bucket-sintetico", llave_auditoria="x" * 32, llave_seudonimo="s" * 32,
                 sgdea_url="https://sgdea.ejemplo.test", sgdea_token_url="https://auth.ejemplo.test/token",
                 sgdea_client_id="radicacion-sintetico", sgdea_client_secret="secreto-sintetico",
                 sgdea_usuario_creador=77)
    c = contenedor.construir_p2(cfg, Parametros(ParametrosFijos()))
    assert c.formulario.configurado is False and c.p2.formulario_configurado is False


def test_reintento_del_formulario_con_espera_creciente_y_limite(tmp_path, caplog):
    formulario = FormularioFalso(fallar=True)
    e = _con_formulario(tmp_path, formulario, formulario_max_intentos=3, formulario_espera_inicial_s=60,
                        formulario_espera_maxima_s=3600)
    sid = registrar(e.kb, [TEXTO_TUTELA])
    caso = e.p2.analizar(sid, 1)
    assert caso.intentos_formulario == 1 and caso.formulario_enviado_en is None
    espera = caso.proximo_envio_formulario - ahora()
    assert timedelta(seconds=50) < espera <= timedelta(seconds=60)
    assert e.corrida().pendientes()["formularios"] == 0
    _vencer(e, sid)
    assert e.corrida().pendientes()["formularios"] == 1
    caso = e.kb.obtener_caso(sid)
    assert caso.intentos_formulario == 2
    assert timedelta(seconds=110) < caso.proximo_envio_formulario - ahora() <= timedelta(seconds=120)
    _vencer(e, sid)
    with caplog.at_level(logging.WARNING):
        e.corrida().pendientes()
    caso = e.kb.obtener_caso(sid)
    assert caso.intentos_formulario == 3 and caso.proximo_envio_formulario is None
    assert len(_alertas(caplog, ALERTA_FORMULARIO_AGOTADO)) == 1 and ALERTA_FORMULARIO_AGOTADO in CATALOGO
    assert e.corrida().pendientes()["formularios"] == 0
    assert formulario.envios == []


def test_lectura_nueva_reinicia_los_intentos_del_formulario(tmp_path):
    formulario = FormularioFalso(fallar=True)
    e = _con_formulario(tmp_path, formulario, formulario_max_intentos=1)
    sid = registrar(e.kb, [TEXTO_TUTELA], completa=False)
    assert e.p2.analizar(sid, 1).proximo_envio_formulario is None
    formulario.fallar = False
    e.kb.marcar_lectura_completa(sid)
    e.kb.marcar_lectura_nueva(sid)
    caso = e.p2.analizar(sid, 2)
    assert caso.formulario_enviado_en is not None and caso.intentos_formulario == 0 and len(formulario.envios) == 1


def test_no_reenvia_al_formulario_un_caso_ya_conciliado(tmp_path):
    formulario = FormularioFalso()
    e = _con_formulario(tmp_path, formulario)
    sid = registrar(e.kb, [TEXTO_TUTELA])
    formulario.fallar = True
    e.p2.analizar(sid, 1)
    formulario.fallar = False
    caso = e.kb.obtener_caso(sid)
    caso.conciliacion = Conciliacion(estado=EstadoConciliacion.CONCILIADA, desde=ahora(),
                                     numero_radicado="ENT20260000000777")
    e.kb.guardar_caso(caso)
    _vencer(e, sid)
    final = e.p2.continuar(sid)
    assert formulario.envios == [] and final.proximo_envio_formulario is None
    assert final.estado == EstadoSolicitud.ENVIADA_FORMULARIO
