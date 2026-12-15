"""Dónde guarda el servicio los trabajos y su contenido, según la configuración."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from radicacion.config import Config
from radicacion.servicio.gestor import PAUSA_LOTE_S
from radicacion.servicio.trabajos import Archivos, RegistroEntregas, RegistroSolicitudes, RegistroTrabajos


@dataclass(frozen=True)
class Almacenamiento:
    trabajos: RegistroTrabajos
    solicitudes: RegistroSolicitudes
    entregas: RegistroEntregas
    archivos: Archivos
    pausa_avance_s: float = PAUSA_LOTE_S


def construir_almacenamiento(cfg: Config, carpeta: Path) -> Almacenamiento:
    from radicacion.adaptadores.archivos_servicio import ArchivosDisco, ArchivosGCS

    if cfg.servicio_registro == "firestore":
        from google.cloud import firestore

        from radicacion.adaptadores import registro_firestore as rf
        cliente = firestore.Client(project=cfg.proyecto_gcp, database=cfg.servicio_base_firestore)
        archivos = ArchivosGCS(cfg.servicio_bucket) if cfg.servicio_bucket else ArchivosDisco(carpeta / "archivos")
        return Almacenamiento(rf.TrabajosFirestore(cliente), rf.SolicitudesFirestore(cliente),
                              rf.EntregasFirestore(cliente), archivos, rf.PAUSA_AVANCE_S)
    from radicacion.adaptadores.registro_sqlite import EntregasSQLite, SolicitudesSQLite, TrabajosSQLite
    ruta = carpeta / "trabajos.db"
    return Almacenamiento(TrabajosSQLite(ruta), SolicitudesSQLite(ruta), EntregasSQLite(ruta),
                          ArchivosDisco(carpeta / "archivos"))
