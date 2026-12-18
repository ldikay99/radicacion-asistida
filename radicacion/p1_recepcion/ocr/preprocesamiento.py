"""Normalización de imágenes para OCR: formato, orientación, inclinación, topes de píxeles y bytes, y recortes."""
from __future__ import annotations

import io

import numpy as np
from PIL import Image, ImageOps, ImageStat, JpegImagePlugin

MAX_PIXELES_OCR = 40_000_000
ANCHO_MINIMO_OCR = 1600
MAX_PIXELES_DECODIFICAR = 1_000_000_000
FORMATOS_DIRECTOS = {"PNG": "image/png", "JPEG": "image/jpeg"}
MAX_BYTES_IMAGEN_OCR = 20 * 1024 * 1024
INCLINACION_MINIMA = 1.5
CALIDAD_JPEG_REDUCIDA = 75
MIN_ASPECTO, MAX_ASPECTO = 1.2, 4.0

Image.MAX_IMAGE_PIXELS = MAX_PIXELES_DECODIFICAR


def abrir(contenido: bytes) -> Image.Image:
    """Abre sin decodificar; `DecompressionBombError` si declara más píxeles que el tope de bomba."""
    imagen = Image.open(io.BytesIO(contenido))
    ancho, alto = imagen.size
    if ancho * alto > MAX_PIXELES_DECODIFICAR:
        raise Image.DecompressionBombError(f"{ancho}x{alto}")
    if ancho * alto > MAX_PIXELES_OCR and imagen.format == "JPEG":
        escala = (MAX_PIXELES_OCR / (ancho * alto)) ** 0.5
        imagen.draft(imagen.mode, (max(1, int(ancho * escala)), max(1, int(alto * escala))))
    return imagen


def a_png(imagen: Image.Image) -> bytes:
    """PNG desde los píxeles, sin metadatos ni perfil ICC."""
    salida = io.BytesIO()
    imagen.save(salida, "PNG", optimize=False, compress_level=3, icc_profile=None)
    return salida.getvalue()


def reducir(imagen: Image.Image, max_pixeles: int = MAX_PIXELES_OCR) -> Image.Image:
    ancho, alto = imagen.size
    if ancho * alto <= max_pixeles:
        return imagen
    escala = (max_pixeles / (ancho * alto)) ** 0.5
    return imagen.resize((max(1, int(ancho * escala)), max(1, int(alto * escala))), Image.Resampling.LANCZOS)


def _rotacion_exif(imagen: Image.Image) -> int:
    try:
        return int(imagen.getexif().get(0x0112, 1))
    except Exception:  # noqa: BLE001 - EXIF dañado: se ignora la orientación
        return 1


def lista_para_ocr(imagen: Image.Image) -> bool:
    """El original se puede enviar tal cual."""
    ancho, alto = imagen.size
    return (imagen.format in FORMATOS_DIRECTOS and _rotacion_exif(imagen) == 1 and _aspecto(imagen) == 1.0
            and imagen.mode in ("L", "RGB", "1", "P") and "transparency" not in imagen.info
            and ANCHO_MINIMO_OCR <= ancho and ancho * alto <= MAX_PIXELES_OCR)


def _aspecto(imagen: Image.Image) -> float:
    """Resolución horizontal / vertical declarada (fax estándar 204×98 ppp: 2,08); 1 si no hay o no es plausible."""
    try:
        horizontal, vertical = (float(v) for v in imagen.info.get("dpi", (0, 0)))
    except (TypeError, ValueError):
        return 1.0
    if horizontal <= 0 or vertical <= 0:
        return 1.0
    razon = horizontal / vertical
    return razon if MIN_ASPECTO <= max(razon, 1 / razon) <= MAX_ASPECTO else 1.0


def pixeles_cuadrados(imagen: Image.Image) -> Image.Image:
    """Estira el eje de menor resolución (fax 204×98 ppp) para que el texto no quede aplastado."""
    razon = _aspecto(imagen)
    if razon == 1.0:
        return imagen
    if imagen.mode == "1":
        imagen = imagen.convert("L")
    ancho, alto = (imagen.width, imagen.height * razon) if razon > 1 else (imagen.width / razon, imagen.height)
    tope = min(1.0, (MAX_PIXELES_OCR / max(ancho * alto, 1.0)) ** 0.5)
    return imagen.resize((max(round(ancho * tope), 1), max(round(alto * tope), 1)), Image.Resampling.BICUBIC)


