"""Registro del servicio en SQLite: lo comparten los hilos y procesos de un mismo equipo."""
from __future__ import annotations

import json
import secrets
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from radicacion.servicio.trabajos import Entrega, Estado, Evento, Prioridad, SolicitudRecibida, Toma, Trabajo

_ESQUEMA = """
CREATE TABLE IF NOT EXISTS trabajos (
    id TEXT PRIMARY KEY, clave TEXT NOT NULL, huella TEXT NOT NULL, prioridad INTEGER NOT NULL, estado TEXT NOT NULL,
    intentos INTEGER NOT NULL DEFAULT 0, testigo TEXT, vence_en REAL, creado_en REAL NOT NULL, iniciado_en REAL,
    terminado_en REAL, error TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS trabajo_activo ON trabajos (clave) WHERE estado IN ('en_turno', 'en_proceso');
CREATE INDEX IF NOT EXISTS trabajos_en_turno ON trabajos (estado, prioridad, creado_en);
CREATE INDEX IF NOT EXISTS trabajos_por_clave ON trabajos (clave, creado_en);
CREATE TABLE IF NOT EXISTS eventos (
    trabajo_id TEXT NOT NULL, n INTEGER NOT NULL, tipo TEXT NOT NULL, momento REAL NOT NULL, datos TEXT NOT NULL,
    PRIMARY KEY (trabajo_id, n)) WITHOUT ROWID;
"""
_COLUMNAS = "id, clave, huella, prioridad, estado, intentos, creado_en, iniciado_en, terminado_en, error"


@contextmanager
def conexion(ruta: Path | str) -> Iterator[sqlite3.Connection]:
    """Una conexión de corta vida: confirma al salir, deshace si algo falla y siempre se cierra."""
    con = sqlite3.connect(ruta, timeout=30)
    try:
        with con:
            yield con
    finally:
        con.close()


