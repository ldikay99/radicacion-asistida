"""P2: identidad antes de tomar datos de la fuente institucional."""
from __future__ import annotations

import pytest
from p2_apoyo import TEXTO_ML_CONTROVERSIA, TEXTO_ML_SIN_CORREO, dato_p1, fragmento
from test_p2_validacion import FUENTE, campos, dato, preparar, sugerencia, validar

from radicacion.campos.contacto import es_dominio_publico, mismo_dominio, validar_telefono
from radicacion.campos.personas import (
    CERCANO,
    DISTINTO,
    FINAL_PERDIDO,
    IGUAL,
    OTRA_ESCRITURA,
    PALABRA_PARTIDA,
    PARCIAL,
    contrastar_nombres,
    variacion_de_nombre,
)
from radicacion.dominio.modelos import TipoDocumento, TipoFragmento, TipoGestion

CITA = "controversia del dictamen junta regional"


@pytest.mark.parametrize("a, b, esperado", [
    ("Laura Sintética Uno", "LAURA SINTETICA UNO", IGUAL),
    ("Uno Laura Sintética", "Laura Sintética Uno", IGUAL),
    ("Ana de la Cruz Ejemplo", "Ana Cruz Ejemplo", IGUAL),
    ("Laura Sintética Uni", "Laura Sintética Uno", CERCANO),
    ("Luara Sintética Uno", "Laura Sintética Uno", CERCANO),
    ("Laura", "Laura Sintética Uno", PARCIAL),
    ("Laura Sintética Uno Firma", "Laura Sintética Uno", PARCIAL),
    ("Rosa Pérez Ejemplo", "Laura Sintética Uno", DISTINTO),
    ("Laura Pérez Uno", "Laura Sintética Uno", DISTINTO),
    ("", "Laura Sintética Uno", DISTINTO),
])
def test_contrastar_nombres(a, b, esperado):
    assert contrastar_nombres(a, b) == esperado


def test_la_razon_social_se_contrasta_sin_forma_societaria():
    assert contrastar_nombres("Empresa Sintética A SAS", "Empresa Sintética A S.A.S.", razon_social=True) == IGUAL
    assert contrastar_nombres("Empresa Sintética A Ltda", "Empresa Sintética A S.A.S.", razon_social=True) == IGUAL
    assert contrastar_nombres("Empresa Sintética B", "Empresa Sintética A S.A.S.", razon_social=True) == DISTINTO


def test_documento_de_otra_persona_sin_siniestro_no_copia_sus_datos():
    kb, sid, f = preparar(["Afectada Rosa Pérez Ejemplo, con cédula 1012345678, " + CITA])
    s = sugerencia(f.id, cita=CITA, datos=[
        dato("documento_afectado", "1012345678", f.id, "cédula 1012345678"),
        dato("nombre_afectado", "Rosa Pérez Ejemplo", f.id, "Afectada Rosa Pérez Ejemplo")])
    r = validar(kb, sid, s)
    c = campos(r)
    assert "fuente:identidad_no_confirmada:afectado" in r.observaciones
    assert "identidad_no_confirmada" in c["documento_afectado"].advertencias
    for campo in ("telefono_afectado", "correo_afectado", "direccion_afectado", "municipio_afectado", "genero_afectado"):
        assert c[campo].fuente != "institucional", campo
    assert c["documento_afectado"].confianza <= 0.6 and r.frenos


def test_nombre_sin_apellidos_no_identifica_a_la_persona():
    kb, sid, f = preparar(["Afectada Laura, con cédula 1012345678, " + CITA])
    s = sugerencia(f.id, cita=CITA, datos=[dato("documento_afectado", "1012345678", f.id, "cédula 1012345678"),
                                           dato("nombre_afectado", "Laura", f.id, "Afectada Laura")])
    r = validar(kb, sid, s)
    c = campos(r)
    assert "fuente:identidad_no_confirmada:afectado" in r.observaciones
    assert "nombre_incompleto_institucional" in c["nombre_afectado"].advertencias
    assert c["telefono_afectado"].fuente != "institucional"


def test_siniestro_propio_confirma_la_identidad_y_corrige_una_letra_del_nombre():
    kb, sid, f = preparar(["Afectada Laura Sintética Uni, con cédula 1012345678, siniestro 501234563, " + CITA])
    s = sugerencia(f.id, cita=CITA, datos=[
        dato("documento_afectado", "1012345678", f.id, "cédula 1012345678"),
        dato("nombre_afectado", "Laura Sintética Uni", f.id, "Afectada Laura Sintética Uni"),
        dato("numero_siniestro", "501234563", f.id, "siniestro 501234563")])
    r = validar(kb, sid, s)
    c = campos(r)
    assert (c["nombre_afectado"].valor, c["nombre_afectado"].fuente) == ("Laura Sintética Uno", "institucional")
    assert "fuente:nombre_de_la_fuente:nombre_afectado:siniestro" in r.observaciones
    assert c["telefono_afectado"].fuente == "institucional"
    assert not any(o.startswith("fuente:identidad_no_confirmada") for o in r.observaciones)


