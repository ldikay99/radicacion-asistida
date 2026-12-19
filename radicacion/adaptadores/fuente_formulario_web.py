from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any

from radicacion.base_conocimiento.consultas_bigquery import TOPE_BYTES_CONSULTA, EjecutorBigQuery, arreglo, escalar
from radicacion.base_conocimiento.identificadores import TablasBigQuery
from radicacion.dominio.modelos import RadicadoRelacionado
from radicacion.texto import plegar

CANAL_WEB = 4
CANALES = {1: "correo", 2: "ventanilla", 3: "contact center", 4: "formulario web", 5: "correo"}
VENTANA_DUPLICADO = timedelta(hours=72)
MAX_RADICADOS = 500

OBLIGATORIOS = {
    "tipo_solicitud": "Tipo de solicitud",
    "tipo_evento": "Tipo de evento",
    "documento_afectado": "Documento del afectado",
    "nombre_afectado": "Nombre del afectado",
    "municipio_afectado": "Municipio del afectado",
    "nombre_remitente": "Nombre de quien radica",
    "contacto": "Correo o teléfono de contacto",
    "descripcion": "Descripción de la solicitud",
}
_CORREO = re.compile(r"^[^@\s]+@[^@\s]+\.[a-z]{2,}$", re.IGNORECASE)
_DOCUMENTO = re.compile(r"^[0-9A-Za-z]{4,15}$")
_MIN_DESCRIPCION = 15
# Los cargues automáticos de dictámenes traen una descripción fija y corta.
TIPO_CARGUE_DICTAMEN = "juntas de calificacion"


@dataclass
class RadicadoWeb:
    numero: str
    fecha: datetime
    tipo_solicitud: str | None = None
    tipo_evento: int | None = None
    descripcion: str | None = None
    siniestro: str | None = None
    fecha_dictamen: date | None = None
    tipo_remitente: int | None = None
    nombre_remitente: str | None = None
    correo_remitente: str | None = None
    telefono_remitente: str | None = None
    tipo_documento_afectado: int | None = None
    documento_afectado: str | None = None
    nombre_afectado: str | None = None
    correo_afectado: str | None = None
    telefono_afectado: str | None = None
    municipio_afectado: int | None = None
    del_formulario: bool = True
    faltantes: list[str] = field(default_factory=list)
    incoherencias: list[str] = field(default_factory=list)
    duplicados: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class RadicadoAfectado:
    numero: str
    fecha: datetime
    canal: int | None
    tipo_documento: int | None
    documento: str
    usuario: int | None = None
    tipo_solicitud: int | None = None


