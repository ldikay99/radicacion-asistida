"""Evaluación con casos reales (con datos inventados): lectura de la verdad."""
from __future__ import annotations

import json

import pytest

from radicacion.adaptadores.fuente_institucional_local import FuenteInstitucionalLocal
from radicacion.evaluacion import reales, reales_diagnostico
from radicacion.evaluacion.reales import IAConCache, ResultadoCaso


def _verdad_por_grupos() -> dict:
    return {
        "radicado": "X1",
        "remitente": {"tipo_remitente": {"valor": 3}, "tipo_documento_remitente": {"valor": 10},
                      "documento_remitente": {"valor": "900111222"}, "nombre_remitente": {"valor": "ENTIDAD DE PRUEBA"},
                      "correo_remitente": {"valor": "buzon@entidad-prueba.example"}, "telefono_remitente": {"valor": None}},
        "afectado": {"tipo_documento_afectado": {"valor": 1}, "documento_afectado": {"valor": "1012345678"},
                     "nombre_afectado": {"valor": "LAURA SINTETICA UNO"}, "genero_afectado": {"valor": 2},
                     "departamento_afectado": {"valor": 29, "divipola": "70"}},
        "tramite": {"tipo_tramite": {"valor": None}, "tipo_solicitud": {"valor": 5, "subtipo": "comunicaciones_juntas"},
                    "tipo_evento": {"valor": 1}, "numero_siniestro": {"valor": "No aplica"},
                    "fecha_dictamen": {"valor": "2026-01-21"}, "constancia_ejecutoria": {"valor": False}},
    }


def test_verdad_por_grupos_se_decodifica_como_en_la_conciliacion(tmp_path):
    ruta = tmp_path / "verdad.json"
    ruta.write_text(json.dumps(_verdad_por_grupos()), encoding="utf-8")
    verdad = reales.leer_verdad(ruta)
    assert verdad["documento_afectado"] == "1012345678"
    assert verdad["tipo_documento_afectado"] == "CC" and verdad["tipo_documento_remitente"] == "NIT"
    assert verdad["tipo_remitente"] in ("familiar", "tercero") and verdad["tipo_evento"] == "accidente"
    assert verdad["fecha_dictamen"] == "2026-01-21"
    assert verdad["tipo_solicitud"] == "comunicaciones_juntas" and verdad["tipo_tramite"] == "medicina_laboral"
    assert "numero_siniestro" not in verdad and "constancia_ejecutoria" not in verdad
    assert "telefono_remitente" not in verdad


def test_verdad_plana_se_acepta_tal_cual(tmp_path):
    ruta = tmp_path / "verdad.json"
    ruta.write_text(json.dumps({"campos": {"documento_afectado": "123", "nombre_afectado": "", "x": None}}),
                    encoding="utf-8")
    assert reales.leer_verdad(ruta) == {"documento_afectado": "123"}


def test_cargar_casos_ignora_carpetas_internas_y_respeta_la_lista(tmp_path):
    for nombre in ("A1", "A2", "_trabajo", "A3"):
        (tmp_path / nombre).mkdir()
    for nombre in ("A1", "A2", "_trabajo"):
        (tmp_path / nombre / "mensaje.eml").write_bytes(b"From: a@b.example\n\nhola")
        (tmp_path / nombre / "verdad.json").write_text("{}", encoding="utf-8")
    (tmp_path / "A1" / "meta.json").write_text(json.dumps({"categoria_remitente": "junta"}), encoding="utf-8")
    (tmp_path / "lista.txt").write_text("# desarrollo\nA1\n\n", encoding="utf-8")
    assert [c.id for c in reales.cargar_casos(tmp_path)] == ["A1", "A2"]
    casos = reales.cargar_casos(tmp_path, reales.leer_lista(tmp_path / "lista.txt"))
    assert [(c.id, c.categoria) for c in casos] == [("A1", "junta")]


