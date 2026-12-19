"""Herramientas de la IA: búsqueda y lectura de solo lectura en UNA solicitud."""
from __future__ import annotations

import json
import re
from types import SimpleNamespace

from p2_apoyo import CATALOGO, KBMemoria, registrar

from radicacion.adaptadores.ia_gemini import IAGemini
from radicacion.adaptadores.ia_simulada import IASimulada
from radicacion.config import Config
from radicacion.dominio.modelos import Canal
from radicacion.p2_analisis.herramientas import MAX_LLAMADAS, HerramientasCaso
from radicacion.p2_analisis.recuperacion import armar_contexto
from radicacion.p2_analisis.sugerencia import contenido_usuario, parsear, prompt_sistema

ANEXO = ("DICTAMEN DE CALIFICACIÓN. Calificado: Laura Sintética Uno, C.C. 1.012.345.678. Origen: accidente de "
         "trabajo. Siniestro 501234563.")


def _caso():
    kb = KBMemoria()
    sid = registrar(kb, ["Remito el dictamen del trabajador para el trámite correspondiente.", ANEXO,
                         "Página de soporte sin datos"])
    return kb, sid


def test_buscar_y_leer_solo_en_la_solicitud():
    kb, sid = _caso()
    otra = registrar(kb, ["Calificado: Otra Persona, siniestro 501234563"])
    h = HerramientasCaso(sid, kb.fragmentos(sid) + kb.fragmentos(otra))
    resultado = h.buscar("siniestro 501234563")
    assert "1 fragmento(s)" in resultado and "Laura Sintética Uno" in resultado and "Otra Persona" not in resultado
    assert "1 fragmento(s)" in h.buscar("1012345678")
    assert "<<<DATOS" in resultado and "<<<FIN DATOS" in resultado
    assert "DICTAMEN" in h.leer("D2", 1) and "No existe" in h.leer("D9", 1)
    assert "Herramienta desconocida" in h.ejecutar("borrar", {}) and h.llamadas == 1


def test_mapa_completo_con_cadena_y_documentos():
    kb, sid = _caso()
    s = kb.obtener_solicitud(sid)
    kb.guardar_solicitud(s.model_copy(update={
        "canal": Canal.CORREO, "remitente": "servicio@positiva.gov.co", "remitente_nombre": "Servicio",
        "cuerpo": "Remito.\nDe: Persona Ficticia <persona@correo.example>\nEnviado: lunes, 2 de marzo de 2026\n"
                  "Para: servicio@positiva.gov.co\nAsunto: Dictamen"}))
    texto = armar_contexto(kb, sid, CATALOGO, Config()).texto
    assert "REMITENTE DEL CANAL (buzón de la propia entidad" in texto
    assert "CADENA DE MENSAJES" in texto and "De: Persona Ficticia <persona@correo.example>" in texto
    assert "D2 | anexo_1.pdf" in texto and "p1: DICTAMEN DE CALIFICACIÓN" in texto
    assert "Siniestro 501234563" not in texto.split("DOCUMENTOS")[0]


class _Modelos:
    """Gemini simulado: pide buscar el siniestro, luego responde con el dato citando el fragmento hallado."""

    def __init__(self, fragmento_id: str | None = None, siempre_llama: bool = False) -> None:
        self.peticiones = []
        self.fragmento_id = fragmento_id
        self.siempre_llama = siempre_llama

    def generate_content(self, model, contents, config):
        self.peticiones.append((contents, config))
        if self.siempre_llama or len(self.peticiones) == 1:
            if config.tool_config.function_calling_config.mode == "NONE":
                return SimpleNamespace(function_calls=None, text='{"tipo_gestion": "forzada"}', candidates=[])
            llamada = SimpleNamespace(name="buscar", args={"consulta": "siniestro"})
            return SimpleNamespace(function_calls=[llamada], text=None,
                                   candidates=[SimpleNamespace(content=SimpleNamespace(role="model", parts=[]))])
        respuesta = {"tipo_gestion": "medicina_laboral", "subtipo": "comunicaciones_juntas", "confianza": 0.9,
                     "justificacion": "dictamen", "evidencias_clasificacion": [
                         {"fragmento_id": self.fragmento_id, "cita": "DICTAMEN DE CALIFICACIÓN"}],
                     "datos": [{"campo": "numero_siniestro", "valor": "501234563", "fragmento_id": self.fragmento_id,
                                "cita": "Siniestro 501234563"}]}
        return SimpleNamespace(function_calls=None, text=json.dumps(respuesta), candidates=[])


