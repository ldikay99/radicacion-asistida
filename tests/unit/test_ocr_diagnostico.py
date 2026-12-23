"""Diagnóstico de página sin OCR, filtros por caso, recortes de campos e imágenes raras que no deben fallar."""
from __future__ import annotations

import io

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from radicacion.p1_recepcion.ocr import diagnostico as dg
from radicacion.p1_recepcion.ocr.diagnostico import Diagnostico, aplicar, diagnosticar, mosaicos, preparar, variantes

LINEAS = ["Solicito la calificación de pérdida de capacidad laboral del siniestro",
          "No. 501234563 y adjunto la historia clínica con los exámenes del caso.",
          "Identificado con C.C. 1.012.345.678 expedida en Bogotá D.C. el 2 de marzo",
          "Cordialmente, el trabajador afectado y su apoderado judicial."] * 6


def _pagina(modo: str = "L", fondo=255, tinta=0, tamano: int = 34) -> Image.Image:
    imagen = Image.new(modo, (2000, 2600), fondo)
    dibujo = ImageDraw.Draw(imagen)
    fuente = ImageFont.load_default(size=tamano)
    for i, linea in enumerate(LINEAS):
        dibujo.text((150, 200 + i * 75), linea, fill=tinta, font=fuente)
    return imagen


def _png(imagen: Image.Image, **opciones) -> bytes:
    salida = io.BytesIO()
    imagen.save(salida, "PNG", **opciones)
    return salida.getvalue()


def _ruido(imagen: Image.Image, sigma: float) -> Image.Image:
    datos = np.asarray(imagen, dtype=np.float32) + np.random.default_rng(1).normal(0, sigma, imagen.size[::-1])
    return Image.fromarray(np.clip(datos, 0, 255).astype(np.uint8), "L")


def _neutro(**cambios) -> Diagnostico:
    base = dict(ancho=2000, alto=2600, tinta=0.03, en_blanco=False, invertida=False, altura_x=24.0, ruido=0.5,
                impulsivo=0.0, contraste=0.95, fondo_irregular=0.01, color=0.0, reglas=0, hoja=None, renglones=20)
    return Diagnostico(**{**base, **cambios})


def test_pagina_limpia_no_pide_filtros_ni_se_recodifica():
    preparada = preparar(_png(_pagina()))
    assert preparada.filtros == () and preparada.imagen is None and not preparada.diagnostico.en_blanco


@pytest.mark.parametrize("imagen", [Image.new("L", (2000, 2600), 252), _ruido(Image.new("L", (2000, 2600), 240), 3)],
                         ids=["blanca", "blanca_con_ruido_de_escaner"])
def test_pagina_en_blanco(imagen):
    assert preparar(_png(imagen)).diagnostico.en_blanco


def test_una_sola_linea_no_es_pagina_en_blanco():
    imagen = Image.new("L", (2000, 2600), 255)
    ImageDraw.Draw(imagen).text((200, 1200), "Radicado ENT20260001234567", fill=0,
                                font=ImageFont.load_default(size=34))
    assert not preparar(_png(imagen)).diagnostico.en_blanco


def test_texto_claro_sobre_fondo_oscuro_se_invierte():
    preparada = preparar(_png(_pagina(fondo=20, tinta=235)))
    assert preparada.diagnostico.invertida and "invertir" in preparada.filtros
    assert np.asarray(Image.open(io.BytesIO(preparada.imagen))).mean() > 200


def test_ruido_fuerte_y_sal_y_pimienta_eligen_su_filtro():
    assert "sin_ruido" in preparar(_png(_ruido(_pagina(), 60))).filtros
    datos = np.asarray(_pagina()).copy()
    azar = np.random.default_rng(2).random(datos.shape)
    datos[azar < 0.02], datos[azar > 0.98] = 0, 255
    filtros = preparar(_png(Image.fromarray(datos, "L"))).filtros
    assert "mediana" in filtros and "sin_ruido" not in filtros


