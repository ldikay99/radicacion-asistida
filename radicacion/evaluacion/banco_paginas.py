"""Páginas sintéticas con verdad de terreno para el banco de OCR."""
from __future__ import annotations

import math
import os
import random
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

from radicacion.campos.documentos import digito_verificacion_nit
from radicacion.texto import MESES, plegar

PPP = 300
CARTA = (2550, 3300)
NEGRO = (20, 20, 22)
BLANCO = (255, 255, 255)
CAMPOS_CRITICOS = ("documento", "nit", "fecha", "siniestro", "radicado", "nombre")

_ARCHIVOS_FUENTE = {
    "serif": "DejaVuSerif.ttf", "serif_negrita": "DejaVuSerif-Bold.ttf",
    "sans": "DejaVuSans.ttf", "sans_negrita": "DejaVuSans-Bold.ttf",
    "mono": "DejaVuSansMono.ttf", "mono_negrita": "DejaVuSansMono-Bold.ttf",
}
_CARPETAS_FUENTE = (Path("/usr/share/fonts/truetype/dejavu"), Path("/usr/share/fonts/dejavu"),
                    Path("/usr/share/fonts/dejavu-sans-fonts"), Path("/usr/local/share/fonts"))
_MESES = {n: nombre for nombre, n in MESES.items() if nombre != "setiembre"}
_ABREVIADOS = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")


class FuentesNoDisponibles(RuntimeError):
    """Faltan las fuentes DejaVu (instalar `fonts-dejavu-core` o fijar `RAD_FUENTES_BANCO`)."""


@lru_cache(maxsize=1)
def carpeta_fuentes() -> Path:
    candidatas = [Path(os.environ["RAD_FUENTES_BANCO"])] if os.environ.get("RAD_FUENTES_BANCO") else []
    for carpeta in [*candidatas, *_CARPETAS_FUENTE]:
        if all((carpeta / archivo).is_file() for archivo in _ARCHIVOS_FUENTE.values()):
            return carpeta
    raise FuentesNoDisponibles("fuentes DejaVu no encontradas: instale fonts-dejavu-core o fije RAD_FUENTES_BANCO")


def fuentes_disponibles() -> bool:
    try:
        carpeta_fuentes()
    except FuentesNoDisponibles:
        return False
    return True


@lru_cache(maxsize=256)
def fuente(rol: str, px: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(carpeta_fuentes() / _ARCHIVOS_FUENTE[rol]), px)


def px(pt: float) -> int:
    return round(pt * PPP / 72)


NOMBRES = ("José Ignacio", "María Fernanda", "Andrés Felipe", "Sofía", "Iván Darío", "Lucía", "Héctor Julián",
           "Begoña", "Ramón Elías", "Inés", "Jesús Antonio", "Mónica Señor")
APELLIDOS = ("Muñoz", "Peña", "Gómez", "Rodríguez", "Ibáñez", "Martínez", "Castaño", "Avendaño", "Ordóñez", "Núñez",
             "López", "Sánchez", "Hernández", "Zúñiga", "Báez", "Quiñónez")
CIUDADES = ("Bogotá D.C.", "Medellín", "Cúcuta", "Ibagué", "Popayán", "Montería", "Bucaramanga", "Santa Marta")
EMPRESAS = ("Comercializadora Andina Sintética S.A.S.", "Construcciones del Río Sintético Ltda.",
            "Servicios Logísticos Ñandú S.A.S.", "Panificadora La Espiga Sintética S.A.")
DIAGNOSTICOS = (("M54.5", "Lumbago no especificado"), ("M51.1", "Trastorno de disco lumbar con radiculopatía"),
                ("G56.0", "Síndrome del túnel carpiano"), ("M75.1", "Síndrome de manguito rotador"),
                ("F43.1", "Trastorno de estrés postraumático"), ("H83.3", "Efectos del ruido sobre el oído interno"),
                ("J45.0", "Asma predominantemente alérgica"), ("M65.4", "Tenosinovitis de estiloides radial"))


@dataclass(frozen=True)
class Datos:
    nombres: str
    apellidos: str
    cedula: str
    ciudad: str
    empresa: str
    nit: str
    nit_entidad: str
    siniestro: str
    radicado_entrada: str
    radicado_salida: str
    fechas: tuple[date, ...]
    nacimiento: date
    diagnosticos: tuple[tuple[str, str], ...]
    pcl: str
    telefono: str
    correo: str

    @property
    def nombre(self) -> str:
        return f"{self.nombres} {self.apellidos}"


def datos_sinteticos(azar: random.Random) -> Datos:
    nombres = azar.choice(NOMBRES)
    apellidos = " ".join(azar.sample(APELLIDOS, 2))
    cedula = azar.choice((f"10{azar.randint(10_000_000, 99_999_999)}", str(azar.randint(10_000_000, 99_999_999)),
                          str(azar.randint(1_000_000, 9_999_999))))
    base = date(2025, 1, 1) + timedelta(days=azar.randint(0, 420))
    fechas = tuple(sorted(base + timedelta(days=azar.randint(0, 300)) for _ in range(4)))
    usuario = "".join(c for c in plegar(f"{nombres.split()[0]}.{apellidos.split()[0]}") if c.isalnum() or c == ".")
    return Datos(
        nombres=nombres, apellidos=apellidos, cedula=cedula, ciudad=azar.choice(CIUDADES),
        empresa=azar.choice(EMPRESAS), nit=str(azar.randint(800_000_000, 999_999_999)),
        nit_entidad=str(azar.randint(800_000_000, 999_999_999)),
        siniestro=str(azar.randint(400_000_000, 2_999_999_999)),
        radicado_entrada=f"ENT{fechas[0].year}{azar.randint(0, 9_999_999_999):010d}",
        radicado_salida=f"SAL{fechas[-1].year}{azar.randint(0, 9_999_999_999):010d}",
        fechas=fechas, nacimiento=date(azar.randint(1962, 2001), azar.randint(1, 12), azar.randint(1, 28)),
        diagnosticos=tuple(azar.sample(DIAGNOSTICOS, 3)),
        pcl=f"{azar.randint(8, 49)},{azar.choice(('00', '50', '25'))}",
        telefono=f"3{azar.randint(0, 2)}{azar.randint(0, 9)} {azar.randint(100, 999)} {azar.randint(1000, 9999)}",
        correo=f"{usuario}@correo-sintetico.example")


def con_puntos(numero: str) -> str:
    return f"{int(numero):,}".replace(",", ".")


def nit_con_dv(nit: str, puntos: bool = True) -> str:
    return f"{con_puntos(nit) if puntos else nit}-{digito_verificacion_nit(nit)}"


def fecha_larga(f: date) -> str:
    return f"{f.day} de {_MESES[f.month]} de {f.year}"


def fecha_barras(f: date) -> str:
    return f.strftime("%d/%m/%Y")


def fecha_puntos(f: date) -> str:
    return f.strftime("%d.%m.%Y")


def fecha_abreviada(f: date, mayusculas: bool = False) -> str:
    texto = f"{f.day:02d}-{_ABREVIADOS[f.month - 1]}-{f.year}"
    return texto.upper() if mayusculas else texto


def fecha_mes_primero(f: date) -> str:
    return f"{_MESES[f.month].capitalize()} {f.day} de {f.year}"


@dataclass(frozen=True)
class Campo:
    nombre: str
    valor: str
    manuscrito: bool = False


@dataclass
class PaginaSintetica:
    imagen: Image.Image
    texto: str
    campos: tuple[Campo, ...]


