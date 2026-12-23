from __future__ import annotations

import pytest

from p2_apoyo import TEXTO_ML_SIN_CORREO, KBMemoria, fragmento, registrar
from test_p2_validacion import campos, dato, preparar, sugerencia, validar

from radicacion.adaptadores.fuente_institucional_local import FuenteInstitucionalLocal
from radicacion.dominio.modelos import TipoDocumento, TipoFragmento


def _fuente(tmp_path, contenido: str) -> FuenteInstitucionalLocal:
    ruta = tmp_path / "fuente.yaml"
    ruta.write_text(contenido, encoding="utf-8")
    return FuenteInstitucionalLocal(ruta)


EMPRESA_A = """
  - {nit: "860069804", razon_social: Empresa Sintética A S.A.S., correo: notificaciones@empresa-sintetica-a.example,
     telefono: "6015550201", direccion: "Carrera 7 # 71-21", departamento: "11", municipio: "11001"}
"""


def _laura(telefono: str = "3005550101", direccion: str = "Calle 100 # 10-20") -> str:
    return f"""
personas:
  - {{documento: "1012345678", tipo_documento: CC, nombre: Laura Sintética Uno, genero: F,
     correo: laura.uno@correo-sintetico.example, telefono: "{telefono}", direccion: "{direccion}",
     departamento: "11", municipio: "11001"}}
siniestros:
  - {{numero: "501234563", documento_afectado: "1012345678", tipo_evento: accidente, estado: activo}}
empresas:{EMPRESA_A}"""


def test_fijo_de_7_digitos_y_direccion_sin_nomenclatura_de_la_fuente_quedan_bajo_el_umbral_sin_advertencia(tmp_path):
    fuente = _fuente(tmp_path, _laura(telefono="5550101", direccion="Barrio El Centro"))
    kb, sid, f = preparar()
    r = validar(kb, sid, sugerencia(f.id), fuente=fuente)
    c = campos(r)
    assert (c["telefono_afectado"].fuente, c["telefono_afectado"].valor) == ("institucional", "5550101")
    assert c["direccion_afectado"].valor == "Barrio El Centro"
    for campo in ("telefono_afectado", "direccion_afectado"):
        assert not c[campo].advertencias and c[campo].confianza == 0.7, (campo, c[campo])
    assert "fuente:forma_registrada:telefono_afectado:fijo_sin_indicativo" in r.observaciones


def test_fijo_de_7_digitos_de_la_fuente_copiado_al_remitente_que_es_el_afectado_queda_bajo_el_umbral(tmp_path):
    fuente = _fuente(tmp_path, _laura(telefono="5550101"))
    kb, sid, f = preparar()
    s = sugerencia(f.id)
    datos = [d for d in s.datos if d.campo not in ("nit_remitente", "nombre_remitente")]
    s = s.model_copy(update={"datos": [*datos, dato("documento_remitente", "1012345678", f.id, "cédula 1012345678")]})
    c = campos(validar(kb, sid, s, fuente=fuente))
    assert (c["telefono_remitente"].valor, c["telefono_remitente"].regla) == ("5550101", "copiado_del_afectado")
    assert not c["telefono_remitente"].advertencias and c["telefono_remitente"].confianza == 0.7


def test_fijo_de_7_digitos_sin_departamento_conocido_avisa_sin_frenar(tmp_path):
    fuente = _fuente(tmp_path, _laura(telefono="").replace('departamento: "11", municipio: "11001"', 'departamento: "", municipio: ""'))
    kb, sid, f = preparar()
    campo = fragmento(sid, "telefono: 5550101", documento="campos", tipo_doc=TipoDocumento.CAMPOS_FORMULARIO)
    campo.tipo = TipoFragmento.CAMPO
    kb.guardar_fragmentos([campo])
    r = validar(kb, sid, sugerencia(f.id), fuente=fuente)
    c = campos(r)
    assert c["telefono_afectado"].fuente == "formulario"
    assert "fijo_sin_indicativo" in c["telefono_afectado"].advertencias
    assert "revision:telefono_afectado:fijo_sin_indicativo" in r.observaciones and "revision:telefono_afectado:fijo_sin_indicativo" not in r.frenos


def _desde(kb, sid, correo):
    kb.guardar_solicitud(kb.obtener_solicitud(sid).model_copy(update={"remitente": correo}))