def normalizar(imagen: Image.Image) -> Image.Image:
    """Orientación EXIF."""
    imagen = pixeles_cuadrados(imagen)
    imagen = ImageOps.exif_transpose(imagen) or imagen
    if imagen.mode in ("RGBA", "LA", "PA") or (imagen.mode == "P" and "transparency" in imagen.info):
        rgba = imagen.convert("RGBA")
        fondo = Image.new("RGB", rgba.size, (255, 255, 255))
        fondo.paste(rgba, mask=rgba.getchannel("A"))
        imagen = fondo
    elif imagen.mode in ("I;16", "I;16B", "I;16L", "I"):
        datos = np.asarray(imagen, dtype=np.float64)
        maximo = datos.max() or 1.0
        imagen = Image.fromarray((datos * (255.0 / maximo)).astype(np.uint8), "L")
    elif imagen.mode == "F":
        imagen = imagen.convert("L")
    elif imagen.mode not in ("L", "RGB", "1"):
        imagen = imagen.convert("RGB")
    return ampliar(reducir(imagen))


def ampliar(imagen: Image.Image, ancho_minimo: int = ANCHO_MINIMO_OCR) -> Image.Image:
    if imagen.width >= ancho_minimo or not imagen.width:
        return imagen
    factor = min(ancho_minimo / imagen.width, (MAX_PIXELES_OCR / max(imagen.width * imagen.height, 1)) ** 0.5)
    if factor <= 1:
        return imagen
    return imagen.resize((int(imagen.width * factor), int(imagen.height * factor)), Image.Resampling.LANCZOS)


def para_ocr(imagen: Image.Image, original: bytes | None = None) -> tuple[bytes, str]:
    """Bytes y tipo para el OCR."""
    if original is not None and lista_para_ocr(imagen):
        reducida = _reducida(imagen, original)
        giro = detectar_rotacion(reducida)
        angulo = inclinacion_a_corregir(girar(reducida, giro))
        return _codificar(reducir(_inclinar(girar(imagen, giro), angulo)), imagen), FORMATOS_DIRECTOS[imagen.format]
    derecha = enderezar(normalizar(imagen))
    return _codificar(reducir(_inclinar(derecha, inclinacion_a_corregir(derecha)))), "image/png"


def inclinacion_a_corregir(imagen: Image.Image) -> float:
    """Ángulo de enderezado si la inclinación es de `INCLINACION_MINIMA` o más; si no, 0."""
    angulo = estimar_inclinacion(imagen.convert("L"))
    return angulo if abs(angulo) >= INCLINACION_MINIMA else 0.0


def _inclinar(imagen: Image.Image, angulo: float) -> Image.Image:
    """Endereza con las esquinas del color de fondo (mediana por canal): con relleno blanco sobre un fondo gris."""
    if not angulo:
        return imagen
    if imagen.mode not in ("L", "RGB"):
        imagen = imagen.convert("L" if imagen.mode == "1" else "RGB")
    fondo = tuple(int(v) for v in ImageStat.Stat(imagen).median)
    return imagen.rotate(angulo, resample=Image.Resampling.BICUBIC, expand=True,
                         fillcolor=fondo[0] if imagen.mode == "L" else fondo)


def _reducida(imagen: Image.Image, original: bytes) -> Image.Image:
    """Versión para detectar el giro: un JPEG se decodifica a escala reducida (DCT) sin cargar la imagen completa."""
    if imagen.format != "JPEG":
        return imagen
    reducida = Image.open(io.BytesIO(original))
    escala = max(max(reducida.size) / LADO_ORIENTACION, 1.0)
    reducida.draft("L", (int(reducida.width / escala), int(reducida.height / escala)))
    return reducida


