"""Radicación en SGDEA: formulario de 27 campos, reglas del DTO, adjuntos, desenlaces y estado del caso."""
from __future__ import annotations

import json
import logging

import httpx
import pytest

from radicacion.adaptadores.protegidos import RadicacionProtegida
from radicacion.adaptadores.sgdea_radicacion import (
    ALERTA_CONFIGURACION,
    motivos_bloqueo_desde_auditoria,
)
from radicacion.campos.esquema import cargar_esquema
from radicacion.campos.sgdea import cargar_catalogo_sgdea, codificar, nombres_archivo
from radicacion.dominio.modelos import (
    Anexo,
    Desenlace,
    EstadoSolicitud,
    EventoAuditoria,
    ResultadoRadicacion,
    TipoGestion,
)
from radicacion.p2_analisis.radicacion import radicar
from radicacion.transversal.auditoria import AuditoriaJSONL
from radicacion.transversal.resiliencia import CortaCircuitos
from sgdea_apoyo import (
    ID_RADICADO,
    NUMERO,
    RUTA_RADICAR,
    SECRETO,
    SGDEAFalso,
    almacen,
    caso,
    catalogo_con,
    falla,
    partes,
    radicacion,
    respuesta,
    solicitud,
)

ESPERADO = {
    "tipoRemitente": "1", "tipoDocumentoRemitente": "1", "numeroDocumentoRemitente": "1012345678",
    "nombreRemitente": "Ana María Pérez Gómez", "paisRemitente": "425", "departamentoRemitente": "6",
    "municipioRemitente": "149", "direccionRemitente": "KR 7 32 16", "emailRemitente": "ana.perez@correo.test",
    "telefonoRemitente": "3005550101",
    "tipoDocumentoAfectado": "1", "numeroDocumentoAfectado": "1012345678", "nombreAfectado": "Ana María Pérez Gómez",
    "generoId": "2", "paisAfectado": "425", "departamentoAfectado": "6", "municipioAfectado": "149",
    "direccionAfectado": "KR 7 32 16", "emailAfectado": "ana.perez@correo.test", "telefonoAfectado": "6015550101",
    "tipoTramite": "Medicina laboral", "tipoSolicitud": "4", "tipoEvento": "2", "fechaDictamen": "15/03/2026",
    "radicadoRelacionado": "ENT20260000123456", "constancia": "true", "numeroSiniestro": "501234563",
    "canalRadicacion": "5", "usuarioCreador": "77", "medioRespuesta": "1", "autorizacionDatos": "false",
    "oficina": "13",
}


def _radicar(servidor, tmp_path, valores=None, anexos=None, **opciones):
    a = almacen(tmp_path)
    r = radicacion(servidor, a, **opciones)
    return r, r.radicar(caso(valores), solicitud(a, anexos))


def test_formulario_completo_con_los_27_campos_y_sus_codigos(tmp_path):
    servidor = SGDEAFalso()
    _, resultado = _radicar(servidor, tmp_path)
    assert resultado.desenlace == Desenlace.RADICADO and resultado.numero_radicado == NUMERO
    assert resultado.id_sgdea == ID_RADICADO and resultado.exitoso
    campos, archivos = partes(servidor.a("POST", RUTA_RADICAR)[0])
    assert {k: v for k, v in campos.items() if k != "descripcion"} == ESPERADO
    nombres_sgdea = {d.sgdea for d in cargar_esquema().campos.values() if d.sgdea}
    assert len(nombres_sgdea) == 27 and nombres_sgdea <= set(campos)
    assert campos["descripcion"].startswith("[RAD-IA:sol_sintetica0001]\nRecibido: ")
    assert [n for n, _ in archivos] == ["solicitud.txt", "acta.pdf"]
    assert b"Solicito controversia" in archivos[0][1]
    [trazabilidad] = servidor.a("POST", "/trazabilidad/crear")
    assert "[RAD-IA:sol_sintetica0001]" in json.loads(trazabilidad.content)["comentario"]
    assert resultado.adjuntos_pendientes == []


def test_telefonos_solo_digitos_y_codigos_numericos():
    esquema = cargar_esquema().campos
    formato = cargar_catalogo_sgdea().sistema.formato_fecha
    assert codificar(esquema["telefono_afectado"], "+57 (601) 555-0101", formato).valor == "6015550101"
    assert codificar(esquema["telefono_afectado"], "sin número", formato).motivo == "formato_invalido"
    assert codificar(esquema["fecha_dictamen"], "2026-03-15", formato).valor == "15/03/2026"
    assert codificar(esquema["constancia_ejecutoria"], "no", formato).valor == "false"
    assert codificar(esquema["genero_afectado"], "HOMBRE", formato).valor == "3"


@pytest.mark.parametrize("valor, ml, pqrd", [("afectado", "1", "3"), ("apoderado", "2", "1"), ("tercero", "3", "2"),
                                             ("familiar", "3", "2")])
