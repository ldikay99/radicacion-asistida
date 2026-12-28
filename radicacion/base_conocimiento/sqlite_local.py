"""Base de conocimiento local en SQLite (FTS5 + vectores float32 en BLOB)."""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from radicacion.base_conocimiento.recuperacion import Candidatos, RecuperadorHibrido, Ranking
from radicacion.base_conocimiento.texto import ConsultaPreparada, compactar, indexable
from radicacion.campos.sgdea import clave_documento_conciliacion, documento_conciliacion
from radicacion.dominio.modelos import (
    LECTURAS_DE_IMAGEN,
    Caso,
    DatoExtraido,
    EstadoConciliacion,
    EstadoSolicitud,
    Fragmento,
    LecturaPagina,
    Solicitud,
    ahora,
)
from radicacion.puertos import CandadoNoInicializado, Embeddings, FilaCaso, FiltroCaso, PendienteAnalisis

log = logging.getLogger(__name__)
MAX_REFERENCIAS = 5
VERSION_ESQUEMA = 2
JOBS = ("p1", "p2")
_NUNCA = "1970-01-01T00:00:00.000000+00:00"

_ESQUEMA = """
CREATE TABLE IF NOT EXISTS solicitudes (
    id TEXT PRIMARY KEY,
    datos TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS fragmentos (
    secuencia INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    solicitud_id TEXT NOT NULL,
    orden INTEGER NOT NULL,
    padre_id TEXT,
    texto_compacto TEXT NOT NULL,
    datos TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_fragmentos_solicitud ON fragmentos (solicitud_id, orden, secuencia);
CREATE VIRTUAL TABLE IF NOT EXISTS fragmentos_fts USING fts5(
    texto, tokenize = 'unicode61 remove_diacritics 2'
);
CREATE TABLE IF NOT EXISTS vectores (
    fragmento_id TEXT PRIMARY KEY,
    solicitud_id TEXT NOT NULL,
    dimension INTEGER NOT NULL,
    vector BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_vectores_solicitud ON vectores (solicitud_id);
CREATE TABLE IF NOT EXISTS datos_extraidos (
    secuencia INTEGER PRIMARY KEY AUTOINCREMENT,
    solicitud_id TEXT NOT NULL,
    campo TEXT NOT NULL,
    valor TEXT NOT NULL,
    fragmento_id TEXT NOT NULL,
    datos TEXT NOT NULL,
    UNIQUE (solicitud_id, campo, valor, fragmento_id)
);
CREATE TABLE IF NOT EXISTS casos (
    solicitud_id TEXT PRIMARY KEY,
    datos TEXT NOT NULL,
    actualizado_en TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS lecturas_completas (
    solicitud_id TEXT PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS referencias_recepcion (
    secuencia INTEGER PRIMARY KEY AUTOINCREMENT,
    huella TEXT NOT NULL,
    solicitud_id TEXT NOT NULL,
    registrado_en TEXT NOT NULL,
    UNIQUE (huella, solicitud_id)
);
CREATE INDEX IF NOT EXISTS ix_referencias_huella ON referencias_recepcion (huella, secuencia);
CREATE TABLE IF NOT EXISTS cola_analisis (
    solicitud_id TEXT PRIMARY KEY,
    lectura_version INTEGER NOT NULL,
    actualizado_en TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS candados_corrida (
    job TEXT PRIMARY KEY,
    corrida_id TEXT NOT NULL,
    vence_en TEXT NOT NULL,
    actualizado_en TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS verificaciones_externas (
    secuencia INTEGER PRIMARY KEY AUTOINCREMENT,
    huella TEXT NOT NULL,
    datos TEXT NOT NULL,
    consultado_en TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_verificaciones_huella ON verificaciones_externas (huella, consultado_en);
CREATE TABLE IF NOT EXISTS paginas_leidas (
    secuencia INTEGER PRIMARY KEY AUTOINCREMENT,
    solicitud_id TEXT NOT NULL,
    documento_id TEXT NOT NULL,
    documento_nombre TEXT NOT NULL,
    pagina INTEGER,
    total_paginas INTEGER,
    origen_texto TEXT NOT NULL,
    estado TEXT NOT NULL,
    motivo TEXT,
    confianza_lectura REAL,
    requiere_revision INTEGER NOT NULL,
    giro INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_paginas_leidas_solicitud ON paginas_leidas (solicitud_id, documento_id, pagina);
"""
_COLUMNAS_PAGINA = ("documento_id", "documento_nombre", "pagina", "total_paginas", "origen_texto", "estado", "motivo",
                    "confianza_lectura", "requiere_revision", "giro")
