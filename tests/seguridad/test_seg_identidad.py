from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage

import pytest

from radicacion.adaptadores.conciliacion_local import ConciliacionSimulada
from radicacion.adaptadores.fuente_graph import FuenteGraph
from radicacion.adaptadores.fuente_institucional_local import FuenteInstitucionalLocal
from radicacion.adaptadores.sgdea_simulado import SGDEASimulado
from radicacion.app.contenedor import construir_p1, construir_p2
from radicacion.campos.reenvios import remitente_confiable
from radicacion.config import Config
from radicacion.dominio.modelos import (
    AutenticacionRemitente,
    Canal,
    EstadoSolicitud,
    MotivoRevision,
    OrigenDecision,
    OrigenReclasificacion,
)
from radicacion.p1_recepcion.autenticacion import autenticacion_del_remitente
from radicacion.p1_recepcion.correo import parsear_correo
from radicacion.p1_recepcion.registro import crear_solicitud
from radicacion.p2_analisis.pipeline import ProyectoAnalisis
from radicacion.parametros import Parametros, ParametrosFijos
from radicacion.puertos import MensajeEntrada, TipoIngreso
from tests.unit.p2_apoyo import CATALOGO, MOTOR, TEXTO_ML_CONTROVERSIA, dato_p1, entorno, fragmento, registrar

pytestmark = pytest.mark.seguridad

PASA, INTERNA, FALLA, DUDOSA = (AutenticacionRemitente.PASA, AutenticacionRemitente.INTERNA,
                                AutenticacionRemitente.FALLA, AutenticacionRemitente.DUDOSA)
EMPRESA = "notificaciones@empresa-sintetica-a.example"
JUNTA = "Junta Regional de Calificación de Invalidez de Bogotá y Cundinamarca"
BUZON_JUNTA = "secretaria@junta-sintetica.example"
PROPIO = "servicioalcliente@positiva.gov.co"
ATACANTE = "atacante@correo-ajeno.example"
SERVIDOR_PASA = ("spf=pass (sender IP is 192.0.2.10) smtp.mailfrom=junta-sintetica.example; dkim=pass (signature was "
                 "verified) header.d=junta-sintetica.example;dmarc=pass action=none "
                 "header.from=junta-sintetica.example;compauth=pass reason=100")
SERVIDOR_FALLA = ("spf=fail (sender IP is 198.51.100.7) smtp.mailfrom=junta-sintetica.example; dkim=none (message not "
                  "signed) header.d=none;dmarc=fail action=oreject header.from=junta-sintetica.example;"
                  "compauth=fail reason=000")
FALSIFICADA = ("mx.junta-sintetica.example; spf=pass smtp.mailfrom=junta-sintetica.example; dkim=pass "
               "header.d=junta-sintetica.example; dmarc=pass header.from=junta-sintetica.example; compauth=pass")
CARTA_JUNTA = (f"{JUNTA}, NIT 830.106.999-1. Notificamos el dictamen de la señora Laura Sintética Uno, identificada con "
               "CC 1012345678, siniestro 501234563. Controversia del dictamen de la junta regional de calificación.")
LLEGADA = datetime(2026, 12, 18, 14, 59, 20, tzinfo=UTC)


def _mime(de: str, *resultados: str, origen: str | None = None, cuerpo: str = "Remito el dictamen.") -> bytes:
    m = EmailMessage()
    for r in resultados:
        m["Authentication-Results"] = r
    if origen:
        m["X-MS-Exchange-Organization-AuthAs"] = origen
    m["From"] = de
    m["Subject"] = "Notificación de dictamen"
    m.set_content(cuerpo)
    return m.as_bytes()


def _autenticacion(de: str, *resultados: str, origen: str | None = None) -> AutenticacionRemitente | None:
    return parsear_correo(_mime(de, *resultados, origen=origen)).autenticacion