def test_sombra_se_normaliza_dividiendo_por_el_fondo():
    datos = np.asarray(_pagina(), dtype=np.float32) * np.linspace(1.0, 0.45, 2000, dtype=np.float32)[None, :]
    sombreada = Image.fromarray(datos.astype(np.uint8), "L")
    preparada = preparar(_png(sombreada))
    assert "iluminacion" in preparada.filtros and preparada.diagnostico.hoja is None
    salida = np.asarray(Image.open(io.BytesIO(preparada.imagen)))
    papel = salida[salida > 128]
    assert papel.mean() > 240 and (salida < 100).mean() > 0.005


def test_sello_rojo_se_borra_en_el_reintento_y_el_texto_negro_queda():
    imagen = _pagina("RGB", fondo=(255, 255, 255), tinta=(0, 0, 0))
    ImageDraw.Draw(imagen).ellipse((600, 150, 1400, 700), outline=(210, 30, 40), width=40)
    primera = preparar(_png(imagen))
    assert "sin_color" not in primera.filtros and "sin_color" in variantes(primera.diagnostico, primera.filtros)
    preparada = preparar(_png(imagen), ("sin_color",))
    salida = np.asarray(Image.open(io.BytesIO(preparada.imagen)))
    assert salida[150:170, 980:1020].min() > 200 and (salida < 80).sum() > 1000


def test_foto_de_la_hoja_sobre_la_mesa_se_recorta():
    hoja = _pagina("RGB", fondo=(245, 245, 240), tinta=(10, 10, 10)).resize((1500, 1950))
    foto = Image.new("RGB", (2400, 3000), (70, 55, 45))
    foto.paste(hoja.rotate(4, expand=True, fillcolor=(70, 55, 45)), (420, 480))
    preparada = preparar(_png(foto))
    assert preparada.diagnostico.hoja is not None and "hoja" in preparada.filtros
    recortada = Image.open(io.BytesIO(preparada.imagen))
    assert 1300 < recortada.width < 1800 and np.asarray(recortada)[:40].mean() > 200


def test_sombra_en_un_solo_lado_no_es_una_hoja():
    datos = np.asarray(_pagina(), dtype=np.float32)
    datos[:, :500] *= 0.45
    assert diagnosticar(Image.fromarray(datos.astype(np.uint8), "L")).hoja is None


def test_tabla_cuenta_reglas_y_sin_reglas_las_borra_sin_borrar_el_texto():
    imagen = _pagina()
    dibujo = ImageDraw.Draw(imagen)
    for y in range(180, 2100, 150):
        dibujo.line((100, y, 1900, y), fill=0, width=4)
    for x in (100, 1000, 1900):
        dibujo.line((x, 180, x, 2080), fill=0, width=4)
    assert diagnosticar(imagen).reglas >= dg.MIN_REGLAS
    limpia = np.asarray(dg.sin_reglas(imagen))
    assert limpia[480, 300:1800].min() > 200 and limpia[300:2000, 1000].min() > 200
    assert (limpia < 100).sum() > 0.5 * (np.asarray(_pagina()) < 100).sum()


def test_mediana3_igual_a_la_de_pillow():
    imagen = Image.fromarray(np.random.default_rng(3).integers(0, 256, (300, 400), dtype=np.uint8), "L")
    propia = np.asarray(dg.mediana3(imagen))[1:-1, 1:-1]
    assert np.array_equal(propia, np.asarray(imagen.filter(ImageFilter.MedianFilter(3)))[1:-1, 1:-1])


def test_escala_solo_con_letra_muy_pequena_o_muy_grande():
    assert _neutro(altura_x=12).escala() == 1.0 and _neutro(altura_x=None).escala() == 1.0
    assert _neutro(altura_x=6).escala() > 2 and _neutro(altura_x=80).escala() == 0.5
    assert _neutro(altura_x=6, renglones=2).escala() == 1.0


