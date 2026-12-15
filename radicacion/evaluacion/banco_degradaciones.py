"""Degradaciones de escaneo, fax y foto para el banco de OCR: combinables, con parámetros y semilla."""
from __future__ import annotations

import io
import math
from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import partial

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from radicacion.evaluacion.banco_paginas import PPP, fondo_seguridad


@dataclass(frozen=True)
class Lamina:
    """Página en curso de degradación: imagen RGB, resolución declarada (x, y) y formato de salida forzado."""
    imagen: Image.Image
    ppp: tuple[float, float] = (PPP, PPP)
    calidad_jpeg: int | None = None
    binaria: bool = False


Paso = Callable[[Lamina, np.random.Generator], Lamina]


def _arreglo(lamina: Lamina) -> np.ndarray:
    return np.asarray(lamina.imagen.convert("RGB"), dtype=np.float32)


def _con(lamina: Lamina, datos: np.ndarray, **cambios) -> Lamina:
    imagen = Image.fromarray(np.clip(datos, 0, 255).astype(np.uint8), "RGB" if datos.ndim == 3 else "L")
    return replace(lamina, imagen=imagen.convert("RGB"), **cambios)


def _escala(lamina: Lamina, fx: float, fy: float, filtro=Image.Resampling.BOX) -> Image.Image:
    tamano = (max(round(lamina.imagen.width * fx), 1), max(round(lamina.imagen.height * fy), 1))
    return lamina.imagen.resize(tamano, filtro)


def resolucion(lamina: Lamina, g: np.random.Generator, ppp: float) -> Lamina:
    """Escaneo a menor resolución: cada píxel promedia el área que cubre (como el sensor del escáner)."""
    return replace(lamina, imagen=_escala(lamina, ppp / lamina.ppp[0], ppp / lamina.ppp[1]), ppp=(ppp, ppp))


def ruido_gaussiano(lamina: Lamina, g: np.random.Generator, sigma: float) -> Lamina:
    datos = _arreglo(lamina)
    luminancia = g.normal(0.0, sigma, datos.shape[:2]).astype(np.float32)[..., None]
    color = g.normal(0.0, sigma * 0.25, datos.shape).astype(np.float32)
    return _con(lamina, datos + luminancia + color)


def sal_pimienta(lamina: Lamina, g: np.random.Generator, proporcion: float) -> Lamina:
    datos = _arreglo(lamina)
    azar = g.random(datos.shape[:2])
    datos[azar < proporcion / 2] = 0
    datos[(azar >= proporcion / 2) & (azar < proporcion)] = 255
    return _con(lamina, datos)


def desenfoque(lamina: Lamina, g: np.random.Generator, radio: float) -> Lamina:
    return replace(lamina, imagen=lamina.imagen.filter(ImageFilter.GaussianBlur(radio)))


def movimiento(lamina: Lamina, g: np.random.Generator, largo: int, angulo: float) -> Lamina:
    """Desenfoque de movimiento (mano o papel que se mueve durante la captura) en la dirección `angulo`."""
    datos = _arreglo(lamina)
    acumulado = np.zeros_like(datos)
    dx, dy = math.cos(math.radians(angulo)), math.sin(math.radians(angulo))
    for k in range(largo):
        t = k - (largo - 1) / 2
        acumulado += np.roll(datos, (round(t * dy), round(t * dx)), axis=(0, 1))
    return _con(lamina, acumulado / largo)


def jpeg(lamina: Lamina, g: np.random.Generator, calidad: int) -> Lamina:
    salida = io.BytesIO()
    lamina.imagen.save(salida, "JPEG", quality=calidad, subsampling=2)
    return replace(lamina, imagen=Image.open(io.BytesIO(salida.getvalue())).convert("RGB"), calidad_jpeg=calidad)