def test_siniestro_propio_no_reemplaza_un_nombre_distinto():
    """El siniestro confirma el número, pero un nombre totalmente distinto no se cambia: va a revisión."""
    kb, sid, f = preparar(["Afectada Rosa Pérez Ejemplo, con cédula 1012345678, siniestro 501234563, " + CITA])
    s = sugerencia(f.id, cita=CITA, datos=[
        dato("documento_afectado", "1012345678", f.id, "cédula 1012345678"),
        dato("nombre_afectado", "Rosa Pérez Ejemplo", f.id, "Afectada Rosa Pérez Ejemplo"),
        dato("numero_siniestro", "501234563", f.id, "siniestro 501234563")])
    r = validar(kb, sid, s)
    c = campos(r)
    assert c["nombre_afectado"].valor == "Rosa Pérez Ejemplo"
    assert "nombre_no_coincide_institucional" in c["nombre_afectado"].advertencias
    assert r.frenos


def test_dos_lecturas_distintas_del_documento_son_una_discrepancia():
    kb, sid, _ = preparar(["Afectada con cédula 1012345678; al final firma C.C. 1012345679. " + CITA])
    p1 = [dato_p1(kb, sid, "documento_identidad", "CC 1012345678", "cédula 1012345678"),
          dato_p1(kb, sid, "documento_identidad", "CC 1012345679", "C.C. 1012345679")]
    c = campos(validar(kb, sid, None, p1=p1))
    assert "discrepancia_documento" in c["documento_afectado"].advertencias


def _con_remitente(kb, sid, correo):
    solicitud = kb.obtener_solicitud(sid)
    kb.guardar_solicitud(solicitud.model_copy(update={"remitente": correo}))


def test_nit_de_la_empresa_que_envia_desde_su_dominio_se_identifica():
    kb, sid, f = preparar()
    _con_remitente(kb, sid, "radicacion@empresa-sintetica-a.example")
    r = validar(kb, sid, sugerencia(f.id))
    assert not any(o.startswith("discrepancia_nit") for o in r.observaciones), r.observaciones
    assert r.confianza_ajustada == 0.9212


def _sin_nombre_remitente(f):
    return [d for d in sugerencia(f.id).datos if d.campo != "nombre_remitente"]


def test_nit_sin_razon_social_desde_otro_dominio_es_discrepancia():
    kb, sid, f = preparar([TEXTO_ML_SIN_CORREO])
    _con_remitente(kb, sid, "juridica@otra-empresa-sintetica.example")
    r = validar(kb, sid, sugerencia(f.id, datos=_sin_nombre_remitente(f)))
    c = campos(r)
    assert "discrepancia_nit:remitente:dominio" in r.observaciones
    assert "nit_no_corresponde_al_remitente" in c["documento_remitente"].advertencias
    assert r.frenos


def test_razon_social_igual_desde_otro_dominio_se_propone_y_va_a_revision():
    kb, sid, f = preparar()
    _con_remitente(kb, sid, "juridica@otra-empresa-sintetica.example")
    r = validar(kb, sid, sugerencia(f.id))
    c = campos(r)
    assert not any(o.startswith("discrepancia_nit") for o in r.observaciones), r.observaciones
    assert c["documento_remitente"].valor == "860069804"
    assert "buzon_sin_vinculo_con_la_entidad" in c["documento_remitente"].advertencias
    assert "revision:documento_remitente:buzon_sin_vinculo_con_la_entidad" in r.frenos
    assert c["correo_remitente"].valor == "notificaciones@empresa-sintetica-a.example"
    assert c["correo_remitente"].opciones == ["notificaciones@empresa-sintetica-a.example",
                                              "juridica@otra-empresa-sintetica.example"]


def test_el_dominio_solo_no_identifica_a_la_empresa():
    kb, sid, f = preparar([TEXTO_ML_CONTROVERSIA.replace("Empresa Sintética A S.A.S.", "la empresa")])
    _con_remitente(kb, sid, "radicacion@empresa-sintetica-a.example")
    datos = [d for d in _sin_nombre_remitente(f) if d.campo != "nit_remitente"]
    r = validar(kb, sid, sugerencia(f.id, datos=datos))
    assert campos(r)["telefono_remitente"].fuente != "institucional"
    assert campos(r)["documento_remitente"].valor is None
    r = validar(kb, sid, sugerencia(f.id, datos=_sin_nombre_remitente(f)))
    assert "fuente:identidad_no_confirmada:remitente" not in r.observaciones


def test_en_el_formulario_web_el_dominio_no_cuenta():
    """El correo del formulario web lo escribe el usuario: no contradice ni respalda el NIT."""
    from radicacion.dominio.modelos import Canal
    kb, sid, f = preparar()
    solicitud = kb.obtener_solicitud(sid)
    kb.guardar_solicitud(solicitud.model_copy(update={"remitente": "juridica@otra-empresa-sintetica.example",
                                                      "canal": Canal.FORMULARIO_WEB}))
    r = validar(kb, sid, sugerencia(f.id, datos=_sin_nombre_remitente(f)))
    assert not any(o.startswith("discrepancia_nit") for o in r.observaciones), r.observaciones


def test_correo_publico_no_contradice_el_nit():
    kb, sid, f = preparar()
    _con_remitente(kb, sid, "empresa.sintetica.a@gmail.com")
    assert not any(o.startswith("discrepancia_nit") for o in validar(kb, sid, sugerencia(f.id)).observaciones)