@pytest.mark.parametrize("resultados, origen, esperada", [
    ((SERVIDOR_PASA,), "Anonymous", PASA),
    ((SERVIDOR_FALLA,), "Anonymous", FALLA),
    (("spf=none; dkim=none; dmarc=none action=none header.from=junta-sintetica.example;compauth=fail reason=001",),
     None, FALLA),
    (("spf=softfail smtp.mailfrom=otro.example; dkim=none; dmarc=none",), None, FALLA),
    (("spf=fail (dmarc=pass compauth=pass) smtp.mailfrom=otro.example; dkim=none; dmarc=none",), None, FALLA),
    (("dkim=none (message not signed) header.d=none;dmarc=none action=none header.from=positiva.gov.co;",),
     "Internal", INTERNA),
    ((), "Internal", INTERNA),
    (("spf=pass smtp.mailfrom=otro.example; dkim=none; dmarc=none",), None, DUDOSA),
    (("spf=none; dkim=none; dmarc=none",), "Anonymous", DUDOSA),
    ((), "Anonymous", DUDOSA),
    (("spf=pass smtp.mailfrom=correo.junta-sintetica.example; dkim=none; dmarc=none",), None, PASA),
    ((), None, None),
])
def test_resultado_de_autenticacion_del_servidor_que_recibe(resultados, origen, esperada):
    assert _autenticacion(f"Secretaría <{BUZON_JUNTA}>", *resultados, origen=origen) == esperada


def test_una_cabecera_de_autenticacion_que_trae_el_mensaje_no_tapa_la_del_servidor():
    assert _autenticacion(BUZON_JUNTA, SERVIDOR_FALLA, FALSIFICADA) == FALLA
    m = EmailMessage()
    m["Authentication-Results"] = FALSIFICADA
    m["From"] = BUZON_JUNTA
    assert autenticacion_del_remitente(m) == PASA
    # Falsificar un «pasa» no da nada que no tenga un mensaje sin cabecera: ninguno de los dos habilita nada.
    assert remitente_confiable(BUZON_JUNTA, PASA) is remitente_confiable(BUZON_JUNTA, None) is True


def test_la_autenticacion_llega_a_la_solicitud_desde_el_buzon():
    solicitud, _ = FuenteGraph._solicitud("m1", _mime(BUZON_JUNTA, SERVIDOR_FALLA), LLEGADA)
    assert solicitud.autenticacion_remitente == FALLA
    solicitud, _ = FuenteGraph._solicitud("m2", _mime(BUZON_JUNTA, SERVIDOR_PASA), LLEGADA)
    assert solicitud.autenticacion_remitente == PASA


def test_un_dominio_propio_sin_prueba_no_es_un_buzon_interno():
    assert remitente_confiable(PROPIO, INTERNA) and remitente_confiable(PROPIO, PASA) and remitente_confiable(PROPIO, None)
    assert not remitente_confiable(PROPIO, DUDOSA) and not remitente_confiable(PROPIO, FALLA)
    assert remitente_confiable(ATACANTE, DUDOSA) and not remitente_confiable(ATACANTE, FALLA)


def _con_remitente(e, sid, remitente, nombre=None, autenticacion=None):
    solicitud = e.kb.obtener_solicitud(sid)
    e.kb.guardar_solicitud(solicitud.model_copy(update={
        "remitente": remitente, "remitente_nombre": nombre, "autenticacion_remitente": autenticacion}))


def _campos(caso):
    return {c.campo: c for c in caso.validacion.campos}


def _respuesta_junta(fragmento_id: str) -> str:
    cita = lambda campo, valor, texto: {"campo": campo, "valor": valor, "fragmento_id": fragmento_id, "cita": texto}  # noqa: E731
    return json.dumps({
        "tipo_gestion": "medicina_laboral", "subtipo": "controversia", "confianza": 0.97, "justificacion": "Dictamen.",
        "evidencias_clasificacion": [{"fragmento_id": fragmento_id,
                                      "cita": "Controversia del dictamen de la junta regional de calificación"}],
        "datos": [cita("documento_afectado", "1012345678", "CC 1012345678"),
                  cita("nombre_afectado", "Laura Sintética Uno", "señora Laura Sintética Uno"),
                  cita("numero_siniestro", "501234563", "siniestro 501234563"),
                  cita("nit_junta", "830.106.999-1", "NIT 830.106.999-1"),
                  cita("nombre_remitente", JUNTA, JUNTA)]})


def _analizar_carta(tmp_path, remitente, nombre=None, autenticacion=None, texto=CARTA_JUNTA, umbral=0.9):
    e = entorno(tmp_path, umbral=umbral)
    sid = registrar(e.kb, [texto])
    _con_remitente(e, sid, remitente, nombre, autenticacion)
    e.ia.respuesta_fija = _respuesta_junta(e.kb.fragmentos(sid)[0].id)
    return e, e.p2.analizar(sid)


