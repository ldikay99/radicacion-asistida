"""La lectura para gerencia (`demo.presentacion`): un estado por dato."""
import os
from datetime import datetime
from pathlib import Path

from demo import motor, presentacion
from demo.servidor import ESTATICOS


def _campo(campo, valor=None, *, fuente="documento", metodo="ia", obligatorio=True, **extra):
    return {"campo": campo, "etiqueta": campo.replace("_", " ").capitalize(), "valor": valor, "fuente": fuente,
            "metodo_codigo": metodo, "obligatorio": obligatorio, "pendiente": False, "advertencias": [], **extra}


def _analisis(*campos, codigos=(), observaciones=(), registro=None, evidencias=("frase",)):
    return {"campos": list(campos), "codigos": list(codigos), "observaciones": list(observaciones),
            "registro_publico": registro or {},
            "tipo": {"nombre": "PQRD", "subtipo": "Petición", "evidencias": [{"cita": e} for e in evidencias]}}


def test_cada_dato_tiene_un_estado_y_una_linea_simple():
    a = _analisis(
        _campo("documento_afectado", "123", cita="CC 123", ubicacion={"documento": "cuerpo"}),
        _campo("correo_remitente", "a@b.co", fuente="canal", metodo="canal"),
        _campo("direccion_afectado", "Calle 1", fuente="institucional", metodo="fuente"),
        _campo("tipo_documento_afectado", "CC", fuente="derivado", metodo="regla", regla="Se toma de la cita"),
        _campo("tipo_tramite", "PQRD", fuente="clasificacion"),
        _campo("telefono_remitente"),
        _campo("numero_siniestro", obligatorio=False),
    )
    datos = presentacion.resumen_datos(a)
    estados = {f["campo"]: f["estado"] for f in a["campos"]}
    assert estados["documento_afectado"]["codigo"] == "leido"
    assert estados["documento_afectado"]["quien"] == "IA"
    assert "«CC 123»" in estados["documento_afectado"]["linea"] and "el mensaje" in estados["documento_afectado"]["linea"]
    assert estados["correo_remitente"]["codigo"] == "canal"
    assert estados["direccion_afectado"]["nivel"] == "registro"
    assert estados["tipo_documento_afectado"] == {**estados["tipo_documento_afectado"], "codigo": "deducido",
                                                  "linea": "Se toma de la cita"}
    assert estados["tipo_tramite"]["linea"] == "1 frase lo respalda"
    assert estados["telefono_remitente"]["codigo"] == "falta"
    assert not estados["numero_siniestro"]["codigo"] and not a["campos"][-1]["visible"]
    assert datos["faltan"] == ["Telefono remitente"] and datos["revisar"] == [] and datos["atencion"] == 1
    assert datos["total"] == 6
    assert sum(c["cantidad"] for c in datos["categorias"]) == datos["total"]


def test_identidad_confirmada_en_registro_publico_sube_de_estado():
    a = _analisis(_campo("nombre_afectado", "ANA", cita="ANA"), _campo("nombre_remitente", "LUIS", cita="LUIS"),
                  registro={"afectado": "el registro de la Registraduría"})
    presentacion.resumen_datos(a)
    assert a["campos"][0]["estado"]["codigo"] == "registro"
    assert "confirmado en el registro" in a["campos"][0]["estado"]["linea"]
    assert a["campos"][1]["estado"]["codigo"] == "leido"


def test_para_revisar_dice_por_que():
    a = _analisis(
        _campo("nombre_remitente", "LUIS", cita="LUIS"),
        _campo("fecha_dictamen", "01/01/2026", advertencias=["La fecha está en el futuro"]),
        _campo("numero_siniestro", obligatorio=False, pendiente=True),
        _campo("documento_remitente", "9", valido=False),
        codigos=["cita_rechazada:nombre_remitente"])
    datos = presentacion.resumen_datos(a)
    lineas = {f["campo"]: f["estado"]["linea"] for f in a["campos"]}
    assert [f["estado"]["codigo"] for f in a["campos"]] == ["revisar"] * 4
    assert lineas["nombre_remitente"] == "Frase no encontrada"
    assert lineas["fecha_dictamen"] == "La fecha está en el futuro"
    assert lineas["numero_siniestro"] == "La IA lo propuso sin respaldo: se descartó"
    assert lineas["documento_remitente"] == "Formato raro"
    assert datos["atencion"] == 4 and datos["frase"] == "Hay 4 datos por confirmar"