def test_tipo_remitente_se_codifica_con_el_catalogo_del_tramite(valor, ml, pqrd):
    d = cargar_esquema().campos["tipo_remitente"]
    formato = cargar_catalogo_sgdea().sistema.formato_fecha
    assert codificar(d, valor, formato, tramite=TipoGestion.MEDICINA_LABORAL).valor == ml
    assert codificar(d, valor, formato, tramite=TipoGestion.PQRD).valor == pqrd
    assert codificar(d, valor, formato).motivo == "sin_codigo_sgdea"


@pytest.mark.parametrize("remitente, codigo", [("afectado", "1"), ("apoderado", "2"), ("tercero", "3"),
                                               ("familiar", "3")])
def test_radicacion_ml_envia_los_codigos_de_ml(tmp_path, remitente, codigo):
    servidor = SGDEAFalso()
    _, resultado = _radicar(servidor, tmp_path, {"tipo_remitente": remitente})
    campos, _ = partes(servidor.a("POST", RUTA_RADICAR)[0])
    assert resultado.desenlace == Desenlace.RADICADO and campos["tipoRemitente"] == codigo


def test_canal_mail_ai_por_tramite_en_el_catalogo():
    catalogo = cargar_catalogo_sgdea()
    assert (catalogo.canal(TipoGestion.MEDICINA_LABORAL), catalogo.canal(TipoGestion.PQRD)) == (5, 7)
    assert catalogo.canal(TipoGestion.TUTELA) is None


def test_tramite_con_radicacion_sin_canal_falla_al_cargar(tmp_path):
    import yaml

    from radicacion.campos.sgdea import RUTA_CATALOGO
    datos = yaml.safe_load(RUTA_CATALOGO.read_text(encoding="utf-8"))
    del datos["canal_radicacion"]["medicina_laboral"]
    ruta = tmp_path / "sgdea.yaml"
    ruta.write_text(yaml.safe_dump(datos, allow_unicode=True), encoding="utf-8")
    with pytest.raises(ValueError, match="canal_radicacion"):
        cargar_catalogo_sgdea(ruta)


@pytest.mark.parametrize("campo, valor", [("documento_afectado", "AB12345678901234"),
                                          ("documento_remitente", "1234567890123456"),
                                          ("telefono_afectado", "+1 305 555 0101"),
                                          ("telefono_remitente", "13055550101")])
def test_valor_mas_largo_que_el_campo_de_sgdea_no_se_envia(campo, valor):
    d = cargar_esquema().campos[campo]
    codificado = codificar(d, valor, cargar_catalogo_sgdea().sistema.formato_fecha)
    assert (codificado.valor, codificado.motivo) == (None, "excede_longitud_sgdea")


def test_documento_mas_largo_que_sgdea_no_se_radica_automaticamente(tmp_path):
    servidor = SGDEAFalso()
    _, resultado = _radicar(servidor, tmp_path, {"tipo_documento_afectado": "PA",
                                                 "documento_afectado": "AB12345678901234"})
    assert resultado.desenlace == Desenlace.RECHAZO_DATO and servidor.a("POST", RUTA_RADICAR) == []
    assert ("documento_afectado", "excede_longitud_sgdea") in {(c.campo, c.motivo) for c in resultado.rechazos}


def test_tipo_ninguno_se_envia_con_el_codigo_12():
    d = cargar_esquema().campos["tipo_documento_remitente"]
    assert codificar(d, "NG", "%d/%m/%Y", tramite=TipoGestion.MEDICINA_LABORAL).valor == "12"


def test_sin_fecha_de_dictamen_va_null_y_la_constancia_baja_a_false(tmp_path):
    servidor = SGDEAFalso()
    _, resultado = _radicar(servidor, tmp_path, {"fecha_dictamen": None, "numero_siniestro": None,
                                                  "radicado_referenciado": None})
    campos, _ = partes(servidor.a("POST", RUTA_RADICAR)[0])
    assert campos["fechaDictamen"] == "null" and campos["constancia"] == "false"
    assert campos["numeroSiniestro"] == "No aplica" and campos["radicadoRelacionado"] == ""
    assert {"valor_por_defecto:fecha_dictamen", "valor_por_defecto:numero_siniestro",
            "constancia_sin_fecha_dictamen"} <= set(resultado.observaciones)


def test_sin_telefono_de_quien_envia_se_radica_con_el_campo_vacio(tmp_path):
    """SGDEA deja vacío el teléfono de quien envía en el 15 % de sus radicados: no es obligatorio."""
    servidor = SGDEAFalso()
    _, resultado = _radicar(servidor, tmp_path, {"telefono_remitente": None})
    campos, _ = partes(servidor.a("POST", RUTA_RADICAR)[0])
    assert resultado.exitoso and campos["telefonoRemitente"] == ""
    assert "valor_por_defecto:telefono_remitente" in resultado.observaciones


def test_el_telefono_de_quien_envia_no_es_obligatorio_en_ningun_tramite():
    assert not cargar_esquema().campos["telefono_remitente"].obligatorio

