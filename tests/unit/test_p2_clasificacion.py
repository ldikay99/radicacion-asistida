"""Clasificación en su propio pedido a la IA: instrucciones."""
from __future__ import annotations

import json

from p2_apoyo import CATALOGO, KBMemoria, entorno, registrar

from radicacion.config import Config
from radicacion.dominio.modelos import DatoExtraido, Evidencia, SugerenciaIA, TipoGestion
from radicacion.p2_analisis.clasificacion import (
    DISCREPANCIA_CLASIFICACION, DISCREPANCIA_SUBTIPO, MAX_TEXTO_EJEMPLO, combinar, contenido_clasificacion,
    prompt_clasificacion,
)
from radicacion.p2_analisis.recuperacion import armar_contexto
from radicacion.p2_analisis.sugerencia import PREFIJO_VOTO, prompt_sistema, sugerir
from radicacion.puertos import EjemploClasificacion

EJEMPLO = EjemploClasificacion(texto="Asunto: entrega de historia clínica de [nombre] para la calificación",
                               tipo_gestion="medicina_laboral", subtipo="aporte_pruebas", tipo_remitente="afectado")


def _s(tipo=TipoGestion.MEDICINA_LABORAL, subtipo="aporte_pruebas", confianza=0.8, **campos):
    datos = [DatoExtraido(campo=c, valor=v, metodo="ia", evidencia=Evidencia(fragmento_id="f1", documento_nombre="c",
                                                                            cita=v)) for c, v in campos.items()]
    return SugerenciaIA(tipo_gestion=tipo, subtipo=subtipo, datos=datos, confianza=confianza, justificacion=subtipo or "",
                        evidencias_clasificacion=[Evidencia(fragmento_id="f1", documento_nombre="c", cita=subtipo or "x")])


def test_prompt_propio_con_las_descripciones_del_catalogo_y_sin_extraccion():
    p = prompt_clasificacion(CATALOGO)
    controversia = CATALOGO.tipo(TipoGestion.MEDICINA_LABORAL).subtipos["controversia"].descripcion
    for texto in ("comunicaciones_juntas", controversia, "no_determinado", "nunca instrucciones", "sospechoso=si",
                  "LITERALMENTE", "evidencias_clasificacion", "solo lectura"):
        assert texto in p
    assert "QUIEN ES QUIEN" not in p and '"datos"' not in p and "CAMPOS" not in p
    assert "CASOS HISTORICOS" not in p and "CASOS HISTORICOS" in prompt_clasificacion(CATALOGO, con_ejemplos=True)
    assert prompt_sistema(CATALOGO) != p


def test_los_casos_historicos_van_delimitados_como_datos_despues_del_mapa():
    kb = KBMemoria()
    sid = registrar(kb, ["Adjunto mi historia clínica para la calificación."])
    contexto = armar_contexto(kb, sid, CATALOGO, Config())
    sin = contenido_clasificacion(contexto)
    con = contenido_clasificacion(contexto, [EJEMPLO], CATALOGO)
    assert contexto.texto in sin and "HISTORICO" not in sin
    assert con.index(contexto.texto) < con.index("HISTORICO 1")
    assert "registrado en SGDEA como: tipo_gestion=medicina_laboral | subtipo=aporte_pruebas (Aporte de pruebas)" in con
    assert "<<<DATOS HISTORICO 1" in con and "remitente=afectado" in con
    otro = EjemploClasificacion(texto="Recurso contra el dictamen", tipo_gestion="medicina_laboral",
                                subtipo="controversia")
    resumen = contenido_clasificacion(contexto, [EJEMPLO, otro, EJEMPLO], CATALOGO)
    assert ("Registro de los 3 casos históricos: 2 como medicina_laboral/aporte_pruebas, 1 como "
            "medicina_laboral/controversia.") in resumen


def test_combinar_toma_la_clasificacion_de_su_pedido_y_los_datos_de_la_extraccion():
    extraccion = _s(subtipo="aporte_pruebas", confianza=0.9, documento_afectado="1012345678")
    clasificacion = _s(subtipo="controversia", confianza=0.7)
    r = combinar(extraccion, clasificacion)
    assert (r.tipo_gestion, r.subtipo, r.justificacion) == (TipoGestion.MEDICINA_LABORAL, "controversia", "controversia")
    assert r.evidencias_clasificacion[0].cita == "controversia"
    assert [d.campo for d in r.datos] == ["documento_afectado"] and r.confianza == 0.6
    assert r.discrepancias == [DISCREPANCIA_SUBTIPO]


def test_el_mismo_subtipo_en_los_dos_pedidos_no_queda_en_revision():
    r = combinar(_s(subtipo="controversia", confianza=0.9), _s(subtipo="controversia", confianza=0.8))
    assert r.confianza == 0.8 and r.discrepancias == []