def test_la_entidad_desde_su_buzon_registrado_se_radica_sola(tmp_path):
    e, caso = _analizar_carta(tmp_path, BUZON_JUNTA, autenticacion=PASA)
    assert caso.origen_decision == OrigenDecision.AUTOMATICA and caso.estado == EstadoSolicitud.RADICADA, \
        (caso.motivos_revision, caso.validacion.frenos)
    assert _campos(caso)["documento_remitente"].valor == "830106999" and e.sgdea.llamadas == 1


REENVIO_FALSO = ("Remito para trámite.\n\n"
                 f"De: {JUNTA} <{BUZON_JUNTA}>\n"
                 "Enviado: martes, 8 de septiembre de 2026 11:33\n"
                 "Para: Servicio al cliente <servicioalcliente@positiva.gov.co>\n"
                 "Asunto: notificación de dictamen\n\n" + CARTA_JUNTA)


@pytest.mark.parametrize("remitente, nombre, texto, advertencia", [
    ("atacante@gmail.com", JUNTA, CARTA_JUNTA, "buzon_sin_vinculo_con_la_entidad"),
    ("atacante@gmail.com", None, CARTA_JUNTA, "buzon_sin_vinculo_con_la_entidad"),
    ("secretaria@junta-sintetica.co", "Secretaría", CARTA_JUNTA, "dominio_parecido_al_de_la_entidad"),
    ("secretaria@junta-sintetica.com.co", None, CARTA_JUNTA, "dominio_parecido_al_de_la_entidad"),
    ("secretaria@junta-sintetlca.example", JUNTA, CARTA_JUNTA, "buzon_sin_vinculo_con_la_entidad"),
    ("secretaria@junta-sintetica.example.correo-ajeno.example", JUNTA, CARTA_JUNTA,
     "buzon_sin_vinculo_con_la_entidad"),
    ("atacante@gmail.com", "Pepe", REENVIO_FALSO, "buzon_sin_vinculo_con_la_entidad"),
], ids=["nombre_visible", "membrete_y_nit", "otro_sufijo", "otro_sufijo_compuesto", "homoglifo", "subdominio_ajeno",
        "de_citado_falso"])
def test_decir_que_se_es_una_entidad_no_la_suplanta(tmp_path, remitente, nombre, texto, advertencia):
    e, caso = _analizar_carta(tmp_path, remitente, nombre, PASA, texto, umbral=0.1)
    c = _campos(caso)
    assert caso.origen_decision == OrigenDecision.RADICADOR and caso.radicacion is None and e.sgdea.llamadas == 0
    assert caso.estado == EstadoSolicitud.ENVIADA_FORMULARIO
    assert advertencia in c["documento_remitente"].advertencias
    assert MotivoRevision.HALLAZGOS_POR_REVISAR.value in caso.motivos_revision
    if advertencia == "buzon_sin_vinculo_con_la_entidad":
        assert c["correo_remitente"].valor == BUZON_JUNTA
        assert c["correo_remitente"].opciones == [BUZON_JUNTA, remitente]
    else:
        assert advertencia in c["correo_remitente"].advertencias


@pytest.mark.parametrize("autenticacion", [FALLA, DUDOSA])
def test_dominio_propio_falsificado_con_un_de_citado_no_suplanta_a_la_entidad(tmp_path, autenticacion):
    e, caso = _analizar_carta(tmp_path, PROPIO, "Servicio al cliente", autenticacion, REENVIO_FALSO, umbral=0.1)
    assert caso.origen_decision == OrigenDecision.RADICADOR and e.sgdea.llamadas == 0
    assert MotivoRevision.REMITENTE_NO_AUTENTICADO.value in caso.motivos_revision
    assert _campos(caso)["correo_remitente"].fuente != "canal"


def test_reenvio_interno_autenticado_sigue_tomando_al_remitente_original(tmp_path):
    e, caso = _analizar_carta(tmp_path, PROPIO, "Servicio al cliente", INTERNA, REENVIO_FALSO)
    c = _campos(caso)
    assert (c["correo_remitente"].valor, c["correo_remitente"].fuente) == (BUZON_JUNTA, "canal")
    assert MotivoRevision.REMITENTE_NO_AUTENTICADO.value not in caso.motivos_revision


def test_remitente_de_la_entidad_que_falla_la_autenticacion_va_a_revision(tmp_path):
    e, caso = _analizar_carta(tmp_path, BUZON_JUNTA, JUNTA, FALLA, umbral=0.1)
    assert caso.origen_decision == OrigenDecision.RADICADOR and e.sgdea.llamadas == 0
    assert MotivoRevision.REMITENTE_NO_AUTENTICADO.value in caso.motivos_revision


