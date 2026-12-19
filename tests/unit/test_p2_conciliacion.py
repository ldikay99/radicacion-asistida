"""P2 · conciliación con la radicación final y reclamo de casos entre corridas traslapadas."""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone

import pytest
from p2_apoyo import PEDIDOS_IA, TEXTO_ML_CONTROVERSIA, entorno, registrar

from radicacion.adaptadores.embeddings_local import EmbeddingsLocal
from radicacion.base_conocimiento.sqlite_local import BaseConocimientoSQLite
from radicacion.dominio.modelos import (
    Anexo,
    Canal,
    Caso,
    Conciliacion,
    DecisionReclasificacion,
    EstadoConciliacion,
    EstadoSolicitud,
    OrigenDecision,
    PropuestaReclasificacion,
    Solicitud,
    ahora,
)
from radicacion.p2_analisis.casos import RegistroCasos
from radicacion.p2_analisis.conciliacion import (
    ALERTA_SIN_CONCILIAR,
    AciertoCampo,
    acierto_por_campo,
    consulta_de,
    correlacionar,
    radicacion_conciliada,
)
from radicacion.p2_analisis.radicador import valores_sugeridos
from radicacion.puertos import ConsultaConciliacion, RadicadoExistente

DOCUMENTO = "1012345678"


def al_formulario(e, remitente: str | None = None) -> Caso:
    sid = registrar(e.kb, [TEXTO_ML_CONTROVERSIA])
    if remitente:
        solicitud = e.kb.obtener_solicitud(sid)
        solicitud.remitente = remitente
        e.kb.guardar_solicitud(solicitud)
    caso = e.p2.analizar(sid, 1)
    assert caso.estado == EstadoSolicitud.ENVIADA_FORMULARIO
    return caso


def vencido(caso: Caso, horas: float = 2):
    return caso.conciliacion.proxima_consulta + timedelta(hours=horas)


def acciones(e, sid):
    return [ev.accion for ev in e.auditoria.eventos(sid) if ev.etapa == "p2.conciliacion"]


def test_correo_conciliado_lleva_su_numero_a_la_propuesta_de_su_reclasificacion(tmp_path):
    e = entorno(tmp_path, umbral=0.99)
    caso = al_formulario(e)
    reclasificacion = Solicitud(canal=Canal.RECLASIFICACION_PQRD, cuerpo="Reclasificación sintética de PQRD.")
    e.kb.guardar_solicitud(reclasificacion)
    e.kb.guardar_caso(Caso(solicitud_id=reclasificacion.id, estado=EstadoSolicitud.PROPUESTA,
                           propuesta=PropuestaReclasificacion(decision=DecisionReclasificacion.APROBAR,
                                                              numero_pqrd="ENT-PQRD-9", correos=[caso.solicitud_id])))
    correo = e.kb.obtener_solicitud(caso.solicitud_id)
    correo.reclasificaciones = [reclasificacion.id]
    e.kb.guardar_solicitud(correo)
    e.conciliacion.registrar(RadicadoExistente(
        numero_radicado="ENT20260000000778", id_sgdea="78", expediente="EXP-2026-2", estado="radicado",
        radicado_en=ahora(), usuario="radicador.sintetico", documento=DOCUMENTO, valores=valores_sugeridos(caso),
        textos=(f"[RAD-IA:{caso.solicitud_id}] Controversia",)))
    assert e.conciliador.ejecutar(10, momento=vencido(caso))["conciliadas"] == 1
    propuesta = e.kb.obtener_caso(reclasificacion.id)
    assert propuesta.propuesta.radicados_por_correo == ["ENT20260000000778"] and propuesta.reclamado_por is None
    assert "propuesta_con_radicado_por_correo" in acciones(e, reclasificacion.id)