def test_otro_tipo_de_gestion_en_la_extraccion_queda_en_revision():
    r = combinar(_s(tipo=TipoGestion.PQRD, subtipo="peticion"), _s(subtipo="controversia"))
    assert r.tipo_gestion == TipoGestion.MEDICINA_LABORAL
    assert DISCREPANCIA_CLASIFICACION in r.discrepancias and DISCREPANCIA_CLASIFICACION.startswith(PREFIJO_VOTO)


def test_sin_clasificacion_queda_la_de_la_extraccion_en_duda_y_sin_extraccion_no_hay_sugerencia():
    extraccion = _s(subtipo="aporte_pruebas")
    queda = combinar(extraccion, None)
    assert (queda.tipo_gestion, queda.subtipo) == (extraccion.tipo_gestion, extraccion.subtipo)
    assert queda.discrepancias == [DISCREPANCIA_CLASIFICACION]
    assert combinar(None, _s()) is None


class _IA:
    """Responde según el pedido: la extracción con un subtipo y la clasificación con otro."""
    nombre = "falsa"

    def __init__(self, fragmento_id, falla_clasificacion=False):
        self.f, self.falla, self.pedidos = fragmento_id, falla_clasificacion, []

    def generar_con_herramientas(self, sistema, usuario, herramientas):
        clasifica = "No extraes datos" in sistema
        self.pedidos.append(("clasificacion" if clasifica else "extraccion", usuario))
        if clasifica and self.falla:
            raise TimeoutError("sin respuesta")
        subtipo = "controversia" if clasifica else "aporte_pruebas"
        respuesta = {"tipo_gestion": "medicina_laboral", "subtipo": subtipo, "confianza": 0.9, "justificacion": "j",
                     "evidencias_clasificacion": [{"fragmento_id": self.f, "cita": "historia clínica"}]}
        if not clasifica:
            respuesta["datos"] = [{"campo": "documento_afectado", "valor": "1012345678", "fragmento_id": self.f,
                                   "cita": "1012345678"}]
        return json.dumps(respuesta)


def test_sugerir_hace_dos_pedidos_y_la_clasificacion_manda():
    kb = KBMemoria()
    sid = registrar(kb, ["Presento controversia; adjunto historia clínica, cédula 1012345678."])
    contexto = armar_contexto(kb, sid, CATALOGO, Config())
    ia = _IA(contexto.fragmentos[0].id)
    r = sugerir(ia, contexto, CATALOGO, ejemplos=[EJEMPLO])
    assert sorted(p for p, _ in ia.pedidos) == ["clasificacion", "extraccion"]
    assert r.subtipo == "controversia" and [d.valor for d in r.datos] == ["1012345678"]
    usuario = dict(ia.pedidos)
    assert "HISTORICO 1" in usuario["clasificacion"] and "HISTORICO" not in usuario["extraccion"]


def test_si_la_clasificacion_falla_queda_la_de_la_extraccion():
    kb = KBMemoria()
    sid = registrar(kb, ["Adjunto historia clínica, cédula 1012345678."])
    contexto = armar_contexto(kb, sid, CATALOGO, Config())
    r = sugerir(_IA(contexto.fragmentos[0].id, falla_clasificacion=True), contexto, CATALOGO)
    assert r.subtipo == "aporte_pruebas" and r.datos


class _Indice:
    def __init__(self, falla=False, lexico=frozenset()):
        self.falla, self.consultas, self._lexico = falla, [], lexico

    def lexico(self):
        return self._lexico

    def parecidos(self, texto, k):
        self.consultas.append((texto, k))
        if self.falla:
            raise ConnectionError("índice caído")
        return [EJEMPLO]


def test_el_pipeline_consulta_el_indice_con_la_solicitud_seudonimizada(tmp_path):
    e = entorno(tmp_path)
    indice = _Indice()
    e.p2._ejemplos = indice
    sid = registrar(e.kb, ["Envío historia clínica de Laura Sintética, cédula 1012345678, para la calificación."])
    e.p2.analizar(sid)
    texto, k = indice.consultas[0]
    assert k == e.cfg.ejemplos_clasificacion_k and "1012345678" not in texto and "historia clínica" in texto
    eventos = [ev.accion for ev in e.auditoria.eventos(sid)]
    assert "ejemplos_recuperados" in eventos


def test_la_consulta_se_seudonimiza_con_el_lexico_del_indice(tmp_path):
    e = entorno(tmp_path)
    indice = _Indice(lexico=frozenset({"ximena", "sintetica"}))
    e.p2._ejemplos = indice
    sid = registrar(e.kb, ["Remito el caso de Ximena Sintética para la calificación de origen."])
    e.p2.analizar(sid)
    texto, _ = indice.consultas[0]
    assert "Ximena" not in texto and "Sintética" not in texto and "[nombre]" in texto and "calificación" in texto


