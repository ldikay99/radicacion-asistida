"""Banco de OCR: métricas de texto y campos."""
from __future__ import annotations

import io

import pytest
from PIL import Image, ImageDraw

from radicacion.evaluacion import banco_degradaciones, banco_ocr
from radicacion.config import Config
from radicacion.evaluacion.banco_metricas import (
    TOLERANCIAS_GLOBALES,
    LecturaPagina,
    Tolerancias,
    calibracion,
    cer,
    comparar,
    distancia,
    evaluar_campos,
    evaluar_pagina,
    palabras_recuperadas,
    resumir,
    wer,
)
from radicacion.evaluacion.banco_paginas import PLANTILLAS, Campo, fuentes_disponibles, generar
from radicacion.p1_recepcion.lectura import ErrorLectura, ResultadoLectura, TextoLeido
from radicacion.seguridad import detectar_mime

requiere_fuentes = pytest.mark.skipif(not fuentes_disponibles(), reason="requiere las fuentes DejaVu")


def test_distancia_cer_y_wer_normalizan_espacios_y_separan_tildes():
    assert distancia("kitten", "sitting") == 3
    assert distancia("", "abc") == 3 and distancia(["a", "b"], ["a", "b"]) == 0
    referencia = "Pérdida de  capacidad\nlaboral"
    assert cer(referencia, "Pérdida de capacidad laboral") == 0
    assert cer(referencia, "Perdida de capacidad laboral") == pytest.approx(1 / 28, abs=1e-4)
    assert cer(referencia, "Perdida de capacidad laboral", tildes=False) == 0
    assert wer(referencia, "Pérdida de capacidad") == pytest.approx(0.25)
    assert cer("abc", "x" * 50) == 1.0


def test_pagina_sin_texto_solo_falla_si_el_motor_inventa_texto():
    assert cer("", "") == 0 and cer("", " | ") == 0
    assert cer("", "texto inventado por el motor") == 1.0


def test_palabras_recuperadas_no_dependen_del_orden():
    assert palabras_recuperadas("uno dos, tres", "tres uno dos") == 1.0
    assert palabras_recuperadas("uno dos tres cuatro", "uno dos") == 0.5
    assert palabras_recuperadas("", "algo") is None


CAMPOS = (Campo("documento", "1012345678"), Campo("nit", "860069804"), Campo("fecha", "2026-03-02"),
          Campo("siniestro", "501234563"), Campo("radicado", "ENT20260000012345"),
          Campo("nombre", "José Ñáñez Gutiérrez"), Campo("fecha", "1985-07-15", manuscrito=True))
TEXTO = ("Yo, JOSÉ ÑÁÑEZ GUTIÉRREZ, identificado con C.C. 1.012.345.678, empleado de la empresa con NIT "
         "860.069.804-2, solicito el 2 de marzo de 2026 la calificación del siniestro No. 501234563. "
         "Ref.: ENT-2026-0000012345. Nacimiento: 15/07/1985.")


def test_campos_leidos_extraidos_y_valores_errados():
    conteos = evaluar_campos(CAMPOS, TEXTO).conteos
    for campo in ("documento", "nit", "fecha", "siniestro", "radicado", "nombre"):
        assert conteos[campo]["correctos"] == conteos[campo]["esperados"] == 1
        assert conteos[campo]["extraidos"] == 1 and conteos[campo]["errados"] == 0
    assert conteos["fecha"]["manuscritos_esperados"] == conteos["fecha"]["manuscritos_correctos"] == 1

    errado = evaluar_campos(CAMPOS, TEXTO.replace("1.012.345.678", "1.012.345.078").replace("ÑÁÑEZ", "ÑAÑES"))
    assert errado.conteos["documento"] == {"esperados": 1, "correctos": 0, "extraidos": 0, "errados": 1,
                                           "manuscritos_esperados": 0, "manuscritos_correctos": 0}
    assert errado.conteos["nombre"]["correctos"] == 0
    assert set(errado.fallidos) == {"documento", "nombre"}


def test_campo_leido_sin_etiqueta_no_cuenta_como_extraido():
    conteos = evaluar_campos([Campo("documento", "7172381")], "Número de documento Fecha\n7172381 15/10/1963").conteos
    assert conteos["documento"]["correctos"] == 1 and conteos["documento"]["extraidos"] == 0
    assert conteos["fecha"]["errados"] == 1