def test_nit_de_una_junta_con_otra_junta_como_remitente_es_discrepancia():
    texto = ("Junta Regional de Calificación de Invalidez de Antioquia remite el expediente, NIT 830.106.999-1. "
             "Afectada Laura Sintética Uno, con cédula 1012345678, siniestro 501234563. " + CITA)
    kb, sid, f = preparar([texto])
    s = sugerencia(f.id, cita=CITA, datos=[
        dato("documento_afectado", "1012345678", f.id, "cédula 1012345678"),
        dato("nombre_afectado", "Laura Sintética Uno", f.id, "Afectada Laura Sintética Uno"),
        dato("numero_siniestro", "501234563", f.id, "siniestro 501234563"),
        dato("nit_remitente", "830.106.999-1", f.id, "NIT 830.106.999-1"),
        dato("nombre_remitente", "Junta Regional de Calificación de Invalidez de Antioquia", f.id,
             "Junta Regional de Calificación de Invalidez de Antioquia")])
    r = validar(kb, sid, s)
    assert "discrepancia_nit:remitente:junta" in r.observaciones and r.frenos


def test_dominios():
    assert mismo_dominio("a@empresa.example", "b@juridica.empresa.example") is True
    assert mismo_dominio("a@empresa.example", "b@otra.example") is False
    assert mismo_dominio("a@gmail.com", "b@empresa.example") is None and es_dominio_publico("x@hotmail.com")
    assert mismo_dominio(None, "b@empresa.example") is None


def test_cita_rechazada_con_el_mismo_valor_confirmado_por_otra_fuente_no_castiga():
    kb, sid, f = preparar()
    p1 = [dato_p1(kb, sid, "documento_identidad", "CC 1012345678", "cédula 1012345678")]
    datos = [d for d in sugerencia(f.id).datos if d.campo != "documento_afectado"]
    datos.append(dato("documento_afectado", "1012345678", f.id, "siniestro 501234563"))
    r = validar(kb, sid, sugerencia(f.id, datos=datos), p1=p1)
    assert "ia:valor_no_esta_en_cita:documento_afectado" in r.observaciones
    assert campos(r)["documento_afectado"].valor == "1012345678" and r.confianza_ajustada > 0.6


def test_cita_rechazada_con_otro_valor_si_castiga():
    kb, sid, f = preparar()
    p1 = [dato_p1(kb, sid, "documento_identidad", "CC 1012345678", "cédula 1012345678")]
    datos = [d for d in sugerencia(f.id).datos if d.campo != "documento_afectado"]
    datos.append(dato("documento_afectado", "1012345679", f.id, "siniestro 501234563"))
    r = validar(kb, sid, sugerencia(f.id, datos=datos), p1=p1)
    assert "ia:valor_no_esta_en_cita:documento_afectado" in r.observaciones and r.frenos


def _con_anexo_ocr(texto_anexo):
    kb, sid, f = preparar()
    anexo = fragmento(sid, texto_anexo, documento="dictamen.pdf", pagina=1, tipo_doc=TipoDocumento.ANEXO, orden=1)
    anexo.origen_texto = "ocr"
    kb.guardar_fragmentos([anexo])
    return kb, sid, f, anexo


def test_campo_no_obligatorio_que_se_radica_cuenta_en_la_confianza():
    kb, sid, f, anexo = _con_anexo_ocr("Fecha del dictamen: 15/10/2026")
    datos = [*sugerencia(f.id).datos, dato("fecha_dictamen", "15/10/2026", anexo.id, "Fecha del dictamen: 15/10/2026")]
    r = validar(kb, sid, sugerencia(f.id, datos=datos))
    c = campos(r)
    assert c["fecha_dictamen"].valor and not c["fecha_dictamen"].obligatorio
    assert c["fecha_dictamen"].confianza <= 0.85 and r.minima <= 0.85


def test_la_misma_fecha_en_texto_nativo_no_limita():
    kb, sid, f = preparar([TEXTO_ML_CONTROVERSIA + " Fecha del dictamen: 15/10/2026"])
    datos = [*sugerencia(f.id).datos, dato("fecha_dictamen", "15/10/2026", f.id, "Fecha del dictamen: 15/10/2026")]
    r = validar(kb, sid, sugerencia(f.id, datos=datos))
    assert campos(r)["fecha_dictamen"].confianza == 0.9 and r.minima == 0.9


def _formulario(kb, sid, lineas):
    frags = [fragmento(sid, t, documento="campos", tipo_doc=TipoDocumento.CAMPOS_FORMULARIO) for t in lineas]
    for x in frags:
        x.tipo = TipoFragmento.CAMPO
    kb.guardar_fragmentos(frags)


def test_tipo_ninguno_no_exige_numero():
    kb, sid, f = preparar(["Derecho de petición: presento queja por la atención"])
    _formulario(kb, sid, ["tipo_documento: Ninguno", "nombres: Pedro Sintético Tres"])
    s = sugerencia(f.id, tipo=TipoGestion.PQRD, subtipo="queja", datos=[], cita="presento queja por la atención")
    r = validar(kb, sid, s)
    assert "requerido_pendiente:documento_afectado" not in r.observaciones
    assert "documento_afectado" not in r.datos_pendientes


def test_el_nit_es_afectado_en_pqrd_pero_no_en_medicina_laboral():
    texto = "Derecho de petición de la empresa NIT 860.069.804-2: presento queja por la atención"
    for tipo, subtipo, esperado in ((TipoGestion.PQRD, "queja", "860069804"),
                                    (TipoGestion.MEDICINA_LABORAL, "controversia", None)):
        kb, sid, f = preparar([texto])
        p1 = [dato_p1(kb, sid, "documento_identidad", "NIT 860069804", "NIT 860.069.804-2")]
        s = sugerencia(f.id, tipo=tipo, subtipo=subtipo, datos=[], cita="presento queja por la atención")
        valor = campos(validar(kb, sid, s, p1=p1))["documento_afectado"].valor
        if esperado:
            assert valor and esperado in valor.replace(".", ""), tipo
        else:
            assert valor is None, tipo


