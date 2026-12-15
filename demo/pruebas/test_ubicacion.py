"""El resaltado cae exactamente sobre el valor de la ficha, dentro de su cita."""
from __future__ import annotations

import io
import shutil

import numpy as np
import pikepdf
import pytest
from PIL import Image, ImageDraw
from reportlab.lib.colors import black, red
from reportlab.pdfgen import canvas

from demo import paginas, ubicacion
from radicacion.evaluacion import banco_paginas

TOLERANCIA_PX = 4
CITA = "Trabajadora afectada: Luisa Fernanda Rincón Ávila, C.C. 1.000.456.123, del siniestro 601248753"
VALOR, MOSTRADO = "1000456123", "1000456123"


def _caja_roja(imagen: Image.Image) -> tuple[float, float, float, float]:
    a = np.asarray(imagen.convert("RGB")).astype(int)
    rojo = (a[..., 0] > 150) & (a[..., 1] < 110) & (a[..., 2] < 110)
    ys, xs = np.nonzero(rojo)
    assert len(xs), "no hay tinta roja en la página"
    alto, ancho = rojo.shape
    return xs.min() / ancho, ys.min() / alto, (xs.max() + 1) / ancho, (ys.max() + 1) / alto


def _union(cajas):
    return (min(c[0] for c in cajas), min(c[1] for c in cajas), max(c[2] for c in cajas), max(c[3] for c in cajas))


def _cerca(caja, esperada, ancho_px, alto_px, tolerancia=TOLERANCIA_PX):
    dif = [abs(caja[0] - esperada[0]) * ancho_px, abs(caja[1] - esperada[1]) * alto_px,
           abs(caja[2] - esperada[2]) * ancho_px, abs(caja[3] - esperada[3]) * alto_px]
    assert max(dif) <= tolerancia, f"desvío de {max(dif):.1f} px (cajas {caja} vs {esperada})"


def _linea(lienzo, x, y, partes):
    for texto, color in partes:
        lienzo.setFillColor(color)
        lienzo.drawString(x, y, texto)
        x += lienzo.stringWidth(texto, "Helvetica", 11)


def _pdf(giro: int = 0, recorte: bool = False) -> bytes:
    salida = io.BytesIO()
    lienzo = canvas.Canvas(salida, pagesize=(612, 792))
    lienzo.setFont("Helvetica", 11)
    _linea(lienzo, 60, 700, [("Medellín, 2 de marzo de 2026", black)])
    _linea(lienzo, 60, 660, [("Trabajadora afectada: Luisa Fernanda Rincón Ávila, C.C. ", black), ("1.000.456.123", red),
                             (", del", black)])
    _linea(lienzo, 60, 645, [("siniestro 601248753 por accidente de trabajo. Otro documento: C.C. 79.111.222.", black)])
    lienzo.showPage()
    lienzo.save()
    datos = salida.getvalue()
    if not giro and not recorte:
        return datos
    with pikepdf.open(io.BytesIO(datos)) as pdf:
        pagina = pdf.pages[0]
        if giro:
            pagina.obj.Rotate = giro
        if recorte:
            pagina.obj.CropBox = pikepdf.Array([40, 300, 580, 760])
        nuevo = io.BytesIO()
        pdf.save(nuevo)
        return nuevo.getvalue()


@pytest.mark.parametrize("giro,recorte", [(0, False), (90, False), (180, False), (270, False), (0, True)])
def test_pdf_nativo_el_valor_cae_sobre_su_tinta(giro, recorte):
    contenido = _pdf(giro, recorte)
    imagen = paginas.pagina(contenido, "application/pdf", 1)
    r = paginas.localizar(paginas.palabras_pdf(contenido, 1), CITA, VALOR, MOSTRADO)
    assert r["estado"] == ubicacion.EXACTO
    _cerca(_union(r["valor"]), _caja_roja(imagen), *imagen.size)
    cita = _union(r["cita"])
    valor = _union(r["valor"])
    assert cita[0] <= valor[0] + 0.01 and cita[2] >= valor[2] - 0.01


