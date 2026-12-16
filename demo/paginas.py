"""Imágenes de las páginas de cada anexo y ubicación de las citas dentro de la página."""
from __future__ import annotations

import io
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps

from demo import ubicacion

ANCHO_PAGINA = 1100
ANCHO_MINIATURA = 220
PAGINAS_DE_ENTRADA = 12
PDFIUM = threading.Lock()
Caja = tuple[float, float, float, float]


@dataclass
class Palabra:
    texto: str
    caja: Caja
    caracteres: tuple[Caja, ...] | None = None
    confianza: float = 100.0
    giro: int = 0
    caja_lectura: Caja | None = None


def por_mostrar(contenido: bytes, mime: str | None, sufijo: str, claves: Sequence[str],
                maximo: int) -> tuple[bytes, str | None]:
    from radicacion.p1_recepcion.formatos import con_clave, correo, pdf
    from radicacion.p1_recepcion.formatos.comprimidos import interno
    from radicacion.seguridad import detectar_mime

    def sin_contrasena(datos: bytes, tipo: str | None) -> tuple[bytes, str | None]:
        if datos and es_pdf(tipo, datos):
            return pdf.sin_clave(datos, claves), tipo
        abierto = con_clave.abrir(datos, tipo or "", claves) if datos else None
        return (abierto[0], detectar_mime(abierto[0])) if abierto else (datos, tipo)

    contenido, mime = sin_contrasena(contenido, mime)
    nombre = ""
    for paso in filter(None, sufijo.split(":")):
        if not paso.isdigit():
            return b"", None
        hijo = (correo.interno(contenido, mime, int(paso)) if mime in (correo.MIME_EML, correo.MIME_MSG)
                else interno(contenido, mime or "", nombre, int(paso), maximo))
        if hijo is None:
            return b"", None
        nombre = hijo[0]
        contenido, mime = sin_contrasena(hijo[1], detectar_mime(hijo[1], nombre))
    return contenido, mime


def es_pdf(mime: str | None, contenido: bytes) -> bool:
    return (mime or "").endswith("pdf") or contenido[:5] == b"%PDF-"


def total(contenido: bytes, mime: str | None) -> int:
    """Páginas que se pueden dibujar (0 si el formato no se dibuja o si el archivo no abre)."""
    try:
        if es_pdf(mime, contenido):
            import pypdfium2 as pdfium
            with PDFIUM:
                documento = pdfium.PdfDocument(contenido)
                try:
                    return len(documento)
                finally:
                    documento.close()
        if (mime or "").startswith("image/"):
            return getattr(Image.open(io.BytesIO(contenido)), "n_frames", 1)
    except Exception:
        pass
    return 0


def pagina(contenido: bytes, mime: str | None, numero: int) -> Image.Image | None:
    """Una página del documento como imagen RGB, o None si no se puede dibujar."""
    try:
        if es_pdf(mime, contenido):
            return pagina_pdf(contenido, numero, ANCHO_PAGINA)
        imagen = Image.open(io.BytesIO(contenido))
        imagen.seek(numero - 1)
        return ImageOps.exif_transpose(imagen).convert("RGB")
    except Exception:
        return None


def pagina_pdf(contenido: bytes, numero: int, ancho: int = 2200) -> Image.Image:
    import pypdfium2 as pdfium
    with PDFIUM:
        documento = pdfium.PdfDocument(contenido)
        try:
            pagina = documento[numero - 1]
            return pagina.render(scale=ancho / (pagina.get_width() or 612)).to_pil().convert("RGB")
        finally:
            documento.close()


def guardar(imagen: Image.Image, ruta: Path, ancho: int) -> None:
    copia = imagen.copy()
    copia.thumbnail((ancho, ancho * 3))
    ruta.parent.mkdir(parents=True, exist_ok=True)
    parcial = ruta.with_name(f".{ruta.name}.{threading.get_ident()}")
    copia.save(parcial, "PNG")
    parcial.replace(ruta)


def _girar(u: float, v: float, grados: int) -> tuple[float, float]:
    """Punto normalizado de la página sin girar → punto en la página como se muestra (giro horario)."""
    if grados == 90:
        return 1 - v, u
    if grados == 180:
        return 1 - u, 1 - v
    if grados == 270:
        return v, 1 - u
    return u, v