def test_radicado_humano_por_referencia_concilia_y_compara_campo_por_campo(tmp_path):
    e = entorno(tmp_path, umbral=0.99)
    caso = al_formulario(e)
    finales = {**valores_sugeridos(caso), "numero_siniestro": "501234999"}
    e.conciliacion.registrar(RadicadoExistente(
        numero_radicado="ENT20260000000777", id_sgdea="77", expediente="EXP-2026-1", estado="radicado",
        radicado_en=ahora(), usuario="radicador.sintetico", documento=DOCUMENTO, valores=finales,
        textos=(f"[RAD-IA:{caso.solicitud_id}] Controversia",)))
    resumen = e.conciliador.ejecutar(10, momento=vencido(caso))
    assert (resumen["consultadas"], resumen["conciliadas"]) == (1, 1)
    final = e.kb.obtener_caso(caso.solicitud_id)
    c = final.conciliacion
    assert final.estado == EstadoSolicitud.RADICADA and final.reclamado_por is None
    assert final.radicacion.numero_radicado == "ENT20260000000777" and final.radicacion.id_sgdea == "77"
    assert (c.estado, c.metodo, c.origen) == (EstadoConciliacion.CONCILIADA, "referencia", OrigenDecision.RADICADOR)
    assert (c.expediente, c.usuario, c.valores_finales) == ("EXP-2026-1", "radicador.sintetico", finales)
    assert c.comparacion["numero_siniestro"] is False and c.comparacion["documento_afectado"] is True
    evento = next(ev for ev in e.auditoria.eventos(caso.solicitud_id) if ev.accion == "conciliada")
    assert evento.detalle["campos_corregidos"] == ["numero_siniestro"]
    assert "501234999" not in str(evento.detalle)
    acierto = acierto_por_campo([final])
    assert acierto["numero_siniestro"].porcentaje == 0 and acierto["documento_afectado"].porcentaje == 100
    assert e.kb.casos_por_conciliar(vencido(caso, 100)) == [] and e.sgdea.llamadas == 0


def test_radicacion_automatica_queda_conciliada_con_la_respuesta_sin_consultar(tmp_path):
    e = entorno(tmp_path)
    caso = e.p2.analizar(registrar(e.kb, [TEXTO_ML_CONTROVERSIA]), 1)
    c = caso.conciliacion
    assert caso.estado == EstadoSolicitud.RADICADA
    assert (c.estado, c.metodo, c.origen) == (EstadoConciliacion.CONCILIADA, "respuesta_radicacion",
                                              OrigenDecision.AUTOMATICA)
    assert c.numero_radicado == caso.radicacion.numero_radicado and c.comparacion == {}
    assert e.conciliador.ejecutar(10, momento=ahora() + timedelta(days=1))["consultadas"] == 0
    assert e.conciliacion.consultas == 0 and acierto_por_campo([caso]) == {}


def test_radicacion_automatica_con_lectura_del_radicado_final_por_numero(tmp_path):
    e = entorno(tmp_path, leer_radicado_final=True)
    caso = e.p2.analizar(registrar(e.kb, [TEXTO_ML_CONTROVERSIA]), 1)
    assert caso.conciliacion.estado == EstadoConciliacion.PENDIENTE
    numero = caso.radicacion.numero_radicado
    finales = {**valores_sugeridos(caso), "radicado_judicial": "11001310500320250099999"}
    e.conciliacion.registrar(RadicadoExistente(numero_radicado=numero, estado="radicado", valores=finales))
    assert e.conciliador.ejecutar(10, momento=vencido(caso))["conciliadas"] == 1
    final = e.kb.obtener_caso(caso.solicitud_id)
    assert (final.conciliacion.metodo, final.conciliacion.origen) == ("numero", OrigenDecision.AUTOMATICA)
    assert final.conciliacion.comparacion["radicado_judicial"] is False
    assert final.radicacion == caso.radicacion


def test_referencia_borrada_concilia_por_claves_naturales(tmp_path):
    e = entorno(tmp_path, umbral=0.99)
    caso = al_formulario(e, remitente="Ana.Remitente@correo.test")
    recibido = e.kb.obtener_solicitud(caso.solicitud_id).recibido_en
    e.conciliacion.registrar(RadicadoExistente(numero_radicado="R-LEJOS", documento=DOCUMENTO,
                                               remitente="ana.remitente@correo.test",
                                               radicado_en=recibido + timedelta(days=10)))
    e.conciliacion.registrar(RadicadoExistente(numero_radicado="R-OTRO", documento=DOCUMENTO,
                                               remitente="otra@correo.test", radicado_en=recibido))
    e.conciliacion.registrar(RadicadoExistente(numero_radicado="R-BUENO", documento="1.012.345.678",
                                               remitente="ANA.REMITENTE@correo.test", textos=("sin marca",),
                                               radicado_en=recibido + timedelta(hours=5),
                                               valores={"numero_siniestro": "501234563"}))
    assert e.conciliador.ejecutar(10, momento=vencido(caso))["conciliadas"] == 1
    final = e.kb.obtener_caso(caso.solicitud_id)
    assert final.conciliacion.metodo == "claves_naturales" and final.radicacion.numero_radicado == "R-BUENO"