def test_fuente_json_con_origenes_omite_lo_que_solo_viene_del_caso(tmp_path):
    ruta = tmp_path / "fuente.json"
    ruta.write_text(json.dumps({
        "personas": [{"documento": "1012345678", "tipo_documento": "CC", "nombre": "Laura Sintética Uno",
                      "origenes": ["CASO-1"]},
                     {"documento": "52123456", "tipo_documento": "CC", "nombre": "Marta Sintética Dos",
                      "origenes": ["CASO-1", "CASO-2"]}],
        "siniestros": [{"numero": "501234563", "documento_afectado": "1012345678", "tipo_evento": "accidente",
                        "origenes": ["CASO-1"]}],
        "empresas": [{"nit": "900111222", "razon_social": "Entidad de Prueba"}],
    }), encoding="utf-8")
    fuente = FuenteInstitucionalLocal(ruta)
    assert fuente.personas("1.012.345.678") and fuente.siniestros("1012345678")
    vista = fuente.sin_origen("CASO-1")
    assert vista.personas("1012345678") == [] and vista.siniestros("1012345678") == []
    assert [p.nombre for p in vista.personas("52123456")] == ["Marta Sintética Dos"]
    assert vista.empresa("900.111.222-3").razon_social == "Entidad de Prueba"
    assert fuente.personas("1012345678")


def _fuente_con_fechas(tmp_path):
    ruta = tmp_path / "fuente.json"
    ruta.write_text(json.dumps({
        "fechas": {"R-2025": "2025-03-01 10:00:00", "R-2026": "2026-02-01 09:00:00", "CASO": "2026-01-15 08:00:00",
                   "R-MISMO-DIA": "2026-01-15 07:00:00"},
        "personas": [
            {"documento": "1012345678", "tipo_documento": "CC", "nombre": "Laura Sintética Uno",
             "telefono": "3005550202", "correo": "nuevo@correo-sintetico.example",
             "origenes": ["R-2025", "R-2026", "CASO"],
             "historial": [{"origen": "R-2026", "telefono": "3005550202", "correo": "nuevo@correo-sintetico.example"},
                           {"origen": "CASO", "telefono": "3005550303"},
                           {"origen": "R-2025", "telefono": "3005550101"}]},
            {"documento": "52123456", "tipo_documento": "CC", "nombre": "Marta Sintética Dos",
             "origenes": ["R-2026", "R-MISMO-DIA"]}],
        "siniestros": [{"numero": "501234563", "documento_afectado": "1012345678", "origenes": ["R-2025"]},
                       {"numero": "502345670", "documento_afectado": "1012345678", "origenes": ["CASO", "R-2026"]}],
        "empresas": [{"nit": "900111222", "razon_social": "Entidad de Prueba",
                      "correos_registrados": [{"correo": "a@entidad.example", "origenes": ["R-2025"]},
                                              {"correo": "b@entidad.example", "origenes": ["R-2026"]}]}],
    }), encoding="utf-8")
    return FuenteInstitucionalLocal(ruta)


def test_fuente_antes_del_caso_solo_ve_lo_radicado_antes_de_su_dia(tmp_path):
    fuente = _fuente_con_fechas(tmp_path)
    vista = fuente.antes_de("CASO")
    (laura,) = vista.personas("1012345678")
    assert (laura.telefono, laura.correo) == ("3005550101", None)
    assert vista.personas("52123456") == []
    assert [s.numero for s in vista.siniestros("1012345678")] == ["501234563"]
    assert vista.empresa("900111222").correos_registrados == ("a@entidad.example",)
    assert vista.empresa("900111222").razon_social == "Entidad de Prueba"
    assert fuente.por_fecha().sin_origen("CASO").personas("1012345678")[0].telefono == "3005550101"
    assert fuente.antes_de("DESCONOCIDO").personas("1012345678") == []


def test_la_vista_sin_origen_de_siempre_sigue_igual(tmp_path):
    fuente = _fuente_con_fechas(tmp_path)
    (laura,) = fuente.sin_origen("CASO").personas("1012345678")
    assert (laura.telefono, laura.correo) == ("3005550202", "nuevo@correo-sintetico.example")
    assert set(fuente.sin_origen("CASO").empresa("900111222").correos_registrados) == {"a@entidad.example",
                                                                                      "b@entidad.example"}
    assert fuente.personas("1012345678")[0].telefono == "3005550202"
    sin_fechas = FuenteInstitucionalLocal()
    with pytest.raises(ValueError):
        sin_fechas.antes_de("CASO")