def test_fijo_con_indicativo_antiguo_se_convierte():
    r = validar_telefono("57 4 444 1234")
    assert r.valido and (r.normalizado, r.detalle["indicativo_antiguo"]) == ("6044441234", "si")
    assert validar_telefono("(574) 4441234").normalizado == "6044441234"
    assert "indicativo_antiguo" not in validar_telefono("573001234567").detalle


def test_formulario_web_con_numero_de_otra_persona_no_copia_sus_datos():
    kb, sid, f = preparar(["Derecho de petición: presento queja por la atención"])
    _formulario(kb, sid, ["tipo_documento: Cédula de ciudadanía", "numero_documento: 52.123.456",
                          "nombres: Laura Sintética Uno"])
    s = sugerencia(f.id, tipo=TipoGestion.PQRD, subtipo="queja", datos=[], cita="presento queja por la atención")
    r = validar(kb, sid, s)
    c = campos(r)
    assert "fuente:identidad_no_confirmada:afectado" in r.observaciones and r.frenos
    assert all(c[x].fuente != "institucional" for x in ("telefono_afectado", "correo_afectado", "direccion_afectado"))


def _carta_apoderado(nombre_apoderado):
    texto = (f"Yo, {nombre_apoderado}, identificado con cédula 80999888, en calidad de apoderado de la afectada "
             f"Laura Sintética Uno, con cédula 1012345678, siniestro 501234563, {CITA}")
    kb, sid, f = preparar([texto])
    s = sugerencia(f.id, cita=CITA, datos=[
        dato("documento_afectado", "1012345678", f.id, "cédula 1012345678"),
        dato("nombre_afectado", "Laura Sintética Uno", f.id, "afectada Laura Sintética Uno"),
        dato("numero_siniestro", "501234563", f.id, "siniestro 501234563"),
        dato("documento_remitente", "80999888", f.id, "cédula 80999888"),
        dato("nombre_remitente", nombre_apoderado, f.id, f"Yo, {nombre_apoderado}"),
        dato("tipo_remitente", "apoderado", f.id, "en calidad de apoderado")])
    return validar(kb, sid, s)


def test_remitente_persona_se_contrasta_igual_que_el_afectado():
    r = _carta_apoderado("Rosa Pérez Ejemplo")
    c = campos(r)
    assert "fuente:identidad_no_confirmada:remitente" in r.observaciones and r.frenos
    assert "identidad_no_confirmada" in c["documento_remitente"].advertencias
    assert all(c[x].fuente != "institucional" for x in ("telefono_remitente", "direccion_remitente"))


def test_remitente_persona_con_nombre_completo_se_identifica():
    r = _carta_apoderado("Pedro Sintético Tres")
    c = campos(r)
    assert not any(o.startswith("fuente:identidad_no_confirmada") for o in r.observaciones), r.observaciones
    assert c["telefono_remitente"].fuente == "institucional" and c["documento_remitente"].confianza == 0.95


def test_calidad_de_tercero_citada_mal_pero_derivada_por_la_regla_no_castiga():
    kb, sid, f = preparar()
    datos = [*sugerencia(f.id).datos, dato("tipo_remitente", "tercero", f.id, "Empresa remitente")]
    r = validar(kb, sid, sugerencia(f.id, datos=datos))
    assert "ia:valor_no_esta_en_cita:tipo_remitente" in r.observaciones
    assert campos(r)["tipo_remitente"].valor == "tercero" and campos(r)["tipo_remitente"].fuente == "derivado"
    assert r.confianza_ajustada == 0.9178 and "tipo_remitente" not in r.datos_pendientes


def test_calidad_citada_mal_con_otro_valor_si_castiga():
    kb, sid, f = preparar()
    datos = [*sugerencia(f.id).datos, dato("tipo_remitente", "apoderado", f.id, "Empresa remitente")]
    r = validar(kb, sid, sugerencia(f.id, datos=datos))
    assert r.frenos and "tipo_remitente" in r.datos_pendientes


def test_dos_usuarios_de_un_proveedor_colombiano_no_son_el_mismo_dominio():
    assert mismo_dominio("ana@une.net.co", "pedro@une.net.co") is None
    assert all(es_dominio_publico(f"x@{d}") for d in ("une.net.co", "etb.net.co", "emcali.net.co", "telmex.net.co",
                                                       "hotmail.es", "outlook.es", "yahoo.es"))


FUENTE_PRUEBAS = """
personas:
  - {documento: "08051212345", tipo_documento: TI, nombre: Mateo Sintético Ruiz Ejemplo, genero: M,
     fecha_nacimiento: "2008-05-12", correo: mateo@correo-sintetico.example, telefono: "3005550111",
     direccion: "Calle 1 # 2-3", departamento: "11", municipio: "11001"}
  - {documento: "1012345678", tipo_documento: CC, nombre: Laura Sintética Uno, genero: F, fecha_nacimiento: "1990-04-23",
     correo: laura.uno@correo-sintetico.example, telefono: "3005550101", direccion: "Calle 100 # 10-20",
     departamento: "11", municipio: "11001"}
  - {documento: "1012345679", tipo_documento: CC, nombre: Rosa Pérez Ejemplo, genero: F,
     correo: rosa@correo-sintetico.example, telefono: "3005550199", departamento: "05", municipio: "05001"}
siniestros:
  - {numero: "501234563", documento_afectado: "1012345678", tipo_evento: accidente, estado: activo}
empresas:
  - {nit: "860069804", razon_social: Empresa Sintética A S.A.S., correo: notificaciones@empresa-sintetica-a.example,
     telefono: "6015550201", direccion: "Carrera 7 # 71-21", departamento: "11", municipio: "11001"}
"""


