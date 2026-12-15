from __future__ import annotations

import bz2
import gzip
import io
import lzma
import tarfile

import pytest
from PIL import Image

from muestras import generar_muestras as gm
from radicacion.config import Config
from radicacion.p1_recepcion.formatos.base import Estado
from radicacion.p1_recepcion.formatos.despacho import extraer_en_trabajador
from radicacion.p1_recepcion.formatos.iwork import cadenas_iwa
from radicacion.p1_recepcion.ocr.preprocesamiento import registrar_heif
from radicacion.seguridad import detectar_mime
from tests import formatos_sinteticos as fs

TEXTO_DOC = ("DICTAMEN DE PRUEBA\rLa señora Ana Pérez Gómez, C.C. 1.000.456.123.\r"
             "Nombre\x07Cédula\x07\x07Luis Rojas\x071000999888\x07\x07"
             "Ver \x13 HYPERLINK \"https://ejemplo.co\" \x14el enlace\x15 aquí.\r")


@pytest.fixture
def cfg() -> Config:
    return Config(aislar_lectura=False)


def _extraer(contenido: bytes, nombre: str, cfg: Config, hasta: int | None = None):
    return extraer_en_trabajador(contenido, detectar_mime(contenido, nombre), nombre, cfg, 0, hasta)


def _texto(doc) -> str:
    return "\n".join(p.texto for p in doc.paginas)


@pytest.mark.parametrize("comprimido", [False, True], ids=["utf16", "8bits"])
def test_doc_texto_tablas_y_resultado_de_campos(cfg, comprimido):
    contenido = fs.doc(TEXTO_DOC, comprimido=comprimido)
    assert detectar_mime(contenido, "carta.doc") == "application/msword"
    texto = _texto(_extraer(contenido, "carta.doc", cfg))
    assert "La señora Ana Pérez Gómez, C.C. 1.000.456.123." in texto
    assert "Nombre | Cédula" in texto and "Luis Rojas | 1000999888" in texto
    assert "Ver el enlace aquí." in texto and "HYPERLINK" not in texto


def test_doc_cifrado_queda_protegido(cfg):
    assert _extraer(fs.doc("Secreto", cifrado=True), "carta.doc", cfg).estado == Estado.PROTEGIDO


def test_ppt_texto_de_diapositivas_sin_el_patron(cfg):
    contenido = fs.ppt(["Calificación de pérdida de capacidad laboral", "Afectado: Marta Díaz, C.E. 1.234.567",
                        "Siniestro 601248754"])
    assert detectar_mime(contenido, "presentacion.ppt") == "application/vnd.ms-powerpoint"
    texto = _texto(_extraer(contenido, "presentacion.ppt", cfg))
    assert "Afectado: Marta Díaz, C.E. 1.234.567" in texto and "Siniestro 601248754" in texto
    assert "patrón" not in texto


def test_xls_real_de_excel(cfg):
    doc = _extraer(fs.fijo("personas.xls"), "personas.xls", cfg)
    assert doc.estado == Estado.LEIDO and "DATOS DEL TRABAJADOR / NÚMERO: 1000456123" in doc.paginas[0].texto


def test_docm_con_macros_se_lee_sin_ejecutarlas(cfg):
    contenido = fs.docm("Solicitud de Ana Pérez Gómez, C.C. 1000456123")
    assert detectar_mime(contenido, "carta.docm") == "application/vnd.ms-word.document.macroEnabled.12"
    doc = _extraer(contenido, "carta.docm", cfg)
    assert doc.estado == Estado.LEIDO and "Ana Pérez Gómez, C.C. 1000456123" in _texto(doc)