def test_la_frase_de_atencion_es_la_misma_en_singular_y_plural():
    f = presentacion.frase_atencion
    assert f(0, 0) == "Todos los datos tienen valor y respaldo"
    assert f(1, 0) == "Falta 1 dato obligatorio"
    assert f(7, 1) == "Faltan 7 datos obligatorios y hay 1 dato por confirmar"
    assert f(0, 2) == "Hay 2 datos por confirmar"


def test_decision_usa_los_mismos_conteos_que_el_analisis():
    a = _analisis(_campo("telefono_remitente"), _campo("numero_siniestro", obligatorio=False))
    datos = presentacion.resumen_datos(a)
    d = {"ruta": "radicador", "incompleto": True, "motivos_codigos": ["datos_pendientes", "confianza_bajo_umbral"],
         "motivos": ["Hay datos sin evidencia verificable", "La confianza no alcanza el umbral"]}
    r = presentacion.razones(d, datos, a["tipo"])
    assert [x["texto"] for x in r["principales"]] == ["Falta 1 dato obligatorio"]
    assert r["principales"][0]["detalle"] == "Telefono remitente"
    assert r["todas"] == d["motivos"]


def test_razones_seguridad_primero_y_como_maximo_tres():
    datos = {"faltan": ["A", "B"], "revisar": [{"etiqueta": "C", "motivo": "x"}]}
    d = {"ruta": "radicador", "motivos_codigos": ["identidad_no_confirmada", "hallazgo_seguridad",
                                                  "documento_protegido", "otro"],
         "motivos": ["Identidad sin confirmar", "Hallazgo de seguridad", "Documento protegido", "Otro"]}
    r = presentacion.razones(d, datos, None)
    assert [x["texto"] for x in r["principales"]] == ["Hallazgo de seguridad", "Documento protegido",
                                                      "Identidad sin confirmar"]
    assert r["principales"][0]["nivel"] == "falta"
    assert [x["texto"] for x in r["resto"]] == ["Faltan 2 datos obligatorios", "1 dato por confirmar", "Otro"]


def test_radicacion_automatica_explica_la_confianza():
    r = presentacion.razones({"ruta": "automatica", "confianza": 0.96, "umbral": 0.9}, {"faltan": [], "revisar": []},
                             None)
    assert r["principales"][1]["texto"] == "Seguridad 96 %, meta 90 %"


def test_seguridad_agrupa_por_tipo_con_sus_documentos():
    hallazgos = [{"codigo": "enlace_externo", "texto": "Enlace", "nivel": "info", "documento": f"doc{i}.pdf"}
                 for i in range(4)]
    hallazgos += [{"codigo": "pdf_texto_oculto", "texto": "Texto invisible", "nivel": "aviso", "documento": d}
                  for d in ("doc1.pdf", "doc1.pdf", "doc2.pdf")]
    s = presentacion.seguridad({"seguridad": {"hallazgos": hallazgos}})
    assert [g["codigo"] for g in s["grupos"]] == ["pdf_texto_oculto", "enlace_externo"]
    assert s["grupos"][0]["documentos"] == ["doc1.pdf", "doc2.pdf"] and len(s["grupos"][1]["documentos"]) == 4
    assert (s["nivel"], s["titulo"]) == ("aviso", "2 anexos con aviso")
    assert s["grupos"][0]["explicacion"] and not s["grupos"][1]["explicacion"]
    assert presentacion.seguridad({})["titulo"] == "Sin riesgos"
    bloqueo = presentacion.seguridad({"seguridad": {"hallazgos": [{"codigo": "x", "texto": "x", "nivel": "alerta"}]}})
    assert bloqueo["nivel"] == "alerta"