def _empresa_con_registrados(tmp_path, *registrados: str) -> FuenteInstitucionalLocal:
    lista = ", ".join(f'{{correo: "{c}", origenes: [R-ANTERIOR]}}' for c in registrados)
    return _fuente(tmp_path, _con_registrados(_laura(), lista) if registrados else _laura())


def _con_registrados(contenido: str, lista: str) -> str:
    fin = 'direccion: "Carrera 7 # 71-21", departamento: "11", municipio: "11001"'
    assert fin in contenido
    return contenido.replace(fin, f"{fin}, correos_registrados: [{lista}]")


def _sin_nombre_remitente(f):
    return [d for d in sugerencia(f.id).datos if d.campo != "nombre_remitente"]


def test_dominio_que_sgdea_ya_uso_para_el_mismo_nit_no_contradice(tmp_path):
    fuente = _empresa_con_registrados(tmp_path, "juridica@operador-ficticio.example")
    assert fuente.empresa("860069804").correos_registrados == ("juridica@operador-ficticio.example",)
    kb, sid, f = preparar()
    _desde(kb, sid, "otra.area@operador-ficticio.example")
    r = validar(kb, sid, sugerencia(f.id, datos=_sin_nombre_remitente(f)), fuente=fuente)
    assert not any(o.startswith("discrepancia_nit") for o in r.observaciones), r.observaciones


def test_correo_registrado_solo_por_el_caso_no_se_ve_en_su_vista(tmp_path):
    fuente = _fuente(tmp_path, _con_registrados(_laura(), '{correo: "a@empresa-sintetica-a.com.co", origenes: [CASO-1]}'))
    assert fuente.empresa("860069804").correos_registrados
    assert fuente.sin_origen("CASO-1").empresa("860069804").correos_registrados == ()


@pytest.mark.parametrize("buzon", ["juridica@empresa-sintetica-a.com.co", "juridica@empresa-sintetica-a.co"])
def test_dominio_con_otro_sufijo_propone_la_entidad_y_va_a_revision(tmp_path, buzon):
    kb, sid, f = preparar()
    _desde(kb, sid, buzon)
    r = validar(kb, sid, sugerencia(f.id, datos=_sin_nombre_remitente(f)), fuente=_empresa_con_registrados(tmp_path))
    assert not any(o.startswith("discrepancia_nit") for o in r.observaciones), r.observaciones
    assert "revision:documento_remitente:dominio_parecido_al_de_la_entidad" in r.frenos


@pytest.mark.parametrize("buzon", ["juridica@empresa-sintetica-b.example", "juridica@sintetica-a.example"])
def test_dominio_de_otra_organizacion_sigue_siendo_discrepancia(tmp_path, buzon):
    kb, sid, f = preparar([TEXTO_ML_SIN_CORREO])
    _desde(kb, sid, buzon)
    r = validar(kb, sid, sugerencia(f.id, datos=_sin_nombre_remitente(f)), fuente=_empresa_con_registrados(tmp_path))
    assert "discrepancia_nit:remitente:dominio" in r.observaciones, buzon
    assert r.frenos


CITA_CLASIFICACION = "Presento controversia y apelación frente al dictamen de la junta regional"


def _clasificacion_con(fid: str, cita: str = CITA_CLASIFICACION):
    from radicacion.dominio.modelos import Evidencia
    kb, sid, f = preparar()
    s = sugerencia(f.id)
    s = s.model_copy(update={"evidencias_clasificacion": [Evidencia(fragmento_id=fid, documento_nombre="", cita=cita)]})
    return kb, sid, f, s


def test_cita_de_clasificacion_con_el_puntero_de_un_documento_se_ubica_por_su_texto_literal():
    kb, sid, f, s = _clasificacion_con("D1")
    r = validar(kb, sid, s)
    assert not any(o.endswith(":clasificacion") for o in r.observaciones), r.observaciones
    assert r.confianza_ajustada == 0.9178 and r.valido


def test_cita_de_clasificacion_apuntando_a_otro_fragmento_del_caso_se_corrige():
    kb, sid, f, _ = _clasificacion_con("x")
    otro = fragmento(sid, "Página de soporte sin datos del trámite", orden=1)
    kb.guardar_fragmentos([otro])
    s = sugerencia(f.id)
    s = s.model_copy(update={"evidencias_clasificacion": [
        s.evidencias_clasificacion[0].model_copy(update={"fragmento_id": otro.id})]})
    r = validar(kb, sid, s)
    assert not any(o.endswith(":clasificacion") for o in r.observaciones), r.observaciones
    assert campos(r)["tipo_tramite"].evidencia.fragmento_id == f.id