def test_opcion_antes_del_caso_de_la_evaluacion(tmp_path):
    _fuente_con_fechas(tmp_path)
    caso = reales.CasoReal(id="CASO", carpeta=tmp_path, verdad={})
    antes = reales._fuente(reales.Opciones(fuente=tmp_path / "fuente.json", antes_del_caso=True), caso)
    siempre = reales._fuente(reales.Opciones(fuente=tmp_path / "fuente.json"), caso)
    assert antes.personas("1012345678")[0].telefono == "3005550101"
    assert siempre.personas("1012345678")[0].telefono == "3005550202"


class _IAContadora:
    nombre = "contadora"
    modelo = "m1"

    def __init__(self) -> None:
        self.llamadas = 0

    def generar(self, sistema: str, usuario: str) -> str:
        self.llamadas += 1
        fragmento = usuario.split("FRAGMENTO id=")[1].split(" ")[0]
        return json.dumps({"datos": [{"campo": "x", "fragmento_id": fragmento}]})


def _contenido(fid: str, texto: str = "Cédula 123") -> str:
    return (f"FRAGMENTO id={fid} | documento=cuerpo | pagina=- | sospechoso=no\n<<<DATOS {fid}>>>\n{texto}\n"
            f"<<<FIN DATOS {fid}>>>")


def test_cache_de_la_ia_reutiliza_la_respuesta_con_los_ids_de_la_corrida(tmp_path):
    base = _IAContadora()
    ia = IAConCache(base, tmp_path)
    primera = json.loads(ia.generar("sis", _contenido("frg_aaa")))
    segunda = json.loads(ia.generar("sis", _contenido("frg_bbb")))
    assert base.llamadas == 1 and ia.aciertos == 1
    assert primera["datos"][0]["fragmento_id"] == "frg_aaa"
    assert segunda["datos"][0]["fragmento_id"] == "frg_bbb"
    ia.generar("sis", _contenido("frg_ccc", "Cédula 456"))
    ia.generar("otro sistema", _contenido("frg_ddd"))
    assert base.llamadas == 3


class _IAConHerramientas:
    modelo = "m1"

    def __init__(self) -> None:
        self.llamadas = 0

    def generar_con_herramientas(self, sistema: str, usuario: str, herramientas) -> str:
        self.llamadas += 1
        return json.dumps({"tipo_gestion": "medicina_laboral", "datos": []})


def test_cache_con_herramientas_no_reutiliza_si_cambian_sus_declaraciones(tmp_path, monkeypatch):
    from radicacion.p2_analisis import herramientas as modulo
    base = _IAConHerramientas()
    ia = IAConCache(base, tmp_path)
    caso = modulo.HerramientasCaso("sol", [])
    ia.generar_con_herramientas("sis", "mapa", caso)
    ia.generar_con_herramientas("sis", "mapa", caso)
    assert base.llamadas == 1
    otras = [{**modulo.DECLARACIONES[0], "description": "otra descripción"}, *modulo.DECLARACIONES[1:]]
    monkeypatch.setattr(modulo, "DECLARACIONES", otras)
    ia.generar_con_herramientas("sis", "mapa", caso)
    assert base.llamadas == 2


def test_cache_con_herramientas_no_reutiliza_si_cambian_sus_respuestas_o_el_razonamiento(tmp_path, monkeypatch):
    from radicacion.p2_analisis import herramientas as modulo
    base = _IAConHerramientas()
    ia = IAConCache(base, tmp_path)
    caso = modulo.HerramientasCaso("sol", [])
    ia.generar_con_herramientas("sis", "mapa", caso.nueva_consulta((0, 512)))
    ia.generar_con_herramientas("sis", "mapa", caso.nueva_consulta((0, 512)))
    assert base.llamadas == 1
    ia.generar_con_herramientas("sis", "mapa", caso.nueva_consulta((0, None)))
    assert base.llamadas == 2
    monkeypatch.setattr(modulo, "VERSION_RESPUESTAS", modulo.VERSION_RESPUESTAS + 1)
    ia.generar_con_herramientas("sis", "mapa", caso.nueva_consulta((0, None)))
    assert base.llamadas == 3