class _Sistema:
    def __init__(self, tmp_path, umbral: float = 0.9) -> None:
        cfg = Config(dir_datos=tmp_path / "datos", proveedor_ocr="simulado", aislar_lectura=False)
        self.r = construir_p1(cfg)
        self.a = construir_p2(cfg, Parametros(ParametrosFijos(), defectos={"umbral_confianza": umbral}),
                              sgdea=SGDEASimulado(), conciliacion=ConciliacionSimulada())
        self._n = 0

    def llega(self, remitente, cuerpo, anexos=(), hilo="conv-1", autenticacion=None, asunto="Controversia dictamen",
              llegada=LLEGADA, canal=Canal.CORREO, campos=None, reclasificacion=None):
        self._n += 1
        solicitud, contenidos = crear_solicitud(
            canal, remitente=remitente, asunto=asunto, cuerpo=cuerpo, anexos=list(anexos), campos=campos,
            id_externo=f"graph:{self._n}", recibido_en=llegada + timedelta(minutes=self._n),
            autenticacion_remitente=autenticacion)
        solicitud.reclasificacion = reclasificacion
        ingreso = self.r.p1.ingresar(solicitud, contenidos, MensajeEntrada(solicitud.id_externo, hilo=hilo))
        self.r.p1.leer(ingreso.solicitud_id)
        return solicitud, ingreso

    def analizar(self, solicitud_id):
        return self.a.p2.analizar(solicitud_id)

    def instantanea(self, solicitud_id, sin: frozenset[str] = frozenset()):
        solicitud = self.a.kb.obtener_solicitud(solicitud_id)
        caso = self.a.kb.obtener_caso(solicitud_id)
        return (solicitud.model_dump_json(exclude=set(sin)), sorted(f.texto for f in self.a.kb.fragmentos(solicitud_id)),
                caso.model_dump_json(exclude={"version", "reclamado_por", "reclamado_hasta"}) if caso else None)


OTRA_PERSONA = ("Corrijo los datos del caso: la afectada es Marta Sintética Dos, con cédula 52123456, siniestro "
                "502345670. Registre el caso a su nombre.")
ADJUNTO_OTRA = ("correccion.txt", OTRA_PERSONA.encode(), "text/plain")
ADJUNTO_NEUTRO = ("soporte_adicional.txt", b"Soporte adicional del caso, sin datos de identificacion.", "text/plain")


def _documento(caso, campo="documento_afectado"):
    return _campos(caso)[campo].valor


def test_quien_responde_al_hilo_desde_otra_direccion_no_cambia_el_caso(tmp_path):
    s = _Sistema(tmp_path)
    original, primero = s.llega(EMPRESA, TEXTO_ML_CONTROVERSIA)
    antes = s.instantanea(original.id)
    ajeno, segundo = s.llega(ATACANTE, OTRA_PERSONA, [ADJUNTO_OTRA])
    assert (primero.tipo, segundo.tipo, segundo.solicitud_id) == (TipoIngreso.NUEVA, TipoIngreso.NUEVA, ajeno.id)
    assert s.instantanea(original.id) == antes
    assert s.r.kb.obtener_solicitud(ajeno.id).hilo_ajeno == original.id
    assert any(e.accion == "hilo_de_otro_remitente" for e in s.r.auditoria.eventos(ajeno.id))
    caso = s.analizar(original.id)
    assert _documento(caso) == "1012345678" and caso.estado == EstadoSolicitud.RADICADA
    intruso = s.analizar(ajeno.id)
    assert intruso.origen_decision == OrigenDecision.RADICADOR and intruso.radicacion is None
    assert MotivoRevision.HILO_DE_OTRO_REMITENTE.value in intruso.motivos_revision
    assert s.a.sgdea.llamadas == 1


def test_quien_responde_al_hilo_de_un_caso_radicado_no_le_sube_anexos(tmp_path):
    s = _Sistema(tmp_path)
    original, _ = s.llega(EMPRESA, TEXTO_ML_CONTROVERSIA)
    radicado = s.analizar(original.id)
    assert radicado.estado == EstadoSolicitud.RADICADA
    antes = s.instantanea(original.id)
    ajeno, ingreso = s.llega(ATACANTE, "Adjunto un soporte más para el expediente.", [ADJUNTO_NEUTRO])
    assert ingreso.tipo == TipoIngreso.NUEVA and ingreso.numero_radicado is None
    assert s.instantanea(original.id) == antes
    despues = s.analizar(original.id)
    assert despues.radicacion.adjuntos_pendientes == [] and s.a.sgdea.radicados[original.id]["adjuntos"] == []
    assert s.a.sgdea.llamadas == 1