def _caja_girada(u0: float, v0: float, u1: float, v1: float, grados: int) -> Caja:
    a, b = _girar(u0, v0, grados), _girar(u1, v1, grados)
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))


def palabras_pdf(contenido: bytes, numero: int) -> list[Palabra]:
    with PDFIUM:
        return _palabras_pdf(contenido, numero)


def _palabras_pdf(contenido: bytes, numero: int) -> list[Palabra]:
    """Palabras de la capa de texto."""
    import pypdfium2 as pdfium
    documento = pdfium.PdfDocument(contenido)
    try:
        pagina = documento[numero - 1]
        x0, y0, x1, y1 = pagina.get_cropbox()
        ancho, alto = (x1 - x0) or 1.0, (y1 - y0) or 1.0
        grados = pagina.get_rotation() % 360
        texto = pagina.get_textpage()

        def normal(caja: tuple[float, float, float, float]) -> Caja:
            izq, abajo, der, arriba = caja
            return (izq - x0) / ancho, (y1 - arriba) / alto, (der - x0) / ancho, (y1 - abajo) / alto

        trozos: list[list[tuple[str, Caja, Caja]]] = [[]]
        for i in range(texto.count_chars()):
            caracter = texto.get_text_range(i, 1)
            if not caracter or caracter.isspace():
                trozos.append([])
                continue
            ajustada, holgada = normal(texto.get_charbox(i)), normal(texto.get_charbox(i, loose=True))
            if trozos[-1]:
                previa = trozos[-1][-1][2]
                altura = max(holgada[3] - holgada[1], previa[3] - previa[1], 1e-4)
                mismo_renglon = abs((previa[1] + previa[3]) / 2 - (holgada[1] + holgada[3]) / 2) < altura / 2
                if not mismo_renglon or holgada[0] < previa[0] - 1e-4 or holgada[0] - previa[2] > altura / 2:
                    trozos.append([])
            trozos[-1].append((caracter, ajustada, holgada))
        return [_palabra("".join(c for c, _, _ in t), [_caja_girada(*a, grados) for _, a, _ in t])
                for t in _orden_de_lectura([t for t in trozos if t])]
    finally:
        documento.close()


def _orden_de_lectura(trozos: list[list[tuple[str, Caja, Caja]]]) -> list[list[tuple[str, Caja, Caja]]]:
    """Renglones de arriba abajo (por la caja holgada) y, en cada renglón, de izquierda a derecha."""
    def caja(t):
        return (min(c[2][0] for c in t), min(c[2][1] for c in t), max(c[2][2] for c in t), max(c[2][3] for c in t))
    renglones: list[list] = []
    for t in sorted(trozos, key=lambda t: ((caja(t)[1] + caja(t)[3]) / 2, caja(t)[0])):
        b = caja(t)
        centro, altura = (b[1] + b[3]) / 2, max(b[3] - b[1], 1e-4)
        if renglones:
            u = caja(renglones[-1][-1])
            if abs((u[1] + u[3]) / 2 - centro) < 0.5 * max(altura, u[3] - u[1]):
                renglones[-1].append(t)
                continue
        renglones.append([t])
    return [t for r in renglones for t in sorted(r, key=lambda t: caja(t)[0])]


def _palabra(texto: str, cajas: list[Caja]) -> Palabra:
    caja = (min(c[0] for c in cajas), min(c[1] for c in cajas), max(c[2] for c in cajas), max(c[3] for c in cajas))
    return Palabra(texto, caja, tuple(cajas) if len(cajas) == len(texto) else None)


def _palabras_ocr(imagen: Image.Image, idioma: str) -> list[Palabra]:
    import pytesseract
    copia = imagen.copy()
    copia.thumbnail((2000, 2600))
    datos = pytesseract.image_to_data(copia, lang=idioma, config="--psm 3", output_type=pytesseract.Output.DICT,
                                      timeout=60)
    ancho, alto = copia.size
    palabras = []
    for texto, x, y, w, h, conf in zip(datos["text"], datos["left"], datos["top"], datos["width"], datos["height"],
                                       datos["conf"], strict=False):
        if texto.strip() and float(conf) >= 0:
            palabras.append(Palabra(texto, (x / ancho, y / alto, (x + w) / ancho, (y + h) / alto), confianza=float(conf)))
    return palabras