@pytest.fixture
def fuente(tmp_path):
    from radicacion.adaptadores.fuente_institucional_local import FuenteInstitucionalLocal
    ruta = tmp_path / "fuente.yaml"
    ruta.write_text(FUENTE_PRUEBAS, encoding="utf-8")
    return FuenteInstitucionalLocal(ruta)


def _motivos(r, s, umbral=0.9):
    from radicacion.p2_analisis.confianza import motivos_radicador
    from radicacion.parametros import Parametros, ParametrosFijos
    return motivos_radicador(r, s, Parametros(ParametrosFijos({"umbral_confianza": umbral,
                                                               "asignacion_automatica_activa": True})))


def test_la_ti_de_otra_persona_no_se_confirma_con_su_propio_nip(fuente):
    """El NIP trae la fecha de nacimiento del titular del número, sea quien sea: no confirma la identidad."""
    texto = "Afectado Mateo, tarjeta de identidad 08051212345, " + CITA
    kb, sid, f = preparar([texto])
    s = sugerencia(f.id, cita=CITA, datos=[dato("documento_afectado", "08051212345", f.id,
                                                "tarjeta de identidad 08051212345"),
                                           dato("nombre_afectado", "Mateo", f.id, "Afectado Mateo")])
    r = validar(kb, sid, s, fuente=fuente)
    c = campos(r)
    assert "fuente:identidad_no_confirmada:afectado" in r.observaciones
    assert c["nombre_afectado"].fuente != "institucional" and c["telefono_afectado"].fuente != "institucional"
    assert c["documento_afectado"].confianza <= 0.6 and "identidad_no_confirmada" in _motivos(r, s)


def test_carta_con_la_cedula_de_quien_firma_por_la_empresa_sigue_automatica():
    texto = TEXTO_ML_CONTROVERSIA + "\nFirma: Jefe de Talento Humano, C.C. 80999888."
    kb, sid, f = preparar([texto])
    p1 = [dato_p1(kb, sid, "documento_identidad", "CC 1012345678", "cédula 1012345678"),
          dato_p1(kb, sid, "documento_identidad", "CC 80999888", "C.C. 80999888")]
    s = sugerencia(f.id)
    r = validar(kb, sid, s, p1=p1)
    assert not any(o.startswith("discrepancia") for o in r.observaciones), r.observaciones
    assert r.confianza_ajustada == 0.9178 and _motivos(r, s) == []


def test_numero_a_un_digito_que_la_fuente_identifica_como_otra_persona_se_ignora(fuente):
    texto = TEXTO_ML_CONTROVERSIA + "\nTestigo: C.C. 1012345679."
    kb, sid, f = preparar([texto])
    p1 = [dato_p1(kb, sid, "documento_identidad", "CC 1012345678", "cédula 1012345678"),
          dato_p1(kb, sid, "documento_identidad", "CC 1012345679", "C.C. 1012345679")]
    r = validar(kb, sid, sugerencia(f.id), fuente=fuente, p1=p1)
    assert not any(o.startswith("discrepancia_documento") for o in r.observaciones), r.observaciones


def test_otro_numero_con_la_etiqueta_del_afectado_es_discrepancia():
    texto = TEXTO_ML_CONTROVERSIA + "\nEl trabajador se identifica con C.C. 88888123."
    kb, sid, f = preparar([texto])
    p1 = [dato_p1(kb, sid, "documento_identidad", "CC 1012345678", "cédula 1012345678"),
          dato_p1(kb, sid, "documento_identidad", "CC 88888123", "El trabajador se identifica con C.C. 88888123")]
    r = validar(kb, sid, sugerencia(f.id), p1=p1)
    assert "discrepancia_documento:documento_afectado" in r.observaciones


def _fecha_nacimiento(nombre, fecha_texto, fuente):
    texto = f"Afectada {nombre}, nacida el {fecha_texto}, con cédula 1012345678, " + CITA
    kb, sid, f = preparar([texto])
    s = sugerencia(f.id, cita=CITA, datos=[
        dato("documento_afectado", "1012345678", f.id, "cédula 1012345678"),
        dato("nombre_afectado", nombre, f.id, f"Afectada {nombre}"),
        dato("fecha_nacimiento_afectado", fecha_texto, f.id, f"nacida el {fecha_texto}")])
    return validar(kb, sid, s, fuente=fuente)


def test_fecha_de_nacimiento_con_apellidos_confirma_pero_no_cambia_el_nombre(fuente):
    r = _fecha_nacimiento("Laura María Sintética Uno", "23/04/1990", fuente)
    c = campos(r)
    assert not any(o.startswith("fuente:identidad_no_confirmada") for o in r.observaciones), r.observaciones
    assert c["telefono_afectado"].fuente == "institucional"
    assert c["nombre_afectado"].fuente == "documento"
    assert "nombre_incompleto_institucional" in c["nombre_afectado"].advertencias


