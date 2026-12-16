from __future__ import annotations

from datetime import date

import pytest

from radicacion.texto import buscar_fechas, fechas_en, plegar

D = date(2026, 3, 15)


@pytest.mark.parametrize("texto", [
    "15/03/2026", "15-03-2026", "15.03.2026", "2026-03-15", "15 de marzo de 2026", "15 de Marzo del 2026",
    "15º de marzo de 2026", "15-mar-2026", "15 mar 2026", "15 mar. 2026", "15/MAR/2026", "15 de mar de 2026",
    "marzo 15 de 2026", "Marzo 15, 2026", "marzo 15 2026",
])
def test_formatos_reconocidos(texto):
    assert fechas_en(f"Dictamen del {texto}.") == [D]


def test_septiembre_abreviado_y_setiembre():
    assert fechas_en("1 sept. 2026, 2 sep 2026 y 3 setiembre de 2026") == [date(2026, 9, 1), date(2026, 9, 2), date(2026, 9, 3)]


@pytest.mark.parametrize("texto", [
    "cédula 1.023.456.789", "valor $ 12.345.678", "15/03-2026", "32/01/2026", "15 marzo", "mar 2026",
    "el mar 15 olas", "29/02/2025", "NIT 900.123.456-7",
])
def test_no_confunde_otros_numeros(texto):
    assert fechas_en(texto) == []


def test_posiciones_validas_en_el_original():
    texto = "Dictamen emitido el 15 de MARZO de 2026 por la junta"
    (_, inicio, fin), = buscar_fechas(texto)
    assert texto[inicio:fin] == "15 de MARZO de 2026"


def test_plegar_conserva_longitud():
    texto = "Cédula Ñ １２ ﬁ"
    assert len(plegar(texto)) == len(texto) and plegar(texto).startswith("cedula n 12")


def _danado(texto: str) -> str:
    return "".join(bytes([b]).decode("cp1252", errors="ignore") or chr(b) for b in texto.encode("utf-8"))


def test_repara_tildes_y_enies_mal_codificadas():
    from radicacion.texto import reparar_codificacion

    for sano in ("información", "Peña Muñoz", "ÁÉÍÓÚÑ áéíóúñü", "N.º 12 — «cita» “texto” 5 €…", "¿Cómo está? ¡Bien!"):
        assert reparar_codificacion(_danado(sano)) == sano
        assert reparar_codificacion(_danado(_danado(sano))) == sano
        assert reparar_codificacion(sano) == sano
    assert reparar_codificacion("Señora: la informaciÃ³n llegó") == "Señora: la información llegó"


def test_lo_que_no_vuelve_exacto_no_se_toca():
    from radicacion.texto import reparar_codificacion

    for texto in ("MAÇÃO", "Ã", "SÃO PAULO", "â", "Â 5", "château", "Ã³"[:1] + "x", "25 °C ± 2", ""):
        assert reparar_codificacion(texto) == texto