class TrabajosSQLite:
    """Varios hilos y procesos del mismo equipo comparten el registro; cada cambio es una transacción."""

    def __init__(self, ruta: Path | str, *, vencimiento_s: float = 60.0, max_intentos: int = 3,
                 reloj: Callable[[], float] = time.time) -> None:
        Path(ruta).parent.mkdir(parents=True, exist_ok=True)
        self._ruta = str(ruta)
        self._vencimiento_s = vencimiento_s
        self._max_intentos = max_intentos
        self._reloj = reloj
        self._local = threading.local()
        with self._conexion() as con:
            con.execute("PRAGMA journal_mode=WAL")
            con.executescript(_ESQUEMA)

    def _conexion(self) -> sqlite3.Connection:
        con = getattr(self._local, "con", None)
        if con is None:
            con = self._local.con = sqlite3.connect(self._ruta, timeout=30, isolation_level=None)
            con.execute("PRAGMA synchronous=NORMAL")
        return con

    @contextmanager
    def _transaccion(self) -> Iterator[sqlite3.Connection]:
        con = self._conexion()
        con.execute("BEGIN IMMEDIATE")
        try:
            yield con
        except BaseException:
            con.execute("ROLLBACK")
            raise
        con.execute("COMMIT")

    def solicitar(self, clave: str, huella: str, prioridad: Prioridad,
                  despues_de: str | None = None) -> tuple[Trabajo, bool]:
        """El trabajo vigente para ese contenido, o uno nuevo (True). Se repite solo si `despues_de` es el último hecho."""
        ahora = self._reloj()
        with self._transaccion() as con:
            previo = self._uno(con, "clave = ? AND estado IN ('en_turno', 'en_proceso')", (clave,))
            if previo is not None and previo.huella == huella:
                if prioridad < previo.prioridad:
                    con.execute("UPDATE trabajos SET prioridad = ? WHERE id = ?", (int(prioridad), previo.id))
                    previo = self._uno(con, "id = ?", (previo.id,))
                return previo, False
            if previo is not None:
                self._cerrar(con, previo.id, Estado.REEMPLAZADO, ahora)
            else:
                ultimo = self._uno(con, "clave = ? ORDER BY creado_en DESC, rowid DESC LIMIT 1", (clave,))
                if ultimo is not None and ultimo.huella == huella and ultimo.id != despues_de:
                    return ultimo, False
            nuevo = f"tra_{secrets.token_hex(8)}"
            con.execute("INSERT INTO trabajos (id, clave, huella, prioridad, estado, creado_en) VALUES (?, ?, ?, ?, ?, ?)",
                        (nuevo, clave, huella, int(prioridad), Estado.EN_TURNO.value, ahora))
            return self._uno(con, "id = ?", (nuevo,)), True

    def tomar(self, prioridad: Prioridad) -> Toma | None:
        """El siguiente en turno de esa prioridad. Recupera antes los que dejó sin terminar un proceso caído."""
        ahora = self._reloj()
        with self._transaccion() as con:
            con.execute("UPDATE trabajos SET estado = 'fallido', error = 'intentos_agotados', terminado_en = ?, "
                        "testigo = NULL WHERE estado = 'en_proceso' AND vence_en < ? AND intentos >= ?",
                        (ahora, ahora, self._max_intentos))
            con.execute("UPDATE trabajos SET estado = 'en_turno', testigo = NULL WHERE estado = 'en_proceso' AND vence_en < ?",
                        (ahora,))
            siguiente = self._uno(con, "estado = 'en_turno' AND prioridad = ? ORDER BY creado_en, rowid LIMIT 1",
                                  (int(prioridad),))
            if siguiente is None:
                return None
            testigo = secrets.token_hex(16)
            con.execute("UPDATE trabajos SET estado = 'en_proceso', testigo = ?, vence_en = ?, iniciado_en = ?, "
                        "intentos = intentos + 1 WHERE id = ?",
                        (testigo, ahora + self._vencimiento_s, ahora, siguiente.id))
            return Toma(self._uno(con, "id = ?", (siguiente.id,)), testigo)

    def latir(self, toma: Toma) -> bool:
        with self._transaccion() as con:
            return bool(con.execute("UPDATE trabajos SET vence_en = ? WHERE id = ? AND testigo = ?",
                                    (self._reloj() + self._vencimiento_s, toma.trabajo.id, toma.testigo)).rowcount)

    def anotar(self, toma: Toma, eventos: list[tuple[str, float, dict[str, Any]]]) -> bool:
        with self._transaccion() as con:
            if con.execute("SELECT 1 FROM trabajos WHERE id = ? AND testigo = ?",
                           (toma.trabajo.id, toma.testigo)).fetchone() is None:
                return False
            base = con.execute("SELECT COALESCE(MAX(n), 0) FROM eventos WHERE trabajo_id = ?",
                               (toma.trabajo.id,)).fetchone()[0]
            con.executemany("INSERT INTO eventos (trabajo_id, n, tipo, momento, datos) VALUES (?, ?, ?, ?, ?)",
                            [(toma.trabajo.id, base + k, tipo, momento, json.dumps(datos, ensure_ascii=False, default=str))
                             for k, (tipo, momento, datos) in enumerate(eventos, start=1)])
            return True

    def terminar(self, toma: Toma, estado: Estado, error: str | None = None) -> bool:
        with self._transaccion() as con:
            return bool(con.execute("UPDATE trabajos SET estado = ?, error = ?, terminado_en = ?, testigo = NULL "
                                    "WHERE id = ? AND testigo = ?",
                                    (estado.value, error, self._reloj(), toma.trabajo.id, toma.testigo)).rowcount)

    def soltar(self, toma: Toma) -> bool:
        with self._transaccion() as con:
            return bool(con.execute("UPDATE trabajos SET estado = 'en_turno', testigo = NULL, intentos = intentos - 1 "
                                    "WHERE id = ? AND testigo = ?", (toma.trabajo.id, toma.testigo)).rowcount)

    def cancelar(self, trabajo_id: str) -> bool:
        with self._transaccion() as con:
            return self._cerrar(con, trabajo_id, Estado.CANCELADO, self._reloj())

    def trabajo(self, trabajo_id: str) -> Trabajo | None:
        return self._uno(self._conexion(), "id = ?", (trabajo_id,))

    def activo(self, clave: str) -> Trabajo | None:
        return self._uno(self._conexion(), "clave = ? AND estado IN ('en_turno', 'en_proceso')", (clave,))

    def ultimo(self, clave: str, estado: Estado | None = None) -> Trabajo | None:
        filtro, valores = (" AND estado = ?", (clave, estado.value)) if estado else ("", (clave,))
        return self._uno(self._conexion(), f"clave = ?{filtro} ORDER BY creado_en DESC, rowid DESC LIMIT 1", valores)

    def ultimos(self, claves: Sequence[str]) -> dict[str, Trabajo]:
        filas = self._conexion().execute(
            f"SELECT {_COLUMNAS} FROM trabajos WHERE clave IN (SELECT value FROM json_each(?)) "
            "ORDER BY creado_en, rowid", (json.dumps(list(claves)),))
        return {t.clave: t for t in map(_trabajo, filas)}

    def antes(self, trabajo_id: str) -> int:
        """Cuántos van antes en su turno; 0 si ya se está procesando."""
        trabajo = self.trabajo(trabajo_id)
        if trabajo is None or trabajo.estado != Estado.EN_TURNO:
            return 0
        return self._conexion().execute(
            "SELECT COUNT(1) FROM trabajos WHERE estado = 'en_turno' AND prioridad = ? AND (creado_en < ? OR "
            "(creado_en = ? AND rowid < (SELECT rowid FROM trabajos WHERE id = ?)))",
            (int(trabajo.prioridad), trabajo.creado_en, trabajo.creado_en, trabajo.id)).fetchone()[0]

    def purgar(self, antes_de: float) -> list[str]:
        """Borra los trabajos cerrados antes de ese momento, con su avance. Devuelve sus ids."""
        with self._transaccion() as con:
            viejos = [f[0] for f in con.execute("SELECT id FROM trabajos WHERE terminado_en < ? AND estado NOT IN "
                                                "('en_turno', 'en_proceso')", (antes_de,))]
            con.executemany("DELETE FROM eventos WHERE trabajo_id = ?", [(v,) for v in viejos])
            con.executemany("DELETE FROM trabajos WHERE id = ?", [(v,) for v in viejos])
            if con.execute("SELECT 1 FROM sqlite_master WHERE name = 'entregas'").fetchone():
                con.executemany("DELETE FROM entregas WHERE trabajo_id = ?", [(v,) for v in viejos])
        return viejos

    def eventos(self, trabajo_id: str, desde: int = 0, limite: int = 500) -> list[Evento]:
        return [Evento(n, tipo, momento, json.loads(datos)) for n, tipo, momento, datos in self._conexion().execute(
            "SELECT n, tipo, momento, datos FROM eventos WHERE trabajo_id = ? AND n > ? ORDER BY n LIMIT ?",
            (trabajo_id, desde, limite))]

    @staticmethod
    def _cerrar(con: sqlite3.Connection, trabajo_id: str, estado: Estado, ahora: float) -> bool:
        return bool(con.execute("UPDATE trabajos SET estado = ?, terminado_en = ?, testigo = NULL "
                                "WHERE id = ? AND estado IN ('en_turno', 'en_proceso')",
                                (estado.value, ahora, trabajo_id)).rowcount)

    @staticmethod
    def _uno(con: sqlite3.Connection, donde: str, valores: tuple) -> Trabajo | None:
        f = con.execute(f"SELECT {_COLUMNAS} FROM trabajos WHERE {donde}", valores).fetchone()  # nosec B608 - condiciones constantes; valores parametrizados
        return None if f is None else _trabajo(f)