def test_gemini_busca_en_la_solicitud_y_responde_con_cita():
    kb, sid = _caso()
    contexto = armar_contexto(kb, sid, CATALOGO, Config())
    anexo = next(f for f in contexto.fragmentos if "Siniestro" in f.texto)
    ia = IAGemini("gemini-2.5-flash", "proyecto-dev", "us-central1")
    modelos = _Modelos(anexo.id)
    ia._cliente = SimpleNamespace(models=modelos)
    s = parsear(ia.generar_con_herramientas(prompt_sistema(CATALOGO), contenido_usuario(contexto),
                                            contexto.herramientas),
                contexto.fragmentos, contexto.candidatos, contexto.herramientas.reales(), CATALOGO)
    assert s is not None and s.datos[0].valor == "501234563" and s.datos[0].evidencia.pagina == 1
    respuesta_herramienta = modelos.peticiones[1][0][-1].parts[0].function_response.response["resultado"]
    assert "Siniestro 501234563" in respuesta_herramienta and contexto.herramientas.llamadas == 1


def test_gemini_con_bucle_infinito_se_corta_y_pide_la_respuesta_final():
    kb, sid = _caso()
    contexto = armar_contexto(kb, sid, CATALOGO, Config())
    ia = IAGemini("gemini-2.5-flash", "proyecto-dev", "us-central1")
    modelos = _Modelos(siempre_llama=True)
    ia._cliente = SimpleNamespace(models=modelos)
    assert ia.generar_con_herramientas("s", contexto.texto, contexto.herramientas) == '{"tipo_gestion": "forzada"}'
    assert len(modelos.peticiones) == MAX_LLAMADAS + 1 and contexto.herramientas.llamadas == MAX_LLAMADAS


def test_ia_simulada_lee_los_anexos_con_las_herramientas():
    kb, sid = _caso()
    contexto = armar_contexto(kb, sid, CATALOGO, Config())
    ia = IASimulada(CATALOGO)
    s = parsear(ia.generar_con_herramientas(prompt_sistema(CATALOGO), contenido_usuario(contexto),
                                            contexto.herramientas),
                contexto.fragmentos, contexto.candidatos, contexto.herramientas.reales(), CATALOGO)
    assert contexto.herramientas.llamadas >= 2
    assert s is not None and any(d.valor == "501234563" for d in s.datos)


def test_gemini_sin_json_en_la_respuesta_final_se_le_vuelve_a_pedir():
    kb, sid = _caso()
    contexto = armar_contexto(kb, sid, CATALOGO, Config())

    class Modelos:
        def __init__(self):
            self.n = 0

        def generate_content(self, model, contents, config):
            self.n += 1
            texto = "Estoy revisando los documentos." if self.n == 1 else '{"tipo_gestion": "pqrd"}'
            return SimpleNamespace(function_calls=None, text=texto, candidates=[])

    ia = IAGemini("gemini-2.5-flash", "proyecto-dev", "us-central1")
    modelos = Modelos()
    ia._cliente = SimpleNamespace(models=modelos)
    assert ia.generar_con_herramientas("s", contexto.texto, contexto.herramientas) == '{"tipo_gestion": "pqrd"}'
    assert modelos.n == 2


def test_ningun_fragmento_queda_inalcanzable():
    kb = KBMemoria()
    sid = registrar(kb, ["cuerpo"] + [f"registro de prueba número {i}" for i in range(30)])
    h = HerramientasCaso(sid, kb.fragmentos(sid))
    vistos = set()
    desde = 1
    while True:
        r = h.buscar("registro prueba", desde)
        vistos.update(int(x) for x in re.findall(r"número (\d+)", r))
        if "desde=" not in r:
            break
        desde = int(re.search(r"desde=(\d+)", r).group(1))
    assert vistos == set(range(30))
    largo = registrar(kb, ["cuerpo", "x" * 1000])
    fragmentos = kb.fragmentos(largo)
    fragmentos += [fragmentos[1].model_copy(update={"id": f"frg_largo_{i}", "orden": i + 1}) for i in range(60)]
    h = HerramientasCaso(largo, fragmentos)
    primera = h.leer("D2", 1)
    assert "parte 1 de" in primera and "parte=2" in primera
    total = int(re.search(r"parte 1 de (\d+)", primera).group(1))
    leidos = sum(h.leer("D2", 1, p).count("FRAGMENTO id=") for p in range(1, total + 1))
    assert leidos == 61


