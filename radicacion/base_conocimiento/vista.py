"""Vista en memoria de una solicitud de BigQuery: la solicitud."""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime

import numpy as np

from radicacion.base_conocimiento.recuperacion import Candidatos, Ranking
from radicacion.base_conocimiento.texto import ConsultaPreparada
from radicacion.dominio.modelos import DatoExtraido, Fragmento, Solicitud

ClaveDato = tuple[str, str, str]


@dataclass(frozen=True)
class FragmentoIndexado:
    fragmento: Fragmento
    insertado_en: datetime
    texto_compacto: str
    palabras: tuple[str, ...]
    vector: np.ndarray


@dataclass
class VistaSolicitud:
    solicitud: Solicitud | None = None
    cargada: bool = False
    fragmentos: dict[str, FragmentoIndexado] = field(default_factory=dict)
    datos: dict[ClaveDato, tuple[DatoExtraido, datetime]] = field(default_factory=dict)
    lectura_completa: bool = False
    escrituras: int = 0

    def agregar_fragmento(self, indexado: FragmentoIndexado) -> None:
        previo = self.fragmentos.get(indexado.fragmento.id)
        if previo is None or previo.insertado_en <= indexado.insertado_en:
            self.fragmentos[indexado.fragmento.id] = indexado

    def agregar_dato(self, dato: DatoExtraido, momento: datetime) -> None:
        """La última versión de cada campo + valor + fragmento, en el orden de su primera inserción."""
        clave = (dato.campo, dato.valor, dato.evidencia.fragmento_id)
        previo = self.datos.get(clave)
        self.datos[clave] = (dato, min(previo[1], momento) if previo else momento)

    def lista_fragmentos(self) -> list[Fragmento]:
        ordenados = sorted(self.fragmentos.values(), key=lambda f: (f.fragmento.orden, f.insertado_en, f.fragmento.id))
        return [f.fragmento for f in ordenados]

    def lista_datos(self) -> list[DatoExtraido]:
        return [d for d, _ in sorted(self.datos.values(), key=lambda par: par[1])]

    def por_ids(self, ids: list[str] | tuple[str, ...]) -> dict[str, Fragmento]:
        return {i: self.fragmentos[i].fragmento for i in ids if i in self.fragmentos}

    def candidatos(self, consulta: ConsultaPreparada, vector: list[float], limite: int,
                   similitud_minima: float) -> Candidatos:
        indexados = list(self.fragmentos.values())
        exactos = {f.fragmento.id: float(sum(t in f.texto_compacto for t in consulta.exactos)) for f in indexados}
        palabras = {f.fragmento.id: float(sum(any(w.startswith(r) for w in f.palabras) for r in consulta.raices))
                    for f in indexados}
        canales = [self._mejores({i: p for i, p in exactos.items() if p > 0}, limite),
                   self._mejores({i: p for i, p in palabras.items() if p > 0}, limite),
                   self._mejores(self._similitudes(indexados, vector, similitud_minima), limite)]
        encontrados = {i for canal in canales for i, _ in canal}
        return Candidatos(*canales, {i: self.fragmentos[i].fragmento for i in encontrados})

    def _mejores(self, puntajes: dict[str, float], limite: int) -> Ranking:
        orden = sorted(puntajes.items(), key=lambda par: (-par[1], self.fragmentos[par[0]].fragmento.orden))
        return orden[:limite]

    @staticmethod
    def _similitudes(indexados: list[FragmentoIndexado], vector: list[float],
                     similitud_minima: float) -> dict[str, float]:
        consulta = np.asarray(vector, dtype=np.float32)
        norma = float(np.linalg.norm(consulta))
        utiles = [f for f in indexados if f.vector.size == consulta.size and np.any(f.vector)]
        if norma == 0 or not utiles:
            return {}
        matriz = np.vstack([f.vector for f in utiles])
        similitudes = (matriz @ consulta) / (np.linalg.norm(matriz, axis=1) * norma)
        return {f.fragmento.id: float(s) for f, s in zip(utiles, similitudes.tolist(), strict=True)
                if s >= similitud_minima}


class CacheVistas:
    """Vistas por solicitud, las menos usadas se descartan al pasar de `maximo` (se vuelven a leer si hacen falta)."""

    def __init__(self, maximo: int) -> None:
        if maximo < 1:
            raise ValueError("la caché debe admitir al menos una vista")
        self._maximo = maximo
        self._vistas: OrderedDict[str, VistaSolicitud] = OrderedDict()

    def obtener(self, solicitud_id: str) -> VistaSolicitud | None:
        vista = self._vistas.get(solicitud_id)
        if vista is not None:
            self._vistas.move_to_end(solicitud_id)
        return vista

    def descartar(self, solicitud_id: str) -> None:
        self._vistas.pop(solicitud_id, None)

    def asegurar(self, solicitud_id: str) -> VistaSolicitud:
        vista = self.obtener(solicitud_id)
        if vista is None:
            vista = self._vistas[solicitud_id] = VistaSolicitud()
            while len(self._vistas) > self._maximo:
                self._vistas.popitem(last=False)
        return vista
