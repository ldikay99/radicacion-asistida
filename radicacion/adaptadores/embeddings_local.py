"""Embeddings locales deterministas (sin modelos externos ni red)."""
from __future__ import annotations

import hashlib
import math
import re

from radicacion.texto import plegar
from collections import Counter
from functools import lru_cache

import numpy as np

MODELO = "local-hashing-ngramas-v1"
_PALABRA = re.compile(r"[a-z0-9]+")
_PESO_PALABRA = 2.0
_PESO_NGRAMA = 1.0


def _ngramas(palabra: str, minimo: int = 3, maximo: int = 5) -> list[str]:
    con_bordes = f"<{palabra}>"
    return [
        con_bordes[i : i + n]
        for n in range(minimo, maximo + 1)
        for i in range(len(con_bordes) - n + 1)
    ]


@lru_cache(maxsize=200_000)
def _proyeccion(rasgo: str, dimension: int) -> tuple[int, float]:
    resumen = int.from_bytes(hashlib.blake2b(rasgo.encode("utf-8"), digest_size=8).digest(), "big")
    signo = 1.0 if (resumen >> 63) & 1 else -1.0
    return resumen % dimension, signo


class EmbeddingsLocal:
    """Implementa el puerto ``Embeddings`` de forma determinista. Útil para desarrollo y pruebas."""

    def __init__(self, dimension: int = 256) -> None:
        if dimension < 16:
            raise ValueError("la dimensión mínima es 16")
        self.modelo = MODELO
        self.dimension = dimension

    def vectorizar(self, textos: list[str]) -> list[list[float]]:
        return [self._vector(t).tolist() for t in textos]

    def _rasgos(self, texto: str) -> Counter[str]:
        rasgos: Counter[str] = Counter()
        for palabra in _PALABRA.findall(plegar(texto)):
            rasgos[f"p:{palabra}"] += 1
            for ngrama in _ngramas(palabra):
                rasgos[f"c:{ngrama}"] += 1
        return rasgos

    def _vector(self, texto: str) -> np.ndarray:
        vector = np.zeros(self.dimension, dtype=np.float64)
        for rasgo, frecuencia in self._rasgos(texto).items():
            indice, signo = _proyeccion(rasgo, self.dimension)
            peso = _PESO_PALABRA if rasgo.startswith("p:") else _PESO_NGRAMA
            vector[indice] += signo * peso * (1.0 + math.log(frecuencia))
        norma = float(np.linalg.norm(vector))
        return vector / norma if norma > 0 else vector
