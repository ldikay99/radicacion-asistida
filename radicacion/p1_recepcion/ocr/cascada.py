from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any

from radicacion.p1_recepcion.formatos.aislamiento import MOTIVOS_DE_TIEMPO, LimiteExcedido
from radicacion.p1_recepcion.ocr import campos, diagnostico, disposicion, preprocesamiento
from radicacion.p1_recepcion.ocr.campos import CampoLeido, Ubicado
from radicacion.p1_recepcion.ocr.diagnostico import Diagnostico, Mosaico, Preparada
from radicacion.p1_recepcion.ocr.metricas import (
    UMBRALES,
    Umbrales,
    defecto_irreparable,
    evaluar_ocr,
    evaluar_texto,
    puntaje,
)
from radicacion.puertos import OCR, Caja, LectorRegiones, LineaOCR, OpcionesOCR, PalabraOCR, ResultadoOCR

log = logging.getLogger(__name__)
_RECHAZOS_DE_CONFIANZA = frozenset({"confianza_baja", "palabras_dudosas"})
_RECHAZOS_DE_FORMA = frozenset({"palabras_fuera_de_diccionario", "texto_insuficiente"})
_FILTROS_DE_DEGRADACION = frozenset({"hoja", "mediana", "sin_ruido", "invertir"})
_FILTROS_QUE_QUITAN = frozenset({"hoja", "iluminacion", "sin_color", "sin_reglas"})
_SIN_MEMORIA = ("bad_alloc", "out of memory", "malloc fail")
PRESUPUESTO_PAGINA_S = 90.0
SIN_TRABAJADOR_LIBRE = "sin_trabajador_libre"
MIN_RESTANTE_S = 2.0
MIN_PRIMERA_LECTURA_S = 20.0
MIN_RENGLONES_OMISION = 8
FRACCION_RENGLONES_LEIDOS = 0.5
CONFIANZA_SIN_REINTENTO = 0.88
CONFIANZA_PAGINA_SEGURA = 0.90
ACEPTADA_FRENTE_A_MEJOR = 0.9
MARGEN_RECORTE, ALTO_MINIMO_RECORTE = 0.01, 96
MARGEN_TABLA = 0.01
GIRO_ACOSTADA = 270  # `diagnostico.aplicar` la gira 90° antihorarios; el giro se informa en sentido horario
_NUMERO_DE_DOCUMENTO = re.compile(r"(?<![\d.,])(?:\d{1,3}(?:[.,]\d{3}){2,3}|\d{7,10})(?![\d.,]?\d)")


class Origen(str, Enum):
    NATIVO = "nativo"
    OCR = "ocr"
    OCR_REINTENTO = "ocr_reintento"
    VISION = "vision"


class EstadoPagina(str, Enum):
    ACEPTADA = "aceptada"
    BAJA_CALIDAD = "baja_calidad"
    VACIA = "vacia"


@dataclass
class Intento:
    origen: Origen
    motor: str
    version: str
    confianza: float | None
    rechazo: str | None = None
    filtros: tuple[str, ...] = ()


@dataclass
class RegionDudosa:
    caja: Caja
    texto_ocr: str
    texto_vision: str | None
    legible: bool


@dataclass
class PaginaLeida:
    texto: str
    origen: Origen
    estado: EstadoPagina
    confianza: float | None = None
    motivo: str | None = None
    requiere_revision: bool = False
    intentos: list[Intento] = field(default_factory=list)
    regiones: list[RegionDudosa] = field(default_factory=list)
    campos: list[CampoLeido] = field(default_factory=list)
    tiempo_agotado: bool = False
    giro: int = 0
    disposicion: disposicion.Disposicion = field(default_factory=disposicion.Disposicion)


class Cupo:
    """Cupo de llamadas a visión (por solicitud). Seguro entre hilos."""

    def __init__(self, maximo: int) -> None:
        self.disponibles = max(maximo, 0)
        self._candado = threading.Lock()

    def tomar(self) -> bool:
        with self._candado:
            if self.disponibles <= 0:
                return False
            self.disponibles -= 1
            return True


def en_linea(tiempo_maximo_s: float, funcion: Callable, *argumentos) -> Any:
    """Ejecuta una tarea de imagen en este proceso (sin aislamiento): para pruebas y herramientas."""
    return funcion(*argumentos)