def test_corrida_no_modifica_el_resultado_guardado_y_alinea_pasos():
    a = _analisis(_campo("telefono_remitente"))
    resultado = {"analisis": a, "decision": {"ruta": "radicador", "motivos_codigos": ["datos_pendientes"],
                                             "motivos": ["Hay datos sin evidencia"],
                                             "formulario": {"campos": [{"campo": "telefono_remitente"}]}},
                 "correo": {"fecha": "2026-09-09T07:53:00-05:00", "asunto": ""}}
    pasos = [{"clave": "validacion", "detalle": "viejo"}, {"clave": "decision", "detalle": "viejo"}]
    salida = presentacion.corrida({"resultado": resultado, "pasos": pasos})
    assert "estado" not in a["campos"][0] and "estado" not in resultado["decision"]["formulario"]["campos"][0]
    assert pasos[0]["detalle"] == "viejo"
    p = salida["resultado"]["presentacion"]
    assert p["datos"]["frase"] == "Falta 1 dato obligatorio"
    assert p["recibido"] == "2026-09-09T07:53:00-05:00" and p["asunto"] == ""
    assert salida["resultado"]["decision"]["formulario"]["campos"][0]["estado"]["codigo"] == "falta"
    assert salida["pasos"][0]["detalle"] == "falta 1"
    assert salida["pasos"][1]["detalle"] == "viejo"


def test_bandeja_resume_con_las_mismas_cifras():
    resultado = {"analisis": _analisis(_campo("telefono_remitente"), _campo("nombre_remitente", "X", cita="X")),
                 "decision": {"ruta": "radicador", "motivos_codigos": ["datos_pendientes"], "motivos": ["x"]}}
    caso = presentacion.resumen_caso(resultado)
    assert caso == {**caso, "ruta": "radicador", "faltan": 1, "revisar": 0, "frase": "Falta 1 dato obligatorio",
                    "motivo": "Falta 1 dato obligatorio"}
    assert presentacion.resumen_caso(None) is None
    items = [{"resultado": caso, "con_verdad": True}, {"resultado": {**caso, "ruta": "automatica"}},
             {"en_curso": True, "con_adjuntos": True}, {}]
    assert presentacion.resumen_bandeja(items) == {"total": 4, "procesados": 2, "en_curso": 1, "automatica": 1,
                                                    "revision": 1, "con_anexos": 1, "escaneados": 0, "con_verdad": 1}


def test_presentacion_no_entra_en_la_huella_de_la_cache():
    assert "presentacion.py" in motor._SOLO_AL_SERVIR
    assert Path(presentacion.__file__).name == "presentacion.py"


def test_la_copia_del_correo_conserva_su_fecha_de_llegada(tmp_path):
    eml = tmp_path / "c.eml"
    eml.write_bytes(b"From: a@b.co\r\nTo: c@d.co\r\nSubject: x\r\nDate: Tue, 09 Sep 2026 07:53:00 -0500\r\n"
                    b"Content-Type: text/plain; charset=utf-8\r\n\r\nHola\r\n")
    motor._llegada_del_correo(eml)
    assert os.path.getmtime(eml) == datetime.fromisoformat("2026-09-09T07:53:00-05:00").timestamp()
    otro = tmp_path / "c.pdf"
    otro.write_bytes(b"%PDF")
    antes = os.path.getmtime(otro)
    motor._llegada_del_correo(otro)
    assert os.path.getmtime(otro) == antes


def test_ninguna_animacion_esconde_contenido():
    import re
    css = (ESTATICOS / "estilos.css").read_text(encoding="utf-8")
    for nombre, cuerpo in re.findall(r"@keyframes\s+([\w-]+)\s*\{((?:[^{}]|\{[^{}]*\})*)\}", css):
        assert not re.search(r"opacity:\s*0(\.0*)?\s*[;}]", cuerpo), nombre
        assert not re.search(r"scale[XY]?\(\s*0(\.0*)?\s*\)", cuerpo), nombre
    js = (ESTATICOS / "app.js").read_text(encoding="utf-8")
    assert "strokeDashoffset" not in js


