from __future__ import annotations

import io
import re
from datetime import date, datetime

import pytest
from openpyxl import Workbook

from radicacion.config import Config
from radicacion.dominio.modelos import TipoDocumento, TipoFragmento
from radicacion.p1_recepcion.extraccion import extraer_datos
from radicacion.p1_recepcion.formatos import celdas
from radicacion.p1_recepcion.formatos.base import Estado
from radicacion.p1_recepcion.formatos.despacho import extraer_en_trabajador
from radicacion.p1_recepcion.formatos.hojas import Hoja, texto_hoja
from radicacion.p1_recepcion.fragmentacion import fragmentar
from radicacion.p1_recepcion.lectura import TextoLeido
from radicacion.seguridad import detectar_mime, validar_anexo
from tests.formatos_sinteticos import fijo

PERSONAS = {
    "Ana Pérez Gómez": ("CC", "1000456123", "900.456.781-6"),
    "Luis Rojas": ("", "1000999888", "9004567816"),
    "Marta Díaz": ("CE", "1.234.567", ""),
    "Pedro Gil Torres": ("TI", "0012345678", ""),
    "Sofía Ruiz Peña": ("PA", "AB123456", "900.123.456"),
    "Juan Mora": ("CC", "1000000777", ""),
}
MIMES = {
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "xlsm": "application/vnd.ms-excel.sheet.macroEnabled.12",
    "xls": "application/vnd.ms-excel",
    "xlsb": "application/vnd.ms-excel.sheet.binary.macroEnabled.12",
    "ods": "application/vnd.oasis.opendocument.spreadsheet",
}


@pytest.fixture
def cfg() -> Config:
    return Config(aislar_lectura=False)


def _extraer(contenido: bytes, nombre: str, cfg: Config):
    return extraer_en_trabajador(contenido, detectar_mime(contenido, nombre), nombre, cfg, 0, None)


def _filas_rotuladas(texto: str) -> dict[str, dict[str, str]]:
    """Por persona: rótulo corto → valor, desde las líneas "encabezado: valor"."""
    filas = {}
    for linea in texto.split("\n"):
        if "NOMBRE: " not in linea:
            continue
        celdas_linea = {}
        for celda in linea.split(" | "):
            rotulo, _, valor = celda.partition(":")
            celdas_linea[rotulo.split(" / ")[-1].strip()] = valor.strip()
        filas[celdas_linea["NOMBRE"]] = celdas_linea
    return filas


@pytest.mark.parametrize("extension", list(MIMES))
def test_cada_persona_con_su_documento_y_sin_cruces_entre_columnas(cfg, extension):
    contenido = fijo(f"personas.{extension}")
    assert detectar_mime(contenido, f"personas.{extension}") == MIMES[extension]
    assert not [h for h in validar_anexo(f"personas.{extension}", contenido, cfg) if h.severidad == "bloqueante"]
    doc = _extraer(contenido, f"personas.{extension}", cfg)
    assert doc.estado == Estado.LEIDO and doc.total_paginas == 3
    filas = _filas_rotuladas(doc.paginas[0].texto)
    assert set(filas) == set(PERSONAS)
    for nombre, (tipo, numero, nit) in PERSONAS.items():
        fila = filas[nombre]
        assert fila["TIPO DOC"] == tipo and fila["NÚMERO"] == numero, (extension, nombre, fila)
        assert fila["NIT EMPRESA"].replace(".", "") == nit.replace(".", ""), (extension, nombre, fila)
        otros = {v for k, v in fila.items() if k != "NÚMERO"}
        assert numero not in otros
    texto = doc.paginas[0].texto
    assert "Luis Rojas |  | 1000999888 |  | 14/08/2025 |" in texto
    assert "DATOS DEL TRABAJADOR / NÚMERO: 1000999888" in texto
    assert "REPORTE DE TRABAJADORES - EMPRESA FICTICIA S.A.S." in texto.split("\n")[2]
    assert "E+" not in texto and "e+" not in texto and "00:00:00" not in texto


