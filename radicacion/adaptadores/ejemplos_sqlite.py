"""Índice local de ejemplos de clasificación en un archivo SQLite (FTS5 + vectores float32)."""
from __future__ import annotations

import logging
import sqlite3
import threading
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from radicacion.base_conocimiento.ejemplos import COLECCION, fragmento_de_ejemplo
from radicacion.base_conocimiento.recuperacion import Candidatos, Ranking
from radicacion.base_conocimiento.sqlite_local import expresion_fts
from radicacion.base_conocimiento.texto import ConsultaPreparada, compactar, indexable
from radicacion.dominio.modelos import Fragmento
from radicacion.puertos import EjemploClasificacion

log = logging.getLogger(__name__)

_ESQUEMA = """
CREATE TABLE IF NOT EXISTS meta (clave TEXT PRIMARY KEY, valor TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ejemplos (
    secuencia INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    texto TEXT NOT NULL,
    texto_compacto TEXT NOT NULL,
    tipo_gestion TEXT NOT NULL,
    subtipo TEXT,
    tipo_remitente TEXT,
    fecha TEXT,
    respuesta TEXT
);
CREATE VIRTUAL TABLE IF NOT EXISTS ejemplos_fts USING fts5(texto, tokenize = 'unicode61 remove_diacritics 2');
CREATE TABLE IF NOT EXISTS vectores (id TEXT PRIMARY KEY, vector BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS lexico (palabra TEXT PRIMARY KEY);
"""


@dataclass(frozen=True)
class EjemploIndexado:
    """Lo que se guarda de un radicado histórico: id seudónimo, texto seudonimizado y clasificación interna."""
    id: str
    texto: str
    tipo_gestion: str
    subtipo: str | None = None
    tipo_remitente: str | None = None
    fecha: str | None = None
    respuesta: str | None = None


