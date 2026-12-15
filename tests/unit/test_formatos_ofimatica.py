"""Formatos · DOCX completo, XLSX, Office cifrado y TXT/CSV."""
from __future__ import annotations

import io

import pytest
from docx import Document
from docx.oxml import parse_xml

from muestras import generar_muestras as gm
from radicacion.config import Config
from radicacion.p1_recepcion.formatos.base import Estado
from radicacion.p1_recepcion.formatos.despacho import extraer_en_trabajador
from radicacion.seguridad import detectar_mime


@pytest.fixture
def cfg() -> Config:
    return Config(aislar_lectura=False)


def _extraer(contenido: bytes, cfg: Config, nombre: str = "x", desde: int = 0, hasta: int | None = None):
    return extraer_en_trabajador(contenido, detectar_mime(contenido, nombre), nombre, cfg, desde, hasta)


def test_docx_parrafos_y_tablas_en_orden(cfg):
    contenido = gm.docx("TITULO", ["Párrafo inicial del documento."], [["Nombre", "Documento"],
                                                                      ["Ana Ejemplo", "CC 1000000001"]])
    texto = _extraer(contenido, cfg).paginas[0].texto
    assert texto.index("TITULO") < texto.index("Párrafo inicial") < texto.index("Nombre | Documento")
    assert "Ana Ejemplo | CC 1000000001" in texto


def test_docx_encabezado_cuadro_imagen_pie_en_orden(cfg):
    imagen = gm.png_con_texto(["Radicado ENT20260077889"])
    contenido = gm.docx_completo(["Primero.", "Último."], imagen, "Fecha 12/03/2026", "Radicado 2026-0001", "Pie 1")
    doc = _extraer(contenido, cfg)
    assert [p.imagen is not None for p in doc.paginas] == [False, True, False]
    antes, foto, despues = doc.paginas
    assert antes.texto.split("\n\n") == ["Radicado 2026-0001", "Primero.", "Fecha 12/03/2026"]
    assert despues.texto.split("\n\n") == ["Último.", "Pie 1"]
    assert foto.mime_imagen == "image/png" and foto.clave.endswith("/word/media/image1.png")
    assert _extraer(contenido, cfg, desde=2).paginas == []


def test_docx_cuadro_en_alternate_content_no_se_duplica(cfg):
    documento = Document()
    w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    xml = (f'<w:r xmlns:w="{w}" xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
           'xmlns:v="urn:schemas-microsoft-com:vml"><mc:AlternateContent><mc:Choice Requires="wps"><w:drawing>'
           '<w:txbxContent><w:p><w:r><w:t>Texto del cuadro</w:t></w:r></w:p></w:txbxContent></w:drawing>'
           '</mc:Choice><mc:Fallback><w:pict><v:textbox><w:txbxContent><w:p><w:r><w:t>Texto del cuadro</w:t>'
           '</w:r></w:p></w:txbxContent></v:textbox></w:pict></mc:Fallback></mc:AlternateContent></w:r>')
    documento.add_paragraph()._p.append(parse_xml(xml))
    salida = io.BytesIO()
    documento.save(salida)
    assert _extraer(salida.getvalue(), cfg).paginas[0].texto == "Texto del cuadro"


def test_docx_logo_pequeno_no_va_a_ocr(cfg):
    logo = gm.a_bytes(gm.imagen_texto(["L"], ancho=100, tamano=10), "PNG")
    contenido = gm.docx_completo(["Texto."], logo, "Cuadro", "Encabezado", "Pie")
    assert all(p.imagen is None for p in _extraer(contenido, cfg).paginas)


def test_docx_danado(cfg):
    contenido = gm.zip_de({"word/document.xml": b"<no es xml", "[Content_Types].xml": b"<Types/>"})
    assert _extraer(contenido, cfg, "x.docx").estado == Estado.DANADO


def test_xlsx_cada_hoja_es_una_pagina(cfg):
    contenido = gm.xlsx({f"H{i}": [["Columna", "Valor"], [f"fila{i}", i]] for i in range(1, 4)})
    doc = _extraer(contenido, cfg, hasta=2)
    assert doc.total_paginas == 3 and [p.numero for p in doc.paginas] == [1, 2]
    assert "Hoja: H1" in doc.paginas[0].texto and "fila1 | 1" in doc.paginas[0].texto
    assert [p.numero for p in _extraer(contenido, cfg, desde=2).paginas] == [3]


def test_office_con_clave_queda_protegido(cfg):
    contenido = gm.office_cifrado()
    assert detectar_mime(contenido, "carta.docx") == "application/x-office-cifrado"
    doc = _extraer(contenido, cfg, "carta.docx")
    assert (doc.estado, doc.motivo) == (Estado.PROTEGIDO, "office_con_clave")


def test_txt_utf8_y_cp1252(cfg):
    assert _extraer("Señor año".encode("utf-8"), cfg).paginas[0].texto == "Señor año"
    assert _extraer("Señor año".encode("cp1252"), cfg).paginas[0].texto == "Señor año"


def test_csv_con_punto_y_coma(cfg):
    contenido = "Nombre;Documento\nAna Ejemplo;1000000001\n".encode()
    assert _extraer(contenido, cfg, "casos.csv").paginas[0].texto == (
        "Hoja: casos.csv\n\nNombre | Documento\nAna Ejemplo | 1000000001\nNombre: Ana Ejemplo | Documento: 1000000001")
