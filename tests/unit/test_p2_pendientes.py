"""P2 · espera de documento, complemento de radicado, motivos codificados, reclamo de casos y pendientes."""
from __future__ import annotations

import logging
from datetime import timedelta

import pytest
from p2_apoyo import (
    PEDIDOS_IA,
    TEXTO_ML_CONTROVERSIA,
    TEXTO_PQRD,
    entorno,
    fragmento,
    registrar,
)

from radicacion.app.job_p2 import ALERTA_ADJUNTOS, ALERTA_AMBIGUA
from radicacion.dominio.modelos import (
    Anexo,
    Desenlace,
    EstadoLecturaAnexo,
    EstadoSolicitud,
    MotivoRevision,
    ResultadoRadicacion,
    TipoDocumento,
    ahora,
)

AUTO = "Afectada Laura Sintética Uno, con cédula 1012345678, siniestro 501234563."
ML_SIN_AFECTADO = TEXTO_ML_CONTROVERSIA.replace(AUTO + "\n", "")


def acciones(e, sid, etapa=None):
    return [ev.accion for ev in e.auditoria.eventos(sid) if etapa is None or ev.etapa == etapa]


def con_anexo(e, sid, nombre="auto.pdf", lectura=EstadoLecturaAnexo.LEIDO, bloqueado=False) -> Anexo:
    solicitud = e.kb.obtener_solicitud(sid)
    anexo = Anexo(nombre=nombre, tipo_mime_real="application/pdf", lectura=lectura,
                  bloqueado=bloqueado)
    solicitud.anexos.append(anexo)
    e.kb.guardar_solicitud(solicitud)
    return anexo


def caso_radicado(e):
    sid = registrar(e.kb, [TEXTO_ML_CONTROVERSIA])
    caso = e.p2.analizar(sid)
    assert caso.estado == EstadoSolicitud.RADICADA and caso.radicacion.anexos_incluidos == []
    return sid


def test_motivos_son_codigos_del_catalogo_y_se_guardan(tmp_path):
    e = entorno(tmp_path, modo="falla")
    sid = registrar(e.kb, [TEXTO_PQRD])
    caso = e.p2.analizar(sid)
    catalogo = {m.value for m in MotivoRevision}
    assert caso.motivos_revision and set(caso.motivos_revision) <= catalogo
    assert {"ia_no_disponible", "sin_sugerencia"} <= set(caso.motivos_revision)
    resumen = e.formulario.resumen(sid)["resumen"]
    assert resumen["motivos_revision"] == caso.motivos_revision and "version" not in resumen
    assert resumen["duplicado_de"] is None and resumen["campos_senalados"] == []
    assert e.kb.obtener_caso(sid).motivos_revision == caso.motivos_revision


def test_con_la_ia_caida_el_caso_queda_en_la_cola_y_uno_que_falla_solo_lo_ve_una_persona(tmp_path):
    e = entorno(tmp_path, modo="falla")
    e.p2.reintentar_sin_ia = True
    sid = registrar(e.kb, [TEXTO_ML_CONTROVERSIA])
    for respondidos in (0, 0, 0, 0, 1, 2):
        e.p2._respuestas_ia = respondidos
        with pytest.raises(TimeoutError):
            e.p2.analizar(sid, 1)
        assert e.kb.obtener_caso(sid).validacion is None
    e.p2._respuestas_ia = 3
    assert "ia_no_disponible" in e.p2.analizar(sid, 1).motivos_revision


@pytest.mark.parametrize("lectura", [EstadoLecturaAnexo.INCOMPLETO, EstadoLecturaAnexo.PROTEGIDO,
                                     EstadoLecturaAnexo.DANADO, EstadoLecturaAnexo.NO_SOPORTADO,
                                     EstadoLecturaAnexo.ERROR])
def test_anexo_sin_lectura_completa_va_a_revision_aunque_esten_los_obligatorios(tmp_path, lectura):
    e = entorno(tmp_path)
    sid = registrar(e.kb, [TEXTO_ML_CONTROVERSIA])
    con_anexo(e, sid, "expediente.pdf", lectura)
    caso = e.p2.analizar(sid)
    assert caso.estado != EstadoSolicitud.RADICADA
    assert MotivoRevision.ANEXO_SIN_LECTURA_COMPLETA.value in caso.motivos_revision


def test_anexo_sin_texto_no_obliga_revision(tmp_path):
    e = entorno(tmp_path)
    sid = registrar(e.kb, [TEXTO_ML_CONTROVERSIA])
    con_anexo(e, sid, "logo.png", EstadoLecturaAnexo.ILEGIBLE)
    caso = e.p2.analizar(sid)
    assert MotivoRevision.ANEXO_SIN_LECTURA_COMPLETA.value not in caso.motivos_revision


