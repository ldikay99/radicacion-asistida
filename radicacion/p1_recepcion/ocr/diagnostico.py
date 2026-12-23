from __future__ import annotations

import io
from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageFilter, ImageOps

from radicacion.p1_recepcion.ocr.preprocesamiento import (
    abrir,
    bandas_de_texto,
    direccion_del_texto,
    girar,
    girar_como_motor,
    normalizar,
    quiza_de_cabeza,
    reducir,
    umbral_otsu,
)

LADO_DIAGNOSTICO = 1200
LADO_FONDO = 300
LADO_FONDO_FINO = 600
LADO_MUESTRA = 1024
ALTURA_X_OBJETIVO = 14.0
ALTURA_X_MINIMA = 9.0
ALTURA_X_MAXIMA = 48.0
FACTOR_X_DE_LINEA = 0.45
TINTA_EN_BLANCO = 0.00005
SALTO_EN_BLANCO = 10.0
CORTE_TINTA = 153
RUIDO_FUERTE = 15.0
INCLINACION_MINIMA = 1.5
RADIO_ENTORNO = 15
BORDE_DE_HOJA = 0.04
IMPULSIVO = 0.04
FONDO_IRREGULAR = 0.12
CONTRASTE_BAJO = 0.45
PAPEL_RELATIVO = 0.85
MIN_REGLAS = 3
TINTA_FUERA_DE_HOJA = 0.3
SALTO_MINIMO_HOJA = 40
RELLENO_HOJA, RELLENO_RODEADA, MESA_VISIBLE = 0.85, 0.7, 0.05
SALTO_FONDO_CLARO = 100
RUIDO_LEVE = 8.0
FONDO_IRREGULAR_LEVE = 0.05
CONTRASTE_MEDIO = 0.75
ALTURA_X_AMPLIAR = 12.0
MIN_RENGLONES_ESCALA = 5
ESCALA_MINIMA, ESCALA_MAXIMA = 0.5, 3.0
MAX_PIXELES_FILTRADA = 12_500_000
MAX_PIXELES_AMPLIADA = 10_000_000
MAX_PIXELES_AMPLIAR = 9_000_000
IMPULSIVO_LEVE = 0.01
COLOR_LEVE = 0.005
AMPLIACION = 1.5
FILTROS = ("invertir", "hoja", "acostada", "enderezar", "iluminacion", "sin_color", "mediana", "sin_ruido",
           "sin_reglas", "escala", "ampliar")

Esquinas = tuple[tuple[float, float], tuple[float, float], tuple[float, float], tuple[float, float]]


@dataclass(frozen=True)
class Diagnostico:
    ancho: int
    alto: int
    tinta: float
    en_blanco: bool
    invertida: bool
    altura_x: float | None
    ruido: float
    impulsivo: float
    contraste: float
    fondo_irregular: float
    color: float
    reglas: int
    hoja: Esquinas | None
    renglones: int = 0
    inclinacion: float = 0.0
    tarjetas: int = 0
    acostada: bool = False
    quiza_de_cabeza: bool = False

    def filtros(self) -> tuple[str, ...]:
        pedidos = set()
        if self.invertida:
            pedidos.add("invertir")
        if self.hoja is not None:
            pedidos.update(("hoja", "iluminacion"))
        if self.acostada:
            pedidos.add("acostada")
        if abs(self.inclinacion) >= INCLINACION_MINIMA:
            pedidos.add("enderezar")
        if self.fondo_irregular >= FONDO_IRREGULAR or self.contraste < CONTRASTE_BAJO:
            pedidos.add("iluminacion")
        if self.ruido >= RUIDO_FUERTE:
            pedidos.add("sin_ruido")
        elif self.impulsivo >= IMPULSIVO:
            pedidos.add("mediana")
        if self.escala() != 1.0:
            pedidos.add("escala")
        return tuple(f for f in FILTROS if f in pedidos)

    def escala(self) -> float:
        """Factor para llevar la letra a `ALTURA_X_OBJETIVO`, solo con una altura medida en varios renglones."""
        if self.altura_x is None or self.renglones < MIN_RENGLONES_ESCALA or \
                ALTURA_X_MINIMA <= self.altura_x <= ALTURA_X_MAXIMA:
            return 1.0
        return min(max(ALTURA_X_OBJETIVO / self.altura_x, ESCALA_MINIMA), ESCALA_MAXIMA)


