from __future__ import annotations

import json
import logging
import threading
import time
from datetime import timedelta
from pathlib import Path

from demo import bandeja
from radicacion.adaptadores.fuente_carpeta import como_json
from radicacion.adaptadores.fuente_reclasificaciones import de_id_externo
from radicacion.dominio.modelos import OrigenReclasificacion
from radicacion.p1_recepcion.registro import mismo_contenido, normalizar_asunto
from radicacion.puertos import MensajeNoDisponible

log = logging.getLogger(__name__)
ORIGEN = "reclasificacion"
CANAL = "reclasificacion_pqrd"
CADA_S = 300
_ANTES_DEL_PQRD = timedelta(hours=24)


class Reclasificaciones:

    def __init__(self, motor, fuente, carpeta: Path, *, cada_s: float = CADA_S) -> None:
        self._motor, self._fuente, self._dir = motor, fuente, Path(carpeta)
        self._cada = cada_s
        self._candado = threading.Lock()
        self._vigentes: list[str] = []
        self.error: str | None = None
        self.cargando = False
        self.al_dia_en: float | None = None
        for sub in sorted(self._dir.glob("*/mensaje.json")) if self._dir.is_dir() else ():
            self._sumar(sub.parent.name)

    def iniciar(self) -> threading.Thread:
        hilo = threading.Thread(target=self._vigilar, name="reclasificaciones", daemon=True)
        hilo.start()
        return hilo

    def _vigilar(self) -> None:
        while True:
            self.refrescar()
            time.sleep(self._cada)

    def refrescar(self) -> None:
        self.cargando = True
        try:
            vigentes = []
            for mensaje in self._fuente.pendientes(100):
                clave = de_id_externo(mensaje.id_externo)
                caso_id = f"reclasificacion-{clave[0]}-{clave[1].lower().replace('_', '-')}"
                if caso_id not in self._motor.casos and not self._traer(caso_id, mensaje):
                    continue
                vigentes.append(caso_id)
            with self._candado:
                self._vigentes = vigentes
            self.error, self.al_dia_en = None, time.time()
        except Exception as error:  # noqa: BLE001 - la bandeja sigue con lo último que trajo
            log.warning("reclasificaciones no disponibles error=%s", type(error).__name__)
            self.error = "No se pudo consultar el gestor documental. Se reintenta en unos minutos."
        finally:
            self.cargando = False

    def _traer(self, caso_id: str, mensaje) -> bool:
        try:
            solicitud, _ = self._fuente.descargar(mensaje)
        except MensajeNoDisponible:
            return False
        carpeta = self._dir / caso_id
        carpeta.mkdir(parents=True, exist_ok=True)
        datos = como_json(solicitud)
        datos["reclasificacion"]["correos"] = self._correos(solicitud)
        (carpeta / bandeja.MENSAJE_JSON).write_text(json.dumps(datos, ensure_ascii=False), encoding="utf-8")
        self._sumar(caso_id)
        return True

    def _correos(self, solicitud) -> list[str]:
        # En la demostración cada caso corre aparte: el cruce con los correos ya recibidos se hace aquí.
        origen = solicitud.reclasificacion
        if not origen.correo_original or not origen.asunto_original or origen.fecha_pqrd is None:
            return []
        asunto = normalizar_asunto(origen.asunto_original)
        salida = []
        for caso_id, escrito in list(self._motor.escritos().items()):
            o = escrito.original
            if (o.remitente, o.asunto) == (origen.correo_original, asunto) \
                    and origen.fecha_pqrd - _ANTES_DEL_PQRD <= o.fecha <= origen.fecha_pqrd + timedelta(hours=1) \
                    and mismo_contenido(escrito.solicitud, escrito.documentos, solicitud, frozenset()):
                salida.append(caso_id)
        return salida

    def _sumar(self, caso_id: str) -> None:
        carpeta = self._dir / caso_id
        caso = bandeja.uno(carpeta, caso_id, ORIGEN, archivo=bandeja.MENSAJE_JSON, canal=CANAL)
        with self._candado:
            if caso_id not in self._vigentes:
                self._vigentes.append(caso_id)
        self._motor.sumar(caso)

    def origen(self, caso_id: str) -> OrigenReclasificacion | None:
        ruta = self._dir / caso_id / bandeja.MENSAJE_JSON
        if not ruta.is_file():
            return None
        datos = json.loads(ruta.read_text(encoding="utf-8")).get("reclasificacion")
        return OrigenReclasificacion.model_validate(datos) if datos else None

    def lista(self) -> list[str]:
        with self._candado:
            return [c for c in self._vigentes if c in self._motor.casos]

    def estado(self) -> dict:
        return {"activa": True, "cargando": self.cargando, "error": self.error, "al_dia": self.al_dia_en is not None,
                "total": len(self.lista())}


def resumen(caso: bandeja.CasoBandeja) -> dict:
    datos = json.loads(caso.ruta_mensaje.read_text(encoding="utf-8")).get("reclasificacion") or {}
    return {"numero_pqrd": datos.get("numero_pqrd"), "fecha_pqrd": datos.get("fecha_pqrd"),
            "estado": datos.get("estado"), "documentos": len(datos.get("documentos") or []),
            "relacionados": len(datos.get("radicados_ml") or []), "correos": len(datos.get("correos") or [])}