def _trabajo(f: tuple) -> Trabajo:
    return Trabajo(f[0], f[1], f[2], Prioridad(f[3]), Estado(f[4]), *f[5:])


class SolicitudesSQLite:
    def __init__(self, ruta: Path | str) -> None:
        self._ruta = ruta
        with conexion(ruta) as con:
            con.execute("CREATE TABLE IF NOT EXISTS solicitudes (id TEXT PRIMARY KEY, cliente TEXT NOT NULL, "
                        "huella TEXT NOT NULL, destino TEXT, recibida_en REAL NOT NULL)")

    def registrar(self, solicitud: SolicitudRecibida) -> None:
        with conexion(self._ruta) as con:
            con.execute("INSERT INTO solicitudes VALUES (?, ?, ?, ?, ?) ON CONFLICT (id) DO UPDATE SET "
                        "recibida_en = CASE WHEN huella = excluded.huella THEN recibida_en ELSE excluded.recibida_en END, "
                        "huella = excluded.huella, destino = COALESCE(excluded.destino, destino)",
                        (solicitud.id, solicitud.cliente, solicitud.huella, solicitud.destino, solicitud.recibida_en))

    def obtener(self, solicitud_id: str) -> SolicitudRecibida | None:
        with conexion(self._ruta) as con:
            fila = con.execute("SELECT id, cliente, huella, destino, recibida_en FROM solicitudes WHERE id = ?",
                               (solicitud_id,)).fetchone()
        return SolicitudRecibida(*fila) if fila else None

    def anteriores(self, antes_de: float) -> list[str]:
        with conexion(self._ruta) as con:
            return [f[0] for f in con.execute("SELECT id FROM solicitudes WHERE recibida_en < ?", (antes_de,))]

    def borrar(self, solicitud_id: str) -> None:
        with conexion(self._ruta) as con:
            con.execute("DELETE FROM solicitudes WHERE id = ?", (solicitud_id,))


