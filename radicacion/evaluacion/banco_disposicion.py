from __future__ import annotations

import json
import random
import re
import tempfile
import time
import unicodedata
import zlib
from dataclasses import dataclass, field
from datetime import date

from PIL import Image, ImageDraw

from radicacion.config import Config
from radicacion.evaluacion.banco_degradaciones import ESCENARIOS, codificar
from radicacion.evaluacion.banco_paginas import (
    APELLIDOS,
    CARTA,
    CIUDADES,
    DIAGNOSTICOS,
    NEGRO,
    NOMBRES,
    con_puntos,
    firma,
    fondo_seguridad,
    foto_sintetica,
    fuente,
    huella,
)

_MESES = ("ENE", "FEB", "MAR", "ABR", "MAY", "JUN", "JUL", "AGO", "SEP", "OCT", "NOV", "DIC")
LADOS = ("antigua_anverso", "antigua_reverso", "digital_anverso", "digital_reverso")
ESCENARIOS_TARJETA = ("limpio", "jpeg_1", "ruido_gaussiano_1", "desenfoque_1", "inclinacion_2", "luz_desigual_1")
ESCENARIOS_HOJA = ("limpio", "fotocopia_1", "fotocopia_2", "foto_celular_1", "resolucion_200", "jpeg_1")
ESCENARIOS_OTROS = ("limpio", "fotocopia_1", "resolucion_200")
ANCHOS_TARJETA = (1012, 1400, 2024)


@dataclass(frozen=True)
class Muestra:
    nombre: str
    tipo: str
    contenido: bytes
    extension: str
    pares: tuple[tuple[str, str, int], ...] = ()
    filas: tuple[tuple[tuple[str, str], ...], ...] = ()


@dataclass
class _Lienzo:
    imagen: Image.Image
    pares: list[tuple[str, str]] = field(default_factory=list)

    @property
    def d(self) -> ImageDraw.ImageDraw:
        return ImageDraw.Draw(self.imagen)

    def texto(self, x: float, y: float, texto: str, alto: float, negrita: bool = False, mono: bool = False) -> float:
        rol = ("mono" if mono else "sans") + ("_negrita" if negrita else "")
        letra = fuente(rol, max(round(alto), 8))
        self.d.text((x, y), texto, fill=NEGRO, font=letra)
        return x + letra.getlength(texto)


def _persona(azar: random.Random) -> dict[str, str]:
    nacimiento = date(azar.randint(1960, 2003), azar.randint(1, 12), azar.randint(1, 28))
    expedicion = date(nacimiento.year + 18, nacimiento.month, min(nacimiento.day + azar.randint(1, 20), 28))
    ciudad = azar.choice(CIUDADES)
    departamento = {"Bogotá D.C.": "CUNDINAMARCA", "Medellín": "ANTIOQUIA", "Cúcuta": "NORTE DE SANTANDER",
                    "Ibagué": "TOLIMA", "Popayán": "CAUCA", "Montería": "CÓRDOBA", "Bucaramanga": "SANTANDER",
                    "Santa Marta": "MAGDALENA"}[ciudad]
    nombres = azar.choice(NOMBRES)
    return {
        "numero": con_puntos(str(azar.choice((azar.randint(10_000_000, 99_999_999),
                                              azar.randint(1_000_000_000, 1_199_999_999))))),
        "apellidos": " ".join(azar.sample(APELLIDOS, 2)).upper(), "nombres": nombres.upper(),
        "nacimiento": nacimiento, "expedicion": expedicion, "vencimiento": date(expedicion.year + 10,
                                                                               expedicion.month, expedicion.day),
        "ciudad": ciudad.upper(), "departamento": departamento,
        "estatura": f"1{azar.choice('.,')}{azar.randint(50, 92)}", "rh": azar.choice(("O+", "A+", "B+", "O-", "AB+")),
        "sexo": "F" if nombres.split()[0][-1] == "a" or nombres in ("Inés", "Begoña", "Mónica Señor") else "M",
    }