class FuenteFormularioWebSGDEA:

    def __init__(self, proyecto_replica: str, dataset: str, proyecto_consultas: str | None = None,
                 cliente: Any | None = None, *, max_bytes_facturados: int = TOPE_BYTES_CONSULTA, job: str = "p1",
                 usuario_web: int | None = None) -> None:
        self._tablas = TablasBigQuery(proyecto_replica, dataset)
        self._bq = EjecutorBigQuery(proyecto_consultas or proyecto_replica, job, cliente,
                                    max_bytes_facturados=max_bytes_facturados, solo_lectura=True)
        self._usuario_web = usuario_web

    def _t(self, tabla: str) -> str:
        return self._tablas.sql(tabla)

    def sql_recientes(self) -> str:
        return (
            "SELECT m.id_radicado, m.fecha_radicacion, m.usuario_creador, t.nombre AS tipo_solicitud, "  # nosec B608 - tablas validadas; valores parametrizados
            "s.tipo_evento_id, s.descripcion, s.siniestro, s.fecha_dictamen, "
            "r.tipo_remitente_id, r.nombre AS nombre_remitente, r.email AS correo_remitente, "
            "r.telefono AS telefono_remitente, a.tipo_documento_id AS tipo_documento_afectado, "
            "a.numero_documento AS documento_afectado, a.nombre AS nombre_afectado, "
            "a.correo_electronico AS correo_afectado, a.telefono AS telefono_afectado, "
            "a.municipio_id AS municipio_afectado "
            f"FROM {self._t('public_medicina_laboral')} m "
            f"JOIN {self._t('public_medicina_laboral_remitente')} r ON r.id = m.remitente_id "
            f"LEFT JOIN {self._t('public_medicina_laboral_solicitud')} s ON s.id = m.solicitud_id "
            f"LEFT JOIN {self._t('public_medicina_laboral_tipo_solicitud')} t ON t.id = s.tipo_solicitud_id "
            f"LEFT JOIN {self._t('public_medicina_laboral_afectado')} a ON a.id = m.afectado_id "
            "WHERE r.canal_radicacion_id = @canal AND m.fecha_radicacion >= @desde AND m.fecha_radicacion < @hasta "
            "ORDER BY m.fecha_radicacion DESC, m.id_radicado DESC LIMIT @tope")

    def sql_mismo_afectado(self) -> str:
        return (
            "SELECT m.id_radicado, m.fecha_radicacion, r.canal_radicacion_id, "  # nosec B608 - tablas validadas; valores parametrizados
            "a.tipo_documento_id, a.numero_documento, m.usuario_creador, s.tipo_solicitud_id "
            f"FROM {self._t('public_medicina_laboral')} m "
            f"JOIN {self._t('public_medicina_laboral_afectado')} a ON a.id = m.afectado_id "
            f"LEFT JOIN {self._t('public_medicina_laboral_remitente')} r ON r.id = m.remitente_id "
            f"LEFT JOIN {self._t('public_medicina_laboral_solicitud')} s ON s.id = m.solicitud_id "
            "WHERE a.numero_documento IN UNNEST(@documentos) "
            "AND m.fecha_radicacion >= @desde AND m.fecha_radicacion < @hasta "
            "ORDER BY m.fecha_radicacion LIMIT @tope")

    def recientes(self, desde: datetime, hasta: datetime, usuario_web: int | None = None) -> list[RadicadoWeb]:
        filas = self._bq.consultar(self.sql_recientes(), [
            escalar("canal", "INT64", CANAL_WEB), escalar("desde", "TIMESTAMP", desde),
            escalar("hasta", "TIMESTAMP", hasta), escalar("tope", "INT64", MAX_RADICADOS)], "formulario_web")
        radicados = [_radicado(f, usuario_web) for f in filas]
        documentos = sorted({r.documento_afectado for r in radicados if r.documento_afectado})
        otros = self.mismo_afectado(documentos, desde - VENTANA_DUPLICADO, hasta + VENTANA_DUPLICADO)
        for r in radicados:
            revisar(r, otros)
        return radicados

    def mismo_afectado(self, documentos: list[str], desde: datetime, hasta: datetime) -> list[RadicadoAfectado]:
        if not documentos:
            return []
        filas = self._bq.consultar(self.sql_mismo_afectado(), [
            arreglo("documentos", "STRING", documentos), escalar("desde", "TIMESTAMP", desde),
            escalar("hasta", "TIMESTAMP", hasta), escalar("tope", "INT64", MAX_RADICADOS * 10)],
            "formulario_web_afectado")
        return [RadicadoAfectado(f["id_radicado"], _utc(f["fecha_radicacion"]), f["canal_radicacion_id"],
                                 f["tipo_documento_id"], _texto(f["numero_documento"]) or "", f.get("usuario_creador"),
                                 f.get("tipo_solicitud_id")) for f in filas]

    def del_afectado(self, documento: str, momento: datetime,
                     tipo_solicitud: int | None = None) -> list[RadicadoRelacionado]:
        otros = self.mismo_afectado([documento], momento - VENTANA_DUPLICADO, momento + VENTANA_DUPLICADO)
        return [RadicadoRelacionado(numero=o.numero, fecha=o.fecha.isoformat() if o.fecha else None,
                                    tipo_solicitud=o.tipo_solicitud,
                                    horas=round(abs((o.fecha - momento).total_seconds()) / 3600) if o.fecha else None)
                for o in otros if self._del_formulario(o)
                and (tipo_solicitud is None or o.tipo_solicitud in (None, tipo_solicitud))]

    def _del_formulario(self, o: RadicadoAfectado) -> bool:
        return o.canal == CANAL_WEB and (self._usuario_web is None or o.usuario == self._usuario_web)