def pagina(cer_: float = 0.0, confianza: float | None = 0.9, revision: bool = False, errada: bool = False,
           segundos: float = 1.0, **extra) -> dict:
    base = {"id": "p", "familia": "ruido", "escenario": "ruido_1", "plantilla": "solicitud", "cer": cer_,
            "cer_sin_tildes": cer_, "wer": cer_, "palabras_recuperadas": 1 - cer_, "confianza": confianza,
            "campos": {"documento": {"esperados": 1, "correctos": int(not errada), "extraidos": int(not errada),
                                     "errados": int(errada), "manuscritos_esperados": 0, "manuscritos_correctos": 0}},
            "lectura_errada": errada, "debe_revision": errada, "fue_a_revision": revision, "segundos": segundos,
            "memoria_mb": 100.0, "memoria_tesseract_mb": 80.0, "memoria_trabajador_mb": 900.0,
            "memoria_trabajador_residente_mb": 300.0, "limite_trabajador_mb": 1536, "pico_sobre_limite": 0.586}
    return {**base, **extra}


def test_resumen_revision_errores_peligrosos_y_calibracion():
    paginas = [pagina(confianza=0.85), pagina(0.4, 0.92, errada=True), pagina(0.5, 0.5, revision=True, errada=True),
               pagina(0.0, None, revision=True, segundos=3.0)]
    r = resumir(paginas)
    assert r["paginas"] == 4 and r["exactitud_campos"] == 0.5 and r["valores_errados"] == 2
    assert r["revision"] == {"debe_y_fue": 1, "debe_y_no_fue": 1, "no_debe_y_fue": 1, "no_debe_y_no_fue": 1}
    assert r["errores_confianza_alta"] == 1 and r["errores_silenciosos"] == 1
    assert r["segundos_mediana"] == 1.0 and r["memoria_pico_mb"] == 100.0
    assert r["memoria_trabajador_pico_mb"] == 900.0 and r["limite_trabajador_mb"] == 1536
    assert r["pico_sobre_limite"] == 0.586
    tramos = {f["tramo"]: f for f in calibracion(paginas)}
    assert tramos["0.90-0.95"]["paginas"] == 1 and tramos["0.90-0.95"]["lecturas_erradas"] == 1
    assert tramos["0.90-0.95"]["brecha"] == pytest.approx(0.92 - 0.6)
    assert tramos["0.00-0.55"]["paginas"] == 1 and tramos["sin_confianza"]["paginas"] == 1


def test_evaluar_pagina_marca_revision_debida_por_ilegible_o_manuscrito():
    identidad = {"id": "x#1"}
    impreso = TEXTO.replace(" Nacimiento: 15/07/1985.", "")
    limpia = evaluar_pagina(identidad, impreso, CAMPOS[:6], LecturaPagina(impreso, 0.95, False), ilegible=False)
    assert not limpia["lectura_errada"] and not limpia["debe_revision"] and limpia["cer"] == 0
    ilegible = evaluar_pagina(identidad, impreso, CAMPOS[:6], LecturaPagina(impreso, 0.95, False), ilegible=True)
    manuscrita = evaluar_pagina(identidad, TEXTO, CAMPOS, LecturaPagina(TEXTO, 0.95, False), ilegible=False)
    assert ilegible["debe_revision"] and manuscrita["debe_revision"] and not manuscrita["lectura_errada"]


def test_comparacion_con_la_linea_base_marca_regresiones_y_mejoras():
    base = {"global": resumir([pagina(0.10), pagina(0.10)]), "por_familia": {"ruido": resumir([pagina(0.10)])}}
    igual = {"global": resumir([pagina(0.11), pagina(0.11)]), "por_familia": {"ruido": resumir([pagina(0.11)])}}
    assert comparar(igual, base) == {"regresiones": [], "mejoras": []}
    peor = {"global": resumir([pagina(0.2), pagina(0.1, errada=True, segundos=2.0)]),
            "por_familia": {"ruido": resumir([pagina(0.2)])}}
    regresiones = comparar(peor, base)["regresiones"]
    assert any(r.startswith("global: CER medio") for r in regresiones)
    assert any(r.startswith("global: exactitud de campos") for r in regresiones)
    assert any(r.startswith("ruido: CER medio") for r in regresiones)
    assert not any("segundos_mediana" in r for r in regresiones)
    lenta = {"global": resumir([pagina(0.1, segundos=4.0), pagina(0.1, segundos=4.0)]), "por_familia": {}}
    assert any("segundos_mediana" in r for r in comparar(lenta, base)["regresiones"])
    assert not comparar(lenta, base, Tolerancias(tiempo=4.0))["regresiones"]
    mejor = {"global": resumir([pagina(0.0), pagina(0.0)]), "por_familia": {}}
    assert comparar(mejor, base)["mejoras"] and not comparar(mejor, base)["regresiones"]
    assert not comparar(lenta, base, tiempos=False)["regresiones"]


