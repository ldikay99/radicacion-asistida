"""Base de conocimiento en BigQuery (producción)."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import threading
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime, timedelta, timezone
from typing import Any

import numpy as np

from radicacion.base_conocimiento import tablas
from radicacion.base_conocimiento.consultas_bigquery import TOPE_BYTES_CONSULTA, EjecutorBigQuery, arreglo, escalar
from radicacion.base_conocimiento.identificadores import TablasBigQuery
from radicacion.base_conocimiento.recuperacion import Candidatos, RecuperadorHibrido
from radicacion.base_conocimiento.texto import ConsultaPreparada, compactar, palabras
from radicacion.base_conocimiento.vista import CacheVistas, FragmentoIndexado, VistaSolicitud
from radicacion.campos.sgdea import clave_documento_conciliacion, documento_conciliacion
from radicacion.dominio.modelos import (
    LECTURAS_DE_IMAGEN,
    Caso,
    DatoExtraido,
    EstadoConciliacion,
    EstadoSolicitud,
    Evidencia,
    Fragmento,
    LecturaPagina,
    Solicitud,
    ahora,
)
from radicacion.puertos import CandadoNoInicializado, Embeddings, FilaCaso, FiltroCaso, PendienteAnalisis

log = logging.getLogger(__name__)

# B608: las tablas se validan en `TablasBigQuery`, los fragmentos de SQL son constantes y los valores van como parámetros.
_MAX_PALABRAS_INDEXADAS = 400
MAX_REFERENCIAS = 5
MAX_VISTAS = 8
MAX_CASOS_EN_MEMORIA = 256
LARGO_MINIMO_LLAVE = 32
_LOTE_HUELLAS = 1000
METODO_P1 = "regla"

_COLUMNAS_FRAGMENTO = ("fragmento_id", "solicitud_id", "documento_id", "documento_nombre", "tipo_documento",
                       "pagina", "orden", "tipo", "texto", "padre_id", "sospechoso", "origen_texto",
                       "confianza_lectura", "requiere_revision")
_COLUMNAS_INDICE = ("texto_compacto", "palabras", "vector", "modelo_vector", "insertado_en")

_PARTICION_EXACTA = "fecha_recepcion = @fecha_recepcion"
_FILA_EXACTA = "T.fecha_recepcion = @fecha_recepcion AND T.solicitud_id = @solicitud_id"
_PARTICION_VENTANA = "fecha_recepcion >= @desde"
_FILTROS = {
    FiltroCaso.ADJUNTOS_PENDIENTES: " AND adjuntos_pendientes > 0",
    FiltroCaso.FORMULARIO_SIN_ENVIAR: " AND NOT COALESCE(formulario_enviado, FALSE) "
                                      "AND proximo_envio_formulario <= CURRENT_TIMESTAMP()",
}
_CONFLICTO_CONCURRENTE = "concurrent update"
_COLUMNAS_CASO = ("solicitud_id", "fecha_recepcion", "estado", "datos", "lectura_evaluada", "conciliacion",
                  "proxima_conciliacion", "adjuntos_pendientes", "formulario_enviado", "numero_radicado",
                  "proximo_envio_formulario", "huella_documento")
_COLUMNAS_PAGINA = ("documento_id", "documento_nombre", "pagina", "total_paginas", "origen_texto", "estado", "motivo",
                    "confianza_lectura", "requiere_revision", "giro")


class SolicitudNoRegistrada(ValueError):
    """Se intentó escribir contenido de una solicitud que no existe en la tabla de solicitudes."""


class BaseConocimientoBigQuery:
    def __init__(self, proyecto: str, dataset: str, embeddings: Embeddings, cliente: Any | None = None, *,
                 job: str, llave_seudonimo: bytes | None = None, ventana_dias: int = 730,
                 max_bytes_facturados: int = TOPE_BYTES_CONSULTA, similitud_minima: float = 0.15,
                 umbral_semantico: float = 0.35) -> None:
        if llave_seudonimo is not None and len(llave_seudonimo) < LARGO_MINIMO_LLAVE:
            raise ValueError("la llave de seudonimización debe tener al menos 32 bytes")
        self._tablas = TablasBigQuery(proyecto, dataset)
        self.proyecto = proyecto
        self.dataset = dataset
        self._bq = EjecutorBigQuery(proyecto, job, cliente, max_bytes_facturados=max_bytes_facturados)
        self._embeddings = embeddings
        self._llave = llave_seudonimo
        self.ventana_dias = ventana_dias
        self._mutex = threading.RLock()
        self._fechas: dict[str, date] = {}
        self._vistas = CacheVistas(MAX_VISTAS)
        self._casos: OrderedDict[str, str] = OrderedDict()
        self.al_guardar_caso: Callable[[Caso], None] | None = None
        self.recuperador = RecuperadorHibrido(self, embeddings, similitud_minima=similitud_minima,
                                              umbral_semantico=umbral_semantico)

    def _tabla(self, tabla: str) -> str:
        return self._tablas.sql(tabla)

    def _insertar(self, tabla: str, filas: list[dict[str, Any]], ids_fila: list[str]) -> None:
        self._bq.insertar(self._tablas.ref(tabla), filas, ids_fila)

    def _fecha(self, solicitud_id: str) -> date | None:
        with self._mutex:
            if solicitud_id in self._fechas:
                return self._fechas[solicitud_id]
        filas = self._bq.consultar(
            f"SELECT fecha_recepcion FROM {self._tabla(tablas.SOLICITUDES)} "  # nosec B608
            f"WHERE {_PARTICION_VENTANA} AND solicitud_id = @solicitud_id LIMIT 1",
            [escalar("solicitud_id", "STRING", solicitud_id), self._param_desde()], "fecha_solicitud")
        if not filas:
            return None
        with self._mutex:
            self._fechas[solicitud_id] = _como_fecha(filas[0]["fecha_recepcion"])
            return self._fechas[solicitud_id]

    def _fecha_obligatoria(self, solicitud_id: str) -> date:
        fecha = self._fecha(solicitud_id)
        if fecha is None:
            raise SolicitudNoRegistrada(f"solicitud {solicitud_id} no registrada")
        return fecha

    def _param_desde(self) -> Any:
        return escalar("desde", "DATE", date.today() - timedelta(days=self.ventana_dias))

    def _filtro(self, solicitud_id: str) -> tuple[str, list[Any]]:
        """Filtro de partición + solicitud. Si la solicitud no existe devuelve ("", [])."""
        fecha = self._fecha(solicitud_id)
        if fecha is None:
            return "", []
        return (f"{_PARTICION_EXACTA} AND solicitud_id = @solicitud_id",
                [escalar("fecha_recepcion", "DATE", fecha), escalar("solicitud_id", "STRING", solicitud_id)])

    def _contenido(self, solicitud_id: str) -> VistaSolicitud | None:
        """Vista con el contenido de la solicitud, leído en una sola consulta la primera vez."""
        with self._mutex:
            vista = self._vistas.obtener(solicitud_id)
            if vista is not None and vista.cargada:
                return vista
            con_solicitud = vista is None or vista.solicitud is None
            escrituras = vista.escrituras if vista is not None else 0
        filtro, parametros = self._filtro(solicitud_id)
        if not filtro:
            return None
        [fila] = self._bq.consultar(self._sql_contenido(filtro, con_solicitud), parametros, "contenido")
        leida = VistaSolicitud(cargada=True, lectura_completa=int(fila["lecturas"] or 0) > 0)
        for f in fila["fragmentos"] or []:
            leida.agregar_fragmento(_indexado(f, self._embeddings.modelo))
        for d in fila["datos"] or []:
            leida.agregar_dato(_dato(d), _como_momento(d["primero"]))
        with self._mutex:
            vista = self._vistas.asegurar(solicitud_id)
            leida.solicitud = vista.solicitud
            if con_solicitud and fila["solicitud"]:
                leida.solicitud = vista.solicitud = Solicitud.model_validate_json(fila["solicitud"])
            if vista.cargada:
                return vista
            if vista.escrituras != escrituras:
                return leida
            vista.fragmentos, vista.datos = leida.fragmentos, leida.datos
            vista.lectura_completa, vista.cargada = leida.lectura_completa, True
            return vista

    def _sql_contenido(self, filtro: str, con_solicitud: bool) -> str:
        solicitud = (f"(SELECT TO_JSON_STRING(datos) FROM {self._tabla(tablas.SOLICITUDES)} WHERE {filtro} LIMIT 1)"  # nosec B608
                     if con_solicitud else "CAST(NULL AS STRING)")
        columnas = ", ".join((*_COLUMNAS_FRAGMENTO, *_COLUMNAS_INDICE))
        return f"""
