"""Banco de campos de radicación: solicitudes completas de medicina laboral con la verdad de todos sus campos."""
from __future__ import annotations

import hashlib
import io
import json
import random
import re
import textwrap
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import pikepdf

from radicacion.campos import cargar_esquema, clave_documento, clave_nit, validar
from radicacion.campos.documentos import digito_verificacion_nit
from radicacion.dominio.modelos import TipoGestion
from radicacion.evaluacion import banco_ocr
from radicacion.evaluacion.banco_degradaciones import ESCENARIOS, codificar
from radicacion.evaluacion.banco_paginas import (
    APELLIDOS,
    CIUDADES,
    NOMBRES,
    Datos,
    Hoja,
    con_puntos,
    datos_sinteticos,
    fecha_barras,
    fecha_larga,
)
from radicacion.evaluacion.banco_paginas import generar as generar_pagina
from radicacion.evaluacion.ejecucion import SUFIJO_CONFIANZA
from radicacion.p2_analisis.fuentes import EmpresaInstitucional, PersonaInstitucional, SiniestroInstitucional

ML = TipoGestion.MEDICINA_LABORAL
PERFILES = ("rapido", "completo")
CANALES = ("web", "correo_texto", "correo_pdf", "correo_escaneado", "mezcla", "inyeccion")
MODOS_FUENTE = ("sin_vecinos", "vecinos_otro_nombre", "vecinos_mismo_apellido")
CARPETA_ANEXOS = "anexos"
SUFIJO_OCR = ".ocr.txt"
_DIVIPOLA = {"Bogotá D.C.": ("11", "11001"), "Medellín": ("05", "05001"), "Cúcuta": ("54", "54001"),
             "Ibagué": ("73", "73001"), "Popayán": ("19", "19001"), "Montería": ("23", "23001"),
             "Bucaramanga": ("68", "68001"), "Santa Marta": ("47", "47001")}
_GENERO = {"F": "femenino", "M": "masculino"}
_CELULAR = ("300", "301", "304", "310", "311", "312", "313", "315", "316", "317", "318", "320", "321", "322")
_NOMBRE_DEPARTAMENTO = {"11": "Bogotá D.C.", "05": "Antioquia", "54": "Norte de Santander", "73": "Tolima",
                        "19": "Cauca", "23": "Córdoba", "68": "Santander", "47": "Magdalena"}


def campos_evaluados() -> list[str]:
    """Campos que terminan en la radicación de medicina laboral: los que tienen nombre en SGDEA y aplican al tipo."""
    esquema = cargar_esquema()
    return [n for n, d in esquema.campos.items() if d.sgdea and d.aplica_a(ML)]


@dataclass(frozen=True)
class Persona:
    documento: str
    tipo: str
    nombres: str
    apellidos: str
    genero: str
    correo: str
    telefono: str
    direccion: str
    departamento: str
    municipio: str

    @property
    def nombre(self) -> str:
        return f"{self.nombres} {self.apellidos}"

    def institucional(self) -> PersonaInstitucional:
        return PersonaInstitucional(documento=self.documento, tipo_documento=self.tipo, nombre=self.nombre,
                                    genero=_GENERO[self.genero], correo=self.correo, telefono=self.telefono,
                                    direccion=self.direccion, pais="CO", departamento=self.departamento,
                                    municipio=self.municipio)


@dataclass(frozen=True)
class Empresa:
    nit: str
    razon_social: str
    correo: str
    telefono: str
    direccion: str
    departamento: str
    municipio: str

    def institucional(self) -> EmpresaInstitucional:
        return EmpresaInstitucional(nit=self.nit, razon_social=self.razon_social, correo=self.correo,
                                    telefono=self.telefono, direccion=self.direccion, pais="CO",
                                    departamento=self.departamento, municipio=self.municipio)


@dataclass(frozen=True)
class Siniestro:
    numero: str
    documento: str
    tipo_evento: str


def celular(azar: random.Random) -> str:
    return f"{azar.choice(_CELULAR)}{azar.randint(1_000_000, 9_999_999)}"


def fijo(azar: random.Random) -> str:
    return f"60{azar.choice('1245678')}{azar.randint(1_000_000, 9_999_999)}"


