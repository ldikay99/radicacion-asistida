"""Métricas de calidad del texto y preprocesamiento de imagen."""
from __future__ import annotations

import io

import pytest
from PIL import Image

from muestras import generar_muestras as gm
from radicacion.adaptadores.ocr_simulado import resultado_sintetico
from radicacion.p1_recepcion.ocr import preprocesamiento
from radicacion.p1_recepcion.ocr.metricas import defecto_irreparable, evaluar_ocr, evaluar_texto, medir
from radicacion.puertos import PalabraOCR, ResultadoOCR

PROSA = ("La Junta Regional de Calificación de Invalidez remite la constancia de ejecutoria del dictamen "
         "emitido a favor del trabajador, identificado con cédula 1.000.234.567.")


def test_prosa_en_espanol_es_aceptable():
    m = medir(PROSA)
    assert m.validos > 0.99 and m.basura == 0 and m.diccionario > 0.8
    assert evaluar_texto(PROSA) is None


def test_texto_corto_basura_y_fuera_de_diccionario():
    assert evaluar_texto("Pág. 2") == "texto_insuficiente"
    assert evaluar_texto("�" * 3 + " (cid:12)(cid:14) " + "texto normal de relleno " * 3) == "caracteres_basura"
    assert evaluar_texto("xqzt brwk plmnt vrrsk qwzx tktk prrq zzxq wwqv kjhg") == "palabras_fuera_de_diccionario"
    assert evaluar_texto("a b c d e f g h i j k l m n o p q r s t u v w x y z") == "forma_de_palabras"
    assert evaluar_texto("Seguimiento a y o e u i a la administradora regional correspondiente y documentación a y o") == "palabras_de_un_caracter"


def test_tabla_numerica_no_se_mide_por_diccionario():
    assert evaluar_texto("CC | 1000234567 | 15/01/2026 | 590123456\nCC | 1000345678 | 20/02/2026 | 590765432") is None


def test_ocr_confianza_y_palabras_dudosas():
    assert evaluar_ocr(resultado_sintetico(PROSA, 0.95)) is None
    assert evaluar_ocr(resultado_sintetico(PROSA, 0.79)) == "confianza_baja"
    palabras = tuple(PalabraOCR(p, 0.5 if i % 3 == 0 else 0.99) for i, p in enumerate(PROSA.split()))
    assert evaluar_ocr(ResultadoOCR(PROSA, "m", palabras=palabras, confianza_media=0.9)) == "palabras_dudosas"


def test_defecto_irreparable_solo_con_calidad_baja():
    assert defecto_irreparable(ResultadoOCR("x", "m", calidad=0.3, defectos={"document_cutoff": 0.8})) == "cortada"
    assert defecto_irreparable(ResultadoOCR("x", "m", calidad=0.8, defectos={"blurry": 0.9})) is None


@pytest.mark.parametrize("grados, corregida", [(5, True), (-2, True), (1, False)])
def test_para_ocr_corrige_la_inclinacion_desde_1_5_grados(grados, corregida):
    from radicacion.evaluacion import escaneos

    base = escaneos.pagina(escaneos.lineas_solicitud("Laura Sintetica Uno", "1.012.345.678", "501234563"))
    original = gm.a_bytes(base.rotate(grados, expand=True, fillcolor=255), "PNG")
    datos, mime = preprocesamiento.para_ocr(Image.open(io.BytesIO(original)), original)
    mismos_pixeles = Image.open(io.BytesIO(datos)).tobytes() == Image.open(io.BytesIO(original)).tobytes()
    assert mime == "image/png" and mismos_pixeles != corregida
    restante = preprocesamiento.estimar_inclinacion(Image.open(io.BytesIO(datos)).convert("L"))
    assert abs(restante) < preprocesamiento.INCLINACION_MINIMA


@pytest.mark.parametrize("con_original", [True, False], ids=["original_apto", "normalizada"])
def test_enderezado_no_pasa_el_tope_de_megapixeles(monkeypatch, con_original):
    """4000×10000 (40 MP) enderezada 3° ocupa 46 MP si no se reduce después de inclinar."""
    monkeypatch.setattr(preprocesamiento, "detectar_rotacion", lambda imagen: 0)
    monkeypatch.setattr(preprocesamiento, "inclinacion_a_corregir", lambda imagen: 3.0)
    original = gm.a_bytes(Image.new("L", (4000, 10000), 255), "PNG")
    imagen = Image.open(io.BytesIO(original))
    assert preprocesamiento.lista_para_ocr(imagen)
    datos, mime = preprocesamiento.para_ocr(imagen, original if con_original else None)
    salida = Image.open(io.BytesIO(datos))
    assert mime == "image/png" and salida.width * salida.height <= preprocesamiento.MAX_PIXELES_OCR


