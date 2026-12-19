"""Lee y analiza una solicitud en una carpeta propia y deja su resultado. Nunca radica: entrega la propuesta."""
from __future__ import annotations

import json
import os
import shutil
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from radicacion.config import Config
from radicacion.dominio.modelos import MotivoRevision, referencia_solicitud
from radicacion.servicio.solicitudes import Solicitudes
from radicacion.servicio.trabajos import Archivos, Trabajo

_SOLO_PROPUESTA = MotivoRevision.ASIGNACION_AUTOMATICA_DESACTIVADA.value
_DEL_FORMULARIO = ("estado", "duplicado_de", "campos_senalados", "advertencias", "opciones", "motivos_revision")


def _ruta_resultado(trabajo: Trabajo) -> str:
    return f"resultados/{trabajo.id}-{trabajo.intentos}.json"


class SolicitudSinProcesar(RuntimeError):
    """La recepción o el análisis no dejaron un caso."""

    def __init__(self, motivo: str) -> None:
        super().__init__(motivo)
        self.motivo = motivo


class Procesador:
    def __init__(self, cfg: Config, solicitudes: Solicitudes, archivos: Archivos, dir_servicio: Path) -> None:
        self._cfg = cfg
        self._solicitudes = solicitudes
        self._archivos = archivos
        self._dir = dir_servicio / "corridas"
        self._dir.mkdir(parents=True, exist_ok=True)
        self._fuente: Any = None
        self._compartidos: dict | None = None
        self._carga = threading.Lock()

    def atender(self, trabajo: Trabajo) -> None:
        recibida = self._solicitudes.obtener(trabajo.clave)
        if recibida is None or recibida.huella != trabajo.huella:
            raise SolicitudSinProcesar("contenido_no_disponible")
        carpeta = self._carpeta(trabajo)
        try:
            if not self._solicitudes.sacar(recibida, carpeta / "entrada"):
                raise SolicitudSinProcesar("contenido_no_disponible")
            for archivo in (carpeta / "entrada").iterdir():
                os.utime(archivo, (recibida.recibida_en, recibida.recibida_en))
            (carpeta / "resultado.json").write_text(
                json.dumps(self._procesar(carpeta), ensure_ascii=False, default=str), encoding="utf-8")
        except BaseException:
            shutil.rmtree(carpeta, ignore_errors=True)
            raise

    def publicar(self, trabajo: Trabajo) -> None:
        carpeta = self._carpeta(trabajo)
        with (carpeta / "resultado.json").open("rb") as resultado:
            self._archivos.guardar(_ruta_resultado(trabajo), resultado)
        shutil.rmtree(carpeta, ignore_errors=True)

    def resultado(self, trabajo: Trabajo) -> dict[str, Any] | None:
        archivo = self._archivos.abrir(_ruta_resultado(trabajo))
        if archivo is None:
            return None
        with archivo:
            return json.load(archivo)

    def olvidar(self, trabajo_id: str) -> None:
        self._archivos.borrar(f"resultados/{trabajo_id}-")

    def limpiar(self, vigente: Callable[[str], bool]) -> None:
        """Borra las carpetas de corridas que se cortaron y ya nadie atiende."""
        for carpeta in self._dir.iterdir():
            if not vigente(carpeta.name.rpartition("-")[0]):
                shutil.rmtree(carpeta, ignore_errors=True)

    def _carpeta(self, trabajo: Trabajo) -> Path:
        return self._dir / f"{trabajo.id}-{trabajo.intentos}"

    def _procesar(self, carpeta: Path) -> dict[str, Any]:
        from radicacion.app.contenedor import (
            componentes_compartidos,
            construir_fuente_institucional,
            construir_propuesta,
        )
        from radicacion.app.job_p1 import ProcesadorRecepcion
        from radicacion.p2_analisis.radicador import armar_resumen
        from radicacion.reglas.catalogo import cargar_catalogo

        with self._carga:
            if self._fuente is None:
                self._fuente = construir_fuente_institucional(self._cfg)
            if self._compartidos is None:
                self._compartidos = componentes_compartidos(self._cfg)
        cfg = self._cfg.model_copy(update={"dir_datos": carpeta / "datos", "dir_entrada": carpeta / "entrada"})
        p1, p2 = construir_propuesta(cfg, self._fuente, self._compartidos)
        recepcion = ProcesadorRecepcion(p1.p1, p1.fuente)
        recepcion.ejecutar(1)
        if not recepcion.solicitudes:
            motivos = [d["revision"] for d in p1.fuente.desenlaces().values() if d["revision"]]
            raise SolicitudSinProcesar(motivos[0] if motivos else "recepcion_sin_solicitud")
        solicitud_id = recepcion.solicitudes[0]
        caso = p2.p2.analizar(solicitud_id)
        if caso is None or caso.validacion is None:
            raise SolicitudSinProcesar("analisis_sin_resultado")
        resumen = armar_resumen(caso, p1.kb.obtener_solicitud(solicitud_id), cargar_catalogo(cfg.dir_catalogos),
                                referencia_solicitud(solicitud_id))
        motivos = [m for m in caso.motivos_revision if m != _SOLO_PROPUESTA]
        return {**{k: v for k, v in resumen.items() if k not in _DEL_FORMULARIO},
                "decision": "revision" if motivos else "automatica", "motivos_revision": motivos}
