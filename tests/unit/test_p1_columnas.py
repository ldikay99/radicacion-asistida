"""P1 en tablas: el valor de cada celda es el dato de su encabezado (datos inventados)."""
from __future__ import annotations

import pytest
from test_p1_extraccion import valores

FILAS_ROTULADAS = (
    "NOMBRE: Ana Ficticia Gómez | TIPO DOC: CC | NÚMERO: 1000456123 | SINIESTRO: 601248753 | "
    "FECHA EVENTO: 14/08/2025 | PCL: 23,5% | NIT EMPRESA: 900.456.781-6 | ÁREA: Producción\n"
    "NOMBRE: Luis Ficticio Rojas | TIPO DOC: | NÚMERO: 1000999888 | SINIESTRO: | FECHA EVENTO: 14/08/2025 | PCL: | "
    "NIT EMPRESA: 9004567816 | ÁREA: Producción\n"
    "NOMBRE: Sofía Ficticia Ruiz | TIPO DOC: PA | NÚMERO: AB123456 | SINIESTRO: 1234567890123 | "
    "FECHA EVENTO: 03/02/2025 14:30 | PCL: 100% | NIT EMPRESA: 900.123.456 | ÁREA: Oficina\n"
    "NOMBRE: Marta Ficticia Díaz | TIPO DOC: CE | NÚMERO: 1.234.567 | SINIESTRO: 601248754 | FECHA EVENTO: | PCL: 50% | "
    "NIT EMPRESA: | ÁREA: Bodega")
TABULADA = ("NOMBRE\tTIPO DOC\tNÚMERO\tSINIESTRO\tNIT EMPRESA\n"
            "Ana Ficticia Gómez\tCC\t1000456123\t601248753\t900.456.781-6\n"
            "Luis Ficticio Rojas\t\t1000999888\t\t9004567816\n"
            "Sofía Ficticia Ruiz\tPA\tAB123456\t1234567890123\t900.123.456")
NITS = {"900456781", "9004567816", "900123456"}
SINIESTROS = {"601248753", "601248754", "1234567890123"}


@pytest.mark.parametrize("texto", [FILAS_ROTULADAS, TABULADA, TABULADA.replace("\t", " | ")])
def test_cada_valor_es_el_dato_de_su_columna(texto):
    documentos = valores(texto, "documento_identidad")
    assert not [d for d in documentos if d.split()[-1] in NITS | SINIESTROS]
    assert {"CC 1000456123", "ND 1000999888", "PA AB123456"} <= set(documentos)
    assert {"900456781", "900123456"} <= set(valores(texto, "nit"))
    assert {"601248753", "1234567890123"} <= set(valores(texto, "numero_siniestro"))


def test_el_tipo_sale_de_la_misma_fila_y_nunca_de_otra():
    documentos = valores(FILAS_ROTULADAS, "documento_identidad")
    assert "ND 1000999888" in documentos and "CC 1000999888" not in documentos and "PA 1000999888" not in documentos
    assert "CE 1234567" in documentos


def test_columna_nit_nunca_es_documento_de_persona():
    texto = "RAZÓN SOCIAL: Empresa Ficticia S.A.S. | NIT: 900.456.781-6 | TIPO DOC: CC"
    assert valores(texto, "documento_identidad") == []
    assert valores(texto, "nit") == ["900456781"]


@pytest.mark.parametrize("nombre", ["personas.xlsx", "personas.xlsm", "personas.xls", "personas.ods"])
def test_hojas_de_calculo_inventadas_ningun_documento_de_otra_columna(nombre):
    from pathlib import Path

    ruta = Path(__file__).parents[1] / "datos" / "formatos" / nombre
    if not ruta.is_file():
        pytest.skip("hojas de prueba no disponibles")
    pytest.importorskip("radicacion.p1_recepcion.formatos.hojas")
    from radicacion.config import Config
    from radicacion.dominio.modelos import TipoDocumento
    from radicacion.p1_recepcion.extraccion import extraer_datos
    from radicacion.p1_recepcion.formatos.despacho import extraer_en_trabajador
    from radicacion.p1_recepcion.fragmentacion import fragmentar
    from radicacion.p1_recepcion.lectura import TextoLeido
    from radicacion.seguridad import detectar_mime

    cfg = Config(aislar_lectura=False)
    contenido = ruta.read_bytes()
    doc = extraer_en_trabajador(contenido, detectar_mime(contenido, nombre), nombre, cfg, 0, None)
    textos = [TextoLeido(documento_id="d", documento_nombre=nombre, tipo_documento=TipoDocumento.ANEXO,
                         texto=p.texto, pagina=p.numero) for p in doc.paginas]
    documentos = {d.valor for d in extraer_datos(fragmentar("s", textos, cfg.max_caracteres_fragmento))
                  if d.campo == "documento_identidad"}
    assert not [d for d in documentos if d.split()[-1] in NITS | {"900456781", "900123456"} | SINIESTROS]
    assert {"CC 1000456123", "ND 1000999888", "CE 1234567", "TI 0012345678", "PA AB123456",
            "CC 1000000777"} <= documentos


def test_celda_con_su_tipo_escrito_se_lee_en_su_columna():
    texto = "Consumidor | Documento | Siniestro\nPedro Ficticio Ruiz | CC 1000567890 | 590444555666\nEmpresa | NIT 900.456.781-6 | "
    assert "CC 1000567890" in valores(texto, "documento_identidad")
    assert valores(texto, "numero_siniestro") == ["590444555666"]
