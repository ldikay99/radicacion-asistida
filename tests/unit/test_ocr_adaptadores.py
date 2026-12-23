"""Adaptadores de OCR y visión con clientes falsos (sin red ni binarios): simulado, Tesseract, Document AI y Gemini."""
from __future__ import annotations

from types import SimpleNamespace as N

import pytest

from muestras import generar_muestras as gm
from radicacion.adaptadores.ocr_documentai import OCRDocumentAI
from radicacion.adaptadores.ocr_fabrica import construir_ocr, construir_vision
from radicacion.adaptadores.ocr_simulado import OCRSimulado
from radicacion.adaptadores.ocr_tesseract import OCRTesseract
from radicacion.adaptadores.vision_gemini import VisionGemini, interpretar
from radicacion.config import Config
from radicacion.puertos import OCR, LectorRegiones, OpcionesOCR

IMAGEN = gm.a_bytes(gm.imagen_texto(["Radicado"], ancho=1600), "PNG")


def test_simulado_por_documento_y_pagina_con_confianza_configurable(tmp_path):
    ocr = OCRSimulado(tmp_path, confianza=0.6, confianza_reintento=0.9, calidad=0.7)
    ocr.registrar(b"documento", "pagina uno\fpagina dos")
    primero = ocr.leer_imagen(b"render", "image/png", OpcionesOCR(clave=f"{_sha(b'documento')}:2"))
    assert (primero.texto, primero.confianza_media, primero.calidad) == ("pagina dos", 0.6, None)
    reintento = ocr.leer_imagen(b"otro", "image/png", OpcionesOCR(calidad_imagen=True, clave=f"{_sha(b'documento')}:1"))
    assert (reintento.texto, reintento.confianza_media, reintento.calidad) == ("pagina uno", 0.9, 0.7)
    assert reintento.lineas[0].caja and reintento.palabras[0].texto == "pagina"


def _sha(datos: bytes) -> str:
    import hashlib

    return hashlib.sha256(datos).hexdigest()


def _datos_tesseract(palabras: list[tuple[str, float, int]]) -> dict:
    """(texto, confianza 0-100, línea) en un mismo bloque y párrafo."""
    return {
        "text": [p[0] for p in palabras], "conf": [p[1] for p in palabras],
        "left": [10 * i for i in range(len(palabras))], "top": [20 * p[2] for p in palabras],
        "width": [50] * len(palabras), "height": [18] * len(palabras),
        "block_num": [1] * len(palabras), "par_num": [1] * len(palabras), "line_num": [p[2] for p in palabras],
    }


def test_tesseract_palabras_lineas_y_confianza():
    llamadas = []

    def ejecutor(ruta, idioma, configuracion, timeout):
        llamadas.append((idioma, configuracion, timeout))
        return _datos_tesseract([("Radicado", 96, 1), ("ENT2026", 90, 1), ("", -1, 1), ("Fecha", 80, 2)])

    ocr = OCRTesseract(ejecutor=ejecutor, version="5.4.0", timeout_s=40)
    resultado = ocr.leer_imagen(IMAGEN, "image/png")
    assert llamadas == [("spa", "--oem 1 --psm 3 --dpi 200", pytest.approx(40, abs=0.5))]
    assert resultado.texto == "Radicado ENT2026\nFecha"
    assert [(linea.texto, round(linea.confianza, 2)) for linea in resultado.lineas] == [("Radicado ENT2026", 0.93),
                                                                                        ("Fecha", 0.8)]
    assert resultado.motor == "tesseract" and resultado.version == "5.4.0"
    assert 0 <= resultado.palabras[0].caja[0] < resultado.palabras[0].caja[2] <= 1