@pytest.mark.parametrize("valores,campo", [
    ({"tipo_documento_afectado": "PC"}, "tipo_documento_afectado"),
    ({"departamento_afectado": "27", "municipio_afectado": "27493"}, "municipio_afectado"),
    ({"tipo_evento": "otro_evento"}, "tipo_evento"),
    ({"correo_afectado": None}, "correo_afectado"),
])
def test_nunca_envia_un_codigo_inventado(tmp_path, valores, campo):
    servidor = SGDEAFalso()
    _, resultado = _radicar(servidor, tmp_path, valores)
    assert resultado.desenlace == Desenlace.RECHAZO_DATO and not resultado.exitoso
    assert campo in {c.campo for c in resultado.rechazos}
    assert servidor.a("POST", RUTA_RADICAR) == []


@pytest.mark.parametrize("tipo", ["PC", "SC", "CN", "AS", "MS", "SI", "DE"])
def test_tipo_de_documento_sin_codigo_sgdea_va_al_formulario_con_motivo(tmp_path, tipo):
    servidor = SGDEAFalso()
    _, resultado = _radicar(servidor, tmp_path, {"tipo_documento_remitente": tipo})
    assert resultado.desenlace == Desenlace.RECHAZO_DATO and servidor.a("POST", RUTA_RADICAR) == []
    assert [(c.campo, c.motivo) for c in resultado.rechazos] == [("tipo_documento_remitente", "sin_codigo_sgdea")]


def test_tipo_de_gestion_sin_tramite_sgdea_no_se_envia(tmp_path):
    servidor = SGDEAFalso()
    a = almacen(tmp_path)
    resultado = radicacion(servidor, a).radicar(caso(tipo=TipoGestion.PQRD, subtipo="peticion"), solicitud(a))
    assert resultado.desenlace == Desenlace.RECHAZO_DATO
    assert resultado.rechazos[0].motivo == "tramite_sin_radicacion_sgdea" and servidor.llamadas == []


def test_nombres_de_archivo_deduplicados_y_truncados(tmp_path):
    largo = "historia clinica " * 8 + ".pdf"
    servidor = SGDEAFalso()
    _radicar(servidor, tmp_path, anexos=[("acta.pdf", b"1"), ("ACTA.pdf", b"2"), (largo, b"3"), ("solicitud.txt", b"4")])
    _, archivos = partes(servidor.a("POST", RUTA_RADICAR)[0])
    nombres = [n for n, _ in archivos]
    assert nombres[:3] == ["solicitud.txt", "acta.pdf", "ACTA_2.pdf"]
    assert len(nombres[3]) == 90 and nombres[3].endswith(".pdf") and nombres[4] == "solicitud_2.txt"
    assert nombres_archivo(["x" * 95 + ".pdf", "x" * 95 + ".pdf"], 90)[1].endswith("_2.pdf")


def _con_cabecera(nombre: str | None):
    cat = catalogo_con()
    return cat.model_copy(update={"sistema": cat.sistema.model_copy(update={"cabecera_idempotencia": nombre})})


def test_llave_de_idempotencia_opcional_en_la_radicacion(tmp_path):
    servidor = SGDEAFalso()
    _radicar(servidor, tmp_path, catalogo=_con_cabecera(None))
    assert "idempotency-key" not in servidor.a("POST", RUTA_RADICAR)[0].headers
    servidor = SGDEAFalso()
    servidor.en("POST", RUTA_RADICAR, respuesta(422, {"campo": "fechaDictamen", "mensaje": "formato"}),
                servidor._radicar)
    _, resultado = _radicar(servidor, tmp_path / "b", catalogo=_con_cabecera("Idempotency-Key"))
    assert resultado.desenlace == Desenlace.RADICADO
    primero, correccion = servidor.a("POST", RUTA_RADICAR)
    assert primero.headers["idempotency-key"] == "sol_sintetica0001"
    assert correccion.headers["idempotency-key"] == "sol_sintetica0001-2"
    assert servidor.a("POST", "/trazabilidad/crear")[0].headers.get("idempotency-key") is None


CUERPO_EXTENSO = ("Señores Positiva: solicito la calificación de pérdida de capacidad laboral. Ñandú, café y "
                  "acción de tutela 🩺📄✅.\n" * 1000)[:99_997] + "  \n"


def test_descripcion_lleva_el_cuerpo_integro_sin_recortes(tmp_path):
    servidor = SGDEAFalso()
    a = almacen(tmp_path)
    s = solicitud(a, cuerpo=CUERPO_EXTENSO)
    assert radicacion(servidor, a).radicar(caso(), s).desenlace == Desenlace.RADICADO
    descripcion = partes(servidor.a("POST", RUTA_RADICAR)[0])[0]["descripcion"]
    assert len(CUERPO_EXTENSO) == 100_000
    assert descripcion.startswith("[RAD-IA:sol_sintetica0001]\nRecibido: ")
    esperado = f"Asunto: {s.asunto}\n{CUERPO_EXTENSO}".encode("utf-8")
    assert descripcion.encode("utf-8").endswith(esperado)