def _escaneo() -> Image.Image:
    if not banco_paginas.fuentes_disponibles():
        pytest.skip("faltan las fuentes DejaVu")
    letra = banco_paginas.fuente("serif", 42)
    imagen = Image.new("RGB", (2000, 1400), "white")
    dibujo = ImageDraw.Draw(imagen)
    y = 200
    for partes in ([("Medellín, 2 de marzo de 2026", "black")],
                   [("Trabajadora afectada: Luisa Fernanda Rincón Ávila,", "black")],
                   [("identificada con C.C. ", "black"), ("1.000.456.123", (220, 20, 20)), (", del", "black")],
                   [("siniestro 601248753 por accidente de trabajo.", "black")],
                   [("Otro documento citado en la carta: C.C. 79.111.222.", "black")]):
        x = 150
        for texto, color in partes:
            dibujo.text((x, y), texto, fill=color, font=letra)
            x += letra.getlength(texto)
        y += 90
    return imagen


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="requiere Tesseract")
@pytest.mark.parametrize("giro", [0, 90])
def test_escaneo_el_valor_cae_sobre_su_tinta(giro):
    imagen = _escaneo()
    if giro:
        imagen = imagen.rotate(giro, expand=True)
    cita = ("Trabajadora afectada: Luisa Fernanda Rincón Ávila, identificada con C.C. 1.000.456.123, del siniestro "
            "601248753")
    r = paginas.localizar(paginas.palabras_imagen(imagen), cita, VALOR, MOSTRADO)
    assert r["estado"] == ubicacion.EXACTO
    escala = paginas.ANCHO_PAGINA / imagen.width
    _cerca(_union(r["valor"]), _caja_roja(imagen), paginas.ANCHO_PAGINA, imagen.height * escala, tolerancia=8)


def test_si_la_cita_no_esta_no_se_resalta_otra_cosa():
    contenido = _pdf()
    r = paginas.localizar(paginas.palabras_pdf(contenido, 1), "Calificado por la junta en audiencia del 5 de mayo",
                          "1000999888", "1000999888")
    assert r["estado"] == ubicacion.NO_UBICADA and r["valor"] == [] and r["cita"] == []


def test_valor_deducido_resalta_solo_la_frase():
    contenido = _pdf()
    r = paginas.localizar(paginas.palabras_pdf(contenido, 1), "siniestro 601248753 por accidente de trabajo",
                          "accidente_laboral_codigo", None)
    assert r["estado"] == ubicacion.SOLO_CITA and r["valor"] == [] and r["cita"]


def test_valor_en_el_texto_con_tildes_saltos_y_puntos_de_miles():
    texto = "Buenos días.\n\nRemitimos la solicitud de la TRABAJADORA AFECTADA: luisa fernanda rincon avila,\nC.C.\n1.000.456.123."
    cita = "trabajadora afectada: Luisa Fernanda Rincón Ávila, C.C. 1.000.456.123"
    r = ubicacion.ubicar_en_texto(texto, cita, "1000456123")
    assert r["estado"] == ubicacion.EXACTO
    (a, b), = r["valor"]
    assert texto[a:b] == "1.000.456.123"
    nombre = ubicacion.ubicar_en_texto(texto, cita, "Luisa Fernanda Rincón Ávila")
    (a, b), = nombre["valor"]
    assert texto[a:b] == "luisa fernanda rincon avila,"[:-1]


@pytest.mark.parametrize("escrito", ["10/02/2026", "10 de febrero de 2026", "febrero 10 de 2026", "10-feb-2026"])
def test_fechas_en_distintos_formatos(escrito):
    texto = f"Dictamen emitido el {escrito} por la junta."
    r = ubicacion.ubicar_en_texto(texto, f"Dictamen emitido el {escrito}", "2026-02-10", "10/02/2026")
    assert r["estado"] == ubicacion.EXACTO
    (a, b), = r["valor"]
    assert ubicacion.normalizar(texto[a:b]) == ubicacion.normalizar(escrito)


def test_nit_con_digito_de_verificacion_resalta_solo_el_nit():
    texto = "Empresa remitente: Comercializadora Andina, NIT 900.456.781-6, Medellín"
    r = ubicacion.ubicar_en_texto(texto, "NIT 900.456.781-6", "900456781")
    (a, b), = r["valor"]
    assert texto[a:b] == "900.456.781"