def variantes(d: Diagnostico | None, aplicados: tuple[str, ...]) -> list[str]:
    if d is None:
        return []
    candidatos = []
    if d.ruido >= RUIDO_LEVE:
        candidatos.append("sin_ruido")
    elif d.impulsivo >= IMPULSIVO_LEVE or d.ruido >= RUIDO_LEVE / 2:
        candidatos.append("mediana")
    if d.fondo_irregular >= FONDO_IRREGULAR_LEVE or d.contraste < CONTRASTE_MEDIO:
        candidatos.append("iluminacion")
    if d.color >= COLOR_LEVE:
        candidatos.append("sin_color")
    if d.reglas >= MIN_REGLAS:
        candidatos.append("sin_reglas")
    if (d.altura_x is None or d.altura_x < ALTURA_X_AMPLIAR) and d.ancho * d.alto <= MAX_PIXELES_AMPLIAR:
        candidatos.append("ampliar")
    return [f for f in candidatos if f not in aplicados and not (f == "mediana" and "sin_ruido" in aplicados)]


@dataclass(frozen=True)
class Preparada:
    """Imagen lista para el OCR (None: usar la original) con su diagnóstico."""
    imagen: bytes | None
    diagnostico: Diagnostico
    filtros: tuple[str, ...]
    renglones: int = 0


def diagnosticar(imagen: Image.Image) -> Diagnostico:
    gris = imagen if imagen.mode == "L" else imagen.convert("L")
    reducida = _reducir(gris, LADO_DIAGNOSTICO)
    datos = np.asarray(reducida, dtype=np.float32)
    fondo = _fondo(reducida)
    normal = np.clip(datos / np.maximum(fondo, 1.0), 0.0, 1.0)
    oscuros = datos < umbral_otsu(np.asarray(reducida))
    hoja = _hoja(reducida, normal < 0.6)
    invertida = bool(oscuros.mean() > 0.6 and hoja is None and _trazos_claros(reducida))
    if invertida:
        datos = 255.0 - datos
        fondo = _fondo(Image.fromarray(datos.astype(np.uint8), "L"))
        normal = np.clip(datos / np.maximum(fondo, 1.0), 0.0, 1.0)
    tinta, salto = _tinta(normal)
    muestra = _muestra(gris)
    ruido = float(np.abs(muestra.astype(np.int16) - np.asarray(mediana3(Image.fromarray(muestra)), dtype=np.int16)
                         ).mean()) if muestra.size else 0.0
    p25, p90, p95 = (float(v) for v in np.percentile(fondo[::2, ::2], (25, 90, 95)))
    contraste = (p90 - float(np.percentile(datos[tinta], 10))) / 255.0 if tinta.any() else 0.0
    irregular = (p95 - p25) / max(p95, 1.0)
    factor = gris.height / reducida.height
    texto = tinta if hoja is None else _tinta_de_la_hoja(reducida, hoja)
    acostada, inclinacion = direccion_del_texto(texto)
    if acostada:
        texto = np.rot90(texto)
    recta = texto if abs(inclinacion) < INCLINACION_MINIMA else np.asarray(
        Image.fromarray(texto).rotate(inclinacion, expand=True))
    renglones = np.rot90(tinta) if acostada else tinta
    return Diagnostico(
        ancho=imagen.width, alto=imagen.height, tinta=float(tinta.mean()),
        en_blanco=bool(salto < SALTO_EN_BLANCO or tinta.mean() < TINTA_EN_BLANCO),
        invertida=invertida, altura_x=_altura_x(renglones, factor), ruido=ruido, impulsivo=_impulsivo(muestra),
        contraste=max(contraste, 0.0), fondo_irregular=irregular,
        color=_color(imagen, reducida.size, tinta), reglas=_reglas(tinta), hoja=hoja,
        renglones=len(bandas_de_texto(renglones)),
        inclinacion=inclinacion, tarjetas=len(cajas_de_tarjeta(gris)), acostada=acostada,
        quiza_de_cabeza=quiza_de_cabeza(recta, acostada),
    )