def test_coincidencia_ambigua_no_concilia_y_queda_con_motivo(tmp_path):
    e = entorno(tmp_path, umbral=0.99)
    caso = al_formulario(e, remitente="ana@correo.test")
    recibido = e.kb.obtener_solicitud(caso.solicitud_id).recibido_en
    for numero in ("R-1", "R-2"):
        e.conciliacion.registrar(RadicadoExistente(numero_radicado=numero, documento=DOCUMENTO,
                                                   remitente="ana@correo.test", radicado_en=recibido,
                                                   valores={"numero_siniestro": "501234563"}))
    resumen = e.conciliador.ejecutar(10, momento=vencido(caso))
    assert (resumen["ambiguas"], resumen["conciliadas"]) == (1, 0)
    final = e.kb.obtener_caso(caso.solicitud_id)
    assert final.estado == EstadoSolicitud.ENVIADA_FORMULARIO and final.radicacion is None
    assert (final.conciliacion.estado, final.conciliacion.motivo) == (EstadoConciliacion.PENDIENTE,
                                                                      "coincidencia_ambigua")


def _consulta(**cambios) -> ConsultaConciliacion:
    base = dict(solicitud_id="sol_x", referencia="[RAD-IA:sol_x]", recibido_en=ahora(), documento=DOCUMENTO,
                remitente="ana@correo.test", anexos=("dictamen.pdf",))
    return ConsultaConciliacion(**{**base, **cambios})


@pytest.mark.parametrize("candidato, metodo", [
    (dict(documento=DOCUMENTO, documentos=("Dictamen.PDF", "ENT1.pdf")), "claves_naturales"),
    (dict(documento=DOCUMENTO), None),
    (dict(documento=DOCUMENTO, remitente="otra@correo.test", documentos=("dictamen.pdf",)), None),
    (dict(documento="999", remitente="ana@correo.test"), None),
    (dict(documento=DOCUMENTO, remitente="ana@correo.test", radicado_en=ahora() + timedelta(days=4)), None),
    (dict(documento="999", textos=("x [RAD-IA:sol_x] y",)), "referencia"),
])
def test_correlacion_exige_coincidencia_fuerte(candidato, metodo):
    consulta = _consulta()
    radicado = RadicadoExistente(numero_radicado="R",
                                 **{"radicado_en": consulta.recibido_en + timedelta(hours=1), **candidato})
    assert correlacionar(consulta, [radicado], timedelta(days=3)).metodo == metodo


def test_numero_conocido_tiene_prioridad_y_la_marca_repetida_es_ambigua():
    marca = ("[RAD-IA:sol_x]",)
    candidatos = [RadicadoExistente(numero_radicado="R1", textos=marca), RadicadoExistente(numero_radicado="R2",
                                                                                         textos=marca)]
    assert correlacionar(_consulta(numero_radicado="R2"), candidatos, timedelta(days=3)).radicado.numero_radicado == "R2"
    assert correlacionar(_consulta(), candidatos, timedelta(days=3)).motivo == "coincidencia_ambigua"


def test_espera_creciente_y_plazo_vencido_queda_sin_conciliar_con_alerta(tmp_path, caplog):
    e = entorno(tmp_path, umbral=0.99)
    caso = al_formulario(e)
    sid = caso.solicitud_id
    momento, esperas = caso.conciliacion.proxima_consulta, []
    for intento in (1, 2, 3):
        assert e.conciliador.ejecutar(10, momento=momento)["no_encontradas"] == 1
        c = e.kb.obtener_caso(sid).conciliacion
        assert c.intentos == intento and c.motivo == "no_encontrada"
        esperas.append(c.proxima_consulta - momento)
        assert e.conciliador.ejecutar(10, momento=momento)["consultadas"] == 0
        momento = c.proxima_consulta
    assert esperas[0] < esperas[1] < esperas[2]
    with caplog.at_level(logging.ERROR):
        resumen = e.conciliador.ejecutar(10, momento=caso.conciliacion.desde + timedelta(days=16))
    assert resumen["sin_conciliar"] == 1
    final = e.kb.obtener_caso(sid)
    assert final.conciliacion.estado == EstadoConciliacion.SIN_CONCILIAR and final.estado == caso.estado
    assert any(getattr(r, "alerta", None) == ALERTA_SIN_CONCILIAR for r in caplog.records)
    assert e.kb.casos_por_conciliar(momento + timedelta(days=30)) == []
    assert acciones(e, sid) == ["no_conciliada"] * 3 + ["sin_conciliar"]