@pytest.mark.parametrize("extension", list(MIMES))
def test_valores_como_se_ven_en_la_celda(cfg, extension):
    texto = _extraer(fijo(f"personas.{extension}"), f"personas.{extension}", cfg).paginas[0].texto
    filas = _filas_rotuladas(texto)
    assert filas["Ana Pérez Gómez"]["FECHA EVENTO"] == "14/08/2025"
    assert filas["Ana Pérez Gómez"]["PCL"] == "23,5%"
    assert filas["Pedro Gil Torres"]["NÚMERO"] == "0012345678"
    assert filas["Pedro Gil Torres"]["FECHA EVENTO"] == "05/01/2024"
    assert filas["Sofía Ruiz Peña"]["SINIESTRO"] == "1234567890123"
    assert filas["Sofía Ruiz Peña"]["FECHA EVENTO"] == "03/02/2025 14:30"
    assert filas["Sofía Ruiz Peña"]["NIT EMPRESA"] == "900.123.456"
    assert filas["Juan Mora"]["NÚMERO"] == "1000000777"
    assert filas["Luis Rojas"]["ÁREA"] == "Producción"


@pytest.mark.parametrize("extension", list(MIMES))
def test_hoja_oculta_se_lee_y_se_marca(cfg, extension):
    doc = _extraer(fijo(f"personas.{extension}"), f"personas.{extension}", cfg)
    oculta = doc.paginas[1].texto
    assert oculta.startswith("Hoja: Oculta (oculta)") and "CÉDULA: 52123456" in oculta
    formulario = doc.paginas[2].texto
    assert "Nombre del afectado: Carlos Mejía" in formulario and "Cédula: 79123456" in formulario


@pytest.mark.parametrize("extension", list(MIMES))
def test_las_reglas_toman_el_documento_de_cada_fila(cfg, extension):
    """Del texto fragmentado como en P1: cada número sale con el tipo de SU fila; ninguno de otra columna."""
    doc = _extraer(fijo(f"personas.{extension}"), f"personas.{extension}", cfg)
    textos = [TextoLeido(documento_id="d", documento_nombre="personas", tipo_documento=TipoDocumento.ANEXO,
                         texto=p.texto, pagina=p.numero) for p in doc.paginas]
    fragmentos = fragmentar("s", textos, cfg.max_caracteres_fragmento)
    tablas = [f.texto for f in fragmentos if f.tipo == TipoFragmento.TABLA and "NOMBRE: " in f.texto]
    assert tablas and all(t.startswith("NOMBRE | TIPO DOC | NÚMERO") for t in tablas)
    documentos = {d.valor for d in extraer_datos(fragmentos) if d.campo == "documento_identidad"}
    assert {"CC 1000456123", "CE 1234567", "TI 0012345678", "CC 1000000777"} <= documentos
    assert not {d for d in documentos if d.endswith(("601248753", "601248754", "601248755"))}


def test_xlsb_formato_y_combinadas_de_los_registros():
    import zipfile

    from radicacion.p1_recepcion.formatos import xlsb

    with zipfile.ZipFile(io.BytesIO(fijo("personas.xlsb"))) as paquete:
        formatos = xlsb.formatos_de_estilo(paquete)
        partes = xlsb.partes_de_hojas(paquete)
        estilos = xlsb.estilos_de_hoja(paquete, partes["Trabajadores"], formatos)
    assert set(partes) >= {"Trabajadores", "Oculta"}
    assert "0000000000" in estilos.formatos.values() and "0.0%" in estilos.formatos.values()
    assert estilos.combinadas


@pytest.mark.parametrize("datos", [b"", bytes([0xFF] * 5), bytes([0x2C, 0x7F, 0, 0, 0]), bytes([0x00, 0x02, 0x01]),
                                   bytes(range(256)) * 4])
