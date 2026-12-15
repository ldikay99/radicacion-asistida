"""Corpus sintético de escaneos degradados para evaluar el OCR real (formato en `evaluacion.etiquetas`)."""
from __future__ import annotations

import io
import json
import random
from collections.abc import Callable
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from radicacion.evaluacion.corpus import CORREO_LAURA, CORREO_MARTA
from radicacion.evaluacion.etiquetas import CARPETA_SOLICITUDES, Etiqueta, guardar_etiquetas

PPP = 300
CARTA = (2550, 3300)
CONFIANZA_SIMULADA = 0.95

PERSONAS = (
    ("Laura Sintetica Uno", "1.012.345.678", "1012345678", "501234563", CORREO_LAURA),
    ("Marta Sintetica Dos", "52.123.456", "52123456", "502345670", CORREO_MARTA),
)


def lineas_solicitud(nombre: str, cedula: str, siniestro: str) -> list[str]:
    return [
        "Bogota D.C., 2 de marzo de 2026",
        "",
        "Senores",
        "Aseguradora Sintetica S.A.",
        "Gerencia de Medicina Laboral",
        "",
        "Asunto: Solicitud de calificacion de perdida de capacidad laboral",
        "",
        f"Yo, {nombre}, identificada con C.C. {cedula}, solicito",
        "la calificacion de perdida de capacidad laboral (PCL) por enfermedad",
        f"laboral del siniestro No. {siniestro}.",
        "",
        "Agradezco informar el tramite y la fecha de la valoracion.",
        "",
        "Cordialmente,",
        "",
        nombre,
        f"C.C. {cedula}",
    ]


def pagina(lineas: list[str]) -> Image.Image:
    """Carta a 300 ppp con letra de 10 pt."""
    fuente = ImageFont.load_default(size=42)
    imagen = Image.new("L", CARTA, 255)
    dibujo = ImageDraw.Draw(imagen)
    for i, linea in enumerate(lineas):
        dibujo.text((240, 300 + i * 66), linea, fill=0, font=fuente)
    return imagen


def _ruido(imagen: Image.Image, sigma: float, desenfoque: float, semilla: int) -> Image.Image:
    generador = np.random.default_rng(semilla)
    datos = np.asarray(imagen.filter(ImageFilter.GaussianBlur(desenfoque)), dtype=np.float32)
    datos = datos + generador.normal(0.0, sigma, datos.shape)
    return Image.fromarray(np.clip(datos, 0, 255).astype(np.uint8), "L")


def _resolucion(imagen: Image.Image, ppp: int) -> Image.Image:
    escala = ppp / PPP
    return imagen.resize((round(imagen.width * escala), round(imagen.height * escala)), Image.Resampling.BILINEAR)


def _perspectiva(origen: list[tuple[float, float]], destino: list[tuple[float, float]]) -> list[float]:
    """Coeficientes de `Image.transform(PERSPECTIVE)` que llevan cada punto de `destino` a su par de `origen`."""
    filas, valores = [], []
    for (x, y), (u, v) in zip(destino, origen):
        filas += [[x, y, 1, 0, 0, 0, -u * x, -u * y], [0, 0, 0, x, y, 1, -v * x, -v * y]]
        valores += [u, v]
    return list(np.linalg.solve(np.array(filas, dtype=np.float64), np.array(valores, dtype=np.float64)))


def _foto(imagen: Image.Image, semilla: int, horizontal: bool = False) -> Image.Image:
    """Hoja fotografiada con celular: 12 MP, fondo oscuro, perspectiva, luz desigual, desenfoque y JPEG."""
    azar = random.Random(semilla)
    ancho, alto = (4032, 3024) if horizontal else (3024, 4032)
    hoja = imagen.convert("RGB").resize((2200, 2847), Image.Resampling.BILINEAR)
    if horizontal:
        hoja = hoja.transpose(Image.Transpose.ROTATE_90)
    x0, y0 = (ancho - hoja.width) // 2, (alto - hoja.height) // 2
    esquinas = [(x0 + azar.randint(-60, 60), y0 + azar.randint(-60, 60)),
                (x0 + hoja.width + azar.randint(-60, 60), y0 + azar.randint(-60, 60)),
                (x0 + hoja.width + azar.randint(-60, 60), y0 + hoja.height + azar.randint(-60, 60)),
                (x0 + azar.randint(-60, 60), y0 + hoja.height + azar.randint(-60, 60))]
    coeficientes = _perspectiva([(0, 0), (hoja.width, 0), (hoja.width, hoja.height), (0, hoja.height)], esquinas)
    proyectada = hoja.transform((ancho, alto), Image.Transform.PERSPECTIVE, coeficientes, Image.Resampling.BILINEAR,
                                fillcolor=(70, 60, 52))
    luz = np.linspace(1.0, 0.72, ancho, dtype=np.float32)[None, :, None] * \
        np.linspace(1.0, 0.85, alto, dtype=np.float32)[:, None, None]
    datos = np.clip(np.asarray(proyectada, dtype=np.float32) * luz, 0, 255).astype(np.uint8)
    return _ruido(Image.fromarray(datos, "RGB").convert("L"), 6, 1.1, semilla).convert("RGB")


