"""Envío al formulario de validación de SGDEA: ruta en null (no configurado)."""
from __future__ import annotations

import json

import pytest
from sgdea_apoyo import CATALOGO, SGDEAFalso, almacen, caso, catalogo_con, cliente, codigos, partes, respuesta, solicitud

from radicacion.adaptadores.sgdea_cliente import ErrorSGDEA
from radicacion.adaptadores.sgdea_formulario import FormularioNoConfigurado, FormularioSGDEA
from radicacion.dominio.modelos import Anexo, EstadoSolicitud, Evidencia, MotivoRevision, TipoGestion
from radicacion.p2_analisis.radicador import armar_resumen
from radicacion.puertos import FormularioValidacion

RUTA = "/formulario-validacion/{solicitud_id}"
DESTINO = "/formulario-validacion/sol_sintetica0001"
REFERENCIA = "[RAD-IA:sol_sintetica0001]"


def _formulario(servidor: SGDEAFalso, tmp_path, ruta: str | None = RUTA):
    a = almacen(tmp_path)
    adaptador = FormularioSGDEA(cliente(servidor, catalogo_con(formulario_validacion=ruta)), a, CATALOGO,
                                codigos=codigos)
    return adaptador, a


def _caso(valores=None):
    k = caso(valores)
    k.estado = EstadoSolicitud.ENVIADA_FORMULARIO
    k.motivos_revision = [MotivoRevision.CONFIANZA_BAJO_UMBRAL.value]
    for c in k.validacion.campos:
        c.confianza = 0.9
        if c.campo == "documento_afectado":
            c.fuente, c.metodo = "documento", "ia"
            c.evidencia = Evidencia(fragmento_id="frg_1", documento_nombre="acta.pdf", pagina=2,
                                    cita="identificada con cédula 1.012.345.678")
    return k


def _enviar(adaptador, a, k):
    s = solicitud(a)
    adaptador.enviar(k, s, armar_resumen(k, s, CATALOGO, REFERENCIA))


def test_sin_ruta_el_formulario_no_esta_configurado(tmp_path):
    servidor = SGDEAFalso()
    adaptador, a = _formulario(servidor, tmp_path, ruta=None)
    assert isinstance(adaptador, FormularioValidacion) and adaptador.configurado is False
    with pytest.raises(FormularioNoConfigurado):
        _enviar(adaptador, a, _caso())
    assert servidor.llamadas == []


def test_envio_con_codigos_del_dto_evidencia_motivos_y_anexos(tmp_path):
    servidor = SGDEAFalso()
    servidor.en("PUT", DESTINO, respuesta(200, {"idPreRadicacion": "PR-1", "estado": "pendiente_validacion"}))
    adaptador, a = _formulario(servidor, tmp_path)
    assert adaptador.configurado
    _enviar(adaptador, a, _caso())
    [envio] = servidor.a("PUT", DESTINO)
    campos, archivos = partes(envio)
    cuerpo = json.loads(campos["caso"])
    assert (cuerpo["referencia"], cuerpo["solicitudId"], cuerpo["estado"]) == (
        REFERENCIA, "sol_sintetica0001", "enviada_formulario")
    assert cuerpo["tipoTramite"] == "Medicina laboral" and cuerpo["subtipo"]["tipoSolicitud"] == "4"
    assert cuerpo["motivos"] == ["confianza_bajo_umbral"] and cuerpo["advertencias"] == []
    por_campo = {c["campo"]: c for c in cuerpo["campos"]}
    genero = por_campo["genero_afectado"]
    assert (genero["campoDto"], genero["valor"], genero["texto"], genero["confianza"]) == ("generoId", "2", "MUJER", 0.9)
    assert (por_campo["municipio_afectado"]["valor"], por_campo["departamento_afectado"]["valor"]) == ("149", "6")
    assert por_campo["fecha_dictamen"]["valor"] == "15/03/2026" and por_campo["constancia_ejecutoria"]["valor"] == "true"
    assert por_campo["tipo_evento"]["valor"] == "2" and por_campo["pais_afectado"]["valor"] == "425"
    documento = por_campo["documento_afectado"]
    assert documento["evidencia"] == {"documento": "acta.pdf", "pagina": 2,
                                      "cita": "identificada con cédula 1.012.345.678"}
    assert (documento["fuente"], documento["metodo"]) == ("documento", "ia")
    assert por_campo["genero_afectado"]["evidencia"] is None
    assert [x["nombre"] for x in cuerpo["anexos"]] == ["acta.pdf"]
    assert {"id", "nombre", "tipo", "tamanoBytes", "lectura", "bloqueado"} <= set(cuerpo["anexos"][0])
    assert [n for n, _ in archivos] == ["solicitud.txt", "acta.pdf"]


def test_valor_sin_codigo_va_sin_valor_dto_y_con_advertencia(tmp_path):
    servidor = SGDEAFalso()
    servidor.en("PUT", DESTINO, respuesta(200))
    adaptador, a = _formulario(servidor, tmp_path)
    _enviar(adaptador, a, _caso({"tipo_documento_afectado": "PC"}))
    cuerpo = json.loads(partes(servidor.a("PUT", DESTINO)[0])[0]["caso"])
    tipo = next(c for c in cuerpo["campos"] if c["campo"] == "tipo_documento_afectado")
    assert tipo["valor"] is None and tipo["texto"] == "PEP-TUTOR" and "sin_codigo_sgdea" in tipo["advertencias"]