def test_xlsb_registros_danados_no_fallan(datos):
    """Partes dañadas o truncadas: sin formatos ni combinadas, sin excepción (los valores los lee calamine)."""
    import zipfile

    from radicacion.p1_recepcion.formatos import xlsb

    salida = io.BytesIO()
    with zipfile.ZipFile(salida, "w") as z:
        for parte in ("xl/styles.bin", "xl/workbook.bin", "xl/worksheets/sheet1.bin"):
            z.writestr(parte, datos)
        z.writestr("xl/_rels/workbook.bin.rels", datos or b"<x")
    with zipfile.ZipFile(salida) as paquete:
        assert isinstance(xlsb.formatos_de_estilo(paquete), list)
        assert xlsb.partes_de_hojas(paquete) == {}
        hoja = xlsb.estilos_de_hoja(paquete, "xl/worksheets/sheet1.bin", ["0000000000"] * 4)
        assert isinstance(hoja.formatos, dict) and isinstance(hoja.combinadas, list)


def test_csv_de_excel_con_punto_y_coma_cp1252_y_formula_como_texto(cfg):
    texto = ("NOMBRE;TIPO DOC;NÚMERO;NOTA\r\nAna Pérez Gómez;CC;1000456123;=HIPERVINCULO(\"x\")\r\n"
             "Luis Rojas;;1000999888;\r\n")
    doc = _extraer(texto.encode("cp1252"), "personas.csv", cfg)
    salida = doc.paginas[0].texto
    assert "Luis Rojas |  | 1000999888 |" in salida
    assert "NOMBRE: Ana Pérez Gómez | TIPO DOC: CC | NÚMERO: 1000456123 | NOTA: =HIPERVINCULO(\"x\")" in salida
    assert "TIPO DOC: | NÚMERO: 1000999888" in salida


def test_tsv_y_csv_en_utf16_con_marca(cfg):
    tsv = "NOMBRE\tNÚMERO\nAna\t1000456123\n".encode("utf-16")
    assert detectar_mime(tsv, "datos.tsv") == "text/plain"
    assert "NÚMERO: 1000456123" in _extraer(tsv, "datos.tsv", cfg).paginas[0].texto
    csv_coma = "NOMBRE,NÚMERO\nAna,1000456123\n".encode("utf-8-sig")
    assert "NOMBRE: Ana | NÚMERO: 1000456123" in _extraer(csv_coma, "datos.csv", cfg).paginas[0].texto


def test_un_csv_pequeno_no_baja_el_limite_de_campo_del_proceso(cfg):
    import csv
    antes = csv.field_size_limit()
    _extraer("A;B\n1;2\n".encode(), "corto.csv", cfg)
    assert csv.field_size_limit() == antes
    largo = "X" * (antes + 10)
    assert largo in _extraer(f"A;B\n{largo};2\n".encode(), "largo.csv", cfg).paginas[0].texto
    assert csv.field_size_limit() > antes


@pytest.mark.parametrize("valor,formato,esperado", [
    (1000999888.0, None, "1000999888"),
    (6.01248754e8, "General", "601248754"),
    (1234567890123456789.0, "0", "1234567890123460000"),
    (12345678, "0000000000", "0012345678"),
    (900123456, "#,##0", "900.123.456"),
    (1234567.5, "#,##0.00", "1.234.567,50"),
    (0.235, "0.0%", "23,5%"),
    (0.5, "0%", "50%"),
    (1500, '"$ "#,##0', "$ 1.500"),
    (-42, "0;(0)", "(42)"),
    (3.5, None, "3,5"),
    (1e-7, "General", "0,0000001"),
    (1.5e20, "0.00E+00", "150000000000000000000"),
    (True, None, "VERDADERO"),
    (datetime(2025, 8, 14), "yyyy-mm-dd h:mm", "14/08/2025 00:00"),
    (datetime(2025, 8, 14), "dd/mm/yyyy", "14/08/2025"),
    (datetime(2025, 8, 14, 9, 5), "h:mm", "09:05"),
    (date(2025, 8, 14), None, "14/08/2025"),
    ("  texto\n en dos | líneas ", None, "texto en dos / líneas"),
])
def test_valor_como_se_ve(valor, formato, esperado):
    assert celdas.mostrar(valor, formato) == esperado