_FILTROS = {
    FiltroCaso.ADJUNTOS_PENDIENTES: " AND json_array_length(datos, '$.radicacion.adjuntos_pendientes') > 0",
    FiltroCaso.FORMULARIO_SIN_ENVIAR: " AND json_extract(datos, '$.formulario_enviado_en') IS NULL "
                                      "AND julianday(json_extract(datos, '$.proximo_envio_formulario')) <= "
                                      "julianday('now')",
}


class BaseLocalDesactualizada(RuntimeError):
    """La base local se creó con una versión anterior del esquema: se borra y se vuelve a crear."""


class BaseConocimientoSQLite:
    """Base de conocimiento local. ``ruta_db`` puede ser un archivo o ``":memory:"``."""

    def __init__(self, ruta_db: str | Path, embeddings: Embeddings, *,
                 similitud_minima: float = 0.15, umbral_semantico: float = 0.35) -> None:
        self._embeddings = embeddings
        self._lock = threading.RLock()
        self.al_guardar_caso: Callable[[Caso], None] | None = None
        ruta = str(ruta_db)
        if ruta != ":memory:":
            Path(ruta).parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(ruta, check_same_thread=False, timeout=30)
        self._configurar(en_disco=ruta != ":memory:")
        self.recuperador = RecuperadorHibrido(self, embeddings, similitud_minima=similitud_minima,
                                              umbral_semantico=umbral_semantico)

    def _configurar(self, en_disco: bool) -> None:
        with self._lock:
            if en_disco:
                self._con.execute("PRAGMA journal_mode=WAL")
                self._con.execute("PRAGMA synchronous=NORMAL")
            version = self._con.execute("PRAGMA user_version").fetchone()[0]
            existe = self._con.execute("SELECT 1 FROM sqlite_master WHERE name = 'solicitudes'").fetchone()
            if existe and version != VERSION_ESQUEMA:
                raise BaseLocalDesactualizada("la base local es de una versión anterior del esquema: borrar el archivo "
                                              "de la base de conocimiento local (.datos/conocimiento.db)")
            self._con.executescript(_ESQUEMA)
            self._con.executemany("INSERT OR IGNORE INTO candados_corrida (job, corrida_id, vence_en, actualizado_en) "
                                  "VALUES (?, '', ?, ?)", [(j, _NUNCA, _momento()) for j in JOBS])
            self._con.execute(f"PRAGMA user_version = {VERSION_ESQUEMA}")
            self._con.commit()

    @contextmanager
    def _transaccion(self) -> Iterator[sqlite3.Connection]:
        with self._lock, self._con:
            yield self._con

    def _consultar(self, sql: str, parametros: Sequence[object] = ()) -> list[tuple]:
        with self._lock:
            return self._con.execute(sql, tuple(parametros)).fetchall()

    def cerrar(self) -> None:
        with self._lock:
            self._con.close()

    def guardar_solicitud(self, solicitud: Solicitud) -> None:
        with self._transaccion() as con:
            con.execute(
                "INSERT INTO solicitudes (id, datos) VALUES (?, ?) ON CONFLICT(id) DO UPDATE SET datos = excluded.datos",
                (solicitud.id, solicitud.model_dump_json()),
            )

    def obtener_solicitud(self, solicitud_id: str) -> Solicitud | None:
        filas = self._consultar("SELECT datos FROM solicitudes WHERE id = ?", (solicitud_id,))
        return Solicitud.model_validate_json(filas[0][0]) if filas else None

    def filas_de_casos(self, desde: datetime | None) -> list[FilaCaso]:
        filas = self._consultar("SELECT solicitud_id FROM casos WHERE actualizado_en >= ?",
                                (desde.isoformat() if desde else "",))
        return [f for f in self.filas_por_id([f[0] for f in filas]) if f.caso is not None]

    def filas_por_id(self, ids: Sequence[str]) -> list[FilaCaso]:
        salida = []
        for i in ids:
            for datos, caso, momento in self._consultar(
                    "SELECT s.datos, c.datos, c.actualizado_en FROM solicitudes s LEFT JOIN casos c "
                    "ON c.solicitud_id = s.id WHERE s.id = ?", (i,)):
                salida.append(FilaCaso(
                    Solicitud.model_validate_json(datos), Caso.model_validate_json(caso) if caso else None,
                    any(p.origen_texto in LECTURAS_DE_IMAGEN for p in self.paginas_leidas(i)),
                    datetime.fromisoformat(momento) if momento else None))
        return salida

    def fragmentos_de(self, ids: Sequence[str]) -> dict[str, list[Fragmento]]:
        return {i: self.fragmentos(i) for i in ids}

    def _avisar(self, caso: Caso) -> None:
        if self.al_guardar_caso is not None:
            self.al_guardar_caso(caso)

    def solicitudes_por_releer(self, limite: int = 20) -> list[str]:
        """Solicitudes con algún anexo con partes sin leer por tiempo pendientes, las más antiguas primero."""
        if limite <= 0:
            return []
        filas = self._consultar(
            "SELECT s.id FROM solicitudes AS s WHERE EXISTS (SELECT 1 FROM json_each(s.datos, '$.anexos') AS a "
            "WHERE json_extract(a.value, '$.relectura.pendiente') = 1) "
            "ORDER BY json_extract(s.datos, '$.recibido_en'), s.id LIMIT ?", (limite,))
        return [f[0] for f in filas]

    def guardar_fragmentos(self, fragmentos: list[Fragmento]) -> None:
        """Guarda (o actualiza) fragmentos y calcula sus embeddings. Un id no puede cambiar de solicitud."""
        if not fragmentos:
            return
        unicos = list({f.id: f for f in fragmentos}.values())
        vectores = self._embeddings.vectorizar([f.texto for f in unicos])
        with self._transaccion() as con:
            self._validar_pertenencia(con, unicos)
            for fragmento, vector in zip(unicos, vectores, strict=True):
                self._escribir_fragmento(con, fragmento, vector)
        log.info("kb.fragmentos guardados=%d", len(unicos))

    @staticmethod
    def _validar_pertenencia(con: sqlite3.Connection, fragmentos: Sequence[Fragmento]) -> None:
        for fragmento in fragmentos:
            fila = con.execute("SELECT solicitud_id FROM fragmentos WHERE id = ?", (fragmento.id,)).fetchone()
            if fila and fila[0] != fragmento.solicitud_id:
                raise ValueError(f"el fragmento {fragmento.id} ya pertenece a otra solicitud")

    def _escribir_fragmento(self, con: sqlite3.Connection, fragmento: Fragmento, vector: list[float]) -> None:
        con.execute(
            "INSERT INTO fragmentos (id, solicitud_id, orden, padre_id, texto_compacto, datos) "
            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET orden = excluded.orden, "
            "padre_id = excluded.padre_id, texto_compacto = excluded.texto_compacto, datos = excluded.datos",
            (fragmento.id, fragmento.solicitud_id, fragmento.orden, fragmento.padre_id,
             compactar(fragmento.texto), fragmento.model_dump_json()),
        )
        secuencia = con.execute("SELECT secuencia FROM fragmentos WHERE id = ?", (fragmento.id,)).fetchone()[0]
        con.execute("DELETE FROM fragmentos_fts WHERE rowid = ?", (secuencia,))
        con.execute("INSERT INTO fragmentos_fts (rowid, texto) VALUES (?, ?)", (secuencia, indexable(fragmento.texto)))
        blob = np.asarray(vector, dtype=np.float32).tobytes()
        con.execute(
            "INSERT INTO vectores (fragmento_id, solicitud_id, dimension, vector) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(fragmento_id) DO UPDATE SET dimension = excluded.dimension, vector = excluded.vector",
            (fragmento.id, fragmento.solicitud_id, len(vector), blob),
        )

    def fragmentos(self, solicitud_id: str) -> list[Fragmento]:
        filas = self._consultar(
            "SELECT datos FROM fragmentos WHERE solicitud_id = ? ORDER BY orden, secuencia", (solicitud_id,))
        return [Fragmento.model_validate_json(f[0]) for f in filas]

    def obtener_fragmento(self, fragmento_id: str, solicitud_id: str | None = None) -> Fragmento | None:
        """Si se pasa ``solicitud_id``, solo devuelve el fragmento si pertenece a esa solicitud."""
        if solicitud_id is None:
            filas = self._consultar("SELECT datos FROM fragmentos WHERE id = ?", (fragmento_id,))
        else:
            filas = self._consultar("SELECT datos FROM fragmentos WHERE id = ? AND solicitud_id = ?",
                                    (fragmento_id, solicitud_id))
        return Fragmento.model_validate_json(filas[0][0]) if filas else None

    def buscar(self, solicitud_id: str, consulta: str, k: int = 8) -> list[Fragmento]:
        """Búsqueda híbrida y correctiva limitada a la solicitud (ver ``recuperacion``)."""
        return self.recuperador.buscar(solicitud_id, consulta, k)

    def candidatos(self, solicitud_id: str, consulta: ConsultaPreparada, vector: list[float],
                   limite: int, similitud_minima: float) -> Candidatos:
        exactos = self._canal_exacto(solicitud_id, consulta.exactos, limite)
        palabras = self._canal_palabras(solicitud_id, consulta.raices, limite)
        significado = self._canal_significado(solicitud_id, vector, limite, similitud_minima)
        ids = list(dict.fromkeys(i for canal in (exactos, palabras, significado) for i, _ in canal))
        return Candidatos(exactos, palabras, significado, self.por_ids(solicitud_id, ids))

    def por_ids(self, solicitud_id: str, ids: Sequence[str]) -> dict[str, Fragmento]:
        if not ids:
            return {}
        marcadores = ", ".join("?" for _ in ids)
        filas = self._consultar(
            f"SELECT datos FROM fragmentos WHERE solicitud_id = ? AND id IN ({marcadores})",  # nosec B608 - solo marcadores ? y fragmentos SQL constantes; valores parametrizados
            (solicitud_id, *ids))
        fragmentos = (Fragmento.model_validate_json(f[0]) for f in filas)
        return {f.id: f for f in fragmentos}

    def primeros(self, solicitud_id: str, limite: int) -> list[Fragmento]:
        filas = self._consultar(
            "SELECT datos FROM fragmentos WHERE solicitud_id = ? ORDER BY orden, secuencia LIMIT ?",
            (solicitud_id, limite))
        return [Fragmento.model_validate_json(f[0]) for f in filas]

    def _canal_exacto(self, solicitud_id: str, tokens: Sequence[str], limite: int) -> Ranking:
        conteo: dict[str, float] = {}
        for token in tokens:
            filas = self._consultar(
                "SELECT id FROM fragmentos WHERE solicitud_id = ? AND instr(texto_compacto, ?) > 0 "
                "ORDER BY orden, secuencia", (solicitud_id, token))
            for (fragmento_id,) in filas:
                conteo[fragmento_id] = conteo.get(fragmento_id, 0.0) + 1.0
        return sorted(conteo.items(), key=lambda par: par[1], reverse=True)[:limite]

    def _canal_palabras(self, solicitud_id: str, raices: Sequence[str], limite: int) -> Ranking:
        expresion = expresion_fts(raices)
        if not expresion:
            return []
        filas = self._consultar(
            "SELECT f.id, bm25(fragmentos_fts) AS puntaje FROM fragmentos_fts "
            "JOIN fragmentos f ON f.secuencia = fragmentos_fts.rowid "
            "WHERE fragmentos_fts MATCH ? AND f.solicitud_id = ? ORDER BY puntaje LIMIT ?",
            (expresion, solicitud_id, limite))
        return [(fragmento_id, -float(puntaje)) for fragmento_id, puntaje in filas]

    def _canal_significado(self, solicitud_id: str, vector: list[float], limite: int,
                           similitud_minima: float) -> Ranking:
        consulta = np.asarray(vector, dtype=np.float32)
        norma = float(np.linalg.norm(consulta))
        if norma == 0:
            return []
        filas = self._consultar(
            "SELECT fragmento_id, vector FROM vectores WHERE solicitud_id = ? AND dimension = ?",
            (solicitud_id, consulta.size))
        if not filas:
            return []
        matriz = np.vstack([np.frombuffer(blob, dtype=np.float32) for _, blob in filas])
        normas = np.linalg.norm(matriz, axis=1)
        normas[normas == 0] = 1.0
        similitudes = (matriz @ consulta) / (normas * norma)
        ranking = sorted(zip((f[0] for f in filas), similitudes.tolist()), key=lambda par: par[1], reverse=True)
        return [(i, s) for i, s in ranking if s >= similitud_minima][:limite]

    def guardar_datos(self, solicitud_id: str, datos: list[DatoExtraido]) -> None:
        """Idempotente: el mismo campo + valor + fragmento no se duplica (se conserva la última versión)."""
        with self._transaccion() as con:
            for dato in datos:
                con.execute(
                    "INSERT INTO datos_extraidos (solicitud_id, campo, valor, fragmento_id, datos) "
                    "VALUES (?, ?, ?, ?, ?) ON CONFLICT(solicitud_id, campo, valor, fragmento_id) "
                    "DO UPDATE SET datos = excluded.datos",
                    (solicitud_id, dato.campo, dato.valor, dato.evidencia.fragmento_id, dato.model_dump_json()),
                )

    def datos(self, solicitud_id: str) -> list[DatoExtraido]:
        filas = self._consultar(
            "SELECT datos FROM datos_extraidos WHERE solicitud_id = ? ORDER BY secuencia", (solicitud_id,))
        return [DatoExtraido.model_validate_json(f[0]) for f in filas]

    def lectura_completa(self, solicitud_id: str) -> bool:
        return bool(self._consultar("SELECT 1 FROM lecturas_completas WHERE solicitud_id = ?", (solicitud_id,)))

    def marcar_lectura_completa(self, solicitud_id: str) -> None:
        with self._transaccion() as con:
            con.execute("INSERT OR IGNORE INTO lecturas_completas (solicitud_id) VALUES (?)", (solicitud_id,))

    def marcar_lista(self, solicitud_id: str) -> None:
        self._marcar(solicitud_id)

    def marcar_lectura_nueva(self, solicitud_id: str) -> None:
        self._marcar(solicitud_id)

    def _marcar(self, solicitud_id: str) -> None:
        with self._transaccion() as con:
            con.execute(
                "INSERT INTO cola_analisis (solicitud_id, lectura_version, actualizado_en) VALUES (?, 1, ?) "
                "ON CONFLICT(solicitud_id) DO UPDATE SET "
                "lectura_version = cola_analisis.lectura_version + 1, actualizado_en = excluded.actualizado_en",
                (solicitud_id, ahora().isoformat()))

    def solicitudes_por_analizar(self, limite: int = 50) -> list[PendienteAnalisis]:
        if limite <= 0:
            return []
        filas = self._consultar(
            "SELECT q.solicitud_id, q.lectura_version FROM cola_analisis AS q "
            "LEFT JOIN casos AS c ON c.solicitud_id = q.solicitud_id "
            "WHERE c.solicitud_id IS NULL OR COALESCE(json_extract(c.datos, '$.lectura_evaluada'), 0) < q.lectura_version "
            "ORDER BY q.actualizado_en, q.solicitud_id LIMIT ?", (limite,))
        return [PendienteAnalisis(sid, int(version)) for sid, version in filas]

    def guardar_caso(self, caso: Caso) -> None:
        with self._transaccion() as con:
            con.execute(
                "INSERT INTO casos (solicitud_id, datos, actualizado_en) VALUES (?, ?, ?) "
                "ON CONFLICT(solicitud_id) DO UPDATE SET datos = excluded.datos, actualizado_en = excluded.actualizado_en",
                (caso.solicitud_id, caso.model_dump_json(), ahora().isoformat()),
            )
        self._avisar(caso)

    def obtener_caso(self, solicitud_id: str) -> Caso | None:
        filas = self._consultar("SELECT datos FROM casos WHERE solicitud_id = ?", (solicitud_id,))
        return Caso.model_validate_json(filas[0][0]) if filas else None

    def actualizar_caso(self, caso: Caso, version_esperada: int) -> bool:
        """Escritura condicionada a la versión guardada (atómica en una sola sentencia)."""
        parametros = (caso.solicitud_id, caso.model_dump_json(), ahora().isoformat(), version_esperada)
        with self._transaccion() as con:
            if version_esperada == 0:
                cursor = con.execute(
                    "INSERT INTO casos (solicitud_id, datos, actualizado_en) VALUES (?, ?, ?) "
                    "ON CONFLICT(solicitud_id) DO UPDATE SET datos = excluded.datos, "
                    "actualizado_en = excluded.actualizado_en "
                    "WHERE COALESCE(json_extract(casos.datos, '$.version'), 0) = ?", parametros)
            else:
                cursor = con.execute(
                    "UPDATE casos SET datos = ?2, actualizado_en = ?3 "
                    "WHERE solicitud_id = ?1 AND COALESCE(json_extract(datos, '$.version'), 0) = ?4", parametros)
            guardado = cursor.rowcount == 1
        if guardado:
            self._avisar(caso)
        return guardado

    def casos_por_estado(self, estados: Sequence[EstadoSolicitud], limite: int = 100, *,
                         filtro: FiltroCaso | None = None) -> list[Caso]:
        if not estados or limite <= 0:
            return []
        marcadores = ", ".join("?" for _ in estados)
        adicional = _FILTROS[FiltroCaso(filtro)] if filtro else ""
        filas = self._consultar(
            f"SELECT datos FROM casos WHERE json_extract(datos, '$.estado') IN ({marcadores}){adicional} "  # nosec B608 - solo marcadores ? y fragmentos SQL constantes; valores parametrizados
            "ORDER BY actualizado_en, solicitud_id LIMIT ?", (*[EstadoSolicitud(e).value for e in estados], limite))
        return [Caso.model_validate_json(f[0]) for f in filas]

    def casos_por_conciliar(self, hasta: datetime, limite: int = 100) -> list[str]:
        if limite <= 0:
            return []
        filas = self._consultar(
            "SELECT solicitud_id FROM casos WHERE json_extract(datos, '$.conciliacion.estado') = ? "
            "AND julianday(json_extract(datos, '$.conciliacion.proxima_consulta')) <= julianday(?) "
            "ORDER BY julianday(json_extract(datos, '$.conciliacion.proxima_consulta')), solicitud_id LIMIT ?",
            (EstadoConciliacion.PENDIENTE.value, hasta.isoformat(), limite))
        return [f[0] for f in filas]

    def solicitudes_por_radicado(self, numeros: Sequence[str]) -> dict[str, str]:
        if not numeros:
            return {}
        marcadores = ", ".join("?" for _ in numeros)
        filas = self._consultar(
            "SELECT numero, solicitud_id FROM (SELECT solicitud_id, COALESCE("  # nosec B608 - solo marcadores ? y fragmentos SQL constantes; valores parametrizados
            "json_extract(datos, '$.conciliacion.numero_radicado'), CASE WHEN json_extract(datos, "
            "'$.radicacion.exitoso') THEN json_extract(datos, '$.radicacion.numero_radicado') END) AS numero "
            f"FROM casos) WHERE numero IN ({marcadores}) ORDER BY solicitud_id", tuple(numeros))
        return {numero: sid for numero, sid in reversed(filas)}

    def conciliaciones_pendientes_por_documento(self, documento: str, desde: date, hasta: date) -> list[str]:
        """Conciliación pendiente, el mismo documento del afectado y fecha de recepción en [desde, hasta]."""
        clave = clave_documento_conciliacion(documento)
        filas = self._consultar(
            "SELECT c.solicitud_id, c.datos FROM casos AS c JOIN solicitudes AS s ON s.id = c.solicitud_id "
            "WHERE json_extract(c.datos, '$.conciliacion.estado') = ? "
            "AND substr(json_extract(s.datos, '$.recibido_en'), 1, 10) BETWEEN ? AND ? ORDER BY c.solicitud_id",
            (EstadoConciliacion.PENDIENTE.value, desde.isoformat(), hasta.isoformat()))
        return [sid for sid, datos in filas if clave and documento_conciliacion(Caso.model_validate_json(datos)) == clave]

    def registrar_referencias(self, solicitud_id: str, referencias: Mapping[str, str]) -> dict[str, list[str]]:
        """Registra las huellas de la solicitud y devuelve, por capa, las solicitudes registradas antes."""
        resultado: dict[str, list[str]] = {}
        with self._transaccion() as con:
            for capa, huella in referencias.items():
                con.execute("INSERT OR IGNORE INTO referencias_recepcion (huella, solicitud_id, registrado_en) "
                            "VALUES (?, ?, ?)", (huella, solicitud_id, ahora().isoformat()))
                filas = con.execute(
                    "SELECT solicitud_id FROM referencias_recepcion WHERE huella = ? AND secuencia < "
                    "(SELECT secuencia FROM referencias_recepcion WHERE huella = ? AND solicitud_id = ?) "
                    "ORDER BY secuencia LIMIT ?", (huella, huella, solicitud_id, MAX_REFERENCIAS)).fetchall()
                if filas:
                    resultado[capa] = [f[0] for f in filas]
        return resultado

    def buscar_referencias(self, referencias: Mapping[str, str]) -> dict[str, list[str]]:
        resultado: dict[str, list[str]] = {}
        for capa, huella in referencias.items():
            filas = self._consultar("SELECT solicitud_id FROM referencias_recepcion WHERE huella = ? "
                                    "ORDER BY secuencia LIMIT ?", (huella, MAX_REFERENCIAS))
            if filas:
                resultado[capa] = [f[0] for f in filas]
        return resultado

    def leer_verificaciones(self, huellas: Sequence[str], desde: datetime) -> dict[str, dict]:
        """Resultado más reciente de cada huella consultado desde `desde`."""
        resultado: dict[str, dict] = {}
        for huella in dict.fromkeys(huellas):
            filas = self._consultar("SELECT datos FROM verificaciones_externas WHERE huella = ? AND consultado_en >= ? "
                                    "ORDER BY consultado_en DESC, secuencia DESC LIMIT 1", (huella, _momento(desde)))
            if filas:
                resultado[huella] = json.loads(filas[0][0])
        return resultado

    def guardar_verificaciones(self, registros: Mapping[str, dict]) -> None:
        momento = _momento()
        with self._transaccion() as con:
            con.executemany("INSERT INTO verificaciones_externas (huella, datos, consultado_en) VALUES (?, ?, ?)",
                            [(h, json.dumps(d, ensure_ascii=False, sort_keys=True), momento)
                             for h, d in registros.items()])

    def guardar_paginas(self, solicitud_id: str, paginas: list[LecturaPagina]) -> None:
        """Una fila por documento y página: la lectura nueva reemplaza la anterior."""
        with self._transaccion() as con:
            for p in paginas:
                con.execute("DELETE FROM paginas_leidas WHERE solicitud_id = ? AND documento_id = ? AND pagina IS ?",
                            (solicitud_id, p.documento_id, p.pagina))
                con.execute(f"INSERT INTO paginas_leidas (solicitud_id, {', '.join(_COLUMNAS_PAGINA)}) "  # nosec B608 - columnas constantes; valores parametrizados
                            f"VALUES (?, {', '.join('?' for _ in _COLUMNAS_PAGINA)})",
                            (solicitud_id, *(getattr(p, c) for c in _COLUMNAS_PAGINA)))

    def paginas_leidas(self, solicitud_id: str) -> list[LecturaPagina]:
        filas = self._consultar(
            f"SELECT {', '.join(_COLUMNAS_PAGINA)} FROM paginas_leidas WHERE solicitud_id = ? "  # nosec B608 - columnas constantes
            "ORDER BY documento_id, pagina", (solicitud_id,))
        return [LecturaPagina(**dict(zip(_COLUMNAS_PAGINA, f, strict=True))) for f in filas]

    def adquirir_candado(self, job: str, corrida_id: str, ttl_s: float) -> bool:
        """Toma el candado si venció o ya es de la corrida (solo actualiza la fila del job, en una sentencia)."""
        _validar_ttl(ttl_s)
        momento = ahora()
        with self._transaccion() as con:
            cursor = con.execute(
                "UPDATE candados_corrida SET corrida_id = ?, vence_en = ?, actualizado_en = ? "
                "WHERE job = ? AND (vence_en <= ? OR corrida_id = ?)",
                (corrida_id, _momento(momento + timedelta(seconds=ttl_s)), _momento(momento), job, _momento(momento),
                 corrida_id))
            if cursor.rowcount == 1:
                return True
            fila = con.execute("SELECT corrida_id, vence_en, actualizado_en FROM candados_corrida WHERE job = ?",
                               (job,)).fetchone()
            if fila is None:
                raise CandadoNoInicializado(f"candados_corrida no tiene la fila del job {job}")
            log.info("kb.candado ocupado job=%s corrida=%s desde=%s vence=%s", job, fila[0], fila[2], fila[1])
            return False

    def renovar_candado(self, job: str, corrida_id: str, ttl_s: float) -> bool:
        _validar_ttl(ttl_s)
        momento = ahora()
        with self._transaccion() as con:
            cursor = con.execute(
                "UPDATE candados_corrida SET vence_en = ?, actualizado_en = ? WHERE job = ? AND corrida_id = ?",
                (_momento(momento + timedelta(seconds=ttl_s)), _momento(momento), job, corrida_id))
            return cursor.rowcount == 1

    def liberar_candado(self, job: str, corrida_id: str) -> None:
        momento = _momento(ahora())
        with self._transaccion() as con:
            con.execute("UPDATE candados_corrida SET vence_en = ?, actualizado_en = ? WHERE job = ? AND corrida_id = ?",
                        (momento, momento, job, corrida_id))


def _momento(valor: datetime | None = None) -> str:
    """Momento UTC con formato fijo: el orden del texto es el orden del tiempo."""
    return (valor or ahora()).astimezone(timezone.utc).isoformat(timespec="microseconds")


def _validar_ttl(ttl_s: float) -> None:
    if ttl_s <= 0:
        raise ValueError("el vencimiento del candado debe ser positivo")


def expresion_fts(raices: Sequence[str]) -> str:
    """Expresión MATCH segura: cada término va entre comillas (los operadores FTS quedan como texto)."""
    terminos = []
    for r in raices:
        limpio = r.replace('"', '""')
        terminos.append(f'"{limpio}"*' if len(limpio) >= 5 else f'"{limpio}"')
    return " OR ".join(terminos)