def _tinta_de_la_hoja(reducida: Image.Image, hoja: Esquinas) -> np.ndarray:
    recta = enderezar_hoja(reducida, hoja)
    borde = int(BORDE_DE_HOJA * min(recta.size))
    recta = recta.crop((borde, borde, recta.width - borde, recta.height - borde))
    datos = np.asarray(recta, dtype=np.float32)
    return _tinta(np.clip(datos / np.maximum(_fondo(recta), 1.0), 0.0, 1.0))[0]


def _trazos_claros(reducida: Image.Image) -> bool:
    """El texto es más claro que lo que lo rodea; una hoja en sombra es oscura, pero sus trazos lo son más."""
    entorno = np.asarray(reducida.filter(ImageFilter.BoxBlur(RADIO_ENTORNO)), dtype=np.float32)
    return bool(((np.asarray(reducida, dtype=np.float32) - entorno) ** 3).mean() > 0)


def _tinta(normal: np.ndarray) -> tuple[np.ndarray, float]:
    normal8 = np.clip(normal * 255.0, 0, 255).astype(np.uint8)
    corte = umbral_otsu(normal8)
    bajo, alto = normal8[normal8 <= corte], normal8[normal8 > corte]
    salto = float(alto.mean()) - float(bajo.mean()) if bajo.size and alto.size else 0.0
    if salto < SALTO_EN_BLANCO:
        return np.zeros(normal8.shape, dtype=bool), salto
    return normal8 < max(CORTE_TINTA, corte), salto


