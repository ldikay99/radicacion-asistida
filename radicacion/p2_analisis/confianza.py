from __future__ import annotations

from radicacion.dominio.modelos import (
    EstadoLecturaAnexo,
    MotivoRevision,
    ResultadoValidacion,
    Solicitud,
    SugerenciaIA,
    TipoGestion,
)
from radicacion.p2_analisis.validacion import (
    OBS_AFECTADO_SIN_DOCUMENTO,
    OBS_CITA_RECHAZADA,
    OBS_CITA_SOSPECHOSA,
    OBS_FUENTE_NO_DISPONIBLE,
    OBS_REQUERIDO_PENDIENTE,
)
from radicacion.parametros import Parametros

_DOCUMENTO_POR_LECTURA = (
    (EstadoLecturaAnexo.PROTEGIDO, MotivoRevision.DOCUMENTO_PROTEGIDO),
    (EstadoLecturaAnexo.DANADO, MotivoRevision.DOCUMENTO_DANADO),
    (EstadoLecturaAnexo.ILEGIBLE, MotivoRevision.DOCUMENTO_ILEGIBLE),
    (EstadoLecturaAnexo.NO_SOPORTADO, MotivoRevision.DOCUMENTO_ILEGIBLE),
)
_LEGIBLES = frozenset({EstadoLecturaAnexo.LEIDO, EstadoLecturaAnexo.INCOMPLETO})
SIN_ESPERA = frozenset({MotivoRevision.HALLAZGO_SEGURIDAD.value, MotivoRevision.DUPLICADO.value,
                        MotivoRevision.NO_CORRESPONDE_AL_AREA.value})
SUBTIPO_SIN_USO = "otro"
SUBTIPO_RESPUESTA_AUTOMATICA = "respuesta_automatica"
SUBTIPO_DESPLAZAMIENTO = "reporte_desplazamiento"
SOLO_MEDICINA_LABORAL = frozenset({TipoGestion.MEDICINA_LABORAL})
_OBLIGAN_REVISION = (
    ("fuente:identidad_no_confirmada", MotivoRevision.IDENTIDAD_NO_CONFIRMADA),
    ("identidad_en_conflicto", MotivoRevision.IDENTIDAD_EN_CONFLICTO),
    ("discrepancia_documento", MotivoRevision.DISCREPANCIA_DOCUMENTO),
    ("discrepancia_nit", MotivoRevision.DISCREPANCIA_NIT),
    ("lectura_sin_confirmar", MotivoRevision.LECTURA_SIN_CONFIRMAR),
    (OBS_CITA_RECHAZADA, MotivoRevision.CITA_RECHAZADA),
    (OBS_AFECTADO_SIN_DOCUMENTO, MotivoRevision.AFECTADO_SIN_DOCUMENTO),
    ("verificacion:nombre_no_coincide", MotivoRevision.REGISTRO_NOMBRE_NO_COINCIDE),
    ("verificacion:no_registrada", MotivoRevision.REGISTRO_NO_REGISTRADO),
    ("verificacion:cancelada_por_muerte", MotivoRevision.REGISTRO_CANCELADA_POR_MUERTE),
)


def motivos_radicador(validacion: ResultadoValidacion, sugerencia: SugerenciaIA | None, parametros: Parametros,
                      hallazgos_seguridad: bool = False, *, duplicado: bool = False,
                      ia_no_disponible: bool = False,
                      activos: frozenset[TipoGestion] = SOLO_MEDICINA_LABORAL) -> list[str]:
    motivos: list[MotivoRevision] = []
    if no_corresponde_al_area(sugerencia, activos):
        motivos.append(MotivoRevision.NO_CORRESPONDE_AL_AREA)
    elif subtipo_sin_uso(sugerencia):
        motivos.append(MotivoRevision.SUBTIPO_SIN_USO)
    if not parametros.asignacion_automatica_activa:
        motivos.append(MotivoRevision.ASIGNACION_AUTOMATICA_DESACTIVADA)
    if hallazgos_seguridad:
        motivos.append(MotivoRevision.HALLAZGO_SEGURIDAD)
    if duplicado:
        motivos.append(MotivoRevision.DUPLICADO)
    if ia_no_disponible:
        motivos.append(MotivoRevision.IA_NO_DISPONIBLE)
    if sugerencia is None:
        motivos.append(MotivoRevision.SIN_SUGERENCIA)
    elif sugerencia.tipo_gestion == TipoGestion.NO_DETERMINADO:
        motivos.append(MotivoRevision.TIPO_NO_DETERMINADO)
    if validacion.confianza_ajustada < parametros.umbral_confianza \
            or sugerencia is not None and sugerencia.confianza < parametros.umbral_confianza:
        motivos.append(MotivoRevision.CONFIANZA_BAJO_UMBRAL)
    if validacion.frenos:
        motivos.append(MotivoRevision.HALLAZGOS_POR_REVISAR)
    if validacion.minima is not None and validacion.minima < parametros.minimo_dato \
            and validacion.confianza_ajustada >= parametros.umbral_confianza:
        motivos.append(MotivoRevision.DATO_BAJO_EL_MINIMO)
    if validacion.datos_pendientes:
        motivos.append(MotivoRevision.DATOS_PENDIENTES)
    if _con_prefijo(validacion, OBS_REQUERIDO_PENDIENTE):
        motivos.append(MotivoRevision.OBLIGATORIO_SIN_EVIDENCIA)
    if _con_prefijo(validacion, OBS_CITA_SOSPECHOSA):
        motivos.append(MotivoRevision.CITA_SOSPECHOSA)
    if _con_prefijo(validacion, OBS_FUENTE_NO_DISPONIBLE):
        motivos.append(MotivoRevision.FUENTE_NO_DISPONIBLE)
    motivos += [motivo for prefijo, motivo in _OBLIGAN_REVISION if _con_prefijo(validacion, prefijo)]
    return [m.value for m in motivos]