def _guion(f: date) -> str:
    return f"{f.day:02d}-{_MESES[f.month - 1]}-{f.year}"


def _espacio(f: date) -> str:
    return f"{f.day:02d} {_MESES[f.month - 1]} {f.year}"


def _tarjeta(ancho: int, semilla: int, color: tuple[int, int, int]) -> _Lienzo:
    alto = round(ancho * 54 / 85.6)
    imagen = fondo_seguridad(ancho, alto, color, semilla)
    ImageDraw.Draw(imagen).rounded_rectangle((0, 0, ancho - 1, alto - 1), radius=ancho // 30, outline=(90, 90, 90),
                                             width=max(ancho // 400, 2))
    return _Lienzo(imagen)


def antigua_anverso(p: dict, azar: random.Random, ancho: int) -> _Lienzo:
    t = _tarjeta(ancho, azar.randrange(10**6), (200, 170, 60))
    u = t.imagen.height / 100
    t.texto(6 * u, 5 * u, "REPÚBLICA DE COLOMBIA", 6 * u, True)
    t.texto(6 * u, 13 * u, "IDENTIFICACIÓN PERSONAL", 3.6 * u)
    t.texto(6 * u, 18 * u, "CÉDULA DE CIUDADANÍA", 4.6 * u, True)
    fin = t.texto(6 * u, 30 * u, "NÚMERO", 3.8 * u)
    t.texto(fin + azar.choice((1.2, 5)) * u, 28.6 * u, p["numero"], 6 * u, True)
    t.texto(6 * u, 41 * u, p["apellidos"], 5.6 * u, True)
    t.texto(6 * u, 48.5 * u, "APELLIDOS", 3.6 * u)
    t.texto(6 * u, 57 * u, p["nombres"], 5.6 * u, True)
    t.texto(6 * u, 64.5 * u, "NOMBRES", 3.6 * u)
    trazo = firma(azar, round(45 * u), round(14 * u), NEGRO)
    t.imagen.paste(trazo.convert("RGB"), (round(6 * u), round(71 * u)), trazo)
    t.texto(6 * u, 87 * u, "FIRMA", 3.6 * u)
    t.imagen.paste(foto_sintetica(azar, round(38 * u), round(48 * u)).convert("L").convert("RGB"),
                   (t.imagen.width - round(48 * u), round(30 * u)))
    t.pares += [("NÚMERO", p["numero"]), ("APELLIDOS", p["apellidos"]), ("NOMBRES", p["nombres"])]
    return t


def antigua_reverso(p: dict, azar: random.Random, ancho: int) -> _Lienzo:
    t = _tarjeta(ancho, azar.randrange(10**6), (200, 170, 60))
    u = t.imagen.height / 100
    fin = t.texto(6 * u, 8 * u, "FECHA DE NACIMIENTO", 3.6 * u)
    t.texto(fin + 5 * u, 7 * u, _guion(p["nacimiento"]), 5 * u, True)
    t.texto(6 * u, 17 * u, p["ciudad"], 5 * u, True)
    t.texto(6 * u, 23.5 * u, f"({p['departamento']})", 5 * u, True)
    t.texto(6 * u, 30.5 * u, "LUGAR DE NACIMIENTO", 3.6 * u)
    for x, valor, rotulo in ((6, p["estatura"], "ESTATURA"), (26, p["rh"], "G.S. RH"), (44, p["sexo"], "SEXO")):
        t.texto(x * u, 40 * u, valor, 5 * u, True)
        t.texto(x * u, 46.5 * u, rotulo, 3.6 * u)
    t.texto(6 * u, 56 * u, f"{_guion(p['expedicion'])} {p['ciudad']}", 5 * u, True)
    t.texto(6 * u, 62.5 * u, "FECHA Y LUGAR DE EXPEDICIÓN", 3.6 * u)
    t.imagen.paste(huella(azar, round(30 * u), round(38 * u)), (t.imagen.width - round(40 * u), round(8 * u)))
    t.texto(t.imagen.width - 40 * u, 48 * u, "ÍNDICE DERECHO", 3.2 * u)
    for i in range(60):
        grosor = azar.choice((1, 2, 3)) * max(round(u / 3), 1)
        x = 6 * u + i * 1.3 * u
        t.d.rectangle((x, 78 * u, x + grosor, 92 * u), fill=NEGRO)
    t.pares += [("FECHA DE NACIMIENTO", _guion(p["nacimiento"])),
                ("LUGAR DE NACIMIENTO", f"{p['ciudad']} ({p['departamento']})"), ("ESTATURA", p["estatura"]),
                ("G.S. RH", p["rh"]), ("SEXO", p["sexo"]),
                ("FECHA Y LUGAR DE EXPEDICIÓN", f"{_guion(p['expedicion'])} {p['ciudad']}")]
    return t


def digital_anverso(p: dict, azar: random.Random, ancho: int) -> _Lienzo:
    t = _tarjeta(ancho, azar.randrange(10**6), (150, 120, 170))
    u = t.imagen.height / 100
    t.imagen.paste(foto_sintetica(azar, round(30 * u), round(40 * u)), (round(5 * u), round(22 * u)))
    x = 42 * u
    t.texto(x, 4 * u, "REPÚBLICA DE COLOMBIA", 5 * u, True)
    t.texto(x, 10.5 * u, "CÉDULA DE CIUDADANÍA", 3.6 * u)
    fin = t.texto(x, 18 * u, "NUIP", 3.4 * u)
    t.texto(fin + azar.choice((1, 4)) * u, 17 * u, p["numero"], 4.6 * u, True)
    t.texto(x, 26 * u, "Apellidos", 3.2 * u)
    t.texto(x, 30 * u, p["apellidos"], 4.6 * u, True)
    t.texto(x, 38 * u, "Nombres", 3.2 * u)
    t.texto(x, 42 * u, p["nombres"], 4.6 * u, True)
    nacionalidad = "COL"
    for dx, rotulo, valor in ((0, "Nacionalidad", nacionalidad), (24, "Estatura", p["estatura"]),
                              (40, "Sexo", p["sexo"])):
        t.texto(x + dx * u, 51 * u, rotulo, 3.2 * u)
        t.texto(x + dx * u, 55 * u, valor, 4.6 * u, True)
    t.texto(x, 63 * u, "Fecha de nacimiento", 3.2 * u)
    t.texto(x, 67 * u, _espacio(p["nacimiento"]), 4.6 * u, True)
    t.texto(x + 40 * u, 63 * u, "G.S. RH", 3.2 * u)
    t.texto(x + 40 * u, 67 * u, p["rh"], 4.6 * u, True)
    t.texto(x, 75 * u, "Lugar de nacimiento", 3.2 * u)
    t.texto(x, 79 * u, f"{p['ciudad']} ({p['departamento']})", 4.2 * u, True)
    t.pares += [("NUIP", p["numero"]), ("Apellidos", p["apellidos"]), ("Nombres", p["nombres"]),
                ("Nacionalidad", nacionalidad), ("Estatura", p["estatura"]), ("Sexo", p["sexo"]),
                ("Fecha de nacimiento", _espacio(p["nacimiento"])), ("G.S. RH", p["rh"]),
                ("Lugar de nacimiento", f"{p['ciudad']} ({p['departamento']})")]
    return t


def digital_reverso(p: dict, azar: random.Random, ancho: int) -> _Lienzo:
    t = _tarjeta(ancho, azar.randrange(10**6), (150, 120, 170))
    u = t.imagen.height / 100
    t.texto(6 * u, 8 * u, "Fecha y lugar de expedición", 3.2 * u)
    t.texto(6 * u, 12 * u, f"{_espacio(p['expedicion'])} {p['ciudad']}", 4.4 * u, True)
    t.texto(6 * u, 21 * u, "Fecha de expiración", 3.2 * u)
    t.texto(6 * u, 25 * u, _espacio(p["vencimiento"]), 4.4 * u, True)
    lado = round(30 * u)
    qr = Image.new("RGB", (21, 21), (255, 255, 255))
    for i in range(21):
        for j in range(21):
            if azar.random() < 0.5:
                qr.putpixel((i, j), NEGRO)
    t.imagen.paste(qr.resize((lado, lado), Image.Resampling.NEAREST), (t.imagen.width - lado - round(6 * u),
                                                                        round(6 * u)))
    numero = re.sub(r"\D", "", p["numero"])
    apellido, nombre = p["apellidos"].split()[0], p["nombres"].split()[0]
    for k, linea in enumerate((f"ICCOL{numero}<<<<<<<<<<<<<<<"[:30],
                               f"{p['nacimiento']:%y%m%d}{p['sexo']}{p['vencimiento']:%y%m%d}COL<<<<<<<<<<<"[:30],
                               f"{_mrz(apellido)}<<{_mrz(nombre)}<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<"[:30])):
        t.texto(6 * u, (60 + 11 * k) * u, linea, 6 * u, mono=True)
    t.pares += [("Fecha y lugar de expedición", f"{_espacio(p['expedicion'])} {p['ciudad']}"),
                ("Fecha de expiración", _espacio(p["vencimiento"]))]
    return t


def _mrz(texto: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", texto) if c.isalpha() and c.isascii())


_LADOS = {"antigua_anverso": antigua_anverso, "antigua_reverso": antigua_reverso,
          "digital_anverso": digital_anverso, "digital_reverso": digital_reverso}


def _en_hoja(tarjetas: list[_Lienzo], azar: random.Random) -> _Lienzo:
    hoja = _Lienzo(Image.new("RGB", CARTA, (255, 255, 255)))
    hoja.texto(300, 200, "COPIA DEL DOCUMENTO DE IDENTIDAD AMPLIADA AL 150 %", 38)
    y = 360
    for t in tarjetas:
        ancho = 1520
        imagen = t.imagen.resize((ancho, round(ancho * t.imagen.height / t.imagen.width)), Image.Resampling.LANCZOS)
        hoja.imagen.paste(imagen, ((CARTA[0] - ancho) // 2 + azar.randint(-60, 60), y))
        y += imagen.height + azar.randint(120, 220)
        hoja.pares += t.pares
    return hoja


def formulario(azar: random.Random) -> _Lienzo:
    hoja = _Lienzo(Image.new("RGB", CARTA, (255, 255, 255)))
    p = _persona(azar)
    hoja.texto(230, 200, "FORMULARIO DE SOLICITUD DE CALIFICACIÓN", 60, True)
    hoja.texto(230, 330, "DATOS DEL TRABAJADOR", 42, True)
    nacimiento = p["nacimiento"].strftime("%d/%m/%Y")
    filas = [[("Nombres y apellidos", f"{p['nombres']} {p['apellidos']}".title(), 0.5),
              ("Tipo de documento", "CC", 0.2), ("Número de documento", p["numero"], 0.3)],
             [("Sexo", p["sexo"], 0.2), ("Fecha de nacimiento", nacimiento, 0.4),
              ("Edad", str(2026 - p["nacimiento"].year), 0.4)],
             [("Dirección", f"Calle {azar.randint(10, 150)} # {azar.randint(1, 99)}-{azar.randint(1, 99)}", 0.4),
              ("Teléfono", f"3{azar.randint(0, 2)}{azar.randint(0, 9)} {azar.randint(100, 999)} {azar.randint(1000, 9999)}",
               0.3), ("Ciudad", p["ciudad"].title(), 0.3)]]
    y = 420
    for fila in filas:
        x = 230
        for rotulo, valor, fraccion in fila:
            ancho = 2090 * fraccion
            hoja.d.rectangle((x, y, x + ancho, y + 150), outline=NEGRO, width=3)
            hoja.texto(x + 14, y + 10, rotulo, 30)
            hoja.texto(x + 24, y + 78, valor, 46, mono=True)
            hoja.pares.append((rotulo, valor))
            x += ancho
        y += 150
    y += 120
    hoja.texto(230, y, "DATOS DEL EMPLEADOR Y DEL EVENTO", 42, True)
    y += 110
    diagnostico = azar.choice(DIAGNOSTICOS)
    for rotulo, valor in (("Empresa:", "Servicios Andinos Sintéticos S.A.S."), ("Cargo:", "Operario de bodega"),
                          ("Fecha del accidente:", f"{azar.randint(1, 28):02d}/{azar.randint(1, 12):02d}/2025"),
                          ("Diagnóstico:", f"{diagnostico[0]} {diagnostico[1]}")):
        hoja.texto(230, y, rotulo, 44)
        hoja.texto(1000, y, valor, 44)
        hoja.d.line((990, y + 58, 2320, y + 58), fill=(120, 120, 120), width=2)
        hoja.pares.append((rotulo.rstrip(":"), valor))
        y += 110
    return hoja


@dataclass
class _HojaTabla(_Lienzo):
    filas: list[tuple[tuple[str, str], ...]] = field(default_factory=list)


def tabla(azar: random.Random) -> _HojaTabla:
    hoja = _HojaTabla(Image.new("RGB", CARTA, (255, 255, 255)))
    hoja.texto(230, 220, "RELACIÓN DE INCAPACIDADES DEL TRABAJADOR", 56, True)
    hoja.texto(230, 330, "Documento soporte de la solicitud de calificación de origen.", 40)
    cabecera = ("Fecha", "Diagnóstico", "CIE-10", "Origen", "Días")
    anchos = (380, 820, 280, 340, 220)
    y = 480
    bordes = azar.random() < 0.5
    filas = [cabecera]
    for _ in range(azar.randint(3, 6)):
        codigo, nombre = azar.choice(DIAGNOSTICOS)
        filas.append((f"{azar.randint(1, 28):02d}/{azar.randint(1, 12):02d}/2025", " ".join(nombre.split()[:2]), codigo,
                      azar.choice(("Laboral", "Común")), str(azar.randint(2, 30))))
    for n, fila in enumerate(filas):
        x = 230
        for ancho, celda in zip(anchos, fila):
            if bordes:
                hoja.d.rectangle((x, y, x + ancho, y + 100), outline=NEGRO, width=3)
            hoja.texto(x + 18, y + 26, celda, 40, n == 0)
            x += ancho
        if n:
            hoja.filas.append(tuple(zip(cabecera, fila)))
        y += 100
    return hoja


def muestras(cantidad: int = 2, tarjeta: tuple[str, ...] = ESCENARIOS_TARJETA,
             hoja: tuple[str, ...] = ESCENARIOS_HOJA, otros: tuple[str, ...] = ESCENARIOS_OTROS) -> list[Muestra]:
    resultado = []
    for semilla in range(cantidad):
        for lado in LADOS:
            for escenario in tarjeta:
                nombre = f"cedula_{lado}__{escenario}__{semilla}"
                azar = random.Random(zlib.crc32(nombre.encode()))
                lienzo = _LADOS[lado](_persona(azar), azar, azar.choice(ANCHOS_TARJETA))
                resultado.append(_codificar(nombre, "cedula", [lienzo], escenario, azar))
        for formato in ("antigua", "digital"):
            for escenario in hoja:
                nombre = f"cedula_{formato}_hoja__{escenario}__{semilla}"
                azar = random.Random(zlib.crc32(nombre.encode()))
                p = _persona(azar)
                lienzo = _en_hoja([_LADOS[f"{formato}_{c}"](p, azar, 1520) for c in ("anverso", "reverso")], azar)
                resultado.append(_codificar(nombre, "cedula", [lienzo], escenario, azar))
        for tipo, generador in (("formulario", formulario), ("tabla", tabla)):
            for escenario in otros:
                nombre = f"{tipo}__{escenario}__{semilla}"
                azar = random.Random(zlib.crc32(nombre.encode()))
                resultado.append(_codificar(nombre, tipo, [generador(azar)], escenario, azar))
        nombre = f"paginas__escaneo__{semilla}"
        azar = random.Random(zlib.crc32(nombre.encode()))
        p = _persona(azar)
        hojas = [formulario(azar), _en_hoja([_LADOS[f"digital_{c}"](p, azar, 1520) for c in ("anverso", "reverso")],
                                            azar)]
        resultado.append(_codificar(nombre, "paginas", hojas, "limpio", azar, "pdf"))
    return resultado


def _codificar(nombre: str, tipo: str, lienzos: list[_Lienzo], escenario: str, azar: random.Random,
               formato: str | None = None) -> Muestra:
    laminas = [ESCENARIOS[escenario].aplicar(lienzo.imagen, azar.randrange(10**6)) for lienzo in lienzos]
    contenido, extension = codificar(laminas, formato or ("jpg" if ESCENARIOS[escenario].formato == "jpg" else "png"))
    pares = tuple((r, v, n) for n, lienzo in enumerate(lienzos, 1) for r, v in lienzo.pares)
    filas = tuple(f for lienzo in lienzos for f in getattr(lienzo, "filas", ()))
    return Muestra(nombre, tipo, contenido, extension, pares, filas)


def normal(texto: str) -> str:
    plano = "".join(c for c in unicodedata.normalize("NFD", texto.lower()) if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^0-9a-zñ ]+", "", plano.replace("-", " ")).split())


_REGION = re.compile(r"\s*\[región:[^\]]*\]\s*$")


def recuperados(muestra: Muestra, fragmentos) -> dict:
    campos: list[tuple[str, str, int | None]] = []
    renglones: list[tuple[str, int | None]] = []
    for f in fragmentos:
        if f.tipo.value == "campo":
            rotulo, _, valor = _REGION.sub("", f.texto).partition(": ")
            campos.append((normal(rotulo), normal(valor), f.pagina))
        renglones += [(normal(r), f.pagina) for r in _REGION.sub("", f.texto).splitlines()]
    pares, fuera_de_pagina = [], 0
    for rotulo, valor, pagina in muestra.pares:
        r, v = normal(rotulo), normal(valor)
        junto = re.compile(r"(?<![0-9a-zñ])" + re.escape(r) + r"\s*" + re.escape(v) + r"(?![0-9a-zñ])")
        hallado = {n for cr, cv, n in campos if (cr, cv) == (r, v)} | {n for linea, n in renglones if junto.search(linea)}
        pares.append((rotulo, pagina in hallado))
        esperadas = {n for r2, v2, n in muestra.pares if (normal(r2), normal(v2)) == (r, v)}
        fuera_de_pagina += bool(hallado - esperadas)
    renglones = [linea for linea, _ in renglones]
    filas = []
    for fila in muestra.filas:
        piezas = [f"{normal(h)} {normal(v)}" for h, v in fila]
        valores = [normal(v) for _, v in fila]
        filas.append(any(all(p in linea for p in piezas) for linea in renglones)
                     or any(re.search(r"\s+".join(re.escape(v) for v in valores), linea) for linea in renglones))
    return {"pares": pares, "filas": filas, "fuera_de_pagina": fuera_de_pagina}


def evaluar_muestra(muestra: Muestra, cfg: Config) -> dict:
    from radicacion.evaluacion.banco_ocr import leer_documento
    from radicacion.p1_recepcion.fragmentacion import fragmentar

    inicio = time.perf_counter()
    resultado = leer_documento(muestra.contenido, f"{muestra.nombre}.{muestra.extension}", cfg)
    segundos = time.perf_counter() - inicio
    fragmentos = fragmentar("banco", resultado.textos, cfg.max_caracteres_fragmento)
    hallado = recuperados(muestra, fragmentos)
    return {"muestra": muestra.nombre, "tipo": muestra.tipo, "segundos": round(segundos, 2),
            "pares": hallado["pares"], "filas": hallado["filas"], "citas_fuera_de_pagina": hallado["fuera_de_pagina"],
            "fragmentos_campo": sum(1 for f in fragmentos if f.tipo.value == "campo")}


def resumen(resultados: list[dict]) -> dict:
    por_tipo: dict[str, dict] = {}
    for r in resultados:
        t = por_tipo.setdefault(r["tipo"], {"muestras": 0, "completas": 0, "pares": 0, "pares_recuperados": 0,
                                            "filas": 0, "filas_recuperadas": 0, "sexo": 0, "sexo_recuperado": 0,
                                            "citas_fuera_de_pagina": 0, "segundos": 0.0})
        t["muestras"] += 1
        t["completas"] += all(ok for _, ok in r["pares"]) and all(r["filas"])
        t["pares"] += len(r["pares"])
        t["pares_recuperados"] += sum(ok for _, ok in r["pares"])
        t["filas"] += len(r["filas"])
        t["filas_recuperadas"] += sum(r["filas"])
        sexo = [ok for rotulo, ok in r["pares"] if normal(rotulo) == "sexo"]
        t["sexo"] += bool(sexo)
        t["sexo_recuperado"] += bool(sexo) and all(sexo)
        t["citas_fuera_de_pagina"] += r["citas_fuera_de_pagina"]
        t["segundos"] += r["segundos"]
    for t in por_tipo.values():
        t["segundos"] = round(t["segundos"], 1)
    return por_tipo


def ejecutar(cfg: Config, cantidad: int = 2, trabajadores: int = 4, filtro: str = "",
             lista: list[Muestra] | None = None) -> dict:
    import multiprocessing
    from concurrent.futures import ProcessPoolExecutor

    from radicacion.evaluacion.banco_ocr import configuracion_banco

    cfg = configuracion_banco(cfg)
    lista = [m for m in (muestras(cantidad) if lista is None else lista) if filtro in m.nombre]
    with ProcessPoolExecutor(trabajadores, mp_context=multiprocessing.get_context("spawn")) as grupo:
        resultados = list(grupo.map(evaluar_muestra, lista, [cfg] * len(lista)))
    return {"resumen": resumen(resultados), "muestras": resultados}


def texto(informe: dict) -> str:
    lineas = ["Tipo          muestras  completas  pares (recuperados)  sexo (recuperado)  filas (recuperadas)  s/muestra"]
    for tipo, t in informe["resumen"].items():
        lineas.append(f"  {tipo:<12}{t['muestras']:>8}{t['completas']:>11}{t['pares']:>8} ({t['pares_recuperados']})"
                      f"{t['sexo']:>14} ({t['sexo_recuperado']}){t['filas']:>14} ({t['filas_recuperadas']})"
                      f"{t['segundos'] / max(t['muestras'], 1):>11.1f}")
    for m in informe["muestras"]:
        fallidos = [r for r, ok in m["pares"] if not ok]
        filas = sum(1 for ok in m["filas"] if not ok)
        if fallidos or filas:
            lineas.append(f"  sin recuperar en {m['muestra']}: {', '.join(fallidos)}"
                          + (f" · filas: {filas}" if filas else ""))
    return "\n".join(lineas)


def guardar_muestras(carpeta: str, cantidad: int = 1) -> None:
    from pathlib import Path

    destino = Path(carpeta or tempfile.mkdtemp(prefix="banco_disposicion_"))
    destino.mkdir(parents=True, exist_ok=True)
    for m in muestras(cantidad):
        (destino / f"{m.nombre}.{m.extension}").write_bytes(m.contenido)
        (destino / f"{m.nombre}.json").write_text(json.dumps({"pares": m.pares, "filas": m.filas},
                                                             ensure_ascii=False, indent=1), encoding="utf-8")