def test_sin_informacion_nueva_no_se_vuelve_a_llamar_a_la_ia(tmp_path):
    e = entorno(tmp_path, umbral=0.99)
    sid = registrar(e.kb, [TEXTO_ML_CONTROVERSIA])
    primero = e.p2.analizar(sid)
    segundo = e.p2.analizar(sid)
    assert e.ia.llamadas == 1 * PEDIDOS_IA and segundo.huella_entrada == primero.huella_entrada
    assert "reevaluacion_omitida" in acciones(e, sid, "p2.analisis")


@pytest.mark.parametrize("lectura, motivo", [
    (EstadoLecturaAnexo.PROTEGIDO, MotivoRevision.DOCUMENTO_PROTEGIDO),
    (EstadoLecturaAnexo.DANADO, MotivoRevision.DOCUMENTO_DANADO),
    (EstadoLecturaAnexo.ILEGIBLE, MotivoRevision.DOCUMENTO_ILEGIBLE),
])
def test_obligatorio_faltante_por_documento_espera_y_el_complemento_actualiza_el_formulario(tmp_path, lectura, motivo):
    e = entorno(tmp_path)
    sid = registrar(e.kb, [ML_SIN_AFECTADO])
    anexo = con_anexo(e, sid, "auto_protegido.pdf", lectura)
    caso = e.p2.analizar(sid)
    assert caso.estado == EstadoSolicitud.ESPERANDO_DOCUMENTO and motivo.value in caso.motivos_revision
    resumen = e.formulario.resumen(sid)["resumen"]
    assert resumen["estado"] == "esperando_documento" and resumen["documentos_en_espera"] == [anexo.id]
    assert e.sgdea.llamadas == 0
    con_anexo(e, sid, "auto_legible.pdf")
    e.kb.guardar_fragmentos([fragmento(sid, AUTO, documento="auto_legible.pdf", pagina=1,
                                       tipo_doc=TipoDocumento.ANEXO)])
    e.kb.marcar_lectura_nueva(sid)
    assert e.corrida().analizar()["al_formulario"] == 1
    caso = e.kb.obtener_caso(sid)
    assert caso.estado == EstadoSolicitud.ENVIADA_FORMULARIO and e.ia.llamadas == 2 * PEDIDOS_IA and e.sgdea.llamadas == 0
    assert e.formulario.resumen(sid)["resumen"]["documentos_en_espera"] == []


def test_sin_anexos_legibles_espera_documento_faltante(tmp_path):
    e = entorno(tmp_path)
    caso = e.p2.analizar(registrar(e.kb, [ML_SIN_AFECTADO]))
    assert caso.estado == EstadoSolicitud.ESPERANDO_DOCUMENTO
    assert MotivoRevision.DOCUMENTO_FALTANTE.value in caso.motivos_revision


def test_lectura_incompleta_no_espera_documento(tmp_path):
    e = entorno(tmp_path)
    caso = e.p2.analizar(registrar(e.kb, [ML_SIN_AFECTADO], completa=False))
    assert caso.estado == EstadoSolicitud.ENVIADA_FORMULARIO


def test_hallazgo_de_seguridad_va_al_radicador_aunque_falte_un_documento(tmp_path):
    e = entorno(tmp_path)
    sid = registrar(e.kb, [ML_SIN_AFECTADO])
    con_anexo(e, sid, "protegido.pdf", EstadoLecturaAnexo.PROTEGIDO)
    con_anexo(e, sid, "malicioso.pdf", EstadoLecturaAnexo.BLOQUEADO, bloqueado=True)
    caso = e.p2.analizar(sid)
    assert caso.estado == EstadoSolicitud.ENVIADA_FORMULARIO and "hallazgo_seguridad" in caso.motivos_revision


def test_complemento_de_radicado_se_sube_como_adjunto(tmp_path):
    e = entorno(tmp_path)
    sid = caso_radicado(e)
    nuevo = con_anexo(e, sid, "soporte_adicional.pdf")
    cuarentena = con_anexo(e, sid, "ejecutable.pdf", EstadoLecturaAnexo.BLOQUEADO, bloqueado=True)
    caso = e.p2.analizar(sid)
    r = caso.radicacion
    assert caso.estado == EstadoSolicitud.RADICADA and r.adjuntos_pendientes == []
    assert e.sgdea.radicados[sid]["adjuntos"] == [nuevo.id]
    assert set(r.anexos_incluidos) == {nuevo.id, cuarentena.id}
    assert "complemento_en_cuarentena:1" in r.observaciones and e.ia.llamadas == 1 * PEDIDOS_IA
    assert "complemento_registrado" in acciones(e, sid, "p2.radicacion")
    e.p2.analizar(sid)
    assert e.sgdea.radicados[sid]["adjuntos"] == [nuevo.id]