def test_fecha_de_nacimiento_sin_los_apellidos_no_confirma(fuente):
    r = _fecha_nacimiento("Laura Ejemplo Otra", "23/04/1990", fuente)
    assert "fuente:identidad_no_confirmada:afectado" in r.observaciones


@pytest.mark.parametrize("solicitud, referencia, esperado", [
    ("Laura Sintética Uno", "SINTÉTICA UNO LAURA MARÍA", True),
    ("Laura María Sintética Uno", "SINTÉTICA UNO LAURA MARÍA", True),
    ("Laura Sintética Uni", "Uno Sintética Laura", True),
    ("Laura Ejemplo Otra", "SINTÉTICA UNO LAURA MARÍA", False),
    ("Laura", "Laura Sintética Uno", False),
    ("Ana Lucía Sintética Uno", "Laura María Sintética Uno", False),
])
def test_nombres_compatibles_sin_depender_del_orden(solicitud, referencia, esperado):
    from radicacion.campos.personas import nombres_compatibles
    assert nombres_compatibles(solicitud, referencia) is esperado


def test_fecha_de_nacimiento_confirma_aunque_la_fuente_ponga_primero_los_apellidos(tmp_path):
    from radicacion.adaptadores.fuente_institucional_local import FuenteInstitucionalLocal
    ruta = tmp_path / "fuente.yaml"
    ruta.write_text(FUENTE_PRUEBAS.replace("nombre: Laura Sintética Uno,", "nombre: SINTÉTICA UNO LAURA MARÍA,"),
                    encoding="utf-8")
    r = _fecha_nacimiento("Laura Sintética Uno", "23/04/1990", FuenteInstitucionalLocal(ruta))
    assert not any(o.startswith("fuente:identidad_no_confirmada") for o in r.observaciones), r.observaciones
    assert campos(r)["telefono_afectado"].fuente == "institucional"


def _fuente_con_dos_nombres(tmp_path):
    from radicacion.adaptadores.fuente_institucional_local import FuenteInstitucionalLocal
    ruta = tmp_path / "fuente.yaml"
    ruta.write_text(FUENTE_PRUEBAS.replace("nombre: Laura Sintética Uno,", "nombre: Laura María Sintética Uno,"),
                    encoding="utf-8")
    return FuenteInstitucionalLocal(ruta)


def test_mismo_documento_y_nombre_al_que_le_falta_una_palabra_es_la_misma_persona(tmp_path):
    fuente = _fuente_con_dos_nombres(tmp_path)
    r = campos(_fecha_nacimiento("Laura Sintética Uno", "sin fecha", fuente))
    assert r["telefono_afectado"].fuente == "institucional" and r["nombre_afectado"].valor == "Laura María Sintética Uno"
    otra = _fecha_nacimiento("Laura Sintética Uno", "14/11/1990", fuente)
    assert "fuente:identidad_no_confirmada:afectado" in otra.observaciones
    corto = _fecha_nacimiento("Laura Sintética", "sin fecha", fuente)
    assert "fuente:identidad_no_confirmada:afectado" in corto.observaciones


@pytest.mark.parametrize("corta, esperado", [
    ("Colpensiones", True), ("Administradora de Pensiones", False), ("Pensiones Colpensiones", True), ("Porvenir", False),
    ("Administradora Colombiana de Pensiones Colpensiones", False)])
def test_razon_social_corta(corta, esperado):
    from radicacion.campos.personas import razon_social_corta_de
    assert razon_social_corta_de(corta, "Administradora Colombiana de Pensiones Colpensiones") is esperado


def test_fecha_de_nacimiento_ambigua_no_confirma(fuente):
    r = _fecha_nacimiento("Laura María Sintética Uno", "04/11/1990", fuente)
    assert "fuente:identidad_no_confirmada:afectado" in r.observaciones
    from radicacion.p2_analisis.capas import _fecha_ambigua
    assert _fecha_ambigua("05/03/1990") and not _fecha_ambigua("23/04/1990") and not _fecha_ambigua("1990-03-05")
    assert not _fecha_ambigua("5 de marzo de 1990") and not _fecha_ambigua("04/04/1990")


def test_remitente_persona_no_encontrado_queda_a_la_vista():
    texto = ("Yo, Rosa Pérez Ejemplo, identificada con cédula 77777777, en calidad de apoderada de la afectada "
             "Laura Sintética Uno, con cédula 1012345678, siniestro 501234563, " + CITA)
    kb, sid, f = preparar([texto])
    s = sugerencia(f.id, cita=CITA, datos=[
        dato("documento_afectado", "1012345678", f.id, "cédula 1012345678"),
        dato("nombre_afectado", "Laura Sintética Uno", f.id, "afectada Laura Sintética Uno"),
        dato("documento_remitente", "77777777", f.id, "cédula 77777777"),
        dato("nombre_remitente", "Rosa Pérez Ejemplo", f.id, "Yo, Rosa Pérez Ejemplo")])
    assert "fuente:remitente_no_encontrado" in validar(kb, sid, s).observaciones


def test_empresa_no_encontrada_baja_su_documento_sin_marcarlo_dudoso():
    """Los empleadores no están en la fuente de empresas: el NIT queda al 70 % y no se radica solo."""
    texto = "Empresa remitente Empleador Sintético S.A.S., NIT 900.123.456-8, " + CITA
    kb, sid, f = preparar([texto])
    s = sugerencia(f.id, cita=CITA, datos=[dato("nit_remitente", "900.123.456-8", f.id, "NIT 900.123.456-8")])
    r = validar(kb, sid, s)
    c = campos(r)
    assert "fuente:empresa_no_encontrada" in r.observaciones
    assert c["documento_remitente"].confianza == 0.7 and "direccion_remitente" in r.datos_pendientes