def _hoja(filas: list[list[str]], combinadas=None, nombre="H") -> str:
    return texto_hoja(Hoja(nombre, [(i + 1, f) for i, f in enumerate(filas)], combinadas or []), 1200)


def test_encabezado_lejos_de_la_fila_1_con_titulo_y_notas_arriba():
    texto = _hoja([["INFORME MENSUAL"], [], ["Generado por:", "Área de pagos"], [],
                   ["NOMBRE", "CÉDULA", "CIUDAD"], ["Ana", "1000456123", "Cali"], ["Luis", "", "Pasto"]])
    lineas = texto.split("\n")
    assert "INFORME MENSUAL" in lineas and "Generado por: Área de pagos" in lineas
    assert "NOMBRE: Luis | CÉDULA: | CIUDAD: Pasto" in lineas and "Luis |  | Pasto" in lineas


def test_sin_encabezado_las_celdas_conservan_su_lugar():
    texto = _hoja([["1000456123", "", "Cali"], ["", "2000", ""]])
    assert texto.split("\n")[2:] == ["1000456123 |  | Cali", " | 2000"]


def test_combinada_hostil_no_multiplica_el_texto():
    """Una combinada A1:XFD1048576 no repite el valor en columnas ni en filas vacías."""
    texto = _hoja([["x"], ["NOMBRE", "DOC"], ["Ana", "1"]], combinadas=[(1, 1, 1_048_576, 16_384)])
    assert len(texto) < 400


def test_grupos_largos_repiten_el_encabezado_para_cada_fragmento():
    filas = [["NOMBRE", "CÉDULA"]] + [[f"Persona {i}", str(1_000_000_000 + i)] for i in range(200)]
    texto = texto_hoja(Hoja("H", [(i + 1, f) for i, f in enumerate(filas)]), 300)
    grupos = texto.split("\n\n")[1:]
    assert len(grupos) > 10 and all(g.startswith("NOMBRE | CÉDULA\n") and len(g) <= 300 for g in grupos)
    assert sum(g.count("CÉDULA: ") for g in grupos) == 200


def test_libro_grande_se_lee_completo_por_streaming(cfg):
    libro = Workbook(write_only=True)
    hoja = libro.create_sheet("Datos")
    hoja.append(["NOMBRE", "CÉDULA", "VALOR"])
    for i in range(30_000):
        hoja.append([f"Persona {i}", 1_000_000_000 + i, i * 1.5])
    salida = io.BytesIO()
    libro.save(salida)
    texto = _extraer(salida.getvalue(), "grande.xlsx", cfg).paginas[0].texto
    assert texto.count("CÉDULA: ") == 30_000 and "NOMBRE: Persona 29999 | CÉDULA: 1000029999" in texto


def test_dimension_declarada_falsa_no_recorta(cfg):
    libro = Workbook()
    hoja = libro.active
    hoja.append(["NOMBRE", "CÉDULA"])
    hoja.append(["Ana", 1000456123])
    salida = io.BytesIO()
    libro.save(salida)
    import zipfile

    entrada, nuevo = zipfile.ZipFile(io.BytesIO(salida.getvalue())), io.BytesIO()
    with zipfile.ZipFile(nuevo, "w") as z:
        for info in entrada.infolist():
            datos = entrada.read(info)
            if info.filename == "xl/worksheets/sheet1.xml":
                datos = re.sub(rb'<dimension ref="[^"]*"/>', b'<dimension ref="A1"/>', datos)
            z.writestr(info, datos)
    assert "CÉDULA: 1000456123" in _extraer(nuevo.getvalue(), "x.xlsx", cfg).paginas[0].texto
