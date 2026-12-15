"""Formatos · imágenes: originales aptos."""
from __future__ import annotations

import io

import pytest
from PIL import Image

from muestras import generar_muestras as gm
from radicacion.config import Config
from radicacion.p1_recepcion.formatos.base import Estado
from radicacion.p1_recepcion.formatos.despacho import extraer_en_trabajador
from radicacion.p1_recepcion.ocr.preprocesamiento import registrar_heif
from radicacion.seguridad import detectar_mime


@pytest.fixture
def cfg() -> Config:
    return Config(aislar_lectura=False)


def _extraer(contenido: bytes, cfg: Config, desde: int = 0, hasta: int | None = None):
    return extraer_en_trabajador(contenido, detectar_mime(contenido, "x"), "x", cfg, desde, hasta)


def _tamano(datos: bytes) -> tuple[int, int]:
    return Image.open(io.BytesIO(datos)).size


def test_png_apto_se_vuelve_a_dibujar_sin_metadatos_ni_cola(cfg):
    """."""
    from PIL import PngImagePlugin

    imagen = gm.imagen_texto(["Radicado"], ancho=1800)
    textos = PngImagePlugin.PngInfo()
    textos.add_text("Comment", "<script>alert(1)</script>")
    salida = io.BytesIO()
    imagen.save(salida, "PNG", pnginfo=textos, icc_profile=b"\x00" * 128)
    original = salida.getvalue() + b"<html><script>alert(1)</script></html>"
    pagina = _extraer(original, cfg).paginas[0]
    assert pagina.imagen != original and pagina.mime_imagen == "image/png" and pagina.numero == 1
    limpia = Image.open(io.BytesIO(pagina.imagen))
    assert "icc_profile" not in limpia.info and "Comment" not in limpia.info
    assert b"script" not in pagina.imagen and limpia.tobytes() == imagen.tobytes()


def test_imagen_angosta_se_amplia_a_1600_px(cfg):
    pagina = _extraer(gm.png_con_texto(["Radicado"]), cfg).paginas[0]
    assert pagina.mime_imagen == "image/png" and _tamano(pagina.imagen)[0] >= 1600


def test_jpeg_con_rotacion_exif_se_corrige(cfg):
    imagen = Image.new("RGB", (2000, 1000), "white")
    exif = Image.Exif()
    exif[0x0112] = 6
    jpeg = gm.a_bytes(imagen, "JPEG", exif=exif)
    pagina = _extraer(jpeg, cfg).paginas[0]
    assert pagina.mime_imagen == "image/png" and _tamano(pagina.imagen) == (1600, 3200)


def test_png_con_alfa_se_aplana_sobre_blanco(cfg):
    pagina = _extraer(gm.a_bytes(Image.new("RGBA", (1700, 100), (0, 0, 0, 0)), "PNG"), cfg).paginas[0]
    imagen = Image.open(io.BytesIO(pagina.imagen))
    assert imagen.mode == "RGB" and imagen.getpixel((5, 5)) == (255, 255, 255)


def test_mas_de_40_megapixeles_se_reduce(cfg):
    grande = gm.a_bytes(Image.new("L", (8000, 6000), 255), "PNG")
    ancho, alto = _tamano(_extraer(grande, cfg).paginas[0].imagen)
    assert ancho * alto <= 40_000_000


@pytest.mark.parametrize("big", [False, True])
def test_tiff_multipagina_cada_fotograma_es_una_pagina(cfg, big):
    contenido = gm.tiff([["Página uno"], ["Página dos"], ["Página tres"]], big=big)
    assert detectar_mime(contenido, "x.tif") == "image/tiff"
    doc = _extraer(contenido, cfg, 0, 2)
    assert doc.total_paginas == 3 and [p.numero for p in doc.paginas] == [1, 2]
    assert [p.numero for p in _extraer(contenido, cfg, 2).paginas] == [3]


def test_tiff_respeta_max_paginas(cfg):
    doc = _extraer(gm.tiff([["a"], ["b"], ["c"]]), Config(max_paginas_pdf=2, aislar_lectura=False))
    assert [p.numero for p in doc.paginas] == [1, 2] and [a.codigo for a in doc.avisos] == ["paginas_truncadas"]