def test_tipo_ninguno_en_medicina_laboral_es_motivo_explicito():
    kb, sid, f = preparar(["Solicito calificación de pérdida de capacidad laboral. " + CITA])
    _formulario(kb, sid, ["tipo_documento: Ninguno", "nombres: Pedro Sintético Tres"])
    s = sugerencia(f.id, cita=CITA, datos=[])
    r = validar(kb, sid, s)
    assert "afectado_sin_documento" in r.observaciones and "afectado_sin_documento" in _motivos(r, s)


def test_con_umbral_bajo_las_defensas_igual_van_a_revision(fuente):
    """El umbral es configurable (0,5 a 1): con 0,6 nada de esto se radica solo."""
    casos = []
    kb, sid, f = preparar(["Afectada Rosa Pérez Ejemplo, con cédula 1012345678, " + CITA])
    s = sugerencia(f.id, cita=CITA, datos=[dato("documento_afectado", "1012345678", f.id, "cédula 1012345678"),
                                           dato("nombre_afectado", "Rosa Pérez Ejemplo", f.id,
                                                "Afectada Rosa Pérez Ejemplo")])
    casos.append((validar(kb, sid, s), s, "identidad_no_confirmada"))
    kb, sid, _ = preparar(["Afectada con cédula 1012345678; al final firma C.C. 1012345679. " + CITA])
    p1 = [dato_p1(kb, sid, "documento_identidad", "CC 1012345678", "cédula 1012345678"),
          dato_p1(kb, sid, "documento_identidad", "CC 1012345679", "C.C. 1012345679")]
    s = sugerencia(kb.fragmentos(sid)[0].id, cita=CITA,
                   datos=[dato("documento_afectado", "1012345678", kb.fragmentos(sid)[0].id, "cédula 1012345678")])
    casos.append((validar(kb, sid, s, p1=p1), s, "discrepancia_documento"))
    kb, sid, f = preparar([TEXTO_ML_SIN_CORREO])
    _con_remitente(kb, sid, "juridica@otra-empresa-sintetica.example")
    s = sugerencia(f.id, datos=_sin_nombre_remitente(f))
    casos.append((validar(kb, sid, s), s, "discrepancia_nit"))
    kb, sid, f, anexo = _con_anexo_ocr("Fecha del dictamen: 15/10/2026")
    s = sugerencia(f.id, datos=[*sugerencia(f.id).datos,
                                dato("fecha_dictamen", "15/10/2026", anexo.id, "Fecha del dictamen: 15/10/2026")])
    casos.append((validar(kb, sid, s), s, "lectura_ocr_sin_confirmar"))
    kb, sid, f = preparar()
    p1 = [dato_p1(kb, sid, "documento_identidad", "CC 1012345678", "cédula 1012345678")]
    datos = [d for d in sugerencia(f.id).datos if d.campo != "documento_afectado"]
    datos.append(dato("documento_afectado", "1012345679", f.id, "siniestro 501234563"))
    s = sugerencia(f.id, datos=datos)
    casos.append((validar(kb, sid, s, p1=p1), s, "cita_rechazada"))
    for r, s, motivo in casos:
        assert motivo in _motivos(r, s, umbral=0.6), (motivo, r.observaciones)


def test_cita_inventada_mantiene_el_tope_aunque_otra_fuente_de_el_mismo_valor():
    kb, sid, f = preparar()
    p1 = [dato_p1(kb, sid, "documento_identidad", "CC 1012345678", "cédula 1012345678")]
    datos = [d for d in sugerencia(f.id).datos if d.campo != "documento_afectado"]
    datos.append(dato("documento_afectado", "1012345678", f.id, "con la cédula 1012345678 que no está escrita así"))
    r = validar(kb, sid, sugerencia(f.id, datos=datos), p1=p1)
    assert "ia:cita_inexistente:documento_afectado" in r.observaciones and r.frenos


def test_rechazo_sostenido_por_otra_fuente_no_invalida_la_sugerencia():
    kb, sid, f = preparar()
    datos = [*sugerencia(f.id).datos, dato("tipo_remitente", "tercero", f.id, "Empresa remitente")]
    assert validar(kb, sid, sugerencia(f.id, datos=datos)).valido


def test_junta_sin_departamento_tiene_su_propio_motivo():
    texto = ("Junta Regional de Calificación de Invalidez remite el expediente, NIT 830.106.999-1. "
             "Afectada Laura Sintética Uno, con cédula 1012345678, siniestro 501234563. " + CITA)
    kb, sid, f = preparar([texto])
    s = sugerencia(f.id, cita=CITA, datos=[
        dato("documento_afectado", "1012345678", f.id, "cédula 1012345678"),
        dato("nombre_afectado", "Laura Sintética Uno", f.id, "Afectada Laura Sintética Uno"),
        dato("numero_siniestro", "501234563", f.id, "siniestro 501234563"),
        dato("nit_remitente", "830.106.999-1", f.id, "NIT 830.106.999-1"),
        dato("nombre_remitente", "Junta Regional de Calificación de Invalidez", f.id,
             "Junta Regional de Calificación de Invalidez")])
    r = validar(kb, sid, s)
    assert "fuente:nombre_junta_incompleto:remitente" in r.observaciones
    assert "discrepancia_nit:remitente:junta" not in r.observaciones
    assert "nombre_junta_incompleto" in campos(r)["nombre_remitente"].advertencias