def no_corresponde_al_area(sugerencia: SugerenciaIA | None,
                           activos: frozenset[TipoGestion] = SOLO_MEDICINA_LABORAL) -> bool:
    if sugerencia is None or sugerencia.tipo_gestion == TipoGestion.NO_DETERMINADO:
        return False
    return sugerencia.tipo_gestion not in activos


def como_respuesta_automatica(sugerencia: SugerenciaIA | None, motivo: str) -> SugerenciaIA:
    justificacion = f"El correo se marca como respuesta automática, rebote o acuse en sus encabezados ({motivo})."
    if sugerencia is None:
        return SugerenciaIA(tipo_gestion=TipoGestion.NO_CORRESPONDE, subtipo=SUBTIPO_RESPUESTA_AUTOMATICA,
                            confianza=1.0, justificacion=justificacion)
    return sugerencia.model_copy(update={
        "tipo_gestion": TipoGestion.NO_CORRESPONDE, "subtipo": SUBTIPO_RESPUESTA_AUTOMATICA, "confianza": 1.0,
        "justificacion": f"{justificacion} {sugerencia.justificacion}"[:1200]})


def como_desplazamiento(sugerencia: SugerenciaIA | None) -> SugerenciaIA | None:
    """El reporte de desplazamiento de trabajadores se radica en Medicina Laboral con el tipo «Otro»."""
    if sugerencia is None or sugerencia.tipo_gestion != TipoGestion.NO_CORRESPONDE \
            or sugerencia.subtipo != SUBTIPO_DESPLAZAMIENTO:
        return sugerencia
    return sugerencia.model_copy(update={"tipo_gestion": TipoGestion.MEDICINA_LABORAL, "subtipo": SUBTIPO_SIN_USO,
                                         "radica_como_otro": True})


def subtipo_sin_uso(sugerencia: SugerenciaIA | None) -> bool:
    return sugerencia is not None and sugerencia.tipo_gestion == TipoGestion.MEDICINA_LABORAL \
        and sugerencia.subtipo == SUBTIPO_SIN_USO and not sugerencia.radica_como_otro


def causa_documento(validacion: ResultadoValidacion, sugerencia: SugerenciaIA | None, solicitud: Solicitud,
                    lectura_completa: bool) -> MotivoRevision | None:
    if not lectura_completa or not _con_prefijo(validacion, OBS_REQUERIDO_PENDIENTE):
        return None
    anexos = [a for a in solicitud.anexos if not a.bloqueado]
    for estado, motivo in _DOCUMENTO_POR_LECTURA:
        if any(a.lectura == estado for a in anexos):
            return motivo
    if sugerencia is not None and _faltan_sin_propuesta(validacion) \
            and not any(a.lectura in _LEGIBLES for a in anexos):
        return MotivoRevision.DOCUMENTO_FALTANTE
    return None


_PENDIENTE_POR_IDENTIDAD = ("fuente:identidad_no_confirmada", "identidad_en_conflicto", "discrepancia_nit", "verificacion:nombre_no_coincide",
                            "verificacion:no_registrada")


def _faltan_sin_propuesta(validacion: ResultadoValidacion) -> bool:
    """Obligatorios pendientes sin citas de la IA rechazadas ni identidad sin confirmar: esos casos exigen revisión."""
    return (_con_prefijo(validacion, OBS_REQUERIDO_PENDIENTE) and not _con_prefijo(validacion, "ia")
            and not any(_con_prefijo(validacion, p) for p in _PENDIENTE_POR_IDENTIDAD))


def _con_prefijo(validacion: ResultadoValidacion, prefijo: str) -> bool:
    return any(o == prefijo or o.startswith(f"{prefijo}:") for o in validacion.observaciones)