def _puntaje(palabras: list[Palabra]) -> float:
    """Cuánto texto confiable trae una lectura: palabras de 3 o más letras, pesadas por su confianza."""
    return sum(p.confianza / 100 for p in palabras
               if len(p.texto) >= 3 and sum(c.isalnum() for c in p.texto) >= 0.7 * len(p.texto))


def _orientaciones(imagen: Image.Image) -> list[int]:
    """Giros antihorarios a probar: los que sugiere la detección de orientación; si no responde, todos."""
    import re

    import pytesseract
    try:
        copia = imagen.copy()
        copia.thumbnail((2000, 2600))
        giro = int(re.search(r"Rotate:\s*(\d+)", pytesseract.image_to_osd(copia, config="--psm 0", timeout=30))[1])
    except Exception:
        return [90, 270, 180]
    return [] if giro == 0 else [90, 270] if giro in (90, 270) else [180]


_DESHACER = {90: lambda u, v: (1 - v, u), 180: lambda u, v: (1 - u, 1 - v), 270: lambda u, v: (v, 1 - u)}


def palabras_imagen(imagen: Image.Image, idioma: str = "spa") -> list[Palabra]:
    """Palabras con cajas sobre la imagen COMO SE MUESTRA."""
    mejores = _palabras_ocr(imagen, idioma)
    for grados in _orientaciones(imagen):
        candidatas = _palabras_ocr(imagen.rotate(grados, expand=True), idioma)
        if _puntaje(candidatas) > 1.2 * _puntaje(mejores) + 1:
            deshacer = _DESHACER[grados]
            mejores = []
            for p in candidatas:
                a, b = deshacer(p.caja[0], p.caja[1]), deshacer(p.caja[2], p.caja[3])
                mejores.append(Palabra(p.texto, (min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])),
                                       confianza=p.confianza, giro=grados, caja_lectura=p.caja))
    return mejores


def _subcaja(palabra: Palabra, inicio: int, fin: int) -> Caja:
    if palabra.caracteres:
        cajas = palabra.caracteres[inicio:fin]
        return (min(c[0] for c in cajas), min(c[1] for c in cajas), max(c[2] for c in cajas), max(c[3] for c in cajas))
    pesos = [_ancho_relativo(c) for c in palabra.texto] or [1.0]
    total = sum(pesos)
    a, b = sum(pesos[:inicio]) / total, sum(pesos[:fin]) / total
    x0, y0, x1, y1 = palabra.caja_lectura if palabra.giro and palabra.caja_lectura else palabra.caja
    parte = (x0 + (x1 - x0) * a, y0, x0 + (x1 - x0) * b, y1)
    if not (palabra.giro and palabra.caja_lectura):
        return parte
    deshacer = _DESHACER[palabra.giro]
    p, q = deshacer(parte[0], parte[1]), deshacer(parte[2], parte[3])
    return (min(p[0], q[0]), min(p[1], q[1]), max(p[0], q[0]), max(p[1], q[1]))


def _ancho_relativo(c: str) -> float:
    """Ancho aproximado de un carácter frente a una letra común (para partir una palabra leída por OCR)."""
    if c in ".,:;'`!|":
        return 0.32
    if c in "-()[]/\\\"":
        return 0.45
    if c in "iljtfI1r":
        return 0.6
    if c in "mwMW@":
        return 1.45
    return 1.25 if c.isupper() else 1.0


def _recorte_valor(texto: str, seq: list[str] | None) -> tuple[int, int] | None:
    """Caracteres de la palabra que forman el valor."""
    if seq and ubicacion._es_numerico(seq):
        objetivo = ubicacion.digitos("".join(seq))
        posiciones = [i for i, c in enumerate(texto) if c.isdigit()]
        cadena = "".join(texto[i] for i in posiciones)
        k = cadena.find(objetivo)
        if k < 0:
            return None
        return posiciones[k], posiciones[k + len(objetivo) - 1] + 1
    a, b = 0, len(texto)
    while a < b and not texto[a].isalnum():
        a += 1
    while b > a and not texto[b - 1].isalnum():
        b -= 1
    return (a, b) if b > a else None