@dataclass
class Motores:
    ocr: OCR
    vision: LectorRegiones | None = None
    preparar: Callable[..., Preparada] = diagnostico.preparar
    mosaicos: Callable[..., tuple[Mosaico, ...]] = diagnostico.mosaicos
    recortar: Callable[..., bytes] = preprocesamiento.recortar
    girar: Callable[..., bytes] = preprocesamiento.girar_contenido
    tarjetas: Callable[..., tuple[diagnostico.Tarjeta, ...]] = diagnostico.tarjetas
    ejecutar: Callable[..., Any] = en_linea
    umbrales: Umbrales = UMBRALES
    max_regiones: int = 3
    cupo_vision: Cupo = field(default_factory=lambda: Cupo(8))
    max_reintentos: int = 2
    presupuesto_s: float = PRESUPUESTO_PAGINA_S
    releer_campos: bool = True
    leer_tarjetas: bool = True


@dataclass
class _Lectura:
    resultado: ResultadoOCR
    imagen: bytes
    mime: str
    filtros: tuple[str, ...]
    origen: Origen
    rechazo: str | None
    giro_previo: int = 0


class _Cascada:
    def __init__(self, imagen: bytes, mime: str, motores: Motores, clave: str | None) -> None:
        self.original, self.mime = imagen, mime
        self.motores, self.clave = motores, clave
        self.limite = time.monotonic() + motores.presupuesto_s
        self.intentos: list[Intento] = []
        self.diagnostico: Diagnostico | None = None
        self.preparacion_fallida = False
        self.excedido: str | None = None
        self.mejor: _Lectura | None = None
        self.giro_buscado = False
        self.giro_previo = 0
        self.disposiciones: list[disposicion.Disposicion] = []

    def restante(self) -> float:
        return self.limite - time.monotonic()

    def tarea(self, funcion: Callable, *argumentos) -> Any:
        return self.motores.ejecutar(max(self.restante(), MIN_RESTANTE_S), funcion, *argumentos)

    def preparar(self, filtros: tuple[str, ...] | None) -> Preparada | None:
        try:
            preparada = self.tarea(self.motores.preparar, self.original, filtros)
        except LimiteExcedido as e:
            log.warning("Preparación de la imagen excedió el proceso aislado (%s)", e)
            self.preparacion_fallida = True
            if str(e) != SIN_TRABAJADOR_LIBRE:
                self.excedido = str(e)
            return None
        except Exception as e:  # noqa: BLE001 - sin preparación la página se lee tal cual
            log.warning("Preparación de la imagen fallida (%s)", type(e).__name__)
            self.preparacion_fallida = True
            return None
        if self.diagnostico is None:
            self.diagnostico = preparada.diagnostico
        return preparada

    def leer(self, imagen: bytes, mime: str, filtros: tuple[str, ...], origen: Origen, renglones: int = 0,
             minimo_s: float = MIN_RESTANTE_S) -> _Lectura:
        opciones = OpcionesOCR(calidad_imagen=origen != Origen.OCR, clave=self.clave,
                               tiempo_maximo_s=max(self.restante(), minimo_s), buscar_giro=not self.giro_buscado,
                               quiza_de_cabeza=not self.giro_buscado and self.diagnostico is not None
                               and self.diagnostico.quiza_de_cabeza)
        resultado = self.motores.ocr.leer_imagen(imagen, mime, opciones)
        # Las variantes salen de la misma imagen: si se lee derecha, no vale buscarles otro giro.
        self.giro_buscado = resultado.giro == 0
        rechazo = evaluar_ocr(resultado, self.motores.umbrales) or _texto_omitido(resultado, renglones)
        self.intentos.append(Intento(origen, resultado.motor, resultado.version, resultado.confianza_media, rechazo,
                                     filtros))
        lectura = _Lectura(resultado, imagen, mime, filtros, origen, rechazo, self.giro_previo)
        if self.mejor is None or _reemplaza(lectura, self.mejor, self.motores.umbrales, estricto=False):
            self.mejor = lectura
        return lectura

    def seguir_derecha(self, giro: int) -> None:
        """Las siguientes variantes parten de la imagen ya girada: se filtran y leen como una página derecha."""
        try:
            self.original = self.tarea(self.motores.girar, self.original, giro)
        except Exception as e:  # noqa: BLE001 - sin el giro no hay más variantes: queda la lectura girada
            log.warning("Giro de la imagen fallido (%s)", type(e).__name__)
            self.preparacion_fallida = True
            return
        self.mime, self.giro_buscado, self.giro_previo = "image/png", True, giro

    def fallo(self, error: Exception, filtros: tuple[str, ...], origen: Origen) -> None:
        self.intentos.append(Intento(origen, "", "", None, f"error:{type(error).__name__}", filtros))