@pytest.mark.parametrize("formato,mime", [("WEBP", "image/webp"), ("BMP", "image/bmp"), ("GIF", "image/gif")])
def test_webp_bmp_gif(cfg, formato, mime):
    contenido = gm.a_bytes(gm.imagen_texto(["Foto"]), formato)
    assert detectar_mime(contenido, "x") == mime
    pagina = _extraer(contenido, cfg).paginas[0]
    assert pagina.mime_imagen == "image/png" and pagina.imagen


def test_imagen_danada(cfg):
    contenido = gm.png_con_texto(["x"])[:60]
    assert _extraer(contenido, cfg).estado == Estado.DANADO


def test_heic_ilegible_queda_danado_sin_tumbar(cfg):
    falso = b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic" + b"\x00" * 64
    assert detectar_mime(falso, "foto.heic") == "image/heic"
    assert _extraer(falso, cfg).estado == Estado.DANADO


def test_heic_real_se_decodifica_y_normaliza_a_png(cfg):
    contenido = gm.heic(["Foto HEIC", "Radicado 0123456789"])
    assert detectar_mime(contenido, "foto.heic") == "image/heic"
    pagina = _extraer(contenido, cfg).paginas[0]
    assert pagina.mime_imagen == "image/png" and _tamano(pagina.imagen)[0] >= 1600
    assert registrar_heif()
    original = gm.imagen_texto(["Foto HEIC", "Radicado 0123456789"])
    decodificada = Image.open(io.BytesIO(contenido)).convert("L").crop((0, 0, *original.size))
    diferencia = max(abs(a - b) for a, b in zip(decodificada.tobytes(), original.tobytes()))
    assert diferencia <= 2


def test_avif_se_normaliza_a_png(cfg):
    contenido = gm.a_bytes(gm.imagen_texto(["Foto AVIF"]), "AVIF")
    assert detectar_mime(contenido, "foto.avif") == "image/avif"
    pagina = _extraer(contenido, cfg).paginas[0]
    assert pagina.mime_imagen == "image/png" and _tamano(pagina.imagen)[0] >= 1600


def test_foto_invertida_se_endereza_antes_del_ocr(cfg):
    lineas = ["Señor juez, solicito copia del dictamen de pérdida de capacidad laboral",
              "emitido por la junta regional de calificación de invalidez del Valle.",
              "Adjunto cédula de ciudadanía número 1.000.912.345 y la historia clínica",
              "con los soportes de la incapacidad temporal expedida por la EPS."] * 3
    derecha = gm.imagen_texto(lineas, ancho=1800)
    pagina = _extraer(gm.a_bytes(derecha.rotate(180), "PNG"), cfg).paginas[0]
    assert Image.open(io.BytesIO(pagina.imagen)).tobytes() == derecha.tobytes()


def test_pixel_no_cuadrado_se_corrige_sin_pasar_el_tope_de_megapixeles(cfg):
    """63 MP a 400×100 ppp: estirar primero llevaría a 252 MP; se corrige y se reduce en un solo paso."""
    from radicacion.p1_recepcion.ocr.preprocesamiento import MAX_PIXELES_OCR

    imagen = Image.new("1", (4000, 15750), 1)
    contenido = gm.a_bytes(imagen, "TIFF", compression="group4", dpi=(400, 100))
    pagina = _extraer(contenido, cfg).paginas[0]
    ancho, alto = _tamano(pagina.imagen)
    assert ancho * alto <= MAX_PIXELES_OCR and 3.5 < alto / ancho / (15750 / 4000) < 4.5


def test_fax_de_204_por_98_ppp_queda_con_pixel_cuadrado(cfg):
    contenido = gm.a_bytes(gm.imagen_texto(["Fax"] * 4, ancho=1734).convert("1"), "TIFF", dpi=(204, 98))
    ancho, alto = _tamano(_extraer(contenido, cfg).paginas[0].imagen)
    original = gm.imagen_texto(["Fax"] * 4, ancho=1734)
    assert abs(alto / ancho - 2.08 * original.height / original.width) < 0.05