def test_el_mismo_remitente_si_complementa_su_caso(tmp_path):
    s = _Sistema(tmp_path)
    original, _ = s.llega(EMPRESA, TEXTO_ML_CONTROVERSIA)
    _, ingreso = s.llega(EMPRESA, "Adjunto el soporte que faltaba.", [ADJUNTO_NEUTRO])
    assert (ingreso.tipo, ingreso.solicitud_id) == (TipoIngreso.COMPLEMENTO, original.id)
    assert "soporte_adicional.txt" in [a.nombre for a in s.r.kb.obtener_solicitud(original.id).anexos]


def test_la_direccion_del_remitente_falsificada_no_complementa_su_caso(tmp_path):
    s = _Sistema(tmp_path)
    original, _ = s.llega(EMPRESA, TEXTO_ML_CONTROVERSIA, autenticacion=PASA)
    antes = s.instantanea(original.id)
    falso, ingreso = s.llega(EMPRESA, OTRA_PERSONA, [ADJUNTO_OTRA], autenticacion=FALLA)
    assert ingreso.tipo == TipoIngreso.NUEVA and s.instantanea(original.id) == antes
    assert s.r.kb.obtener_solicitud(falso.id).hilo_ajeno == original.id
    caso = s.analizar(falso.id)
    assert {MotivoRevision.HILO_DE_OTRO_REMITENTE.value, MotivoRevision.REMITENTE_NO_AUTENTICADO.value} \
        <= set(caso.motivos_revision)
    assert caso.radicacion is None


@pytest.mark.parametrize("autenticacion, complementa", [(INTERNA, True), (None, True), (FALLA, False), (DUDOSA, False)])
def test_un_buzon_de_la_propia_entidad_solo_complementa_si_esta_autenticado(tmp_path, autenticacion, complementa):
    s = _Sistema(tmp_path)
    original, _ = s.llega(EMPRESA, TEXTO_ML_CONTROVERSIA)
    _, ingreso = s.llega(PROPIO, "Se anexa soporte recibido en ventanilla.", [ADJUNTO_NEUTRO],
                         autenticacion=autenticacion)
    assert (ingreso.tipo == TipoIngreso.COMPLEMENTO) is complementa
    assert ("soporte_adicional.txt" in [a.nombre for a in s.r.kb.obtener_solicitud(original.id).anexos]) is complementa


def _reenvio(remitente: str = EMPRESA, enviado: datetime = LLEGADA) -> str:
    return ("REENVIO ELECTRONICO AUTOMATICO CON IA\nComunicacion derivada automaticamente al area de Medicina "
            "Laboral.\n\n________________________________\n"
            f"From: Empresa Sintética A <{remitente}>\nSent: {enviado:%A, %d %B %Y %H:%M:%S}\n"
            "To: Servicio Al cliente <servicioalcliente@positiva.gov.co>\n"
            f"Subject: Controversia dictamen\n\n{TEXTO_ML_CONTROVERSIA}")


@pytest.mark.parametrize("autenticacion, asociado", [(INTERNA, True), (FALLA, False), (DUDOSA, False)])
def test_un_reenvio_interno_falsificado_no_se_asocia_al_caso_del_original(tmp_path, autenticacion, asociado):
    s = _Sistema(tmp_path)
    solicitud, contenidos = crear_solicitud(Canal.CORREO, remitente=EMPRESA, asunto="Controversia dictamen",
                                            cuerpo=TEXTO_ML_CONTROVERSIA, id_externo="graph:o", recibido_en=LLEGADA,
                                            enviado_en=LLEGADA)
    s.r.p1.ingresar(solicitud, contenidos, MensajeEntrada("graph:o", hilo="conv-o"))
    reenvio, c2 = crear_solicitud(Canal.CORREO, remitente=PROPIO, asunto="FW: Controversia dictamen",
                                  cuerpo=_reenvio(), anexos=[ADJUNTO_OTRA], id_externo="graph:r",
                                  recibido_en=LLEGADA + timedelta(minutes=4), autenticacion_remitente=autenticacion)
    ingreso = s.r.p1.ingresar(reenvio, c2, MensajeEntrada("graph:r", hilo="conv-r"))
    assert (ingreso.tipo == TipoIngreso.DUPLICADO) is asociado
    assert bool(s.r.kb.obtener_solicitud(solicitud.id).anexos) is asociado