def test_complemento_de_radicado_reintenta_hasta_el_maximo_en_pendientes(tmp_path, caplog):
    e = entorno(tmp_path)
    sid = caso_radicado(e)
    nuevo = con_anexo(e, sid, "soporte_adicional.pdf")
    e.sgdea.fallar_adjuntos = True
    caso = e.p2.analizar(sid)
    assert caso.radicacion.adjuntos_pendientes == [nuevo.id] and caso.radicacion.intentos_adjuntos == 1
    corrida = e.corrida()
    assert corrida.pendientes()["adjuntos_pendientes"] == 1
    assert corrida.pendientes()["adjuntos_pendientes"] == 1
    with caplog.at_level(logging.ERROR):
        assert corrida.pendientes()["adjuntos_incompletos"] == 1
    final = e.kb.obtener_caso(sid)
    assert final.estado == EstadoSolicitud.RADICADA and final.radicacion.motivo == "adjuntos_incompletos"
    assert any(getattr(r, "alerta", None) == ALERTA_ADJUNTOS for r in caplog.records)
    assert corrida.pendientes()["adjuntos"] == 0


def test_escritura_concurrente_no_pisa_el_caso(tmp_path):
    e = entorno(tmp_path, umbral=0.99)
    sid = registrar(e.kb, [TEXTO_ML_CONTROVERSIA], completa=False)
    e.p2.analizar(sid)
    otro = e.kb.obtener_caso(sid)
    otro.version += 5
    actualizar = e.kb.actualizar_caso
    escrituras = []

    def adelantarse(caso, version_esperada):
        escrituras.append(version_esperada)
        if len(escrituras) == 2:
            e.kb.guardar_caso(otro)
        return actualizar(caso, version_esperada)

    e.kb.actualizar_caso = adelantarse
    e.kb.marcar_lectura_completa(sid)
    caso = e.p2.analizar(sid)
    assert caso.version == otro.version and "conflicto_version" in acciones(e, sid, "p2.analisis")


def test_caso_reclamado_por_otra_corrida_no_llama_a_sgdea(tmp_path):
    e = entorno(tmp_path)
    sid = registrar(e.kb, [TEXTO_ML_CONTROVERSIA])
    e.sgdea.fallar = True
    caso = e.p2.analizar(sid)
    assert caso.estado == EstadoSolicitud.APLAZADA and caso.reclamado_hasta is None
    caso.reclamado_por, caso.reclamado_hasta = "p2_otra", ahora() + timedelta(minutes=5)
    e.kb.guardar_caso(caso)
    e.sgdea.fallar = False
    llamadas = e.sgdea.llamadas
    assert e.p2.continuar(sid) is None and e.sgdea.llamadas == llamadas
    assert e.corrida().pendientes()["omitidas"] == 1 and e.sgdea.llamadas == llamadas
    assert "caso_reclamado_por_otro" in acciones(e, sid, "p2.analisis")
    caso.reclamado_hasta = ahora() - timedelta(seconds=1)
    e.kb.guardar_caso(caso)
    assert e.p2.continuar(sid).estado == EstadoSolicitud.RADICADA


class _SGDEAVerificacion:
    """Responde sin número (por verificar) y nunca encuentra el radicado al verificar."""

    def __init__(self, max_verificaciones: int = 2) -> None:
        self.max = max_verificaciones
        self.llamadas = 0

    def radicar(self, caso, solicitud) -> ResultadoRadicacion:
        self.llamadas += 1
        previo = caso.radicacion
        if previo is None or previo.desenlace != Desenlace.POR_VERIFICAR:
            return ResultadoRadicacion(exitoso=False, desenlace=Desenlace.POR_VERIFICAR, motivo="http_503")
        intentos = previo.intentos_verificacion + 1
        desenlace = Desenlace.RADICACION_AMBIGUA if intentos >= self.max else Desenlace.POR_VERIFICAR
        return previo.model_copy(update={"intentos_verificacion": intentos, "desenlace": desenlace})


