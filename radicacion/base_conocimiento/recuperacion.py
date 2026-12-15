"""Recuperación híbrida y correctiva, limitada SIEMPRE a una solicitud."""
from __future__ import annotations

import logging
import re
import threading
from collections import OrderedDict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from radicacion.base_conocimiento.texto import ConsultaPreparada, preparar_consulta
from radicacion.texto import plegar
from radicacion.dominio.modelos import Fragmento
from radicacion.puertos import Embeddings

log = logging.getLogger(__name__)

K_RRF = 60
K_MAXIMO = 50
MAX_VECTORES_CONSULTA = 512

SINONIMOS: tuple[tuple[str, ...], ...] = (
    ("cedula", "documento", "cc", "identificacion", "documento de identidad", "cedula de ciudadania"),
    ("siniestro", "evento", "accidente", "accidente de trabajo", "atel"),
    ("dictamen", "calificacion", "pcl", "perdida de capacidad laboral"),
    ("tutela", "accion de tutela", "amparo"),
    ("queja", "reclamo", "pqrd", "pqrs", "pqr", "peticion", "derecho de peticion"),
    ("radicado", "numero de radicado", "consecutivo"),
    ("nit", "identificacion tributaria"),
    ("empleador", "empresa", "razon social"),
    ("afiliado", "trabajador", "afectado", "paciente", "accionante"),
    ("juzgado", "despacho judicial", "tribunal"),
    ("fallo", "sentencia", "providencia"),
    ("recurso", "apelacion", "reposicion", "controversia"),
    ("incapacidad", "incapacidad temporal"),
    ("junta", "junta regional", "junta nacional"),
)

Ranking = list[tuple[str, float]]


@dataclass
class Candidatos:
    """Lo que devuelve un backend para una consulta: un ranking por canal y los fragmentos encontrados."""
    exactos: Ranking = field(default_factory=list)
    palabras: Ranking = field(default_factory=list)
    significado: Ranking = field(default_factory=list)
    fragmentos: dict[str, Fragmento] = field(default_factory=dict)


class FuenteCandidatos(Protocol):
    """Lo mínimo que un backend (SQLite, BigQuery) aporta a la recuperación. Todo filtrado por solicitud."""
    def candidatos(self, solicitud_id: str, consulta: ConsultaPreparada, vector: list[float],
                   limite: int, similitud_minima: float) -> Candidatos: ...
    def por_ids(self, solicitud_id: str, ids: Sequence[str]) -> dict[str, Fragmento]: ...
    def primeros(self, solicitud_id: str, limite: int) -> list[Fragmento]: ...


@dataclass
class ResultadoBusqueda:
    fragmentos: list[Fragmento]
    estrategia: str
    consulta_usada: str
    puntajes: dict[str, float] = field(default_factory=dict)


def fusion_rrf(rankings: Iterable[Ranking], k: int = K_RRF) -> list[tuple[str, float]]:
    """Reciprocal Rank Fusion. Empates: se respeta el orden de primera aparición."""
    puntajes: dict[str, float] = {}
    for ranking in rankings:
        for rango, (fragmento_id, _) in enumerate(ranking, start=1):
            puntajes[fragmento_id] = puntajes.get(fragmento_id, 0.0) + 1.0 / (k + rango)
    return sorted(puntajes.items(), key=lambda par: par[1], reverse=True)


def _contiene_termino(texto_normalizado: str, termino: str) -> bool:
    return re.search(rf"(?<![a-z0-9]){re.escape(termino)}(?![a-z0-9])", texto_normalizado) is not None


def expandir_consulta(consulta: str, sinonimos: Sequence[Sequence[str]] = SINONIMOS) -> str | None:
    """Agrega los sinónimos de los términos presentes. Devuelve None si no hay nada que agregar."""
    normalizada = plegar(consulta)
    agregados: list[str] = []
    for grupo in sinonimos:
        if any(_contiene_termino(normalizada, t) for t in grupo):
            agregados.extend(t for t in grupo if not _contiene_termino(normalizada, t) and t not in agregados)
    return f"{consulta} {' '.join(agregados)}" if agregados else None


def adjuntar_padres(ordenados: Sequence[Fragmento], padres: dict[str, Fragmento], k: int) -> list[Fragmento]:
    """Antepone a cada hijo su padre (si está disponible), sin duplicar y sin pasar de ``k``."""
    salida: list[Fragmento] = []
    incluidos: set[str] = set()
    for fragmento in ordenados:
        if len(salida) >= k:
            break
        padre = padres.get(fragmento.padre_id or "")
        if padre and padre.id not in incluidos and len(salida) + 2 <= k:
            salida.append(padre)
            incluidos.add(padre.id)
        if fragmento.id not in incluidos:
            salida.append(fragmento)
            incluidos.add(fragmento.id)
    return salida