def _reemplaza(nueva: _Lectura, mejor: _Lectura, u: Umbrales, estricto: bool) -> bool:
    nuevo, previo = puntaje(nueva.resultado, u), puntaje(mejor.resultado, u)
    if (_FILTROS_QUE_QUITAN & set(nueva.filtros)) - set(mejor.filtros):
        return nuevo >= previo and _numeros(mejor.resultado) <= _numeros(nueva.resultado)
    if estricto:
        return nueva.rechazo is None and nuevo >= ACEPTADA_FRENTE_A_MEJOR * previo
    return (nuevo, nueva.resultado.confianza_media or 0.0) > (previo, mejor.resultado.confianza_media or 0.0)


def _numeros(resultado: ResultadoOCR) -> set[tuple[str, str]]:
    hallados = set()
    for u in campos.ubicar(resultado):
        valor = campos.normalizar(u.campo, u.texto)
        if u.campo != "numero" and valor is not None and campos.valido(u.campo, valor):
            hallados.add((u.campo, valor))
    return hallados


def leer_pagina(texto_nativo: str, imagen: bytes | None, mime: str | None, motores: Motores,
                mixta: bool = False, clave: str | None = None, vision_directa: bool = False) -> PaginaLeida:
    """Texto final de una página con su origen, confianza y estado. Propaga el error del OCR si no hay respaldo."""
    nativo = texto_nativo.strip()
    if imagen is None:
        estado = EstadoPagina.ACEPTADA if nativo else EstadoPagina.VACIA
        return PaginaLeida(texto_nativo if nativo else "", Origen.NATIVO, estado)
    if nativo and not mixta and evaluar_texto(nativo, motores.umbrales) is None:
        return PaginaLeida(texto_nativo, Origen.NATIVO, EstadoPagina.ACEPTADA)
    c = _Cascada(imagen, mime or "image/png", motores, clave)
    preparada = c.preparar(None)
    if c.excedido is not None:
        tiempo = c.excedido in MOTIVOS_DE_TIEMPO
        if nativo:
            return PaginaLeida(texto_nativo, Origen.NATIVO, EstadoPagina.BAJA_CALIDAD, motivo=c.excedido,
                               requiere_revision=True, tiempo_agotado=tiempo)
        return PaginaLeida("", Origen.OCR, EstadoPagina.BAJA_CALIDAD, motivo=c.excedido, requiere_revision=True,
                           tiempo_agotado=tiempo)
    if preparada is not None and preparada.diagnostico.en_blanco and not vision_directa:
        if nativo:
            return PaginaLeida(texto_nativo, Origen.NATIVO, EstadoPagina.ACEPTADA)
        return PaginaLeida("", Origen.OCR, EstadoPagina.VACIA, motivo="en_blanco")
    primera, mime_primera, filtros = imagen, c.mime, ()
    renglones = preparada.renglones if preparada is not None else 0
    if preparada is not None and preparada.imagen is not None:
        primera, mime_primera, filtros = preparada.imagen, "image/png", preparada.filtros
    try:
        lectura = c.leer(primera, mime_primera, filtros, Origen.OCR, renglones, MIN_PRIMERA_LECTURA_S)
    except Exception as e:
        lectura = None
        if nativo:
            log.warning("OCR no disponible para una página con capa nativa (%s)", type(e).__name__)
            return PaginaLeida(texto_nativo, Origen.NATIVO, EstadoPagina.BAJA_CALIDAD, motivo="ocr_no_disponible",
                               tiempo_agotado=tiempo_agotado(e))
        c.fallo(e, filtros, Origen.OCR)
        if _rescatable(e):
            log.warning("OCR fallido; se intenta con otra variante de la imagen (%s)", type(e).__name__)
            _reintentar(c, filtros)
        elif filtros:
            log.warning("OCR fallido con la imagen filtrada; se intenta la original (%s)", type(e).__name__)
            try:
                lectura = c.leer(imagen, c.mime, (), Origen.OCR_REINTENTO, renglones, MIN_PRIMERA_LECTURA_S)
            except Exception:  # noqa: BLE001 - se propaga el error de la primera lectura
                raise e from None
        if c.mejor is None:
            raise
    nada_que_leer = preparada is not None and not renglones and c.mejor.rechazo == "texto_insuficiente"
    if lectura is not None and not nada_que_leer and _vale_reintentar(lectura, motores.umbrales):
        if lectura.resultado.giro:
            c.seguir_derecha(lectura.resultado.giro)
        _reintentar(c, c.mejor.filtros)
    pagina, mejor = _final(c, nativo)
    if motores.releer_campos and mejor.resultado.palabras:
        _releer_campos(c, pagina, mejor)
    if motores.leer_tarjetas and c.diagnostico is not None and c.diagnostico.tarjetas:
        _leer_tarjetas(c, pagina, mejor)
    pagina.disposicion = _disposicion(c, pagina, mejor)
    if vision_directa and motores.vision is not None:
        _leer_completa_con_vision(pagina, mejor.imagen, motores)
    elif pagina.motivo in _RECHAZOS_DE_CONFIANZA and motores.vision is not None and mejor.resultado.texto.strip() \
            and not mejor.resultado.giro:
        _revisar_regiones(c, pagina, mejor.resultado, mejor.imagen)
    return pagina