def test_ningun_limite_de_largo_recorta_la_descripcion(tmp_path):
    servidor = SGDEAFalso()
    a = almacen(tmp_path)
    bloqueados = [Anexo(nombre=f"anexo_en_cuarentena_numero_{i:03d}_" + "x" * 60 + ".docm", bloqueado=True)
                  for i in range(300)]
    radicacion(servidor, a).radicar(caso(), solicitud(a, cuerpo=CUERPO_EXTENSO, anexos_extra=bloqueados))
    descripcion = partes(servidor.a("POST", RUTA_RADICAR)[0])[0]["descripcion"]
    assert descripcion.count(".docm (bloqueado_por_seguridad)") == 300 and descripcion.endswith(CUERPO_EXTENSO)


def test_trazabilidad_con_textos_fijos_y_la_marca_en_el_comentario(tmp_path):
    servidor = SGDEAFalso()
    a = almacen(tmp_path)
    bloqueados = [Anexo(nombre=f"anexo_{i}.docm", bloqueado=True) for i in range(5)]
    radicacion(servidor, a).radicar(caso(), solicitud(a, cuerpo=CUERPO_EXTENSO, anexos_extra=bloqueados))
    cuerpo = json.loads(servidor.a("POST", "/trazabilidad/crear")[0].content)
    assert cuerpo["descripcion"] == cuerpo["accion"] == f"Radicación automática radicó el caso {NUMERO}"
    assert cuerpo["comentario"] == "Radicación automática [RAD-IA:sol_sintetica0001]"


@pytest.mark.parametrize("fallo,motivo", [(respuesta(500, {"message": "Error interno del servidor"}), "http_500"),
                                          (falla(httpx.ReadTimeout), "sin_respuesta_tras_envio")])
def test_5xx_o_timeout_tras_enviar_no_reintenta_y_queda_por_verificar(tmp_path, fallo, motivo):
    servidor = SGDEAFalso()
    servidor.en("POST", RUTA_RADICAR, fallo, respuesta(200, {"idRadicado": "ENT_NO_DEBE"}))
    _, resultado = _radicar(servidor, tmp_path)
    assert resultado.desenlace == Desenlace.POR_VERIFICAR and resultado.motivo == motivo
    assert not resultado.exitoso and resultado.numero_radicado is None
    assert len(servidor.a("POST", RUTA_RADICAR)) == 1


def test_respuesta_ilegible_tras_enviar_queda_por_verificar(tmp_path):
    servidor = SGDEAFalso()
    servidor.en("POST", RUTA_RADICAR, lambda _: httpx.Response(
        200, content=b"no-es-gzip", headers={"content-encoding": "gzip", "content-type": "application/json"}))
    a = almacen(tmp_path)
    final = radicar(caso(), solicitud(a), radicacion(servidor, a))
    assert final.radicacion.desenlace == Desenlace.POR_VERIFICAR and final.estado == EstadoSolicitud.APLAZADA
    assert final.radicacion.motivo == "sin_respuesta_tras_envio" and len(servidor.a("POST", RUTA_RADICAR)) == 1


def test_falla_al_preparar_el_envio_aplaza_sin_enviar(tmp_path):
    servidor = SGDEAFalso()
    a = almacen(tmp_path)
    s = solicitud(a)
    a.leer = lambda ruta: (_ for _ in ()).throw(OSError("almacén no disponible"))
    final = radicar(caso(), s, radicacion(servidor, a))
    assert final.radicacion.desenlace == Desenlace.APLAZADO and final.estado == EstadoSolicitud.APLAZADA
    assert final.radicacion.motivo == "preparacion:OSError" and servidor.a("POST", RUTA_RADICAR) == []


def test_circuito_abierto_no_cambia_una_verificacion_pendiente(tmp_path):
    a = almacen(tmp_path)
    circuito = CortaCircuitos(1, 60, nombre="sgdea")
    circuito.abrir()
    c = caso()
    c.radicacion = ResultadoRadicacion(exitoso=False, desenlace=Desenlace.POR_VERIFICAR, motivo="http_500")
    c.estado = EstadoSolicitud.APLAZADA
    assert radicar(c, solicitud(a), RadicacionProtegida(radicacion(SGDEAFalso(), a), circuito)) is c


def test_respuesta_exitosa_sin_numero_no_se_da_por_radicada(tmp_path):
    servidor = SGDEAFalso()
    servidor.en("POST", RUTA_RADICAR, respuesta(200, {"mensaje": "ok"}))
    _, resultado = _radicar(servidor, tmp_path)
    assert resultado.desenlace == Desenlace.POR_VERIFICAR and resultado.motivo == "respuesta_sin_numero"


def test_conexion_antes_de_enviar_aplaza(tmp_path):
    servidor = SGDEAFalso()
    servidor.en("POST", RUTA_RADICAR, falla(httpx.ConnectError))
    _, resultado = _radicar(servidor, tmp_path)
    assert resultado.desenlace == Desenlace.APLAZADO and resultado.motivo == "sin_conexion:radicar"


