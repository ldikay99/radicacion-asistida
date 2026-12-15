"""Funciones puras de la recuperación: normalización, RRF, sinónimos y padre-hijo."""
from __future__ import annotations

from radicacion.base_conocimiento.recuperacion import adjuntar_padres, expandir_consulta, fusion_rrf
from radicacion.base_conocimiento.sqlite_local import expresion_fts
from radicacion.base_conocimiento.texto import compactar, palabras, preparar_consulta, tokens_exactos
from radicacion.dominio.modelos import Fragmento, TipoDocumento


def _frag(i: str, padre: str | None = None) -> Fragmento:
    return Fragmento(id=i, solicitud_id="sol_1", documento_id="cuerpo", documento_nombre="cuerpo",
                     tipo_documento=TipoDocumento.CUERPO, texto=f"texto {i}", padre_id=padre)


def test_compactar_une_miles_y_siglas():
    assert compactar("C.C. 1.023.456.789") == "cc 1023456789"
    assert compactar("Cédula 1 023 456 789") == "cedula 1023456789"
    assert compactar("artículos 1, 2 y 3") == "articulos 1, 2 y 3"


def test_tokens_exactos_solo_con_digitos():
    assert tokens_exactos("cédula 1.023.456.789 y radicado 2024-ML-000123, siniestro 55") == [
        "1023456789", "2024-ml-000123"]
    assert tokens_exactos("' OR 1=1 --") == []


def test_palabras_sin_vacias_ni_tildes():
    assert palabras("¿Cuál es la cédula del trabajador?") == ["cedula", "trabajador"]


def test_preparar_consulta_y_expresion_fts_segura():
    consulta = preparar_consulta('"tutela" NEAR(dictamen*) OR 1=1; DROP TABLE x --')
    expresion = expresion_fts(consulta.raices)
    for termino in expresion.split(" OR "):
        assert termino.startswith('"') and termino.rstrip("*").endswith('"')
    assert "NEAR" not in expresion and ";" not in expresion


def test_fusion_rrf_premia_coincidencias_en_varios_canales():
    fusion = fusion_rrf([[("a", 9), ("b", 5)], [("b", 3.0), ("c", 1.0)], [("b", 0.9), ("a", 0.5)]], k=60)
    assert [i for i, _ in fusion] == ["b", "a", "c"]
    assert fusion[0][1] == 1 / 62 + 1 / 61 + 1 / 61


def test_expandir_consulta_con_sinonimos():
    expandida = expandir_consulta("número de cédula del afectado")
    assert expandida is not None
    for termino in ("documento", "cc", "identificacion", "trabajador"):
        assert termino in expandida
    assert expandir_consulta("PQRD") and "queja" in expandir_consulta("PQRD")
    assert expandir_consulta("zzz qqq") is None


def test_adjuntar_padres_sin_duplicar_y_con_tope():
    padre = _frag("p")
    hijos = [_frag("h1", "p"), _frag("h2", "p"), _frag("x")]
    salida = adjuntar_padres(hijos, {"p": padre}, k=8)
    assert [f.id for f in salida] == ["p", "h1", "h2", "x"]
    assert [f.id for f in adjuntar_padres(hijos, {"p": padre}, k=2)] == ["p", "h1"]
    assert [f.id for f in adjuntar_padres(hijos, {"p": padre}, k=1)] == ["h1"]


def test_el_vector_de_cada_consulta_se_calcula_una_vez():
    from radicacion.adaptadores.embeddings_local import EmbeddingsLocal
    from radicacion.base_conocimiento.sqlite_local import BaseConocimientoSQLite

    class Contador(EmbeddingsLocal):
        textos: list[str] = []

        def vectorizar(self, textos: list[str]) -> list[list[float]]:
            Contador.textos.extend(textos)
            return super().vectorizar(textos)

    kb = BaseConocimientoSQLite(":memory:", Contador(dimension=16))
    for sid in ("sol_1", "sol_2"):
        kb.guardar_fragmentos([Fragmento(id=f"{sid}_a", solicitud_id=sid, documento_id="cuerpo",
                                         documento_nombre="cuerpo", tipo_documento=TipoDocumento.CUERPO,
                                         texto="Dictamen de la junta regional")])
        kb.buscar(sid, "dictamen junta", k=2)
    assert Contador.textos.count(preparar_consulta("dictamen junta").texto) == 1