def fax(lamina: Lamina, g: np.random.Generator, fino: bool, rayas: int = 0, perdidas: float = 0.0) -> Lamina:
    """Fax: 204 × 196 ppp (fino) o 204 × 98 ppp (estándar), binario, con rayas horizontales y renglones perdidos."""
    vertical = 196 if fino else 98
    gris = _escala(replace(lamina, imagen=lamina.imagen.convert("L")), 204 / lamina.ppp[0], vertical / lamina.ppp[1])
    datos = np.where(np.asarray(gris, dtype=np.float32) < 150, 0.0, 255.0)
    alto, ancho = datos.shape
    for _ in range(rayas):
        fila = int(g.integers(0, alto))
        inicio = int(g.integers(0, ancho // 2))
        datos[fila:fila + int(g.integers(1, 3)), inicio:inicio + int(g.integers(ancho // 4, ancho))] = \
            0.0 if g.random() < 0.6 else 255.0
    if rayas:
        columna = int(g.integers(ancho // 5, ancho - ancho // 5))
        datos[:, columna:columna + 2] = 0.0
    if perdidas:
        filas = g.random(alto) < perdidas
        datos[filas] = np.where(g.random((int(filas.sum()), ancho)) < 0.5, 255.0, datos[filas])
    return _con(lamina, datos, ppp=(204, vertical), binaria=True)


def fotocopia(lamina: Lamina, g: np.random.Generator, nivel: int) -> Lamina:
    """Fotocopia gastada: tinta desvaída, fondo gris, puntos de tóner, banda del tambor y bordes oscuros."""
    desvanecido, fondo = {1: (0.85, 232), 2: (0.7, 212), 3: (0.55, 192), 4: (0.16, 168)}[nivel]
    gris = np.asarray(lamina.imagen.convert("L"), dtype=np.float32)
    gris = 255 - (255 - gris) * desvanecido
    gris = gris * fondo / 255
    alto, ancho = gris.shape
    yy, xx = np.ogrid[0:alto, 0:ancho]
    borde = np.minimum(np.minimum(xx, ancho - 1 - xx) / (0.06 * ancho), np.minimum(yy, alto - 1 - yy) / (0.05 * alto))
    gris *= 0.72 + 0.28 * np.clip(borde, 0, 1)
    banda = int(g.integers(ancho // 6, ancho - ancho // 6))
    gris[:, banda:banda + 18 * nivel] *= 0.9
    puntos = g.random(gris.shape) < 0.0006 * nivel
    gris[puntos] = 40
    imagen = Image.fromarray(np.clip(gris, 0, 255).astype(np.uint8), "L").filter(ImageFilter.GaussianBlur(0.7))
    if nivel == 4:
        imagen = imagen.filter(ImageFilter.MaxFilter(3))
    datos = np.asarray(imagen, dtype=np.float32) + g.normal(0, 3 + 2 * nivel, gris.shape)
    return _con(lamina, datos)


def luz_desigual(lamina: Lamina, g: np.random.Generator, intensidad: float) -> Lamina:
    """Luz que cae de un lado y la sombra difusa de una mano o del celular sobre la hoja."""
    datos = _arreglo(lamina)
    alto, ancho = datos.shape[:2]
    angulo = g.uniform(0, 2 * math.pi)
    yy, xx = np.mgrid[0:alto, 0:ancho].astype(np.float32)
    proyeccion = (xx / ancho - 0.5) * math.cos(angulo) + (yy / alto - 0.5) * math.sin(angulo)
    luz = 1 - intensidad * 0.6 * (proyeccion + 0.5)
    sombra = Image.new("L", (ancho // 8, alto // 8), 0)
    cx, cy = g.uniform(0.6, 1.0) * ancho / 8, g.uniform(0.2, 0.9) * alto / 8
    ImageDraw.Draw(sombra).ellipse((cx - ancho / 20, cy - alto / 14, cx + ancho / 10, cy + alto / 14), fill=255)
    sombra = sombra.filter(ImageFilter.GaussianBlur(ancho / 60)).resize((ancho, alto), Image.Resampling.BILINEAR)
    luz = luz * (1 - intensidad * 0.55 * np.asarray(sombra, dtype=np.float32) / 255)
    return _con(lamina, datos * luz[..., None])


def _desplazar(datos: np.ndarray, dx: np.ndarray, dy: np.ndarray) -> np.ndarray:
    alto, ancho = datos.shape[:2]
    yy, xx = np.mgrid[0:alto, 0:ancho]
    origen_y = np.clip(np.rint(yy + dy).astype(np.int32), 0, alto - 1)
    origen_x = np.clip(np.rint(xx + dx).astype(np.int32), 0, ancho - 1)
    return datos[origen_y, origen_x]


def _campo_suave(g: np.random.Generator, forma: tuple[int, int], malla: tuple[int, int]) -> np.ndarray:
    bajo = (g.random(malla) * 255).astype(np.uint8)
    return np.asarray(Image.fromarray(bajo).resize((forma[1], forma[0]), Image.Resampling.BICUBIC),
                      dtype=np.float32) / 255 - 0.5


def coeficientes_perspectiva(origen: list[tuple[float, float]], destino: list[tuple[float, float]]) -> list[float]:
    """Coeficientes de `Image.transform(PERSPECTIVE)` que llevan cada punto de `destino` a su par de `origen`."""
    filas, valores = [], []
    for (x, y), (u, v) in zip(destino, origen):
        filas += [[x, y, 1, 0, 0, 0, -u * x, -u * y], [0, 0, 0, x, y, 1, -v * x, -v * y]]
        valores += [u, v]
    return list(np.linalg.solve(np.array(filas, dtype=np.float64), np.array(valores, dtype=np.float64)))


_FOTO = {
    1: (0.93, 0.015, 12, 0.7, 0.15, 3, 90),
    2: (0.86, 0.045, 35, 1.2, 0.3, 6, 82),
    3: (0.76, 0.085, 60, 1.9, 0.45, 9, 74),
    4: (0.52, 0.12, 80, 3.4, 0.6, 15, 55),
}


def foto_celular(lamina: Lamina, g: np.random.Generator, nivel: int) -> Lamina:
    """Hoja fotografiada con celular (12 MP para una página carta): curvatura de la hoja."""
    ocupacion, desorden, curvatura, radio, sombra, sigma, calidad = _FOTO[nivel]
    datos = _arreglo(lamina)
    alto, ancho = datos.shape[:2]
    columnas = np.arange(ancho, dtype=np.float32)
    dy = (curvatura * np.sin(np.pi * columnas / ancho))[None, :] * np.ones((alto, 1), dtype=np.float32)
    hoja = Image.fromarray(np.clip(_desplazar(datos, np.zeros_like(dy), -dy), 0, 255).astype(np.uint8), "RGB")
    cuadro = (round(ancho * 3024 / 2550), round(alto * 4032 / 3300))
    escala = ocupacion * cuadro[1] / alto
    w, h = ancho * escala, alto * escala
    x0, y0 = (cuadro[0] - w) / 2, (cuadro[1] - h) / 2
    tirones = g.uniform(-desorden, desorden, 8) * cuadro[0]
    esquinas = [(x0 + tirones[0], y0 + tirones[1]), (x0 + w + tirones[2], y0 + tirones[3]),
                (x0 + w + tirones[4], y0 + h + tirones[5]), (x0 + tirones[6], y0 + h + tirones[7])]
    coef = coeficientes_perspectiva([(0, 0), (ancho, 0), (ancho, alto), (0, alto)], esquinas)
    proyectada = hoja.transform(cuadro, Image.Transform.PERSPECTIVE, coef, Image.Resampling.BILINEAR)
    mascara = Image.new("L", hoja.size, 255).transform(cuadro, Image.Transform.PERSPECTIVE, coef,
                                                        Image.Resampling.BILINEAR)
    tono = np.array([92, 70, 52], dtype=np.float32) + g.uniform(-20, 20, 3).astype(np.float32)
    vetas = _campo_suave(g, (cuadro[1], cuadro[0]), (40, 6))[..., None] * 60
    mesa = Image.fromarray(np.clip(tono + vetas, 0, 255).astype(np.uint8), "RGB")
    foto = Image.composite(proyectada, mesa, mascara)
    previa = replace(lamina, imagen=foto)
    previa = luz_desigual(previa, g, sombra)
    previa = desenfoque(previa, g, radio)
    previa = ruido_gaussiano(previa, g, sigma)
    return replace(jpeg(previa, g, calidad), ppp=(72, 72))


def rotar(lamina: Lamina, g: np.random.Generator, grados: int) -> Lamina:
    giros = {90: Image.Transpose.ROTATE_90, 180: Image.Transpose.ROTATE_180, 270: Image.Transpose.ROTATE_270}
    return replace(lamina, imagen=lamina.imagen.transpose(giros[grados]),
                   ppp=lamina.ppp if grados == 180 else lamina.ppp[::-1])


def inclinar(lamina: Lamina, g: np.random.Generator, grados: float) -> Lamina:
    return replace(lamina, imagen=lamina.imagen.rotate(grados, resample=Image.Resampling.BICUBIC, expand=True,
                                                       fillcolor=(255, 255, 255)))


def colorear(lamina: Lamina, g: np.random.Generator, tinta: tuple[int, int, int],
             papel: tuple[int, int, int]) -> Lamina:
    """Papel de color y tinta de color: el negro y los grises pasan al color de la tinta."""
    datos = _arreglo(lamina)
    maximo, minimo = datos.max(axis=2), datos.min(axis=2)
    gris = (maximo - minimo) < 30
    oscuridad = (1 - datos.mean(axis=2) / 255) * gris
    datos = datos * (np.array(papel, dtype=np.float32) / 255)
    datos = datos * (1 - oscuridad[..., None]) + np.array(tinta, dtype=np.float32) * oscuridad[..., None]
    return _con(lamina, datos)


def fondo_de_seguridad(lamina: Lamina, g: np.random.Generator, color: tuple[int, int, int]) -> Lamina:
    patron = fondo_seguridad(lamina.imagen.width, lamina.imagen.height, color, int(g.integers(0, 10**6)))
    return _con(lamina, _arreglo(lamina) * np.asarray(patron, dtype=np.float32) / 255)


def invertir(lamina: Lamina, g: np.random.Generator) -> Lamina:
    return _con(lamina, 255 - _arreglo(lamina))


def bordes_negros(lamina: Lamina, g: np.random.Generator, margen: float, grados: float) -> Lamina:
    """Tapa del escáner abierta: la hoja algo girada y corrida sobre fondo negro, con cuñas negras en los bordes."""
    ancho, alto = lamina.imagen.size
    girada = lamina.imagen.rotate(grados, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=(18, 18, 18))
    lienzo = Image.new("RGB", (round(ancho * (1 + margen)), round(alto * (1 + margen * 0.6))), (18, 18, 18))
    lienzo.paste(girada, (round(g.uniform(0.2, 0.8) * (lienzo.width - girada.width)),
                          round(g.uniform(0.2, 0.8) * (lienzo.height - girada.height))))
    recorte = lienzo.crop((round(lienzo.width * margen * 0.3), round(lienzo.height * margen * 0.2),
                           lienzo.width, lienzo.height))
    return ruido_gaussiano(replace(lamina, imagen=recorte), g, 4)


def arrugar(lamina: Lamina, g: np.random.Generator, nivel: int) -> Lamina:
    """Papel arrugado y alisado: sombreado de pliegues, dobleces marcados y desplazamiento leve del texto."""
    datos = _arreglo(lamina)
    alto, ancho = datos.shape[:2]
    relieve = _campo_suave(g, (alto, ancho), (10, 8)) + 0.5 * _campo_suave(g, (alto, ancho), (30, 24))
    pliegues = Image.new("L", (ancho, alto), 0)
    dibujo = ImageDraw.Draw(pliegues)
    for _ in range(2 * nivel):
        dibujo.line((float(g.uniform(0, ancho)), 0, float(g.uniform(0, ancho)), alto), fill=255, width=4)
        dibujo.line((0, float(g.uniform(0, alto)), ancho, float(g.uniform(0, alto))), fill=255, width=4)
    crestas = np.asarray(pliegues.filter(ImageFilter.GaussianBlur(5)), dtype=np.float32)
    cy, cx = np.gradient(crestas)
    gy, gx = np.gradient(relieve)

    def unidad(v: np.ndarray) -> np.ndarray:
        return v / max(float(np.abs(v).max()), 1e-6)

    sombreado = np.clip(1 + 0.15 * nivel * unidad(relieve) + 0.45 * unidad(cx + cy), 0.5, 1.08)
    desplazada = _desplazar(datos, unidad(gx) * 2.5 * nivel, unidad(gy) * 2.5 * nivel)
    return _con(lamina, desplazada * sombreado[..., None])


@dataclass(frozen=True)
class Escenario:
    nombre: str
    familia: str
    nivel: int
    formato: str
    pasos: tuple[Paso, ...] = ()
    ilegible: bool = False

    def aplicar(self, imagen: Image.Image, semilla: int) -> Lamina:
        generador = np.random.default_rng(semilla)
        lamina = Lamina(imagen.convert("RGB"))
        for paso in self.pasos:
            lamina = paso(lamina, generador)
        return lamina


def _e(nombre: str, nivel: int, formato: str, *pasos: Paso, ilegible: bool = False) -> Escenario:
    familia = nombre.rsplit("_", 1)[0] if nivel and nombre[-1].isdigit() else nombre
    return Escenario(nombre, familia, nivel, formato, pasos, ilegible)


_AZUL = (25, 45, 150)
_CATALOGO: list[Escenario] = [
    _e("limpio", 0, "png"),
    *(_e(f"resolucion_{p}", n, "pdf", partial(resolucion, ppp=p)) for n, p in enumerate((200, 150, 100, 75), 1)),
    _e("ruido_gaussiano_1", 1, "png", partial(ruido_gaussiano, sigma=12)),
    _e("ruido_gaussiano_2", 2, "png", partial(ruido_gaussiano, sigma=28)),
    _e("ruido_gaussiano_3", 3, "png", partial(ruido_gaussiano, sigma=50)),
    _e("ruido_gaussiano_4", 4, "png", partial(desenfoque, radio=2.2), partial(ruido_gaussiano, sigma=150),
       ilegible=True),
    *(_e(f"sal_pimienta_{n}", n, "png", partial(sal_pimienta, proporcion=p))
      for n, p in enumerate((0.01, 0.04, 0.1, 0.22), 1)),
    *(_e(f"desenfoque_{n}", n, "png", partial(desenfoque, radio=r), ilegible=n == 4)
      for n, r in enumerate((1.0, 1.8, 2.8, 8.0), 1)),
    *(_e(f"movimiento_{n}", n, "png", partial(movimiento, largo=largo, angulo=angulo), ilegible=n == 4)
      for n, (largo, angulo) in enumerate(((5, 8), (9, 15), (15, 25), (28, 35)), 1)),
    *(_e(f"jpeg_{n}", n, "jpg", partial(jpeg, calidad=q)) for n, q in enumerate((30, 15, 8), 1)),
    _e("jpeg_4", 4, "jpg", partial(resolucion, ppp=75), partial(jpeg, calidad=4), ilegible=True),
    _e("fax_1", 1, "tiff", partial(fax, fino=True)),
    _e("fax_2", 2, "tiff", partial(fax, fino=False)),
    _e("fax_3", 3, "tiff", partial(fax, fino=False, rayas=6, perdidas=0.01)),
    _e("fax_4", 4, "tiff", partial(inclinar, grados=1.2), partial(fotocopia, nivel=4),
       partial(fax, fino=False, rayas=20, perdidas=0.15), ilegible=True),
    *(_e(f"fotocopia_{n}", n, "pdf", partial(fotocopia, nivel=n), ilegible=n == 4) for n in (1, 2, 3, 4)),
    *(_e(f"luz_desigual_{n}", n, "jpg", partial(luz_desigual, intensidad=i))
      for n, i in enumerate((0.35, 0.6, 0.85), 1)),
    *(_e(f"foto_celular_{n}", n, "jpg", partial(foto_celular, nivel=n), ilegible=n == 4) for n in (1, 2, 3, 4)),
    *(_e(f"rotacion_{r}", n, "png", partial(rotar, grados=r)) for n, r in enumerate((90, 180, 270), 1)),
    *(_e(f"inclinacion_{n}", n, "png", partial(inclinar, grados=a)) for n, a in enumerate((0.8, -2.5, 6, -12), 1)),
    Escenario("color_tinta_azul", "color", 1, "jpg", (partial(colorear, tinta=_AZUL, papel=(255, 255, 255)),)),
    Escenario("color_papel_amarillo", "color", 2, "jpg",
              (partial(colorear, tinta=(30, 30, 30), papel=(250, 236, 150)),)),
    Escenario("color_fondo_seguridad", "color", 3, "jpg", (partial(fondo_de_seguridad, color=(40, 120, 90)),)),
    Escenario("color_bajo_contraste", "color", 4, "jpg",
              (partial(colorear, tinta=(120, 105, 150), papel=(190, 215, 200)),)),
    Escenario("invertido", "invertido", 1, "png", (invertir,)),
    _e("bordes_escaner_1", 1, "pdf", partial(bordes_negros, margen=0.06, grados=0.6)),
    _e("bordes_escaner_2", 2, "pdf", partial(bordes_negros, margen=0.16, grados=-2.2)),
    *(_e(f"arrugado_{n}", n, "jpg", partial(arrugar, nivel=n)) for n in (1, 2, 3)),
    Escenario("combinado_escaner_economico", "combinado", 1, "pdf",
              (partial(inclinar, grados=1.5), partial(bordes_negros, margen=0.05, grados=0.4),
               partial(resolucion, ppp=150), partial(jpeg, calidad=35))),
    Escenario("combinado_fax_de_fotocopia", "combinado", 2, "tiff",
              (partial(fotocopia, nivel=2), partial(fax, fino=False, rayas=6, perdidas=0.01))),
    Escenario("combinado_fotocopia_arrugada", "combinado", 3, "pdf",
              (partial(arrugar, nivel=2), partial(fotocopia, nivel=2))),
    Escenario("combinado_celular_con_sombra", "combinado", 4, "jpg",
              (partial(luz_desigual, intensidad=0.6), partial(foto_celular, nivel=2))),
]
ESCENARIOS: dict[str, Escenario] = {e.nombre: e for e in _CATALOGO}


_EXTENSIONES = {"png": "png", "jpg": "jpg", "tiff": "tif", "pdf": "pdf"}


def codificar(laminas: list[Lamina], formato: str) -> tuple[bytes, str]:
    """Bytes del archivo y su extensión. PNG y JPEG llevan una sola página; TIFF y PDF, todas."""
    salida = io.BytesIO()
    primera, resto = laminas[0], laminas[1:]
    ppp = tuple(round(v) for v in primera.ppp)
    if formato == "png":
        primera.imagen.save(salida, "PNG", dpi=ppp, compress_level=1)
    elif formato == "jpg":
        primera.imagen.save(salida, "JPEG", quality=primera.calidad_jpeg or 85, dpi=ppp)
    elif formato == "tiff":
        binaria = all(lamina.binaria for lamina in laminas)
        imagenes = [lamina.imagen.convert("1" if binaria else "RGB") for lamina in laminas]
        imagenes[0].save(salida, "TIFF", compression="group4" if binaria else "tiff_lzw", dpi=ppp, save_all=True,
                         append_images=imagenes[1:])
    elif formato == "pdf":
        primera.imagen.save(salida, "PDF", resolution=float(primera.ppp[0]), save_all=True, quality=80,
                            append_images=[lamina.imagen for lamina in resto])
    else:
        raise ValueError(f"formato desconocido: {formato}")
    return salida.getvalue(), _EXTENSIONES[formato]