def _reducir(gris: Image.Image, lado: int) -> Image.Image:
    factor = -(-max(gris.size) // lado)
    return gris.reduce(factor) if factor > 1 else gris


def _fondo(reducida: Image.Image) -> np.ndarray:
    pequena = _reducir(reducida, LADO_FONDO_FINO)
    fondo = Image.fromarray(_maximo_local(np.asarray(pequena), 3), "L").filter(ImageFilter.GaussianBlur(1))
    return np.asarray(fondo.resize(reducida.size, Image.Resampling.BILINEAR), dtype=np.float32)


def _maximo_local(datos: np.ndarray, radio: int) -> np.ndarray:
    for _ in range(2):
        relleno = np.pad(datos, ((0, 0), (radio, radio)), mode="edge")
        n = datos.shape[1]
        salida = relleno[:, :n]
        for d in range(1, 2 * radio + 1):
            salida = np.maximum(salida, relleno[:, d:d + n])
        datos = salida.T
    return np.ascontiguousarray(datos)


def _muestra(gris: Image.Image) -> np.ndarray:
    x0, y0 = max((gris.width - LADO_MUESTRA) // 2, 0), max((gris.height - LADO_MUESTRA) // 2, 0)
    return np.asarray(gris.crop((x0, y0, min(x0 + LADO_MUESTRA, gris.width), min(y0 + LADO_MUESTRA, gris.height))))


def _impulsivo(muestra: np.ndarray) -> float:
    if muestra.size < 9:
        return 0.0
    tinta = (muestra < umbral_otsu(muestra)).astype(np.uint8)
    total = int(tinta.sum())
    if not total:
        return 0.0
    relleno = np.pad(tinta, 1)
    vecinos = sum(relleno[1 + dy:relleno.shape[0] - 1 + dy, 1 + dx:relleno.shape[1] - 1 + dx]
                  for dy in (-1, 0, 1) for dx in (-1, 0, 1) if dy or dx)
    return float(((tinta == 1) & (vecinos == 0)).sum() / total)


def _altura_x(tinta: np.ndarray, factor: float) -> float | None:
    bandas = [len(b) for b in bandas_de_texto(tinta)]
    if len(bandas) < 2:
        return None
    return float(np.median(bandas)) * factor * FACTOR_X_DE_LINEA


def _color(imagen: Image.Image, tamano: tuple[int, int], tinta: np.ndarray) -> float:
    if imagen.mode not in ("RGB", "RGBA", "P", "CMYK") or not tinta.any():
        return 0.0
    rgb = np.asarray(imagen.convert("RGB").resize(tamano, Image.Resampling.BOX), dtype=np.int16)
    maximo, minimo = rgb.max(axis=2), rgb.min(axis=2)
    saturada = ((maximo - minimo) > 60) & (maximo > 80)
    return float((saturada & tinta).sum() / max(int(tinta.sum()), 1))


def _reglas(tinta: np.ndarray) -> int:
    total = 0
    for matriz in (tinta, tinta.T):
        largo = max(matriz.shape[1] // 6, 8)
        filas = _corridas(matriz, largo).any(axis=1)
        total += int(np.count_nonzero(np.diff(filas.astype(np.int8)) == 1) + (1 if filas[:1].any() else 0))
    return total


def _corridas(matriz: np.ndarray, largo: int) -> np.ndarray:
    if matriz.shape[1] < largo:
        return np.zeros((matriz.shape[0], 0), dtype=bool)
    acumulada = np.cumsum(np.pad(matriz.astype(np.int32), ((0, 0), (1, 0))), axis=1)
    return (acumulada[:, largo:] - acumulada[:, :-largo]) == largo


def _hoja(reducida: Image.Image, tinta: np.ndarray) -> Esquinas | None:
    pequena = _reducir(reducida, LADO_FONDO)
    datos = np.asarray(pequena)
    if datos.size < 400:
        return None
    clara = datos > umbral_otsu(datos)
    limpia = Image.fromarray((clara * 255).astype(np.uint8), "L").filter(ImageFilter.MaxFilter(5)) \
        .filter(ImageFilter.MinFilter(5)).filter(ImageFilter.MinFilter(3)).filter(ImageFilter.MaxFilter(3))
    mascara = np.asarray(limpia) > 127
    alto, ancho = mascara.shape
    marco = max(int(min(alto, ancho) * 0.03), 1)
    lados = (mascara[:marco], mascara[-marco:], mascara[:, :marco], mascara[:, -marco:])
    if sum(1 for lado in lados if lado.mean() < 0.4) < 3 or not mascara.any() or mascara.all():
        return None
    salto = float(datos[mascara].mean()) - float(datos[~mascara].mean())
    if salto < SALTO_MINIMO_HOJA:
        return None
    letras = np.asarray(Image.fromarray(tinta.astype(np.uint8) * 255, "L").resize((ancho, alto), Image.Resampling.BOX),
                        dtype=np.float32) / 255.0
    lejos = np.asarray(Image.fromarray((~mascara).astype(np.uint8) * 255, "L").filter(
        ImageFilter.MinFilter(2 * marco + 1))) > 127
    if salto < SALTO_FONDO_CLARO and lejos.any() and \
            float(letras[lejos].mean()) > TINTA_FUERA_DE_HOJA * max(float(letras[mascara].mean()), 1e-6):
        return None
    ys, xs = np.nonzero(mascara)
    if not len(xs):
        return None
    suma, resta = xs + ys, xs - ys
    esquinas = [(xs[np.argmin(suma)], ys[np.argmin(suma)]), (xs[np.argmax(resta)], ys[np.argmax(resta)]),
                (xs[np.argmax(suma)], ys[np.argmax(suma)]), (xs[np.argmin(resta)], ys[np.argmin(resta)])]
    area = _area(esquinas)
    rodeada = all(lado.mean() < MESA_VISIBLE for lado in lados)
    if not 0.12 * ancho * alto <= area <= 0.97 * ancho * alto or \
            mascara.sum() < (RELLENO_RODEADA if rodeada else RELLENO_HOJA) * area:
        return None
    return tuple((float(x) / ancho, float(y) / alto) for x, y in esquinas)  # type: ignore[return-value]


def _area(puntos) -> float:
    xs, ys = [p[0] for p in puntos], [p[1] for p in puntos]
    return 0.5 * abs(sum(xs[i] * ys[(i + 1) % 4] - xs[(i + 1) % 4] * ys[i] for i in range(4)))


def aplicar(imagen: Image.Image, filtros: tuple[str, ...], d: Diagnostico) -> Image.Image:
    if "sin_color" in filtros and imagen.mode != "L":
        gris = Image.fromarray(np.asarray(imagen.convert("RGB")).max(axis=2), "L")
    else:
        gris = imagen.convert("L")
    if "invertir" in filtros:
        gris = ImageOps.invert(gris)
    if "hoja" in filtros and d.hoja is not None:
        gris = enderezar_hoja(gris, d.hoja)
    if "acostada" in filtros:
        gris = girar(gris, 90)
    if "enderezar" in filtros and d.inclinacion:
        fondo = int(np.percentile(np.asarray(gris)[::4, ::4], 90))
        gris = gris.rotate(d.inclinacion, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=fondo)
    if "iluminacion" in filtros:
        gris = normalizar_iluminacion(gris)
    if "sin_ruido" in filtros:
        gris = gris.filter(ImageFilter.MedianFilter(5)).filter(ImageFilter.MedianFilter(3))
    elif "mediana" in filtros:
        gris = mediana3(gris)
    if "sin_reglas" in filtros:
        gris = sin_reglas(gris)
    factor = (d.escala() if "escala" in filtros else 1.0) * (AMPLIACION if "ampliar" in filtros else 1.0)
    return escalar(gris, factor)


def enderezar_hoja(gris: Image.Image, esquinas: Esquinas) -> Image.Image:
    puntos = [(x * gris.width, y * gris.height) for x, y in esquinas]
    ancho = int(max(_distancia(puntos[0], puntos[1]), _distancia(puntos[3], puntos[2])))
    alto = int(max(_distancia(puntos[0], puntos[3]), _distancia(puntos[1], puntos[2])))
    if ancho < 16 or alto < 16:
        return gris
    destino = [(0, 0), (ancho, 0), (ancho, alto), (0, alto)]
    return gris.transform((ancho, alto), Image.Transform.PERSPECTIVE, _perspectiva(puntos, destino),
                          Image.Resampling.BICUBIC, fillcolor=255)


def _distancia(a, b) -> float:
    return float(np.hypot(a[0] - b[0], a[1] - b[1]))


def _perspectiva(origen, destino) -> list[float]:
    """Coeficientes de `Image.transform(PERSPECTIVE)`: cada punto de `destino` va a su par de `origen`."""
    filas, valores = [], []
    for (x, y), (u, v) in zip(destino, origen):
        filas += [[x, y, 1, 0, 0, 0, -u * x, -u * y], [0, 0, 0, x, y, 1, -v * x, -v * y]]
        valores += [u, v]
    return list(np.linalg.solve(np.array(filas, dtype=np.float64), np.array(valores, dtype=np.float64)))


def normalizar_iluminacion(gris: Image.Image) -> Image.Image:
    fondo = _fondo(gris)
    datos = np.asarray(gris, dtype=np.float32)
    normal = np.clip(datos * (255.0 / np.maximum(fondo, 1.0)), 0, 255)
    normal[normal >= PAPEL_RELATIVO * 255] = 255
    return ImageOps.autocontrast(Image.fromarray(normal.astype(np.uint8), "L"), cutoff=(0.5, 0))


def mediana3(gris: Image.Image) -> Image.Image:
    """Mediana 3×3 con una red de comparaciones en numpy (más rápida que `MedianFilter(3)` de Pillow)."""
    datos = np.pad(np.asarray(gris), 1, mode="edge")
    alto, ancho = gris.height, gris.width
    v = [datos[dy:dy + alto, dx:dx + ancho] for dy in range(3) for dx in range(3)]

    def orden(i: int, j: int) -> None:
        v[i], v[j] = np.minimum(v[i], v[j]), np.maximum(v[i], v[j])

    for i, j in ((1, 2), (4, 5), (7, 8), (0, 1), (3, 4), (6, 7), (1, 2), (4, 5), (7, 8), (0, 3), (5, 8), (4, 7),
                 (3, 6), (1, 4), (2, 5), (4, 7), (4, 2), (6, 4), (4, 2)):
        orden(i, j)
    return Image.fromarray(np.ascontiguousarray(v[4]), "L")


def sin_reglas(gris: Image.Image) -> Image.Image:
    """Pinta de blanco las líneas de tinta más largas que 1/25 del ancho (horizontales) o del alto (verticales)."""
    datos = np.asarray(gris)
    tinta = datos < umbral_otsu(datos)
    largo_h, largo_v = max(gris.width // 25, 30), max(gris.height // 25, 30)
    horizontales = _extender(_corridas(tinta, largo_h), largo_h, gris.width)
    verticales = _extender(_corridas(tinta.T, largo_v), largo_v, gris.height)
    reglas = _ensanchar(horizontales, 1) | _ensanchar(verticales, 1).T
    if not reglas.any():
        return gris
    limpia = datos.copy()
    limpia[reglas & (datos < 200)] = 255
    return Image.fromarray(limpia, "L")


def _extender(inicios: np.ndarray, largo: int, n: int) -> np.ndarray:
    if not inicios.shape[1]:
        return np.zeros((inicios.shape[0], n), dtype=bool)
    acumulada = np.cumsum(np.pad(inicios.astype(np.int32), ((0, 0), (largo, 0))), axis=1)
    columnas = np.arange(n)
    return (acumulada[:, np.minimum(columnas + largo, acumulada.shape[1] - 1)] - acumulada[:, columnas]) > 0


def _ensanchar(mascara: np.ndarray, radio: int) -> np.ndarray:
    salida = mascara.copy()
    for d in range(1, radio + 1):
        salida[d:] |= mascara[:-d]
        salida[:-d] |= mascara[d:]
    return salida


def escalar(gris: Image.Image, factor: float) -> Image.Image:
    if abs(factor - 1.0) < 0.05:
        return gris
    if factor > 1:
        factor = max(min(factor, (MAX_PIXELES_AMPLIADA / max(gris.width * gris.height, 1)) ** 0.5), 1.0)
    tamano = (max(int(gris.width * factor), 1), max(int(gris.height * factor), 1))
    return gris.resize(tamano, Image.Resampling.LANCZOS if factor > 1 else Image.Resampling.BOX)


ALTO_CAMPO = 36
MARGEN_MOSAICO = 24


@dataclass(frozen=True)
class Mosaico:
    """Recortes apilados en una imagen; `franjas` da el tramo vertical (normalizado) de cada uno."""
    imagen: bytes
    franjas: tuple[tuple[float, float], ...]


def mosaicos(contenido: bytes, cajas: tuple[tuple[float, float, float, float], ...],
             variantes: tuple[str, ...], giro: int = 0) -> tuple[Mosaico, ...]:
    gris = girar_como_motor(normalizar(abrir(contenido)).convert("L"), giro)
    recortes = []
    for x0, y0, x1, y1 in cajas:
        alto = max((y1 - y0) * gris.height, 1.0)
        caja = (max(int(x0 * gris.width - 0.2 * alto), 0), max(int(y0 * gris.height - 0.3 * alto), 0),
                min(int(x1 * gris.width + 0.2 * alto) + 1, gris.width),
                min(int(y1 * gris.height + 0.3 * alto) + 1, gris.height))
        recorte = gris.crop(caja) if caja[2] > caja[0] and caja[3] > caja[1] else Image.new("L", (8, 8), 255)
        factor = min(max(ALTO_CAMPO / alto, 0.5), 4.0)
        recortes.append(recorte.resize((max(int(recorte.width * factor), 1), max(int(recorte.height * factor), 1)),
                                       Image.Resampling.LANCZOS))
    return tuple(_apilar([_variante_campo(r, variante) for r in recortes]) for variante in variantes)


def _apilar(piezas: list[Image.Image]) -> Mosaico:
    ancho = max((p.width for p in piezas), default=1) + 2 * MARGEN_MOSAICO
    alto_total = sum(p.height for p in piezas) + MARGEN_MOSAICO * (len(piezas) + 1)
    lienzo = Image.new("L", (ancho, alto_total), 255)
    franjas, y = [], MARGEN_MOSAICO
    for pieza in piezas:
        lienzo.paste(pieza, (MARGEN_MOSAICO, y))
        franjas.append((y / alto_total, (y + pieza.height) / alto_total))
        y += pieza.height + MARGEN_MOSAICO
    return Mosaico(_png(lienzo), tuple(franjas))


def _variante_campo(recorte: Image.Image, variante: str) -> Image.Image:
    if variante == "otsu":
        datos = np.asarray(recorte)
        return Image.fromarray(np.where(datos > umbral_otsu(datos), 255, 0).astype(np.uint8), "L")
    if variante == "mediana":
        recorte = mediana3(recorte)
    return ImageOps.autocontrast(recorte, cutoff=1)


def preparar(contenido: bytes, filtros: tuple[str, ...] | None = None) -> Preparada:
    """Diagnostica la imagen y aplica los filtros (los del diagnóstico si `filtros` es None)."""
    imagen = reducir(normalizar(abrir(contenido)), MAX_PIXELES_FILTRADA)
    d = diagnosticar(imagen)
    elegidos = d.filtros() if filtros is None else tuple(f for f in FILTROS if f in filtros)
    if not elegidos or d.en_blanco:
        return Preparada(None, d, (), d.renglones)
    filtrada = aplicar(imagen, elegidos, d)
    return Preparada(_png(filtrada), d, elegidos, max(d.renglones, contar_renglones(filtrada)))


def contar_renglones(gris: Image.Image) -> int:
    reducida = _reducir(gris, LADO_DIAGNOSTICO)
    datos = np.asarray(reducida, dtype=np.float32)
    return len(bandas_de_texto(_tinta(datos / np.maximum(_fondo(reducida), 1.0))[0]))


def _png(imagen: Image.Image) -> bytes:
    salida = io.BytesIO()
    imagen.save(salida, "PNG", compress_level=1)
    return salida.getvalue()


LADO_TARJETAS = 800
ANCHO_TARJETA = 1600
ASPECTO_TARJETA, ASPECTO_FOTO_DE_TARJETA = (1.35, 1.95), (1.5, 1.7)
AREA_TARJETA = 0.03
# Una tarjeta fotocopiada es un bloque casi lleno y pequeño; un párrafo de texto deja más de la mitad en blanco.
RELLENO_TARJETA, AREA_MAXIMA_FOTOCOPIA, AREA_MAXIMA_FOTO = 0.48, 0.3, 0.98
MAX_TARJETAS = 4
SALTO_TARJETA = 25
TINTA_TARJETA = 0.03
RADIOS_UMBRAL_LOCAL, MARGEN_UMBRAL_LOCAL = (15, 31), 10


@dataclass(frozen=True)
class Tarjeta:
    """Documento de identidad recortado de la página en variantes para votar su número: ampliada, con el contraste
    igualado y binarizada contra el fondo cercano (hologramas y fondos de seguridad no dejan un umbral único)."""
    variantes: tuple[bytes, ...]
    caja: tuple[float, float, float, float] | None = None


def tarjetas(contenido: bytes, giro: int = 0) -> tuple[Tarjeta, ...]:
    gris = girar_como_motor(normalizar(abrir(contenido)).convert("L"), giro)
    resultado = []
    for caja in cajas_de_tarjeta(gris)[:MAX_TARJETAS]:
        recorte = gris.crop(caja)
        ampliada = escalar(recorte, ANCHO_TARJETA / max(recorte.width, 1))
        locales = [umbral_local(ampliada, radio) for radio in RADIOS_UMBRAL_LOCAL]
        x0, y0, x1, y1 = caja
        resultado.append(Tarjeta(tuple(_png(v) for v in (ampliada, ImageOps.equalize(ampliada), *locales)),
                                 (x0 / gris.width, y0 / gris.height, x1 / gris.width, y1 / gris.height)))
    return tuple(resultado)


def umbral_local(gris: Image.Image, radio: int, margen: int = MARGEN_UMBRAL_LOCAL) -> Image.Image:
    datos = np.asarray(gris, dtype=np.float32)
    fondo = np.asarray(gris.filter(ImageFilter.BoxBlur(radio)), dtype=np.float32)
    return Image.fromarray(np.where(datos < fondo - margen, 0, 255).astype(np.uint8), "L")


def cajas_de_tarjeta(gris: Image.Image) -> list[tuple[int, int, int, int]]:
    """Bloques con forma de tarjeta (85,6 × 54 mm): oscuros sobre el papel de una fotocopia o claros sobre la mesa
    de una foto; una foto que es toda la tarjeta cuenta entera."""
    factor = max(max(gris.size) / LADO_TARJETAS, 1.0)
    pequena = gris.resize((max(int(gris.width / factor), 1), max(int(gris.height / factor), 1)), Image.Resampling.BOX)
    datos = np.asarray(pequena.filter(ImageFilter.GaussianBlur(2)), dtype=np.float32)
    for mascara, area_maxima in ((datos < float(np.percentile(datos, 90)) - SALTO_TARJETA, AREA_MAXIMA_FOTOCOPIA),
                                 (datos > float(np.percentile(datos, 10)) + SALTO_TARJETA, AREA_MAXIMA_FOTO)):
        cajas = [(int(x0 * factor), int(y0 * factor), min(int(x1 * factor), gris.width),
                  min(int(y1 * factor), gris.height)) for x0, y0, x1, y1 in _bloques(mascara, area_maxima)]
        if cajas:
            return cajas
    if ASPECTO_FOTO_DE_TARJETA[0] <= gris.width / max(gris.height, 1) <= ASPECTO_FOTO_DE_TARJETA[1]:
        return [(0, 0, gris.width, gris.height)]
    return []


def _bloques(mascara: np.ndarray, area_maxima: float) -> list[tuple[int, int, int, int]]:
    cajas = []
    for y0, y1 in _tramos(mascara.mean(axis=1) > TINTA_TARJETA, int(0.02 * mascara.shape[0]) + 1):
        for x0, x1 in _tramos(mascara[y0:y1].mean(axis=0) > TINTA_TARJETA, int(0.03 * mascara.shape[1]) + 1):
            ancho, alto = x1 - x0, y1 - y0
            if ASPECTO_TARJETA[0] <= ancho / max(alto, 1) <= ASPECTO_TARJETA[1] and \
                    AREA_TARJETA <= ancho * alto / mascara.size <= area_maxima and \
                    mascara[y0:y1, x0:x1].mean() >= RELLENO_TARJETA:
                cajas.append((x0, y0, x1, y1))
    return cajas


def _tramos(marcas: np.ndarray, hueco: int) -> list[tuple[int, int]]:
    """Tramos de posiciones marcadas; un hueco menor que `hueco` no los separa."""
    indices = np.flatnonzero(marcas)
    if not len(indices):
        return []
    cortes = np.flatnonzero(np.diff(indices) > hueco)
    inicios = np.concatenate(([indices[0]], indices[cortes + 1]))
    finales = np.concatenate((indices[cortes], [indices[-1]])) + 1
    return list(zip(inicios.tolist(), finales.tolist()))