def test_comparacion_global_solo_mira_totales_con_tolerancias_amplias():
    base = {"global": resumir([pagina(0.10)] * 10), "por_familia": {"ruido": resumir([pagina(0.10)])}}
    familia_peor = {"global": resumir([pagina(0.14)] * 10), "por_familia": {"ruido": resumir([pagina(0.5)])}}
    familia_peor["global"]["segundos_mediana"] = 50.0
    assert comparar(familia_peor, base, TOLERANCIAS_GLOBALES, estricta=False)["regresiones"] == []
    assert comparar(familia_peor, base)["regresiones"]
    dos_errados = {"global": resumir([pagina(0.1, errada=True, confianza=0.5)] * 2 + [pagina(0.1)] * 8)}
    tres_errados = {"global": resumir([pagina(0.1, errada=True, confianza=0.5)] * 3 + [pagina(0.1)] * 7)}
    def errados(actual: dict) -> bool:
        return any("valores errados" in r for r in comparar(actual, base, TOLERANCIAS_GLOBALES, False)["regresiones"])

    assert not errados(dos_errados) and errados(tres_errados)
    muchos = {"global": {**base["global"], "valores_errados": 20}}
    mas = {"global": {**base["global"], "valores_errados": 25}}
    assert not comparar(mas, muchos, TOLERANCIAS_GLOBALES, estricta=False)["regresiones"]


def test_linea_base_con_otro_motor_se_compara_en_modo_global(tmp_path):
    informe = {"perfil": "rapido", "motor": {"ocr": "tesseract", "version": "5.5.0", "idioma": "spa", "modelo": "a"},
               "trabajadores": 4, "documentos": 1, "paginas": 1, "global": resumir([pagina(0.1)]), "calibracion": [],
               "por_familia": {"ruido": resumir([pagina(0.1)])}, "por_escenario": {}}
    ruta = banco_ocr.guardar_linea_base(informe, tmp_path / "base.json")
    otro_motor = {**informe, "motor": {**informe["motor"], "version": "5.3.0"},
                  "por_familia": {"ruido": resumir([pagina(0.9)])}}
    resultado = banco_ocr.comparar_con_linea_base(otro_motor, ruta)
    assert resultado["modo"] == "global" and resultado["motor_distinto"] and not resultado["regresiones"]
    mismo = {**informe, "por_familia": {"ruido": resumir([pagina(0.9)])}}
    assert banco_ocr.comparar_con_linea_base(mismo, ruta)["modo"] == "estricta"
    assert banco_ocr.comparar_con_linea_base(mismo, ruta)["regresiones"]
    assert banco_ocr.comparar_con_linea_base(mismo, ruta, estricta=False)["regresiones"] == []


def test_idiomas_de_tesseract_desde_list_langs(monkeypatch):
    salida = 'List of available languages in "/opt/tessdata/" (2):\nosd\nspa\n'
    monkeypatch.setattr(banco_ocr.subprocess, "run",
                        lambda *a, **k: banco_ocr.subprocess.CompletedProcess(a, 0, salida, ""))
    carpeta, idiomas = banco_ocr.idiomas_tesseract(Config())
    assert carpeta.as_posix() == "/opt/tessdata" and idiomas == ("osd", "spa")

    def sin_binario(*a, **k):
        raise FileNotFoundError("tesseract")

    monkeypatch.setattr(banco_ocr.subprocess, "run", sin_binario)
    assert banco_ocr.idiomas_tesseract(Config()) == (None, ())