def test_tesseract_modo_lista_blanca_y_tiempo_de_la_llamada():
    llamadas = []

    def ejecutor(ruta, idioma, configuracion, timeout):
        llamadas.append((configuracion, timeout))
        return _datos_tesseract([("1.012.345.678", 40, 1)])

    ocr = OCRTesseract(ejecutor=ejecutor, version="5", timeout_s=40, ppp=200)
    ocr.leer_imagen(IMAGEN, "image/png", OpcionesOCR(modo="bloque", caracteres="0123 456789.-", tiempo_maximo_s=7.5))
    ocr.leer_imagen(IMAGEN, "image/png", OpcionesOCR(modo="linea", tiempo_maximo_s=0.01))
    assert llamadas == [("--oem 1 --psm 6 --dpi 200 -c tessedit_char_whitelist=0123456789.-",
                         pytest.approx(7.5, abs=0.5)), ("--oem 1 --psm 7 --dpi 200", 1.0)]


def test_tesseract_lectura_y_busqueda_del_giro_comparten_el_plazo():
    import time

    llamadas = []

    def lento(ruta, idioma, configuracion, timeout):
        llamadas.append(ruta)
        time.sleep(1.2)
        return _datos_tesseract([("xxyy", 30, 1)])

    ocr = OCRTesseract(ejecutor=lento, version="5", timeout_s=40)
    assert ocr.leer_imagen(IMAGEN, "image/png", OpcionesOCR(tiempo_maximo_s=1.5)).giro == 0
    assert len(llamadas) == 1


def test_tesseract_relectura_no_vuelve_a_buscar_el_giro():
    llamadas = []

    def ejecutor(ruta, *a):
        llamadas.append(ruta)
        return _datos_tesseract([("xxyy", 30, 1)] * 6)

    ocr = OCRTesseract(ejecutor=ejecutor, version="5")
    assert ocr.leer_imagen(IMAGEN, "image/png", OpcionesOCR(buscar_giro=False)).giro == 0
    assert len(llamadas) == 1


def test_tesseract_sin_texto_legible_en_ningun_sentido_conserva_la_lectura():
    ocr = OCRTesseract(ejecutor=lambda *a: _datos_tesseract([("xxyy", 30, 1)]), version="5")
    assert ocr.leer_imagen(IMAGEN, "image/png").texto == "xxyy"


def _documento_docai():
    def layout(inicio, fin, confianza, x0=0.1):
        return N(text_anchor=N(text_segments=[N(start_index=inicio, end_index=fin)]), confidence=confianza,
                 bounding_poly=N(normalized_vertices=[N(x=x0, y=0.1), N(x=x0 + 0.2, y=0.1), N(x=x0 + 0.2, y=0.2)]))

    texto = "Radicado ENT2026\n"
    pagina = N(tokens=[N(layout=layout(0, 8, 0.98)), N(layout=layout(9, 16, 0.9, 0.4))],
               lines=[N(layout=layout(0, 17, 0.94))],
               image_quality_scores=N(quality_score=0.4, detected_defects=[N(type_="quality/defect_blurry",
                                                                            confidence=0.8)]),
               detected_languages=[N(language_code="es")])
    return N(text=texto, pages=[pagina])


class ClienteDocAI:
    def __init__(self, fallas: int = 0) -> None:
        self.fallas = fallas
        self.solicitudes = []

    def process_document(self, request, timeout):
        self.solicitudes.append(request)
        if self.fallas:
            self.fallas -= 1
            raise TimeoutError("transitorio")
        return N(document=_documento_docai())


def test_documentai_solicitud_y_respuesta():
    cliente = ClienteDocAI()
    ocr = OCRDocumentAI("proyecto", "proc", "eu", cliente=cliente, transitorias=(TimeoutError,))
    resultado = ocr.leer_imagen(IMAGEN, "image/png", OpcionesOCR(calidad_imagen=True))
    solicitud = cliente.solicitudes[0]
    assert solicitud["name"].endswith("/locations/eu/processors/proc/processorVersions/pretrained-ocr-v2.1-2024-08-07")
    assert solicitud["process_options"]["ocr_config"]["enable_image_quality_scores"] is True
    assert solicitud["process_options"]["ocr_config"]["hints"]["language_hints"] == ["es"]
    assert "pages.tokens" in solicitud["field_mask"]["paths"]
    assert [p.texto for p in resultado.palabras] == ["Radicado", "ENT2026"]
    assert resultado.calidad == 0.4 and resultado.defectos == {"blurry": 0.8} and resultado.idioma == "es"
    assert resultado.lineas[0].caja == (0.1, 0.1, 0.30000000000000004, 0.2)