def test_cita_de_clasificacion_que_no_esta_escrita_se_rechaza():
    for fid in ("D1", "F1"):
        kb, sid, f, s = _clasificacion_con(fid, "Presento recurso de reposición contra la calificación de origen")
        r = validar(kb, sid, s)
        assert any(o.startswith("ia:") and o.endswith(":clasificacion") for o in r.observaciones), r.observaciones
        assert r.frenos and not r.valido


def test_cita_de_clasificacion_con_un_fragmento_de_otra_solicitud_se_rechaza():
    kb, sid, f, _ = _clasificacion_con("x")
    otra = registrar(kb, ["Texto ajeno: " + CITA_CLASIFICACION])
    s = sugerencia(f.id)
    s = s.model_copy(update={"evidencias_clasificacion": [
        s.evidencias_clasificacion[0].model_copy(update={"fragmento_id": kb.fragmentos(otra)[0].id})]})
    r = validar(kb, sid, s)
    assert any(o.endswith(":clasificacion") for o in r.observaciones) and r.frenos


def test_las_referencias_de_fragmento_de_la_ia_se_traducen_al_identificador_real():
    import json

    from radicacion.p2_analisis.herramientas import HerramientasCaso
    from radicacion.p2_analisis.sugerencia import parsear
    kb = KBMemoria()
    sid = registrar(kb, ["Presento controversia frente al dictamen de la junta.",
                         "Anexo uno: pruebas de la controversia.", "Anexo dos: pruebas de la controversia."])
    h = HerramientasCaso(sid, kb.fragmentos(sid))
    cuerpo, anexo1, _ = h.fragmentos

    def evidencia(ref, cita):
        crudo = json.dumps({"tipo_gestion": "medicina_laboral", "subtipo": "controversia", "confianza": 0.9,
                            "justificacion": "j", "evidencias_clasificacion": [{"fragmento_id": ref, "cita": cita}],
                            "datos": []})
        return parsear(crudo, h.fragmentos, reales=h.real).evidencias_clasificacion[0].fragmento_id

    assert evidencia("f1", "Presento controversia") == cuerpo.id
    assert evidencia("D1", "Presento controversia") == cuerpo.id
    assert evidencia("D2 p1", "Anexo uno") == anexo1.id
    assert evidencia("D2", "pruebas de la controversia") == anexo1.id
    assert evidencia("D1", "pruebas de la controversia") == "D1"
    assert evidencia("F9", "Presento controversia") == "F9"


def _fecha_en_lectura_dudosa(campo: str):
    kb, sid, f = preparar()
    anexo = fragmento(sid, "Fecha: 12/04/1990", documento="anexo_1.pdf", pagina=1, tipo_doc=TipoDocumento.ANEXO, orden=1)
    anexo.requiere_revision = True
    kb.guardar_fragmentos([anexo])
    s = sugerencia(f.id)
    s = s.model_copy(update={"datos": [*s.datos, dato(campo, "12/04/1990", anexo.id, "Fecha: 12/04/1990")]})
    return validar(kb, sid, s)


def test_campo_en_revision_que_no_se_envia_a_sgdea_no_limita_la_confianza():
    r = _fecha_en_lectura_dudosa("fecha_nacimiento_afectado")
    assert "lectura_dudosa" in campos(r)["fecha_nacimiento_afectado"].advertencias
    assert "revision:fecha_nacimiento_afectado:lectura_dudosa" in r.observaciones
    assert r.confianza_ajustada == 0.9178, r.observaciones


def test_campo_en_revision_que_se_envia_a_sgdea_sigue_limitando():
    r = _fecha_en_lectura_dudosa("fecha_dictamen")
    assert "revision:fecha_dictamen:lectura_dudosa" in r.observaciones and r.frenos