@pytest.mark.parametrize("con_original", [True, False], ids=["original_apto", "normalizada"])
def test_png_para_ocr_no_pasa_el_tope_de_bytes(monkeypatch, con_original):
    import numpy as np

    monkeypatch.setattr(preprocesamiento, "detectar_rotacion", lambda imagen: 0)
    monkeypatch.setattr(preprocesamiento, "inclinacion_a_corregir", lambda imagen: 0.0)
    ruido = np.random.default_rng(0).integers(0, 256, (6000, 4000), dtype=np.uint8)
    original = gm.a_bytes(Image.fromarray(ruido, "L"), "PNG", compress_level=1)
    assert len(original) > preprocesamiento.MAX_BYTES_IMAGEN_OCR
    datos, mime = preprocesamiento.para_ocr(Image.open(io.BytesIO(original)), original if con_original else None)
    assert mime == "image/png" and len(datos) <= preprocesamiento.MAX_BYTES_IMAGEN_OCR


def test_estimar_inclinacion_detecta_el_giro():
    imagen = gm.imagen_texto(["Linea de prueba numero uno para enderezar"] * 12, ancho=1800)
    girada = imagen.rotate(-3, expand=False, fillcolor=255)
    assert abs(preprocesamiento.estimar_inclinacion(girada) - 3.0) <= 0.5


def test_recorte_ampliado_para_leer_digitos():
    imagen = gm.a_bytes(gm.imagen_texto(["1.000.234.567"] * 10, ancho=1700), "PNG")
    recorte = Image.open(io.BytesIO(preprocesamiento.recortar(imagen, (0.0, 0.0, 0.5, 0.02))))
    assert recorte.height >= 96


CARTA = ["Señor juez, solicito copia del dictamen de pérdida de capacidad laboral",
         "emitido por la junta regional de calificación de invalidez del Valle.",
         "Adjunto cédula de ciudadanía número 1.000.912.345 y la historia clínica",
         "con los soportes de la incapacidad temporal expedida por la EPS."] * 6


def _con_ruido(imagen: Image.Image) -> Image.Image:
    import numpy as np
    from PIL import ImageFilter

    suave = np.asarray(imagen.filter(ImageFilter.GaussianBlur(1)), dtype=np.int16)
    ruido = np.random.default_rng(7).normal(0, 20, suave.shape).astype(np.int16)
    return Image.fromarray(np.clip(suave + ruido, 0, 255).astype(np.uint8))


@pytest.mark.parametrize("ruido", [False, True])
@pytest.mark.parametrize("giro", [0, 90, 180, 270])
def test_orientacion_se_detecta_y_se_corrige(giro, ruido):
    derecha = gm.imagen_texto(CARTA, ancho=1800)
    if ruido:
        derecha = _con_ruido(derecha)
    girada = derecha.rotate(giro, expand=True)
    assert preprocesamiento.detectar_rotacion(girada) == (360 - giro) % 360
    assert preprocesamiento.enderezar(girada).tobytes() == derecha.tobytes()


def test_orientacion_sin_evidencia_no_gira():
    import numpy as np
    from PIL import ImageFilter

    foto = Image.fromarray(np.random.default_rng(3).integers(0, 255, (900, 1200), dtype=np.uint8))
    assert preprocesamiento.detectar_rotacion(foto.filter(ImageFilter.GaussianBlur(6))) == 0
    assert preprocesamiento.detectar_rotacion(gm.imagen_texto(["Radicado ENT2026"], ancho=1800)) == 0
    assert preprocesamiento.detectar_rotacion(Image.new("L", (1700, 2200), 255)) == 0


def test_para_ocr_conserva_los_pixeles_de_la_derecha_y_gira_el_invertido():
    """Siempre se vuelve a dibujar (nunca va el archivo recibido), con los mismos píxeles si ya está derecha."""
    derecha = gm.imagen_texto(CARTA, ancho=1800)
    original = gm.a_bytes(derecha, "PNG")
    datos, mime = preprocesamiento.para_ocr(Image.open(io.BytesIO(original)), original)
    assert mime == "image/png" and Image.open(io.BytesIO(datos)).tobytes() == derecha.tobytes()
    invertida = gm.a_bytes(derecha.rotate(180), "PNG")
    datos, mime = preprocesamiento.para_ocr(Image.open(io.BytesIO(invertida)), invertida)
    assert mime == "image/png" and Image.open(io.BytesIO(datos)).tobytes() == derecha.tobytes()


def test_jpeg_invertido_se_gira_como_jpeg_sin_decodificarlo_completo_para_detectar(monkeypatch):
    import numpy as np

    derecha = gm.imagen_texto(CARTA, ancho=2400).convert("RGB")
    ruido = np.random.default_rng(0).normal(0, 6, (derecha.height, derecha.width, 3)).astype(np.int16)
    derecha = Image.fromarray(np.clip(np.asarray(derecha, dtype=np.int16) + ruido, 0, 255).astype(np.uint8))
    original = gm.a_bytes(derecha.rotate(180), "JPEG", quality=85)
    tamanos = []
    detectar = preprocesamiento.detectar_rotacion

    def espiar(imagen):
        tamanos.append(imagen.size)
        return detectar(imagen)

    monkeypatch.setattr(preprocesamiento, "detectar_rotacion", espiar)
    datos, mime = preprocesamiento.para_ocr(Image.open(io.BytesIO(original)), original)
    assert mime == "image/jpeg" and len(datos) <= 1.5 * len(original)
    assert Image.open(io.BytesIO(datos)).size == derecha.size
    assert tamanos and max(tamanos[0]) <= max(derecha.size) // 2