def test_documentai_reintenta_errores_transitorios_y_reduce_megapixeles():
    from PIL import Image

    cliente = ClienteDocAI(fallas=2)
    ocr = OCRDocumentAI("p", "proc", cliente=cliente, transitorias=(TimeoutError,), dormir=lambda s: None)
    grande = gm.a_bytes(Image.new("L", (8000, 6000), 255), "PNG")
    ocr.leer_imagen(grande, "image/png")
    assert len(cliente.solicitudes) == 3
    enviado = Image.open(__import__("io").BytesIO(cliente.solicitudes[-1]["raw_document"]["content"]))
    assert enviado.width * enviado.height <= 40_000_000


def test_documentai_solo_us_o_eu():
    with pytest.raises(ValueError):
        OCRDocumentAI("p", "proc", "southamerica-east1", cliente=object())


def test_gemini_lectura_literal_con_cliente_falso():
    llamadas = []

    class Modelos:
        def generate_content(self, model, contents, config):
            llamadas.append((model, contents, config))
            return N(text='{"texto": "1.000.234.567", "legible": true}')

    tipos = N(Part=N(from_bytes=lambda data, mime_type: ("parte", mime_type)),
              GenerateContentConfig=lambda **k: k, ThinkingConfig=lambda **k: k)
    vision = VisionGemini("gemini-x", "p", "us-east1", cliente=N(models=Modelos()), tipos=tipos)
    lectura = vision.leer_region(b"recorte", "image/png")
    assert (lectura.texto, lectura.legible, lectura.motor) == ("1.000.234.567", True, "gemini")
    assert llamadas[0][2]["temperature"] == 0


def test_gemini_con_signos_de_duda_o_invalido_es_ilegible():
    assert not interpretar('{"texto": "1.000.2?4.567", "legible": true}', "v").legible
    assert not interpretar("no es json", "v").legible


def test_fabrica_por_configuracion():
    assert isinstance(construir_ocr(Config(proveedor_ocr="tesseract")), OCRTesseract)
    assert isinstance(construir_ocr(Config(proveedor_ocr="simulado")), OCRSimulado)
    assert construir_vision(Config()) is None
    with pytest.raises(ValueError):
        construir_ocr(Config(proveedor_ocr="documentai"))
    with pytest.raises(ValueError):
        construir_ocr(Config(proveedor_ocr="otro"))
    assert isinstance(construir_vision(Config(vision_regiones=True, proyecto_gcp="p")), LectorRegiones)
    for adaptador in (OCRTesseract(), OCRSimulado(), OCRDocumentAI("p", "x", cliente=object())):
        assert isinstance(adaptador, OCR)


def _giro_de(ruta: str) -> int:
    """La imagen de prueba es más ancha que alta y tiene un punto negro arriba a la izquierda."""
    from PIL import Image

    with Image.open(ruta) as im:
        im = im.convert("L")
        ancho, alto = im.size
        oscuro = lambda x, y: im.getpixel((x, y)) < 128  # noqa: E731
        if ancho > alto:
            return 0 if oscuro(0, 0) else 180
        return 90 if oscuro(ancho - 1, 0) else 270


def _imagen_con_marca() -> bytes:
    import io

    from PIL import Image

    im = Image.new("L", (40, 20), 255)
    im.putpixel((0, 0), 0)
    salida = io.BytesIO()
    im.save(salida, "PNG")
    return salida.getvalue()


def _por_giro(confianzas: dict[int, float], textos: dict[int, str]):
    return lambda ruta, *a: _datos_tesseract([(textos[_giro_de(ruta)], confianzas[_giro_de(ruta)], 1)] * 6)


def test_tesseract_sin_orientacion_fiable_prueba_los_giros_y_se_queda_con_el_que_se_lee():
    ejecutor = _por_giro({0: 34, 90: 70, 180: 79, 270: 30}, {0: "SOLNIINIOIDOYA", 90: "Paciente", 180: "Clínica", 270: "xx"})
    ocr = OCRTesseract(ejecutor=ejecutor, version="5")
    r = ocr.leer_imagen(_imagen_con_marca(), "image/png")
    assert (r.texto.split()[0], r.giro) == ("Clínica", 180)