def test_ningun_codigo_interno_llega_a_la_pantalla():
    d = {"ruta": "radicador", "incompleto": True, "motivos_codigos": ["confianza_bajo_umbral", "cita_rechazada"],
         "motivos": ["Hay datos sin evidencia verificable"]}
    r = presentacion.razones(d, {"faltan": [], "revisar": []}, None)
    assert [x["texto"] for x in r["principales"]] == ["Frase de la IA no encontrada"]
    assert presentacion.legible("lectura_ocr_sin_confirmar") == \
        "Un dato leído de un escaneo: compárelo"
    assert presentacion.legible("Tipo de trámite: Ia sin mayoria") == "Tipo de trámite: IA sin mayoria"
    a = _analisis(_campo("nombre_remitente", "LUIS"),
                  codigos=["cita_rechazada:nombre_remitente", "revision:tipo_tramite:ia_sin_mayoria"],
                  observaciones=[{"tipo": "otro", "texto": "Cita rechazada:nombre remitente"},
                                 {"tipo": "revision", "texto": "Tipo de trámite: Ia sin mayoria"}])
    textos = [o["texto"] for o in presentacion.observaciones_legibles(a)]
    assert textos == ["Nombre de quien envía: frase no encontrada", "Tipo de trámite: lecturas distintas"]
    assert not any("_" in t or "Ia " in t for t in textos)


def test_razonamiento_sale_solo_de_lo_registrado():
    a = _analisis(
        _campo("nombre_afectado", "ANA", cita="ANA PEREZ", ubicacion={"documento": "d1", "nombre": "x.pdf", "pagina": 2},
               confianza=0.95),
        _campo("direccion_afectado", "Calle 1", fuente="institucional", metodo="fuente", confianza=0.9),
        _campo("nombre_remitente", "LUIS", confianza=0.6),
        codigos=["ia:fragmento_inexistente:nombre_remitente", "cita_rechazada:nombre_remitente"])
    a["tipo"]["justificacion"] = "x" * 1300
    presentacion.resumen_datos(a)
    rz = presentacion.razonamiento({"analisis": a}, [{"clave": "verificacion", "consultas": [
        {"quien": "Afectado", "fuente": "ADRES", "resultado": "Registrada", "nivel": "neutra"}]}])
    assert rz["explicacion"].startswith("xxx") and len(rz["explicacion"]) <= 1201
    assert rz["descartes"] == [{"etiqueta": "Nombre de quien envía", "motivo": "frase no encontrada"}]
    assert rz["consultas"] == [{"texto": "Afectado en ADRES", "resultado": "Registrada", "nivel": "ok"}]


def test_la_explicacion_de_la_ia_sale_sin_siglas():
    assert presentacion.sin_siglas("La EPS remite el dictamen. PCL del afectado; ARLES no cambia.") == (
        "La entidad promotora de salud remite el dictamen. Pérdida de capacidad laboral del afectado; ARLES no cambia.")


def test_un_dato_pendiente_dice_que_le_pasa():
    a = _analisis(_campo("telefono_remitente", "4430000", fuente="institucional", metodo="institucional", valido=False),
                  _campo("genero_afectado"), _campo("correo_remitente", "a@b.co", fuente="canal", metodo="canal", valido=False),
                  codigos=["fuente:forma_registrada:telefono_remitente:fijo_sin_indicativo",
                           "fuente:formato_invalido:genero_afectado"])
    presentacion.resumen_datos(a)
    linea = {f["campo"]: (f["estado"]["codigo"], f["estado"]["linea"]) for f in a["campos"]}
    assert linea["telefono_remitente"] == ("revisar", "Es un fijo sin indicativo")
    assert linea["genero_afectado"][0] == "falta" and "radicados anteriores" in linea["genero_afectado"][1]
    assert linea["correo_remitente"] == ("revisar", "Formato raro")


def test_los_nombres_de_las_pantallas_tambien_valen_para_lo_ya_guardado():
    assert presentacion.legible("El buzón es de una entidad del registro institucional: se toma su NIT.") == \
        "El buzón es de una entidad de los radicados anteriores: se toma su NIT."
    assert presentacion.legible("Propuesta válida del análisis automático") == "Propuesta válida de la IA"


