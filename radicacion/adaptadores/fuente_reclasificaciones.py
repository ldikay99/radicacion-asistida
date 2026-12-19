from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Sequence
from datetime import date, datetime, timedelta, timezone
from typing import Any

from radicacion.base_conocimiento.consultas_bigquery import TOPE_BYTES_CONSULTA, EjecutorBigQuery, arreglo, escalar
from radicacion.base_conocimiento.identificadores import TablasBigQuery
from radicacion.campos.esquema import Esquema
from radicacion.campos.sgdea import decodificar
from radicacion.dominio.modelos import (
    Canal,
    DocumentoOrigen,
    OrigenReclasificacion,
    RadicadoRelacionado,
    Solicitud,
    TipoGestion,
)
from radicacion.p1_recepcion.registro import crear_solicitud
from radicacion.puertos import Cierre, MensajeEntrada, MensajeNoDisponible

PREFIJO = "sgdea-reclasificacion"
TRAMITE_PQRD, TRAMITE_ML = 8, 12
ESTADOS_PENDIENTES = ("PENDIENTE", "EN_PROCESO")
ESTADOS_DECIDIDOS = ("APROBADA", "RECHAZADA")
DIAS_RADICADOS_PREVIOS = 30
MAX_DOCUMENTOS = 50
PAGINA_PENDIENTES = 100
MAX_PAGINAS_PENDIENTES = 10

PRELLENADO = {
    "tipo_remitente": "tipo_remitente_id",
    "tipo_documento_remitente": "tipo_documento_remitente_id",
    "documento_remitente": "numero_documento_remitente",
    "nombre_remitente": "nombre_remitente",
    "correo_remitente": "email_remitente",
    "telefono_remitente": "telefono_remitente",
    "direccion_remitente": "direccion_remitente",
    "pais_remitente": "pais_remitente_id",
    "departamento_remitente": "departamento_remitente_id",
    "municipio_remitente": "municipio_remitente_id",
    "tipo_documento_afectado": "tipo_documento_afectado_id",
    "documento_afectado": "numero_documento_afectado",
    "nombre_afectado": "nombre_afectado",
    "genero_afectado": "genero_id",
    "correo_afectado": "correo_electronico",
    "telefono_afectado": "telefono_afectado",
    "pais_afectado": "pais_afectado_id",
    "departamento_afectado": "departamento_afectado_id",
    "municipio_afectado": "municipio_afectado_id",
    "direccion_afectado": "direccion_afectado",
    "tipo_evento": "tipo_evento_id",
    "fecha_dictamen": "fecha_dictamen",
    "radicado_referenciado": "radicado_relacionado",
    "numero_siniestro": "numero_siniestro",
    "constancia_ejecutoria": "constancia",
}


def id_externo(reclasificacion_id: int) -> str:
    # Sin el estado: pasar de PENDIENTE a EN_PROCESO no es una solicitud nueva.
    return f"{PREFIJO}:{reclasificacion_id}"


def de_id_externo(valor: str) -> int | None:
    prefijo, _, numero = valor.partition(":")
    return int(numero) if prefijo == PREFIJO and numero.isdigit() else None