def _texto_omitido(resultado: ResultadoOCR, renglones: int) -> str | None:
    if renglones < MIN_RENGLONES_OMISION:
        return None
    leidas = sum(1 for linea in resultado.lineas if len(linea.texto.strip()) >= 3)
    return "texto_omitido" if leidas < FRACCION_RENGLONES_LEIDOS * renglones else None


def _vale_reintentar(lectura: _Lectura, u: Umbrales) -> bool:
    if lectura.rechazo is None or defecto_irreparable(lectura.resultado, u) is not None:
        return False
    confianza = lectura.resultado.confianza_media or 0.0
    return not (lectura.rechazo in _RECHAZOS_DE_FORMA and confianza >= CONFIANZA_SIN_REINTENTO)


def _reintentar(c: _Cascada, aplicados: tuple[str, ...]) -> None:
    probados: set[tuple[str, ...]] = {aplicados}
    textos = [c.mejor.resultado.texto] if c.mejor is not None else []
    for _ in range(max(c.motores.max_reintentos, 0)):
        if c.preparacion_fallida or c.restante() < MIN_RESTANTE_S:
            return
        base = c.mejor.filtros if c.mejor is not None else aplicados
        filtros = next((f for f in (tuple(sorted(set(base) | {n}, key=diagnostico.FILTROS.index))
                                    for n in diagnostico.variantes(c.diagnostico, base))
                        if f not in probados), None)
        if filtros is None:
            return
        probados.add(filtros)
        preparada = c.preparar(filtros)
        if preparada is None:
            return
        imagen = preparada.imagen if preparada.imagen is not None else c.original
        mime = "image/png" if preparada.imagen is not None else c.mime
        try:
            lectura = c.leer(imagen, mime, preparada.filtros, Origen.OCR_REINTENTO, preparada.renglones)
        except Exception as e:  # noqa: BLE001 - un reintento fallido conserva la mejor lectura
            log.warning("Reintento de OCR fallido (%s)", type(e).__name__)
            c.fallo(e, filtros, Origen.OCR_REINTENTO)
            if not _rescatable(e):
                return
            continue
        if any(lectura.resultado.texto == otra for otra in textos):
            return
        textos.append(lectura.resultado.texto)
        if lectura.rechazo is None:
            if c.mejor is not lectura and _reemplaza(lectura, c.mejor, c.motores.umbrales, estricto=True):
                c.mejor = lectura
            return