def _de(campo):
    return {"campo": campo, "etiqueta": campo, "valor": "x"}


DOCS = {"cuerpo": {"id": "cuerpo", "nombre": "cuerpo", "paginas": [{"numero": 1, "fragmentos": [{"texto": "Buenas tardes\nde: ana@correo.co"}]}]},
        "anx_1": {"id": "anx_1", "nombre": "a.pdf", "paginas": [
            {"numero": 1, "fragmentos": [{"texto": "Carta"}]},
            {"numero": 2, "fragmentos": [{"texto": "Señores\nANA, CC 1.234.567\nCelular 300 555-1234"}]}]}}


def _persona(*mas, **extra):
    return _analisis(
        _campo("documento_afectado", "1234567", cita="ANA, CC 1.234.567", ubicacion={"documento": "anx_1", "nombre": "a.pdf", "pagina": 2}),
        _campo("telefono_afectado", "6015550000", fuente="institucional", metodo="institucional"), *mas, **extra)


def _respaldos(a, docs=DOCS):
    return {f["campo"]: presentacion.respaldo(f, a, docs) for f in a["campos"]}


def test_un_dato_del_registro_no_se_hace_pasar_por_leido():
    a = _persona(_campo("telefono_remitente", "6015550000", fuente="derivado", metodo="regla",
                        derivado_de=[_de("telefono_afectado"), _de("documento_remitente")]),
                 _campo("tipo_evento", "accidente", fuente="institucional", metodo="institucional"),
                 _campo("genero_afectado"))
    r = _respaldos(a)
    assert (r["documento_afectado"]["tipo"], r["documento_afectado"]["pagina"]) == ("escrito", 2)
    tel = r["telefono_afectado"]
    assert (tel["tipo"], tel["documento"], tel["fila"], tel["cita"]) == ("registro", "institucional", "telefono_afectado", None)
    assert (r["telefono_remitente"]["tipo"], r["telefono_remitente"]["fila"]) == ("registro", "telefono_afectado")
    assert "porque es quien envía" in r["telefono_remitente"]["nota"]
    assert r["tipo_evento"]["tipo"] == "registro" and r["tipo_evento"]["llave"] == "documento_afectado"
    assert r["genero_afectado"] is None
    for f in a["campos"]:
        f["respaldo"] = r[f["campo"]]
    presentacion.resumen_datos(a)
    e = {f["campo"]: f["estado"] for f in a["campos"]}
    assert e["telefono_afectado"]["rotulo"] == "Radicados anteriores" and e["telefono_afectado"]["linea"] == "De radicados anteriores"
    assert e["telefono_remitente"]["codigo"] == "institucional"


def test_un_dato_del_registro_que_si_esta_escrito_abre_donde_esta():
    a = _persona(_campo("correo_afectado", "ANA@correo.co", fuente="institucional", metodo="institucional"),
                 _campo("telefono_remitente", "3005551234", fuente="institucional", metodo="institucional"))
    r = _respaldos(a)
    assert (r["correo_afectado"]["tipo"], r["correo_afectado"]["documento"], r["correo_afectado"]["cita"]) == \
        ("escrito", "cuerpo", "de: ana@correo.co")
    assert (r["telefono_remitente"]["documento"], r["telefono_remitente"]["pagina"], r["telefono_remitente"]["cita"]) == \
        ("anx_1", 2, "Celular 300 555-1234")
    for f in a["campos"]:
        f["respaldo"] = r[f["campo"]]
    presentacion.resumen_datos(a)
    assert a["campos"][2]["estado"]["codigo"] == "confirmado"
    otro = _campo("telefono_afectado", "234567", fuente="institucional", metodo="institucional")
    assert presentacion.respaldo(otro, _persona(), DOCS)["tipo"] == "registro"