def test_pptm_con_macros_se_lee_sin_ejecutarlas(cfg):
    from pptx import Presentation

    presentacion = Presentation()
    diapositiva = presentacion.slides.add_slide(presentacion.slide_layouts[1])
    diapositiva.shapes.title.text = "Siniestro 601248754"
    salida = io.BytesIO()
    presentacion.save(salida)
    contenido = fs.con_macros(salida.getvalue(),
                            b"application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
                            b"application/vnd.ms-powerpoint.presentation.macroEnabled.main+xml", "ppt")
    assert detectar_mime(contenido, "x.pptm") == "application/vnd.ms-powerpoint.presentation.macroEnabled.12"
    doc = _extraer(contenido, "x.pptm", cfg)
    assert doc.estado == Estado.LEIDO and "Siniestro 601248754" in _texto(doc)


def test_xlsm_real_se_lee(cfg):
    doc = _extraer(fs.fijo("personas.xlsm"), "personas.xlsm", cfg)
    assert "DATOS DEL TRABAJADOR / NÚMERO: 1000999888" in doc.paginas[0].texto


def test_pages_texto_del_indice_y_vista_previa(cfg):
    vista = gm.a_bytes(gm.imagen_texto(["Vista previa del documento"]), "JPEG")
    contenido = fs.iwork([fs.texto_iwa("Señores Junta Regional", "Radicado ENT20260077889"),
                          fs.celdas_iwa("Ana Pérez Gómez", "1000456123")], vista_previa=vista)
    assert detectar_mime(contenido, "carta.pages") == "application/x-iwork"
    doc = _extraer(contenido, "carta.pages", cfg)
    texto = doc.paginas[0].texto
    assert "Radicado ENT20260077889" in texto and "Ana Pérez Gómez" in texto and "1000456123" in texto
    assert any(p.imagen is not None and p.sufijo == "vista" for p in doc.paginas)


def test_numbers_con_vista_previa_pdf(cfg):
    contenido = fs.iwork([], vista_pdf=gm.pdf([["Hoja de cálculo exportada", "Cédula 1000456123"]]))
    doc = _extraer(contenido, "datos.numbers", cfg)
    assert "Cédula 1000456123" in _texto(doc)


def test_iwa_con_largo_declarado_enorme_no_se_descomprime():
    bloque = b"\xff\xff\xff\xff\x0f" + b"\x00" * 10
    with pytest.raises(Exception, match="iwork_bomba"):
        cadenas_iwa(b"\x00" + len(bloque).to_bytes(3, "little") + bloque, [1024 * 1024])


def test_svg_solo_texto_sin_scripts(cfg):
    svg = (b'<svg xmlns="http://www.w3.org/2000/svg"><title>Certificado</title><script>alert("x")</script>'
           b'<style>.a{}</style><text x="1" y="2">Ana <tspan>P\xc3\xa9rez</tspan> C.C. 1000456123</text>'
           b'<foreignObject><div xmlns="http://www.w3.org/1999/xhtml">oculto</div></foreignObject></svg>')
    texto = _texto(_extraer(svg, "certificado.svg", cfg))
    assert texto == "Certificado\nAna Pérez C.C. 1000456123"


def test_rtf_con_objeto_incrustado_se_lee_sin_el_objeto(cfg):
    rtf = rb"{\rtf1\ansi Dictamen de Ana{\object\objemb{\*\objclass Equation.3}{\*\objdata 0105000002}} fin\par}"
    assert _texto(_extraer(rtf, "dictamen.rtf", cfg)) == "Dictamen de Ana fin"


def _imagen(texto: str) -> Image.Image:
    return gm.imagen_texto([texto])


@pytest.mark.parametrize("formato,nombre,mime", [
    ("BMP", "a.bmp", "image/bmp"), ("JPEG2000", "a.jp2", "image/jp2"), ("WEBP", "a.webp", "image/webp"),
    ("AVIF", "a.avif", "image/avif"), ("TIFF", "a.tif", "image/tiff"), ("JPEG", "a.jfif", "image/jpeg"),
])
def test_imagen_se_lee_vuelta_a_dibujar(cfg, formato, nombre, mime):
    contenido = gm.a_bytes(_imagen("Radicado 2026-0001"), formato)
    assert detectar_mime(contenido, nombre) == mime
    doc = _extraer(contenido, nombre, cfg)
    assert doc.estado == Estado.LEIDO and doc.paginas[0].imagen and doc.paginas[0].imagen != contenido