def _junta_como_remitente(nit: str, cita: str = "Jrci Del Valle"):
    from test_p2_remitente import CARTA_PROPIA, CITA, _datos_afectado, _preparar
    kb, sid, f = _preparar("Notificaciones Jrci Del Valle. " + CARTA_PROPIA, "notificaciones@junta-ficticia.example",
                           "Notificaciones Jrci Del Valle")
    s = sugerencia(f.id, cita=CITA, datos=[*_datos_afectado(f), dato("nit_remitente", nit, f.id, cita)])
    return validar(kb, sid, s)


def test_nit_de_junta_en_nit_remitente_se_valida_por_el_catalogo():
    r = _junta_como_remitente("805012111")
    assert not any(o.startswith("ia:valor_no_esta_en_cita:nit_remitente") for o in r.observaciones), r.observaciones
    assert campos(r)["documento_remitente"].valor == "805012111"


def test_nit_en_nit_remitente_que_no_es_de_la_junta_citada_se_rechaza():
    assert "ia:valor_no_esta_en_cita:nit_remitente" in _junta_como_remitente("811044203").observaciones
    assert "ia:valor_no_esta_en_cita:nit_remitente" in _junta_como_remitente("860069804").observaciones
    assert "ia:valor_no_esta_en_cita:nit_remitente" in _junta_como_remitente(
        "805012111", "Notificaciones").observaciones


_COPIADOS = ("nombre_remitente", "tipo_documento_remitente", "telefono_remitente", "correo_remitente",
             "direccion_remitente", "municipio_remitente")


def test_lo_copiado_del_afectado_hereda_la_confianza_del_documento_del_remitente():
    from test_p2_remitente import CARTA_PROPIA, CITA, _datos_afectado, _preparar
    kb, sid, f = _preparar(CARTA_PROPIA, "marta.ficticia@gmail.com", "Marta Ficticia Dos")
    c = campos(validar(kb, sid, sugerencia(f.id, cita=CITA, datos=_datos_afectado(f))))
    assert c["documento_remitente"].confianza <= 0.6
    copiados = [x for x in _COPIADOS if c[x].valor and "copiado_del_afectado" == c[x].regla]
    assert copiados and all(c[x].confianza <= c["documento_remitente"].confianza for x in copiados), \
        {x: c[x].confianza for x in _COPIADOS}


def test_el_afectado_que_escribe_con_su_documento_confirmado_conserva_lo_copiado():
    kb, sid, f = preparar()
    s = sugerencia(f.id)
    datos = [d for d in s.datos if d.campo not in ("nit_remitente", "nombre_remitente")]
    s = s.model_copy(update={"datos": [*datos, dato("documento_remitente", "1012345678", f.id, "cédula 1012345678")]})
    c = campos(validar(kb, sid, s))
    assert c["tipo_remitente"].valor == "afectado" and c["documento_remitente"].confianza == 0.95
    assert c["telefono_remitente"].regla == "copiado_del_afectado" and c["telefono_remitente"].confianza == 0.7


def _evento(cita: str, con_siniestro: bool = False, valor: str = "accidente"):
    texto = "Afectada Laura Sintética Uno, con cédula 1012345678. " + cita + ". " + CITA_CLASIFICACION
    if con_siniestro:
        texto += ". Siniestro 501234563"
    kb, sid, f = preparar([texto])
    datos = [dato("documento_afectado", "1012345678", f.id, "cédula 1012345678"),
             dato("nombre_afectado", "Laura Sintética Uno", f.id, "Afectada Laura Sintética Uno"),
             dato("tipo_evento", valor, f.id, cita)]
    if con_siniestro:
        datos.append(dato("numero_siniestro", "501234563", f.id, "Siniestro 501234563"))
    return campos(validar(kb, sid, sugerencia(f.id, datos=datos)))["tipo_evento"]


def test_tipo_de_evento_del_texto_sin_siniestro_confirmado_va_a_revision_con_opciones():
    for cita, confianza in (("Diagnóstico S62.3 de la mano derecha", 0.6), ("Origen: accidente de trabajo", 0.85)):
        c = _evento(cita)
        assert (c.valor, c.fuente) == ("accidente", "documento") and c.confianza == confianza, cita
        assert "evento_sin_siniestro_confirmado" in c.advertencias and c.opciones == ["accidente", "enfermedad"]