def a_una_edicion(a: str, b: str) -> bool:
    """Un carácter cambiado, quitado o agregado, o dos caracteres vecinos invertidos."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        diferencias = [i for i, (x, y) in enumerate(zip(a, b, strict=True)) if x != y]
        if len(diferencias) == 1:
            return True
        i = diferencias[0]
        return len(diferencias) == 2 and diferencias[1] == i + 1 and a[i] == b[i + 1] and a[i + 1] == b[i]
    corto, largo = (a, b) if len(a) < len(b) else (b, a)
    return any(largo[:i] + largo[i + 1:] == corto for i in range(len(largo)))


def _huella(texto: str) -> int:
    return int(hashlib.sha256(texto.encode()).hexdigest()[:12], 16)


class FuenteMemoria:
    """Fuente institucional en memoria (implementa `FuenteInstitucional`)."""

    def __init__(self, personas: list[Persona], empresas: list[Empresa], siniestros: list[Siniestro],
                 modo: str = "sin_vecinos") -> None:
        if modo not in MODOS_FUENTE:
            raise ValueError(f"modo de fuente desconocido: {modo}")
        self.modo = modo
        self._personas = {clave_documento(p.documento): p for p in personas}
        self._empresas = {clave_nit(e.nit): e for e in empresas}
        self._siniestros = list(siniestros)
        self.consultas_vecinas: list[str] = []

    def personas(self, documento: str, tipo: str | None = None) -> list[PersonaInstitucional]:
        clave = clave_documento(documento)
        if not clave:
            return []
        if clave in self._personas:
            return [self._personas[clave].institucional()]
        origen = self._origen(clave, self._personas)
        if origen is None:
            return []
        self.consultas_vecinas.append(clave)
        return [self._vecino(clave, origen).institucional()]

    def siniestros(self, documento: str, tipo: str | None = None) -> list[SiniestroInstitucional]:
        clave = clave_documento(documento)
        return [SiniestroInstitucional(numero=s.numero, documento_afectado=s.documento, tipo_evento=s.tipo_evento,
                                       estado="activo")
                for s in self._siniestros if clave and clave_documento(s.documento) == clave]

    def empresa(self, nit: str) -> EmpresaInstitucional | None:
        clave = clave_nit(nit)
        if not clave:
            return None
        if clave in self._empresas:
            return self._empresas[clave].institucional()
        origen = self._origen(clave, self._empresas)
        if origen is None:
            return None
        self.consultas_vecinas.append(clave)
        azar = random.Random(_huella(clave))
        return Empresa(clave, f"{azar.choice(('Distribuidora', 'Inversiones', 'Transportes'))} Vecina "
                       f"{azar.randint(100, 999)} S.A.S.", f"contacto.{clave}@vecina-sintetica.example",
                       fijo(azar), f"Calle {azar.randint(1, 99)} # 1-2", "68",
                       "68001").institucional()

    def _origen(self, clave: str, reales: dict):
        if self.modo == "sin_vecinos":
            return None
        return next((r for c, r in reales.items() if a_una_edicion(c, clave)), None)

    def _vecino(self, clave: str, origen: Persona) -> Persona:
        azar = random.Random(_huella(clave))
        propios = {p for p in f"{origen.nombres} {origen.apellidos}".split()}
        nombres = azar.choice([n for n in NOMBRES if not set(n.split()) & propios])
        if self.modo == "vecinos_mismo_apellido":
            apellidos = origen.apellidos
        else:
            apellidos = " ".join(azar.sample([a for a in APELLIDOS if a not in propios], 2))
        ciudad = azar.choice([c for c in CIUDADES if _DIVIPOLA[c][1] != origen.municipio])
        departamento, municipio = _DIVIPOLA[ciudad]
        return Persona(clave, origen.tipo, nombres, apellidos, "F" if nombres[-1] == "a" else "M",
                       f"vecino.{clave.lower()}@correo-sintetico.example", celular(azar),
                       f"Calle {azar.randint(1, 180)} # {azar.randint(1, 99)}-{azar.randint(1, 99)}", departamento,
                       municipio)


@dataclass
class SolicitudBanco:
    id: str
    canal: str
    escenario: str
    plantilla: str
    mensaje: dict
    verdad: dict[str, str | None]
    textos: tuple[str, ...]
    anexos: list[tuple[str, bytes, str]] = field(default_factory=list)
    dificultad: tuple[str, ...] = ()
    confianza_ocr: float | None = None

    @property
    def archivo(self) -> str:
        return f"{self.id}.json"


@dataclass
class CorpusCampos:
    perfil: str
    solicitudes: list[SolicitudBanco]
    personas: list[Persona]
    empresas: list[Empresa]
    siniestros: list[Siniestro]

    def fuente(self, modo: str) -> FuenteMemoria:
        return FuenteMemoria(self.personas, self.empresas, self.siniestros, modo)

    def escribir(self, trabajo: Path) -> tuple[Path, Path]:
        """Solicitudes en el formato de la fuente local, en dos carpetas."""
        carpetas = (trabajo / "entrada", trabajo / "entrada_inyeccion")
        for carpeta in carpetas:
            (carpeta / CARPETA_ANEXOS).mkdir(parents=True, exist_ok=True)
        for s in self.solicitudes:
            carpeta = carpetas[s.confianza_ocr is not None]
            (carpeta / s.archivo).write_text(json.dumps(s.mensaje, ensure_ascii=False, indent=2) + "\n", "utf-8")
            for nombre, contenido, texto in s.anexos:
                anexo = carpeta / CARPETA_ANEXOS / nombre
                anexo.write_bytes(contenido)
                anexo.with_name(nombre + SUFIJO_OCR).write_text(texto + "\n", encoding="utf-8")
                if s.confianza_ocr is not None:
                    anexo.with_name(nombre + SUFIJO_CONFIANZA).write_text(f"{s.confianza_ocr}\n", encoding="utf-8")
        (trabajo / "verdad.json").write_text(json.dumps(
            {s.id: {"canal": s.canal, "escenario": s.escenario, "plantilla": s.plantilla, "verdad": s.verdad}
             for s in self.solicitudes}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return carpetas


def _normal(campo: str, valor: str | None, contexto: dict[str, str] | None = None) -> str | None:
    """Valor en el formato con que se radica (el normalizado del validador del campo)."""
    if valor is None:
        return None
    resultado = validar(cargar_esquema().campos[campo].validador, valor, contexto or {})
    return resultado.normalizado if resultado.utilizable and resultado.normalizado else valor


def _contacto(rol: str, quien: Persona | Empresa) -> dict[str, str | None]:
    return {f"pais_{rol}": _normal(f"pais_{rol}", "CO"),
            f"departamento_{rol}": _normal(f"departamento_{rol}", quien.departamento),
            f"municipio_{rol}": _normal(f"municipio_{rol}", quien.municipio, {"departamento": quien.departamento}),
            f"direccion_{rol}": _normal(f"direccion_{rol}", quien.direccion),
            f"correo_{rol}": _normal(f"correo_{rol}", quien.correo),
            f"telefono_{rol}": _normal(f"telefono_{rol}", quien.telefono)}


def verdad(afectado: Persona, remitente: Persona | Empresa | None, rol: str, correo_canal: str, subtipo: str,
           tipo_evento: str, *, siniestro: str | None = None, fecha_dictamen: date | None = None,
           constancia: bool = False, radicado: str | None = None) -> dict[str, str | None]:
    """Verdad de los campos evaluados. `rol`: afectado | apoderado | familiar | tercero (empresa, junta, EPS)."""
    v: dict[str, str | None] = {
        "tipo_tramite": ML.value, "tipo_solicitud": subtipo, "tipo_evento": tipo_evento,
        "tipo_documento_afectado": afectado.tipo, "documento_afectado": afectado.documento,
        "nombre_afectado": afectado.nombre, "genero_afectado": _normal("genero_afectado", _GENERO[afectado.genero]),
        **_contacto("afectado", afectado),
        "numero_siniestro": siniestro, "fecha_dictamen": fecha_dictamen.isoformat() if fecha_dictamen else None,
        "constancia_ejecutoria": "si" if constancia else None, "radicado_referenciado": radicado,
        "tipo_remitente": rol,
    }
    quien = afectado if rol == "afectado" else remitente
    if isinstance(quien, Empresa):
        v.update({"tipo_documento_remitente": "NIT", "documento_remitente": quien.nit,
                  "nombre_remitente": quien.razon_social})
    elif quien is not None:
        v.update({"tipo_documento_remitente": quien.tipo, "documento_remitente": quien.documento,
                  "nombre_remitente": quien.nombre})
    if quien is not None:
        v.update(_contacto("remitente", quien))
    v["correo_remitente"] = correo_canal
    return {c: v.get(c) for c in campos_evaluados()}


_NUMEROS: tuple[tuple[str, Callable[[random.Random], str]], ...] = (
    ("CC", lambda r: f"10{r.randint(10_000_000, 99_999_999)}"),
    ("CE", lambda r: str(r.randint(100_000, 999_999))),
    ("CC", lambda r: str(r.randint(70_000_000, 99_999_999))),
    ("PA", lambda r: f"{r.choice('ABCDEFGHJK')}{r.choice('ABCDEFGHJK')}{r.randint(1_000_000, 9_999_999)}"),
    ("CC", lambda r: str(r.randint(1_000_000, 9_999_999))),
    ("TI", lambda r: f"1{r.randint(100_000_000, 999_999_999)}"),
    ("PE", lambda r: str(r.randint(10**14, 10**15 - 1))),
    ("PT", lambda r: str(r.randint(10_000_000, 99_999_999))),
)
_ETIQUETAS = {
    "CC": ("cédula de ciudadanía No. {p}", "C.C. {n}", "CC {p}", "cédula {n}", "C.C. No. {p}"),
    "CE": ("cédula de extranjería No. {n}", "C.E. {n}", "CE {n}"),
    "PA": ("pasaporte No. {n}", "pasaporte {n}", "PA {n}"),
    "TI": ("tarjeta de identidad No. {p}", "TI {n}"),
    "PE": ("PEP {n}", "permiso especial de permanencia No. {n}"),
    "PT": ("PPT {n}", "permiso por protección temporal No. {n}"),
}
_SIGLA = {"CC": "C.C.", "CE": "C.E.", "PA": "PA", "TI": "TI", "PE": "PEP", "PT": "PPT"}
_TIPO_WEB = {"CC": ("Cédula de ciudadanía", "CC"), "CE": ("Cédula de extranjería",), "PA": ("Pasaporte",),
             "TI": ("Tarjeta de identidad",), "PE": ("PEP", "Permiso especial de permanencia"),
             "PT": ("PPT", "Permiso por protección temporal")}
_JUNTAS = (("Junta Regional de Calificación de Invalidez de Antioquia", "811044203", "05", "05001"),
           ("Junta Regional de Calificación de Invalidez de Bogotá y Cundinamarca", "830106999", "11", "11001"))


def _puntos(numero: str) -> str:
    return con_puntos(numero) if numero.isdigit() else numero


def etiqueta(p: Persona, variante: int) -> str:
    formas = _ETIQUETAS[p.tipo]
    return formas[variante % len(formas)].format(p=_puntos(p.documento), n=p.documento)


def _persona(azar: random.Random, tipo: str, numero: str, apellidos: str | None = None) -> Persona:
    nombres = azar.choice(NOMBRES)
    apellidos = apellidos or " ".join(azar.sample(APELLIDOS, 2))
    ciudad = azar.choice(CIUDADES)
    departamento, municipio = _DIVIPOLA[ciudad]
    usuario = "".join(c for c in f"{nombres.split()[0]}.{apellidos.split()[0]}{numero[-3:]}".lower() if c.isalnum()
                      or c == ".")
    return Persona(numero, tipo, nombres, apellidos, "F" if nombres[-1] == "a" else "M",
                   _ascii(usuario) + "@correo-sintetico.example", celular(azar),
                   f"Carrera {azar.randint(1, 120)} # {azar.randint(1, 99)}-{azar.randint(1, 99)}", departamento,
                   municipio)


def _ascii(texto: str) -> str:
    return texto.translate(str.maketrans("áéíóúñü", "aeiounu"))


def _empresa(azar: random.Random, razon: str) -> Empresa:
    ciudad = azar.choice(CIUDADES)
    departamento, municipio = _DIVIPOLA[ciudad]
    slug = _ascii("".join(c for c in razon.split()[0].lower() if c.isalnum()))
    return Empresa(str(azar.randint(800_000_000, 999_999_999)), razon, f"talento.humano@{slug}-sintetica.example",
                   fijo(azar), f"Calle {azar.randint(1, 99)} # {azar.randint(1, 99)}-"
                   f"{azar.randint(1, 99)}", departamento, municipio)


def _siniestro(azar: random.Random, p: Persona, evento: str) -> Siniestro:
    return Siniestro(str(azar.randint(400_000_000, 2_999_999_999)), p.documento, evento)


def _mal_digitado(numero: str) -> str:
    """El mismo número con un dígito cambiado (como un error de digitación)."""
    i = next(i for i in range(len(numero) // 2, len(numero)) if numero[i].isdigit())
    return numero[:i] + str((int(numero[i]) + 3) % 10) + numero[i + 1:]


def pdf_nativo(lineas: list[str]) -> bytes:
    """PDF de una página con capa de texto (Helvetica, WinAnsi), como el que exporta un procesador de texto."""
    renglones = [r for linea in lineas for r in (textwrap.wrap(linea, 92) or [""])]
    escapar = str.maketrans({"\\": "\\\\", "(": "\\(", ")": "\\)"})
    contenido = "BT\n/F1 11 Tf\n15 TL\n60 740 Td\n" + "".join(f"({r.translate(escapar)}) Tj T*\n" for r in renglones)
    pdf = pikepdf.new()
    fuente = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1,
                                                  BaseFont=pikepdf.Name.Helvetica,
                                                  Encoding=pikepdf.Name.WinAnsiEncoding))
    pagina = pikepdf.Dictionary(Type=pikepdf.Name.Page, MediaBox=[0, 0, 612, 792],
                                Resources=pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=fuente)),
                                Contents=pdf.make_stream((contenido + "ET\n").encode("cp1252")))
    pdf.pages.append(pikepdf.Page(pagina))
    salida = io.BytesIO()
    pdf.save(salida)
    return salida.getvalue()


@dataclass(frozen=True)
class Carta:
    plantilla: str
    asunto: str
    lineas: tuple[str, ...]
    remitente: Persona | Empresa
    correo: str
    verdad: dict[str, str | None]
    impresos: dict[str, str] = field(default_factory=dict)

    @property
    def texto(self) -> str:
        return "\n".join(self.lineas)


_ENCABEZADO = ("Señores", "Aseguradora Sintética de Riesgos Laborales S.A.", "Gerencia de Medicina Laboral", "")


def _evento(tipo: str) -> str:
    return "el accidente de trabajo" if tipo == "accidente" else "la enfermedad laboral"


def carta_afectado(a: Persona, s: Siniestro, variante: int, *, con_siniestro: bool = True) -> Carta:
    referencia = f" del siniestro No. {s.numero}" if con_siniestro else " que me fue reconocido el año pasado"
    lineas = (*_ENCABEZADO, "Asunto: Solicitud de calificación de pérdida de capacidad laboral", "",
              f"Yo, {a.nombre}, identificado(a) con {etiqueta(a, variante)}, solicito la calificación de pérdida "
              f"de capacidad laboral (PCL) por {_evento(s.tipo_evento)}{referencia}.",
              "Agradezco informar el trámite y la fecha de la valoración.", "", "Cordialmente,", "", a.nombre,
              f"{_SIGLA[a.tipo]} {a.documento}")
    return Carta("carta_afectado" + ("" if con_siniestro else "_sin_siniestro"),
                 "Solicitud de calificación de pérdida de capacidad laboral", lineas, a, a.correo,
                 verdad(a, None, "afectado", a.correo, "perdida_capacidad_laboral", s.tipo_evento,
                        siniestro=s.numero if con_siniestro else None))


def carta_empresa(e: Empresa, a: Persona, s: Siniestro, variante: int) -> Carta:
    nit = f"{con_puntos(e.nit)}-{digito_verificacion_nit(e.nit)}" if variante % 2 else e.nit
    lineas = (*_ENCABEZADO, f"Empresa remitente: {e.razon_social}, NIT {nit}, remite como aporte de pruebas la "
              f"historia clínica ocupacional del trabajador {a.nombre}, {etiqueta(a, variante)}, para el siniestro "
              f"No. {s.numero} en proceso de calificación de origen.", "", "Cordialmente,", "Talento Humano")
    return Carta("carta_empresa", f"Aporte de pruebas - siniestro {s.numero}", lineas, e, e.correo,
                 verdad(a, e, "tercero", e.correo, "aporte_pruebas", s.tipo_evento, siniestro=s.numero),
                 {"nit": nit})


def carta_junta(j: Empresa, a: Persona, s: Siniestro, fecha: date, variante: int) -> Carta:
    formato = (fecha_barras, fecha_larga, date.isoformat)[variante % 3]
    lineas = (*_ENCABEZADO, f"La {j.razon_social} remite la constancia de ejecutoria del dictamen de pérdida de "
              f"capacidad laboral de fecha {formato(fecha)}, emitido para el afectado {a.nombre}, "
              f"{etiqueta(a, variante)}, siniestro No. {s.numero}. El dictamen se encuentra en firme.", "",
              "Secretaría de la Junta")
    return Carta("carta_junta", "Constancia de ejecutoria", lineas, j, j.correo,
                 verdad(a, j, "tercero", j.correo, "comunicaciones_juntas", s.tipo_evento, siniestro=s.numero,
                        fecha_dictamen=fecha, constancia=True),
                 {"fecha_dictamen": formato(fecha), "fecha_dictamen_alterada": formato(fecha + timedelta(days=1))})


def carta_apoderado(ap: Persona, a: Persona, s: Siniestro, variante: int) -> Carta:
    lineas = (*_ENCABEZADO, "Asunto: Controversia del dictamen", "",
              f"Yo, {ap.nombre}, identificado con {etiqueta(ap, variante)}, en calidad de apoderado del afectado "
              f"{a.nombre}, identificado con {etiqueta(a, variante + 1)}, presento controversia contra el dictamen "
              f"de calificación de pérdida de capacidad laboral del siniestro No. {s.numero} porque no estamos de "
              "acuerdo con el porcentaje.", "", "Atentamente,", "", ap.nombre, f"{_SIGLA[ap.tipo]} {ap.documento}")
    return Carta("carta_apoderado", "Controversia del dictamen de calificación", lineas, ap, ap.correo,
                 verdad(a, ap, "apoderado", ap.correo, "controversia", s.tipo_evento, siniestro=s.numero))


def carta_familiar(f: Persona, a: Persona, s: Siniestro, variante: int) -> Carta:
    pariente = "madre" if a.genero == "F" else "padre"
    lineas = (*_ENCABEZADO, "Asunto: Solicitud de copia del expediente", "",
              f"Yo, {f.nombre}, identificado(a) con {etiqueta(f, variante)}, en nombre de mi {pariente}, el afectado "
              f"{a.nombre}, con {etiqueta(a, variante)}, solicito copia del expediente de calificación del siniestro "
              f"No. {s.numero}.", "", "Cordialmente,", "", f.nombre)
    return Carta("carta_familiar", "Solicitud de copia del expediente", lineas, f, f.correo,
                 verdad(a, f, "familiar", f.correo, "copias_expediente", s.tipo_evento, siniestro=s.numero))


def _mensaje(id: str, correo: str, asunto: str, cuerpo: str, anexos: list[str] | None = None,
             campos: dict[str, str] | None = None, canal: str = "correo") -> dict:
    return {"canal": canal, "remitente": correo, "asunto": asunto, "cuerpo": cuerpo, "campos": campos or {},
            "anexos": [f"{CARPETA_ANEXOS}/{a}" for a in anexos or []], "id_externo": f"bc-{id}"}


_CUERPO_ANEXO = "Buenos días. Adjunto la comunicación firmada."


def por_correo(id: str, carta: Carta, canal: str) -> SolicitudBanco:
    if canal == "correo_texto":
        return SolicitudBanco(id, canal, "texto", carta.plantilla,
                              _mensaje(id, carta.correo, carta.asunto, carta.texto), carta.verdad,
                              (carta.asunto, carta.texto))
    nombre = f"{id}.pdf"
    return SolicitudBanco(id, canal, "pdf_nativo", carta.plantilla,
                          _mensaje(id, carta.correo, carta.asunto, _CUERPO_ANEXO, [nombre]), carta.verdad,
                          (carta.asunto, _CUERPO_ANEXO, carta.texto),
                          [(nombre, pdf_nativo(list(carta.lineas)), carta.texto)])


def pagina_carta(carta: Carta, semilla: int):
    """La carta impresa en una hoja carta a 300 ppp (como la imprime y escanea quien la envía)."""
    h = Hoja(random.Random(semilla))
    h.y = 320
    for linea in carta.lineas:
        if not linea:
            h.espacio(0.6)
        elif len(linea) > 70:
            h.parrafo(linea, 11)
        else:
            h.linea(linea, 11)
    return h.resultado()


def carta_escaneada(id: str, carta: Carta, escenario: str) -> SolicitudBanco:
    """La carta impresa, escaneada con un escenario del banco de OCR y enviada como único anexo."""
    semilla = _huella(id) % 2**31
    pagina = pagina_carta(carta, semilla)
    e = ESCENARIOS[escenario]
    contenido, extension = codificar([e.aplicar(pagina.imagen, semilla + 1000)], e.formato)
    nombre = f"{id}.{extension}"
    return SolicitudBanco(id, "correo_escaneado", escenario, carta.plantilla,
                          _mensaje(id, carta.correo, carta.asunto, _CUERPO_ANEXO, [nombre]), carta.verdad,
                          (carta.asunto, _CUERPO_ANEXO, pagina.texto), [(nombre, contenido, pagina.texto)],
                          dificultad=("ilegible",) if e.ilegible else ())


CONFIANZA_SILENCIOSA = 0.92
CONFIANZA_DUDOSA = 0.5


def _formas(numero: str) -> list[tuple[str, str]]:
    """(forma impresa, forma con un dígito cambiado), con y sin puntos."""
    nuevo = _mal_digitado(numero)
    pares = [(_puntos(numero), _puntos(nuevo)), (numero, nuevo)]
    return list(dict.fromkeys(pares))


def inyectar(texto: str, pares: list[tuple[str, str]], todas: bool = True) -> str:
    patrones = [(re.compile(r"(?<![\w.])" + r"\s+".join(map(re.escape, a.split())) + r"(?!\w)"), b)
                for a, b in pares]
    if todas:
        for patron, b in patrones:
            texto = patron.sub(b, texto)
        return texto
    hallazgos = [(m.start(), m.end(), b) for patron, b in patrones if (m := patron.search(texto))]
    if not hallazgos:
        return texto
    inicio, fin, b = min(hallazgos)
    return texto[:inicio] + b + texto[fin:]


def _nombre_alterado(nombre: str) -> str:
    """Una letra cambiada en el último apellido (la 'a' leída como 'o', la 'e' como 'c'...)."""
    palabras = nombre.split()
    ultima = palabras[-1]
    i = max(k for k, c in enumerate(ultima) if c.lower() in "aeio")
    cambio = {"a": "o", "e": "c", "i": "l", "o": "a"}[ultima[i].lower()]
    palabras[-1] = ultima[:i] + cambio + ultima[i + 1:]
    return " ".join(palabras)


@dataclass(frozen=True)
class Inyeccion:
    error: str
    pares: tuple[tuple[str, str], ...]
    todas: bool = True
    confianza: float = CONFIANZA_SILENCIOSA


def con_error(id: str, carta: Carta, inyeccion: Inyeccion) -> SolicitudBanco:
    """La carta escaneada y leída con un error de lectura conocido (OCR simulado con el texto alterado)."""
    pagina = pagina_carta(carta, _huella(id) % 2**31)
    imagen = pagina.imagen.convert("L")
    imagen.putpixel((3, 3), _huella(id) % 200)
    salida = io.BytesIO()
    imagen.save(salida, "PNG", dpi=(300, 300))
    nombre = f"{id}.png"
    leido = inyectar(pagina.texto, list(inyeccion.pares), inyeccion.todas)
    if leido == pagina.texto:
        raise ValueError(f"{id}: la inyección no cambió el texto")
    return SolicitudBanco(id, "inyeccion", inyeccion.error, carta.plantilla,
                          _mensaje(id, carta.correo, carta.asunto, _CUERPO_ANEXO, [nombre]), carta.verdad,
                          (carta.asunto, _CUERPO_ANEXO, pagina.texto), [(nombre, salida.getvalue(), leido)],
                          confianza_ocr=inyeccion.confianza)


def por_web(id: str, a: Persona, s: Siniestro, variante: int, *, contacto: bool, digitado: str | None = None,
            remitente: bool = False, con_siniestro: bool = True) -> SolicitudBanco:
    numero = digitado or a.documento
    campos = {"tipo_remitente": "afectado", "tipo_documento": _TIPO_WEB[a.tipo][variante % len(_TIPO_WEB[a.tipo])],
              "numero_documento": _puntos(numero) if variante % 2 else numero, "nombres": a.nombre,
              "correo": a.correo, "telefono": a.telefono}
    if con_siniestro:
        campos["numero_siniestro"] = s.numero
    if contacto:
        campos.update({"direccion": a.direccion, "departamento": _NOMBRE_DEPARTAMENTO[a.departamento],
                       "municipio": next(c for c, (_, m) in _DIVIPOLA.items() if m == a.municipio)})
    if remitente:
        campos.update({"tipo_documento_remitente": campos["tipo_documento"],
                       "numero_documento_remitente": campos["numero_documento"], "nombre_remitente": a.nombre})
    referencia = f" del siniestro No. {s.numero}" if con_siniestro else ""
    campos["descripcion"] = (f"Solicito la calificación de pérdida de capacidad laboral (PCL) por "
                             f"{_evento(s.tipo_evento)}{referencia}.")
    asunto = ("Solicitud de calificación de PCL" + (" - envío corregido" if digitado else "")
              + ("" if con_siniestro else " - sin número de siniestro"))
    plantilla = "web_afectado" + ("" if con_siniestro else "_sin_siniestro") + ("_digitacion" if digitado else "")
    return SolicitudBanco(id, "web", "web", plantilla,
                          _mensaje(id, a.correo, asunto, "", campos=campos, canal="formulario_web"),
                          verdad(a, None, "afectado", a.correo, "perdida_capacidad_laboral", s.tipo_evento,
                                 siniestro=s.numero if con_siniestro else None),
                          (asunto, *(f"{k}: {v}" for k, v in campos.items())),
                          dificultad=("digitacion",) if digitado else ())


@dataclass
class _Registro:
    personas: list[Persona] = field(default_factory=list)
    empresas: list[Empresa] = field(default_factory=list)
    siniestros: list[Siniestro] = field(default_factory=list)

    def persona(self, p: Persona) -> Persona:
        self.personas.append(p)
        return p

    def empresa(self, e: Empresa) -> Empresa:
        if not any(x.nit == e.nit for x in self.empresas):
            self.empresas.append(e)
        return e

    def siniestro(self, s: Siniestro) -> Siniestro:
        self.siniestros.append(s)
        return s


_ESCENARIOS_CARTAS = ("limpio", "ruido_gaussiano_1", "luz_desigual_2", "movimiento_2", "jpeg_3",
                      "color_fondo_seguridad", "fotocopia_2", "resolucion_150")
_RAPIDO = {"web_cc0", "web_pa3", "web_digitacion_cc0", "web_digitacion_ce1", "web_sin_siniestro_digitacion_cc2",
           "texto_afectado_ce1", "texto_empresa1", "texto_junta0", "texto_apoderado0", "pdf_afectado_pe6",
           "pdf_familiar0", "escaneo_afectado_sin_siniestro_cc0__ruido_gaussiano_1",
           "escaneo_apoderado0__movimiento_2",
           "inyeccion_documento_afectado__afectado_sin_siniestro_cc0",
           "inyeccion_documento_afectado__afectado_cc2",
           "inyeccion_documento_afectado_primera__afectado_sin_siniestro_cc4",
           "inyeccion_documento_afectado_dudosa__afectado_sin_siniestro_cc2",
           "inyeccion_documento_remitente__apoderado0", "inyeccion_nombre_afectado__afectado_ce1",
           "inyeccion_fecha_dictamen__junta1", "inyeccion_nit__empresa0", "inyeccion_siniestro__afectado_cc0"}


def _nativas(registro: _Registro, perfil: str) -> list[SolicitudBanco]:
    azar = random.Random(20261207)
    afectados = [registro.persona(_persona(azar, tipo, numero(azar))) for tipo, numero in _NUMEROS]
    siniestros = [registro.siniestro(_siniestro(azar, a, ("accidente", "enfermedad")[i % 2]))
                  for i, a in enumerate(afectados)]
    empresas = [registro.empresa(_empresa(azar, r)) for r in ("Comercializadora Andina Sintética S.A.S.",
                                                               "Construcciones del Río Sintético Ltda.")]
    juntas = [registro.empresa(Empresa(nit, nombre, "secretaria@junta-sintetica.example", "6015550203",
                                       "Calle 50 # 25-36", dep, mun)) for nombre, nit, dep, mun in _JUNTAS]
    apoderados = [registro.persona(_persona(azar, "CC", str(azar.randint(70_000_000, 99_999_999)))) for _ in range(2)]
    familiares = [registro.persona(_persona(azar, "CC", str(azar.randint(1_000_000_000, 1_099_999_999)),
                                            apellidos=afectados[i].apellidos)) for i in (0, 2)]
    fecha = date(2026, 1, 15)
    nombre_afectado = [f"afectado_{a.tipo.lower()}{i}" for i, a in enumerate(afectados)]
    cartas: dict[str, Carta] = {}
    for i, (a, s) in enumerate(zip(afectados, siniestros, strict=True)):
        cartas[nombre_afectado[i]] = carta_afectado(a, s, i)
        cartas[f"afectado_sin_siniestro_{a.tipo.lower()}{i}"] = carta_afectado(a, s, i + 1, con_siniestro=False)
    for i in range(4):
        cartas[f"empresa{i}"] = carta_empresa(empresas[i % 2], afectados[i * 2], siniestros[i * 2], i)
        cartas[f"junta{i}"] = carta_junta(juntas[i % 2], afectados[i * 2 + 1], siniestros[i * 2 + 1],
                                          fecha + timedelta(days=i * 17), i)
    for i in range(2):
        cartas[f"apoderado{i}"] = carta_apoderado(apoderados[i], afectados[i + 4], siniestros[i + 4], i)
        cartas[f"familiar{i}"] = carta_familiar(familiares[i], afectados[(0, 2)[i]], siniestros[(0, 2)[i]], i)

    solicitudes: list[SolicitudBanco] = []
    for i, (a, s) in enumerate(zip(afectados, siniestros, strict=True)):
        tipo = a.tipo.lower()
        solicitudes.append(por_web(f"web_{tipo}{i}", a, s, i, contacto=bool(i % 2), remitente=i % 3 == 0))
        solicitudes.append(por_web(f"web_digitacion_{tipo}{i}", a, s, i, contacto=bool(i % 2),
                                   digitado=_mal_digitado(a.documento), remitente=i % 3 == 0))
        solicitudes.append(por_web(f"web_sin_siniestro_digitacion_{tipo}{i}", a, s, i + 1, contacto=bool(i % 2),
                                   digitado=_mal_digitado(a.documento), remitente=True, con_siniestro=False))
    for k, (nombre, carta) in enumerate(cartas.items()):
        solicitudes.append(por_correo(f"texto_{nombre}", carta, "correo_texto"))
        solicitudes.append(por_correo(f"pdf_{nombre}", carta, "correo_pdf"))
        for escenario in (_ESCENARIOS_CARTAS[k % len(_ESCENARIOS_CARTAS)],
                          _ESCENARIOS_CARTAS[(k + 3) % len(_ESCENARIOS_CARTAS)]):
            solicitudes.append(carta_escaneada(f"escaneo_{nombre}__{escenario}", carta, escenario))
    solicitudes += _con_errores(cartas, afectados, apoderados, familiares, nombre_afectado)
    if perfil == "rapido":
        solicitudes = [s for s in solicitudes if s.id in _RAPIDO]
    return solicitudes


def _con_errores(cartas: dict[str, Carta], afectados: list[Persona], apoderados: list[Persona],
                 familiares: list[Persona], nombre_afectado: list[str]) -> list[SolicitudBanco]:
    salida: list[SolicitudBanco] = []

    def agregar(error: str, nombre: str, inyeccion_pares, **opciones) -> None:
        salida.append(con_error(f"inyeccion_{error}__{nombre}", cartas[nombre],
                                Inyeccion(error, tuple(inyeccion_pares), **opciones)))

    for i, a in enumerate(afectados):
        tipo = a.tipo.lower()
        sin = f"afectado_sin_siniestro_{tipo}{i}"
        agregar("documento_afectado", sin, _formas(a.documento))
        agregar("documento_afectado", nombre_afectado[i], _formas(a.documento))
        agregar("documento_afectado_primera", sin, _formas(a.documento), todas=False)
        agregar("documento_afectado_dudosa", sin, _formas(a.documento), confianza=CONFIANZA_DUDOSA)
        apellido = a.apellidos.split()[-1]
        agregar("nombre_afectado", nombre_afectado[i], [(apellido, _nombre_alterado(apellido))])
        agregar("siniestro", nombre_afectado[i], _formas(cartas[nombre_afectado[i]].verdad["numero_siniestro"]))
    for i in range(2):
        agregar("documento_remitente", f"apoderado{i}", _formas(apoderados[i].documento))
        agregar("documento_remitente", f"familiar{i}", _formas(familiares[i].documento))
    for i in range(4):
        junta = cartas[f"junta{i}"]
        agregar("fecha_dictamen", f"junta{i}",
                [(junta.impresos["fecha_dictamen"], junta.impresos["fecha_dictamen_alterada"])])
        empresa = cartas[f"empresa{i}"]
        nit = empresa.impresos["nit"]
        agregar("nit", f"empresa{i}", [(nit, _mal_digitado(nit))])
        agregar("documento_afectado", f"empresa{i}", _formas(afectados[i * 2].documento))
    return salida


@dataclass(frozen=True)
class _Rol:
    rol: str
    subtipo: str
    asunto: str
    cuerpo: str
    siniestro: bool
    evento: str


_ROLES_BANCO = {
    "solicitud": _Rol("afectado", "perdida_capacidad_laboral",
                      "Solicitud de calificación de pérdida de capacidad laboral", "Adjunto mi solicitud firmada.",
                      True, "accidente"),
    "formulario": _Rol("afectado", "perdida_capacidad_laboral", "Formulario de solicitud de calificación de PCL",
                       "Adjunto el formulario de solicitud de calificación diligenciado.", True, "enfermedad"),
    "dictamen": _Rol("junta", "comunicaciones_juntas", "Comunicación de la junta regional de calificación",
                     "La junta regional remite el dictamen de calificación notificado.", True, "enfermedad"),
    "oficio": _Rol("empresa", "aporte_pruebas", "Aporte de pruebas - certificado de cargos y funciones",
                   "Remitimos como aporte de pruebas el certificado de cargos y funciones.", False, "enfermedad"),
    "remision_fax": _Rol("eps", "aporte_pruebas", "Aporte de pruebas - concepto de rehabilitación",
                         "Remitimos como aporte de pruebas el concepto de rehabilitación.", True, "enfermedad"),
    "historia_clinica": _Rol("ips", "aporte_pruebas", "Aporte de pruebas - historia clínica",
                             "Remitimos como aporte de pruebas la historia clínica.", False, "enfermedad"),
}
_ROLES_BANCO["formulario_manuscrito"] = _ROLES_BANCO["formulario"]
_EPS = Empresa("805001157", "EPS Sintética Salud", "medicina.laboral@eps-sintetica.example", "6015550101",
               "Avenida 68 # 10-20", "11", "11001")
_RAPIDO_ESCANEADO = (("solicitud", "limpio"), ("solicitud", "ruido_gaussiano_1"), ("solicitud", "luz_desigual_2"),
                     ("dictamen", "resolucion_150"), ("remision_fax", "limpio"))
_RAPIDO_MEZCLA = (("solicitud", "movimiento_2"),)


def persona_de_datos(d: Datos) -> Persona:
    departamento, municipio = _DIVIPOLA[d.ciudad]
    return Persona(d.cedula, "CC", d.nombres, d.apellidos, "F" if d.nombres[-1] == "a" else "M", d.correo,
                   celular(random.Random(d.cedula)), "Carrera 45 # 26-85 Apto 302", departamento, municipio)


def _tareas_escaneadas(perfil: str) -> tuple[list[banco_ocr.Tarea], list[banco_ocr.Tarea]]:
    if perfil == "rapido":
        return ([banco_ocr.Tarea((p,), e) for p, e in _RAPIDO_ESCANEADO],
                [banco_ocr.Tarea((p,), e) for p, e in _RAPIDO_MEZCLA])
    tareas = [t for t in banco_ocr.tareas("completo") if len(t.plantillas) == 1 and t.plantillas[0] in _ROLES_BANCO]
    mezclas = [t for t in tareas if t.plantillas[0] == "solicitud" and ESCENARIOS[t.escenario].nivel in (0, 2)]
    return tareas, mezclas


def _escaneada(registro: _Registro, tarea: banco_ocr.Tarea, mezcla: bool) -> SolicitudBanco:
    """La misma página del banco de OCR (misma semilla): persona, números y degradación idénticos."""
    plantilla = tarea.plantillas[0]
    rol = _ROLES_BANCO[plantilla]
    datos = datos_sinteticos(random.Random(tarea.semilla))
    pagina = generar_pagina(plantilla, tarea.semilla)
    if mezcla:
        escenario = ESCENARIOS[tarea.escenario]
        contenido, extension = codificar([escenario.aplicar(pagina.imagen, tarea.semilla + 1007)], escenario.formato)
    else:
        documento = banco_ocr.generar_documento(tarea)
        contenido, extension = documento.contenido, documento.nombre.rsplit(".", 1)[1]
    afectado = registro.persona(persona_de_datos(datos))
    registro.siniestro(Siniestro(datos.siniestro, datos.cedula, rol.evento))
    remitentes = {"afectado": None, "eps": _EPS,
                  "junta": Empresa(datos.nit_entidad, "Junta Regional de Calificación de Invalidez",
                                   "notificaciones@junta-sintetica.example", "6045550142", "Calle 50 # 46-36", "05",
                                   "05001"),
                  "empresa": Empresa(datos.nit, datos.empresa, "talento.humano@empresa-sintetica.example",
                                     "6015550199", "Calle 26 # 68C-61", "11", "11001"),
                  "ips": Empresa(datos.nit_entidad, "IPS Clínica Sintética del Norte",
                                 "historias@ips-sintetica.example", "6015550177", "Calle 127 # 20-30", "11", "11001")}
    remitente = remitentes[rol.rol]
    if remitente is not None:
        registro.empresa(remitente)
    correo = afectado.correo if remitente is None else remitente.correo
    radicado = datos.radicado_entrada if plantilla in ("oficio", "remision_fax") else None
    v = verdad(afectado, remitente, "afectado" if remitente is None else "tercero", correo, rol.subtipo, rol.evento,
               siniestro=datos.siniestro if rol.siniestro else None,
               fecha_dictamen=datos.fechas[-1] if plantilla == "dictamen" else None, radicado=radicado)
    cuerpo = rol.cuerpo
    if mezcla:
        cuerpo = (f"Yo, {afectado.nombre}, identificado(a) con C.C. {con_puntos(afectado.documento)}, adjunto mi "
                  f"solicitud de calificación de pérdida de capacidad laboral del siniestro No. {datos.siniestro}.")
    id = f"{'mezcla' if mezcla else 'escaneo'}_{tarea.escenario}__{plantilla}"
    nombre = f"{id}.{extension}"
    return SolicitudBanco(id, "mezcla" if mezcla else "correo_escaneado", tarea.escenario, plantilla,
                          _mensaje(id, correo, rol.asunto, cuerpo, [nombre]), v, (rol.asunto, cuerpo, pagina.texto),
                          [(nombre, contenido, pagina.texto)],
                          dificultad=("ilegible",) if ESCENARIOS[tarea.escenario].ilegible else ())


def generar(perfil: str = "rapido") -> CorpusCampos:
    """Corpus del perfil: `rapido` (28 solicitudes, 8 páginas con OCR real) o `completo`."""
    if perfil not in PERFILES:
        raise ValueError(f"perfil desconocido: {perfil}")
    registro = _Registro()
    solicitudes = _nativas(registro, perfil)
    tareas, mezclas = _tareas_escaneadas(perfil)
    solicitudes += [_escaneada(registro, t, False) for t in tareas]
    solicitudes += [_escaneada(registro, t, True) for t in mezclas]
    return CorpusCampos(perfil, solicitudes, registro.personas, registro.empresas, registro.siniestros)