def test_sgdea_no_disponible_reprograma_sin_perder_el_caso(tmp_path):
    e = entorno(tmp_path, umbral=0.99)
    caso = al_formulario(e)
    e.conciliacion.fallar = True
    resumen = e.conciliador.ejecutar(10, momento=vencido(caso))
    assert resumen["errores"] == 1
    c = e.kb.obtener_caso(caso.solicitud_id).conciliacion
    assert (c.estado, c.motivo, c.intentos) == (EstadoConciliacion.PENDIENTE, "consulta_no_disponible", 1)
    assert c.proxima_consulta > vencido(caso)


def test_conciliacion_deshabilitada_no_consulta_y_avisa_una_vez_por_corrida(tmp_path, caplog):
    e = entorno(tmp_path, umbral=0.99, habilitada=False)
    caso = al_formulario(e)
    with caplog.at_level(logging.WARNING):
        resumen = e.corrida().ejecutar()
    assert resumen["conciliacion"]["deshabilitada"] == 1 and resumen["conciliacion"]["consultadas"] == 0
    assert sum("conciliacion deshabilitada" in r.getMessage() for r in caplog.records) == 1
    assert e.conciliacion.consultas == 0
    final = e.kb.obtener_caso(caso.solicitud_id)
    assert final.estado == EstadoSolicitud.ENVIADA_FORMULARIO
    assert final.conciliacion.estado == EstadoConciliacion.PENDIENTE


def test_acierto_por_campo_es_agregable():
    def conciliado(**comparacion) -> Caso:
        return Caso(solicitud_id="s", estado=EstadoSolicitud.RADICADA, conciliacion=Conciliacion(
            estado=EstadoConciliacion.CONCILIADA, desde=ahora(), comparacion=comparacion))
    casos = [conciliado(nombre=True, documento=True), conciliado(nombre=False, documento=True),
             conciliado(nombre=True), Caso(solicitud_id="p", estado=EstadoSolicitud.ENVIADA_FORMULARIO)]
    total = acierto_por_campo(casos)
    assert total["nombre"] == AciertoCampo(3, 2) and total["documento"].porcentaje == 100
    parcial = [acierto_por_campo(casos[:2]), acierto_por_campo(casos[2:])]
    assert parcial[0]["nombre"] + parcial[1]["nombre"] == total["nombre"]
    assert round(total["nombre"].porcentaje, 2) == 66.67 and AciertoCampo().porcentaje is None


def test_dos_corridas_traslapadas_no_trabajan_el_mismo_caso(tmp_path):
    e = entorno(tmp_path)
    sid = registrar(e.kb, [TEXTO_ML_CONTROVERSIA])
    otra = e.otra_corrida()
    vistos = []
    generar = e.ia.generar
    una_vez = threading.Lock()

    def generar_con_traslape(*args):
        with una_vez:
            if not vistos:
                vistos.append(otra.analizar(sid, 1))
                vistos.append(otra.continuar(sid))
        return generar(*args)

    e.ia.generar = generar_con_traslape
    caso = e.p2.analizar(sid, 1)
    assert caso.estado == EstadoSolicitud.RADICADA and caso.reclamado_por is None
    assert vistos[0].reclamado_por == e.p2.casos.proceso and vistos[1] is None
    assert e.ia.llamadas == 1 * PEDIDOS_IA and e.sgdea.llamadas == 1
    assert [ev.accion for ev in e.auditoria.eventos(sid) if ev.accion == "caso_reclamado_por_otro"] == \
        ["caso_reclamado_por_otro"] * 2


