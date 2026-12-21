from __future__ import annotations

from radicacion.dominio.modelos import (
    MOTIVOS_DOCUMENTO,
    Caso,
    Desenlace,
    EstadoCampo,
    EstadoLecturaAnexo,
    ResultadoValidacion,
    Solicitud,
    TipoGestion,
)
from radicacion.reglas.catalogo import Catalogo
from radicacion.seguridad import nombre_con_extension_real

ADVERTENCIA_POSIBLE_DUPLICADO = "posible_duplicado"
_LECTURA_EN_ESPERA = frozenset({EstadoLecturaAnexo.PROTEGIDO, EstadoLecturaAnexo.DANADO, EstadoLecturaAnexo.ILEGIBLE,
                                EstadoLecturaAnexo.NO_SOPORTADO})


def clasificacion_final(caso: Caso) -> tuple[TipoGestion, str | None]:
    if caso.sugerencia is not None:
        return caso.sugerencia.tipo_gestion, caso.sugerencia.subtipo
    return TipoGestion.NO_DETERMINADO, None


def datos_finales(caso: Caso) -> dict[str, str]:
    if caso.validacion is None:
        return {}
    return {d.campo: d.valor for d in caso.validacion.datos_verificados if d.verificado}


def valores_sugeridos(caso: Caso) -> dict[str, str]:
    if caso.validacion is None:
        return {}
    return {c.campo: c.valor for c in caso.validacion.campos if c.valor is not None}


def armar_resumen(caso: Caso, solicitud: Solicitud | None, catalogo: Catalogo, referencia: str,
                  activos: frozenset[TipoGestion] = frozenset({TipoGestion.MEDICINA_LABORAL})) -> dict:
    """Lo que ve el radicador: referencia de la solicitud (debe quedar en el texto del radicado)."""
    tipo, subtipo = clasificacion_final(caso)
    validacion = caso.validacion or ResultadoValidacion(valido=False)
    motivos = list(caso.motivos_revision)
    r = caso.radicacion
    espera = bool(MOTIVOS_DOCUMENTO & set(motivos))
    return {
        "solicitud_id": caso.solicitud_id,
        "referencia": referencia,
        "estado": caso.estado.value,
        "duplicado_de": solicitud.duplicado_de if solicitud else None,
        "campos_senalados": [c.model_dump() for c in r.rechazos] if r else [],
        "advertencias": [ADVERTENCIA_POSIBLE_DUPLICADO] if r and r.desenlace == Desenlace.RADICACION_AMBIGUA else [],
        "canal": solicitud.canal.value if solicitud else None,
        "recibido_en": solicitud.recibido_en.isoformat() if solicitud else None,
        "asunto": solicitud.asunto if solicitud else None,
        "tipo_gestion": {"valor": tipo.value, "nombre": _nombre_tipo(catalogo, tipo)},
        "subtipo": {"valor": subtipo, "nombre": _nombre_subtipo(catalogo, tipo, subtipo)},
        "sugerencia_ia": caso.sugerencia is not None,
        "confianza_ia": caso.sugerencia.confianza if caso.sugerencia else None,
        "confianza_ajustada": validacion.confianza_ajustada,
        "motivos_revision": motivos,
        "campos": [_campo_resumen(c, catalogo) for c in validacion.campos],
        "datos_pendientes": list(validacion.datos_pendientes),
        "observaciones": list(validacion.observaciones),
        "anexos": [{"id": a.id, "nombre": nombre_con_extension_real(a.nombre, a.tipo_mime_real), "tipo": a.tipo_mime_real or a.tipo_mime_declarado,
                    "tamano_bytes": a.tamano_bytes, "bloqueado": a.bloqueado,
                    "lectura": a.lectura.value if a.lectura else None} for a in (solicitud.anexos if solicitud else [])],
        "documentos_en_espera": [a.id for a in (solicitud.anexos if solicitud and espera else [])
                                 if a.lectura in _LECTURA_EN_ESPERA and not a.bloqueado],
        "opciones": _opciones(catalogo, activos),
    }


def _campo_resumen(c: EstadoCampo, catalogo: Catalogo) -> dict:
    definicion = catalogo.campos.get(c.campo)
    ev = c.evidencia
    return {
        "campo": c.campo, "sgdea": definicion.sgdea if definicion else None,
        "grupo": definicion.grupo if definicion else None, "obligatorio": c.obligatorio,
        "valor": c.valor, "fuente": c.fuente, "metodo": c.metodo,
        "documento": ev.documento_nombre if ev else None, "pagina": ev.pagina if ev else None,
        "cita": ev.cita if ev else None,
        "validacion": c.validacion.model_dump() if c.validacion else None,
        "advertencias": list(c.advertencias), "confianza": c.confianza, "opciones": list(c.opciones),
        "documentos": list(c.documentos),
    }


def _opciones(catalogo: Catalogo, activos: frozenset[TipoGestion]) -> dict:
    tipos = {t: d for t, d in catalogo.tipos.items() if t in activos}
    if catalogo.no_corresponde is not None:
        tipos[TipoGestion.NO_CORRESPONDE] = catalogo.no_corresponde
    return {
        "tipos_gestion": [t.value for t in tipos],
        "subtipos": {t.value: list(d.subtipos) for t, d in tipos.items()},
        "campos": list(catalogo.campos),
    }


def _nombre_tipo(catalogo: Catalogo, tipo: TipoGestion) -> str:
    definicion = catalogo.tipo(tipo)
    return definicion.nombre if definicion else "No determinado"


def _nombre_subtipo(catalogo: Catalogo, tipo: TipoGestion, subtipo: str | None) -> str | None:
    definicion = catalogo.tipo(tipo)
    if not definicion or not subtipo or subtipo not in definicion.subtipos:
        return None
    return definicion.subtipos[subtipo].nombre
