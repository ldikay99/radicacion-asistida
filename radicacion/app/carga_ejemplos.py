"""Carga del índice de ejemplos de clasificación desde los radicados históricos de SGDEA (`cli cargar-ejemplos`)."""
from __future__ import annotations

import hashlib
import logging
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from datetime import date
from typing import Protocol

from radicacion.adaptadores.ejemplos_sqlite import EjemploIndexado
from radicacion.adaptadores.historico_sgdea import CANAL_MAIL, RadicadoHistorico
from radicacion.base_conocimiento.ejemplos import Seudonimizador, apto
from radicacion.campos.sgdea import decodificar
from radicacion.dominio.modelos import TipoGestion
from radicacion.puertos import Embeddings
from radicacion.reglas.catalogo import Catalogo

log = logging.getLogger(__name__)

MAX_TEXTOS_LOTE = 100
MAX_CARACTERES_LOTE = 40_000


class Historico(Protocol):
    def lexico_nombres(self) -> set[str]: ...
    def radicados(self, desde: date, hasta: date, excluir: Sequence[str] = (), excluir_usuarios: Sequence[int] = (),
                  canales: Sequence[int] = (CANAL_MAIL,)) -> Iterable[RadicadoHistorico]: ...


class Destino(Protocol):
    def ids(self) -> set[str]: ...
    def guardar(self, ejemplos: Sequence[EjemploIndexado], vectores: Sequence[Sequence[float]], modelo: str) -> None: ...
    def guardar_lexico(self, palabras: Iterable[str]) -> None: ...


def id_ejemplo(id_radicado: str) -> str:
    """Identificador seudónimo y estable del ejemplo (el número de radicado no se guarda)."""
    return "ej_" + hashlib.sha256(f"ejemplo:{id_radicado}".encode()).hexdigest()[:24]


def subtipo_ml(catalogo: Catalogo, codigo: int | None) -> str | None:
    definicion = catalogo.tipo(TipoGestion.MEDICINA_LABORAL)
    if definicion is None or codigo is None:
        return None
    return next((clave for clave, s in definicion.subtipos.items() if s.codigo_sgdea == codigo), None)


def tipo_remitente(catalogo: Catalogo, codigo: int | None) -> str | None:
    """Valor interno del tipo de remitente; el código que comparten familiar y tercero se registra como tercero."""
    if codigo is None:
        return None
    return decodificar(catalogo.campos["tipo_remitente"], str(codigo), (), preferido="tercero",
                       tramite=TipoGestion.MEDICINA_LABORAL).valor


def lotes(ejemplos: Sequence[EjemploIndexado], max_textos: int = MAX_TEXTOS_LOTE,
          max_caracteres: int = MAX_CARACTERES_LOTE) -> Iterator[list[EjemploIndexado]]:
    actual: list[EjemploIndexado] = []
    caracteres = 0
    for e in ejemplos:
        if actual and (len(actual) >= max_textos or caracteres + len(e.texto) > max_caracteres):
            yield actual
            actual, caracteres = [], 0
        actual.append(e)
        caracteres += len(e.texto)
    if actual:
        yield actual


def cargar(historico: Historico, destino: Destino, embeddings: Embeddings, catalogo: Catalogo, *, desde: date,
           hasta: date, excluir: Sequence[str] = (), excluir_usuarios: Sequence[int] = (),
           canales: Sequence[int] = (CANAL_MAIL,)) -> dict:
    seudonimizar = Seudonimizador(historico.lexico_nombres())
    destino.guardar_lexico(seudonimizar.lexico)
    existentes = destino.ids()
    conteo: Counter[str] = Counter()
    por_subtipo: Counter[str] = Counter()
    nuevos: list[EjemploIndexado] = []
    vistos: set[str] = set()
    for r in historico.radicados(desde, hasta, excluir, excluir_usuarios, canales):
        ejemplo = id_ejemplo(r.id_radicado)
        if ejemplo in existentes or ejemplo in vistos:
            conteo["ya_cargados"] += 1
            continue
        vistos.add(ejemplo)
        subtipo = subtipo_ml(catalogo, r.tipo_solicitud)
        if subtipo is None:
            conteo["sin_tipo_de_solicitud"] += 1
            continue
        texto = seudonimizar(r.descripcion, r.nombres)
        if not apto(texto):
            conteo["descartados_por_contenido"] += 1
            continue
        nuevos.append(EjemploIndexado(ejemplo, texto, TipoGestion.MEDICINA_LABORAL.value, subtipo,
                                      tipo_remitente(catalogo, r.tipo_remitente), r.fecha))
        por_subtipo[subtipo] += 1
    for lote in lotes(nuevos):
        destino.guardar(lote, embeddings.vectorizar([e.texto for e in lote]), embeddings.modelo)
        conteo["cargados"] += len(lote)
        log.info("ejemplos cargados=%d de %d", conteo["cargados"], len(nuevos))
    return {"conteo": dict(conteo), "por_subtipo": dict(por_subtipo), "lexico": len(seudonimizar.lexico)}