@dataclass
class Hoja:
    """Lienzo carta con cursor vertical; registra en orden el texto impreso y los campos."""
    azar: random.Random
    fondo: tuple[int, int, int] = BLANCO
    margen: int = 230
    imagen: Image.Image = field(init=False)
    dibujo: ImageDraw.ImageDraw = field(init=False)
    lineas: list[str] = field(default_factory=list)
    campos: list[Campo] = field(default_factory=list)
    y: int = 0

    def __post_init__(self) -> None:
        self.imagen = Image.new("RGB", CARTA, self.fondo)
        self.dibujo = ImageDraw.Draw(self.imagen)
        self.y = self.margen

    @property
    def ancho_util(self) -> int:
        return CARTA[0] - 2 * self.margen

    def campo(self, nombre: str, valor: str, manuscrito: bool = False) -> None:
        nuevo = Campo(nombre, valor, manuscrito)
        if nuevo not in self.campos:
            self.campos.append(nuevo)

    def escribir(self, x: float, y: float, texto: str, pt: float = 11, rol: str = "serif",
                 color: tuple[int, int, int] = NEGRO, registrar: bool = True) -> int:
        letra = fuente(rol, px(pt))
        self.dibujo.text((x, y), texto, fill=color, font=letra)
        if registrar:
            self.lineas.append(texto)
        return round(letra.getlength(texto))

    def linea(self, texto: str, pt: float = 11, rol: str = "serif", *, x: float | None = None,
              alineacion: str = "izquierda", color: tuple[int, int, int] = NEGRO, subrayado: bool = False,
              resaltado: tuple[int, int, int] | None = None, interlineado: float = 1.45) -> None:
        letra = fuente(rol, px(pt))
        ancho = letra.getlength(texto)
        if x is None:
            x = {"izquierda": self.margen, "centro": (CARTA[0] - ancho) / 2,
                 "derecha": CARTA[0] - self.margen - ancho}[alineacion]
        alto = px(pt)
        if resaltado:
            self.dibujo.rectangle((x - 6, self.y - alto * 0.05, x + ancho + 6, self.y + alto * 1.15), fill=resaltado)
        self.escribir(x, self.y, texto, pt, rol, color)
        if subrayado:
            base = self.y + alto * 1.12
            self.dibujo.line((x, base, x + ancho, base), fill=color, width=max(2, alto // 16))
        self.y += round(alto * interlineado)

    def parrafo(self, texto: str, pt: float = 11, rol: str = "serif", *, x: float | None = None,
                ancho: float | None = None, justificado: bool = True, interlineado: float = 1.45,
                color: tuple[int, int, int] = NEGRO, despues: float = 0.6) -> None:
        x = self.margen if x is None else x
        ancho = self.ancho_util if ancho is None else ancho
        letra = fuente(rol, px(pt))
        renglones = partir(texto, letra, ancho)
        for i, palabras in enumerate(renglones):
            linea = " ".join(palabras)
            if justificado and i < len(renglones) - 1 and len(palabras) > 1:
                libre = ancho - sum(letra.getlength(p) for p in palabras)
                hueco = libre / (len(palabras) - 1)
                cursor = x
                for palabra in palabras:
                    self.dibujo.text((cursor, self.y), palabra, fill=color, font=letra)
                    cursor += letra.getlength(palabra) + hueco
                self.lineas.append(linea)
            else:
                self.escribir(x, self.y, linea, pt, rol, color)
            self.y += round(px(pt) * interlineado)
        self.y += round(px(pt) * despues)

    def espacio(self, renglones: float = 1, pt: float = 11) -> None:
        self.y += round(px(pt) * 1.45 * renglones)

    def tabla(self, filas: list[list[str]], anchos: list[int], pt: float = 10, rol: str = "sans", *,
              x: float | None = None, encabezado: str | None = None, alto: int | None = None) -> None:
        """Celdas con borde. `encabezado`: None, 'gris' o 'invertido' (texto blanco sobre fondo oscuro)."""
        x0 = self.margen if x is None else x
        alto = alto or round(px(pt) * 1.9)
        for n, fila in enumerate(filas):
            cursor = x0
            invertida = n == 0 and encabezado == "invertido"
            for ancho, celda in zip(anchos, fila):
                caja = (cursor, self.y, cursor + ancho, self.y + alto)
                relleno = (40, 52, 92) if invertida else (225, 225, 225) if n == 0 and encabezado == "gris" else None
                self.dibujo.rectangle(caja, fill=relleno, outline=NEGRO, width=3)
                if celda:
                    letra_rol = rol + "_negrita" if n == 0 and encabezado and not rol.endswith("_negrita") else rol
                    self.escribir(cursor + 14, self.y + (alto - px(pt)) / 2 - 2, celda, pt, letra_rol,
                                  BLANCO if invertida else NEGRO, registrar=False)
                cursor += ancho
            self.lineas.append(" ".join(c for c in fila if c))
            self.y += alto
        self.y += round(px(pt) * 0.8)

    def banda(self, texto: str, pt: float = 10.5, color: tuple[int, int, int] = (30, 45, 90)) -> None:
        alto = round(px(pt) * 1.8)
        self.dibujo.rectangle((self.margen, self.y, CARTA[0] - self.margen, self.y + alto), fill=color)
        self.escribir(self.margen + 18, self.y + (alto - px(pt)) / 2 - 3, texto, pt, "sans_negrita", BLANCO)
        self.y += alto + round(px(pt) * 0.5)

    def caja(self, x: float, y: float, ancho: float, alto: float, etiqueta: str, valor: str = "", *,
             manuscrito: bool = False, pt_valor: float = 11) -> None:
        """Casilla de formulario: etiqueta pequeña arriba y valor (impreso o a mano) debajo. No registra texto."""
        self.dibujo.rectangle((x, y, x + ancho, y + alto), outline=NEGRO, width=3)
        self.escribir(x + 12, y + 8, etiqueta, 7, "sans", registrar=False)
        if not valor:
            return
        if manuscrito:
            trazo = manuscrito_imagen(valor, round(px(pt_valor) * 1.15), self.azar, (25, 45, 140))
            estampar(self.imagen, trazo, (round(x + 20), round(y + alto - trazo.height - 10)))
        else:
            self.escribir(x + 20, y + alto - px(pt_valor) - 22, valor, pt_valor, "mono", registrar=False)

    def casillas(self, x: float, y: float, opciones: list[str], marcada: int, pt: float = 8) -> None:
        lado = px(pt) + 4
        for i, opcion in enumerate(opciones):
            self.dibujo.rectangle((x, y, x + lado, y + lado), outline=NEGRO, width=3)
            if i == marcada:
                self.dibujo.line((x + 6, y + 6, x + lado - 6, y + lado - 6), fill=NEGRO, width=5)
                self.dibujo.line((x + lado - 6, y + 6, x + 6, y + lado - 6), fill=NEGRO, width=5)
            x += lado + 14 + self.escribir(x + lado + 14, y - 2, opcion, pt, "sans", registrar=False) + 40

    def fila_cajas(self, cajas: list[tuple[float, str, str, bool]], alto: int = 150,
                   casillas: dict[int, tuple[list[str], int]] | None = None) -> None:
        """Fila de casillas (fracción del ancho, etiqueta, valor, manuscrito)."""
        casillas = casillas or {}
        x = self.margen
        valores = []
        for n, (fraccion, etiqueta, valor, a_mano) in enumerate(cajas):
            w = self.ancho_util * fraccion
            self.caja(x, self.y, w, alto, etiqueta, valor, manuscrito=a_mano)
            if n in casillas:
                opciones, marcada = casillas[n]
                self.casillas(x + 20, self.y + 80, opciones, marcada)
                valores += opciones
            elif valor:
                valores.append(valor)
            x += w
        self.lineas += [" ".join(e for _, e, _, _ in cajas), " ".join(valores)]
        self.y += alto

    def resultado(self) -> PaginaSintetica:
        return PaginaSintetica(self.imagen, "\n".join(self.lineas), tuple(self.campos))


def partir(texto: str, letra: ImageFont.FreeTypeFont, ancho: float) -> list[list[str]]:
    renglones: list[list[str]] = [[]]
    for palabra in texto.split():
        candidato = " ".join([*renglones[-1], palabra])
        if renglones[-1] and letra.getlength(candidato) > ancho:
            renglones.append([palabra])
        else:
            renglones[-1].append(palabra)
    return [r for r in renglones if r]


def estampar(base: Image.Image, capa: Image.Image, posicion: tuple[int, int]) -> None:
    """Tinta sobre papel: multiplica la capa RGBA sobre la base (no tapa el texto de abajo)."""
    x, y = posicion
    x0, y0 = max(x, 0), max(y, 0)
    x1, y1 = min(x + capa.width, base.width), min(y + capa.height, base.height)
    if x1 <= x0 or y1 <= y0:
        return
    recorte = capa.crop((x0 - x, y0 - y, x1 - x, y1 - y))
    tinta = np.asarray(recorte, dtype=np.float32)
    alfa = tinta[..., 3:4] / 255.0
    zona = np.asarray(base.crop((x0, y0, x1, y1)), dtype=np.float32)
    mezcla = zona * (1 - alfa) + zona * (tinta[..., :3] / 255.0) * alfa
    base.paste(Image.fromarray(np.clip(mezcla, 0, 255).astype(np.uint8), "RGB"), (x0, y0))


def _textura_tinta(capa: Image.Image, azar: random.Random, intensidad: float) -> Image.Image:
    generador = np.random.default_rng(azar.randrange(2**32))
    datos = np.asarray(capa, dtype=np.float32).copy()
    manchas = generador.random((max(capa.height // 24, 1), max(capa.width // 24, 1))).astype(np.float32)
    manchas = np.asarray(Image.fromarray((manchas * 255).astype(np.uint8)).resize(capa.size, Image.Resampling.BICUBIC),
                         dtype=np.float32) / 255.0
    grano = generador.random(datos.shape[:2]).astype(np.float32)
    datos[..., 3] *= np.clip(intensidad * (0.55 + 0.6 * manchas) * (0.75 + 0.25 * grano), 0, 1)
    return Image.fromarray(datos.astype(np.uint8), "RGBA")


def sello_circular(azar: random.Random, arriba: str, centro: str, abajo: str, diametro: int,
                   color: tuple[int, int, int]) -> Image.Image:
    capa = Image.new("RGBA", (diametro, diametro), (*color, 0))
    d = ImageDraw.Draw(capa)
    tinta = (*color, 255)
    d.ellipse((4, 4, diametro - 4, diametro - 4), outline=tinta, width=10)
    d.ellipse((diametro * 0.2, diametro * 0.2, diametro * 0.8, diametro * 0.8), outline=tinta, width=5)
    _texto_en_arco(capa, arriba, diametro * 0.4, -90, tinta, round(diametro * 0.085), arriba=True)
    _texto_en_arco(capa, abajo, diametro * 0.4, 90, tinta, round(diametro * 0.075), arriba=False)
    letra = fuente("sans_negrita", round(diametro * 0.11))
    d.text((diametro / 2, diametro / 2), centro, fill=tinta, font=letra, anchor="mm")
    return _textura_tinta(capa, azar, 0.85)


def _texto_en_arco(capa: Image.Image, texto: str, radio: float, centro_grados: float, tinta, alto: int,
                   arriba: bool) -> None:
    letra = fuente("sans_negrita", alto)
    paso = math.degrees((alto * 0.72) / radio)
    inicio = centro_grados - paso * (len(texto) - 1) / 2 if arriba else centro_grados + paso * (len(texto) - 1) / 2
    cx = cy = capa.width / 2
    for i, c in enumerate(texto):
        angulo = inicio + (paso * i if arriba else -paso * i)
        glifo = Image.new("RGBA", (alto * 2, alto * 2), (0, 0, 0, 0))
        ImageDraw.Draw(glifo).text((alto, alto), c, fill=tinta, font=letra, anchor="mm")
        giro = -(angulo + 90) if arriba else -(angulo - 90)
        glifo = glifo.rotate(giro, resample=Image.Resampling.BICUBIC)
        gx = cx + radio * math.cos(math.radians(angulo)) - alto
        gy = cy + radio * math.sin(math.radians(angulo)) - alto
        capa.alpha_composite(glifo, (round(gx), round(gy)))


def sello_rectangular(azar: random.Random, lineas: list[str], ancho: int, color: tuple[int, int, int]) -> Image.Image:
    alto_letra = round(ancho * 0.075)
    alto = round(alto_letra * (len(lineas) * 1.5 + 1.2))
    capa = Image.new("RGBA", (ancho, alto), (*color, 0))
    d = ImageDraw.Draw(capa)
    tinta = (*color, 255)
    d.rounded_rectangle((4, 4, ancho - 4, alto - 4), radius=18, outline=tinta, width=9)
    d.rounded_rectangle((20, 20, ancho - 20, alto - 20), radius=12, outline=tinta, width=4)
    for i, texto in enumerate(lineas):
        letra = fuente("sans_negrita", round(alto_letra * (1.25 if i == 0 else 0.9)))
        d.text((ancho / 2, alto_letra * (1.3 + 1.5 * i)), texto, fill=tinta, font=letra, anchor="mm")
    return _textura_tinta(capa, azar, 0.8)


def poner_sello(hoja: Hoja, capa: Image.Image, centro: tuple[int, int], angulo: float) -> None:
    girada = capa.rotate(angulo, resample=Image.Resampling.BICUBIC, expand=True)
    estampar(hoja.imagen, girada, (centro[0] - girada.width // 2, centro[1] - girada.height // 2))


def firma(azar: random.Random, ancho: int, alto: int, color: tuple[int, int, int] = (20, 30, 110)) -> Image.Image:
    capa = Image.new("RGBA", (ancho, alto), (*color, 0))
    d = ImageDraw.Draw(capa)
    t = np.linspace(0, 1, 500)
    vueltas = azar.uniform(4, 8)
    x = 0.08 * ancho + t * ancho * 0.8 + azar.uniform(20, 45) * np.cos(2 * math.pi * vueltas * t)
    y = alto / 2 + alto * 0.28 * np.sin(2 * math.pi * vueltas * t + azar.uniform(0, 3)) * np.sin(math.pi * t) \
        + alto * 0.12 * np.sin(2 * math.pi * azar.uniform(0.5, 1.5) * t)
    puntos = list(zip(x.tolist(), y.tolist()))
    for i in range(len(puntos) - 1):
        d.line((puntos[i], puntos[i + 1]), fill=(*color, 255), width=round(4 + 3 * math.sin(math.pi * i / 500)))
    d.line((0.1 * ancho, alto * 0.82, 0.9 * ancho, alto * 0.72), fill=(*color, 255), width=4)
    return capa


def manuscrito_imagen(texto: str, alto: int, azar: random.Random, color: tuple[int, int, int]) -> Image.Image:
    """Texto escrito a mano simulado: inclinación propia del escritor."""
    inclinacion = azar.uniform(0.2, 0.45)
    letra = fuente("sans", alto)
    generador = np.random.default_rng(azar.randrange(2**32))
    lado = alto * 2
    piezas: list[tuple[Image.Image, int, int]] = []
    cursor, base = 0, 0.0
    for c in texto:
        if c == " ":
            cursor += round(alto * azar.uniform(0.3, 0.5))
            continue
        glifo = Image.new("L", (lado, lado), 0)
        ImageDraw.Draw(glifo).text((lado // 4, lado // 4), c, fill=255, font=letra)
        ex, ey = azar.uniform(0.75, 1.2), azar.uniform(0.8, 1.25)
        glifo = glifo.transform(glifo.size, Image.Transform.AFFINE,
                                (1 / ex, inclinacion, -lado * inclinacion / 2, 0, 1 / ey, lado * (1 - 1 / ey) / 3),
                                resample=Image.Resampling.BICUBIC)
        glifo = glifo.rotate(azar.uniform(-12, 12), resample=Image.Resampling.BICUBIC)
        glifo = _elastica(glifo, generador, alto * 0.11)
        glifo = glifo.filter(ImageFilter.MaxFilter(azar.choice((1, 3, 3, 5))))
        caja = glifo.getbbox()
        if caja is None:
            continue
        recorte = glifo.crop((caja[0], 0, caja[2], lado))
        base = 0.6 * base + azar.uniform(-0.12, 0.12) * alto
        piezas.append((recorte, cursor, round(base)))
        cursor += recorte.width - round(alto * azar.uniform(0.0, 0.12))
    lienzo = Image.new("L", (max(cursor, 1) + alto, alto * 3), 0)
    dibujo = ImageDraw.Draw(lienzo)
    linea_base = alto // 2 + lado // 4 + round(alto * 0.78)
    for k, (recorte, x, y) in enumerate(piezas):
        caja = (x, y + alto // 2, x + recorte.width, y + alto // 2 + recorte.height)
        lienzo.paste(ImageChops.lighter(lienzo.crop(caja), recorte), caja[:2])
        if k and azar.random() < 0.55:
            anterior, xa, ya = piezas[k - 1]
            dibujo.line((xa + anterior.width - 4, ya + linea_base, x + 4, y + linea_base - alto * 0.15), fill=255,
                        width=3)
    caja = lienzo.getbbox() or (0, 0, 1, 1)
    trazo = np.asarray(lienzo.crop(caja), dtype=np.float32)
    falla = _elastica(Image.fromarray((generador.random(trazo.shape) * 255).astype(np.uint8)), generador, 3)
    alfa = trazo * (0.72 + 0.28 * np.asarray(falla, dtype=np.float32) / 255)
    capa = Image.new("RGBA", (trazo.shape[1], trazo.shape[0]), (*color, 0))
    capa.putalpha(Image.fromarray(np.clip(alfa * 0.9, 0, 255).astype(np.uint8)))
    return capa


def _elastica(glifo: Image.Image, generador: np.random.Generator, amplitud: float) -> Image.Image:
    datos = np.asarray(glifo)
    alto, ancho = datos.shape
    malla = 6
    dx = np.asarray(Image.fromarray((generador.random((malla, malla)) * 255).astype(np.uint8))
                    .resize((ancho, alto), Image.Resampling.BICUBIC), dtype=np.float32) / 255 - 0.5
    dy = np.asarray(Image.fromarray((generador.random((malla, malla)) * 255).astype(np.uint8))
                    .resize((ancho, alto), Image.Resampling.BICUBIC), dtype=np.float32) / 255 - 0.5
    yy, xx = np.mgrid[0:alto, 0:ancho]
    origen_x = np.clip(xx + dx * 2 * amplitud, 0, ancho - 1).astype(np.int32)
    origen_y = np.clip(yy + dy * 2 * amplitud, 0, alto - 1).astype(np.int32)
    return Image.fromarray(datos[origen_y, origen_x])


def logo(hoja: Hoja, x: int, y: int, siglas: str, color: tuple[int, int, int], lado: int = 190) -> None:
    d = hoja.dibujo
    d.ellipse((x, y, x + lado, y + lado), fill=color)
    d.polygon([(x + lado * 0.2, y + lado * 0.78), (x + lado * 0.5, y + lado * 0.22), (x + lado * 0.8, y + lado * 0.78)],
              fill=BLANCO)
    d.text((x + lado / 2, y + lado * 0.6), siglas, fill=color, font=fuente("sans_negrita", round(lado * 0.2)),
           anchor="mm")


def membrete(hoja: Hoja, nombre: str, nit: str, siglas: str, color: tuple[int, int, int], subtitulo: str = "") -> None:
    logo(hoja, hoja.margen, hoja.y - 40, siglas, color)
    x = hoja.margen + 240
    hoja.escribir(x, hoja.y, nombre, 13, "sans_negrita", color)
    hoja.campo("nit", nit)
    lineas = [f"NIT {nit_con_dv(nit)}"] + ([subtitulo] if subtitulo else [])
    for i, texto in enumerate(lineas):
        hoja.escribir(x, hoja.y + px(13) * 1.5 + i * px(9) * 1.45, texto, 9, "sans", (70, 70, 70))
    hoja.y += 230
    hoja.dibujo.line((hoja.margen, hoja.y, CARTA[0] - hoja.margen, hoja.y), fill=color, width=6)
    hoja.y += 70


def pie(hoja: Hoja, texto: str, color: tuple[int, int, int] = (90, 90, 90)) -> None:
    y = CARTA[1] - 190
    hoja.dibujo.line((hoja.margen, y - 25, CARTA[0] - hoja.margen, y - 25), fill=color, width=3)
    letra = fuente("sans", px(8))
    hoja.escribir((CARTA[0] - letra.getlength(texto)) / 2, y, texto, 8, "sans", color)


def foto_sintetica(azar: random.Random, ancho: int, alto: int) -> Image.Image:
    """Bloque fotográfico (sin texto): campos de color suaves, objetos, grano y desenfoque de cámara."""
    generador = np.random.default_rng(azar.randrange(2**32))
    bajo = generador.random((6, 8, 3)).astype(np.float32) * 160 + 60
    imagen = Image.fromarray(bajo.astype(np.uint8), "RGB").resize((ancho, alto), Image.Resampling.BICUBIC)
    d = ImageDraw.Draw(imagen)
    for _ in range(14):
        x0, y0 = azar.randint(0, ancho), azar.randint(0, alto)
        tono = tuple(azar.randint(30, 220) for _ in range(3))
        w, h = round(ancho * azar.uniform(0.08, 0.4)), round(alto * azar.uniform(0.08, 0.3))
        (d.rectangle if azar.random() < 0.5 else d.ellipse)((x0, y0, x0 + w, y0 + h), fill=tono)
    datos = np.asarray(imagen.filter(ImageFilter.GaussianBlur(6)), dtype=np.float32)
    datos += generador.normal(0, 9, datos.shape)
    return Image.fromarray(np.clip(datos, 0, 255).astype(np.uint8), "RGB")


def huella(azar: random.Random, ancho: int, alto: int) -> Image.Image:
    bordes = foto_sintetica(azar, ancho, alto).convert("L").filter(ImageFilter.FIND_EDGES)
    return bordes.point(lambda v: 255 - min(255, v * 3)).convert("RGB")


def fondo_seguridad(ancho: int, alto: int, color: tuple[int, int, int], semilla: int) -> Image.Image:
    """Fondo de seguridad (guilloché) de documentos de identidad y certificados."""
    azar = random.Random(semilla)
    imagen = Image.new("RGB", (ancho, alto), tuple(round(255 - (255 - c) * 0.12) for c in color))
    d = ImageDraw.Draw(imagen)
    claro = tuple(round(255 - (255 - c) * 0.35) for c in color)
    for k in range(26):
        fase, amplitud, frecuencia = azar.uniform(0, 6.3), azar.uniform(alto * 0.05, alto * 0.2), azar.uniform(2, 6)
        puntos = [(x, alto * (k + 0.5) / 26 + amplitud * math.sin(fase + frecuencia * 2 * math.pi * x / ancho))
                  for x in range(0, ancho + 8, 8)]
        d.line(puntos, fill=claro, width=2)
    return imagen


ROJO = (200, 30, 40)
AZUL_SELLO = (35, 60, 170)
ASEGURADORA = "ASEGURADORA SINTÉTICA DE RIESGOS LABORALES S.A."


def solicitud(datos: Datos, azar: random.Random) -> PaginaSintetica:
    """Carta de la persona: solicitud de calificación con firma y sello de recibido encima del texto."""
    h = Hoja(azar)
    f0, f1 = datos.fechas[-1], datos.fechas[0]
    h.y = 320
    h.linea(f"{datos.ciudad}, {fecha_larga(f0)}", 11)
    h.campo("fecha", f0.isoformat())
    h.espacio(1)
    for texto in ("Señores", ASEGURADORA, "Gerencia de Medicina Laboral", "Ciudad"):
        h.linea(texto, 11, "serif_negrita" if texto == ASEGURADORA else "serif")
    h.espacio(1)
    h.linea("Asunto: Solicitud de calificación de pérdida de capacidad laboral", 11, "serif_negrita", subrayado=True)
    h.linea(f"Referencia: siniestro No. {datos.siniestro}", 11)
    h.campo("siniestro", datos.siniestro)
    h.espacio(1)
    h.linea("Respetados señores:", 11)
    h.espacio(0.5)
    h.parrafo(f"Yo, {datos.nombre}, mayor de edad, identificado(a) con cédula de ciudadanía No. "
              f"{con_puntos(datos.cedula)} expedida en {datos.ciudad}, en calidad de trabajador(a) de {datos.empresa}, "
              f"me permito solicitar la calificación de la pérdida de capacidad laboral derivada del accidente de "
              f"trabajo ocurrido el {fecha_barras(f1)}, reportado bajo el siniestro antes citado.", 11)
    h.campo("nombre", datos.nombre)
    h.campo("documento", datos.cedula)
    h.campo("fecha", f1.isoformat())
    h.parrafo("Desde la fecha del evento he recibido atención médica, terapia física y valoración por ortopedia; sin "
              "embargo, persisten el dolor lumbar, la limitación para levantar objetos y la disminución de la fuerza "
              "en la mano derecha, lo que afecta mi desempeño en las labores habituales y mi vida familiar.", 11)
    h.parrafo("Anexo a esta solicitud los siguientes documentos:", 11)
    for anexo in ("Copia de la cédula de ciudadanía ampliada al 150 %.", "Historia clínica completa y epicrisis.",
                  "Concepto de rehabilitación emitido por la EPS.",
                  "Certificado de cargos y funciones expedido por el empleador."):
        h.linea(f"• {anexo}", 11, x=h.margen + 60)
    h.espacio(0.5)
    h.parrafo(f"Recibiré notificaciones en la Carrera 45 # 26-85, apartamento 302, de {datos.ciudad}, en el teléfono "
              f"{datos.telefono} y en el correo electrónico {datos.correo}.", 11)
    h.linea("Atentamente,", 11)
    estampar(h.imagen, firma(azar, 720, 230), (h.margen, h.y + 10))
    h.y += 250
    h.linea(datos.nombre.upper(), 11, "serif_negrita")
    h.campo("nombre", datos.nombre.upper())
    h.linea(f"C.C. {datos.cedula}", 11)
    poner_sello(h, sello_circular(azar, "ASEGURADORA SINTÉTICA", "RECIBIDO", "MEDICINA LABORAL", 560, ROJO),
                (CARTA[0] - 640, 760), azar.uniform(-25, 25))
    return h.resultado()


def dictamen(datos: Datos, azar: random.Random) -> PaginaSintetica:
    """Dictamen de junta regional: membrete, tabla de datos, cuerpo a dos columnas, firma y sello."""
    h = Hoja(azar, margen=200)
    h.y = 230
    membrete(h, "JUNTA REGIONAL DE CALIFICACIÓN DE INVALIDEZ", datos.nit_entidad, "JR", (20, 90, 60),
             "Sala de decisión No. 2")
    h.linea("DICTAMEN DE DETERMINACIÓN DE ORIGEN Y PÉRDIDA DE CAPACIDAD LABORAL", 12, "sans_negrita",
            alineacion="centro")
    h.espacio(0.3)
    f0, f2, f3 = datos.fechas[-1], datos.fechas[1], datos.fechas[0] - timedelta(days=40)
    ancho = h.ancho_util // 2
    h.tabla([[f"Dictamen No. {f0.year}-{azar.randint(10000, 99999)}", f"Fecha del dictamen: {fecha_barras(f0)}"],
             [f"Calificado: {datos.nombre.upper()}", f"Identificación: C.C. {con_puntos(datos.cedula)}"],
             [f"Empleador: {datos.empresa}", f"NIT {nit_con_dv(datos.nit)}"],
             [f"Siniestro No. {datos.siniestro}", "Solicitante: Aseguradora Sintética"]],
            [ancho, ancho], 9.5, encabezado=None)
    for nombre, valor in (("fecha", f0.isoformat()), ("nombre", datos.nombre.upper()), ("documento", datos.cedula),
                          ("nit", datos.nit), ("siniestro", datos.siniestro)):
        h.campo(nombre, valor)
    columnas = [
        ("1. ANTECEDENTES LABORALES", f"Se desempeña como operario(a) de bodega en {datos.empresa} desde hace ocho "
         "años, con manipulación manual de cargas de hasta 25 kg, posturas forzadas de columna y movimientos "
         "repetitivos de miembros superiores durante jornadas de diez horas."),
        ("2. HISTORIA CLÍNICA RELEVANTE", f"El {fecha_abreviada(f2)} consulta por dolor lumbar irradiado a miembro "
         "inferior derecho. La resonancia magnética evidencia protrusión discal L4-L5 con compromiso radicular. "
         "Recibió analgesia, fisioterapia y valoración por fisiatría sin mejoría completa."),
        ("3. DIAGNÓSTICOS", "; ".join(f"{codigo} {nombre}" for codigo, nombre in datos.diagnosticos) + "."),
        ("4. CALIFICACIÓN", f"Deficiencia: 18,50 %. Rol laboral, autosuficiencia y calidad de vida: 7,00 %. "
         f"Pérdida de capacidad laboral: {datos.pcl} %. Origen: laboral. Fecha de estructuración: {f3.isoformat()}."),
        ("5. FUNDAMENTOS", "La junta valoró la historia clínica, el análisis del puesto de trabajo y el examen físico "
         "practicado en la audiencia. Contra el presente dictamen proceden los recursos de reposición y apelación "
         "dentro de los diez días siguientes a su notificación."),
    ]
    h.campo("fecha", f2.isoformat())
    h.campo("fecha", f3.isoformat())
    hueco = 70
    ancho_columna = (h.ancho_util - hueco) // 2
    letra = fuente("sans", px(9.5))
    renglones: list[tuple[str, str]] = []
    for titulo, cuerpo in columnas:
        renglones.append(("sans_negrita", titulo))
        renglones += [("sans", " ".join(r)) for r in partir(cuerpo, letra, ancho_columna)]
        renglones.append(("", ""))
    mitad = (len(renglones) + 1) // 2
    inicio = h.y
    paso = round(px(9.5) * 1.5)
    for n, (rol, texto) in enumerate(renglones):
        columna = 0 if n < mitad else 1
        if texto:
            h.escribir(h.margen + columna * (ancho_columna + hueco), inicio + (n - columna * mitad) * paso, texto,
                       9.5, rol)
    h.y = inicio + mitad * paso + 60
    estampar(h.imagen, firma(azar, 620, 200), (h.margen + 80, h.y))
    h.y += 210
    h.linea(f"Dra. {azar.choice(NOMBRES)} {azar.choice(APELLIDOS)} — Médica ponente", 10, "sans")
    h.linea("Junta Regional de Calificación de Invalidez", 10, "sans")
    poner_sello(h, sello_circular(azar, "JUNTA REGIONAL", "NOTIFICADO", "SECRETARÍA", 520, AZUL_SELLO),
                (h.margen + 900, h.y - 200), azar.uniform(-30, 30))
    pie(h, "Calle 50 # 46-36, piso 7 · Teléfono 604 555 0142 · notificaciones@junta-sintetica.example")
    return h.resultado()


def historia_clinica(datos: Datos, azar: random.Random) -> PaginaSintetica:
    """Evolución médica densa a 8-9 pt con secciones en mayúsculas, signos vitales, resaltado y subrayado."""
    h = Hoja(azar, margen=190)
    h.y = 220
    membrete(h, "IPS CLÍNICA SINTÉTICA DEL NORTE", datos.nit_entidad, "IPS", (0, 110, 150),
             "Servicio de medicina del trabajo")
    h.linea("HISTORIA CLÍNICA — EVOLUCIÓN MÉDICA", 12, "sans_negrita", alineacion="centro")
    f = datos.fechas[2]
    ancho = h.ancho_util // 3
    h.tabla([[f"Paciente: {datos.nombre}", f"Documento: CC {datos.cedula}", f"Fecha de atención: {fecha_abreviada(f)}"],
             [f"Nacimiento: {fecha_barras(datos.nacimiento)}", "Sexo: F" if datos.nombres[-1] == "a" else "Sexo: M",
              "Régimen: contributivo"]],
            [ancho + 160, ancho - 40, ancho - 120], 8.5)
    for nombre, valor in (("nombre", datos.nombre), ("documento", datos.cedula), ("fecha", f.isoformat()),
                          ("fecha", datos.nacimiento.isoformat())):
        h.campo(nombre, valor)
    secciones = [
        ("MOTIVO DE CONSULTA", "Control por dolor lumbar crónico y parestesias en mano derecha; refiere empeoramiento "
         "con la carga de cajas y al permanecer sentado más de una hora."),
        ("ENFERMEDAD ACTUAL", "Paciente con cuadro de catorce meses de evolución, tratado con acetaminofén, naproxeno "
         "y veinte sesiones de fisioterapia, con mejoría parcial. Niega trauma reciente, fiebre o pérdida de peso. "
         "Refiere dificultad para dormir, irritabilidad y disminución del rendimiento laboral; usa faja lumbar."),
        ("EXAMEN FÍSICO", "Marcha antálgica, Lasègue positivo a 45° en miembro inferior derecho, fuerza 4/5 en "
         "dorsiflexión del pie, reflejos osteotendinosos conservados. Phalen y Tinel positivos a la derecha."),
    ]
    for titulo, texto in secciones:
        h.linea(titulo, 9, "sans_negrita")
        h.parrafo(texto, 8.5, "sans", interlineado=1.4, despues=0.4)
    h.linea("SIGNOS VITALES", 9, "sans_negrita")
    h.tabla([["TA 124/82 mmHg", "FC 76 lpm", "FR 16 rpm", "T 36,6 °C", "SatO2 97 %", "IMC 27,4"]],
            [h.ancho_util // 6] * 6, 8.5)
    h.linea("ANÁLISIS", 9, "sans_negrita")
    h.parrafo("Paciente con radiculopatía lumbar y síndrome del túnel carpiano derecho, sin respuesta satisfactoria "
              "al manejo conservador. Se considera la relación con la exposición laboral descrita por el paciente y "
              "registrada en el análisis del puesto de trabajo.", 8.5, "sans", interlineado=1.4, despues=0.4)
    h.linea("DIAGNÓSTICOS", 9, "sans_negrita")
    for codigo, nombre in datos.diagnosticos:
        h.linea(f"{codigo} — {nombre}", 8.5, "sans", resaltado=(255, 240, 90) if codigo == datos.diagnosticos[0][0]
                else None, interlineado=1.4)
    h.linea("PLAN", 9, "sans_negrita")
    h.parrafo("Continuar fisioterapia, valoración por neurocirugía, restricciones laborales por noventa días: no "
              "levantar más de 10 kg, alternar posturas cada 45 minutos y evitar movimientos repetitivos de la mano "
              "derecha.", 8.5, "sans", interlineado=1.4, despues=0.4)
    h.linea("Concepto de rehabilitación: DESFAVORABLE", 9, "sans_negrita", subrayado=True)
    estampar(h.imagen, firma(azar, 520, 170, NEGRO), (h.margen + 40, h.y + 20))
    h.y += 200
    medico = f"Dr. {azar.choice(NOMBRES)} {azar.choice(APELLIDOS)}"
    h.linea(f"Médico tratante: {medico} · Registro médico 7{azar.randint(1000, 9999)}", 8.5, "sans")
    pie(h, "Documento generado electrónicamente · Página 1 de 1")
    return h.resultado()


def _formulario(datos: Datos, azar: random.Random, manuscrito: bool) -> PaginaSintetica:
    h = Hoja(azar, margen=180)
    h.y = 200
    logo(h, h.margen, h.y - 20, "AS", (180, 40, 50), 150)
    h.escribir(h.margen + 190, h.y, "FORMULARIO ÚNICO DE SOLICITUD DE CALIFICACIÓN", 13, "sans_negrita")
    h.escribir(h.margen + 190, h.y + 75, "Pérdida de capacidad laboral y determinación de origen", 9, "sans")
    h.y += 190
    primero, segundo = datos.apellidos.split()
    f_evento, f_solicitud = datos.fechas[0], datos.fechas[-1]
    a_mano = manuscrito
    h.banda("1. DATOS DEL TRABAJADOR")
    h.fila_cajas([(0.3, "Primer apellido", primero.upper(), a_mano), (0.3, "Segundo apellido", segundo.upper(), a_mano),
                  (0.4, "Nombres", datos.nombres.upper(), a_mano)])
    h.fila_cajas([(0.36, "Tipo de documento", "", False), (0.32, "Número de documento", datos.cedula, a_mano),
                  (0.32, "Fecha de nacimiento (dd/mm/aaaa)", fecha_barras(datos.nacimiento), a_mano)],
                 casillas={0: (["CC", "CE", "PA", "TI"], 0)})
    h.fila_cajas([(0.45, "Dirección de residencia", "CARRERA 45 # 26-85", a_mano),
                  (0.25, "Ciudad", datos.ciudad.upper(), a_mano), (0.3, "Teléfono", datos.telefono, a_mano)])
    for valor in (primero.upper(), segundo.upper(), datos.nombres.upper()):
        h.campo("nombre", valor, a_mano)
    h.campo("documento", datos.cedula, a_mano)
    h.campo("fecha", datos.nacimiento.isoformat(), a_mano)
    h.y += 40
    h.banda("2. DATOS DEL EMPLEADOR")
    h.fila_cajas([(0.62, "Razón social", datos.empresa.upper(), False),
                  (0.38, "NIT", nit_con_dv(datos.nit, False), False)])
    h.campo("nit", datos.nit)
    h.y += 40
    h.banda("3. DATOS DEL EVENTO")
    h.fila_cajas([(0.4, "Número de siniestro", datos.siniestro, a_mano),
                  (0.3, "Fecha del evento (dd/mm/aaaa)", fecha_barras(f_evento), a_mano),
                  (0.3, "Fecha de solicitud (dd/mm/aaaa)", fecha_barras(f_solicitud), False)])
    h.fila_cajas([(1.0, "Tipo de evento", "", False)],
                 casillas={0: (["Accidente de trabajo", "Enfermedad laboral", "Enfermedad común"], 1)})
    h.campo("siniestro", datos.siniestro, a_mano)
    h.campo("fecha", f_evento.isoformat(), a_mano)
    h.campo("fecha", f_solicitud.isoformat())
    h.y += 40
    h.banda("4. DECLARACIÓN Y FIRMA")
    h.parrafo("Declaro que la información suministrada es veraz y autorizo el tratamiento de mis datos personales "
              "para el trámite de calificación, de acuerdo con la política de tratamiento de datos de la entidad.",
              9, "sans", interlineado=1.4)
    h.fila_cajas([(0.6, "Firma del trabajador", "", False), (0.4, "Huella índice derecho", "", False)], alto=260)
    estampar(h.imagen, firma(azar, 640, 200), (h.margen + 60, h.y - 210))
    h.imagen.paste(huella(azar, 160, 200), (round(h.margen + h.ancho_util * 0.8 - 80), h.y - 215))
    pie(h, "Código FT-ML-001 · Versión 4 · Este formulario es gratuito")
    return h.resultado()


def formulario(datos: Datos, azar: random.Random) -> PaginaSintetica:
    """Formulario con casillas, bandas invertidas (blanco sobre oscuro) y valores impresos."""
    return _formulario(datos, azar, manuscrito=False)


def formulario_manuscrito(datos: Datos, azar: random.Random) -> PaginaSintetica:
    """El mismo formulario diligenciado a mano: los valores críticos son manuscritos."""
    return _formulario(datos, azar, manuscrito=True)


def cedula(datos: Datos, azar: random.Random) -> PaginaSintetica:
    """Fotocopia de la cédula ampliada (anverso y reverso) sobre una hoja carta: fondo de seguridad, foto y huella."""
    h = Hoja(azar)
    h.y = 260
    h.linea("COPIA DEL DOCUMENTO DE IDENTIDAD AMPLIADA AL 150 %", 9, "sans", alineacion="centro")
    ancho, alto = 1520, 960
    x = (CARTA[0] - ancho) // 2
    verde = (70, 120, 160)
    anverso = fondo_seguridad(ancho, alto, verde, azar.randrange(10**6))
    h.imagen.paste(anverso, (x, 420))
    h.dibujo.rounded_rectangle((x, 420, x + ancho, 420 + alto), radius=50, outline=(90, 90, 90), width=4)
    h.y = 470
    h.linea("REPÚBLICA DE COLOMBIA", 13, "sans_negrita", x=x + 60)
    h.linea("IDENTIFICACIÓN PERSONAL", 9, "sans", x=x + 60)
    h.linea("CÉDULA DE CIUDADANÍA", 11, "sans_negrita", x=x + 60)
    h.espacio(0.4)
    h.linea(f"NÚMERO {con_puntos(datos.cedula)}", 14, "sans_negrita", x=x + 60)
    h.espacio(0.4)
    h.linea(datos.apellidos.upper(), 12, "sans_negrita", x=x + 60, interlineado=1.25)
    h.linea("APELLIDOS", 7, "sans", x=x + 60)
    h.linea(datos.nombres.upper(), 12, "sans_negrita", x=x + 60, interlineado=1.25)
    h.linea("NOMBRES", 7, "sans", x=x + 60)
    estampar(h.imagen, firma(azar, 460, 150, NEGRO), (x + 60, h.y))
    h.y += 150
    h.linea("FIRMA", 7, "sans", x=x + 60)
    h.imagen.paste(foto_sintetica(azar, 380, 480).convert("L").convert("RGB"), (x + ancho - 450, 600))
    h.campo("documento", datos.cedula)
    h.campo("nombre", datos.apellidos.upper())
    h.campo("nombre", datos.nombres.upper())
    reverso_y = 420 + alto + 160
    h.imagen.paste(fondo_seguridad(ancho, alto, verde, azar.randrange(10**6)), (x, reverso_y))
    h.dibujo.rounded_rectangle((x, reverso_y, x + ancho, reverso_y + alto), radius=50, outline=(90, 90, 90), width=4)
    expedicion = date(datos.nacimiento.year + 18, datos.nacimiento.month, min(datos.nacimiento.day + 3, 28))
    h.y = reverso_y + 60
    h.linea("FECHA DE NACIMIENTO", 7, "sans", x=x + 60, interlineado=1.3)
    h.linea(fecha_abreviada(datos.nacimiento, mayusculas=True), 11, "sans_negrita", x=x + 60)
    h.linea("LUGAR DE NACIMIENTO", 7, "sans", x=x + 60, interlineado=1.3)
    h.linea(f"{datos.ciudad.upper()}", 11, "sans_negrita", x=x + 60)
    h.linea(f"ESTATURA 1.{azar.randint(50, 89)}   G.S. RH {azar.choice(('O+', 'A+', 'B+', 'O-'))}   SEXO "
            f"{'F' if datos.nombres[-1] == 'a' else 'M'}", 10, "sans_negrita", x=x + 60)
    h.linea("FECHA Y LUGAR DE EXPEDICIÓN", 7, "sans", x=x + 60, interlineado=1.3)
    h.linea(f"{fecha_abreviada(expedicion, mayusculas=True)} {datos.ciudad.upper()}", 11, "sans_negrita", x=x + 60)
    h.campo("fecha", datos.nacimiento.isoformat())
    h.campo("fecha", expedicion.isoformat())
    h.imagen.paste(huella(azar, 300, 380), (x + ancho - 420, reverso_y + 120))
    for i in range(70):
        grosor = azar.choice((3, 5, 8))
        xb = x + 60 + i * 15
        h.dibujo.rectangle((xb, reverso_y + alto - 170, xb + grosor, reverso_y + alto - 60), fill=NEGRO)
    h.linea("ÍNDICE DERECHO", 7, "sans", x=x + ancho - 400)
    return h.resultado()


def oficio(datos: Datos, azar: random.Random) -> PaginaSintetica:
    """Oficio del empleador con radicados, tabla de funciones, dos firmas y sello azul encima del texto."""
    h = Hoja(azar)
    h.y = 230
    membrete(h, datos.empresa.upper(), datos.nit, "".join(p[0] for p in datos.empresa.split()[:2]).upper(),
             (150, 60, 20), "Gerencia de Talento Humano")
    h.linea(f"Radicado: {datos.radicado_salida[:3]}-{datos.radicado_salida[3:7]}-{datos.radicado_salida[7:]}", 10,
            "sans_negrita", alineacion="derecha")
    h.campo("radicado", datos.radicado_salida)
    f0, f1 = datos.fechas[-1], datos.fechas[0] - timedelta(days=2900)
    h.linea(f"{datos.ciudad}, {fecha_mes_primero(f0)}", 10.5, "sans")
    h.campo("fecha", f0.isoformat())
    h.espacio(0.8)
    for texto in ("Señores", ASEGURADORA, "Medicina Laboral"):
        h.linea(texto, 10.5, "sans_negrita" if texto == ASEGURADORA else "sans")
    h.espacio(0.8)
    h.linea(f"Ref.: Respuesta a su comunicación {datos.radicado_entrada}", 10.5, "sans")
    h.campo("radicado", datos.radicado_entrada)
    h.parrafo(f"ASUNTO: CERTIFICADO DE CARGOS Y FUNCIONES DEL TRABAJADOR {datos.nombre.upper()}, C.C. No. "
              f"{con_puntos(datos.cedula)}", 10.5, "sans_negrita", justificado=False)
    h.campo("nombre", datos.nombre.upper())
    h.campo("documento", datos.cedula)
    h.parrafo(f"En atención a su solicitud, certificamos que el trabajador citado labora en nuestra compañía desde el "
              f"{fecha_larga(f1)}, con contrato a término indefinido, en el cargo de auxiliar de bodega, con las "
              "siguientes funciones y exposiciones:", 10.5, "sans")
    h.campo("fecha", f1.isoformat())
    ancho = h.ancho_util
    h.tabla([["Función", "Frecuencia", "Carga"], ["Cargue y descargue de mercancía", "Diaria", "25 kg"],
             ["Organización de estibas y estanterías", "Diaria", "15 kg"],
             ["Alistamiento de pedidos con escáner", "Por turno", "8 kg"],
             ["Inventario físico en altura", "Mensual", "5 kg"]],
            [round(ancho * 0.56), round(ancho * 0.24), ancho - round(ancho * 0.56) - round(ancho * 0.24)], 10,
            encabezado="invertido")
    h.parrafo("La jornada es de 48 horas semanales en turnos rotativos. La compañía cuenta con programa de vigilancia "
              "epidemiológica osteomuscular y entregó al trabajador los elementos de protección personal requeridos.",
              10.5, "sans")
    h.linea("Cordialmente,", 10.5, "sans")
    y_firmas = h.y + 10
    for i, cargo in enumerate(("Gerente de Talento Humano", "Coordinadora de Seguridad y Salud en el Trabajo")):
        x = h.margen + i * 1080
        estampar(h.imagen, firma(azar, 560, 190), (x, y_firmas))
        nombre = f"{azar.choice(NOMBRES)} {azar.choice(APELLIDOS)}"
        h.escribir(x, y_firmas + 210, nombre, 10, "sans_negrita")
        h.escribir(x, y_firmas + 260, cargo, 9, "sans")
    h.y = y_firmas + 320
    poner_sello(h, sello_rectangular(azar, ["TALENTO HUMANO", "DOCUMENTO OFICIAL", "VERIFICADO"], 640, AZUL_SELLO),
                (CARTA[0] - h.margen - 430, y_firmas - 80), azar.uniform(-12, 12))
    pie(h, "Calle 26 # 68C-61, oficina 402 · PBX 601 555 0199 · contacto@empresa-sintetica.example")
    return h.resultado()


def remision_fax(datos: Datos, azar: random.Random) -> PaginaSintetica:
    """Remisión de la EPS por fax: encabezado de transmisión, letra monoespaciada y texto breve."""
    h = Hoja(azar, margen=200)
    f0, f1 = datos.fechas[-1], datos.fechas[2]
    h.y = 90
    h.linea(f"{fecha_barras(f0)} 10:15   DE: EPS SINTÉTICA SALUD   FAX 601 555 0101   P. 001/001", 8, "mono")
    h.campo("fecha", f0.isoformat())
    h.y = 330
    h.linea("EPS SINTÉTICA SALUD", 16, "mono_negrita", alineacion="centro")
    h.linea("REMISIÓN DE DOCUMENTOS", 13, "mono_negrita", alineacion="centro")
    h.espacio(1)
    h.linea("Para:  Aseguradora Sintética - Medicina Laboral", 11, "mono")
    h.linea("De:    Área de Medicina Laboral, EPS Sintética Salud", 11, "mono")
    h.linea(f"Fecha: {fecha_puntos(f1)}", 11, "mono")
    h.campo("fecha", f1.isoformat())
    h.linea(f"Ref.:  Radicado {datos.radicado_entrada}", 11, "mono")
    h.campo("radicado", datos.radicado_entrada)
    h.espacio(1)
    h.parrafo(f"Asunto: concepto de rehabilitación del afiliado {datos.nombre.upper()}, identificado con CC "
              f"{datos.cedula}, siniestro No. {datos.siniestro}.", 11, "mono", justificado=False)
    for nombre, valor in (("nombre", datos.nombre.upper()), ("documento", datos.cedula),
                          ("siniestro", datos.siniestro)):
        h.campo(nombre, valor)
    h.parrafo("Una vez revisada la historia clínica, el concepto de rehabilitación es DESFAVORABLE. Se recomienda "
              "continuar el trámite de calificación de pérdida de capacidad laboral. Se adjuntan la historia clínica, "
              "los exámenes de diagnóstico y el concepto firmado por el médico laboral.", 11, "mono",
              justificado=False)
    h.linea("Folios: 3 (incluida esta portada).", 11, "mono")
    h.espacio(1.5)
    estampar(h.imagen, firma(azar, 600, 200, NEGRO), (h.margen + 40, h.y))
    h.y += 220
    h.linea("Médico laboral - EPS Sintética Salud", 11, "mono")
    h.y = CARTA[1] - 400
    h.parrafo("CONFIDENCIAL: este documento contiene información de salud sujeta a reserva. Si lo recibió por error, "
              "comuníquese con el remitente y destrúyalo.", 8.5, "mono", justificado=False)
    return h.resultado()


def informe_puesto(datos: Datos, azar: random.Random) -> PaginaSintetica:
    """Página mixta: texto y una fotografía grande del puesto de trabajo con su pie de foto."""
    h = Hoja(azar)
    h.y = 230
    membrete(h, ASEGURADORA, datos.nit_entidad, "AS", (180, 40, 50), "Gerencia de Medicina Laboral")
    h.linea("ANÁLISIS DE PUESTO DE TRABAJO", 12, "sans_negrita", alineacion="centro")
    f = datos.fechas[1]
    h.linea(f"Trabajador: {datos.nombre} · C.C. {con_puntos(datos.cedula)} · Visita: {fecha_puntos(f)}", 10, "sans")
    h.linea(f"Empresa: {datos.empresa} · NIT {nit_con_dv(datos.nit)}", 10, "sans")
    for nombre, valor in (("nombre", datos.nombre), ("documento", datos.cedula), ("fecha", f.isoformat()),
                          ("nit", datos.nit)):
        h.campo(nombre, valor)
    h.espacio(0.5)
    h.parrafo("El puesto se ubica en la zona de alistamiento de la bodega principal. El trabajador manipula cajas de "
              "diferentes pesos desde estibas a nivel del piso hasta estanterías de 1,80 m, con giros de tronco y "
              "alcances por encima de los hombros.", 10, "sans")
    ancho, alto = 1700, 1150
    x = (CARTA[0] - ancho) // 2
    h.imagen.paste(foto_sintetica(azar, ancho, alto), (x, h.y))
    h.y += alto + 30
    h.linea("Registro fotográfico 1. Estación de alistamiento y estantería de almacenamiento.", 9, "sans",
            alineacion="centro")
    h.espacio(0.5)
    h.parrafo("Conclusión: se identifican factores de riesgo biomecánico por carga dinámica, postura y movimiento "
              "repetitivo. La exposición es compatible con la patología osteomuscular en estudio y se recomienda "
              "rotación de tareas y ayudas mecánicas para el levantamiento.", 10, "sans")
    pie(h, "Visita realizada por profesional en fisioterapia especialista en seguridad y salud en el trabajo")
    return h.resultado()


def blanca(datos: Datos, azar: random.Random) -> PaginaSintetica:
    """Reverso en blanco de una hoja escaneada."""
    return Hoja(azar).resultado()


def casi_blanca(datos: Datos, azar: random.Random) -> PaginaSintetica:
    """Hoja casi en blanco: número de página, perforaciones de archivador y polvo del escáner."""
    h = Hoja(azar)
    for y in (900, 2400):
        h.dibujo.ellipse((90, y, 170, y + 80), fill=(205, 205, 205))
    for _ in range(40):
        x, y = azar.randint(0, CARTA[0]), azar.randint(0, CARTA[1])
        h.dibujo.ellipse((x, y, x + azar.randint(2, 7), y + azar.randint(2, 7)), fill=(70, 70, 70))
    h.y = CARTA[1] - 260
    h.linea("Página 2 de 2", 9, "sans", alineacion="centro")
    return h.resultado()


PLANTILLAS: dict[str, Callable[[Datos, random.Random], PaginaSintetica]] = {
    "solicitud": solicitud, "dictamen": dictamen, "historia_clinica": historia_clinica, "formulario": formulario,
    "formulario_manuscrito": formulario_manuscrito, "cedula": cedula, "oficio": oficio,
    "remision_fax": remision_fax, "informe_puesto": informe_puesto, "blanca": blanca, "casi_blanca": casi_blanca,
}


def generar(plantilla: str, semilla: int) -> PaginaSintetica:
    azar = random.Random(semilla)
    return PLANTILLAS[plantilla](datos_sinteticos(azar), azar)