def cajas_valor(palabras: list[Palabra], tokens: list[ubicacion.Token], rango: tuple[int, int],
                seq: list[str] | None) -> list[Caja]:
    inicio, fin = tokens[rango[0]].inicio, tokens[rango[1] - 1].fin
    cajas = []
    for k in range(inicio, fin):
        texto = palabras[k].texto
        recorte = _recorte_valor(texto, seq if fin - inicio == 1 else None)
        cajas.append(_subcaja(palabras[k], *recorte) if recorte and recorte != (0, len(texto)) else palabras[k].caja)
    return _por_renglon(cajas, margen=0.002)


def localizar(palabras: list[Palabra], cita: str | None, valor: str | None, mostrado: str | None = None) -> dict:
    """Cajas del valor (fuerte) y de la cita (tenue) en la página, con el estado de la ubicación."""
    tokens = ubicacion.tokens_de_palabras([p.texto for p in palabras])
    r = ubicacion.ubicar(tokens, cita, valor, mostrado)
    seqs = ubicacion.variantes(valor or "", mostrado)
    seq = next((s for s in seqs if r.valor and ubicacion.buscar_valor(tokens, s, r.valor[0][0], r.valor[0][1])), None)
    return {"estado": r.estado, "motivo": r.motivo,
            "valor": [c for rango in r.valor for c in cajas_valor(palabras, tokens, rango, seq)],
            "cita": [c for i, j in r.cita for c in _por_renglon(
                [p.caja for p in palabras[tokens[i].inicio:tokens[j - 1].fin]], margen=0.004)]}


def _por_renglon(cajas: list[Caja], margen: float = 0.004) -> list[Caja]:
    renglones: list[list[Caja]] = []
    for caja in cajas:
        centro = (caja[1] + caja[3]) / 2
        destino = next((r for r in renglones if abs((r[-1][1] + r[-1][3]) / 2 - centro) < (caja[3] - caja[1]) * 0.6),
                       None)
        if destino is None:
            renglones.append([caja])
        else:
            destino.append(caja)
    return [(max(0.0, min(c[0] for c in r) - margen), max(0.0, min(c[1] for c in r) - margen),
             min(1.0, max(c[2] for c in r) + margen), min(1.0, max(c[3] for c in r) + margen)) for r in renglones]


class Ubicador:
    """Palabras por página, calculadas una sola vez (la lectura de ubicación de una imagen toma unos segundos)."""

    def __init__(self) -> None:
        self._cache: dict[tuple[str, int, str], list[Palabra]] = {}
        self._candado = threading.Lock()
        self._por_pagina: dict[tuple[str, int, str], threading.Lock] = {}

    def palabras(self, clave: str, numero: int, contenido: bytes, mime: str | None, imagen: Image.Image | None,
                 fuente: str = "auto") -> list[Palabra]:
        """`fuente`: "texto" (capa de texto del PDF)."""
        llave = (clave, numero, fuente)
        with self._candado:
            de_pagina = self._por_pagina.setdefault(llave, threading.Lock())
        with de_pagina:
            if llave not in self._cache:
                try:
                    if es_pdf(mime, contenido):
                        texto = palabras_pdf(contenido, numero) if fuente in ("auto", "texto") else []
                        if fuente == "ocr" or (fuente == "auto" and len(texto) < 5):
                            texto = palabras_imagen(pagina_pdf(contenido, numero))
                        palabras = texto
                    else:
                        palabras = palabras_imagen(imagen) if imagen is not None else []
                except Exception:
                    palabras = []
                self._cache[llave] = palabras
            return self._cache[llave]

    def localizar(self, clave: str, numero: int, cita: str | None, valor: str | None, mostrado: str | None,
                  contenido: bytes, mime: str | None, imagen: Image.Image | None) -> dict:
        r = localizar(self.palabras(clave, numero, contenido, mime, imagen), cita, valor, mostrado)
        if r["estado"] in (ubicacion.EXACTO, ubicacion.SOLO_CITA) or not es_pdf(mime, contenido):
            return r
        ocr = localizar(self.palabras(clave, numero, contenido, mime, imagen, "ocr"), cita, valor, mostrado)
        return ocr if ocr["estado"] != ubicacion.NO_UBICADA else r