def test_tesseract_un_giro_que_apenas_mejora_no_cambia_la_lectura():
    ejecutor = _por_giro({0: 50, 90: 40, 180: 55, 270: 40}, {0: "Radicado", 90: "xx", 180: "yy", 270: "zz"})
    ocr = OCRTesseract(ejecutor=ejecutor, version="5")
    r = ocr.leer_imagen(_imagen_con_marca(), "image/png")
    assert (r.texto.split()[0], r.giro) == ("Radicado", 0)


def test_tesseract_una_imagen_sin_texto_no_se_gira_por_una_palabra_suelta():
    def ejecutor(ruta, *a):
        giro = _giro_de(ruta)
        return _datos_tesseract([("xq", 32, 1)]) if giro == 180 else _datos_tesseract([])

    ocr = OCRTesseract(ejecutor=ejecutor, version="5")
    assert ocr.leer_imagen(_imagen_con_marca(), "image/png").giro == 0


def _en_columnas(textos: list[str], confianza: float) -> dict:
    """Palabras más altas que anchas, como lee Tesseract una página girada un cuarto de vuelta."""
    datos = _datos_tesseract([(t, confianza, 1) for t in textos])
    datos["width"], datos["height"] = [2] * len(textos), [12] * len(textos)
    return datos


def test_tesseract_lectura_en_columnas_gira_un_cuarto_de_vuelta():
    leidas = []

    def ejecutor(ruta, *a):
        giro = _giro_de(ruta)
        leidas.append(giro)
        if giro == 0:
            return _en_columnas(["Dictamen", "calificación", "origen", "laboral", "Junta"], 88)
        if giro == 270:
            return _datos_tesseract([(t, 91, 1) for t in ("Dictamen", "calificación", "origen", "laboral", "Junta")])
        return _datos_tesseract([("xx", 20, 1)])

    r = OCRTesseract(ejecutor=ejecutor, version="5").leer_imagen(_imagen_con_marca(), "image/png")
    assert (r.giro, r.texto.split()[0]) == (270, "Dictamen")
    assert sorted(leidas) == [0, 0, 180, 270]


def test_tesseract_pocas_palabras_en_columnas_no_giran_una_pagina_derecha():
    def ejecutor(ruta, *a):
        if _giro_de(ruta) == 0:
            datos = _datos_tesseract([(t, 90, 1) for t in ("Señor", "juez", "solicito", "copia", "del", "dictamen")])
            datos["width"][0], datos["height"][0] = 2, 12
            return datos
        return _datos_tesseract([("xx", 20, 1)])

    assert OCRTesseract(ejecutor=ejecutor, version="5").leer_imagen(_imagen_con_marca(), "image/png").giro == 0


@pytest.mark.parametrize("derecha, reves, giro, lecturas", [(30, 92, 180, 3), (92, 30, 0, 3)])
def test_tesseract_compara_una_franja_antes_de_leer_una_pagina_quiza_de_cabeza(derecha, reves, giro, lecturas):
    leidas = []

    def ejecutor(ruta, *a):
        leidas.append(_giro_de(ruta))
        return _datos_tesseract([("Paciente", reves if leidas[-1] == 180 else derecha, 1)] * 6)

    r = OCRTesseract(ejecutor=ejecutor, version="5").leer_imagen(_imagen_para_franja(), "image/png",
                                                                 OpcionesOCR(quiza_de_cabeza=True))
    assert r.giro == giro and len(leidas) == lecturas


def _imagen_para_franja() -> bytes:
    """Más ancha que alta y con la mitad izquierda negra: la franja del centro conserva la marca."""
    import io

    from PIL import Image

    im = Image.new("L", (60, 40), 255)
    im.paste(0, (0, 0, 20, 40))
    salida = io.BytesIO()
    im.save(salida, "PNG")
    return salida.getvalue()