SELECT {solicitud} AS solicitud,
  ARRAY(SELECT AS STRUCT {columnas} FROM {self._tabla(tablas.FRAGMENTOS)} WHERE {filtro}
        QUALIFY ROW_NUMBER() OVER (PARTITION BY fragmento_id ORDER BY insertado_en DESC) = 1) AS fragmentos,
  ARRAY(SELECT AS STRUCT campo, valor, fragmento_id, documento_nombre, pagina, cita, primero
        FROM (SELECT *, MIN(insertado_en) OVER (PARTITION BY campo, valor, fragmento_id) AS primero
              FROM {self._tabla(tablas.DATOS_EXTRAIDOS)} WHERE {filtro}
              QUALIFY ROW_NUMBER() OVER (PARTITION BY campo, valor, fragmento_id ORDER BY insertado_en DESC) = 1)
        ORDER BY primero) AS datos,
  (SELECT COUNT(1) FROM {self._tabla(tablas.LECTURAS_COMPLETAS)} WHERE {filtro}) AS lecturas
"""  # nosec B608

    def _al_escribir(self, solicitud_id: str) -> VistaSolicitud | None:
        """Vista cargada a la que se aplica una escritura del proceso; si no está cargada, se anota la escritura."""
        vista = self._vistas.obtener(solicitud_id)
        if vista is not None and not vista.cargada:
            vista.escrituras += 1
            return None
        return vista

    # Un MERGE con INSERT y la partición en el ON no la elimina: BigQuery lo rechaza con `require_partition_filter`.
    def _crear_o_actualizar(self, tabla: str, valores: dict[str, str], *, actualizar: dict[str, str] | None = None,
                            condicion: str = "") -> str:
        """Una sola sentencia: inserta la fila de la solicitud si no existe; si existe y cumple la condición, la actualiza."""
        destino = self._tabla(tabla)
        crear = {"solicitud_id": "@solicitud_id", "fecha_recepcion": "@fecha_recepcion", **valores}
        fijar = {**valores, **(actualizar or {})}
        return (f"MERGE {destino} AS T USING (SELECT {', '.join(f'{v} AS {c}' for c, v in crear.items())} "  # nosec B608
                f"FROM (SELECT 1) WHERE NOT EXISTS (SELECT 1 FROM {destino} WHERE {_PARTICION_EXACTA} "
                "AND solicitud_id = @solicitud_id)) AS S ON FALSE "
                f"WHEN NOT MATCHED BY TARGET THEN INSERT ({', '.join(crear)}) VALUES ({', '.join('S.' + c for c in crear)}) "
                f"WHEN NOT MATCHED BY SOURCE AND {_FILA_EXACTA}{condicion} "
                f"THEN UPDATE SET {', '.join(f'{c} = {v}' for c, v in fijar.items())}")

    def guardar_solicitud(self, solicitud: Solicitud) -> None:
        fecha = fecha_particion(solicitud)
        pendiente = any(a.relectura is not None and a.relectura.pendiente for a in solicitud.anexos)
        self._bq.modificar(
            self._crear_o_actualizar(tablas.SOLICITUDES, {"datos": "PARSE_JSON(@datos)",
                                                         "relectura_pendiente": "@relectura_pendiente"}),
            [escalar("solicitud_id", "STRING", solicitud.id), escalar("fecha_recepcion", "DATE", fecha),
             escalar("datos", "STRING", solicitud.model_dump_json()),
             escalar("relectura_pendiente", "BOOL", pendiente)], "guardar_solicitud")
        with self._mutex:
            self._fechas[solicitud.id] = fecha
            self._vistas.asegurar(solicitud.id).solicitud = solicitud.model_copy(deep=True)

    def solicitudes_por_releer(self, limite: int = 20) -> list[str]:
        """Solicitudes con partes sin leer por tiempo pendientes en la ventana, las más antiguas primero."""
        if limite <= 0:
            return []
        filas = self._bq.consultar(
            f"SELECT solicitud_id, fecha_recepcion FROM {self._tabla(tablas.SOLICITUDES)} "  # nosec B608
            f"WHERE {_PARTICION_VENTANA} AND relectura_pendiente "
            "ORDER BY fecha_recepcion, solicitud_id LIMIT @limite",
            [self._param_desde(), escalar("limite", "INT64", limite)], "por_releer")
        return [self._recordar_fecha(f) for f in filas]

    def obtener_solicitud(self, solicitud_id: str) -> Solicitud | None:
        with self._mutex:
            vista = self._vistas.obtener(solicitud_id)
            if vista is not None and vista.solicitud is not None:
                return vista.solicitud.model_copy(deep=True)
        filtro, parametros = self._filtro(solicitud_id)
        if not filtro:
            return None
        filas = self._bq.consultar(
            f"SELECT TO_JSON_STRING(datos) AS datos FROM {self._tabla(tablas.SOLICITUDES)} WHERE {filtro} LIMIT 1",  # nosec B608
            parametros, "solicitud")
        if not filas:
            return None
        solicitud = Solicitud.model_validate_json(filas[0]["datos"])
        with self._mutex:
            self._vistas.asegurar(solicitud_id).solicitud = solicitud
        return solicitud.model_copy(deep=True)

    def filas_de_casos(self, desde: datetime | None) -> list[FilaCaso]:
        """Los casos de la ventana, o solo los que cambiaron desde ese momento."""
        cambio = " AND actualizado_en >= @cambio" if desde else ""
        return self._filas_de_casos(
            _PARTICION_VENTANA, "JOIN", cambio,
            [self._param_desde(), *([escalar("cambio", "TIMESTAMP", desde)] if desde else [])], "bandeja")

    def filas_por_id(self, ids: Sequence[str]) -> list[FilaCaso]:
        if not ids:
            return []
        filtro, parametros = self._filtro_varias(ids)
        return self._filas_de_casos(filtro, "LEFT JOIN", "", parametros, "casos_por_id")

    def _filas_de_casos(self, filtro: str, union: str, cambio: str, parametros: list[Any],
                        consulta: str) -> list[FilaCaso]:
        filas = self._bq.consultar(
            "SELECT TO_JSON_STRING(s.datos) AS solicitud, c.datos AS caso, c.actualizado_en AS actualizado_en, "  # nosec B608
            f"e.solicitud_id IS NOT NULL AS escaneada FROM "
            f"(SELECT solicitud_id, fecha_recepcion, datos FROM {self._tabla(tablas.SOLICITUDES)} WHERE {filtro}) AS s "
            f"{union} (SELECT solicitud_id, fecha_recepcion, actualizado_en, TO_JSON_STRING(datos) AS datos "
            f"FROM {self._tabla(tablas.CASOS)} WHERE {filtro}{cambio}) AS c "
            "ON c.fecha_recepcion = s.fecha_recepcion AND c.solicitud_id = s.solicitud_id "
            "LEFT JOIN (SELECT DISTINCT solicitud_id FROM (SELECT solicitud_id, origen_texto "
            f"FROM {self._tabla(tablas.PAGINAS_LEIDAS)} WHERE {filtro} "
            "QUALIFY ROW_NUMBER() OVER (PARTITION BY solicitud_id, documento_id, pagina ORDER BY insertado_en DESC) = 1) "
            f"WHERE origen_texto IN UNNEST(@origenes)) AS e ON e.solicitud_id = s.solicitud_id",
            [*parametros, arreglo("origenes", "STRING", LECTURAS_DE_IMAGEN)], consulta)
        return [FilaCaso(Solicitud.model_validate_json(f["solicitud"]),
                         Caso.model_validate_json(f["caso"]) if f["caso"] else None, bool(f["escaneada"]),
                         _como_momento(f["actualizado_en"]) if f["actualizado_en"] else None) for f in filas]

    def _filtro_varias(self, ids: Sequence[str]) -> tuple[str, list[Any]]:
        with self._mutex:
            fechas = {self._fechas.get(i) for i in ids}
        particion, parametro = (_PARTICION_VENTANA, self._param_desde()) if None in fechas else \
            ("fecha_recepcion IN UNNEST(@fechas)", arreglo("fechas", "DATE", sorted(fechas)))
        return f"{particion} AND solicitud_id IN UNNEST(@ids)", [parametro, arreglo("ids", "STRING", ids)]

    def fragmentos_de(self, ids: Sequence[str]) -> dict[str, list[Fragmento]]:
        """El texto de cada solicitud, sin lo que solo usa la búsqueda (vectores e índice)."""
        if not ids:
            return {}
        filtro, parametros = self._filtro_varias(ids)
        salida: dict[str, list[Fragmento]] = {}
        for f in self._bq.consultar(
                f"SELECT {', '.join(_COLUMNAS_FRAGMENTO)} FROM {self._tabla(tablas.FRAGMENTOS)} WHERE {filtro} "  # nosec B608
                "QUALIFY ROW_NUMBER() OVER (PARTITION BY solicitud_id, fragmento_id ORDER BY insertado_en DESC) = 1 "
                "ORDER BY orden, insertado_en, fragmento_id", parametros, "fragmentos_por_id"):
            salida.setdefault(f["solicitud_id"], []).append(_fragmento(f))
        return salida

    def guardar_fragmentos(self, fragmentos: list[Fragmento]) -> None:
        unicos = list({f.id: f for f in fragmentos}.values())
        if not unicos:
            return
        fechas = {sid: self._fecha_obligatoria(sid) for sid in {f.solicitud_id for f in unicos}}
        vectores = self._embeddings.vectorizar([f.texto for f in unicos])
        momento = ahora()
        indexados = [FragmentoIndexado(f, momento, compactar(f.texto),
                                       tuple(palabras(f.texto, limite=_MAX_PALABRAS_INDEXADAS)),
                                       np.asarray(v, dtype=np.float32)) for f, v in zip(unicos, vectores, strict=True)]
        filas = [self._fila_fragmento(i, fechas[i.fragmento.solicitud_id]) for i in indexados]
        self._insertar(tablas.FRAGMENTOS, filas, [_huella(f.solicitud_id, f.id, f.texto) for f in unicos])
        with self._mutex:
            for indexado in indexados:
                vista = self._al_escribir(indexado.fragmento.solicitud_id)
                if vista is not None:
                    vista.agregar_fragmento(indexado)
        log.info("kb.bq.fragmentos guardados=%d", len(filas))

    def _fila_fragmento(self, i: FragmentoIndexado, fecha: date) -> dict[str, Any]:
        f = i.fragmento
        return {
            "fragmento_id": f.id, "solicitud_id": f.solicitud_id, "fecha_recepcion": fecha.isoformat(),
            "documento_id": f.documento_id, "documento_nombre": f.documento_nombre,
            "tipo_documento": f.tipo_documento.value, "pagina": f.pagina, "orden": f.orden,
            "tipo": f.tipo.value, "texto": f.texto, "padre_id": f.padre_id, "sospechoso": f.sospechoso,
            "origen_texto": f.origen_texto, "confianza_lectura": f.confianza_lectura,
            "requiere_revision": f.requiere_revision, "texto_compacto": i.texto_compacto,
            "palabras": list(i.palabras), "vector": [float(x) for x in i.vector],
            "modelo_vector": self._embeddings.modelo, "insertado_en": i.insertado_en.isoformat(),
        }

    def fragmentos(self, solicitud_id: str) -> list[Fragmento]:
        vista = self._contenido(solicitud_id)
        with self._mutex:
            return vista.lista_fragmentos() if vista else []

    def obtener_fragmento(self, fragmento_id: str, solicitud_id: str | None = None) -> Fragmento | None:
        if solicitud_id is None:
            # Sin clúster por fragmento_id: leer solo las columnas de ubicación mantiene la ventana bajo el tope de bytes.
            filas = self._bq.consultar(
                f"SELECT solicitud_id, fecha_recepcion FROM {self._tabla(tablas.FRAGMENTOS)} "  # nosec B608
                f"WHERE {_PARTICION_VENTANA} AND fragmento_id = @fragmento_id LIMIT 1",
                [self._param_desde(), escalar("fragmento_id", "STRING", fragmento_id)], "fragmento_ventana")
            if not filas:
                return None
            solicitud_id = self._recordar_fecha(filas[0])
        return self.por_ids(solicitud_id, [fragmento_id]).get(fragmento_id)

    def buscar(self, solicitud_id: str, consulta: str, k: int = 8) -> list[Fragmento]:
        """Búsqueda híbrida y correctiva limitada a la solicitud (ver ``recuperacion``)."""
        return self.recuperador.buscar(solicitud_id, consulta, k)

    def candidatos(self, solicitud_id: str, consulta: ConsultaPreparada, vector: list[float],
                   limite: int, similitud_minima: float) -> Candidatos:
        vista = self._contenido(solicitud_id)
        if vista is None:
            return Candidatos()
        with self._mutex:
            return vista.candidatos(consulta, vector, limite, similitud_minima)

    def por_ids(self, solicitud_id: str, ids: Sequence[str]) -> dict[str, Fragmento]:
        vista = self._contenido(solicitud_id) if ids else None
        with self._mutex:
            return vista.por_ids(list(ids)) if vista else {}

    def primeros(self, solicitud_id: str, limite: int) -> list[Fragmento]:
        return self.fragmentos(solicitud_id)[:max(limite, 0)]

    def guardar_datos(self, solicitud_id: str, datos: list[DatoExtraido]) -> None:
        """Solo agrega; la lectura deduplica por campo + valor + fragmento (gana la última versión)."""
        unicos = list({(d.campo, d.valor, d.evidencia.fragmento_id): d for d in datos}.values())
        if not unicos:
            return
        fecha = self._fecha_obligatoria(solicitud_id).isoformat()
        momento = ahora()
        filas = [_fila_dato(solicitud_id, fecha, d, momento.isoformat()) for d in unicos]
        self._insertar(tablas.DATOS_EXTRAIDOS, filas, [_huella(solicitud_id, d.model_dump_json()) for d in unicos])
        with self._mutex:
            vista = self._al_escribir(solicitud_id)
            if vista is not None:
                for dato in unicos:
                    vista.agregar_dato(_dato_p1(dato), momento)

    def datos(self, solicitud_id: str) -> list[DatoExtraido]:
        vista = self._contenido(solicitud_id)
        with self._mutex:
            return vista.lista_datos() if vista else []

    def lectura_completa(self, solicitud_id: str) -> bool:
        vista = self._contenido(solicitud_id)
        return bool(vista and vista.lectura_completa)

    def marcar_lectura_completa(self, solicitud_id: str) -> None:
        fila = {"solicitud_id": solicitud_id, "fecha_recepcion": self._fecha_obligatoria(solicitud_id).isoformat()}
        self._insertar(tablas.LECTURAS_COMPLETAS, [fila], [_huella(solicitud_id, "lectura")])
        with self._mutex:
            vista = self._al_escribir(solicitud_id)
            if vista is not None:
                vista.lectura_completa = True

    def guardar_caso(self, caso: Caso) -> None:
        self._merge_caso(caso, None)

    def obtener_caso(self, solicitud_id: str) -> Caso | None:
        with self._mutex:
            guardado = self._casos.get(solicitud_id)
        if guardado is not None:
            return Caso.model_validate_json(guardado)
        filtro, parametros = self._filtro(solicitud_id)
        if not filtro:
            return None
        filas = self._bq.consultar(
            f"SELECT TO_JSON_STRING(datos) AS datos FROM {self._tabla(tablas.CASOS)} WHERE {filtro} LIMIT 1",  # nosec B608
            parametros, "caso")
        return Caso.model_validate_json(filas[0]["datos"]) if filas else None

    def actualizar_caso(self, caso: Caso, version_esperada: int) -> bool:
        """MERGE condicionado a la versión guardada; con versión 0 también crea el caso si no existe."""
        return self._merge_caso(caso, version_esperada) == 1

    def _merge_caso(self, caso: Caso, version_esperada: int | None) -> int:
        """Escribe el caso y sus columnas de cola materializadas."""
        fecha = self._fecha_obligatoria(caso.solicitud_id)
        condicion = "" if version_esperada is None \
            else " AND COALESCE(LAX_INT64(T.datos.version), 0) = @version_esperada"
        valores = {c: "PARSE_JSON(@datos)" if c == "datos" else f"@{c}" for c in _COLUMNAS_CASO[2:]}
        valores["actualizado_en"] = "CURRENT_TIMESTAMP()"
        if version_esperada in (None, 0):
            sql = self._crear_o_actualizar(tablas.CASOS, valores, condicion=condicion)
        else:
            sql = (f"UPDATE {self._tabla(tablas.CASOS)} AS T "  # nosec B608
                   f"SET {', '.join(f'{c} = {v}' for c, v in valores.items())} WHERE {_FILA_EXACTA}{condicion}")
        c, r = caso.conciliacion, caso.radicacion
        datos = caso.model_dump_json()
        parametros = [
            escalar("solicitud_id", "STRING", caso.solicitud_id),
            escalar("fecha_recepcion", "DATE", fecha),
            escalar("estado", "STRING", caso.estado.value),
            escalar("datos", "STRING", datos),
            escalar("lectura_evaluada", "INT64", caso.lectura_evaluada),
            escalar("conciliacion", "STRING", c.estado.value if c else None),
            escalar("proxima_conciliacion", "TIMESTAMP", c.proxima_consulta if c else None),
            escalar("adjuntos_pendientes", "INT64", len(r.adjuntos_pendientes) if r else 0),
            escalar("formulario_enviado", "BOOL", caso.formulario_enviado_en is not None),
            escalar("numero_radicado", "STRING", _numero_radicado(caso)),
            escalar("proximo_envio_formulario", "TIMESTAMP",
                    caso.proximo_envio_formulario if caso.formulario_enviado_en is None else None),
            escalar("huella_documento", "STRING", self.huella_documento(documento_conciliacion(caso))),
        ]
        if version_esperada is not None:
            parametros.append(escalar("version_esperada", "INT64", version_esperada))
        with self._mutex:
            self._casos.pop(caso.solicitud_id, None)
        afectadas = self._bq.modificar(sql, parametros, "guardar_caso")
        if afectadas == 1:
            with self._mutex:
                self._casos[caso.solicitud_id] = datos
                while len(self._casos) > MAX_CASOS_EN_MEMORIA:
                    self._casos.popitem(last=False)
            if self.al_guardar_caso is not None:
                self.al_guardar_caso(caso)
        return afectadas

    def huella_documento(self, documento: str | None) -> str | None:
        clave = clave_documento_conciliacion(documento)
        if not clave:
            return None
        if self._llave is None:
            raise RuntimeError("falta la llave de seudonimización (RAD_LLAVE_SEUDONIMO)")
        return hmac.new(self._llave, clave.encode("utf-8"), hashlib.sha256).hexdigest()

    def recalcular_huellas(self) -> int:
        filas = self._bq.consultar(
            f"SELECT solicitud_id, fecha_recepcion, TO_JSON_STRING(datos) AS datos FROM {self._tabla(tablas.CASOS)} "  # nosec B608
            f"WHERE {_PARTICION_VENTANA} AND conciliacion = @pendiente",
            [self._param_desde(), escalar("pendiente", "STRING", EstadoConciliacion.PENDIENTE.value)],
            "huellas_pendientes")
        huellas = [(f["solicitud_id"], _como_fecha(f["fecha_recepcion"]),
                    self.huella_documento(documento_conciliacion(Caso.model_validate_json(f["datos"]))))
                   for f in filas]
        huellas = [h for h in huellas if h[2]]
        for inicio in range(0, len(huellas), _LOTE_HUELLAS):
            lote = huellas[inicio:inicio + _LOTE_HUELLAS]
            self._bq.modificar(
                f"UPDATE {self._tabla(tablas.CASOS)} AS T SET huella_documento = S.huella "  # nosec B608
                "FROM (SELECT id AS solicitud_id, @huellas[OFFSET(i)] AS huella "
                "FROM UNNEST(@ids) AS id WITH OFFSET AS i) AS S "
                "WHERE T.fecha_recepcion IN UNNEST(@fechas) AND T.solicitud_id = S.solicitud_id",
                [arreglo("ids", "STRING", [h[0] for h in lote]), arreglo("huellas", "STRING", [h[2] for h in lote]),
                 arreglo("fechas", "DATE", sorted({h[1] for h in lote}))], "huellas_pendientes")
        with self._mutex:
            self._casos.clear()
        return len(huellas)

    def casos_por_estado(self, estados: Sequence[EstadoSolicitud], limite: int = 100, *,
                         filtro: FiltroCaso | None = None) -> list[Caso]:
        """Casos en los estados indicados dentro de la ventana de particiones, los más antiguos sin cambios primero."""
        if not estados or limite <= 0:
            return []
        adicional = _FILTROS[FiltroCaso(filtro)] if filtro else ""
        valores = [EstadoSolicitud(e).value for e in estados]
        listados = self._bq.consultar(
            f"SELECT solicitud_id, fecha_recepcion FROM {self._tabla(tablas.CASOS)} "  # nosec B608
            f"WHERE {_PARTICION_VENTANA} AND estado IN UNNEST(@estados){adicional} "
            "ORDER BY actualizado_en, solicitud_id LIMIT @limite",
            [self._param_desde(), arreglo("estados", "STRING", valores), escalar("limite", "INT64", limite)],
            "casos_por_estado")
        ids = [self._recordar_fecha(f) for f in listados]
        if not ids:
            return []
        with self._mutex:
            fechas = sorted({self._fechas[i] for i in ids})
        filas = self._bq.consultar(
            f"SELECT TO_JSON_STRING(datos) AS datos FROM {self._tabla(tablas.CASOS)} "  # nosec B608
            "WHERE fecha_recepcion IN UNNEST(@fechas) AND solicitud_id IN UNNEST(@ids) "
            "AND estado IN UNNEST(@estados)",
            [arreglo("fechas", "DATE", fechas), arreglo("ids", "STRING", ids), arreglo("estados", "STRING", valores)],
            "casos_listados")
        por_id = {c.solicitud_id: c for c in (Caso.model_validate_json(f["datos"]) for f in filas)}
        return [por_id[i] for i in ids if i in por_id]

    def casos_por_conciliar(self, hasta: datetime, limite: int = 100) -> list[str]:
        """Solo lee columnas de estado; el caso se obtiene luego por partición y solicitud."""
        if limite <= 0:
            return []
        filas = self._bq.consultar(
            f"SELECT solicitud_id, fecha_recepcion FROM {self._tabla(tablas.CASOS)} "  # nosec B608
            f"WHERE {_PARTICION_VENTANA} AND conciliacion = @pendiente AND proxima_conciliacion <= @hasta "
            "ORDER BY proxima_conciliacion, solicitud_id LIMIT @limite",
            [self._param_desde(), escalar("pendiente", "STRING", EstadoConciliacion.PENDIENTE.value),
             escalar("hasta", "TIMESTAMP", hasta), escalar("limite", "INT64", limite)], "casos_por_conciliar")
        return [self._recordar_fecha(f) for f in filas]

    def solicitudes_por_radicado(self, numeros: Sequence[str]) -> dict[str, str]:
        """Solo lee la columna materializada del número dentro de la ventana de particiones."""
        if not numeros:
            return {}
        filas = self._bq.consultar(
            f"SELECT numero_radicado, solicitud_id FROM {self._tabla(tablas.CASOS)} "  # nosec B608
            f"WHERE {_PARTICION_VENTANA} AND numero_radicado IN UNNEST(@numeros) ORDER BY solicitud_id",
            [self._param_desde(), arreglo("numeros", "STRING", list(numeros))], "radicados_asociados")
        return {f["numero_radicado"]: f["solicitud_id"] for f in reversed(filas)}

    def conciliaciones_pendientes_por_documento(self, documento: str, desde: date, hasta: date) -> list[str]:
        """Solo lee columnas de estado: conciliación pendiente y la huella del documento, en [desde, hasta]."""
        huella = self.huella_documento(documento)
        if huella is None:
            return []
        filas = self._bq.consultar(
            f"SELECT solicitud_id, fecha_recepcion FROM {self._tabla(tablas.CASOS)} "  # nosec B608
            "WHERE fecha_recepcion BETWEEN @desde AND @hasta AND conciliacion = @pendiente "
            "AND huella_documento = @huella ORDER BY solicitud_id",
            [escalar("desde", "DATE", desde), escalar("hasta", "DATE", hasta),
             escalar("pendiente", "STRING", EstadoConciliacion.PENDIENTE.value), escalar("huella", "STRING", huella)],
            "pendientes_por_documento")
        return [self._recordar_fecha(f) for f in filas]

    def adquirir_candado(self, job: str, corrida_id: str, ttl_s: float) -> bool:
        """Toma el candado si venció o ya es de la corrida (solo actualiza la fila del job)."""
        sql = (f"UPDATE {self._tabla(tablas.CANDADOS_CORRIDA)} SET corrida_id = @corrida_id, "  # nosec B608
               "vence_en = TIMESTAMP_ADD(CURRENT_TIMESTAMP(), INTERVAL @ttl_ms MILLISECOND), "
               "actualizado_en = CURRENT_TIMESTAMP() "
               "WHERE job = @job AND (vence_en <= CURRENT_TIMESTAMP() OR corrida_id = @corrida_id)")
        afectadas = self._dml_candado(sql, job, corrida_id, ttl_s)
        if afectadas is None or afectadas > 0:
            return bool(afectadas)
        filas = self._bq.consultar(
            f"SELECT corrida_id, vence_en, actualizado_en FROM {self._tabla(tablas.CANDADOS_CORRIDA)} "  # nosec B608
            "WHERE job = @job",
            [escalar("job", "STRING", job)], "candado")
        if not filas:
            raise CandadoNoInicializado(f"candados_corrida no tiene la fila del job {job}: ejecutar la carga inicial "
                                        "de infra/bigquery/esquema.sql")
        log.info("kb.bq.candado ocupado job=%s corrida=%s desde=%s vence=%s", job, filas[0]["corrida_id"],
                 filas[0]["actualizado_en"], filas[0]["vence_en"])
        return False

    def renovar_candado(self, job: str, corrida_id: str, ttl_s: float) -> bool:
        sql = (f"UPDATE {self._tabla(tablas.CANDADOS_CORRIDA)} SET "  # nosec B608
               "vence_en = TIMESTAMP_ADD(CURRENT_TIMESTAMP(), INTERVAL @ttl_ms MILLISECOND), "
               "actualizado_en = CURRENT_TIMESTAMP() WHERE job = @job AND corrida_id = @corrida_id")
        return bool(self._dml_candado(sql, job, corrida_id, ttl_s))

    def liberar_candado(self, job: str, corrida_id: str) -> None:
        self._bq.modificar(
            f"UPDATE {self._tabla(tablas.CANDADOS_CORRIDA)} SET vence_en = CURRENT_TIMESTAMP(), "  # nosec B608
            "actualizado_en = CURRENT_TIMESTAMP() WHERE job = @job AND corrida_id = @corrida_id",
            [escalar("job", "STRING", job), escalar("corrida_id", "STRING", corrida_id)], "candado")

    def _dml_candado(self, sql: str, job: str, corrida_id: str, ttl_s: float) -> int | None:
        """Filas afectadas; None si perdió una escritura concurrente sobre la tabla."""
        if ttl_s <= 0:
            raise ValueError("el vencimiento del candado debe ser positivo")
        try:
            return self._bq.modificar(sql, [
                escalar("job", "STRING", job), escalar("corrida_id", "STRING", corrida_id),
                escalar("ttl_ms", "INT64", round(ttl_s * 1000))], "candado", reintentar_conflicto=False)
        except Exception as error:
            if _CONFLICTO_CONCURRENTE in str(error).casefold():
                log.info("kb.bq.candado escritura concurrente job=%s", job)
                return None
            raise

    def marcar_lista(self, solicitud_id: str) -> None:
        self._marcar(solicitud_id)

    def marcar_lectura_nueva(self, solicitud_id: str) -> None:
        self._marcar(solicitud_id)

    def _marcar(self, solicitud_id: str) -> None:
        self._bq.modificar(
            self._crear_o_actualizar(tablas.COLA_ANALISIS, {"lectura_version": "1", "actualizado_en": "CURRENT_TIMESTAMP()"},
                                     actualizar={"lectura_version": "T.lectura_version + 1"}),
            [escalar("solicitud_id", "STRING", solicitud_id),
             escalar("fecha_recepcion", "DATE", self._fecha_obligatoria(solicitud_id))], "cola")

    def solicitudes_por_analizar(self, limite: int = 50) -> list[PendienteAnalisis]:
        if limite <= 0:
            return []
        filas = self._bq.consultar(
            f"SELECT q.solicitud_id, q.fecha_recepcion, q.lectura_version FROM {self._tabla(tablas.COLA_ANALISIS)} AS q "  # nosec B608
            f"LEFT JOIN (SELECT solicitud_id, fecha_recepcion, lectura_evaluada FROM {self._tabla(tablas.CASOS)} "
            f"WHERE {_PARTICION_VENTANA}) AS c "
            "ON c.fecha_recepcion = q.fecha_recepcion AND c.solicitud_id = q.solicitud_id "
            f"WHERE q.{_PARTICION_VENTANA} "
            "AND (c.solicitud_id IS NULL OR COALESCE(c.lectura_evaluada, 0) < q.lectura_version) "
            "ORDER BY q.actualizado_en, q.solicitud_id LIMIT @limite",
            [self._param_desde(), escalar("limite", "INT64", limite)], "cola")
        pendientes = [PendienteAnalisis(self._recordar_fecha(f), int(f["lectura_version"])) for f in filas]
        # Otra instancia del servicio pudo escribir lectura nueva: lo que se analiza se lee de la tabla, no de memoria.
        for pendiente in pendientes:
            self.olvidar(pendiente.solicitud_id)
        return pendientes

    def olvidar(self, solicitud_id: str) -> None:
        with self._mutex:
            self._vistas.descartar(solicitud_id)
            self._casos.pop(solicitud_id, None)

    def _recordar_fecha(self, fila: Any) -> str:
        """Guarda la partición de la solicitud listada: las lecturas siguientes no la vuelven a buscar."""
        with self._mutex:
            self._fechas[fila["solicitud_id"]] = _como_fecha(fila["fecha_recepcion"])
        return fila["solicitud_id"]

    def registrar_referencias(self, solicitud_id: str, referencias: Mapping[str, str]) -> dict[str, list[str]]:
        """Solo agrega. Devuelve, por capa, las solicitudes con la misma huella registradas antes (por momento e id)."""
        if not referencias:
            return {}
        momento = ahora()
        filas = [{"huella": h, "solicitud_id": solicitud_id, "fecha_registro": momento.date().isoformat(),
                  "registrado_en": momento.isoformat()} for h in referencias.values()]
        self._insertar(tablas.REFERENCIAS_RECEPCION, filas,
                       [_huella("referencia", h, solicitud_id) for h in referencias.values()])
        ordenadas = self._solicitudes_por_huella(list(referencias.values()))
        resultado: dict[str, list[str]] = {}
        for capa, huella in referencias.items():
            lista = ordenadas.get(huella, [])
            anteriores = lista[:lista.index(solicitud_id)] if solicitud_id in lista else lista
            if anteriores:
                resultado[capa] = anteriores[:MAX_REFERENCIAS]
        return resultado

    def buscar_referencias(self, referencias: Mapping[str, str]) -> dict[str, list[str]]:
        if not referencias:
            return {}
        ordenadas = self._solicitudes_por_huella(list(referencias.values()))
        return {capa: ordenadas[h][:MAX_REFERENCIAS] for capa, h in referencias.items() if ordenadas.get(h)}

    def _solicitudes_por_huella(self, huellas: list[str]) -> dict[str, list[str]]:
        filas = self._bq.consultar(
            f"SELECT huella, solicitud_id FROM {self._tabla(tablas.REFERENCIAS_RECEPCION)} "  # nosec B608
            "WHERE fecha_registro >= @desde AND huella IN UNNEST(@huellas) "
            "QUALIFY ROW_NUMBER() OVER (PARTITION BY huella, solicitud_id ORDER BY registrado_en) = 1 "
            "ORDER BY huella, registrado_en, solicitud_id",
            [self._param_desde(), arreglo("huellas", "STRING", huellas)], "referencias")
        resultado: dict[str, list[str]] = {}
        for fila in filas:
            resultado.setdefault(fila["huella"], []).append(fila["solicitud_id"])
        return resultado

    def leer_verificaciones(self, huellas: Sequence[str], desde: datetime) -> dict[str, dict]:
        """Resultado más reciente de cada huella consultado desde `desde`, en una consulta acotada a sus particiones."""
        if not huellas:
            return {}
        filas = self._bq.consultar(
            f"SELECT huella, TO_JSON_STRING(datos) AS datos FROM {self._tabla(tablas.VERIFICACIONES_EXTERNAS)} "  # nosec B608
            "WHERE fecha_consulta >= @fecha_desde AND consultado_en >= @desde AND huella IN UNNEST(@huellas) "
            "QUALIFY ROW_NUMBER() OVER (PARTITION BY huella ORDER BY consultado_en DESC) = 1",
            [escalar("fecha_desde", "DATE", desde.astimezone(timezone.utc).date()),
             escalar("desde", "TIMESTAMP", desde), arreglo("huellas", "STRING", sorted(set(huellas)))],
            "verificaciones")
        return {f["huella"]: json.loads(f["datos"]) for f in filas}

    def guardar_verificaciones(self, registros: Mapping[str, dict]) -> None:
        """Solo agrega: la lectura toma la consulta más reciente de cada huella."""
        momento = ahora()
        filas = [{"huella": h, "fecha_consulta": momento.date().isoformat(), "consultado_en": momento.isoformat(),
                  "datos": json.dumps(d, ensure_ascii=False, sort_keys=True)} for h, d in registros.items()]
        self._insertar(tablas.VERIFICACIONES_EXTERNAS, filas,
                       [_huella("verificacion", h, momento.isoformat()) for h in registros])

    def guardar_paginas(self, solicitud_id: str, paginas: list[LecturaPagina]) -> None:
        """Solo agrega: la lectura toma la fila más reciente de cada documento y página."""
        if not paginas:
            return
        fecha = self._fecha_obligatoria(solicitud_id).isoformat()
        momento = ahora().isoformat()
        filas = [{"solicitud_id": solicitud_id, "fecha_recepcion": fecha,
                  **{c: getattr(p, c) for c in _COLUMNAS_PAGINA}, "insertado_en": momento} for p in paginas]
        self._insertar(tablas.PAGINAS_LEIDAS, filas,
                       [_huella(solicitud_id, p.model_dump_json(), momento) for p in paginas])

    def paginas_leidas(self, solicitud_id: str) -> list[LecturaPagina]:
        filtro, parametros = self._filtro(solicitud_id)
        if not filtro:
            return []
        filas = self._bq.consultar(
            f"SELECT {', '.join(_COLUMNAS_PAGINA)} FROM {self._tabla(tablas.PAGINAS_LEIDAS)} "  # nosec B608
            f"WHERE {filtro} "
            "QUALIFY ROW_NUMBER() OVER (PARTITION BY documento_id, pagina ORDER BY insertado_en DESC) = 1 "
            "ORDER BY documento_id, pagina",
            parametros, "paginas_leidas")
        return [LecturaPagina(**{c: f[c] for c in _COLUMNAS_PAGINA}) for f in filas]


def fecha_particion(solicitud: Solicitud) -> date:
    """Partición de la solicitud: fecha (UTC) de recepción en el canal."""
    recibido = solicitud.recibido_en
    return (recibido.astimezone(timezone.utc) if recibido.tzinfo else recibido).date()


def _como_fecha(valor: Any) -> date:
    return valor if isinstance(valor, date) else date.fromisoformat(str(valor))


def _como_momento(valor: Any) -> datetime:
    return valor if isinstance(valor, datetime) else datetime.fromisoformat(str(valor))


def _numero_radicado(caso: Caso) -> str | None:
    """Radicado asociado al caso: el conciliado o, si no hay, el de una radicación exitosa."""
    c, r = caso.conciliacion, caso.radicacion
    if c is not None and c.numero_radicado:
        return c.numero_radicado
    return r.numero_radicado if r is not None and r.exitoso else None


def _huella(*partes: str) -> str:
    """Id de fila para la deduplicación de BigQuery (best effort, sin datos en claro)."""
    return hashlib.sha256(json.dumps(partes, ensure_ascii=False).encode("utf-8")).hexdigest()


def _fragmento(fila: Any) -> Fragmento:
    return Fragmento(
        id=fila["fragmento_id"], solicitud_id=fila["solicitud_id"], documento_id=fila["documento_id"],
        documento_nombre=fila["documento_nombre"], tipo_documento=fila["tipo_documento"],
        pagina=fila["pagina"], orden=fila["orden"], tipo=fila["tipo"], texto=fila["texto"],
        padre_id=fila["padre_id"], sospechoso=bool(fila["sospechoso"]),
        origen_texto=fila.get("origen_texto"), confianza_lectura=fila.get("confianza_lectura"),
        requiere_revision=bool(fila.get("requiere_revision")),
    )


def _indexado(fila: Any, modelo: str) -> FragmentoIndexado:
    # Un vector de otro modelo no es comparable: el fragmento queda solo para la búsqueda por palabras.
    vector = fila["vector"] if fila["modelo_vector"] == modelo else None
    return FragmentoIndexado(_fragmento(fila), _como_momento(fila["insertado_en"]), fila["texto_compacto"] or "",
                             tuple(fila["palabras"] or ()), np.asarray(vector or (), dtype=np.float32))


def _fila_dato(solicitud_id: str, fecha: str, dato: DatoExtraido, momento: str) -> dict[str, Any]:
    return {
        "solicitud_id": solicitud_id, "fecha_recepcion": fecha, "campo": dato.campo, "valor": dato.valor,
        "fragmento_id": dato.evidencia.fragmento_id, "documento_nombre": dato.evidencia.documento_nombre,
        "pagina": dato.evidencia.pagina, "cita": dato.evidencia.cita, "insertado_en": momento,
    }


def _dato_p1(dato: DatoExtraido) -> DatoExtraido:
    return dato.model_copy(update={"metodo": METODO_P1, "verificado": True})


def _dato(fila: Any) -> DatoExtraido:
    evidencia = Evidencia(fragmento_id=fila["fragmento_id"], documento_nombre=fila["documento_nombre"],
                          pagina=fila["pagina"], cita=fila["cita"])
    return DatoExtraido(campo=fila["campo"], valor=fila["valor"], evidencia=evidencia, metodo=METODO_P1,
                        verificado=True)