def _resultado(**cambios) -> ResultadoCaso:
    base = dict(caso="C1", categoria="afectado", verdad={}, decision="formulario", campos={}, datos_p1=[],
                datos_ia=[], fragmentos=[], observaciones=[])
    base.update(cambios)
    return ResultadoCaso(**base)


def _fragmento(texto: str, origen: str = "nativo") -> dict:
    return {"id": "f1", "documento": "cuerpo", "pagina": None, "origen": origen, "texto": texto}


def test_documento_que_no_esta_en_el_texto_y_el_leido_mal_por_ocr():
    r = _resultado(verdad={"documento_afectado": "1012345678"},
                   fragmentos=[_fragmento("identificado con C.C. 1.012.345.679", origen="ocr")])
    assert reales_diagnostico.desenlace(r, "documento_afectado") == "faltante"
    assert reales_diagnostico.causas(r, "documento_afectado")[0] == "ocr_mal_leido"
    r = _resultado(verdad={"documento_afectado": "1012345678"}, fragmentos=[_fragmento("sin número")])
    assert reales_diagnostico.causas(r, "documento_afectado") == ["no_en_texto"]


def test_documento_en_el_texto_sin_regla_ni_ia_y_con_rol_equivocado():
    texto = "El trabajador Pedro Sintético Tres, cédula 80.999.888, solicita"
    r = _resultado(verdad={"documento_afectado": "80999888"}, fragmentos=[_fragmento(texto)])
    assert reales_diagnostico.causas(r, "documento_afectado") == ["ia_no_propuso", "regla_no_encontro"]
    r = _resultado(verdad={"documento_afectado": "80999888"}, fragmentos=[_fragmento(texto)],
                   datos_ia=[{"campo": "documento_remitente", "valor": "80999888"}],
                   datos_p1=[{"campo": "documento_identidad", "valor": "CC 80999888"}],
                   campos={"documento_afectado": {"valor": None}, "documento_remitente": {"valor": "80999888"}})
    assert reales_diagnostico.causas(r, "documento_afectado")[0] == "ia_rol_equivocado"


def test_valor_propuesto_y_rechazado_por_la_validacion():
    r = _resultado(verdad={"numero_siniestro": "501234563"}, fragmentos=[_fragmento("siniestro 501234563")],
                   datos_ia=[{"campo": "numero_siniestro", "valor": "501234563"}],
                   observaciones=["ia:cita_inexistente:numero_siniestro"])
    assert reales_diagnostico.causas(r, "numero_siniestro") == ["validacion_rechazo"]


def test_datos_de_la_fuente_sin_identidad_y_correo_de_un_reenvio_interno():
    r = _resultado(verdad={"documento_afectado": "52123456", "telefono_afectado": "3005550101",
                           "correo_remitente": "persona@correo.example"},
                   campos={"documento_afectado": {"valor": "52123456"},
                           "correo_remitente": {"valor": "servicio@positiva.gov.co", "fuente": "canal"}},
                   observaciones=["fuente:identidad_no_confirmada:afectado"])
    assert reales_diagnostico.causas(r, "telefono_afectado") == ["fuente_no_confirmo"]
    assert reales_diagnostico.causas(r, "correo_remitente") == ["canal_no_es_remitente"]


def test_resumen_de_texto_sin_valores_de_los_casos():
    r = _resultado(verdad={"documento_afectado": "1012345678", "nombre_afectado": "LAURA SINTETICA UNO"},
                   campos={"documento_afectado": {"valor": "1012345678"}, "nombre_afectado": {"valor": None}},
                   fragmentos=[_fragmento("Laura Sintética Uno CC 1012345678")])
    informe = reales_diagnostico.evaluar([r], "prueba")
    assert informe["por_campo"]["documento_afectado"]["correcto"] == 1
    assert informe["por_campo"]["nombre_afectado"]["faltante"] == 1
    salida = reales_diagnostico.texto(informe)
    assert "1012345678" not in salida and "Laura" not in salida and "C1" not in salida