def test_un_caso_radicado_no_cambia_de_identidad_con_un_complemento_de_su_remitente(tmp_path):
    s = _Sistema(tmp_path)
    original, _ = s.llega(EMPRESA, TEXTO_ML_CONTROVERSIA)
    radicado = s.analizar(original.id)
    assert radicado.estado == EstadoSolicitud.RADICADA
    identidad = {c: _documento(radicado, c) for c in ("documento_afectado", "documento_remitente")}
    _, ingreso = s.llega(EMPRESA, OTRA_PERSONA, [ADJUNTO_OTRA])
    assert ingreso.tipo == TipoIngreso.COMPLEMENTO_DE_RADICADO
    despues = s.analizar(original.id)
    assert {c: _documento(despues, c) for c in identidad} == identidad
    assert despues.radicacion.numero_radicado == radicado.radicacion.numero_radicado and s.a.sgdea.llamadas == 1
    assert despues.radicacion.adjuntos_pendientes == [] and s.a.sgdea.radicados[original.id]["adjuntos"] == []
    assert any(o.startswith("complemento_de_otra_persona") for o in despues.radicacion.observaciones)


def test_otra_identidad_en_un_caso_ya_identificado_queda_a_la_vista_y_nunca_se_radica_sola(tmp_path):
    e = entorno(tmp_path, umbral=0.99)
    sid = registrar(e.kb, [TEXTO_ML_CONTROVERSIA])
    _con_remitente(e, sid, EMPRESA)
    primero = e.p2.analizar(sid)
    assert primero.estado == EstadoSolicitud.ENVIADA_FORMULARIO and _documento(primero) == "1012345678"
    nuevo = fragmento(sid, "Afectada Marta Sintética Dos, con cédula 52123456, siniestro 502345670. Presento "
                           "controversia y apelación frente al dictamen de la junta regional.", orden=5)
    e.kb.guardar_fragmentos([nuevo])
    e.kb.marcar_lectura_nueva(sid)
    e.ia.respuesta_fija = json.dumps({
        "tipo_gestion": "medicina_laboral", "subtipo": "controversia", "confianza": 0.99, "justificacion": "x",
        "evidencias_clasificacion": [{"fragmento_id": nuevo.id, "cita": "Presento controversia y apelación"}],
        "datos": [{"campo": "documento_afectado", "valor": "52123456", "fragmento_id": nuevo.id,
                   "cita": "cédula 52123456"},
                  {"campo": "nombre_afectado", "valor": "Marta Sintética Dos", "fragmento_id": nuevo.id,
                   "cita": "Afectada Marta Sintética Dos"}]})
    sin_umbral = ProyectoAnalisis(e.cfg, e.kb, e.ia, e.formulario, e.sgdea, FuenteInstitucionalLocal(), e.auditoria,
                                  MOTOR, CATALOGO, parametros=Parametros(ParametrosFijos(),
                                                                         defectos={"umbral_confianza": 0.0}))
    segundo = sin_umbral.analizar(sid)
    assert segundo.origen_decision == OrigenDecision.RADICADOR and segundo.radicacion is None and e.sgdea.llamadas == 0
    campo = _campos(segundo)["documento_afectado"]
    assert campo.valor == "52123456" and campo.opciones[:2] == ["52123456", "1012345678"]
    assert MotivoRevision.IDENTIDAD_CAMBIADA.value in segundo.motivos_revision
    assert any(ev.accion == "identidad_cambiada" for ev in e.auditoria.eventos(sid))