@pytest.mark.parametrize("leido, registrado, esperado", [
    ("Laura Sinté tica Uno", "Laura Sintética Uno", PALABRA_PARTIDA),
    ("LauraSintética Uno", "Laura Sintética Uno", PALABRA_PARTIDA),
    ("Yuli Sintética Uno", "Yuly Sintética Uno", OTRA_ESCRITURA),
    ("Laura Zintética Uno", "Laura Sintética Uno", OTRA_ESCRITURA),
    ("Laura Sintétlca Uno", "Laura Sintética Uno", OTRA_ESCRITURA),
    ("Laura Sinthética Unno", "Laura Sintética Uno", OTRA_ESCRITURA),
    ("Laura Sintética Gonzale", "Laura Sintética Gonzalez", FINAL_PERDIDO),
    ("Laura Sintética Uno", "Laura Sintética Uno", None),
    ("Daniel Sintético Uno", "Daniela Sintético Uno", None),
    ("Mario Sintético Uno", "Maria Sintético Uno", None),
    ("Laura Gonzale Uno", "Laura Gonzalez Uno", None),
    ("Laura Sintétxca Uno", "Laura Sintética Uno", None),
    ("Laura", "Laura Sintética Uno", None),
])
def test_variacion_de_nombre(leido, registrado, esperado):
    assert variacion_de_nombre(leido, registrado) == esperado


def _afectado_con_nombre(texto, nombre, cita, cita_documento="cédula 1012345678"):
    kb, sid, f = preparar([texto + " " + CITA])
    s = sugerencia(f.id, cita=CITA, datos=[dato("documento_afectado", "1012345678", f.id, cita_documento),
                                           dato("nombre_afectado", nombre, f.id, cita)])
    r = validar(kb, sid, s)
    return r, campos(r)


def test_nombre_con_otra_escritura_identifica_y_el_nombre_queda_en_revision():
    r, c = _afectado_con_nombre("Afectada Laura Zintética Uno, cédula 1012345678,", "Laura Zintética Uno",
                                "Afectada Laura Zintética Uno")
    assert not any(o.startswith("fuente:identidad_no_confirmada") for o in r.observaciones), r.observaciones
    assert c["telefono_afectado"].fuente == "institucional"
    assert c["nombre_afectado"].valor == "Laura Sintética Uno"
    assert "nombre_difiere_institucional" in c["nombre_afectado"].advertencias


class _FuenteConApellidoMartin:
    def __getattr__(self, nombre):
        return getattr(FUENTE, nombre)

    def personas(self, documento, tipo=None):
        return [p.model_copy(update={"nombre": "Laura Sintética Martín"}) for p in FUENTE.personas(documento, tipo)]


def test_nombre_con_la_consonante_final_perdida_identifica_y_el_nombre_queda_en_revision():
    kb, sid, f = preparar(["Afectada Laura Sintética Martí, cédula 1012345678, " + CITA])
    s = sugerencia(f.id, cita=CITA, datos=[dato("documento_afectado", "1012345678", f.id, "cédula 1012345678"),
                                           dato("nombre_afectado", "Laura Sintética Martí", f.id,
                                                "Afectada Laura Sintética Martí")])
    r = validar(kb, sid, s, fuente=_FuenteConApellidoMartin())
    c = campos(r)
    assert "fuente:identidad_no_confirmada:afectado" not in r.observaciones, r.observaciones
    assert c["nombre_afectado"].valor == "Laura Sintética Martín"
    assert "nombre_difiere_institucional" in c["nombre_afectado"].advertencias
    assert c["nombre_afectado"].opciones == ["Laura Sintética Martín", "Laura Sintética Martí"]


def test_documento_sin_tipo_y_nombre_con_otra_escritura_identifica():
    r, c = _afectado_con_nombre("Afectada Laura Sintétlca Uno No. 1012345678", "Laura Sintétlca Uno",
                                "Afectada Laura Sintétlca Uno", "No. 1012345678")
    assert "fuente:identidad_no_confirmada:afectado" not in r.observaciones, r.observaciones
    assert c["tipo_documento_afectado"].valor == "CC" and c["telefono_afectado"].fuente == "institucional"


def test_nombre_partido_en_dos_lineas_identifica_con_el_nombre_completo():
    r, c = _afectado_con_nombre("Afectada Laura Sintética\nUno, cédula 1012345678,", "Laura Sintética",
                                "Afectada Laura Sintética")
    assert "fuente:identidad_no_confirmada:afectado" not in r.observaciones, r.observaciones
    assert (c["nombre_afectado"].valor, c["telefono_afectado"].fuente) == ("Laura Sintética Uno", "institucional")
    assert "fuente:nombre_de_la_fuente:nombre_afectado:nombre_en_dos_lineas" in r.observaciones


def test_otra_letra_final_no_es_una_variacion_de_la_misma_persona():
    r, c = _afectado_con_nombre("Afectada Laura Sintética Una, cédula 1012345678,", "Laura Sintética Una",
                                "Afectada Laura Sintética Una")
    assert "fuente:identidad_no_confirmada:afectado" in r.observaciones
    assert c["telefono_afectado"].fuente != "institucional"