def test_lectura_de_pagina_junta_regiones_y_detecta_envio_a_revision():
    resultado = ResultadoLectura(
        textos=[TextoLeido("a", "a.pdf", "anexo", 1, "uno", origen="ocr", confianza=0.9),
                TextoLeido("a", "a.pdf", "anexo", 1, "región", origen="ocr", confianza=0.7),
                TextoLeido("a", "a.pdf", "anexo", 2, "dos", origen="ocr", confianza=0.95)],
        errores=[ErrorLectura("a", "baja_calidad", "confianza_baja", 2), ErrorLectura("a", "pdf_reparado")])
    primera = banco_ocr.lectura_de_pagina(resultado, 1, 2)
    segunda = banco_ocr.lectura_de_pagina(resultado, 2, 2)
    assert primera.texto == "uno\nregión" and primera.confianza == 0.7 and not primera.revision
    assert segunda.revision and segunda.motivos == ("baja_calidad:confianza_baja",)


def test_perfiles_cubren_todos_los_escenarios_y_el_rapido_esta_en_el_completo():
    completo, rapido = banco_ocr.tareas("completo"), banco_ocr.tareas("rapido")
    assert set(rapido) <= set(completo) and len(rapido) <= 12
    assert {t.escenario for t in completo} == set(banco_degradaciones.ESCENARIOS)
    assert {p for t in completo for p in t.plantillas} == set(PLANTILLAS)
    assert len({t.id for t in completo}) == len(completo)
    with pytest.raises(ValueError):
        banco_ocr.tareas("otro")


def _pagina_simple() -> Image.Image:
    imagen = Image.new("RGB", (510, 660), "white")
    dibujo = ImageDraw.Draw(imagen)
    for y in range(60, 600, 30):
        dibujo.rectangle((40, y, 460, y + 12), fill=(20, 20, 20))
    dibujo.ellipse((300, 100, 420, 220), outline=(200, 30, 40), width=6)
    return imagen


_MIMES = {"png": "image/png", "jpg": "image/jpeg", "tiff": "image/tiff", "pdf": "application/pdf"}


@pytest.mark.parametrize("nombre", list(banco_degradaciones.ESCENARIOS))
def test_cada_escenario_es_determinista_y_produce_el_formato_declarado(nombre):
    escenario = banco_degradaciones.ESCENARIOS[nombre]
    primera = escenario.aplicar(_pagina_simple(), 7)
    contenido, extension = banco_degradaciones.codificar([primera], escenario.formato)
    assert detectar_mime(contenido, f"x.{extension}") == _MIMES[escenario.formato]
    assert primera.imagen.tobytes() == escenario.aplicar(_pagina_simple(), 7).imagen.tobytes()
    if escenario.formato != "pdf":
        with Image.open(io.BytesIO(contenido)) as abierta:
            abierta.load()
            assert abierta.size == primera.imagen.size


def test_fax_es_binario_con_resolucion_vertical_estandar():
    lamina = banco_degradaciones.ESCENARIOS["fax_2"].aplicar(_pagina_simple(), 1)
    contenido, _ = banco_degradaciones.codificar([lamina, lamina], "tiff")
    with Image.open(io.BytesIO(contenido)) as tiff:
        assert tiff.mode == "1" and tiff.n_frames == 2
        assert tuple(round(v) for v in tiff.info["dpi"]) == (204, 98)


@requiere_fuentes
@pytest.mark.parametrize("plantilla", list(PLANTILLAS))
def test_verdad_de_terreno_se_lee_completa_del_texto_de_referencia(plantilla):
    """."""
    for semilla in range(3):
        pagina_ = generar(plantilla, semilla)
        assert pagina_.imagen.size == (2550, 3300)
        for nombre, n in evaluar_campos(pagina_.campos, pagina_.texto).conteos.items():
            assert n["correctos"] == n["esperados"] and n["errados"] == 0, (plantilla, semilla, nombre)
            assert n["manuscritos_correctos"] == n["manuscritos_esperados"], (plantilla, semilla, nombre)
        if plantilla != "blanca":
            assert pagina_.texto.strip() and pagina_.campos or plantilla == "casi_blanca"
    assert generar(plantilla, 5).imagen.tobytes() == generar(plantilla, 5).imagen.tobytes()


@requiere_fuentes
def test_plantillas_usan_tildes_enes_y_campos_manuscritos():
    texto = " ".join(generar(p, 2).texto for p in ("solicitud", "dictamen", "formulario"))
    assert {"á", "é", "í", "ó", "ú", "ñ", "Ñ"} <= set(texto + texto.upper())
    manuscrito = generar("formulario_manuscrito", 2)
    impreso = generar("formulario", 2)
    assert any(c.manuscrito for c in manuscrito.campos) and not any(c.manuscrito for c in impreso.campos)