def test_el_tipo_de_un_documento_traido_del_registro_no_dice_que_esta_escrito():
    a = _persona(_campo("documento_remitente", "900123456", fuente="institucional", metodo="institucional"),
                 _campo("tipo_documento_remitente", "NIT", fuente="derivado", metodo="regla",
                        regla="El tipo de documento está escrito junto al número.", derivado_de=[_de("documento_remitente")]))
    for f in a["campos"]:
        f["respaldo"] = presentacion.respaldo(f, a, DOCS)
    presentacion.resumen_datos(a)
    tipo = a["campos"][-1]
    assert tipo["respaldo"]["tipo"] == "registro"
    assert "escrito" not in tipo["respaldo"]["nota"] and "escrito" not in tipo["estado"]["linea"]


def test_un_dato_deducido_dice_de_que_se_deduce():
    a = _persona(_campo("tipo_documento_afectado", "CC", fuente="derivado", metodo="regla", derivado_de=[_de("documento_afectado")]),
                 _campo("tipo_remitente", "persona_natural", fuente="derivado", metodo="regla", regla="Es la misma persona.",
                        derivado_de=[_de("documento_afectado")]),
                 _campo("correo_remitente", "a@b.co", fuente="canal", metodo="canal"),
                 _campo("nombre_remitente", "ANA", fuente="formulario", metodo="formulario"),
                 _campo("tipo_evento", "enfermedad", cita="ANA, CC 1.234.567", ubicacion={"documento": "anx_1", "pagina": 2}))
    r = _respaldos(a)
    assert (r["tipo_documento_afectado"]["tipo"], r["tipo_documento_afectado"]["valor"]) == ("escrito", "CC")
    assert (r["tipo_remitente"]["tipo"], r["tipo_remitente"]["resaltado"], r["tipo_remitente"]["nota"]) == \
        ("deducido", "Documento afectado", "Es la misma persona.")
    assert (r["correo_remitente"]["tipo"], r["correo_remitente"]["marca"]) == ("correo", "de")
    assert r["nombre_remitente"]["marca"] == "campos"
    assert r["tipo_evento"]["tipo"] == "entendido"


def test_el_origen_no_se_queda_dando_vueltas():
    a = _analisis(_campo("nombre_remitente", "ANA", fuente="derivado", metodo="regla", derivado_de=[_de("nombre_afectado")]),
                  _campo("nombre_afectado", "ANA", fuente="derivado", metodo="regla", derivado_de=[_de("nombre_remitente")]))
    assert all(presentacion.respaldo(f, a) is None for f in a["campos"])


def test_el_tipo_de_tramite_abre_la_frase_que_lo_respalda():
    a = _analisis(_campo("tipo_tramite", "ml", fuente="clasificacion"))
    assert presentacion.respaldo(a["campos"][0], a) is None
    a["tipo"]["evidencias"] = [{"cita": "pago de honorarios", "ubicacion": {"documento": "anx_1", "nombre": "a.pdf", "pagina": 3}}]
    r = presentacion.respaldo(a["campos"][0], a)
    assert (r["documento"], r["pagina"], r["cita"], r["valor"]) == ("anx_1", 3, "pago de honorarios", None)


def test_una_frase_rechazada_no_se_le_atribuye_a_un_dato_deducido():
    a = _analisis(_campo("nombre_afectado", "ANA", cita="ANA", ubicacion={"documento": "anx_1", "pagina": 1}),
                  _campo("nombre_remitente", "ANA", fuente="derivado", metodo="regla", derivado_de=[_de("nombre_afectado")]),
                  codigos=["cita_rechazada:nombre_remitente"])
    presentacion.resumen_datos(a)
    e = a["campos"][1]["estado"]
    assert e["codigo"] == "revisar" and e["linea"] == "Deducido de otro dato"