def test_pendientes_reintenta_aplazadas(tmp_path):
    e = entorno(tmp_path)
    sid = registrar(e.kb, [TEXTO_ML_CONTROVERSIA])
    e.sgdea.fallar = True
    e.p2.analizar(sid)
    corrida = e.corrida()
    assert corrida.pendientes()["siguen_aplazadas"] == 1
    e.sgdea.fallar = False
    resumen = corrida.pendientes()
    assert (resumen["aplazadas"], resumen["radicadas"]) == (1, 1)
    assert e.kb.obtener_caso(sid).estado == EstadoSolicitud.RADICADA and e.ia.llamadas == 1 * PEDIDOS_IA
    assert corrida.pendientes()["aplazadas"] == 0


def test_pendientes_verifica_y_al_agotar_envia_al_formulario_con_advertencia(tmp_path, caplog):
    e = entorno(tmp_path)
    e.p2._sgdea = sgdea = _SGDEAVerificacion(max_verificaciones=2)
    sid = registrar(e.kb, [TEXTO_ML_CONTROVERSIA])
    assert e.p2.analizar(sid).estado == EstadoSolicitud.APLAZADA
    corrida = e.corrida()
    assert corrida.pendientes()["por_verificar"] == 1
    with caplog.at_level(logging.WARNING):
        resumen = corrida.pendientes()
    assert (resumen["por_verificar"], resumen["al_formulario"]) == (1, 1)
    caso = e.kb.obtener_caso(sid)
    assert caso.estado == EstadoSolicitud.ENVIADA_FORMULARIO and caso.motivos_revision == ["radicacion_ambigua"]
    resumen_formulario = e.formulario.resumen(sid)["resumen"]
    assert resumen_formulario["advertencias"] == ["posible_duplicado"]
    assert any(getattr(r, "alerta", None) == ALERTA_AMBIGUA for r in caplog.records)
    assert corrida.pendientes()["por_verificar"] == 0 and sgdea.llamadas == 3


def test_pendientes_siguen_si_un_caso_falla(tmp_path, caplog):
    e = entorno(tmp_path)
    ids = [registrar(e.kb, [TEXTO_ML_CONTROVERSIA]) for _ in range(2)]
    e.sgdea.fallar = True
    for sid in ids:
        e.p2.analizar(sid)
    e.sgdea.fallar = False
    continuar = e.p2.continuar

    def fallar_el_primero(sid):
        if sid == ids[0]:
            raise RuntimeError("falla")
        return continuar(sid)

    e.p2.continuar = fallar_el_primero
    with caplog.at_level(logging.ERROR):
        resumen = e.corrida().pendientes()
    assert (resumen["errores"], resumen["radicadas"]) == (1, 1)
    assert e.kb.obtener_caso(ids[0]).estado == EstadoSolicitud.APLAZADA


def _caer_al_guardar_el_radicado(e, error: Exception) -> list[str]:
    """La escritura del caso con el número recibido falla una vez (base no disponible, error del caso)."""
    actualizar = e.kb.actualizar_caso
    caidas: list[str] = []

    def actualizar_con_falla(caso, version_esperada):
        if not caidas and caso.radicacion is not None and caso.radicacion.numero_radicado:
            caidas.append(caso.radicacion.numero_radicado)
            raise error
        return actualizar(caso, version_esperada)

    e.kb.actualizar_caso = actualizar_con_falla
    return caidas


def test_falla_transitoria_al_guardar_tras_radicar_no_vuelve_a_radicar(tmp_path):
    e = entorno(tmp_path)
    sid = registrar(e.kb, [TEXTO_ML_CONTROVERSIA])
    caidas = _caer_al_guardar_el_radicado(e, ConnectionError("503 servicio no disponible"))
    with pytest.raises(ConnectionError):
        e.p2.analizar(sid, 1)
    guardado = e.kb.obtener_caso(sid)
    assert guardado.radicacion.desenlace == Desenlace.POR_VERIFICAR and guardado.estado == EstadoSolicitud.APLAZADA
    final = e.p2.analizar(sid, 1)
    assert final.estado == EstadoSolicitud.RADICADA and final.radicacion.numero_radicado == caidas[0]
    assert len(e.sgdea.radicaciones) == 1 and e.ia.llamadas == 1 * PEDIDOS_IA


def test_error_del_caso_al_guardar_tras_radicar_no_queda_en_error_y_se_verifica(tmp_path, caplog):
    e = entorno(tmp_path)
    sid = registrar(e.kb, [TEXTO_ML_CONTROVERSIA])
    caidas = _caer_al_guardar_el_radicado(e, ValueError("fila inválida"))
    with caplog.at_level(logging.INFO):
        caso = e.p2.analizar(sid, 1)
    assert caso.estado == EstadoSolicitud.APLAZADA and caso.radicacion.desenlace == Desenlace.POR_VERIFICAR
    assert any(getattr(r, "numero_radicado", None) == caidas[0] for r in caplog.records)
    recibido = [ev for ev in e.auditoria.eventos(sid) if ev.accion == "radicado_recibido"]
    assert [ev.detalle["numero_radicado"] for ev in recibido] == caidas
    assert e.corrida().pendientes()["radicadas"] == 1
    final = e.kb.obtener_caso(sid)
    assert final.estado == EstadoSolicitud.RADICADA and final.radicacion.numero_radicado == caidas[0]
    assert len(e.sgdea.radicaciones) == 1