def test_variantes_solo_con_evidencia_y_sin_repetir():
    assert variantes(_neutro(), ()) == []
    sucia = _neutro(ruido=20, fondo_irregular=0.3, color=0.01, reglas=8, altura_x=10)
    assert variantes(sucia, ()) == ["sin_ruido", "iluminacion", "sin_color", "sin_reglas", "ampliar"]
    assert variantes(sucia, ("sin_ruido", "iluminacion")) == ["sin_color", "sin_reglas", "ampliar"]
    assert variantes(None, ()) == []


@pytest.mark.parametrize("filtro", dg.FILTROS)
def test_cada_filtro_devuelve_gris_de_8_bits(filtro):
    imagen = _pagina("RGB", fondo=(250, 250, 250), tinta=(0, 0, 0))
    salida = aplicar(imagen, (filtro,), _neutro(hoja=((0.1, 0.1), (0.9, 0.1), (0.9, 0.9), (0.1, 0.9))))
    assert salida.mode == "L" and salida.width > 100


def _imagenes_raras():
    texto = _pagina().resize((800, 1040))
    tiff16 = io.BytesIO()
    Image.fromarray((np.asarray(texto, dtype=np.uint16) * 257).astype("<u2")).save(tiff16, "TIFF")
    paleta = texto.convert("P")
    paleta.info["transparency"] = 0
    return {
        "un_pixel": _png(Image.new("L", (1, 1), 0)),
        "tira": _png(Image.new("L", (3, 3000), 128)),
        "cmyk": _guardar(texto.convert("CMYK"), "JPEG"),
        "16_bits": tiff16.getvalue(),
        "rgba_transparente": _png(Image.new("RGBA", (900, 900), (0, 0, 0, 0))),
        "paleta_con_transparencia": _png(paleta),
        "binaria": _png(texto.convert("1")),
        "gris_alfa": _png(texto.convert("LA")),
        "negra": _png(Image.new("L", (1200, 1600), 0)),
    }


def _guardar(imagen: Image.Image, formato: str) -> bytes:
    salida = io.BytesIO()
    imagen.save(salida, formato)
    return salida.getvalue()


@pytest.mark.parametrize("nombre,contenido", list(_imagenes_raras().items()), ids=list(_imagenes_raras()))
def test_imagenes_raras_producen_diagnostico_y_todos_los_filtros_funcionan(nombre, contenido):
    preparada = preparar(contenido)
    assert isinstance(preparada.diagnostico, Diagnostico)
    todos = preparar(contenido, dg.FILTROS)
    assert todos.imagen is not None or todos.diagnostico.en_blanco