def test_corridas_traslapadas_sobre_la_cola_omiten_el_caso_reclamado(tmp_path):
    e = entorno(tmp_path)
    ids = [registrar(e.kb, [TEXTO_ML_CONTROVERSIA]) for _ in range(2)]
    otra_corrida = e.corrida()
    otra_corrida.p2 = e.otra_corrida()
    resumenes, en_curso = [], []
    generar = e.ia.generar

    def generar_con_traslape(*args):
        if not en_curso:
            en_curso.append(True)
            resumenes.append(otra_corrida.analizar())
        return generar(*args)

    e.ia.generar = generar_con_traslape
    propio = e.corrida().analizar()
    ajeno = resumenes[0]
    assert (ajeno["omitidas"], ajeno["radicadas"], propio["errores"]) == (1, 1, 0)
    assert e.ia.llamadas == 2 * PEDIDOS_IA and e.sgdea.llamadas == 2
    assert all(e.kb.obtener_caso(i).estado == EstadoSolicitud.RADICADA for i in ids)


def test_reclamo_atomico_en_sqlite_solo_gana_una_corrida(tmp_path):
    kb = BaseConocimientoSQLite(tmp_path / "kb.db", EmbeddingsLocal(dimension=16))
    resultados: list[Caso | None] = []
    barrera = threading.Barrier(8)

    def reclamar(i: int) -> None:
        registro = RegistroCasos(BaseConocimientoSQLite(tmp_path / "kb.db", EmbeddingsLocal(dimension=16)),
                                 f"p2_{i}", timedelta(minutes=15))
        barrera.wait()
        resultados.append(registro.reclamar("sol_compartida"))

    hilos = [threading.Thread(target=reclamar, args=(i,)) for i in range(8)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join()
    ganadores = [r for r in resultados if r is not None]
    assert len(ganadores) == 1 and kb.obtener_caso("sol_compartida").reclamado_por == ganadores[0].reclamado_por


SINIESTRO = {"numero_siniestro": "501234563"}


def _candidato(**cambios) -> RadicadoExistente:
    base = dict(numero_radicado="R", documento=DOCUMENTO, remitente="ana@correo.test", radicado_en=ahora(),
                valores=SINIESTRO)
    return RadicadoExistente(**{**base, **cambios})


@pytest.mark.parametrize("candidato, metodo", [
    (dict(), "claves_naturales"),
    (dict(valores={}), None),
    (dict(valores={"numero_siniestro": "No aplica"}), None),
    (dict(textos=("Radicación [RAD-IA:sol_otra] controversia",)), None),
    (dict(radicado_en=ahora() - timedelta(days=2)), None),
    (dict(radicado_en=ahora() + timedelta(days=2), valores={"fecha_dictamen": "15/03/2026"}), "claves_naturales"),
])
def test_claves_naturales_exigen_senal_adicional_y_descartan_candidatos_ajenos(candidato, metodo):
    consulta = _consulta(anexos=(), senales={**SINIESTRO, "fecha_dictamen": "2026-03-15"})
    assert correlacionar(consulta, [_candidato(**candidato)], timedelta(days=3)).metodo == metodo


def test_radicado_ya_conciliado_con_otro_caso_no_se_asocia():
    consulta = _consulta(anexos=(), senales=SINIESTRO)
    candidatos = [_candidato(numero_radicado="R-DE-OTRO"), _candidato(numero_radicado="R-LIBRE")]
    assert correlacionar(consulta, candidatos, timedelta(days=3)).motivo == "coincidencia_ambigua"
    elegido = correlacionar(consulta, candidatos, timedelta(days=3), ocupados={"R-DE-OTRO"}).radicado
    assert elegido.numero_radicado == "R-LIBRE"


def test_conciliador_descarta_el_radicado_de_otro_caso(tmp_path):
    e = entorno(tmp_path, umbral=0.99)
    caso = al_formulario(e, remitente="ana@correo.test")
    recibido = e.kb.obtener_solicitud(caso.solicitud_id).recibido_en
    otro = Caso(solicitud_id="sol_otro_caso", estado=EstadoSolicitud.RADICADA, conciliacion=Conciliacion(
        estado=EstadoConciliacion.CONCILIADA, desde=ahora(), numero_radicado="R-AJENO"))
    e.kb.guardar_caso(otro)
    e.conciliacion.registrar(RadicadoExistente(numero_radicado="R-AJENO", documento=DOCUMENTO,
                                               remitente="ana@correo.test", radicado_en=recibido + timedelta(hours=1),
                                               valores=SINIESTRO))
    assert e.conciliador.ejecutar(10, momento=vencido(caso))["no_encontradas"] == 1
    assert e.kb.obtener_caso(caso.solicitud_id).radicacion is None


def test_falla_al_reclamar_o_liberar_un_caso_no_detiene_la_conciliacion(tmp_path, caplog):
    e = entorno(tmp_path, umbral=0.99)
    casos = [al_formulario(e) for _ in range(3)]
    for c in casos:
        e.conciliacion.registrar(RadicadoExistente(numero_radicado=f"R-{c.solicitud_id}", documento=DOCUMENTO,
                                                   textos=(f"[RAD-IA:{c.solicitud_id}]",)))
    reclamar, liberar = e.p2.casos.reclamar, e.p2.casos.liberar

    def reclamar_con_falla(sid, momento=None):
        if sid == casos[0].solicitud_id:
            raise ConnectionError("503 servicio no disponible")
        return reclamar(sid, momento)

    def liberar_con_falla(sid, lectura=None):
        resultado = liberar(sid, lectura)
        if sid == casos[1].solicitud_id:
            raise ConnectionError("503 servicio no disponible")
        return resultado

    e.p2.casos.reclamar, e.p2.casos.liberar = reclamar_con_falla, liberar_con_falla
    with caplog.at_level(logging.ERROR):
        resumen = e.conciliador.ejecutar(10, momento=max(vencido(c) for c in casos))
    assert (resumen["errores"], resumen["conciliadas"]) == (2, 1)
    assert e.kb.obtener_caso(casos[2].solicitud_id).estado == EstadoSolicitud.RADICADA


def test_el_reclamo_usa_la_hora_actual_y_no_nace_vencido(tmp_path):
    e = entorno(tmp_path, umbral=0.99)
    caso = al_formulario(e)
    sid = caso.solicitud_id
    guardado = e.kb.obtener_caso(sid)
    guardado.conciliacion.proxima_consulta = ahora() - timedelta(hours=2)
    e.kb.guardar_caso(guardado)
    vigentes = []
    consultar = e.conciliacion.consultar

    def consultar_y_revisar(consulta):
        vigentes.append(e.kb.obtener_caso(sid).reclamado_hasta > ahora())
        return consultar(consulta)

    e.conciliacion.consultar = consultar_y_revisar
    e.conciliador.ejecutar(10, momento=ahora() - timedelta(hours=1))
    assert vigentes == [True]


def test_anexo_posterior_al_formulario_queda_pendiente_como_adjunto(tmp_path):
    e = entorno(tmp_path, umbral=0.99)
    sid = registrar(e.kb, [TEXTO_ML_CONTROVERSIA], anexos=["dictamen.pdf"])
    caso = e.p2.analizar(sid, 1)
    assert caso.estado == EstadoSolicitud.ENVIADA_FORMULARIO
    enviado = e.kb.obtener_solicitud(sid).anexos[0]
    solicitud = e.kb.obtener_solicitud(sid)
    solicitud.anexos.append(Anexo(nombre="complemento.pdf", tipo_mime_real="application/pdf", ruta_almacen="x/c"))
    e.kb.guardar_solicitud(solicitud)
    posterior = solicitud.anexos[-1]
    e.conciliacion.registrar(RadicadoExistente(numero_radicado="R-FINAL", id_sgdea="55", documento=DOCUMENTO,
                                               textos=(f"[RAD-IA:{sid}]",)))
    assert e.conciliador.ejecutar(10, momento=vencido(caso))["conciliadas"] == 1
    r = e.kb.obtener_caso(sid).radicacion
    assert r.adjuntos_pendientes == [posterior.id] and set(r.anexos_incluidos) == {enviado.id, posterior.id}


def _radicado_por_claves(e, caso, numero="R-CLAVES", documentos=None) -> None:
    recibido = e.kb.obtener_solicitud(caso.solicitud_id).recibido_en
    e.conciliacion.registrar(RadicadoExistente(numero_radicado=numero, id_sgdea="55", documento=DOCUMENTO,
                                               remitente="ana@correo.test", radicado_en=recibido + timedelta(hours=1),
                                               valores=dict(SINIESTRO), documentos=documentos))


def test_otro_caso_pendiente_con_el_mismo_documento_impide_asociar_por_claves(tmp_path):
    e = entorno(tmp_path, umbral=0.99)
    casos = [al_formulario(e, remitente="ana@correo.test") for _ in range(2)]
    _radicado_por_claves(e, casos[0])
    resumen = e.conciliador.ejecutar(10, momento=max(vencido(c) for c in casos))
    assert (resumen["conciliadas"], resumen["ambiguas"]) == (0, 2)
    for c in casos:
        final = e.kb.obtener_caso(c.solicitud_id)
        assert final.radicacion is None and final.conciliacion.motivo == "coincidencia_ambigua"


def test_la_marca_concilia_aunque_otro_caso_tenga_el_mismo_documento(tmp_path):
    e = entorno(tmp_path, umbral=0.99)
    casos = [al_formulario(e, remitente="ana@correo.test") for _ in range(2)]
    e.conciliacion.registrar(RadicadoExistente(numero_radicado="R-MARCA", documento=DOCUMENTO,
                                               textos=(f"[RAD-IA:{casos[0].solicitud_id}]",)))
    assert e.conciliador.ejecutar(10, momento=vencido(casos[0]))["conciliadas"] == 1


def test_asociado_por_claves_no_sube_anexos_nuevos_al_radicado(tmp_path, caplog):
    e = entorno(tmp_path, umbral=0.99)
    sid = registrar(e.kb, [TEXTO_ML_CONTROVERSIA], anexos=["dictamen.pdf"])
    solicitud = e.kb.obtener_solicitud(sid)
    solicitud.remitente = "ana@correo.test"
    e.kb.guardar_solicitud(solicitud)
    caso = e.p2.analizar(sid, 1)
    solicitud = e.kb.obtener_solicitud(sid)
    solicitud.anexos.append(Anexo(nombre="complemento.pdf", tipo_mime_real="application/pdf", ruta_almacen="x/c"))
    e.kb.guardar_solicitud(solicitud)
    _radicado_por_claves(e, caso, documentos=("dictamen.pdf",))
    with caplog.at_level(logging.WARNING):
        assert e.conciliador.ejecutar(10, momento=vencido(caso))["conciliadas"] == 1
    final = e.kb.obtener_caso(sid)
    assert final.conciliacion.metodo == "claves_naturales" and final.radicacion.adjuntos_pendientes == []
    assert "complemento_retenido:1" in final.radicacion.observaciones
    assert any(getattr(r, "alerta", None) == "RAD-ADJUNTOS-INCOMPLETOS" for r in caplog.records)
    solicitud = e.kb.obtener_solicitud(sid)
    solicitud.anexos.append(Anexo(nombre="otro.pdf", tipo_mime_real="application/pdf", ruta_almacen="x/o"))
    e.kb.guardar_solicitud(solicitud)
    e.kb.marcar_lectura_nueva(sid)
    final = e.p2.analizar(sid, 2)
    assert final.radicacion.adjuntos_pendientes == [] and e.sgdea.llamadas == 0


def _caso_con_documento(tipo: str, documento: str) -> tuple[Caso, Solicitud]:
    from radicacion.dominio.modelos import EstadoCampo, ResultadoValidacion
    campos = [EstadoCampo(campo="tipo_documento_afectado", valor=tipo),
              EstadoCampo(campo="documento_afectado", valor=documento)]
    caso = Caso(solicitud_id="sol_doc", estado=EstadoSolicitud.ENVIADA_FORMULARIO,
                validacion=ResultadoValidacion(valido=True, campos=campos))
    return caso, Solicitud(id="sol_doc", canal=Canal.CORREO)


@pytest.mark.parametrize("tipo, documento, esperado", [
    ("CE", "ab-12345", "AB12345"), ("PA", "AX 998877", "AX998877"), ("PE", "123456789012345", "123456789012345"),
    ("PT", "1234.5678", "12345678"), ("CC", "1.012.345.678", "1012345678"), ("NIT", "860069804-2", "860069804"),
])
def test_busqueda_por_documento_normaliza_segun_el_tipo(tipo, documento, esperado):
    caso, solicitud = _caso_con_documento(tipo, documento)
    consulta = consulta_de(caso, solicitud, "[RAD-IA:{solicitud_id}]")
    assert consulta.documento == esperado and consulta.sugeridos == valores_sugeridos(caso)


def test_claves_naturales_con_documento_alfanumerico():
    consulta = _consulta(documento="AB12345", anexos=("dictamen.pdf",))
    candidato = RadicadoExistente(numero_radicado="R", documento="ab-12345", radicado_en=ahora(),
                                  remitente="ana@correo.test", documentos=("dictamen.pdf",))
    assert correlacionar(consulta, [candidato], timedelta(days=3)).metodo == "claves_naturales"
    otro = RadicadoExistente(numero_radicado="R", documento="12345", radicado_en=ahora(), documentos=("dictamen.pdf",))
    assert correlacionar(consulta, [otro], timedelta(days=3)).metodo is None


def test_fecha_del_radicado_sin_hora_se_compara_por_fecha():
    colombia = timezone(timedelta(hours=-5))
    recibido = datetime(2026, 12, 1, 15, tzinfo=timezone.utc)
    consulta = _consulta(recibido_en=recibido, anexos=("dictamen.pdf",))

    def candidato(dia: int) -> RadicadoExistente:
        return RadicadoExistente(numero_radicado="R", documento=DOCUMENTO, documentos=("dictamen.pdf",),
                                 radicado_en=datetime(2026, 12, dia, tzinfo=colombia), radicado_sin_hora=True)
    assert correlacionar(consulta, [candidato(1)], timedelta(days=3)).metodo == "claves_naturales"
    assert correlacionar(consulta, [candidato(4)], timedelta(days=3)).metodo == "claves_naturales"
    assert correlacionar(consulta, [candidato(5)], timedelta(days=3)).metodo is None
    assert correlacionar(consulta, [candidato(30)], timedelta(days=3)).metodo is None


def test_codigo_no_comparable_no_cuenta_como_correccion_y_el_origen_viene_de_sgdea(tmp_path):
    e = entorno(tmp_path, leer_radicado_final=True)
    caso = e.p2.analizar(registrar(e.kb, [TEXTO_ML_CONTROVERSIA]), 1)
    finales = {k: v for k, v in valores_sugeridos(caso).items() if k != "nombre_afectado"}
    e.conciliacion.registrar(RadicadoExistente(numero_radicado=caso.radicacion.numero_radicado, valores=finales,
                                               no_comparables=("nombre_afectado",), origen=OrigenDecision.RADICADOR))
    assert e.conciliador.ejecutar(10, momento=vencido(caso))["conciliadas"] == 1
    c = e.kb.obtener_caso(caso.solicitud_id).conciliacion
    assert "nombre_afectado" not in c.comparacion and all(c.comparacion.values())
    assert c.origen == OrigenDecision.RADICADOR
    evento = next(ev for ev in e.auditoria.eventos(caso.solicitud_id) if ev.accion == "conciliada")
    assert evento.detalle["campos_no_comparables"] == ["nombre_afectado"]
    assert evento.detalle["campos_corregidos"] == []


def test_sin_busqueda_por_documento_los_casos_del_formulario_no_vencen(tmp_path, caplog):
    e = entorno(tmp_path, umbral=0.99)
    casos = [al_formulario(e) for _ in range(2)]
    e.conciliacion.por_documento = False
    with caplog.at_level(logging.WARNING):
        resumen = e.conciliador.ejecutar(10, momento=casos[0].conciliacion.desde + timedelta(days=30))
    assert resumen["deshabilitada"] == 1 and resumen["sin_conciliar"] == 0 and e.conciliacion.consultas == 0
    assert sum("conciliacion deshabilitada" in r.getMessage() for r in caplog.records) == 1
    for c in casos:
        final = e.kb.obtener_caso(c.solicitud_id).conciliacion
        assert final.estado == EstadoConciliacion.PENDIENTE and final.intentos == 0


def test_los_anexos_se_comparan_con_el_nombre_que_se_subio_a_sgdea():
    caso, solicitud = _caso_con_documento("CC", DOCUMENTO)
    solicitud.anexos = [Anexo(id="anx_1", nombre="factura.pdf", tipo_mime_real="text/plain"),
                        Anexo(id="anx_2", nombre="dictamen.pdf", tipo_mime_real="application/pdf")]
    assert consulta_de(caso, solicitud, "[RAD-IA:{solicitud_id}]").anexos == ("factura.txt", "dictamen.pdf")
    radicado = RadicadoExistente(numero_radicado="ENT20260000000001", documentos=("factura.txt", "dictamen.pdf"))
    assert radicacion_conciliada(caso, solicitud, radicado).adjuntos_pendientes == []