def test_reclamo_vencido_durante_el_envio_no_duplica_el_radicado(tmp_path):
    e = entorno(tmp_path)
    sid = registrar(e.kb, [TEXTO_ML_CONTROVERSIA])
    otra = e.otra_corrida()
    radicar = e.sgdea.radicar
    retomado = []

    def envio_lento(caso, solicitud):
        resultado = radicar(caso, solicitud)
        if not retomado:
            retomado.append(otra.casos.reclamar(sid, ahora() + timedelta(hours=1)))
        return resultado

    e.sgdea.radicar = envio_lento
    caso = e.p2.analizar(sid, 1)
    assert retomado[0] is not None and caso.reclamado_por == otra.casos.proceso
    final = otra.continuar(sid)
    assert final.estado == EstadoSolicitud.RADICADA and len(e.sgdea.radicaciones) == 1
    assert final.radicacion.numero_radicado == e.sgdea.radicaciones[0][1]


@pytest.mark.parametrize("aplicada", [True, False])
def test_marca_en_curso_sin_confirmar_se_relee_y_radica_sin_verificar(tmp_path, aplicada):
    """Timeout al guardar la marca previa al envío: escrita (o no) en la base, pero sin envío a SGDEA."""
    e = entorno(tmp_path)
    sid = registrar(e.kb, [TEXTO_ML_CONTROVERSIA])
    actualizar = e.kb.actualizar_caso
    caidas = []

    def marca_con_timeout(caso, version_esperada):
        r = caso.radicacion
        if not caidas and r is not None and r.motivo == "radicacion_en_curso":
            caidas.append(version_esperada)
            if aplicada:
                actualizar(caso, version_esperada)
            raise TimeoutError("respuesta de la base no recibida")
        return actualizar(caso, version_esperada)

    e.kb.actualizar_caso = marca_con_timeout
    caso = e.p2.analizar(sid, 1)
    assert caidas and caso.estado == EstadoSolicitud.RADICADA
    assert caso.radicacion.desenlace == Desenlace.RADICADO and caso.radicacion.intentos_verificacion == 0
    assert len(e.sgdea.radicaciones) == 1


class _SGDEAQueFallaTrasEnviar:
    """Registra el radicado y falla al leer la respuesta."""

    def __init__(self, sgdea) -> None:
        self.sgdea = sgdea

    def radicar(self, caso, solicitud) -> ResultadoRadicacion:
        resultado = self.sgdea.radicar(caso, solicitud)
        if caso.radicacion is None or caso.radicacion.desenlace != Desenlace.POR_VERIFICAR:
            raise RuntimeError("respuesta ilegible")
        return resultado


def test_excepcion_inesperada_al_radicar_queda_por_verificar_y_no_se_reenvia(tmp_path):
    e = entorno(tmp_path)
    e.p2._sgdea = _SGDEAQueFallaTrasEnviar(e.sgdea)
    sid = registrar(e.kb, [TEXTO_ML_CONTROVERSIA])
    caso = e.p2.analizar(sid, 1)
    assert caso.estado == EstadoSolicitud.APLAZADA and caso.radicacion.desenlace == Desenlace.POR_VERIFICAR
    assert e.corrida().pendientes()["radicadas"] == 1
    assert e.kb.obtener_caso(sid).radicacion.numero_radicado == e.sgdea.radicaciones[0][1]
    assert len(e.sgdea.radicaciones) == 1


def test_error_al_registrar_un_complemento_no_saca_de_radicada(tmp_path):
    e = entorno(tmp_path)
    sid = registrar(e.kb, [TEXTO_ML_CONTROVERSIA])
    assert e.p2.analizar(sid, 1).estado == EstadoSolicitud.RADICADA

    def falla(caso):
        raise ValueError("complemento ilegible")

    e.p2._continuar = falla
    caso = e.p2.analizar(sid, 2)
    assert caso.estado == EstadoSolicitud.RADICADA and caso.radicacion.numero_radicado
    assert "error_del_caso" in acciones(e, sid, "p2.analisis") and len(e.sgdea.radicaciones) == 1