def test_en_un_pedido_lo_ya_mostrado_vuelve_solo_con_su_id_y_sin_texto():
    kb, sid = _caso()
    contexto = armar_contexto(kb, sid, CATALOGO, Config())
    h = contexto.herramientas.nueva_consulta()
    primera = h.buscar("siniestro 501234563")
    assert "Siniestro 501234563" in primera and "<<<DATOS" in primera
    segunda = h.leer("D2", 1)
    assert "ya mostrado arriba con este id" in segunda and "Siniestro" not in segunda and "<<<DATOS" not in segunda
    assert "sospechoso=no" in segunda and h.etiqueta(next(f.id for f in contexto.fragmentos if "Siniestro" in f.texto)) \
        in segunda
    cuerpo = h.buscar("trámite correspondiente")
    assert "ya mostrado arriba con este id" in cuerpo and "<<<DATOS" not in cuerpo
    otra = contexto.herramientas.nueva_consulta()
    assert "Siniestro 501234563" in otra.leer("D2", 1)
    assert "Siniestro 501234563" in h.todo() and "Remito el dictamen" in h.todo()


def test_cada_pedido_fija_el_razonamiento_de_la_consulta_y_el_de_la_respuesta():
    kb, sid = _caso()
    contexto = armar_contexto(kb, sid, CATALOGO, Config())
    anexo = next(f for f in contexto.fragmentos if "Siniestro" in f.texto)
    for razonamiento, esperado in (((0, 512), [0, 512]), ((256, None), [256, 1024]), ((None, None), [1024, 1024])):
        ia = IAGemini("gemini-2.5-flash", "proyecto-dev", "us-central1")
        modelos = _Modelos(anexo.id)
        ia._cliente = SimpleNamespace(models=modelos)
        ia.generar_con_herramientas("s", contexto.texto, contexto.herramientas.nueva_consulta(razonamiento))
        presupuestos = [c.thinking_config.thinking_budget for _, c in modelos.peticiones]
        modos = [c.tool_config.function_calling_config.mode for _, c in modelos.peticiones]
        assert presupuestos == esperado and str(modos[0]).endswith("ANY")


def test_cita_por_documento_y_pagina_repetida_en_campos_y_tablas_va_a_la_linea_del_texto():
    from radicacion.dominio.modelos import Fragmento, TipoDocumento, TipoFragmento
    from radicacion.p2_analisis.sugerencia import parsear

    def frag(texto, tipo, orden, pagina=1):
        return Fragmento(solicitud_id="s1", documento_id="anexo", documento_nombre="dictamen.pdf",
                         tipo_documento=TipoDocumento.ANEXO, pagina=pagina, orden=orden, texto=texto, tipo=tipo)

    texto = frag("Examen físico: talla 1,55 m, peso 60 kg", TipoFragmento.PARRAFO, 0)
    tabla = frag("[Tabla por posición, región: x 10-90 %, y 40-60 %]\nTalla | 1,55", TipoFragmento.TABLA, 5)
    campo = frag("TALLA: 1,55 [región: x 10-30 %, y 40-42 %]", TipoFragmento.CAMPO, 6)
    h = HerramientasCaso("s1", [campo, tabla, texto])
    assert h.real("D1 p1", "1,55") == texto.id and h.real("D1, pág. 1", "talla 1,55") == texto.id
    assert HerramientasCaso("s1", [campo, tabla]).real("D1 p1", "1,55") == tabla.id
    assert h.real("D1 p1", "no está en la página") is None
    otra = frag("Talla 1,55 m", TipoFragmento.PARRAFO, 0, pagina=2)
    assert HerramientasCaso("s1", [texto, otra]).real("D1", "1,55") is None
    assert HerramientasCaso("s1", [texto, otra]).real("D1 p2", "1,55") == otra.id
    respuesta = json.dumps({"tipo_gestion": "medicina_laboral", "confianza": 0.9, "justificacion": "j",
                            "datos": [{"campo": "talla", "valor": "1,55", "fragmento_id": "D1 p1", "cita": "1,55"}]})
    s = parsear(respuesta, [campo, tabla, texto], [], h.real)
    assert s is not None and s.datos[0].evidencia.fragmento_id == texto.id
