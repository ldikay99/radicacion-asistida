"""Embeddings con Vertex AI (producción)."""
from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

log = logging.getLogger(__name__)

_LOTE_MAXIMO = 100
TIEMPO_MAXIMO_S = 30.0


def _exceso_de_tokens(error: Exception) -> bool:
    codigo = getattr(error, "code", None) or getattr(error, "status_code", None)
    return codigo == 400 and "token" in str(error).lower()


class EmbeddingsVertex:
    """Implementa el puerto ``Embeddings`` con ``text-multilingual-embedding-002`` (768 dimensiones)."""

    def __init__(self, modelo: str = "text-multilingual-embedding-002", *, proyecto: str | None = None,
                 ubicacion: str = "us-central1", dimension: int = 768, tarea: str = "RETRIEVAL_DOCUMENT",
                 cliente: Any | None = None, timeout_s: float = TIEMPO_MAXIMO_S) -> None:
        if timeout_s <= 0:
            raise ValueError("el tiempo máximo de los vectores debe ser positivo")
        self.modelo = modelo
        self.proyecto = proyecto
        self.ubicacion = ubicacion
        self.dimension = dimension
        self.tarea = tarea
        self.timeout_s = timeout_s
        self._cliente = cliente
        self._vectorizar_lote: Callable[[list[str]], list[list[float]]] | None = None

    def vectorizar(self, textos: list[str]) -> list[list[float]]:
        if not textos:
            return []
        funcion = self._funcion()
        vectores: list[list[float]] = []
        for inicio in range(0, len(textos), _LOTE_MAXIMO):
            vectores.extend(self._por_partes(funcion, textos[inicio : inicio + _LOTE_MAXIMO]))
        if any(len(v) != self.dimension for v in vectores):
            raise ValueError("el modelo devolvió vectores con una dimensión inesperada")
        return vectores

    @classmethod
    def _por_partes(cls, funcion: Callable[[list[str]], list[list[float]]], textos: list[str]) -> list[list[float]]:
        try:
            return funcion(textos)
        except Exception as error:
            if len(textos) < 2 or not _exceso_de_tokens(error):
                raise
            mitad = len(textos) // 2
            log.info("embeddings: lote de %d textos excede los tokens por petición; se parte en dos", len(textos))
            return cls._por_partes(funcion, textos[:mitad]) + cls._por_partes(funcion, textos[mitad:])

    def _funcion(self) -> Callable[[list[str]], list[list[float]]]:
        if self._vectorizar_lote is None:
            self._vectorizar_lote = self._con_genai() if self._cliente is not None else self._crear()
        return self._vectorizar_lote

    def _crear(self) -> Callable[[list[str]], list[list[float]]]:
        try:
            from google import genai  # noqa: PLC0415
        except ImportError:
            log.info("google-genai no disponible; se usa el SDK vertexai")
            return self._con_vertexai()
        from radicacion.adaptadores.cliente_genai import crear_cliente  # noqa: PLC0415
        self._cliente = crear_cliente(genai, proyecto=self.proyecto, region=self.ubicacion,
                                      http_options=genai.types.HttpOptions(timeout=round(self.timeout_s * 1000)))
        return self._con_genai()

    def _con_genai(self) -> Callable[[list[str]], list[list[float]]]:
        def lote(textos: list[str]) -> list[list[float]]:
            config = {"task_type": self.tarea, "output_dimensionality": self.dimension}
            respuesta = self._cliente.models.embed_content(model=self.modelo, contents=textos, config=config)
            return [list(e.values) for e in respuesta.embeddings]
        return lote

    def _con_vertexai(self) -> Callable[[list[str]], list[list[float]]]:
        import vertexai  # noqa: PLC0415
        from vertexai.language_models import TextEmbeddingInput, TextEmbeddingModel  # noqa: PLC0415

        vertexai.init(project=self.proyecto, location=self.ubicacion)
        modelo = TextEmbeddingModel.from_pretrained(self.modelo)

        def lote(textos: list[str]) -> list[list[float]]:
            entradas = [TextEmbeddingInput(t, self.tarea) for t in textos]
            return [list(e.values) for e in modelo.get_embeddings(entradas, output_dimensionality=self.dimension)]
        return lote