def tiempo_agotado(error: BaseException) -> bool:
    if isinstance(error, TimeoutError):
        return True
    if isinstance(error, LimiteExcedido):
        return str(error) in MOTIVOS_DE_TIEMPO
    if "DeadlineExceeded" in {c.__name__ for c in type(error).__mro__}:
        return True
    return type(error) is RuntimeError and "timeout" in str(error).casefold()


def _rescatable(error: Exception) -> bool:
    if tiempo_agotado(error) or isinstance(error, MemoryError):
        return True
    if "TesseractError" in {c.__name__ for c in type(error).__mro__}:
        mensaje = str(getattr(error, "message", "")).casefold()
        return getattr(error, "status", None) == -9 or any(m in mensaje for m in _SIN_MEMORIA)
    return False


def _final(c: _Cascada, nativo: str) -> tuple[PaginaLeida, _Lectura]:
    u = c.motores.umbrales
    mejor = c.mejor
    resultado = mejor.resultado
    if mejor.rechazo is None:
        return PaginaLeida(resultado.texto, mejor.origen, EstadoPagina.ACEPTADA, resultado.confianza_media,
                           intentos=c.intentos, giro=_giro_total(mejor)), mejor
    irreparable = defecto_irreparable(resultado, u)
    baja = (irreparable is not None or mejor.rechazo not in _RECHAZOS_DE_CONFIANZA
            or (resultado.confianza_media is not None and resultado.confianza_media < u.confianza_pagina_dudosa))
    pagina = PaginaLeida(resultado.texto if resultado.texto.strip() else nativo, mejor.origen,
                         EstadoPagina.BAJA_CALIDAD if baja else EstadoPagina.ACEPTADA, resultado.confianza_media,
                         motivo=irreparable or mejor.rechazo, requiere_revision=True, intentos=c.intentos,
                         giro=_giro_total(mejor))
    return pagina, mejor


def _giro_total(lectura: _Lectura) -> int:
    return (lectura.giro_previo + lectura.resultado.giro + (GIRO_ACOSTADA if "acostada" in lectura.filtros else 0)) % 360


def _reemplazar(texto: str, viejo: str, nuevo: str) -> str:
    """Reemplaza la primera aparición de `viejo` como token completo (no dentro de otro número o palabra)."""
    patron = re.compile(r"(?<![0-9A-Za-z])" + re.escape(viejo) + r"(?![0-9A-Za-z])")
    return patron.sub(lambda m: nuevo, texto, count=1)


def _releer_campos(c: _Cascada, pagina: PaginaLeida, mejor: _Lectura) -> None:
    dudosa = (mejor.rechazo is not None or len(c.intentos) > 1 or bool(_FILTROS_DE_DEGRADACION & set(mejor.filtros))
              or (mejor.resultado.confianza_media or 0.0) < CONFIANZA_PAGINA_SEGURA)
    todos = campos.ubicar(mejor.resultado)
    for u in todos:
        if u.campo == "fecha" and campos.punto_de_fecha(u.texto) != u.texto:
            pagina.texto = _reemplazar(pagina.texto, u.texto, campos.punto_de_fecha(u.texto))
    ubicados = [u for u in todos if campos.necesita_relectura(u, dudosa)]
    if not ubicados:
        return
    lecturas = _lecturas_de_campos(c, mejor, ubicados)
    if lecturas is None:
        _sin_relectura(pagina, ubicados)
        return
    for u in ubicados:
        campo = CampoLeido(u.campo, u.texto, u.caja, tuple(lecturas[id(u)]))
        campos.votar(campo)
        pagina.campos.append(campo)
        if campo.estado == "corregido":
            pagina.texto = _reemplazar(pagina.texto, u.texto, campo.texto_final)
            if pagina.origen != Origen.VISION:
                pagina.origen = Origen.OCR_REINTENTO
        elif campo.estado in ("propuesto", "dudoso") and campo.campo != "numero":
            pagina.requiere_revision = True
            pagina.motivo = pagina.motivo or f"campo_{campo.estado}"
            if campo.estado == "dudoso":
                _campo_a_vision(c, pagina, campo, mejor)
    revisar = sum(1 for f in pagina.campos if f.estado in ("propuesto", "dudoso") and f.campo != "numero")
    pagina.intentos.append(Intento(Origen.OCR_REINTENTO, mejor.resultado.motor, mejor.resultado.version, None,
                                   f"campos_en_revision:{revisar}" if revisar else None, ("campos",)))