def test_tipo_remitente_va_con_el_codigo_del_tramite_del_caso(tmp_path):
    servidor = SGDEAFalso()
    servidor.en("PUT", DESTINO, respuesta(200))
    adaptador, a = _formulario(servidor, tmp_path)
    _enviar(adaptador, a, _caso({"tipo_remitente": "apoderado"}))
    cuerpo = json.loads(partes(servidor.a("PUT", DESTINO)[0])[0]["caso"])
    remitente = next(c for c in cuerpo["campos"] if c["campo"] == "tipo_remitente")
    assert remitente["valor"] == "2" and remitente["advertencias"] == []


def test_reenvio_de_la_misma_solicitud_reemplaza(tmp_path):
    servidor = SGDEAFalso()
    servidor.en("PUT", DESTINO, respuesta(200))
    adaptador, a = _formulario(servidor, tmp_path)
    _enviar(adaptador, a, _caso())
    _enviar(adaptador, a, _caso({"numero_siniestro": "501234999"}))
    envios = servidor.a("PUT", DESTINO)
    assert len(envios) == 2 and not servidor.a("POST", DESTINO)


@pytest.mark.parametrize("estado, falla", [(503, True), (400, True), (404, True), (409, False)])
def test_errores_del_formulario(tmp_path, estado, falla):
    servidor = SGDEAFalso()
    servidor.en("PUT", DESTINO, respuesta(estado, {"numeroRadicado": "ENT20260000000777"}))
    adaptador, a = _formulario(servidor, tmp_path)
    if falla:
        with pytest.raises(ErrorSGDEA):
            _enviar(adaptador, a, _caso())
    else:
        _enviar(adaptador, a, _caso())


def test_el_formulario_lleva_la_descripcion_completa_con_la_marca_al_inicio(tmp_path):
    servidor = SGDEAFalso()
    servidor.en("PUT", DESTINO, respuesta(200, {}))
    adaptador, a = _formulario(servidor, tmp_path)
    cuerpo_correo = ("Solicito copia del expediente, café y tildes ñ 🩺✅.\n" * 2500)[:100_000]
    k = _caso()
    s = solicitud(a, cuerpo=cuerpo_correo)
    adaptador.enviar(k, s, armar_resumen(k, s, CATALOGO, REFERENCIA))
    campos, archivos = partes(servidor.a("PUT", DESTINO)[0])
    descripcion = json.loads(campos["caso"])["descripcion"]
    assert descripcion.startswith(f"{REFERENCIA}\nRecibido: ")
    assert descripcion.encode("utf-8").endswith(cuerpo_correo.encode("utf-8"))
    assert dict(archivos)["solicitud.txt"].endswith(cuerpo_correo.encode("utf-8"))


def test_el_formulario_sube_y_lista_los_anexos_con_la_extension_real(tmp_path):
    servidor = SGDEAFalso()
    servidor.en("PUT", DESTINO, respuesta(200, {}))
    adaptador, a = _formulario(servidor, tmp_path)
    k = _caso()
    s = solicitud(a, anexos_extra=[Anexo(nombre="factura.pdf", tipo_mime_real="text/plain",
                                         ruta_almacen=a.guardar("s", "factura", b"texto"))])
    adaptador.enviar(k, s, armar_resumen(k, s, CATALOGO, REFERENCIA))
    campos, archivos = partes(servidor.a("PUT", DESTINO)[0])
    assert [n for n, _ in archivos] == ["solicitud.txt", "acta.pdf", "factura.txt"]
    assert [x["nombre"] for x in json.loads(campos["caso"])["anexos"]] == ["acta.pdf", "factura.txt"]


def test_lo_que_no_corresponde_va_sin_tipo_de_gestion_y_con_la_causa(tmp_path):
    servidor = SGDEAFalso()
    servidor.en("PUT", DESTINO, respuesta(200, {}))
    adaptador, a = _formulario(servidor, tmp_path)
    k = caso({"tipo_tramite": "no_corresponde", "tipo_solicitud": "reporte_desplazamiento"},
             tipo=TipoGestion.NO_CORRESPONDE, subtipo="reporte_desplazamiento")
    k.estado, k.motivos_revision = EstadoSolicitud.ENVIADA_FORMULARIO, [MotivoRevision.NO_CORRESPONDE_AL_AREA.value]
    _enviar(adaptador, a, k)
    cuerpo = json.loads(partes(servidor.a("PUT", DESTINO)[0])[0]["caso"])
    assert (cuerpo["tipoTramite"], cuerpo["tipoGestion"], cuerpo["subtipo"]) == (None, None, None)
    assert cuerpo["noCorresponde"] == {"valor": "reporte_desplazamiento",
                                       "nombre": "Reporte de desplazamiento de trabajadores"}
    assert cuerpo["motivos"] == ["no_corresponde_al_area"]
    assert "no_corresponde" not in json.dumps({c["campo"]: c for c in cuerpo["campos"]})