class FuenteReclasificacionesSGDEA:

    def __init__(self, proyecto_replica: str, dataset: str, esquema: Esquema, proyecto_consultas: str | None = None,
                 cliente: Any | None = None, *, max_bytes_facturados: int = TOPE_BYTES_CONSULTA,
                 recibidas: Callable[[Sequence[str]], set[str]] | None = None) -> None:
        self._tablas = TablasBigQuery(proyecto_replica, dataset)
        self._esquema = esquema
        self._recibidas = recibidas
        self._bq = EjecutorBigQuery(proyecto_consultas or proyecto_replica, "p1", cliente,
                                    max_bytes_facturados=max_bytes_facturados, solo_lectura=True)

    def _t(self, tabla: str) -> str:
        return self._tablas.sql(tabla)

    def sql_pendientes(self) -> str:
        return (
            "SELECT s.id, s.estado, s.fecha_solicitud "  # nosec B608 - tablas validadas; valores parametrizados
            f"FROM {self._t('public_solicitud_reclasificacion')} s "
            "WHERE s.modulo_origen_tramite_id = @origen AND s.modulo_destino_tramite_id = @destino "
            "AND s.estado IN UNNEST(@estados) ORDER BY s.fecha_solicitud, s.id LIMIT @limite OFFSET @desde")

    def sql_detalle(self) -> str:
        return (
            "SELECT s.id, s.estado, s.fecha_solicitud, s.motivo_reclasificacion, s.observaciones AS nota, "  # nosec B608 - tablas validadas; valores parametrizados
            "p.id AS pqrd_id, p.id_radicado AS numero_pqrd, p.fecha_radicacion AS fecha_pqrd, "
            "ps.observaciones AS texto_pqrd, i.asunto AS asunto_original, i.correo_remitente AS correo_original, "
            "TO_JSON_STRING(m) AS prellenado "
            f"FROM {self._t('public_solicitud_reclasificacion')} s "
            f"JOIN {self._t('public_pqrd')} p ON p.id = s.id_caso_origen "
            f"LEFT JOIN {self._t('public_pqrd_solicitud')} ps ON ps.id = p.id_solicitud "
            f"LEFT JOIN {self._t('public_iapqrd_radicados_pqrd')} i ON i.numero_radicado = p.id_radicado "
            f"LEFT JOIN {self._t('public_datos_reclasificacion')} d "
            "ON d.solicitud_reclasificacion_id = s.id AND d.tipo_modulo = 'MEDICINA_LABORAL' "
            f"LEFT JOIN {self._t('public_datos_reclasificacion_medicina_laboral')} m ON m.id = d.id "
            "WHERE s.id = @id AND s.modulo_origen_tramite_id = @origen AND s.modulo_destino_tramite_id = @destino "
            "LIMIT 1")

    def sql_documentos(self) -> str:
        return (
            "SELECT nombre, formato, tamano_bytes "  # nosec B608 - tablas validadas; valores parametrizados
            f"FROM {self._t('public_documento_pqrd')} "
            "WHERE origen_id = @pqrd AND estado = 'DISPONIBLE' AND origen_tipo IN ('RADICACION', 'ANEXO') "
            "ORDER BY nombre LIMIT @tope")

    def sql_radicados_previos(self) -> str:
        return (
            "SELECT ml.id_radicado, ml.fecha_radicacion, so.tipo_solicitud_id, "  # nosec B608 - tablas validadas; valores parametrizados
            "LOWER(TRIM(r.email)) = @correo AS mismo_correo "
            f"FROM {self._t('public_medicina_laboral_afectado')} a "
            f"JOIN {self._t('public_medicina_laboral')} ml ON ml.afectado_id = a.id "
            f"JOIN {self._t('public_medicina_laboral_solicitud')} so ON so.id = ml.solicitud_id "
            f"LEFT JOIN {self._t('public_medicina_laboral_remitente')} r ON r.id = ml.remitente_id "
            "WHERE a.numero_documento = @documento AND a.tipo_documento_id = @tipo_documento "
            "AND ml.id_radicado <> @numero_pqrd AND ml.fecha_radicacion >= @desde AND ml.fecha_radicacion < @hasta "
            "ORDER BY ml.fecha_radicacion DESC LIMIT @tope")

    def sql_decididas(self) -> str:
        return (
            "SELECT s.id, s.estado, s.fecha_solicitud, s.fecha_respuesta, s.motivo_rechazo, "  # nosec B608 - tablas validadas; valores parametrizados
            "s.motivo_reclasificacion, s.observaciones AS nota, p.id_radicado AS numero_pqrd, "
            "ps.observaciones AS texto_pqrd, i.asunto AS asunto_original, m.descripcion AS descripcion, "
            "m.nombre_remitente, m.nombre_afectado "
            f"FROM {self._t('public_solicitud_reclasificacion')} s "
            f"JOIN {self._t('public_pqrd')} p ON p.id = s.id_caso_origen "
            f"LEFT JOIN {self._t('public_pqrd_solicitud')} ps ON ps.id = p.id_solicitud "
            f"LEFT JOIN {self._t('public_iapqrd_radicados_pqrd')} i ON i.numero_radicado = p.id_radicado "
            f"LEFT JOIN {self._t('public_datos_reclasificacion')} d "
            "ON d.solicitud_reclasificacion_id = s.id AND d.tipo_modulo = 'MEDICINA_LABORAL' "
            f"LEFT JOIN {self._t('public_datos_reclasificacion_medicina_laboral')} m ON m.id = d.id "
            "WHERE s.modulo_origen_tramite_id = @origen AND s.modulo_destino_tramite_id = @destino "
            "AND s.estado IN UNNEST(@estados) AND s.fecha_respuesta >= @desde AND s.fecha_respuesta < @hasta "
            "QUALIFY ROW_NUMBER() OVER (PARTITION BY s.id ORDER BY i.asunto IS NULL) = 1")

    def decididas(self, desde: date, hasta: date) -> list[dict[str, Any]]:
        return self._bq.consultar(self.sql_decididas(), [
            *self._filtro(), arreglo("estados", "STRING", ESTADOS_DECIDIDOS),
            escalar("desde", "TIMESTAMP", datetime(desde.year, desde.month, desde.day, tzinfo=timezone.utc)),
            escalar("hasta", "TIMESTAMP", datetime(hasta.year, hasta.month, hasta.day, tzinfo=timezone.utc)
                    + timedelta(days=1))], "reclasificaciones_decididas")

    def _filtro(self) -> list[Any]:
        return [escalar("origen", "INT64", TRAMITE_PQRD), escalar("destino", "INT64", TRAMITE_ML)]

    def pendientes(self, limite: int = 20) -> Iterator[MensajeEntrada]:
        # Siguen pendientes hasta que una persona decide en SGDEA: se saltan las ya recibidas para que entren las nuevas.
        pagina, entregadas = max(limite, PAGINA_PENDIENTES), 0
        for numero in range(MAX_PAGINAS_PENDIENTES):
            filas = self._bq.consultar(self.sql_pendientes(), [
                *self._filtro(), arreglo("estados", "STRING", ESTADOS_PENDIENTES),
                escalar("limite", "INT64", pagina), escalar("desde", "INT64", numero * pagina)],
                "reclasificaciones_pendientes")
            mensajes = [MensajeEntrada(id_externo(f["id"]), recibido_en=_utc(f["fecha_solicitud"]), version=f["estado"])
                        for f in filas]
            recibidas = self._recibidas([m.id_externo for m in mensajes]) if self._recibidas and mensajes else set()
            for mensaje in mensajes:
                if mensaje.id_externo in recibidas:
                    continue
                yield mensaje
                entregadas += 1
                if entregadas >= limite:
                    return
            if len(filas) < pagina:
                return

    def reclamar(self, mensaje: MensajeEntrada) -> MensajeEntrada | None:
        return mensaje

    def descargar(self, mensaje: MensajeEntrada) -> tuple[Solicitud, dict[str, bytes]]:
        numero = de_id_externo(mensaje.id_externo)
        if numero is None:
            raise MensajeNoDisponible(mensaje.id_externo)
        filas = self._bq.consultar(self.sql_detalle(), [*self._filtro(), escalar("id", "INT64", numero)],
                                   "reclasificacion")
        if not filas or filas[0]["estado"] not in ESTADOS_PENDIENTES:
            raise MensajeNoDisponible(mensaje.id_externo)
        f = filas[0]
        crudo = json.loads(f["prellenado"]) if f["prellenado"] else {}
        fecha_pqrd = _utc(f["fecha_pqrd"])
        origen = OrigenReclasificacion(
            id=f["id"], estado=f["estado"], numero_pqrd=f["numero_pqrd"], fecha_pqrd=fecha_pqrd,
            fecha_solicitud=_utc(f["fecha_solicitud"]),
            motivo=_texto(f["motivo_reclasificacion"]) or _texto(f["nota"]),
            descripcion_prellenada=_texto(crudo.get("descripcion")),
            tipo_solicitud_prellenado=crudo.get("tipo_solicitud_id"),
            tipo_tramite_prellenado=_texto(crudo.get("tipo_tramite")),
            correo_original=(_texto(f["correo_original"]) or "").lower() or None,
            asunto_original=_texto(f["asunto_original"]),
            documentos=self._documentos(f["pqrd_id"]),
            radicados_ml=self._radicados_previos(crudo, f["numero_pqrd"], fecha_pqrd, _utc(f["fecha_solicitud"]),
                                                 (_texto(f["correo_original"]) or _texto(crudo.get("email_remitente"))
                                                  or "").lower()))
        solicitud, contenidos = crear_solicitud(
            Canal.RECLASIFICACION_PQRD, remitente=origen.correo_original or _texto(crudo.get("email_remitente")),
            remitente_nombre=_texto(crudo.get("nombre_remitente")),
            asunto=origen.asunto_original or f"Reclasificación del radicado {origen.numero_pqrd}",
            cuerpo=_texto(f["texto_pqrd"]) or origen.descripcion_prellenada or "",
            campos=self.prellenado(crudo), id_externo=mensaje.id_externo,
            recibido_en=origen.fecha_solicitud, enviado_en=fecha_pqrd)
        solicitud.reclasificacion = origen
        return solicitud, contenidos

    def prellenado(self, crudo: dict[str, Any]) -> dict[str, str]:
        campos: dict[str, str] = {}
        for campo, columna in PRELLENADO.items():
            definicion, valor = self._esquema.campos.get(campo), crudo.get(columna)
            if definicion is None or valor is None or valor == "":
                continue
            if isinstance(valor, bool):
                valor = "si" if valor else "no"
            decodificado = decodificar(definicion, str(valor), ("%Y-%m-%d",), tramite=TipoGestion.MEDICINA_LABORAL)
            if decodificado.valor:
                campos[campo] = decodificado.valor
        return campos

    def _documentos(self, pqrd_id: int | None) -> list[DocumentoOrigen]:
        if pqrd_id is None:
            return []
        filas = self._bq.consultar(self.sql_documentos(), [
            escalar("pqrd", "INT64", pqrd_id), escalar("tope", "INT64", MAX_DOCUMENTOS)], "reclasificacion_documentos")
        return [DocumentoOrigen(nombre=f["nombre"], formato=f["formato"], tamano_bytes=f["tamano_bytes"])
                for f in filas if f["nombre"]]

    def _radicados_previos(self, crudo: dict[str, Any], numero_pqrd: str, fecha_pqrd: datetime | None,
                           hasta: datetime | None, correo: str) -> list[RadicadoRelacionado]:
        documento, tipo = _texto(crudo.get("numero_documento_afectado")), crudo.get("tipo_documento_afectado_id")
        if not documento or tipo is None or fecha_pqrd is None:
            return []
        filas = self._bq.consultar(self.sql_radicados_previos(), [
            escalar("documento", "STRING", documento), escalar("tipo_documento", "INT64", tipo),
            escalar("numero_pqrd", "STRING", numero_pqrd), escalar("correo", "STRING", correo or None),
            escalar("desde", "TIMESTAMP", fecha_pqrd - timedelta(days=DIAS_RADICADOS_PREVIOS)),
            escalar("hasta", "TIMESTAMP", hasta or datetime.now(timezone.utc)),
            escalar("tope", "INT64", MAX_DOCUMENTOS)], "reclasificacion_radicados")
        salida = []
        for f in filas:
            fecha = _utc(f["fecha_radicacion"])
            salida.append(RadicadoRelacionado(
                numero=f["id_radicado"], fecha=fecha.date().isoformat() if fecha else None,
                tipo_solicitud=f["tipo_solicitud_id"],
                horas=round(abs((fecha - fecha_pqrd).total_seconds()) / 3600) if fecha else None,
                mismo_correo=bool(f["mismo_correo"])))
        return salida

    def aplazar(self, mensaje: MensajeEntrada, motivo: str) -> bool:
        return True

    def cerrar(self, mensaje: MensajeEntrada, cierre: Cierre) -> str | None:
        return mensaje.id_externo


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