def test_tipo_de_evento_con_el_siniestro_confirmado_no_va_a_revision_salvo_que_el_texto_diga_otro():
    c = _evento("Origen: accidente de trabajo", con_siniestro=True)
    assert (c.valor, c.fuente, c.confianza, c.advertencias, c.opciones) == ("accidente", "institucional", 0.95, [], [])
    c = _evento("Origen: enfermedad laboral", con_siniestro=True, valor="enfermedad")
    assert c.valor == "accidente" and c.confianza <= 0.6 and c.opciones == ["accidente", "enfermedad"]


def _junta_registrada(tmp_path, correo: str, buzon: str = "notificaciones@junta-ficticia.example"):
    contenido = _laura() + f"""
  - {{nit: "805012111", razon_social: Junta Regional de Calificación de Invalidez del Valle del Cauca,
     correo: {correo}, telefono: "6025550000", departamento: "76", municipio: "76001"}}
"""
    from test_p2_remitente import CARTA_PROPIA, CITA, _datos_afectado, _preparar
    kb, sid, f = _preparar("Notificaciones Jrci Del Valle. " + CARTA_PROPIA, buzon, "Notificaciones Jrci Del Valle")
    s = sugerencia(f.id, cita=CITA, datos=[*_datos_afectado(f), dato("nit_junta", "805012111", f.id, "Jrci Del Valle")])
    return campos(validar(kb, sid, s, fuente=_fuente(tmp_path, contenido)))["correo_remitente"]


def test_buzon_de_la_entidad_distinto_del_registrado_va_con_el_registrado_como_opcion(tmp_path):
    c = _junta_registrada(tmp_path, "radicacion@junta-ficticia.example")
    assert c.valor == "notificaciones@junta-ficticia.example" and c.fuente == "canal" and not c.advertencias
    assert c.opciones == ["notificaciones@junta-ficticia.example", "radicacion@junta-ficticia.example"]


def test_buzon_con_el_nombre_de_la_entidad_y_otro_sufijo_se_propone_y_va_a_revision(tmp_path):
    c = _junta_registrada(tmp_path, "notificaciones@junta-ficticia.com", buzon="notificaciones@junta-ficticia.com.co")
    assert c.valor == "notificaciones@junta-ficticia.com.co" and c.fuente == "canal"
    assert c.advertencias == ["dominio_parecido_al_de_la_entidad"]
    assert c.opciones == ["notificaciones@junta-ficticia.com.co", "notificaciones@junta-ficticia.com"]


def test_correo_del_buzon_que_es_el_registrado_no_va_a_revision(tmp_path):
    c = _junta_registrada(tmp_path, "notificaciones@junta-ficticia.example")
    assert c.valor == "notificaciones@junta-ficticia.example" and c.confianza == 0.95 and not c.advertencias
    assert c.opciones == []


def _evento_de_la_fuente(tmp_path, tipos: str):
    contenido = _laura().replace(
        'tipo_evento: accidente, estado: activo}', f'tipo_evento: accidente, tipos_evento: {tipos}, estado: activo}}')
    assert "tipos_evento" in contenido
    kb, sid, f = preparar()
    return campos(validar(kb, sid, sugerencia(f.id), fuente=_fuente(tmp_path, contenido)))["tipo_evento"]


def test_siniestro_con_eventos_de_tipos_distintos_va_a_revision_con_todos_los_tipos(tmp_path):
    c = _evento_de_la_fuente(tmp_path, "[enfermedad, accidente]")
    assert (c.valor, c.fuente) == ("accidente", "institucional") and c.confianza <= 0.6
    assert "siniestro_con_varios_tipos_de_evento" in c.advertencias and c.opciones == ["accidente", "enfermedad"]


def test_siniestro_con_eventos_de_un_solo_tipo_se_radica_con_el_de_la_fuente(tmp_path):
    c = _evento_de_la_fuente(tmp_path, "[accidente]")
    assert (c.valor, c.fuente, c.confianza, c.advertencias, c.opciones) == ("accidente", "institucional", 0.95, [], [])


_TEXTO = "Afectada Laura Sintética Uno, con cédula 1012345678, celular {}. " + CITA_CLASIFICACION


def _con_telefono(tmp_path, escrito: str, registrado: str):
    kb, sid, f = preparar([_TEXTO.format(escrito)])
    datos = [dato("documento_afectado", "1012345678", f.id, "cédula 1012345678"),
             dato("nombre_afectado", "Laura Sintética Uno", f.id, "Laura Sintética Uno"),
             dato("telefono_afectado", escrito, f.id, f"celular {escrito}")]
    r = validar(kb, sid, sugerencia(f.id, datos=datos, cita=CITA_CLASIFICACION), fuente=_fuente(tmp_path, _laura(registrado)))
    return campos(r)["telefono_afectado"]