def _radicado(f: dict[str, Any], usuario_web: int | None) -> RadicadoWeb:
    dictamen = f.get("fecha_dictamen")
    if isinstance(dictamen, datetime):
        dictamen = dictamen.date()
    elif isinstance(dictamen, str):
        dictamen = date.fromisoformat(dictamen[:10])
    return RadicadoWeb(
        numero=f["id_radicado"], fecha=_utc(f["fecha_radicacion"]), tipo_solicitud=_texto(f.get("tipo_solicitud")),
        tipo_evento=f.get("tipo_evento_id"), descripcion=_texto(f.get("descripcion")),
        siniestro=_texto(f.get("siniestro")), fecha_dictamen=dictamen, tipo_remitente=f.get("tipo_remitente_id"),
        nombre_remitente=_texto(f.get("nombre_remitente")),
        correo_remitente=(_texto(f.get("correo_remitente")) or "").lower() or None,
        telefono_remitente=_texto(f.get("telefono_remitente")),
        tipo_documento_afectado=f.get("tipo_documento_afectado"),
        documento_afectado=_texto(f.get("documento_afectado")), nombre_afectado=_texto(f.get("nombre_afectado")),
        correo_afectado=(_texto(f.get("correo_afectado")) or "").lower() or None,
        telefono_afectado=_texto(f.get("telefono_afectado")), municipio_afectado=f.get("municipio_afectado"),
        del_formulario=usuario_web is None or f.get("usuario_creador") == usuario_web)


def revisar(r: RadicadoWeb, otros: list[RadicadoAfectado]) -> RadicadoWeb:
    presentes = {
        "tipo_solicitud": r.tipo_solicitud, "tipo_evento": r.tipo_evento,
        "documento_afectado": r.documento_afectado and r.tipo_documento_afectado is not None,
        "nombre_afectado": r.nombre_afectado, "municipio_afectado": r.municipio_afectado,
        "nombre_remitente": r.nombre_remitente,
        "contacto": r.correo_remitente or r.telefono_remitente or r.correo_afectado or r.telefono_afectado,
        "descripcion": r.descripcion}
    r.faltantes = [OBLIGATORIOS[c] for c, v in presentes.items() if not v]
    r.incoherencias = _incoherencias(r)
    r.duplicados = duplicados(r, otros)
    return r


def _incoherencias(r: RadicadoWeb) -> list[str]:
    salida = []
    for nombre, correo in (("de quien radica", r.correo_remitente), ("del afectado", r.correo_afectado)):
        if correo and not _CORREO.match(correo):
            salida.append(f"El correo {nombre} no tiene forma de correo")
    for nombre, telefono in (("de quien radica", r.telefono_remitente), ("del afectado", r.telefono_afectado)):
        digitos = re.sub(r"\D", "", telefono or "")
        if telefono and not 7 <= len(digitos) <= 12:
            salida.append(f"El teléfono {nombre} no tiene entre 7 y 12 dígitos")
    if r.documento_afectado and not _DOCUMENTO.match(r.documento_afectado):
        salida.append("El documento del afectado tiene signos o una longitud poco usual")
    if r.nombre_afectado and re.search(r"\d", r.nombre_afectado):
        salida.append("El nombre del afectado tiene números")
    if r.descripcion and len(r.descripcion) < _MIN_DESCRIPCION \
            and plegar(r.tipo_solicitud or "").strip() != TIPO_CARGUE_DICTAMEN:
        salida.append("La descripción es muy corta para saber qué se pide")
    if r.fecha_dictamen and r.fecha and r.fecha_dictamen > r.fecha.date():
        salida.append("La fecha del dictamen es posterior a la radicación")
    return salida


def duplicados(r: RadicadoWeb, otros: list[RadicadoAfectado]) -> list[dict[str, Any]]:
    if not r.documento_afectado:
        return []
    salida = []
    for o in otros:
        if o.numero == r.numero or o.documento != r.documento_afectado or o.fecha is None or r.fecha is None:
            continue
        if r.tipo_documento_afectado is not None and o.tipo_documento not in (None, r.tipo_documento_afectado):
            continue
        horas = abs((o.fecha - r.fecha).total_seconds()) / 3600
        if horas <= VENTANA_DUPLICADO.total_seconds() / 3600:
            salida.append({"numero": o.numero, "fecha": o.fecha.isoformat(), "horas": round(horas, 1),
                           "canal": CANALES.get(o.canal, "otro canal")})
    return salida


def _utc(valor: Any) -> datetime | None:
    if valor is None:
        return None
    if isinstance(valor, str):
        valor = datetime.fromisoformat(valor.replace("Z", "+00:00"))
    if isinstance(valor, date) and not isinstance(valor, datetime):
        valor = datetime(valor.year, valor.month, valor.day)
    return valor if valor.tzinfo else valor.replace(tzinfo=timezone.utc)


def _texto(valor: Any) -> str | None:
    texto = str(valor).strip() if valor is not None else ""
    return texto or None
