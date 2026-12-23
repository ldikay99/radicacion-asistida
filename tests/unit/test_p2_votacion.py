"""Votación de la IA: varias respuestas con semillas distintas, en paralelo; mayoría por campo (datos inventados)."""
from __future__ import annotations

import json
import threading

from p2_apoyo import CATALOGO, KBMemoria, registrar

from radicacion.config import Config
from radicacion.dominio.modelos import DatoExtraido, Evidencia, SugerenciaIA, TipoGestion
from radicacion.p2_analisis.recuperacion import armar_contexto
from radicacion.p2_analisis.sugerencia import PREFIJO_VOTO, sugerir, votar
from radicacion.puertos import EjemploClasificacion


def _s(subtipo="aporte_pruebas", tipo=TipoGestion.MEDICINA_LABORAL, **campos):
    datos = [DatoExtraido(campo=c, valor=v, metodo="ia", evidencia=Evidencia(fragmento_id="f1", documento_nombre="c",
                                                                            cita=v))
             for c, v in campos.items() if v]
    return SugerenciaIA(tipo_gestion=tipo, subtipo=subtipo, datos=datos, confianza=0.8, justificacion="j")


def test_mayoria_por_campo_y_discrepancia_sin_mayoria():
    r = votar([_s(documento_afectado="1012345678", nombre_afectado="Laura Uno", fecha_dictamen="2026-01-02"),
               _s(documento_afectado="1.012.345.678", nombre_afectado="LAURA UNO", fecha_dictamen="2026-02-03"),
               _s(documento_afectado="1012345678", nombre_afectado=None, fecha_dictamen="2026-03-04")], 3)
    valores = {d.campo: d.valor for d in r.datos}
    assert valores["documento_afectado"] == "1012345678"
    assert valores["nombre_afectado"] == "Laura Uno"
    assert "fecha_dictamen" not in valores
    assert PREFIJO_VOTO + "fecha_dictamen" in r.discrepancias


def test_un_valor_de_una_sola_respuesta_no_gana():
    r = votar([_s(numero_siniestro="501234563"), _s(), _s()], 3)
    assert not r.datos and not r.discrepancias


def test_clasificacion_por_mayoria_y_sin_ella():
    assert votar([_s("controversia"), _s("controversia"), _s("aporte_pruebas")], 3).subtipo == "controversia"
    r = votar([_s("controversia"), _s("aporte_pruebas"), _s("copias_expediente")], 3)
    assert r.subtipo is None and PREFIJO_VOTO + "tipo_solicitud" in r.discrepancias
    r = votar([_s(tipo=TipoGestion.PQRD, subtipo=None), _s(), None], 3)
    assert r.tipo_gestion == TipoGestion.NO_DETERMINADO


class _IAVotante:
    nombre = "falsa"

    def __init__(self, respuestas, indice=0, hilos=None):
        self._respuestas, self._indice, self.hilos = respuestas, indice, hilos if hilos is not None else []

    def con_semilla(self, indice):
        return _IAVotante(self._respuestas, indice, self.hilos)

    def generar_con_herramientas(self, sistema, usuario, herramientas):
        if not sistema.startswith("ROL\nClasificas solicitudes recibidas por una aseguradora colombiana (ARL): "):
            return json.dumps(self._respuestas[0])
        self.hilos.append(threading.current_thread().name)
        return json.dumps(self._respuestas[self._indice])


def test_sugerir_vota_en_paralelo_con_las_variantes():
    kb = KBMemoria()
    sid = registrar(kb, ["Remito el dictamen del trabajador. Controversia del dictamen de la junta regional."])
    contexto = armar_contexto(kb, sid, CATALOGO, Config())
    f = contexto.fragmentos[0]
    respuesta = lambda sub: {"tipo_gestion": "medicina_laboral", "subtipo": sub, "confianza": 0.9,  # noqa: E731
                             "justificacion": "j", "evidencias_clasificacion": [{"fragmento_id": f.id,
                                                                                  "cita": "Controversia del dictamen"}],
                             "datos": []}
    ia = _IAVotante([respuesta("controversia"), respuesta("controversia"), respuesta("aporte_pruebas")])
    r = sugerir(ia, contexto, CATALOGO, votos=3)
    assert r.subtipo == "controversia"
    assert len(ia.hilos) == 3 and all(h.startswith("voto-ia") for h in ia.hilos)
    assert sugerir(ia, contexto, CATALOGO, votos=1).subtipo == "controversia"