def test_401_renueva_token_y_radica(tmp_path):
    servidor = SGDEAFalso()
    radicar_ok = servidor.colas[("POST", RUTA_RADICAR)][0]
    servidor.en("POST", RUTA_RADICAR, respuesta(401), radicar_ok)
    _, resultado = _radicar(servidor, tmp_path)
    assert resultado.desenlace == Desenlace.RADICADO and servidor.tokens == 2


def test_403_es_error_de_configuracion_abre_el_circuito_y_alerta(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    servidor = SGDEAFalso()
    servidor.en("POST", RUTA_RADICAR, respuesta(403))
    a = almacen(tmp_path)
    circuito = CortaCircuitos(5, 60, nombre="sgdea")
    protegida = RadicacionProtegida(radicacion(servidor, a), circuito)
    final = radicar(caso(), solicitud(a), protegida)
    assert final.radicacion.desenlace == Desenlace.ERROR_CONFIGURACION and final.estado == EstadoSolicitud.APLAZADA
    assert circuito.estado == CortaCircuitos.ABIERTO
    assert "sgdea.error_configuracion" in caplog.text
    otra = radicar(caso(), solicitud(a), protegida)
    assert otra.radicacion.motivo == "circuito_abierto" and otra.estado == EstadoSolicitud.APLAZADA
    assert len(servidor.a("POST", RUTA_RADICAR)) == 1


def test_400_de_formato_se_corrige_y_reenvia_una_vez(tmp_path):
    servidor = SGDEAFalso()
    radicar_ok = servidor.colas[("POST", RUTA_RADICAR)][0]
    error = {"codigo": "ML-VALIDATION-0001", "campo": "fechaDictamen", "mensaje": "formato de fecha"}
    servidor.en("POST", RUTA_RADICAR, respuesta(400, error), radicar_ok)
    _, resultado = _radicar(servidor, tmp_path)
    assert resultado.desenlace == Desenlace.RADICADO
    envios = servidor.a("POST", RUTA_RADICAR)
    assert [partes(r)[0]["fechaDictamen"] for r in envios] == ["15/03/2026", "2026-03-15"]
    assert "correccion_formato:fechaDictamen" in resultado.observaciones


@pytest.mark.parametrize("mensaje", ["caracter no permitido", "el campo excede 100 caracteres",
                                     "encoding UTF-8 inválido", "no se admiten tildes"])
def test_400_por_caracteres_nunca_quita_tildes(tmp_path, mensaje):
    servidor = SGDEAFalso()
    servidor.en("POST", RUTA_RADICAR, respuesta(400, {"campo": "nombreAfectado", "mensaje": mensaje}))
    a = almacen(tmp_path)
    final = radicar(caso(), solicitud(a), radicacion(servidor, a))
    enviados = [partes(r)[0]["nombreAfectado"] for r in servidor.a("POST", RUTA_RADICAR)]
    assert enviados == ["Ana María Pérez Gómez"]
    assert final.radicacion.desenlace == Desenlace.RECHAZO_DATO
    assert final.estado == EstadoSolicitud.ENVIADA_FORMULARIO
    assert [c.campo for c in final.radicacion.rechazos] == ["nombre_afectado"]


def test_400_de_dato_de_negocio_devuelve_el_campo(tmp_path):
    servidor = SGDEAFalso()
    servidor.en("POST", RUTA_RADICAR, respuesta(400, {"codigo": "ML-VALIDATION-0002",
                                                      "campo": "numeroDocumentoAfectado"}))
    a = almacen(tmp_path)
    final = radicar(caso(), solicitud(a), radicacion(servidor, a))
    r = final.radicacion
    assert r.desenlace == Desenlace.RECHAZO_DATO and final.estado == EstadoSolicitud.ENVIADA_FORMULARIO
    assert [(c.campo, c.motivo) for c in r.rechazos] == [("documento_afectado", "ML-VALIDATION-0002")]
    assert len(servidor.a("POST", RUTA_RADICAR)) == 1
    assert radicar(final, solicitud(a), radicacion(servidor, a)) is final


def test_400_que_persiste_tras_la_correccion_es_rechazo(tmp_path):
    servidor = SGDEAFalso()
    servidor.en("POST", RUTA_RADICAR, respuesta(400, {"campo": "fechaDictamen"}))
    _, resultado = _radicar(servidor, tmp_path)
    assert resultado.desenlace == Desenlace.RECHAZO_DATO and len(servidor.a("POST", RUTA_RADICAR)) == 2
    assert resultado.rechazos[0].campo == "fecha_dictamen"


def test_409_asocia_el_radicado_existente(tmp_path):
    servidor = SGDEAFalso()
    servidor.documentos[ID_RADICADO] = [f"{NUMERO}.pdf", "solicitud.txt", "acta.pdf"]
    servidor.en("POST", RUTA_RADICAR, respuesta(409, {"mensaje": "ya existe"}))
    servidor.en("GET", "/radicados/referencia/sol_sintetica0001",
                respuesta(200, [{"id": int(ID_RADICADO), "idRadicado": NUMERO}]))
    cat = catalogo_con(consultar_por_referencia="/radicados/referencia/{referencia}")
    _, resultado = _radicar(servidor, tmp_path, catalogo=cat)
    assert resultado.desenlace == Desenlace.DUPLICADO_ASOCIADO and resultado.numero_radicado == NUMERO
    assert resultado.exitoso and servidor.a("POST", f"/radicados/{ID_RADICADO}/adjuntos") == []


def test_409_sin_consulta_por_referencia_queda_por_verificar(tmp_path):
    servidor = SGDEAFalso()
    servidor.en("POST", RUTA_RADICAR, respuesta(400, texto="Node already exists"))
    _, resultado = _radicar(servidor, tmp_path)
    assert resultado.desenlace == Desenlace.POR_VERIFICAR and resultado.motivo == "http_400"


def _por_verificar() -> ResultadoRadicacion:
    return ResultadoRadicacion(exitoso=False, desenlace=Desenlace.POR_VERIFICAR, motivo="http_500")


def test_verificacion_encuentra_el_radicado_sin_reenviar(tmp_path):
    servidor = SGDEAFalso()
    servidor.documentos[ID_RADICADO] = [f"{NUMERO}.pdf", "solicitud.txt", "acta.pdf"]
    servidor.en("GET", "/radicados/referencia/sol_sintetica0001", respuesta(404),
                respuesta(200, {"id": int(ID_RADICADO), "idRadicado": NUMERO}))
    cat = catalogo_con(consultar_por_referencia="/radicados/referencia/{referencia}")
    a = almacen(tmp_path)
    c = caso()
    c.radicacion = _por_verificar()
    primera = radicar(c, solicitud(a), radicacion(servidor, a, cat))
    assert primera.radicacion.desenlace == Desenlace.POR_VERIFICAR and primera.estado == EstadoSolicitud.APLAZADA
    assert primera.radicacion.intentos_verificacion == 1
    segunda = radicar(primera, solicitud(a), radicacion(servidor, a, cat))
    assert segunda.estado == EstadoSolicitud.RADICADA and segunda.radicacion.numero_radicado == NUMERO
    assert "verificado_tras_respuesta_ambigua" in segunda.radicacion.observaciones
    assert servidor.a("POST", RUTA_RADICAR) == []


def test_sigue_ambigua_tras_el_maximo_pasa_al_radicador(tmp_path):
    servidor = SGDEAFalso()
    servidor.en("GET", "/radicados/referencia/sol_sintetica0001", respuesta(404))
    cat = catalogo_con(consultar_por_referencia="/radicados/referencia/{referencia}")
    a = almacen(tmp_path)
    actual = caso()
    actual.radicacion = _por_verificar()
    for _ in range(2):
        actual = radicar(actual, solicitud(a), radicacion(servidor, a, cat, max_verificaciones=2))
    assert actual.radicacion.desenlace == Desenlace.RADICACION_AMBIGUA
    assert actual.estado == EstadoSolicitud.ENVIADA_FORMULARIO and servidor.a("POST", RUTA_RADICAR) == []
    assert radicar(actual, solicitud(a), radicacion(servidor, a, cat)) is actual


def test_error_de_configuracion_al_verificar_cuenta_el_intento_y_alerta(tmp_path, caplog):
    servidor = SGDEAFalso()
    servidor.en("GET", "/radicados/referencia/sol_sintetica0001", respuesta(403))
    cat = catalogo_con(consultar_por_referencia="/radicados/referencia/{referencia}")
    a = almacen(tmp_path)
    actual = caso()
    actual.radicacion = _por_verificar()
    with caplog.at_level(logging.ERROR):
        actual = radicar(actual, solicitud(a), radicacion(servidor, a, cat, max_verificaciones=2))
    assert actual.radicacion.desenlace == Desenlace.POR_VERIFICAR and actual.radicacion.intentos_verificacion == 1
    assert any(getattr(r, "alerta", None) == ALERTA_CONFIGURACION for r in caplog.records)
    actual = radicar(actual, solicitud(a), radicacion(servidor, a, cat, max_verificaciones=2))
    assert actual.radicacion.desenlace == Desenlace.RADICACION_AMBIGUA
    assert actual.estado == EstadoSolicitud.ENVIADA_FORMULARIO and servidor.a("POST", RUTA_RADICAR) == []


@pytest.mark.parametrize("fabrica", [lambda: respuesta(503), lambda: falla(httpx.ConnectError),
                                     lambda: falla(httpx.ReadTimeout)], ids=["503", "sin_conexion", "timeout"])
def test_sgdea_caido_al_verificar_no_cuenta_el_intento(tmp_path, fabrica):
    servidor = SGDEAFalso()
    servidor.en("GET", "/radicados/referencia/sol_sintetica0001", fabrica())
    cat = catalogo_con(consultar_por_referencia="/radicados/referencia/{referencia}")
    a = almacen(tmp_path)
    actual = caso()
    actual.radicacion = _por_verificar()
    for _ in range(3):
        actual = radicar(actual, solicitud(a), radicacion(servidor, a, cat, max_verificaciones=2))
    assert actual.radicacion.desenlace == Desenlace.POR_VERIFICAR and actual.radicacion.intentos_verificacion == 0
    assert servidor.a("POST", RUTA_RADICAR) == []


def test_sin_consulta_por_referencia_la_ambiguedad_va_al_radicador(tmp_path):
    a = almacen(tmp_path)
    c = caso()
    c.radicacion = _por_verificar()
    final = radicar(c, solicitud(a), radicacion(SGDEAFalso(), a))
    assert final.radicacion.desenlace == Desenlace.RADICACION_AMBIGUA
    assert "verificacion_no_disponible" in final.radicacion.observaciones


def test_adjuntos_faltantes_se_vuelven_a_subir(tmp_path):
    servidor = SGDEAFalso()
    servidor.guardar_adjuntos = False
    _, resultado = _radicar(servidor, tmp_path)
    subida = servidor.a("POST", f"/radicados/{ID_RADICADO}/adjuntos")
    assert len(subida) == 1 and [n for n, _ in partes(subida[0])[1]] == ["solicitud.txt", "acta.pdf"]
    assert resultado.adjuntos_pendientes == [] and resultado.intentos_adjuntos == 1


def test_falla_de_adjuntos_reintenta_solo_los_adjuntos_hasta_el_maximo(tmp_path):
    servidor = SGDEAFalso()
    servidor.guardar_adjuntos = False
    servidor.en("POST", f"/radicados/{ID_RADICADO}/adjuntos", respuesta(500))
    a = almacen(tmp_path)
    s = solicitud(a)
    actual = radicar(caso(), s, radicacion(servidor, a, max_intentos_adjuntos=2))
    assert actual.estado == EstadoSolicitud.RADICADA and len(actual.radicacion.adjuntos_pendientes) == 2
    actual = radicar(actual, s, radicacion(servidor, a, max_intentos_adjuntos=2))
    assert actual.radicacion.intentos_adjuntos == 2 and len(actual.radicacion.adjuntos_pendientes) == 2
    actual = radicar(actual, s, radicacion(servidor, a, max_intentos_adjuntos=2))
    assert actual.radicacion.adjuntos_pendientes == [] and actual.radicacion.motivo == "adjuntos_incompletos"
    assert len(servidor.a("POST", RUTA_RADICAR)) == 1
    assert len(servidor.a("POST", f"/radicados/{ID_RADICADO}/adjuntos")) == 2
    assert radicar(actual, s, radicacion(servidor, a)) is actual


def test_falla_de_adjuntos_recupera_en_la_siguiente_corrida(tmp_path):
    servidor = SGDEAFalso()
    servidor.guardar_adjuntos = False
    adjuntar_ok = servidor.colas[("POST", f"/radicados/{ID_RADICADO}/adjuntos")][0]
    servidor.en("POST", f"/radicados/{ID_RADICADO}/adjuntos", falla(httpx.ReadTimeout), adjuntar_ok)
    a = almacen(tmp_path)
    s = solicitud(a)
    actual = radicar(caso(), s, radicacion(servidor, a))
    assert actual.radicacion.adjuntos_pendientes == ["soporte", s.anexos[0].id]
    actual = radicar(actual, s, radicacion(servidor, a))
    assert actual.radicacion.adjuntos_pendientes == [] and actual.radicacion.motivo is None
    assert len(servidor.a("POST", RUTA_RADICAR)) == 1
    subidos = partes(servidor.a("POST", f"/radicados/{ID_RADICADO}/adjuntos")[1])[1]
    assert [n for n, _ in subidos] == ["solicitud.txt", "acta.pdf"]


def test_anexos_en_cuarentena_no_se_suben_y_quedan_como_constancia(tmp_path):
    servidor = SGDEAFalso()
    a = almacen(tmp_path)
    s = solicitud(a, anexos_extra=[
        Anexo(id="anx_peligroso", nombre="macro.docm", bloqueado=True, ruta_almacen=a.guardar("s", "macro", b"x")),
        Anexo(id="anx_en_sgdea", nombre="formulario.pdf", id_sgdea="doc-777")])
    auditoria = AuditoriaJSONL(tmp_path / "auditoria.jsonl")
    auditoria.registrar(EventoAuditoria(solicitud_id=s.id, etapa="p1.seguridad", accion="aprobada", detalle={
        "hallazgos": [{"codigo": "macros_vba", "severidad": "bloqueante", "anexo_id": "anx_peligroso"}]}))
    resultado = radicacion(servidor, a, motivos_bloqueo=motivos_bloqueo_desde_auditoria(auditoria)).radicar(caso(), s)
    campos, archivos = partes(servidor.a("POST", RUTA_RADICAR)[0])
    assert [n for n, _ in archivos] == ["solicitud.txt", "acta.pdf"]
    assert "macro.docm (macros_vba)" in campos["descripcion"] and "doc-777" in campos["descripcion"]
    traza = json.loads(servidor.a("POST", "/trazabilidad/crear")[0].content)
    assert "macro.docm" not in traza["descripcion"]
    assert "anexos_en_cuarentena:1" in resultado.observaciones


def test_logs_sin_datos_personales_ni_tokens(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    servidor = SGDEAFalso()
    servidor.en("POST", RUTA_RADICAR, respuesta(400, {"campo": "numeroDocumentoAfectado",
                                                      "detalle": "1012345678 Ana María"}))
    _radicar(servidor, tmp_path)
    _radicar(SGDEAFalso(), tmp_path)
    for sensible in ("1012345678", "Ana María", "Pérez", "ana.perez@correo.test", "3005550101", "tok-1-sintetico",
                     SECRETO, "Solicito controversia"):
        assert sensible not in caplog.text


def test_resultados_anteriores_sin_desenlace_se_interpretan():
    assert ResultadoRadicacion(exitoso=True, numero_radicado="ENT1").desenlace == Desenlace.RADICADO
    assert ResultadoRadicacion(exitoso=False, error="x").desenlace == Desenlace.APLAZADO


class _SGDEASecuencia:
    def __init__(self, *resultados: ResultadoRadicacion) -> None:
        self.resultados = list(resultados)
        self.llamadas = 0

    def radicar(self, caso, solicitud) -> ResultadoRadicacion:
        self.llamadas += 1
        return self.resultados.pop(0)


def test_rechazo_de_dato_va_al_formulario_y_no_se_reintenta_por_api(tmp_path):
    from p2_apoyo import TEXTO_TUTELA, entorno, registrar

    from radicacion.dominio.modelos import CampoRechazado, EstadoConciliacion, OrigenDecision
    e = entorno(tmp_path)
    sgdea = _SGDEASecuencia(
        ResultadoRadicacion(exitoso=False, desenlace=Desenlace.RECHAZO_DATO, motivo="rechazo_dato",
                            rechazos=[CampoRechazado(campo="radicado_judicial", motivo="ML-VALIDATION-0002")]))
    e.p2._sgdea = sgdea
    sid = registrar(e.kb, [TEXTO_TUTELA])
    caso_p2 = e.p2.analizar(sid)
    assert caso_p2.estado == EstadoSolicitud.ENVIADA_FORMULARIO
    resumen = e.formulario.resumen(sid)["resumen"]
    assert resumen["motivos_revision"] == ["rechazo_dato_sgdea"]
    assert resumen["campos_senalados"] == [{"campo": "radicado_judicial", "motivo": "ML-VALIDATION-0002"}]
    assert caso_p2.conciliacion.estado == EstadoConciliacion.PENDIENTE
    assert caso_p2.conciliacion.origen == OrigenDecision.RADICADOR
    e.p2.analizar(sid)
    e.p2.continuar(sid)
    assert sgdea.llamadas == 1 and e.corrida().pendientes()["aplazadas"] == 0
    eventos = [ev for ev in e.auditoria.eventos(sid) if ev.etapa == "p2.radicacion"]
    assert [ev.detalle["desenlace"] for ev in eventos] == ["rechazo_dato"]


def test_anexo_con_extension_corregida_se_sube_con_la_extension_real(tmp_path):
    servidor = SGDEAFalso()
    a = almacen(tmp_path)
    corregidos = [Anexo(nombre=n, tipo_mime_real=m, ruta_almacen=a.guardar("s", n, b"contenido"))
                  for n, m in (("factura.pdf", "text/plain"), ("soportes.docx", "application/zip"),
                               ("carta.doc", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"))]
    radicacion(servidor, a).radicar(caso(), solicitud(a, anexos_extra=corregidos))
    _, archivos = partes(servidor.a("POST", RUTA_RADICAR)[0])
    assert [n for n, _ in archivos] == ["solicitud.txt", "acta.pdf", "factura.txt", "soportes.zip", "carta.docx"]


def test_documento_sin_numero_con_tipo_ninguno_se_envia_vacio(tmp_path):
    servidor = SGDEAFalso()
    _, resultado = _radicar(servidor, tmp_path, {"tipo_documento_remitente": "NG", "documento_remitente": None})
    assert resultado.desenlace == Desenlace.RADICADO
    campos, _ = partes(servidor.a("POST", RUTA_RADICAR)[0])
    assert campos["numeroDocumentoRemitente"] == "" and campos["tipoDocumentoRemitente"] == "12"


def test_el_canal_sale_del_catalogo_del_tramite(tmp_path):
    servidor = SGDEAFalso()
    _radicar(servidor, tmp_path)
    campos, _ = partes(servidor.a("POST", RUTA_RADICAR)[0])
    assert campos["canalRadicacion"] == str(cargar_catalogo_sgdea().canal(TipoGestion.MEDICINA_LABORAL)) == "5"