def _codificar(imagen: Image.Image, fuente: Image.Image | None = None) -> bytes:
    def codificar(actual: Image.Image) -> bytes:
        return _jpeg(actual, fuente) if fuente is not None and fuente.format == "JPEG" else a_png(actual)

    datos = codificar(imagen)
    while len(datos) > MAX_BYTES_IMAGEN_OCR:
        imagen = reducir(imagen, int(imagen.width * imagen.height * 0.9 * MAX_BYTES_IMAGEN_OCR / len(datos)))
        datos = codificar(imagen)
    return datos


def _jpeg(imagen: Image.Image, fuente: Image.Image) -> bytes:
    """JPEG con las mismas tablas de cuantización y submuestreo de `fuente` (calidad equivalente)."""
    salida = io.BytesIO()
    imagen.save(salida, "JPEG", qtables=fuente.quantization, subsampling=JpegImagePlugin.get_sampling(fuente),
                icc_profile=None, exif=b"", comment=b"")
    if salida.tell() > MAX_BYTES_IMAGEN_OCR:
        salida = io.BytesIO()
        imagen.save(salida, "JPEG", quality=CALIDAD_JPEG_REDUCIDA, icc_profile=None, exif=b"", comment=b"")
    return salida.getvalue()


def contar_fotogramas(imagen: Image.Image, maximo: int) -> int:
    """Fotogramas hasta `maximo`, avanzando de uno en uno (`n_frames` recorre el archivo completo)."""
    total = 1
    while total < maximo:
        try:
            imagen.seek(total)
        except EOFError:
            break
        total += 1
    imagen.seek(0)
    return total


def registrar_heif() -> bool:
    """Registra el lector HEIC/HEIF de `pi-heif` en Pillow; False si no está instalado."""
    try:
        import pi_heif
    except ImportError:
        return False
    pi_heif.register_heif_opener()
    return True


LADO_ORIENTACION = 1200
MIN_LINEAS_ORIENTACION = 3
RAZON_LINEA = 1.2
# En escaneos reales (tablas, subrayados) una línea engaña a menudo: dar media vuelta exige casi unanimidad.
VOTOS_MEDIA_VUELTA, MIN_VOTOS_MEDIA_VUELTA = 0.95, 8
VOTOS_CUARTO, MIN_VOTOS_CUARTO = 0.5, 3
_TRANSPUESTAS = {90: Image.Transpose.ROTATE_90, 180: Image.Transpose.ROTATE_180, 270: Image.Transpose.ROTATE_270}


def enderezar(imagen: Image.Image) -> Image.Image:
    return girar(imagen, detectar_rotacion(imagen))


def girar(imagen: Image.Image, grados: int) -> Image.Image:
    """Giro sin pérdida en sentido antihorario (0, 90, 180 o 270 grados)."""
    return imagen.transpose(_TRANSPUESTAS[grados]) if grados in _TRANSPUESTAS else imagen