def test_los_porcentajes_del_caso_salen_siempre_y_el_total_solo_cuando_se_puede_calcular():
    a = _analisis(_campo("documento_afectado", "123", cita="CC 123", ubicacion={"documento": "cuerpo"}),
                  _campo("correo_remitente", "a@b.co", fuente="canal", metodo="canal"),
                  _campo("telefono_remitente"), _campo("direccion_afectado", "Calle 1", fuente="institucional", metodo="fuente"))
    a["tipo"]["confianza"] = 0.95
    paginas = [{"calidad": None, "fragmentos": [1]}, {"calidad": 0.8, "fragmentos": [1]}, {"calidad": None, "fragmentos": []}]
    blanca = [{"codigo": "pagina_en_blanco", "veces": 1}]
    r = {"analisis": a, "documentos": {"cuerpo": {"paginas": paginas[:1]}, "anx": {"paginas": paginas, "avisos": blanca}},
         "decision": {"confianza": 0.0, "umbral": 0.9, "incompleto": {"titulo": "x"}}}
    datos = presentacion.resumen_datos(a)
    assert presentacion.porcentajes(r, datos) == {"datos": 0.75, "tramite": 0.95, "lectura": 0.9, "caso": None, "umbral": 0.9, "minimo": 0.9}
    r["decision"] = {"confianza": 0.6, "umbral": 0.9, "incompleto": None}
    assert presentacion.porcentajes(r, datos)["caso"] == 0.6
    r["documentos"]["anx"]["avisos"] = []
    assert presentacion.porcentajes(r, datos)["lectura"] == 0.6
    r["documentos"]["roto"] = {"paginas": [], "lectura": {"nivel": "alerta"}}
    assert presentacion.porcentajes(r, datos)["lectura"] == 0.45
    vacio = {"total": 0, "atencion": 0}
    assert presentacion.porcentajes({"analisis": {}, "documentos": {}, "decision": None}, vacio)["datos"] is None
    assert presentacion.resumen_caso({"analisis": a, "decision": r["decision"]})["listos"] == 0.75


def test_una_cita_solo_respalda_si_trae_el_valor_completo():
    docs = {"cuerpo": {"id": "cuerpo", "nombre": "cuerpo", "paginas": [
        {"numero": 1, "fragmentos": [{"texto": "De: Junta <radicacion@junta.com>"}]}]}}
    a = _analisis(_campo("correo_remitente", "radicacion@junta.co", fuente="institucional", metodo="institucional"))
    assert presentacion.respaldo(a["campos"][0], a, docs)["tipo"] == "registro"


def test_un_dato_del_registro_igual_al_documento_abre_el_documento_y_dice_que_coincide():
    a = _persona(_campo("genero_afectado", "MUJER", fuente="institucional", metodo="institucional", cita="sexo femenino",
                        ubicacion={"documento": "anx_1", "nombre": "a.pdf", "pagina": 2}),
                 _campo("direccion_remitente", "Carrera 7 # 71-21", fuente="institucional", metodo="institucional",
                        cita="Carrera 7 # 71-21", ubicacion={"documento": "anx_1", "nombre": "a.pdf", "pagina": 1}))
    r = _respaldos(a)
    assert (r["genero_afectado"]["documento"], r["genero_afectado"]["tipo"]) == ("anx_1", "entendido")
    assert (r["direccion_remitente"]["tipo"], r["direccion_remitente"]["nota"]) == \
        ("escrito", "También está en radicados anteriores.")


def test_otra_direccion_o_correo_de_la_solicitud_se_dice_en_la_linea():
    a = _analisis(_campo("direccion_remitente", "Carrera 7 # 71-21", fuente="institucional", metodo="institucional",
                         otros_valores=["Calle 1 # 2-3"]))
    presentacion.resumen_datos(a)
    assert "La solicitud trae otro: Calle 1 # 2-3" in a["campos"][0]["estado"]["linea"]


def test_razones_del_mismo_dato_van_juntas_y_el_dato_bajo_el_minimo_se_nombra():
    d = {"ruta": "radicador", "umbral": 0.9, "motivos_codigos": ["identidad_no_confirmada", "dato_bajo_el_minimo"],
         "motivos": ["x", "y"]}
    campos_ = [{"campo": "telefono_remitente", "etiqueta": "Teléfono de quien envía", "valor": "1", "confianza": 0.85},
               {"campo": "nombre_afectado", "etiqueta": "Nombre del afectado", "valor": "A", "confianza": 0.95}]
    r = presentacion.razones(d, {"faltan": [], "revisar": []}, None, campos_)
    textos = [x["texto"] for x in r["principales"] + r["resto"]]
    assert "Teléfono de quien envía: seguridad baja (85 %)" in textos
    assert "Un dato con seguridad baja" not in textos
