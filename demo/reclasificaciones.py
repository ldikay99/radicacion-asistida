from __future__ import annotations

import json
import threading
from datetime import timedelta
from pathlib import Path

from demo import bandeja
from demo.consulta_periodica import ConsultaPeriodica
from radicacion.adaptadores.fuente_carpeta import como_json
from radicacion.adaptadores.fuente_reclasificaciones import de_id_externo
from radicacion.dominio.modelos import OrigenReclasificacion
from radicacion.p1_recepcion.registro import mismo_contenido, normalizar_asunto
from radicacion.puertos import MensajeNoDisponible

ORIGEN = "reclasificacion"
CANAL = "reclasificacion_pqrd"
CADA_S = 300
_ANTES_DEL_PQRD = timedelta(hours=24)


class Reclasificaciones(ConsultaPeriodica):

    nombre = "reclasificaciones"

    def __init__(self, motor, fuente, carpeta: Path, *, cada_s: float = CADA_S) -> None:
        super().__init__(cada_s)
        self._motor, self._fuente, self._dir = motor, fuente, Path(carpeta)
        self._candado = threading.Lock()
        self._vigentes: list[str] = []
        self._resumenes: dict[str, dict] = {}
        for sub in sorted(self._dir.glob("*/mensaje.json")) if self._dir.is_dir() else ():
            self._sumar(sub.parent.name)

    def _consultar(self, avanzo) -> list[str]:
        vigentes = []
        for mensaje in self._fuente.pendientes(100):
            avanzo()
            caso_id = f"reclasificacion-{de_id_externo(mensaje.id_externo)}"
            if caso_id not in self._motor.casos and not self._traer(caso_id, mensaje):
                continue
            vigentes.append(caso_id)
        return vigentes

    def _aplicar(self, vigentes: list[str]) -> None:
        with self._candado:
            self._vigentes = vigentes

    def _traer(self, caso_id: str, mensaje) -> bool:
        try:
            solicitud, _ = self._fuente.descargar(mensaje)
        except MensajeNoDisponible:
            return False
        carpeta = self._dir / caso_id
        carpeta.mkdir(parents=True, exist_ok=True)
        datos = como_json(solicitud)
        datos["reclasificacion"]["correos"] = self._correos(solicitud)
        temporal = carpeta / f".{bandeja.MENSAJE_JSON}.{threading.get_ident()}"
        temporal.write_text(json.dumps(datos, ensure_ascii=False), encoding="utf-8")
        temporal.replace(carpeta / bandeja.MENSAJE_JSON)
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
            self._resumenes.pop(caso_id, None)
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

    def resumen(self, caso: bandeja.CasoBandeja) -> dict:
        with self._candado:
            hecho = self._resumenes.get(caso.id)
        if hecho is None:
            hecho = resumen(caso)
            with self._candado:
                self._resumenes[caso.id] = hecho
        return hecho

    def estado(self) -> dict:
        return {**self._estado(), "total": len(self.lista())}


def resumen(caso: bandeja.CasoBandeja) -> dict:
    datos = json.loads(caso.ruta_mensaje.read_text(encoding="utf-8")).get("reclasificacion") or {}
    return {"numero_pqrd": datos.get("numero_pqrd"), "fecha_pqrd": datos.get("fecha_pqrd"),
            "estado": datos.get("estado"), "documentos": len(datos.get("documentos") or []),
            "relacionados": len(datos.get("radicados_ml") or []), "correos": len(datos.get("correos") or [])}