class EntregasSQLite:
    """Comparte archivo con `TrabajosSQLite` y `SolicitudesSQLite`: de ahí salen los trabajos por entregar."""

    def __init__(self, ruta: Path | str) -> None:
        self._ruta = ruta
        with conexion(ruta) as con:
            con.execute("CREATE TABLE IF NOT EXISTS entregas (trabajo_id TEXT PRIMARY KEY, destino TEXT NOT NULL, "
                        "estado TEXT NOT NULL, intentos INTEGER NOT NULL, proximo_en REAL NOT NULL, error TEXT)")

    def tomar(self, ahora: float, reserva_s: float) -> Entrega | None:
        with conexion(self._ruta) as con:
            con.execute("BEGIN IMMEDIATE")
            con.execute("INSERT OR IGNORE INTO entregas SELECT t.id, s.destino, 'pendiente', 0, ?, NULL FROM trabajos t "
                        "JOIN solicitudes s ON s.id = t.clave WHERE s.destino IS NOT NULL "
                        "AND t.estado IN ('terminado', 'fallido')", (ahora,))
            fila = con.execute("SELECT trabajo_id, destino, intentos + 1 FROM entregas WHERE estado = 'pendiente' "
                               "AND proximo_en <= ? ORDER BY proximo_en LIMIT 1", (ahora,)).fetchone()
            if fila:
                con.execute("UPDATE entregas SET intentos = intentos + 1, proximo_en = ? WHERE trabajo_id = ?",
                            (ahora + reserva_s, fila[0]))
        return Entrega(*fila) if fila else None

    def cerrar(self, entrega: Entrega, estado: str, error: str | None, proximo_en: float) -> None:
        with conexion(self._ruta) as con:
            con.execute("UPDATE entregas SET estado = ?, error = ?, proximo_en = ? WHERE trabajo_id = ?",
                        (estado, error, proximo_en, entrega.trabajo_id))

    def estado(self, trabajo_id: str) -> str | None:
        with conexion(self._ruta) as con:
            fila = con.execute("SELECT estado FROM entregas WHERE trabajo_id = ?", (trabajo_id,)).fetchone()
        return fila[0] if fila else None