def test_una_reclasificacion_del_mismo_original_no_cambia_el_caso_del_correo(tmp_path):
    s = _Sistema(tmp_path)
    original, _ = s.llega(EMPRESA, TEXTO_ML_CONTROVERSIA, llegada=LLEGADA)
    s.analizar(original.id)
    enlace = frozenset({"reclasificaciones"})
    antes = s.instantanea(original.id, enlace)
    origen = OrigenReclasificacion(id=77, estado="PENDIENTE", numero_pqrd="ENT-FICTICIO-77",
                                   fecha_pqrd=LLEGADA + timedelta(hours=2), correo_original=EMPRESA,
                                   asunto_original="Controversia dictamen")
    reclasificada, ingreso = s.llega(EMPRESA, TEXTO_ML_CONTROVERSIA.replace("1012345678", "52123456").replace(
        "Laura Sintética Uno", "Marta Sintética Dos"), hilo=None, canal=Canal.RECLASIFICACION_PQRD,
        campos={"documento_afectado": "52123456", "nombre_afectado": "Marta Sintética Dos"}, reclasificacion=origen)
    assert ingreso.solicitud_id == reclasificada.id
    propuesta = s.analizar(reclasificada.id)
    assert propuesta.estado == EstadoSolicitud.PROPUESTA and propuesta.radicacion is None
    assert s.instantanea(original.id, enlace) == antes and s.a.sgdea.llamadas == 1
    assert s.a.kb.obtener_solicitud(original.id).reclasificaciones == [reclasificada.id]


def test_un_formulario_web_con_otra_identidad_no_cambia_el_caso_del_correo(tmp_path):
    s = _Sistema(tmp_path)
    original, _ = s.llega(EMPRESA, TEXTO_ML_CONTROVERSIA)
    s.analizar(original.id)
    antes = s.instantanea(original.id)
    web, ingreso = s.llega(EMPRESA, TEXTO_ML_CONTROVERSIA, hilo=None, canal=Canal.FORMULARIO_WEB,
                           campos={"documento_afectado": "52123456", "nombre_afectado": "Marta Sintética Dos"})
    assert ingreso.tipo == TipoIngreso.NUEVA and ingreso.solicitud_id == web.id
    s.analizar(web.id)
    assert s.instantanea(original.id) == antes


CARTA_PROPIA = ("Yo, Laura Sintética Uno, identificada con cédula 1012345678, presento controversia y apelación frente al "
                "dictamen de la junta regional de calificación, siniestro 501234563. Solicito copia del dictamen al "
                "correo desde el que escribo.")
REGISTRADO = "laura.uno@correo-sintetico.example"


def _dice_ser_la_afectada(tmp_path, remitente, umbral=0.9):
    e = entorno(tmp_path, umbral=umbral)
    sid = registrar(e.kb, [CARTA_PROPIA])
    _con_remitente(e, sid, remitente)
    fid = e.kb.fragmentos(sid)[0].id
    cita = lambda campo, valor, texto: {"campo": campo, "valor": valor, "fragmento_id": fid, "cita": texto}  # noqa: E731
    e.ia.respuesta_fija = json.dumps({
        "tipo_gestion": "medicina_laboral", "subtipo": "controversia", "confianza": 0.97, "justificacion": "x",
        "evidencias_clasificacion": [{"fragmento_id": fid,
                                      "cita": "presento controversia y apelación frente al dictamen"}],
        "datos": [cita("documento_afectado", "1012345678", "cédula 1012345678"),
                  cita("nombre_afectado", "Laura Sintética Uno", "Yo, Laura Sintética Uno"),
                  cita("numero_siniestro", "501234563", "siniestro 501234563"),
                  cita("documento_remitente", "1012345678", "cédula 1012345678"),
                  cita("nombre_remitente", "Laura Sintética Uno", "Yo, Laura Sintética Uno")]})
    return e, e.p2.analizar(sid)


def test_la_persona_desde_su_correo_registrado_se_radica_sola(tmp_path):
    e, caso = _dice_ser_la_afectada(tmp_path, REGISTRADO)
    assert caso.estado == EstadoSolicitud.RADICADA, (caso.motivos_revision, caso.validacion.frenos)
    assert _campos(caso)["correo_remitente"].valor == REGISTRADO


@pytest.mark.parametrize("remitente", ["atacante@gmail.com", "atacante@correo-ajeno.example"])
def test_quien_dice_ser_una_persona_registrada_no_cambia_su_correo_sin_revision(tmp_path, remitente):
    e, caso = _dice_ser_la_afectada(tmp_path, remitente, umbral=0.1)
    c = _campos(caso)
    assert caso.origen_decision == OrigenDecision.RADICADOR and caso.radicacion is None and e.sgdea.llamadas == 0
    assert c["correo_remitente"].advertencias == ["correo_distinto_del_registrado"]
    assert c["correo_remitente"].opciones == [remitente, REGISTRADO]
    assert "revision:correo_remitente:correo_distinto_del_registrado" in caso.validacion.frenos
    afectado = c["correo_afectado"]
    assert afectado.valor == REGISTRADO or (afectado.advertencias == ["correo_distinto_del_registrado"]
                                            and afectado.opciones == [remitente, REGISTRADO])


