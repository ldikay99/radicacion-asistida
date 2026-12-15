"""Embeddings locales (deterministas) y adaptador de Vertex con cliente falso."""
from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from radicacion.adaptadores.embeddings_local import EmbeddingsLocal
from radicacion.adaptadores.embeddings_vertex import EmbeddingsVertex
from radicacion.puertos import Embeddings


def _coseno(a: list[float], b: list[float]) -> float:
    return float(np.dot(a, b))


def test_cumple_puerto_y_dimension():
    emb = EmbeddingsLocal(dimension=128)
    assert isinstance(emb, Embeddings)
    vectores = emb.vectorizar(["uno", "dos"])
    assert len(vectores) == 2 and all(len(v) == 128 for v in vectores)


def test_es_determinista_entre_instancias():
    texto = "Solicitud de calificación de pérdida de capacidad laboral"
    assert EmbeddingsLocal().vectorizar([texto]) == EmbeddingsLocal().vectorizar([texto])


def test_normaliza_l2_y_texto_vacio():
    v, vacio = EmbeddingsLocal().vectorizar(["acción de tutela", "  "])
    assert np.linalg.norm(v) == pytest.approx(1.0)
    assert not any(vacio)


def test_ignora_tildes_y_mayusculas():
    a, b = EmbeddingsLocal().vectorizar(["CALIFICACIÓN DE INVALIDEZ", "calificacion de invalidez"])
    assert _coseno(a, b) == pytest.approx(1.0)


def test_similitud_ordenada_en_espanol():
    emb = EmbeddingsLocal()
    consulta, parecido, relacionado, ajeno = emb.vectorizar([
        "dictamen de calificación de pérdida de capacidad laboral",
        "copia del dictamen de calificacion de la perdida de capacidad",
        "la junta revisó la calificación del trabajador",
        "factura de compra de papelería y tóner",
    ])
    assert _coseno(consulta, parecido) > _coseno(consulta, relacionado) > _coseno(consulta, ajeno)
    assert _coseno(consulta, parecido) > 0.5


def test_tolera_plurales_y_errores_de_digitacion():
    emb = EmbeddingsLocal()
    base, plural, error, ajeno = emb.vectorizar(["siniestro", "siniestros", "sinietro", "papelería"])
    assert _coseno(base, plural) > _coseno(base, ajeno)
    assert _coseno(base, error) > _coseno(base, ajeno)


def test_dimension_minima():
    with pytest.raises(ValueError):
        EmbeddingsLocal(dimension=4)


class _ModelosFalsos:
    def __init__(self, dimension: int) -> None:
        self.dimension = dimension
        self.llamadas: list[dict] = []

    def embed_content(self, model: str, contents: list[str], config: dict) -> SimpleNamespace:
        self.llamadas.append({"model": model, "n": len(contents), "config": config})
        return SimpleNamespace(embeddings=[SimpleNamespace(values=[0.1] * self.dimension) for _ in contents])


def test_vertex_con_cliente_falso_procesa_por_lotes():
    modelos = _ModelosFalsos(dimension=8)
    emb = EmbeddingsVertex(dimension=8, cliente=SimpleNamespace(models=modelos))
    assert isinstance(emb, Embeddings)
    vectores = emb.vectorizar([f"texto {i}" for i in range(230)])
    assert len(vectores) == 230
    assert [ll["n"] for ll in modelos.llamadas] == [100, 100, 30]
    assert modelos.llamadas[0]["model"] == "text-multilingual-embedding-002"
    assert modelos.llamadas[0]["config"]["output_dimensionality"] == 8


def test_vertex_rechaza_dimension_inesperada():
    emb = EmbeddingsVertex(dimension=16, cliente=SimpleNamespace(models=_ModelosFalsos(dimension=8)))
    with pytest.raises(ValueError):
        emb.vectorizar(["hola"])


class _ErrorCliente(Exception):
    def __init__(self, mensaje: str, code: int) -> None:
        super().__init__(mensaje)
        self.code = code


class _ModelosConTopeDeTokens(_ModelosFalsos):
    """Rechaza (400) un lote cuyo texto total pasa de `tope` caracteres, como el servicio con sus tokens."""
    def __init__(self, dimension: int, tope: int) -> None:
        super().__init__(dimension)
        self.tope = tope
        self.lotes: list[list[str]] = []

    def embed_content(self, model: str, contents: list[str], config: dict) -> SimpleNamespace:
        if len(contents) > 1 and sum(len(c) for c in contents) > self.tope:
            raise _ErrorCliente("400 INVALID_ARGUMENT. Unable to submit request because the input token count is "
                                "28300 but the model supports up to 20000.", 400)
        self.lotes.append(list(contents))
        return super().embed_content(model, contents, config)


def test_vertex_parte_el_lote_que_excede_los_tokens_y_conserva_el_orden():
    modelos = _ModelosConTopeDeTokens(768, tope=1000)
    emb = EmbeddingsVertex(cliente=SimpleNamespace(models=modelos))
    textos = [f"texto {i} " + "x" * 90 for i in range(40)]
    vectores = emb.vectorizar(textos)
    assert len(vectores) == 40
    assert [t for lote in modelos.lotes for t in lote] == textos
    assert len(modelos.lotes) > 1 and all(sum(map(len, lote)) <= 1000 for lote in modelos.lotes)


def test_vertex_otro_error_no_se_reintenta_partiendo():
    class Caido(_ModelosFalsos):
        def embed_content(self, model, contents, config):
            raise _ErrorCliente("503 UNAVAILABLE", 503)
    emb = EmbeddingsVertex(cliente=SimpleNamespace(models=Caido(768)))
    with pytest.raises(_ErrorCliente):
        emb.vectorizar(["a", "b"])
