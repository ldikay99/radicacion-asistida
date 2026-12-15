"""CSV/TSV con fórmulas: advertencia `csv_formula` (sin bloquear); SYLK disfrazado de CSV se bloquea."""
from __future__ import annotations

import pytest

from radicacion.config import Config
from radicacion.seguridad import validar_anexo

pytestmark = pytest.mark.seguridad


@pytest.fixture
def cfg() -> Config:
    return Config()


def _codigos(hallazgos, severidad: str | None = None) -> set[str]:
    return {h.codigo for h in hallazgos if severidad is None or h.severidad == severidad}


EJECUTABLES = {
    "dde": ("reporte.csv", b"nombre,valor\r\nprueba,=cmd|' /C echo prueba'!A0\r\n"),
    "arroba": ("reporte.csv", b"nombre,valor\r\nprueba,@SUM(1+1)*cmd|' /C echo prueba'!A0\r\n"),
    "mas": ("reporte.csv", b"nombre,valor\r\nprueba,+cmd|' /C echo prueba'!A0\r\n"),
    "menos": ("reporte.csv", b"nombre,valor\r\nprueba,-2+3+cmd|' /C echo prueba'!A0\r\n"),
    "entre_comillas": ("reporte.csv", b"nombre,valor\r\nprueba,\"=cmd|' /C echo prueba'!A0\"\r\n"),
    "punto_y_coma": ("reporte.csv", b"nombre;valor\r\nprueba;=cmd|' /C echo prueba'!A0\r\n"),
    "tsv": ("reporte.tsv", b"nombre\tvalor\r\nprueba\t=cmd|' /C echo prueba'!A0\r\n"),
    "comillas_con_salto": ("reporte.csv", b'nota,valor\n"linea 1\nlinea 2","=1+cmd|\'/c x\'!A0"\n'),
    "webservice": ("reporte.csv", b'nombre,valor\nprueba,=WEBSERVICE("http://servidor-ejemplo.invalid/x")\n'),
    "comillas_dobles_escapadas": ("reporte.csv", b'nombre,valor\nprueba,"=cmd|\'/C echo ""x""\'!A0"\n'),
}

FORMULAS = {
    "tabulador": ("reporte.csv", b'nombre,valor\r\nprueba,\t=HYPERLINK("http://servidor-ejemplo.invalid","clic")\r\n'),
    "primera_celda": ("reporte.csv", b'=HYPERLINK("http://servidor-ejemplo.invalid")\nvalor\n'),
    "suma": ("reporte.csv", b"concepto,valor\nTotal,=SUMA(B2:B9)\n"),
    "barra_dentro_de_texto": ("reporte.csv", b'nombre,valor\nprueba,="a|b"&"c"\n'),
}


@pytest.mark.parametrize("variante", sorted(EJECUTABLES))
def test_csv_con_formula_que_ejecuta_comandos_se_bloquea(cfg, variante):
    nombre, contenido = EJECUTABLES[variante]
    h = validar_anexo(nombre, contenido, cfg, renombrable=True)
    assert "csv_formula_ejecutable" in _codigos(h, "cuarentena")


@pytest.mark.parametrize("variante", sorted(FORMULAS))
def test_csv_con_formula_es_advertencia_y_no_bloquea(cfg, variante):
    nombre, contenido = FORMULAS[variante]
    h = validar_anexo(nombre, contenido, cfg, renombrable=True)
    assert "csv_formula" in _codigos(h, "advertencia") and not _codigos(h, "bloqueante")


LEGITIMOS = {
    "numeros_negativos": ("saldos.csv", b"fecha,valor\n2026-01-01,-15000\n2026-01-02,+2500.50\n2026-01-03,-3,5\n"),
    "telefonos": ("contactos.csv", b"nombre;telefono\nAna;+57 300 1234567\nLuis;+573001234567\n"),
    "texto_con_igual_al_medio": ("notas.csv", b"campo,valor\nformula,a=b+c\nresta,10 - 2\n"),
    "cabecera_id_punto_y_coma": ("afiliados.csv", b"ID;Primer nombre;Programa\n1;Ana;PCL\nC;Y1;sin datos\n"),
    "cabecera_id_p": ("afiliados.csv", b"ID;Programa;Valor\n1;Rehabilitacion;150000\n"),
    "tsv_normal": ("datos.tsv", b"nombre\tvalor\nAna\t150000\n"),
}


@pytest.mark.parametrize("variante", sorted(LEGITIMOS))
def test_csv_legitimo_no_tiene_hallazgos(cfg, variante):
    nombre, contenido = LEGITIMOS[variante]
    h = validar_anexo(nombre, contenido, cfg, renombrable=True)
    assert not _codigos(h, "bloqueante") and "csv_formula" not in _codigos(h)


@pytest.mark.parametrize("contenido", [
    b"ID;P\r\nC;Y1;X1;E=cmd|' /C echo prueba'!A0\r\nE\r\n",
    b"ID;PWXL;N;E\r\nC;X1;Y1;K\"hola\"\r\nC;X2;E1+1\r\nE\r\n",
])
def test_sylk_disfrazado_de_csv_se_bloquea(cfg, contenido):
    assert "sylk_disfrazado" in _codigos(validar_anexo("reporte.csv", contenido, cfg, renombrable=True), "cuarentena")