def _sin_relectura(pagina: PaginaLeida, ubicados: list[Ubicado]) -> None:
    for u in ubicados:
        if u.campo == "numero":
            continue
        valor = campos.normalizar(u.campo, u.texto)
        if u.confianza < campos.CONFIANZA_SEGURA or valor is None or not campos.valido(u.campo, valor):
            pagina.campos.append(CampoLeido(u.campo, u.texto, u.caja))
            pagina.requiere_revision = True
            pagina.motivo = pagina.motivo or "campo_dudoso"


def _lecturas_de_campos(c: _Cascada, mejor: _Lectura, ubicados: list[Ubicado]) -> dict[int, list[str]] | None:
    if c.restante() < MIN_RESTANTE_S:
        return None
    cajas = tuple(u.caja_de_lectura() for u in ubicados)
    try:
        mosaicos = c.tarea(c.motores.mosaicos, mejor.imagen, cajas, campos.VARIANTES, mejor.resultado.giro)
    except Exception as e:  # noqa: BLE001 - la relectura es opcional: se conserva la lectura de la página
        log.warning("Recortes de campos fallidos (%s)", type(e).__name__)
        return None
    lecturas: dict[int, list[str]] = {id(u): [] for u in ubicados}
    leidas = 0
    for mosaico in mosaicos:
        if c.restante() < MIN_RESTANTE_S or (leidas and all(
                campos.decidido(u.campo, u.texto, lecturas[id(u)]) for u in ubicados)):
            break
        try:
            resultado = c.motores.ocr.leer_imagen(mosaico.imagen, "image/png", OpcionesOCR(
                clave=c.clave, modo="bloque", caracteres=campos.DIGITOS, tiempo_maximo_s=c.restante()))
        except Exception as e:  # noqa: BLE001 - la relectura es opcional: se conserva la lectura de la página
            log.warning("Relectura de campos fallida (%s)", type(e).__name__)
            if not _rescatable(e):
                break
            continue
        leidas += 1
        for u, texto in zip(ubicados, _textos_por_franja(resultado, mosaico.franjas)):
            lecturas[id(u)].append(u.lectura(texto))
    return lecturas if leidas else None


def _textos_por_franja(resultado: ResultadoOCR, franjas: tuple[tuple[float, float], ...]) -> list[str]:
    textos: list[list[str]] = [[] for _ in franjas]
    for palabra in resultado.palabras:
        if palabra.caja is None:
            continue
        centro = (palabra.caja[1] + palabra.caja[3]) / 2
        for i, (y0, y1) in enumerate(franjas):
            if y0 <= centro <= y1:
                textos[i].append(palabra.texto)
                break
    return [" ".join(t) for t in textos]


def _campo_a_vision(c: _Cascada, pagina: PaginaLeida, campo: CampoLeido, mejor: _Lectura) -> None:
    motores = c.motores
    if motores.vision is None or not motores.cupo_vision.tomar():
        pagina.regiones.append(RegionDudosa(campo.caja, campo.texto_ocr, None, False))
        return
    try:
        recorte = c.tarea(motores.recortar, mejor.imagen, campo.caja, MARGEN_RECORTE, ALTO_MINIMO_RECORTE,
                          mejor.resultado.giro)
    except Exception as e:  # noqa: BLE001 - recorte fallido: el campo queda dudoso para el radicador
        log.warning("Recorte de campo fallido (%s)", type(e).__name__)
        return
    lectura = _leer_con_vision(recorte, motores, pagina)
    propuesta = lectura.texto.strip() if lectura else None
    legible = bool(lectura and lectura.legible)
    pagina.regiones.append(RegionDudosa(campo.caja, campo.texto_ocr, propuesta, legible))
    valor = campos.normalizar(campo.campo, propuesta) if legible and propuesta else None
    if not valor or not campos.valido(campo.campo, valor):
        return
    campo.propuesta = propuesta
    original = campos.normalizar(campo.campo, campo.texto_ocr)
    if original is None or not campos.valido(campo.campo, original):
        pagina.texto = _reemplazar(pagina.texto, campo.texto_ocr, propuesta)
        pagina.origen = Origen.VISION