class EjemplosSQLite:
    """Archivo del índice. `guardar` reemplaza o agrega ejemplos (por id: la carga es idempotente)."""

    def __init__(self, ruta: str | Path) -> None:
        ruta = str(ruta)
        if ruta != ":memory:":
            Path(ruta).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._con = sqlite3.connect(ruta, check_same_thread=False, timeout=30)
        with self._lock, self._con:
            self._con.executescript(_ESQUEMA)
            columnas = {f[1] for f in self._con.execute("PRAGMA table_info(ejemplos)")}
            if "respuesta" not in columnas:
                self._con.execute("ALTER TABLE ejemplos ADD COLUMN respuesta TEXT")
        self._matriz: tuple[list[str], np.ndarray] | None = None

    def cerrar(self) -> None:
        with self._lock:
            self._con.close()

    def guardar(self, ejemplos: Sequence[EjemploIndexado], vectores: Sequence[Sequence[float]], modelo: str) -> None:
        if len(ejemplos) != len(vectores):
            raise ValueError("cada ejemplo necesita su vector")
        previo = self.modelo_vectores()
        if previo is not None and previo != modelo:
            raise ValueError("el índice tiene vectores de otro modelo: cree un índice nuevo")
        with self._lock, self._con as con:
            con.execute("INSERT OR REPLACE INTO meta (clave, valor) VALUES ('modelo', ?)", (modelo,))
            for e, v in zip(ejemplos, vectores, strict=True):
                con.execute(
                    "INSERT INTO ejemplos (id, texto, texto_compacto, tipo_gestion, subtipo, tipo_remitente, fecha, "
                    "respuesta) VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET texto = excluded.texto, "
                    "texto_compacto = excluded.texto_compacto, tipo_gestion = excluded.tipo_gestion, "
                    "subtipo = excluded.subtipo, tipo_remitente = excluded.tipo_remitente, fecha = excluded.fecha, "
                    "respuesta = excluded.respuesta",
                    (e.id, e.texto, compactar(e.texto), e.tipo_gestion, e.subtipo, e.tipo_remitente, e.fecha,
                     e.respuesta))
                secuencia = con.execute("SELECT secuencia FROM ejemplos WHERE id = ?", (e.id,)).fetchone()[0]
                con.execute("DELETE FROM ejemplos_fts WHERE rowid = ?", (secuencia,))
                con.execute("INSERT INTO ejemplos_fts (rowid, texto) VALUES (?, ?)", (secuencia, indexable(e.texto)))
                con.execute("INSERT OR REPLACE INTO vectores (id, vector) VALUES (?, ?)",
                            (e.id, np.asarray(v, dtype=np.float32).tobytes()))
            self._matriz = None

    def ids(self) -> set[str]:
        with self._lock:
            return {f[0] for f in self._con.execute("SELECT id FROM ejemplos").fetchall()}

    def guardar_lexico(self, palabras: Iterable[str]) -> None:
        with self._lock, self._con as con:
            con.executemany("INSERT OR IGNORE INTO lexico (palabra) VALUES (?)",
                            [(p,) for p in sorted(set(palabras)) if p])

    def lexico(self) -> frozenset[str]:
        with self._lock:
            return frozenset(f[0] for f in self._con.execute("SELECT palabra FROM lexico").fetchall())

    def cantidad(self) -> int:
        with self._lock:
            return self._con.execute("SELECT COUNT(*) FROM ejemplos").fetchone()[0]

    def modelo_vectores(self) -> str | None:
        with self._lock:
            fila = self._con.execute("SELECT valor FROM meta WHERE clave = 'modelo'").fetchone()
        return fila[0] if fila else None

    def etiquetas(self, ids: Sequence[str]) -> dict[str, EjemploClasificacion]:
        filas = self._por_ids("id, texto, tipo_gestion, subtipo, tipo_remitente, fecha, respuesta", ids)
        return {i: EjemploClasificacion(texto=t, tipo_gestion=g, subtipo=s, tipo_remitente=r, fecha=f, respuesta=x)
                for i, t, g, s, r, f, x in filas}

    def candidatos(self, solicitud_id: str, consulta: ConsultaPreparada, vector: list[float],
                   limite: int, similitud_minima: float) -> Candidatos:
        if solicitud_id != COLECCION:
            return Candidatos()
        exactos = self._canal_exacto(consulta.exactos, limite)
        palabras = self._canal_palabras(consulta.raices, limite)
        significado = self._canal_significado(vector, limite, similitud_minima)
        ids = list(dict.fromkeys(i for canal in (exactos, palabras, significado) for i, _ in canal))
        return Candidatos(exactos, palabras, significado, self.por_ids(solicitud_id, ids))

    def por_ids(self, solicitud_id: str, ids: Sequence[str]) -> dict[str, Fragmento]:
        if solicitud_id != COLECCION:
            return {}
        return {i: fragmento_de_ejemplo(i, t) for i, t in self._por_ids("id, texto", ids)}

    def primeros(self, solicitud_id: str, limite: int) -> list[Fragmento]:
        return []

    def _por_ids(self, columnas: str, ids: Sequence[str]) -> list[tuple]:
        if not ids:
            return []
        marcadores = ", ".join("?" for _ in ids)
        with self._lock:
            return self._con.execute(
                f"SELECT {columnas} FROM ejemplos WHERE id IN ({marcadores})",  # nosec B608 - columnas constantes y marcadores ?
                tuple(ids)).fetchall()

    def _canal_exacto(self, tokens: Sequence[str], limite: int) -> Ranking:
        conteo: dict[str, float] = {}
        for token in tokens:
            with self._lock:
                filas = self._con.execute("SELECT id FROM ejemplos WHERE instr(texto_compacto, ?) > 0 LIMIT ?",
                                          (token, limite)).fetchall()
            for (i,) in filas:
                conteo[i] = conteo.get(i, 0.0) + 1.0
        return sorted(conteo.items(), key=lambda par: par[1], reverse=True)[:limite]

    def _canal_palabras(self, raices: Sequence[str], limite: int) -> Ranking:
        expresion = expresion_fts(raices)
        if not expresion:
            return []
        with self._lock:
            filas = self._con.execute(
                "SELECT e.id, bm25(ejemplos_fts) AS puntaje FROM ejemplos_fts "
                "JOIN ejemplos e ON e.secuencia = ejemplos_fts.rowid WHERE ejemplos_fts MATCH ? "
                "ORDER BY puntaje LIMIT ?", (expresion, limite)).fetchall()
        return [(i, -float(p)) for i, p in filas]

    def _canal_significado(self, vector: list[float], limite: int, similitud_minima: float) -> Ranking:
        consulta = np.asarray(vector, dtype=np.float32)
        norma = float(np.linalg.norm(consulta))
        ids, matriz = self._vectores()
        if norma == 0 or not ids or matriz.shape[1] != consulta.size:
            return []
        similitudes = (matriz @ consulta) / norma
        orden = np.argsort(-similitudes)[:limite]
        return [(ids[j], float(similitudes[j])) for j in orden if similitudes[j] >= similitud_minima]

    def _vectores(self) -> tuple[list[str], np.ndarray]:
        with self._lock:
            if self._matriz is None:
                filas = self._con.execute("SELECT id, vector FROM vectores ORDER BY id").fetchall()
                if not filas:
                    self._matriz = ([], np.zeros((0, 0), dtype=np.float32))
                else:
                    matriz = np.vstack([np.frombuffer(b, dtype=np.float32) for _, b in filas])
                    normas = np.linalg.norm(matriz, axis=1, keepdims=True)
                    normas[normas == 0] = 1.0
                    self._matriz = ([i for i, _ in filas], matriz / normas)
            return self._matriz