@pytest.mark.filterwarnings("ignore::PIL.Image.DecompressionBombWarning")
def test_imagen_grande_se_lee_reducida_y_la_bomba_no_se_decodifica():
    import struct
    import zlib

    grande = io.BytesIO()
    Image.new("1", (12000, 8000), 1).save(grande, "PNG")
    assert preparar(grande.getvalue()).diagnostico is not None
    def trozo(tipo: bytes, datos: bytes) -> bytes:
        return struct.pack(">I", len(datos)) + tipo + datos + struct.pack(">I", zlib.crc32(tipo + datos))

    ihdr = struct.pack(">IIBBBBB", 60_000, 60_000, 8, 2, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + trozo(b"IHDR", ihdr) + trozo(b"IDAT", zlib.compress(b"")) + trozo(b"IEND", b"")
    with pytest.raises(Image.DecompressionBombError):
        preparar(png)


def test_mosaicos_un_recorte_por_caja_en_cada_variante():
    cajas = ((0.05, 0.07, 0.6, 0.09), (0.05, 0.1, 0.5, 0.12), (0.99, 0.99, 1.0, 1.0))
    salida = mosaicos(_png(_pagina()), cajas, ("gris", "otsu", "mediana"))
    assert len(salida) == 3
    for mosaico in salida:
        assert len(mosaico.franjas) == 3
        assert all(0 <= y0 < y1 <= 1 for y0, y1 in mosaico.franjas)
        assert [f[0] for f in mosaico.franjas] == sorted(f[0] for f in mosaico.franjas)
        Image.open(io.BytesIO(mosaico.imagen)).load()


class _OCRFijo:
    def leer_imagen(self, contenido, mime, opciones=None):
        from radicacion.adaptadores.ocr_simulado import resultado_sintetico

        return resultado_sintetico("\n".join(LINEAS), 0.92)


def test_tiff_multipagina_con_fotogramas_raros_produce_una_lectura_por_pagina():
    from radicacion.config import Config
    from radicacion.p1_recepcion.formatos.despacho import extraer_en_trabajador
    from radicacion.p1_recepcion.ocr.cascada import EstadoPagina, Motores, leer_pagina

    texto = _pagina().resize((1000, 1300))
    fotogramas = [texto.convert("1"), texto, texto.convert("RGB"), texto.convert("CMYK"),
                  Image.new("L", (1000, 1300), 255), Image.new("L", (1, 1), 0)]
    salida = io.BytesIO()
    fotogramas[0].save(salida, "TIFF", save_all=True, append_images=fotogramas[1:])
    documento = extraer_en_trabajador(salida.getvalue(), "image/tiff", "x.tif", Config(aislar_lectura=False), 0, None)
    assert len(documento.paginas) == len(fotogramas)
    leidas = [leer_pagina(p.texto, p.imagen, p.mime_imagen, Motores(_OCRFijo())) for p in documento.paginas]
    assert [p.estado for p in leidas] == [EstadoPagina.ACEPTADA] * 4 + [EstadoPagina.VACIA] * 2


@pytest.mark.parametrize("papel,tinta", [(248, 170), (245, 190), (250, 150), (45, 25), (40, 20)],
                         ids=["tenue_170", "tenue_190", "tenue_150", "foto_oscura_45_25", "foto_oscura_40_20"])
def test_tinta_tenue_o_foto_oscura_no_es_pagina_en_blanco(papel, tinta):
    diagnostico = preparar(_png(_pagina(fondo=papel, tinta=tinta))).diagnostico
    assert not diagnostico.en_blanco and diagnostico.renglones >= 10


def test_sin_separacion_entre_tinta_y_papel_es_pagina_en_blanco():
    assert preparar(_png(_ruido(Image.new("L", (2000, 2600), 247), 2))).diagnostico.en_blanco
    assert preparar(_png(Image.new("L", (2000, 2600), 30))).diagnostico.en_blanco


def test_un_filtro_que_borra_texto_no_reduce_los_renglones_esperados():
    imagen = Image.new("RGB", (2000, 2600), (255, 255, 255))
    dibujo = ImageDraw.Draw(imagen)
    fuente = ImageFont.load_default(size=34)
    for i in range(24):
        dibujo.text((150, 200 + i * 90), "Documento" if i % 2 else "C.C.", fill=(0, 0, 0), font=fuente)
        dibujo.text((700, 200 + i * 90), f"1.012.345.{600 + i} expedida en Bogotá", fill=(20, 40, 200), font=fuente)
    original = preparar(_png(imagen)).renglones
    sin_color = preparar(_png(imagen), ("sin_color",))
    assert sin_color.filtros == ("sin_color",) and sin_color.renglones >= original >= 20


def _tarjeta(numero: str = "1.234.567.890") -> Image.Image:
    tarjeta = Image.new("L", (856, 540), 175)
    dibujo = ImageDraw.Draw(tarjeta)
    fuente = ImageFont.load_default(size=34)
    for i, linea in enumerate(["REPUBLICA DE COLOMBIA", "IDENTIFICACION PERSONAL", "CEDULA DE CIUDADANIA",
                               f"NUMERO {numero}", "APELLIDOS EJEMPLO PRUEBA", "NOMBRES MUESTRA"]):
        dibujo.text((40, 40 + i * 75), linea, fill=20, font=fuente)
    return tarjeta


def test_fotocopia_de_cedula_se_recorta_por_cara_y_se_amplia():
    hoja = Image.new("L", (2550, 3300), 250)
    hoja.paste(_tarjeta(), (300, 400))
    hoja.paste(_tarjeta().transpose(Image.Transpose.FLIP_LEFT_RIGHT), (300, 1300))
    cajas = dg.cajas_de_tarjeta(hoja)
    assert len(cajas) == 2 and diagnosticar(hoja).tarjetas == 2
    assert all(abs(x0 - 300) < 40 and abs(x1 - 1156) < 40 for x0, _, x1, _ in cajas)
    recortes = dg.tarjetas(_png(hoja))
    assert len(recortes) == 2
    ampliada, *_, binaria = (Image.open(io.BytesIO(v)) for v in recortes[0].variantes)
    assert ampliada.width == dg.ANCHO_TARJETA and set(np.unique(np.asarray(binaria))) <= {0, 255}


def test_foto_de_cedula_sobre_la_mesa_o_que_llena_la_imagen_es_una_tarjeta():
    foto = Image.new("L", (2400, 1800), 90)
    foto.paste(_tarjeta().point(lambda v: v + 40).resize((1600, 1010)), (400, 380))
    ((x0, y0, x1, y1),) = dg.cajas_de_tarjeta(foto)
    assert abs(x0 - 400) < 40 and abs(x1 - 2000) < 40 and abs(y0 - 380) < 40 and abs(y1 - 1390) < 40
    assert dg.cajas_de_tarjeta(_tarjeta().resize((1600, 1010))) == [(0, 0, 1600, 1010)]


def test_pagina_de_texto_no_tiene_tarjetas():
    assert dg.cajas_de_tarjeta(_pagina()) == [] and dg.tarjetas(_png(Image.new("L", (1700, 2200), 255))) == ()
    assert diagnosticar(_pagina()).tarjetas == 0


@pytest.mark.parametrize("cuarto, grados", [(0, 0), (0, 9), (0, -13), (90, 0), (90, 7), (270, -10)])
def test_direccion_del_texto_reconoce_pagina_acostada_e_inclinada(cuarto, grados):
    girada = _pagina().rotate(cuarto, expand=True).rotate(grados, expand=True, fillcolor=255)
    d = diagnosticar(girada)
    assert d.acostada is (cuarto % 180 == 90) and abs(d.inclinacion + grados) <= 0.5
    filtros = preparar(_png(girada)).filtros
    assert ("acostada" in filtros) is d.acostada and ("enderezar" in filtros) is bool(grados)


def test_foto_de_hoja_acostada_se_recorta_y_se_gira():
    hoja = _pagina("RGB", fondo=(245, 245, 240), tinta=(10, 10, 10)).resize((1500, 1950)).rotate(90, expand=True)
    foto = Image.new("RGB", (2700, 2400), (70, 55, 45))
    foto.paste(hoja, (380, 420))
    preparada = preparar(_png(foto))
    assert {"hoja", "acostada"} <= set(preparada.filtros)
    recta = Image.open(io.BytesIO(preparada.imagen))
    assert recta.height > recta.width


def test_sombra_fuerte_sobre_casi_toda_la_hoja_no_se_toma_por_texto_claro():
    luz = np.clip(np.linspace(1.6, 0.35, 2000, dtype=np.float32), 0.35, 1.0) ** 1.5
    luz[600:] = np.minimum(luz[600:], 0.4)
    sombreada = Image.fromarray((np.asarray(_pagina(), dtype=np.float32) * luz[None, :]).astype(np.uint8), "L")
    d = diagnosticar(sombreada)
    assert not d.invertida and "iluminacion" in d.filtros()


def test_quiza_de_cabeza_solo_en_la_pagina_al_reves():
    assert not diagnosticar(_pagina()).quiza_de_cabeza
    assert diagnosticar(_pagina().rotate(180)).quiza_de_cabeza