def detectar_rotacion(imagen: Image.Image) -> int:
    """Giro antihorario (0, 90, 180 o 270) que deja derecho el texto de una página; 0 si no hay evidencia clara."""
    gris = imagen.convert("L")
    factor = -(-max(gris.size) // LADO_ORIENTACION)
    datos = np.asarray(gris.reduce(factor) if factor > 1 else gris)
    tinta = datos < umbral_otsu(datos)
    horizontales, verticales = bandas_de_texto(tinta), bandas_de_texto(np.rot90(tinta))
    if len(horizontales) >= MIN_LINEAS_ORIENTACION and len(horizontales) >= 2 * len(verticales):
        return 180 if _sentido(horizontales, VOTOS_MEDIA_VUELTA, MIN_VOTOS_MEDIA_VUELTA) < 0 else 0
    if len(verticales) >= MIN_LINEAS_ORIENTACION and len(verticales) >= 2 * len(horizontales):
        # Basta mayoría simple: leer en columnas es lo más lento para el motor y de cabeza el motor la endereza.
        sentido = _sentido(verticales, VOTOS_CUARTO, MIN_VOTOS_CUARTO)
        return 0 if not sentido else 90 if sentido > 0 else 270
    return 0


def bandas_de_texto(tinta: np.ndarray) -> list[np.ndarray]:
    """Perfil de tinta (por fila) de cada banda con forma de línea de texto."""
    perfil = tinta.sum(axis=1)
    llenas = (perfil > 0.02 * np.percentile(perfil, 90)).astype(np.int8)
    cambios = np.flatnonzero(np.diff(np.concatenate(([0], llenas, [0]))))
    lineas: list[np.ndarray] = []
    for inicio, fin in zip(cambios[::2], cambios[1::2]):
        columnas = np.flatnonzero(tinta[inicio:fin].any(axis=0))
        if fin - inicio >= 4 and len(columnas) and columnas[-1] - columnas[0] + 1 >= 4 * (fin - inicio):
            lineas.append(perfil[inicio:fin])
    return lineas


def _sentido(lineas: list[np.ndarray], mayoria: float, minimo: int) -> int:
    """1 derechas, -1 invertidas, 0 sin mayoría: cada línea vota por el lado con más tinta fuera de su núcleo."""
    arriba = abajo = 0
    for perfil in lineas:
        nucleo = np.flatnonzero(perfil >= 0.5 * perfil.max())
        sobre, bajo = int(perfil[:nucleo[0]].sum()), int(perfil[nucleo[-1] + 1:].sum())
        arriba += sobre > RAZON_LINEA * bajo
        abajo += bajo > RAZON_LINEA * sobre
    votos = arriba + abajo
    if votos < minimo:
        return 0
    return 1 if arriba > mayoria * votos else -1 if abajo > mayoria * votos else 0


def umbral_otsu(datos: np.ndarray) -> int:
    histograma = np.bincount(datos.ravel(), minlength=256).astype(np.float64)
    total = histograma.sum()
    if not total:
        return 128
    pesos = np.cumsum(histograma)
    medias = np.cumsum(histograma * np.arange(256))
    fondo = pesos[:-1]
    frente = total - fondo
    valido = (fondo > 0) & (frente > 0)
    entre = np.zeros(255)
    entre[valido] = (medias[-1] * fondo[valido] / total - medias[:-1][valido]) ** 2 / (fondo[valido] * frente[valido])
    return int(np.argmax(entre))


def estimar_inclinacion(imagen: Image.Image, maximo: float = 5.0, paso: float = 0.5) -> float:
    """Ángulo (grados) que maximiza la varianza del perfil horizontal de tinta, a ~600 px de ancho."""
    escala = min(1.0, 600 / max(imagen.width, 1))
    pequena = imagen.resize((max(1, int(imagen.width * escala)), max(1, int(imagen.height * escala))))
    tinta = Image.fromarray(((np.asarray(pequena) < 128) * 255).astype(np.uint8), "L")

    def puntaje(angulo: float) -> float:
        rotada = np.asarray(tinta.rotate(angulo, resample=Image.Resampling.NEAREST, fillcolor=0))
        return float(np.var(rotada.sum(axis=1, dtype=np.int64)))

    grueso = max(paso, maximo / 10)
    mejor = float(max(np.arange(-maximo, maximo + grueso / 2, grueso), key=puntaje))
    if grueso > paso:
        mejor = float(max(np.arange(mejor - grueso, mejor + grueso + paso / 2, paso), key=puntaje))
    return mejor if puntaje(mejor) > puntaje(0.0) * 1.01 else 0.0


def girar_como_motor(imagen: Image.Image, giro: int) -> Image.Image:
    """La imagen como la leyó el motor tras girarla `giro` grados (orientación detectada por el motor)."""
    return imagen.rotate(-giro, expand=True) if giro % 360 else imagen


def recortar(contenido: bytes, caja: tuple[float, float, float, float], margen: float = 0.01,
             alto_minimo: int = 96, giro: int = 0) -> bytes:
    imagen = girar_como_motor(normalizar(abrir(contenido)), giro)
    x0, y0, x1, y1 = caja
    ancho, alto = imagen.size
    region = imagen.crop((max(int((x0 - margen) * ancho), 0), max(int((y0 - margen) * alto), 0),
                          min(int((x1 + margen) * ancho) + 1, ancho), min(int((y1 + margen) * alto) + 1, alto)))
    if 0 < region.height < alto_minimo:
        factor = alto_minimo / region.height
        region = region.resize((max(1, int(region.width * factor)), alto_minimo), Image.Resampling.LANCZOS)
    return a_png(region)