DEGRADACIONES: dict[str, Callable[[Image.Image, int], Image.Image]] = {
    "limpio_300ppp": lambda i, s: i,
    "ruido_leve": lambda i, s: _ruido(i, 25, 0.6, s),
    "ruido_fuerte": lambda i, s: _ruido(i, 70, 1.3, s),
    "inclinacion_2": lambda i, s: i.rotate(2, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=255),
    "inclinacion_5": lambda i, s: i.rotate(-5, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=255),
    "resolucion_150ppp": lambda i, s: _resolucion(i, 150),
    "resolucion_100ppp": lambda i, s: _resolucion(i, 100),
    "resolucion_75ppp": lambda i, s: _resolucion(i, 75),
    "rotacion_90": lambda i, s: i.transpose(Image.Transpose.ROTATE_90),
    "rotacion_180": lambda i, s: i.transpose(Image.Transpose.ROTATE_180),
    "rotacion_270": lambda i, s: i.transpose(Image.Transpose.ROTATE_270),
    "foto_celular": lambda i, s: _foto(i, s),
    "foto_celular_horizontal": lambda i, s: _foto(i, s, horizontal=True),
    "combinado": lambda i, s: _resolucion(_ruido(i.rotate(2, resample=Image.Resampling.BICUBIC, expand=True,
                                                         fillcolor=255), 25, 0.6, s), 150),
}
_JPEG = frozenset({"foto_celular", "foto_celular_horizontal"})


def degradar(imagen: Image.Image, nivel: str, semilla: int = 0) -> tuple[bytes, str]:
    """Bytes y extensión de la página degradada al nivel indicado."""
    salida = io.BytesIO()
    degradada = DEGRADACIONES[nivel](imagen, semilla)
    if nivel in _JPEG:
        degradada.save(salida, "JPEG", quality=72)
        return salida.getvalue(), "jpg"
    degradada.save(salida, "PNG")
    return salida.getvalue(), "png"


def generar(destino: Path) -> Path:
    """Escribe el corpus de escaneos degradados en `destino`: una solicitud por nivel y persona."""
    solicitudes = destino / CARPETA_SOLICITUDES
    anexos = solicitudes / "anexos"
    anexos.mkdir(parents=True, exist_ok=True)
    etiquetas: list[Etiqueta] = []
    for n_persona, (nombre, cedula, documento, siniestro, correo) in enumerate(PERSONAS):
        lineas = lineas_solicitud(nombre, cedula, siniestro)
        base = pagina(lineas)
        for n_nivel, nivel in enumerate(DEGRADACIONES):
            contenido, extension = degradar(base, nivel, semilla=100 * n_persona + n_nivel)
            anexo = f"esc_{nivel}_{n_persona + 1}.{extension}"
            (anexos / anexo).write_bytes(contenido)
            (anexos / f"{anexo}.ocr.txt").write_text("\n".join(lineas) + "\n", encoding="utf-8")
            (anexos / f"{anexo}.ocr.conf").write_text(f"{CONFIANZA_SIMULADA}\n", encoding="utf-8")
            archivo = f"esc_{nivel}_{n_persona + 1}.json"
            (solicitudes / archivo).write_text(json.dumps({
                "canal": "correo", "remitente": correo, "asunto": "Solicitud escaneada",
                "cuerpo": "Adjunto la solicitud firmada y escaneada.", "campos": {},
                "anexos": [f"anexos/{anexo}"], "id_externo": f"esc-{nivel}-{n_persona + 1}"},
                ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            etiquetas.append(Etiqueta(archivo, "medicina_laboral", "perdida_capacidad_laboral", None,
                                      {"documento_afectado": documento, "numero_siniestro": siniestro},
                                      ("escaneo", nivel)))
    guardar_etiquetas(destino, etiquetas)
    return destino