def _leer_tarjetas(c: _Cascada, pagina: PaginaLeida, mejor: _Lectura) -> None:
    """Cédula fotografiada o fotocopiada: cada tarjeta se lee en variantes hasta que dos coinciden en un número, y el
    texto de la que lo trae se agrega al de la página; sin coincidencia no se agrega nada (puede no ser una cédula)."""
    if c.restante() < MIN_RESTANTE_S:
        return
    try:
        recortadas = c.tarea(c.motores.tarjetas, mejor.imagen, mejor.resultado.giro)
    except Exception as e:  # noqa: BLE001 - la lectura de la tarjeta es una ayuda: queda la de la página
        log.warning("Recorte de tarjetas fallido (%s)", type(e).__name__)
        return
    textos = [texto for tarjeta in recortadas if (texto := _leer_tarjeta(c, pagina, tarjeta))]
    if textos:
        pagina.texto = "\n\n".join([pagina.texto.rstrip(), *textos]).strip()


def _leer_tarjeta(c: _Cascada, pagina: PaginaLeida, tarjeta: diagnostico.Tarjeta) -> str:
    leidos: list[tuple[str, set[str]]] = []
    for k, imagen in enumerate(tarjeta.variantes):
        if c.restante() < MIN_RESTANTE_S:
            break
        # Dispersa, la primera halla los valores sueltos (sexo, RH, estatura) que la lectura por bloques descarta.
        try:
            resultado = c.motores.ocr.leer_imagen(imagen, "image/png", OpcionesOCR(
                clave=c.clave, modo="disperso" if k == 0 else "pagina", buscar_giro=False,
                tiempo_maximo_s=c.restante()))
        except Exception as e:  # noqa: BLE001 - la lectura de la tarjeta es una ayuda: queda la de la página
            log.warning("Lectura de tarjeta fallida (%s)", type(e).__name__)
            break
        pagina.intentos.append(Intento(Origen.OCR_REINTENTO, resultado.motor, resultado.version,
                                       resultado.confianza_media, None, ("tarjeta",)))
        if tarjeta.caja is not None:
            c.disposiciones.append(disposicion.desplazar(disposicion.analizar(resultado), tarjeta.caja))
        numeros = {re.sub(r"\D", "", n) for n in _NUMERO_DE_DOCUMENTO.findall(resultado.texto)}
        for texto, anteriores in leidos:
            if numeros & anteriores:
                return texto
        leidos.append((resultado.texto.strip(), numeros))
    return ""


def _disposicion(c: _Cascada, pagina: PaginaLeida, mejor: _Lectura) -> disposicion.Disposicion:
    try:
        leida = disposicion.combinar(disposicion.analizar(mejor.resultado), *c.disposiciones)
        if leida.tablas:
            leida = replace(leida, tablas=tuple(_tabla_dispersa(c, t, mejor) for t in leida.tablas))
    except Exception as e:  # noqa: BLE001 - la disposición es una ayuda: sin ella queda el texto de la página
        log.warning("Disposición de la página fallida (%s)", type(e).__name__)
        return disposicion.Disposicion()
    corregidos = [(f.texto_ocr, f.texto_final) for f in pagina.campos if f.estado == "corregido" and f.texto_final]
    if not corregidos:
        return leida
    pares = []
    for par in leida.pares:
        valor = par.valor
        for viejo, nuevo in corregidos:
            valor = _reemplazar(valor, viejo, nuevo)
        pares.append(replace(par, valor=valor))
    return replace(leida, pares=tuple(pares))


def _tabla_dispersa(c: _Cascada, tabla: disposicion.Tabla, mejor: _Lectura) -> disposicion.Tabla:
    if c.restante() < MIN_RESTANTE_S:
        return tabla
    franja = (0.0, max(tabla.caja[1] - MARGEN_TABLA, 0.0), 1.0, min(tabla.caja[3] + MARGEN_TABLA, 1.0))
    try:
        recorte = c.tarea(c.motores.recortar, mejor.imagen, franja, 0.0, ALTO_MINIMO_RECORTE, mejor.resultado.giro)
        resultado = c.motores.ocr.leer_imagen(recorte, "image/png", OpcionesOCR(
            clave=c.clave, modo="disperso", buscar_giro=False, tiempo_maximo_s=c.restante()))
    except Exception as e:  # noqa: BLE001 - queda la tabla de la lectura de la página
        log.warning("Relectura de tabla fallida (%s)", type(e).__name__)
        return tabla
    c.intentos.append(Intento(Origen.OCR_REINTENTO, resultado.motor, resultado.version, resultado.confianza_media,
                              None, ("tabla",)))
    otras = disposicion.desplazar(disposicion.analizar(resultado), franja).tablas
    mejor_tabla = max(otras, key=_celdas, default=tabla)
    return mejor_tabla if _celdas(mejor_tabla) > _celdas(tabla) else tabla