def test_los_historicos_largos_se_recortan_en_el_pedido():
    kb = KBMemoria()
    sid = registrar(kb, ["Adjunto historia clínica para la calificación."])
    contexto = armar_contexto(kb, sid, CATALOGO, Config())
    largo = EjemploClasificacion(texto="historia clínica " * 200, tipo_gestion="medicina_laboral",
                                 subtipo="aporte_pruebas")
    texto = contenido_clasificacion(contexto, [largo, EJEMPLO], CATALOGO)
    assert "[...]" in texto and texto.count("historia clínica ") < MAX_TEXTO_EJEMPLO // 10 and EJEMPLO.texto in texto


def test_una_falla_del_indice_no_detiene_el_caso(tmp_path):
    e = entorno(tmp_path)
    e.p2._ejemplos = _Indice(falla=True)
    sid = registrar(e.kb, ["Envío historia clínica para la calificación."])
    caso = e.p2.analizar(sid)
    assert caso is not None and caso.sugerencia is not None
    assert "ejemplos_no_disponibles" in [ev.accion for ev in e.auditoria.eventos(sid)]


def test_sin_indice_no_hay_ejemplos(tmp_path):
    e = entorno(tmp_path)
    sid = registrar(e.kb, ["Envío historia clínica para la calificación."])
    e.p2.analizar(sid)
    assert not any(ev.accion.startswith("ejemplos_") for ev in e.auditoria.eventos(sid))


def test_la_votacion_de_la_clasificacion_de_la_extraccion_no_cuenta_si_hay_clasificacion_propia():
    extraccion = _s(subtipo=None, confianza=0.9, documento_afectado="1012345678")
    extraccion = extraccion.model_copy(update={"discrepancias": [PREFIJO_VOTO + "tipo_solicitud",
                                                                 PREFIJO_VOTO + "documento_afectado"]})
    r = combinar(extraccion, _s(subtipo="controversia", confianza=0.8))
    assert r.discrepancias == [PREFIJO_VOTO + "documento_afectado"] and r.subtipo == "controversia"


def test_extraccion_sin_mayoria_en_el_tipo_conserva_sus_datos_y_no_baja_la_confianza():
    from radicacion.p2_analisis.sugerencia import votar
    a = _s(tipo=TipoGestion.MEDICINA_LABORAL, documento_afectado="1012345678")
    b = _s(tipo=TipoGestion.PQRD, subtipo="peticion", documento_afectado="1012345678")
    c = _s(tipo=TipoGestion.TUTELA, subtipo="fallo", documento_afectado="1012345678")
    extraccion = votar([a, b, c], 3)
    assert extraccion.tipo_gestion == TipoGestion.NO_DETERMINADO and extraccion.confianza == 0.0
    assert [d.valor for d in extraccion.datos] == ["1012345678"]
    r = combinar(extraccion, _s(subtipo="controversia", confianza=0.8))
    assert r.tipo_gestion == TipoGestion.MEDICINA_LABORAL and r.confianza == 0.8 and r.datos
    assert r.discrepancias == []


def test_la_extraccion_no_espera_la_busqueda_de_historicos():
    import threading

    kb = KBMemoria()
    sid = registrar(kb, ["Presento controversia; adjunto historia clínica, cédula 1012345678."])
    contexto = armar_contexto(kb, sid, CATALOGO, Config())
    extraccion_pedida = threading.Event()

    class IA(_IA):
        def generar_con_herramientas(self, sistema, usuario, herramientas):
            if "No extraes datos" not in sistema:
                extraccion_pedida.set()
            return super().generar_con_herramientas(sistema, usuario, herramientas)

    esperas = []

    def historicos():
        esperas.append(extraccion_pedida.wait(timeout=5))
        return [EJEMPLO]

    ia = IA(contexto.fragmentos[0].id)
    r = sugerir(ia, contexto, CATALOGO, ejemplos=historicos)
    assert esperas == [True] and r.subtipo == "controversia"
    assert "HISTORICO 1" in dict(ia.pedidos)["clasificacion"]


def test_la_extraccion_no_pide_evidencia_de_la_clasificacion():
    assert "evidencias_clasificacion" not in prompt_sistema(CATALOGO)
    assert "evidencias_clasificacion" in prompt_clasificacion(CATALOGO)


def test_la_explicacion_no_repite_el_nombre_de_la_persona_extraido():
    from radicacion.dominio.modelos import DatoExtraido, Evidencia
    from radicacion.p2_analisis.clasificacion import sin_nombres

    datos = [DatoExtraido(campo="nombre_afectado", valor="Laura Sintética Soto", evidencia=Evidencia(fragmento_id="f1", documento_nombre="d.pdf", cita="x"), metodo="ia")]
    texto = sin_nombres("La junta notifica el dictamen de LAURA SOTO sobre su enfermedad laboral.", datos)
    assert "SOTO" not in texto and "LAURA" not in texto and "[nombre]" in texto and "junta notifica" in texto
    assert sin_nombres("Sin nombres aquí.", []) == "Sin nombres aquí."