def test_telefono_escrito_distinto_del_registrado_no_va_a_revision_y_queda_como_opcion(tmp_path):
    c = _con_telefono(tmp_path, "311 222 3344", "3005550101")
    assert (c.valor, c.fuente, c.opciones) == ("3005550101", "institucional", ["3005550101", "3112223344"])
    assert not c.advertencias and c.confianza == 0.7


def test_telefono_escrito_completa_el_que_no_esta_registrado(tmp_path):
    c = _con_telefono(tmp_path, "311 222 3344", "")
    assert (c.valor, c.fuente, c.opciones) == ("3112223344", "documento", []) and c.evidencia.cita == "celular 311 222 3344"
    assert "contacto_solo_en_la_solicitud" in c.advertencias and c.confianza <= 0.6


def test_telefono_escrito_igual_al_registrado_no_va_a_revision(tmp_path):
    for escrito, registrado in (("300 555 0101", "3005550101"), ("601 555 0101", "5550101")):
        c = _con_telefono(tmp_path, escrito, registrado)
        assert c.valor == registrado and not c.advertencias and not c.opciones, (escrito, c)


def test_correo_del_afectado_distinto_al_registrado_lo_elige_la_persona(tmp_path):
    kb, sid, f = preparar(["Afectada Laura Sintética Uno, con cédula 1012345678, correo laura.nuevo@correo-sintetico.example. "
                           + CITA_CLASIFICACION])
    datos = [dato("documento_afectado", "1012345678", f.id, "cédula 1012345678"),
             dato("nombre_afectado", "Laura Sintética Uno", f.id, "Laura Sintética Uno"),
             dato("correo_afectado", "laura.nuevo@correo-sintetico.example", f.id,
                  "correo laura.nuevo@correo-sintetico.example")]
    r = validar(kb, sid, sugerencia(f.id, datos=datos, cita=CITA_CLASIFICACION), fuente=_fuente(tmp_path, _laura()))
    c = campos(r)["correo_afectado"]
    assert (c.valor, c.fuente) == ("laura.nuevo@correo-sintetico.example", "documento")
    assert c.opciones == ["laura.nuevo@correo-sintetico.example", "laura.uno@correo-sintetico.example"]
    assert "contacto_distinto_al_registrado" in c.advertencias


@pytest.mark.parametrize(("texto", "esperado"), [
    ("", None),
    (", correo LAURA.UNO@correo-sintetico.example", "laura.uno@correo-sintetico.example"),
    (", correo otra.laura.uno@correo-sintetico.example", None),
    (", correo laura.uno@correo-sintetico.example.co", None),
])
def test_correo_registrado_del_afectado_solo_se_toma_si_esta_escrito(tmp_path, texto, esperado):
    kb, sid, f = preparar([f"Afectada Laura Sintética Uno, con cédula 1012345678{texto}. " + CITA_CLASIFICACION])
    datos = [dato("documento_afectado", "1012345678", f.id, "cédula 1012345678"),
             dato("nombre_afectado", "Laura Sintética Uno", f.id, "Laura Sintética Uno")]
    r = validar(kb, sid, sugerencia(f.id, datos=datos, cita=CITA_CLASIFICACION), fuente=_fuente(tmp_path, _laura()))
    c = campos(r)["correo_afectado"]
    assert c.valor == esperado
    if esperado:
        assert (c.confianza, c.evidencia.fragmento_id) == (0.9, f.id) and not c.advertencias