def _celdas(tabla: disposicion.Tabla) -> int:
    return sum(fila.count(" | ") + 1 for fila in tabla.filas)


def lineas_dudosas(resultado: ResultadoOCR, u: Umbrales, maximo: int) -> list[LineaOCR]:
    dudosas = [linea for linea in resultado.lineas
               if linea.caja is not None and linea.texto.strip() and linea.confianza < u.min_confianza]
    dudosas.sort(key=lambda linea: (not any(c.isdigit() for c in linea.texto), linea.confianza))
    return dudosas[:max(maximo, 0)]


def _leer_con_vision(recorte: bytes, motores: Motores, pagina: PaginaLeida):
    try:
        lectura = motores.vision.leer_region(recorte, "image/png")
    except Exception as e:  # noqa: BLE001 - la segunda opinión es opcional
        log.warning("Lectura de región fallida (%s)", type(e).__name__)
        return None
    pagina.intentos.append(Intento(Origen.VISION, lectura.motor, lectura.version, None,
                                   None if lectura.legible else "ilegible"))
    return lectura


def _revisar_regiones(c: _Cascada, pagina: PaginaLeida, resultado: ResultadoOCR, imagen: bytes) -> None:
    motores = c.motores
    for linea in lineas_dudosas(resultado, motores.umbrales, motores.max_regiones):
        if not motores.cupo_vision.tomar():
            return
        try:
            recorte = c.tarea(motores.recortar, imagen, linea.caja)
        except Exception as e:  # noqa: BLE001 - recorte fallido: se omite la región
            log.warning("Recorte de región fallido (%s)", type(e).__name__)
            continue
        lectura = _leer_con_vision(recorte, motores, pagina)
        propuesta = lectura.texto.strip() if lectura else None
        pagina.regiones.append(RegionDudosa(linea.caja, linea.texto, propuesta, bool(lectura and lectura.legible)))
        if lectura and lectura.legible and propuesta and propuesta != linea.texto.strip() \
                and linea.texto in pagina.texto and not _tiene_campo_valido(linea.texto):
            pagina.texto = pagina.texto.replace(linea.texto, propuesta, 1)
            pagina.origen = Origen.VISION
            pagina.requiere_revision = True


def _tiene_campo_valido(texto: str) -> bool:
    """La línea tiene un campo crítico que ya pasa su validador: visión no la reemplaza."""
    palabras = tuple(PalabraOCR(p, 1.0, (0.0, 0.0, 1.0, 1.0)) for p in texto.split())
    resultado = ResultadoOCR(texto, "", palabras=palabras, lineas=(LineaOCR(" ".join(texto.split()), 1.0, None),))
    for u in campos.ubicar(resultado):
        valor = campos.normalizar(u.campo, u.texto)
        if u.campo != "numero" and valor is not None and campos.valido(u.campo, valor):
            return True
    return False


def _leer_completa_con_vision(pagina: PaginaLeida, imagen: bytes, motores: Motores) -> None:
    """Región de baja resolución (foto pegada): la lectura de visión reemplaza al OCR, siempre para revisión."""
    if not motores.cupo_vision.tomar():
        return
    lectura = _leer_con_vision(imagen, motores, pagina)
    propuesta = lectura.texto.strip() if lectura else None
    pagina.regiones.append(RegionDudosa((0.0, 0.0, 1.0, 1.0), pagina.texto, propuesta, bool(lectura and lectura.legible)))
    pagina.requiere_revision = True
    if lectura and lectura.legible and propuesta and propuesta != pagina.texto.strip():
        pagina.texto = propuesta
        pagina.origen = Origen.VISION