def test_psd_se_lee_la_imagen_compuesta(cfg):
    contenido = fs.psd(_imagen("Radicado 2026-0001"))
    assert detectar_mime(contenido, "a.psd") == "image/vnd.adobe.photoshop"
    doc = _extraer(contenido, "a.psd", cfg)
    assert doc.estado == Estado.LEIDO and len(doc.paginas) == 1 and doc.paginas[0].imagen


def test_heic_se_lee(cfg):
    if not registrar_heif():
        pytest.skip("pi-heif no instalado")
    contenido = gm.heic(["Radicado 2026-0001"])
    assert _extraer(contenido, "foto.heic", cfg).paginas[0].imagen


def test_gif_animado_lee_todos_los_cuadros_distintos(cfg):
    cuadros = [_imagen("Primera página"), _imagen("Primera página"), _imagen("Segunda página")]
    contenido = gm.a_bytes(cuadros[0], "GIF", save_all=True, append_images=cuadros[1:], duration=500)
    doc = _extraer(contenido, "a.gif", cfg)
    assert doc.estado == Estado.LEIDO and len(doc.paginas) == 2


def test_webp_animado_lee_sus_cuadros(cfg):
    cuadros = [_imagen("Primera"), _imagen("Segunda")]
    contenido = gm.a_bytes(cuadros[0], "WEBP", save_all=True, append_images=cuadros[1:], lossless=True)
    assert len(_extraer(contenido, "a.webp", cfg).paginas) == 2


def test_rar_se_lee_cada_entrada(cfg):
    contenido = fs.rar({"carta.txt": "Cédula 1000456123".encode(), "otra/nota.txt": b"Siniestro 601248754"})
    assert detectar_mime(contenido, "soportes.rar") == "application/vnd.rar"
    texto = _texto(_extraer(contenido, "soportes.rar", cfg))
    assert "Cédula 1000456123" in texto and "Siniestro 601248754" in texto


def test_tar_se_lee_sin_enlaces(cfg):
    salida = io.BytesIO()
    with tarfile.open(fileobj=salida, mode="w") as archivo:
        datos = "Cédula 1000456123".encode()
        info = tarfile.TarInfo("carta.txt")
        info.size = len(datos)
        archivo.addfile(info, io.BytesIO(datos))
        enlace = tarfile.TarInfo("enlace.txt")
        enlace.type, enlace.linkname = tarfile.SYMTYPE, "/etc/passwd"
        archivo.addfile(enlace)
    contenido = salida.getvalue()
    assert detectar_mime(contenido, "s.tar") == "application/x-tar"
    doc = _extraer(contenido, "s.tar", cfg)
    assert "Cédula 1000456123" in _texto(doc) and "root" not in _texto(doc)
    assert any(a.codigo == "entradas_no_regulares" for a in doc.avisos)


@pytest.mark.parametrize("comprimir,nombre", [(gzip.compress, "carta.txt.gz"), (bz2.compress, "carta.txt.bz2"),
                                             (lambda d: lzma.compress(d, format=lzma.FORMAT_XZ), "carta.txt.xz")])
def test_flujo_comprimido_se_lee(cfg, comprimir, nombre):
    contenido = comprimir("Cédula 1000456123".encode())
    assert "Cédula 1000456123" in _texto(_extraer(contenido, nombre, cfg))


def test_tgz_es_un_tar_dentro_de_un_gz(cfg):
    salida = io.BytesIO()
    with tarfile.open(fileobj=salida, mode="w") as archivo:
        datos = b"Siniestro 601248754"
        info = tarfile.TarInfo("a/nota.txt")
        info.size = len(datos)
        archivo.addfile(info, io.BytesIO(datos))
    assert "Siniestro 601248754" in _texto(_extraer(gzip.compress(salida.getvalue()), "s.tgz", cfg))