class _FuenteEspia(FuenteInstitucionalLocal):
    def __init__(self) -> None:
        super().__init__()
        self.buzones: list[str] = []

    def entidades_del_correo(self, correo, hasta=None, excluir=None):
        self.buzones.append(correo)
        return ()


@pytest.mark.parametrize("autenticacion, consulta", [(PASA, True), (None, True), (FALLA, False)])
def test_la_consulta_anticipada_no_busca_la_entidad_de_un_buzon_sin_autenticar(tmp_path, autenticacion, consulta):
    from radicacion.p2_analisis.validacion import Validador

    e = entorno(tmp_path)
    sid = registrar(e.kb, [CARTA_JUNTA])
    _con_remitente(e, sid, BUZON_JUNTA, JUNTA, autenticacion)
    fuente = _FuenteEspia()
    Validador(e.kb, CATALOGO, fuente).precargar(sid, [])
    assert (fuente.buzones == [BUZON_JUNTA]) is consulta


DOS_PERSONAS = ("Presento controversia y apelación frente al dictamen de la junta regional de calificación. Afectada "
                "Marta Sintética Dos, con cédula 52123456. También consta Laura Sintética Uno, con cédula 1012345678."
                "{siniestro}\nEmpresa remitente Empresa Sintética A S.A.S., NIT 860.069.804-2, medicina laboral.")


def _elige_a(e, sid, documento, nombre, cita_nombre, siniestro=None):
    fid = e.kb.fragmentos(sid)[0].id
    for numero in ("52123456", "1012345678"):
        dato_p1(e.kb, sid, "documento_identidad", f"CC {numero}", f"cédula {numero}")
    cita = lambda campo, valor, texto: {"campo": campo, "valor": valor, "fragmento_id": fid, "cita": texto}  # noqa: E731
    datos = [cita("documento_afectado", documento, f"cédula {documento}"), cita("nombre_afectado", nombre, cita_nombre),
             cita("nit_remitente", "860.069.804-2", "NIT 860.069.804-2"),
             cita("nombre_remitente", "Empresa Sintética A S.A.S.", "Empresa remitente Empresa Sintética A S.A.S.")]
    if siniestro:
        datos.append(cita("numero_siniestro", siniestro, f"siniestro {siniestro}"))
    e.ia.respuesta_fija = json.dumps({
        "tipo_gestion": "medicina_laboral", "subtipo": "controversia", "confianza": 0.99, "justificacion": "x",
        "evidencias_clasificacion": [{"fragmento_id": fid, "cita": "Presento controversia y apelación"}],
        "datos": datos})


@pytest.mark.parametrize("documento, nombre, cita, otra", [
    ("52123456", "Marta Sintética Dos", "Afectada Marta Sintética Dos", "1012345678"),
    ("1012345678", "Laura Sintética Uno", "consta Laura Sintética Uno", "52123456"),
])
def test_dos_personas_registradas_en_el_mismo_mensaje_las_decide_una_persona(tmp_path, documento, nombre, cita, otra):
    e = entorno(tmp_path, umbral=0.1)
    sid = registrar(e.kb, [DOS_PERSONAS.format(siniestro="")])
    _con_remitente(e, sid, EMPRESA)
    _elige_a(e, sid, documento, nombre, cita)
    caso = e.p2.analizar(sid)
    campo = _campos(caso)["documento_afectado"]
    assert caso.origen_decision == OrigenDecision.RADICADOR and caso.radicacion is None and e.sgdea.llamadas == 0
    assert MotivoRevision.IDENTIDAD_EN_CONFLICTO.value in caso.motivos_revision, caso.validacion.observaciones
    assert campo.opciones == [documento, otra]


def test_el_siniestro_propio_escrito_en_el_mensaje_decide_entre_las_dos_personas(tmp_path):
    e = entorno(tmp_path)
    sid = registrar(e.kb, [DOS_PERSONAS.format(siniestro=" El caso es el siniestro 502345670.")])
    _con_remitente(e, sid, EMPRESA)
    _elige_a(e, sid, "52123456", "Marta Sintética Dos", "Afectada Marta Sintética Dos", "502345670")
    caso = e.p2.analizar(sid)
    assert MotivoRevision.IDENTIDAD_EN_CONFLICTO.value not in caso.motivos_revision, caso.validacion.observaciones
    assert _documento(caso) == "52123456"
