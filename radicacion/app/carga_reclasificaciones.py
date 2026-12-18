from __future__ import annotations

import hashlib
import logging
import re
from collections import Counter
from collections.abc import Collection, Iterable
from datetime import date
from functools import partial
from typing import Any, Protocol

from radicacion.adaptadores.ejemplos_sqlite import EjemploIndexado
from radicacion.app.carga_ejemplos import Destino, lotes
from radicacion.base_conocimiento.ejemplos import Seudonimizador, apto
from radicacion.p2_analisis.pertinencia import (
    APROBADA,
    RECHAZADA,
    respuesta_seudonima,
    texto_reclasificacion,
)
from radicacion.puertos import Embeddings
from radicacion.texto import plegar

log = logging.getLogger(__name__)

# Rechazos por trámite y no por contenido: no enseñan qué corresponde a Medicina Laboral.
_DE_TRAMITE = re.compile(
    r"vencimiento del plazo|herramienta|directriz|no permite|sin observaci|justificaci|rechazo de prueba")
_DUPLICADO = re.compile(r"duplicad")


class Decididas(Protocol):
    def decididas(self, desde: date, hasta: date) -> list[dict[str, Any]]: ...


def id_ejemplo(reclasificacion_id: int) -> str:
    return "rc_" + hashlib.sha256(f"reclasificacion:{reclasificacion_id}".encode()).hexdigest()[:24]


def etiqueta(fila: dict[str, Any]) -> str | None:
    if fila["estado"] == "APROBADA":
        return APROBADA
    respuesta = plegar(fila.get("motivo_rechazo") or "")
    if fila["estado"] != "RECHAZADA" or not respuesta.strip() or _DE_TRAMITE.search(respuesta):
        return None
    # Medicina Laboral lo reconoce como suyo y lo rechaza solo por estar ya radicado.
    return APROBADA if _DUPLICADO.search(respuesta) else RECHAZADA


def cargar(fuente: Decididas, destino: Destino, embeddings: Embeddings, *, lexico: Iterable[str], desde: date,
           hasta: date, excluir: Collection[int] = ()) -> dict:
    seudonimizar = Seudonimizador(lexico)
    destino.guardar_lexico(seudonimizar.lexico)
    existentes = destino.ids()
    conteo: Counter[str] = Counter()
    nuevos: list[EjemploIndexado] = []
    for f in fuente.decididas(desde, hasta):
        ejemplo = id_ejemplo(f["id"])
        if f["id"] in excluir:
            conteo["excluidos"] += 1
            continue
        if ejemplo in existentes:
            conteo["ya_cargados"] += 1
            continue
        clase = etiqueta(f)
        if clase is None:
            conteo["rechazos_de_tramite"] += 1
            continue
        nombres = [n for n in (f.get("nombre_remitente"), f.get("nombre_afectado")) if n]
        texto = seudonimizar(texto_reclasificacion(f.get("asunto_original"), f.get("texto_pqrd") or f.get("descripcion"),
                                                   f.get("motivo_reclasificacion") or f.get("nota")), nombres)
        if not apto(texto):
            conteo["descartados_por_contenido"] += 1
            continue
        respuesta = respuesta_seudonima(f.get("motivo_rechazo") or "", partial(seudonimizar, nombres=nombres)) \
            if clase == RECHAZADA else None
        fecha = f["fecha_respuesta"]
        nuevos.append(EjemploIndexado(ejemplo, texto, clase, fecha=fecha.date().isoformat() if hasattr(fecha, "date")
                                      else str(fecha)[:10], respuesta=respuesta))
        conteo[clase] += 1
    for lote in lotes(nuevos):
        destino.guardar(lote, embeddings.vectorizar([e.texto for e in lote]), embeddings.modelo)
        conteo["cargados"] += len(lote)
        log.info("reclasificaciones cargadas=%d de %d", conteo["cargados"], len(nuevos))
    return {"conteo": dict(conteo), "lexico": len(seudonimizar.lexico)}