def test_consumo_de_tokens_por_hilo():
    from types import SimpleNamespace

    from radicacion.adaptadores import consumo_ia, ia_gemini

    consumo_ia.consumo_del_hilo(reiniciar=True)
    uso = SimpleNamespace(prompt_token_count=1200, candidates_token_count=300, thoughts_token_count=500,
                          cached_content_token_count=None)
    cacheado = SimpleNamespace(prompt_token_count=1000, candidates_token_count=0, thoughts_token_count=0,
                               cached_content_token_count=800)
    for _ in range(2):
        ia_gemini._registrar_consumo(SimpleNamespace(usage_metadata=uso), "modelo")
    ia_gemini._registrar_consumo(SimpleNamespace(usage_metadata=cacheado), "modelo")
    ia_gemini._registrar_consumo(SimpleNamespace(), "modelo")
    assert consumo_ia.consumo_del_hilo() == {"llamadas": 3, "entrada": 3400, "cacheados": 800, "salida": 600,
                                             "razonamiento": 1000}
    otro = {}
    hilo = threading.Thread(target=lambda: otro.update(consumo_ia.consumo_del_hilo()))
    hilo.start()
    hilo.join()
    assert otro["llamadas"] == 0


def test_desempate_solo_si_no_hay_unanimidad_en_clasificacion_o_identidad():
    kb = KBMemoria()
    sid = registrar(kb, ["Remito el dictamen del trabajador. Controversia del dictamen de la junta regional."])
    contexto = armar_contexto(kb, sid, CATALOGO, Config())
    f = contexto.fragmentos[0]
    respuesta = lambda sub: {"tipo_gestion": "medicina_laboral", "subtipo": sub, "confianza": 0.9,  # noqa: E731
                             "justificacion": "j", "evidencias_clasificacion": [{"fragmento_id": f.id,
                                                                                  "cita": "Controversia del dictamen"}],
                             "datos": []}
    unanime = _IAVotante([respuesta("controversia")] * 5)
    assert sugerir(unanime, contexto, CATALOGO, votos=3, desempate=2).subtipo == "controversia"
    assert len(unanime.hilos) == 3
    dividida = _IAVotante([respuesta("controversia"), respuesta("aporte_pruebas"), respuesta("aporte_pruebas"),
                           respuesta("controversia"), respuesta("controversia")])
    assert sugerir(dividida, contexto, CATALOGO, votos=3, desempate=2).subtipo == "controversia"
    assert len(dividida.hilos) == 5


def test_si_faltaron_respuestas_lo_que_hay_queda_por_confirmar():
    r = votar([_s(documento_afectado="1012345678"), None, None], 3)
    assert (r.tipo_gestion, r.subtipo) == (TipoGestion.MEDICINA_LABORAL, "aporte_pruebas")
    assert [d.valor for d in r.datos] == ["1012345678"]
    assert {PREFIJO_VOTO + "tipo_solicitud", PREFIJO_VOTO + "documento_afectado"} <= set(r.discrepancias)


def test_sugerir_contrasta_con_todos_los_parecidos_y_solo_muestra_los_primeros():
    kb = KBMemoria()
    sid = registrar(kb, ["Envío los documentos solicitados del trabajador."])
    contexto = armar_contexto(kb, sid, CATALOGO, Config())
    pedidos = []

    class _IA:
        nombre = "falsa"

        def generar_con_herramientas(self, sistema, usuario, herramientas):
            pedidos.append(usuario)
            return json.dumps({"tipo_gestion": "medicina_laboral", "subtipo": "aporte_pruebas", "confianza": 1.0,
                               "justificacion": "j", "evidencias_clasificacion": [], "datos": []})

    parecidos = [EjemploClasificacion(texto=f"parecido {i}", tipo_gestion="medicina_laboral",
                                      subtipo="aporte_pruebas" if i < 5 else "controversia") for i in range(15)]
    r = sugerir(_IA(), contexto, CATALOGO, ejemplos=lambda: parecidos)
    assert (r.subtipo, r.confianza, r.alternativas) == ("aporte_pruebas", 0.6, ["controversia"])
    con_historicos = next(p for p in pedidos if "HISTORICO 1 " in p)
    assert "HISTORICO 5 " in con_historicos and "HISTORICO 6 " not in con_historicos