class RecuperadorHibrido:
    """Búsqueda híbrida (exacta + palabras + significado) con fusión RRF y corrección."""

    def __init__(self, fuente: FuenteCandidatos, embeddings: Embeddings, *,
                 similitud_minima: float = 0.15, umbral_semantico: float = 0.35) -> None:
        self._fuente = fuente
        self._embeddings = embeddings
        self.similitud_minima = similitud_minima
        self.umbral_semantico = umbral_semantico
        self._vectores: OrderedDict[str, list[float]] = OrderedDict()
        self._candado = threading.Lock()

    def buscar(self, solicitud_id: str, consulta: str, k: int = 8) -> list[Fragmento]:
        return self.buscar_detallado(solicitud_id, consulta, k).fragmentos

    def buscar_detallado(self, solicitud_id: str, consulta: str, k: int = 8) -> ResultadoBusqueda:
        k = max(0, min(int(k), K_MAXIMO))
        if not solicitud_id or k == 0:
            return ResultadoBusqueda([], "vacia", consulta or "")
        resultado = self._intentar(solicitud_id, consulta, k, "directa")
        if not resultado[1]:
            expandida = expandir_consulta(consulta or "")
            if expandida:
                segundo = self._intentar(solicitud_id, expandida, k, "expandida")
                if segundo[0].fragmentos or not resultado[0].fragmentos:
                    resultado = segundo
        busqueda = resultado[0]
        if not busqueda.fragmentos:
            busqueda = ResultadoBusqueda(self._seguros(solicitud_id, self._fuente.primeros(solicitud_id, k)),
                                         "respaldo_orden", consulta or "")
        log.info("kb.buscar solicitud=%r estrategia=%s resultados=%d", solicitud_id,
                 busqueda.estrategia, len(busqueda.fragmentos))
        return busqueda

    def _intentar(self, solicitud_id: str, consulta: str, k: int, estrategia: str) -> tuple[ResultadoBusqueda, bool]:
        preparada = preparar_consulta(consulta)
        if preparada.vacia:
            return ResultadoBusqueda([], estrategia, consulta), False
        vector = self._vector(preparada.texto)
        candidatos = self._fuente.candidatos(solicitud_id, preparada, vector, max(4 * k, 20),
                                             self.similitud_minima)
        disponibles = {f.id: f for f in self._seguros(solicitud_id, candidatos.fragmentos.values())}
        canales = [[par for par in canal if par[0] in disponibles]
                   for canal in (candidatos.exactos, candidatos.palabras, candidatos.significado)]
        fusion = fusion_rrf(canales)
        ordenados = [disponibles[i] for i, _ in fusion][:k]
        fragmentos = adjuntar_padres(ordenados, self._padres(solicitud_id, ordenados, disponibles), k)
        fuerte = self._es_fuerte(Candidatos(*canales))
        return ResultadoBusqueda(fragmentos, estrategia, consulta, dict(fusion)), fuerte

    def _vector(self, texto: str) -> list[float]:
        with self._candado:
            if texto in self._vectores:
                self._vectores.move_to_end(texto)
                return self._vectores[texto]
        vector = self._embeddings.vectorizar([texto])[0]
        with self._candado:
            self._vectores[texto] = vector
            while len(self._vectores) > MAX_VECTORES_CONSULTA:
                self._vectores.popitem(last=False)
        return vector

    def _es_fuerte(self, candidatos: Candidatos) -> bool:
        if candidatos.exactos or candidatos.palabras:
            return True
        mejor = max((p for _, p in candidatos.significado), default=0.0)
        return mejor >= self.umbral_semantico

    def _padres(self, solicitud_id: str, hijos: Sequence[Fragmento],
                disponibles: dict[str, Fragmento]) -> dict[str, Fragmento]:
        ids = {f.padre_id for f in hijos if f.padre_id}
        padres = {i: disponibles[i] for i in ids if i in disponibles}
        faltantes = sorted(ids - padres.keys())
        if faltantes:
            padres.update({f.id: f for f in self._seguros(solicitud_id, self._fuente.por_ids(solicitud_id, faltantes).values())})
        return padres

    @staticmethod
    def _seguros(solicitud_id: str, fragmentos: Iterable[Fragmento]) -> list[Fragmento]:
        """Control de aislamiento: nunca sale un fragmento de otra solicitud, aunque el backend falle."""
        todos = list(fragmentos)
        seguros = [f for f in todos if f.solicitud_id == solicitud_id]
        if len(seguros) < len(todos):
            log.warning("kb.aislamiento descartados=%d solicitud=%r", len(todos) - len(seguros), solicitud_id)
        return seguros