def test_correo_del_afectado_repetido_pero_distinto_del_registrado_se_confirma(tmp_path):
    nuevo = "laura.nuevo@correo-sintetico.example"
    kb, sid, f = preparar([f"Afectada Laura Sintética Uno, con cédula 1012345678, correo {nuevo}. " + CITA_CLASIFICACION])
    kb.guardar_fragmentos([fragmento(sid, f"Laura Sintética Uno <{nuevo}>, cédula 1012345678", documento=f"anexo{i}.pdf")
                           for i in (1, 2)])
    datos = [dato("documento_afectado", "1012345678", f.id, "cédula 1012345678"),
             dato("nombre_afectado", "Laura Sintética Uno", f.id, "Laura Sintética Uno"),
             dato("correo_afectado", nuevo, f.id, f"correo {nuevo}")]
    r = validar(kb, sid, sugerencia(f.id, datos=datos, cita=CITA_CLASIFICACION), fuente=_fuente(tmp_path, _laura()))
    c = campos(r)["correo_afectado"]
    assert (c.valor, c.opciones) == (nuevo, [nuevo, "laura.uno@correo-sintetico.example"])
    assert "contacto_distinto_al_registrado" in c.advertencias and r.frenos


def test_correo_de_la_entidad_registrado_y_escrito_vale_mas_que_solo_registrado():
    esperado = {True: 0.9, False: 0.7}
    for escrito, texto in ((True, None), (False, [TEXTO_ML_SIN_CORREO])):
        kb, sid, f = preparar(texto)
        c = campos(validar(kb, sid, sugerencia(f.id)))["correo_remitente"]
        assert (c.valor, c.confianza) == ("notificaciones@empresa-sintetica-a.example", esperado[escrito])
        assert (c.evidencia.fragmento_id == f.id) is escrito


def test_lo_que_escribe_el_afectado_de_si_mismo_tambien_es_su_contacto(tmp_path):
    """Quien envía es el afectado: su teléfono escrito sirve para los dos roles y su buzón es su correo."""
    kb, sid, f = preparar(["Soy Laura Sintética Uno, con cédula 1012345678, celular 311 222 3344. " + CITA_CLASIFICACION])
    _desde(kb, sid, "laura.buzon@correo-sintetico.example")
    datos = [dato(f"{x}_{rol}", v, f.id, c) for rol in ("afectado", "remitente") for x, v, c in (
        ("documento", "1012345678", "cédula 1012345678"), ("nombre", "Laura Sintética Uno", "Laura Sintética Uno"))]
    datos.append(dato("telefono_remitente", "311 222 3344", f.id, "celular 311 222 3344"))
    c = campos(validar(kb, sid, sugerencia(f.id, datos=datos, cita=CITA_CLASIFICACION),
                       fuente=_fuente(tmp_path, "personas: []\n")))
    assert c["telefono_remitente"].valor == c["telefono_afectado"].valor == "3112223344"
    assert c["correo_afectado"].valor == "laura.buzon@correo-sintetico.example"
    assert c["correo_afectado"].regla == "correo_de_quien_envia"


def test_correo_escrito_igual_al_buzon_de_quien_escribe_no_se_confirma(tmp_path):
    correo = "laura.buzon@correo-sintetico.example"
    kb, sid, f = preparar([f"Soy Laura Sintética Uno, con cédula 1012345678, correo {correo}. " + CITA_CLASIFICACION])
    _desde(kb, sid, correo)
    datos = [dato("documento_afectado", "1012345678", f.id, "cédula 1012345678"),
             dato("nombre_afectado", "Laura Sintética Uno", f.id, "Laura Sintética Uno"),
             dato("correo_afectado", correo, f.id, f"correo {correo}")]
    c = campos(validar(kb, sid, sugerencia(f.id, datos=datos, cita=CITA_CLASIFICACION),
                       fuente=_fuente(tmp_path, "personas: []\n")))["correo_afectado"]
    assert c.valor == correo and "contacto_solo_en_la_solicitud" not in c.advertencias


def test_fijo_de_7_digitos_de_la_carta_se_completa_con_el_departamento(tmp_path):
    fuente = _fuente(tmp_path, _laura(telefono=""))
    kb, sid, f = preparar()
    campo = fragmento(sid, "telefono: 5550101", documento="campos", tipo_doc=TipoDocumento.CAMPOS_FORMULARIO)
    campo.tipo = TipoFragmento.CAMPO
    lugar = fragmento(sid, "departamento: Antioquia", documento="campos", tipo_doc=TipoDocumento.CAMPOS_FORMULARIO)
    lugar.tipo = TipoFragmento.CAMPO
    kb.guardar_fragmentos([campo, lugar])
    c = campos(validar(kb, sid, sugerencia(f.id), fuente=fuente))
    assert c["telefono_afectado"].valor == "6045550101" and not c["telefono_afectado"].advertencias