def test_campos_con_codigo_se_comparan_por_el_codigo_de_sgdea():
    r = _resultado(verdad={"tipo_remitente": "familiar", "departamento_afectado": "70"},
                   campos={"tipo_remitente": {"valor": "tercero"}, "departamento_afectado": {"valor": "05"}})
    assert reales_diagnostico.desenlace(r, "tipo_remitente") == "correcto"
    assert reales_diagnostico.desenlace(r, "departamento_afectado") == "errado"


def test_razon_social_se_compara_sin_la_forma_societaria():
    r = _resultado(verdad={"nombre_remitente": "Empresa Sintética A S.A.S.", "nombre_afectado": "Laura Sintética Uno"},
                   campos={"nombre_remitente": {"valor": "EMPRESA SINTETICA A"},
                           "nombre_afectado": {"valor": "Laura Sintética"}})
    assert reales_diagnostico.desenlace(r, "nombre_remitente") == "correcto"
    assert reales_diagnostico.desenlace(r, "nombre_afectado") == "errado"
    r = _resultado(verdad={"nombre_remitente": "Empresa Sintética A S.A.S."},
                   campos={"nombre_remitente": {"valor": "Empresa Sintética B S.A.S."}})
    assert reales_diagnostico.desenlace(r, "nombre_remitente") == "errado"
    r = _resultado(verdad={"nombre_remitente": "Empresa Sintética A S.A.S."},
                   campos={"nombre_remitente": {"valor": "Empresa Sintética A Seguros S.A.S."}})
    assert reales_diagnostico.desenlace(r, "nombre_remitente") == "errado"


def test_reusar_la_lectura_conserva_el_orden_y_la_evidencia_de_la_extraccion_de_p1(tmp_path):
    from radicacion.adaptadores.embeddings_local import EmbeddingsLocal
    from radicacion.base_conocimiento.sqlite_local import BaseConocimientoSQLite
    from radicacion.dominio.modelos import Canal, DatoExtraido, Evidencia, Fragmento, Solicitud, TipoDocumento
    from radicacion.p1_recepcion.extraccion import extraer_datos

    ruta = tmp_path / "conocimiento.db"
    kb = BaseConocimientoSQLite(ruta, EmbeddingsLocal())
    solicitud = Solicitud(canal=Canal.CORREO, asunto="a", cuerpo="c")
    kb.guardar_solicitud(solicitud)
    sid = solicitud.id
    frags = [Fragmento(solicitud_id=sid, documento_id=d, documento_nombre=d, tipo_documento=TipoDocumento.CUERPO,
                       orden=i, texto="Afectada con cédula 1012345678, siniestro 501234563.")
             for i, d in enumerate(("cuerpo", "anexo"))]
    kb.guardar_fragmentos(frags)
    de_una_vez = extraer_datos(kb.fragmentos(sid))
    assert de_una_vez and all(d.evidencia.fragmento_id == frags[0].id for d in de_una_vez)
    por_tandas = [d.model_copy(update={"evidencia": d.evidencia.model_copy(update={"fragmento_id": frags[1].id})})
                  for d in reversed(de_una_vez)]
    viejo = DatoExtraido(campo="radicado", valor="999", metodo="regla",
                         evidencia=Evidencia(fragmento_id=frags[0].id, documento_nombre="cuerpo", cita="999"))
    kb.guardar_datos(sid, [*por_tandas, viejo])
    kb.cerrar()
    reales._extraer_de_nuevo(ruta, sid)
    kb = BaseConocimientoSQLite(ruta, EmbeddingsLocal())
    guardados = [(d.campo, d.valor, d.evidencia.fragmento_id) for d in kb.datos(sid)]
    kb.cerrar()
    assert guardados == [(d.campo, d.valor, d.evidencia.fragmento_id) for d in por_tandas]


def test_conservar_extraccion_agrega_al_final_lo_nuevo():
    from radicacion.dominio.modelos import DatoExtraido, Evidencia

    def d(campo, valor):
        return DatoExtraido(campo=campo, valor=valor, metodo="regla",
                            evidencia=Evidencia(fragmento_id="f", documento_nombre="x", cita=valor))
    salida = reales.conservar_extraccion([d("b", "2"), d("a", "1")], [d("a", "1"), d("c", "3"), d("b", "2")])
    assert [(x.campo, x.valor) for x in salida] == [("b", "2"), ("a", "1"), ("c", "3")]
