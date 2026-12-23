"""Cascada por página: nativo, diagnóstico, OCR, reintentos dirigidos, campos críticos, visión y estado final."""
from __future__ import annotations

import shutil
import time

import pytest

from radicacion.adaptadores.ocr_simulado import resultado_sintetico
from radicacion.p1_recepcion.ocr.cascada import Cupo, EstadoPagina, Motores, Origen, leer_pagina
from radicacion.p1_recepcion.ocr.diagnostico import Diagnostico, Mosaico, Preparada
from radicacion.puertos import LecturaRegion, OpcionesOCR, ResultadoOCR

NATIVO = "La Junta Regional remite la constancia de ejecutoria del dictamen de pérdida de capacidad laboral."
LEIDO = "Dictamen de calificación del trabajador con cédula 1.000.234.567 y fecha 15/01/2026."


class OCRGuion:
    """Devuelve los resultados en orden; registra las opciones de cada llamada."""

    def __init__(self, *resultados: ResultadoOCR) -> None:
        self.resultados = list(resultados)
        self.llamadas: list[tuple[bytes, OpcionesOCR]] = []

    def leer_imagen(self, contenido: bytes, mime: str, opciones: OpcionesOCR | None = None) -> ResultadoOCR:
        self.llamadas.append((contenido, opciones))
        return self.resultados.pop(0)


class VisionFalsa:
    def __init__(self, texto: str, legible: bool = True) -> None:
        self.texto = texto
        self.legible = legible
        self.recortes: list[bytes] = []

    def leer_region(self, contenido: bytes, mime: str) -> LecturaRegion:
        self.recortes.append(contenido)
        return LecturaRegion(self.texto, self.legible, "vision-falsa", "1")


def diagnostico(**cambios) -> Diagnostico:
    """Página con contraste medio: el único reintento con evidencia es normalizar la iluminación."""
    base = dict(ancho=2000, alto=2600, tinta=0.03, en_blanco=False, invertida=False, altura_x=20.0, ruido=0.5,
                impulsivo=0.0, contraste=0.6, fondo_irregular=0.1, color=0.0, reglas=0, hoja=None)
    return Diagnostico(**{**base, **cambios})


class Preparador:
    """Primera llamada (filtros None): la imagen va tal cual. Reintentos: `PREPROCESADA`."""

    def __init__(self, d: Diagnostico | None = None, error: Exception | None = None) -> None:
        self.d = d or diagnostico()
        self.error = error
        self.llamadas: list[tuple[str, ...] | None] = []

    def __call__(self, contenido: bytes, filtros=None) -> Preparada:
        self.llamadas.append(filtros)
        if self.error is not None:
            raise self.error
        if filtros is None:
            return Preparada(None, self.d, ())
        return Preparada(b"PREPROCESADA", self.d, tuple(filtros))


def mosaicos(contenido, cajas, variantes, giro=0):
    return tuple(Mosaico(f"MOSAICO:{v}".encode(), tuple((i / len(cajas), (i + 1) / len(cajas))
                                                         for i in range(len(cajas)))) for v in variantes)


def motores(ocr, vision=None, cupo: int = 8, preparador: Preparador | None = None, **otros) -> Motores:
    return Motores(ocr, vision, preparar=preparador or Preparador(),
                   recortar=lambda imagen, caja, *otros: b"RECORTE:" + imagen, cupo_vision=Cupo(cupo),
                   **{"releer_campos": False, "mosaicos": mosaicos, **otros})


def test_nativo_bueno_no_llama_al_ocr():
    ocr = OCRGuion()
    pagina = leer_pagina(NATIVO, b"IMAGEN", "image/png", motores(ocr))
    assert (pagina.origen, pagina.estado, pagina.texto) == (Origen.NATIVO, EstadoPagina.ACEPTADA, NATIVO)
    assert ocr.llamadas == []


def test_sin_imagen_ni_texto_es_vacia():
    assert leer_pagina("  ", None, None, motores(OCRGuion())).estado == EstadoPagina.VACIA


def test_pagina_sin_texto_llama_al_ocr():
    ocr = OCRGuion(resultado_sintetico(LEIDO, 0.93))
    pagina = leer_pagina("", b"IMAGEN", "image/png", motores(ocr), clave="sha:1")
    assert (pagina.origen, pagina.estado, pagina.confianza) == (Origen.OCR, EstadoPagina.ACEPTADA, 0.93)
    [(contenido, opciones)] = ocr.llamadas
    assert (contenido, opciones.clave, opciones.modo, opciones.calidad_imagen) == (b"IMAGEN", "sha:1", "pagina", False)
    assert 0 < opciones.tiempo_maximo_s <= Motores(ocr).presupuesto_s


def test_pagina_girada_por_el_motor_conserva_el_giro():
    from dataclasses import replace

    girada = replace(resultado_sintetico(LEIDO, 0.93), giro=270)
    assert leer_pagina("", b"IMAGEN", "image/png", motores(OCRGuion(girada))).giro == 270
    assert leer_pagina(NATIVO, b"IMAGEN", "image/png", motores(OCRGuion())).giro == 0


def test_pagina_girada_y_mal_leida_se_reintenta_ya_derecha():
    from dataclasses import replace

    ocr = OCRGuion(replace(resultado_sintetico(LEIDO, 0.6), giro=180), resultado_sintetico(LEIDO + " ", 0.9))
    originales = []

    class Anotador(Preparador):
        def __call__(self, contenido, filtros=None):
            originales.append(contenido)
            return super().__call__(contenido, filtros)

    pagina = leer_pagina("", b"IMAGEN", "image/png", motores(
        ocr, preparador=Anotador(), girar=lambda contenido, giro: f"GIRADA{giro}".encode()))
    assert originales == [b"IMAGEN", b"GIRADA180"] and not ocr.llamadas[1][1].buscar_giro
    assert (pagina.confianza, pagina.giro, pagina.estado) == (0.9, 180, EstadoPagina.ACEPTADA)


def test_pagina_acostada_informa_el_giro_y_pide_comparar_los_sentidos():
    class Acostada(Preparador):
        def __call__(self, contenido, filtros=None):
            return Preparada(b"FILTRADA", self.d, ("acostada",))

    ocr = OCRGuion(resultado_sintetico(LEIDO, 0.93))
    d = diagnostico(acostada=True, quiza_de_cabeza=True)
    assert leer_pagina("", b"IMAGEN", "image/png", motores(ocr, preparador=Acostada(d))).giro == 270
    assert ocr.llamadas[0][1].quiza_de_cabeza


def test_pagina_mixta_pasa_por_ocr_aunque_el_nativo_sea_bueno():
    ocr = OCRGuion(resultado_sintetico(NATIVO + "\n" + LEIDO, 0.9))
    pagina = leer_pagina(NATIVO, b"IMAGEN", "image/png", motores(ocr), mixta=True)
    assert pagina.origen == Origen.OCR and LEIDO in pagina.texto


def test_baja_confianza_reintenta_con_el_filtro_que_respalda_el_diagnostico():
    ocr = OCRGuion(resultado_sintetico(LEIDO, 0.6), resultado_sintetico(LEIDO + " ", 0.9))
    preparador = Preparador()
    pagina = leer_pagina("", b"IMAGEN", "image/png", motores(ocr, preparador=preparador))
    assert (pagina.origen, pagina.estado, pagina.confianza) == (Origen.OCR_REINTENTO, EstadoPagina.ACEPTADA, 0.9)
    assert [c for c, _ in ocr.llamadas] == [b"IMAGEN", b"PREPROCESADA"]
    assert ocr.llamadas[1][1].calidad_imagen and preparador.llamadas == [None, ("iluminacion",)]
    assert [(i.rechazo, i.filtros) for i in pagina.intentos] == [("confianza_baja", ()), (None, ("iluminacion",))]


def test_primera_lectura_con_los_filtros_del_diagnostico():
    class ConFiltros(Preparador):
        def __call__(self, contenido, filtros=None):
            self.llamadas.append(filtros)
            return Preparada(b"FILTRADA", self.d, ("mediana",) if filtros is None else tuple(filtros))

    ocr = OCRGuion(resultado_sintetico(LEIDO, 0.93))
    pagina = leer_pagina("", b"IMAGEN", "image/jpeg", motores(ocr, preparador=ConFiltros()))
    assert ocr.llamadas[0][0] == b"FILTRADA" and pagina.intentos[0].filtros == ("mediana",)


def test_pagina_en_blanco_no_llama_al_ocr():
    ocr = OCRGuion()
    blanca = Preparador(diagnostico(en_blanco=True))
    pagina = leer_pagina("", b"IMAGEN", "image/png", motores(ocr, preparador=blanca))
    assert (pagina.estado, pagina.motivo, pagina.texto) == (EstadoPagina.VACIA, "en_blanco", "") and not ocr.llamadas
    mixta = leer_pagina(NATIVO, b"IMAGEN", "image/png", motores(ocr, preparador=blanca), mixta=True)
    assert (mixta.origen, mixta.texto) == (Origen.NATIVO, NATIVO) and not ocr.llamadas


def test_lectura_con_pocos_renglones_frente_a_la_imagen_es_texto_omitido():
    class ConRenglones(Preparador):
        def __call__(self, contenido, filtros=None):
            self.llamadas.append(filtros)
            return Preparada(None if filtros is None else b"PREPROCESADA", self.d, tuple(filtros or ()), 20)

    ocr = OCRGuion(resultado_sintetico(LEIDO, 0.95), resultado_sintetico(LEIDO + " ", 0.95))
    pagina = leer_pagina("", b"IMAGEN", "image/png", motores(ocr, preparador=ConRenglones()))
    assert (pagina.estado, pagina.motivo) == (EstadoPagina.BAJA_CALIDAD, "texto_omitido") and pagina.requiere_revision
    assert len(ocr.llamadas) == 2


def test_sin_evidencia_no_hay_reintentos_inutiles():
    ocr = OCRGuion(resultado_sintetico(LEIDO, 0.6))
    limpio = Preparador(diagnostico(contraste=0.95, fondo_irregular=0.01))
    pagina = leer_pagina("", b"IMAGEN", "image/png", motores(ocr, preparador=limpio))
    assert len(ocr.llamadas) == 1 and pagina.motivo == "confianza_baja"


@pytest.mark.parametrize(("renglones", "lecturas"), [(0, 1), (1, 2)])
def test_sin_renglones_a_la_vista_ni_texto_no_se_relee(renglones, lecturas):
    class ConRenglones(Preparador):
        def __call__(self, contenido, filtros=None):
            return Preparada(None if filtros is None else b"PREPROCESADA", self.d, tuple(filtros or ()), renglones)

    ocr = OCRGuion(resultado_sintetico("Logo", 0.85), resultado_sintetico("Logo.", 0.85))
    pagina = leer_pagina("", b"IMAGEN", "image/png", motores(ocr, preparador=ConRenglones()))
    assert len(ocr.llamadas) == lecturas and pagina.texto.startswith("Logo")


def test_reintentos_limitados_por_numero_y_por_presupuesto():
    sucia = diagnostico(ruido=20, color=0.02, reglas=6, altura_x=10)
    ocr = OCRGuion(*[resultado_sintetico(LEIDO + " " * i, 0.6) for i in range(5)])
    leer_pagina("", b"IMAGEN", "image/png", motores(ocr, preparador=Preparador(sucia), max_reintentos=2))
    assert len(ocr.llamadas) == 3
    ocr = OCRGuion(resultado_sintetico(LEIDO, 0.6))
    leer_pagina("", b"IMAGEN", "image/png", motores(ocr, preparador=Preparador(sucia), presupuesto_s=0))
    assert len(ocr.llamadas) == 1


def test_variante_que_repite_el_texto_detiene_los_reintentos():
    sucia = diagnostico(ruido=20, color=0.02, reglas=6, altura_x=10)
    ocr = OCRGuion(*[resultado_sintetico(LEIDO, 0.6)] * 5)
    leer_pagina("", b"IMAGEN", "image/png", motores(ocr, preparador=Preparador(sucia), max_reintentos=4))
    assert len(ocr.llamadas) == 2


def test_diagnostico_fallido_lee_la_imagen_tal_cual_sin_reintentos():
    ocr = OCRGuion(resultado_sintetico(LEIDO, 0.6))
    pagina = leer_pagina("", b"IMAGEN", "image/png", motores(ocr, preparador=Preparador(error=MemoryError())))
    assert ocr.llamadas[0][0] == b"IMAGEN" and len(ocr.llamadas) == 1 and pagina.texto == LEIDO


def test_sigue_baja_va_a_vision_sobre_recorte_y_marca_revision():
    sin_campos = "Dictamen de calificación del trabajador remitido por la junta regional"
    ocr = OCRGuion(resultado_sintetico(sin_campos, 0.7), resultado_sintetico(sin_campos + " ", 0.72))
    vision = VisionFalsa("Dictamen de calificación del trabajador remitido por la Junta Regional")
    pagina = leer_pagina("", b"IMAGEN", "image/png", motores(ocr, vision))
    assert len(ocr.llamadas) == 2
    assert vision.recortes == [b"RECORTE:PREPROCESADA"]
    assert pagina.origen == Origen.VISION and pagina.requiere_revision
    assert "Junta Regional" in pagina.texto
    assert pagina.regiones[0].texto_ocr == sin_campos + " " and pagina.estado == EstadoPagina.ACEPTADA


def test_vision_no_reemplaza_una_linea_con_un_campo_que_valida():
    ocr = OCRGuion(resultado_sintetico(LEIDO, 0.7), resultado_sintetico(LEIDO + " ", 0.72))
    vision = VisionFalsa("Dictamen de calificación del trabajador con cédula 1.000.234.568 y fecha 15/01/2026.")
    pagina = leer_pagina("", b"IMAGEN", "image/png", motores(ocr, vision))
    assert "1.000.234.567" in pagina.texto and pagina.origen == Origen.OCR_REINTENTO and pagina.requiere_revision
    assert pagina.regiones[0].texto_vision == vision.texto


def test_vision_ilegible_no_cambia_el_texto():
    ocr = OCRGuion(resultado_sintetico(LEIDO, 0.4), resultado_sintetico(LEIDO + " ", 0.45))
    pagina = leer_pagina("", b"IMAGEN", "image/png", motores(ocr, VisionFalsa("1.000.2?4.567", legible=False)))
    assert pagina.texto == LEIDO + " " and pagina.origen == Origen.OCR_REINTENTO
    assert pagina.estado == EstadoPagina.BAJA_CALIDAD and pagina.requiere_revision
    assert pagina.motivo == "confianza_baja"


def test_cupo_de_vision_por_solicitud():
    ocr = OCRGuion(*[resultado_sintetico(LEIDO, 0.7)] * 4)
    vision = VisionFalsa("otro texto")
    compartidos = motores(ocr, vision, cupo=1)
    leer_pagina("", b"A", "image/png", compartidos)
    leer_pagina("", b"B", "image/png", compartidos)
    assert len(vision.recortes) == 1


def test_defecto_irreparable_no_reintenta_ni_va_a_vision():
    borrosa = ResultadoOCR(texto=LEIDO, motor="m", confianza_media=0.5, calidad=0.2, defectos={"blurry": 0.9})
    ocr = OCRGuion(borrosa)
    vision = VisionFalsa("x")
    pagina = leer_pagina("", b"IMAGEN", "image/png", motores(ocr, vision))
    assert (pagina.estado, pagina.motivo) == (EstadoPagina.BAJA_CALIDAD, "borrosa")
    assert len(ocr.llamadas) == 1 and vision.recortes == []


def test_texto_basura_queda_en_baja_calidad():
    basura = resultado_sintetico("�� lllll � (cid:3)(cid:4) ~~~~ ���", 0.9)
    pagina = leer_pagina("", b"IMAGEN", "image/png", motores(OCRGuion(basura, basura)))
    assert pagina.estado == EstadoPagina.BAJA_CALIDAD and pagina.motivo == "caracteres_basura"


def test_region_de_baja_resolucion_va_directo_a_vision():
    ocr = OCRGuion(resultado_sintetico("CEDULA DE CIUDADANIA 1.000.123.456 NOMBRE ANA EJEMPLO", 0.95))
    vision = VisionFalsa("CEDULA DE CIUDADANIA 1.000.123.457")
    pagina = leer_pagina("", b"FOTO", "image/png", motores(ocr, vision), vision_directa=True)
    assert vision.recortes == [b"FOTO"]
    assert pagina.texto == "CEDULA DE CIUDADANIA 1.000.123.457" and pagina.requiere_revision


def test_ocr_caido_con_capa_nativa_conserva_el_nativo():
    class Caido:
        def leer_imagen(self, contenido, mime, opciones=None):
            raise RuntimeError("caído")

    pagina = leer_pagina(NATIVO, b"IMAGEN", "image/png", motores(Caido()), mixta=True)
    assert (pagina.texto, pagina.estado, pagina.motivo) == (NATIVO, EstadoPagina.BAJA_CALIDAD, "ocr_no_disponible")


def test_reintento_fallido_conserva_el_primer_resultado():
    class FallaAlReintentar(OCRGuion):
        def leer_imagen(self, contenido, mime, opciones=None):
            if contenido == b"PREPROCESADA":
                raise OSError("imagen")
            return super().leer_imagen(contenido, mime, opciones)

    pagina = leer_pagina("", b"IMAGEN", "image/png", motores(FallaAlReintentar(resultado_sintetico(LEIDO, 0.5))))
    assert pagina.texto == LEIDO and pagina.intentos[-1].rechazo == "error:OSError"


def test_reintento_con_algo_mas_de_confianza_pero_menos_texto_no_reemplaza_la_primera_lectura():
    completo = "\n".join([NATIVO, LEIDO, "Solicito la calificación del siniestro No. 501234563."])
    ocr = OCRGuion(resultado_sintetico(completo, 0.767), resultado_sintetico(NATIVO, 0.769))
    pagina = leer_pagina("", b"IMAGEN", "image/png", motores(ocr))
    assert (pagina.texto, pagina.origen, pagina.confianza) == (completo, Origen.OCR, 0.767)


PAGINA_CON_CAMPOS = "Solicitud del trabajador con C.C. 1.012.345.618 y NIT 860.069.804-3 del empleador"


class ConFiltro(Preparador):
    def __call__(self, contenido, filtros=None):
        self.llamadas.append(filtros)
        return Preparada(b"FILTRADA", self.d, ("mediana",) if filtros is None else tuple(filtros))


def lectura_de_mosaico(*textos: str) -> ResultadoOCR:
    """Una línea por recorte, centrada en su franja (las de `mosaicos`)."""
    from radicacion.puertos import PalabraOCR

    palabras = tuple(PalabraOCR(t, 0.9, (0.1, (i + 0.4) / len(textos), 0.9, (i + 0.6) / len(textos)))
                     for i, t in enumerate(textos) if t)
    return ResultadoOCR(" ".join(textos), "m", palabras=palabras)


def test_campo_que_no_valida_se_corrige_con_consenso_y_uno_valido_solo_se_confirma():
    ocr = OCRGuion(resultado_sintetico(PAGINA_CON_CAMPOS, 0.9),
                   lectura_de_mosaico("1.012.345.618", "860.069.804-2"),
                   lectura_de_mosaico("1.012.345.678", "860.069.804-2"))
    pagina = leer_pagina("", b"IMAGEN", "image/png", motores(ocr, preparador=ConFiltro(), releer_campos=True))
    assert "C.C. 1.012.345.618 y NIT 860.069.804-2" in pagina.texto and not pagina.requiere_revision
    assert [(c.campo, c.estado) for c in pagina.campos] == [("cedula", "confirmado"), ("nit", "corregido")]
    assert [o.modo for _, o in ocr.llamadas[1:]] == ["bloque", "bloque"]
    assert all(o.caracteres and "A" not in o.caracteres for _, o in ocr.llamadas[1:])


def test_campo_sin_confirmar_queda_dudoso_y_solo_su_recorte_va_a_vision():
    ocr = OCRGuion(resultado_sintetico(PAGINA_CON_CAMPOS, 0.9),
                   lectura_de_mosaico("1.012.345.678", "860.069.804-2"),
                   lectura_de_mosaico("1.012.845.678", "860.069.804-2"),
                   lectura_de_mosaico("1.012.345.678", "860.069.804-2"))
    pagina = leer_pagina("", b"IMAGEN", "image/png", motores(ocr, preparador=ConFiltro(), releer_campos=True))
    assert [(c.campo, c.estado) for c in pagina.campos] == [("cedula", "dudoso"), ("nit", "corregido")]
    assert pagina.requiere_revision and pagina.motivo == "campo_dudoso" and pagina.estado == EstadoPagina.ACEPTADA
    assert "1.012.345.618" in pagina.texto and pagina.regiones[0].texto_vision is None

    ocr.resultados = [resultado_sintetico(PAGINA_CON_CAMPOS, 0.9),
                      lectura_de_mosaico("1.012.345.678", "860.069.804-2"),
                      lectura_de_mosaico("1.012.845.678", "860.069.804-2"), lectura_de_mosaico("", "")]
    vision = VisionFalsa("1.012.345.678")
    pagina = leer_pagina("", b"IMAGEN", "image/png", motores(ocr, vision, preparador=ConFiltro(), releer_campos=True))
    assert vision.recortes == [b"RECORTE:FILTRADA"] and pagina.origen != Origen.VISION
    assert "C.C. 1.012.345.618" in pagina.texto and pagina.requiere_revision
    assert [(c.campo, c.propuesta) for c in pagina.campos if c.estado == "dudoso"] == [("cedula", "1.012.345.678")]


def test_pagina_limpia_con_campos_seguros_no_relee():
    ocr = OCRGuion(resultado_sintetico(PAGINA_CON_CAMPOS.replace("804-3", "804-2"), 0.95))
    pagina = leer_pagina("", b"IMAGEN", "image/png", motores(ocr, releer_campos=True))
    assert len(ocr.llamadas) == 1 and pagina.campos == []


class OCRQueFallaPrimero:
    def __init__(self, *resultados: ResultadoOCR) -> None:
        self.resultados = list(resultados)
        self.llamadas: list[bytes] = []

    def leer_imagen(self, contenido: bytes, mime: str, opciones: OpcionesOCR | None = None) -> ResultadoOCR:
        self.llamadas.append(contenido)
        if contenido == b"IMAGEN" or not self.resultados:
            raise RuntimeError("Tesseract process timeout")
        return self.resultados.pop(0)


def test_primer_ocr_fallido_sin_capa_nativa_se_rescata_con_otra_variante():
    ocr = OCRQueFallaPrimero(resultado_sintetico(LEIDO, 0.85))
    pagina = leer_pagina("", b"IMAGEN", "image/png", motores(ocr))
    assert (pagina.texto, pagina.origen, pagina.estado) == (LEIDO, Origen.OCR_REINTENTO, EstadoPagina.ACEPTADA)
    assert ocr.llamadas == [b"IMAGEN", b"PREPROCESADA"]
    assert [i.rechazo for i in pagina.intentos] == ["error:RuntimeError", None]


def test_primer_ocr_fallido_y_rescate_fallido_propaga_el_error_original():
    with pytest.raises(RuntimeError, match="timeout"):
        leer_pagina("", b"IMAGEN", "image/png", motores(OCRQueFallaPrimero()))


def test_rescate_con_confianza_bajo_el_umbral_queda_en_baja_calidad():
    pagina = leer_pagina("", b"IMAGEN", "image/png", motores(OCRQueFallaPrimero(resultado_sintetico(LEIDO, 0.5))))
    assert (pagina.estado, pagina.motivo) == (EstadoPagina.BAJA_CALIDAD, "confianza_baja") and pagina.requiere_revision


class OCRQueFallaCon:
    def __init__(self, error: Exception, *resultados: ResultadoOCR) -> None:
        self.error = error
        self.resultados = list(resultados)
        self.llamadas: list[bytes] = []

    def leer_imagen(self, contenido: bytes, mime: str, opciones: OpcionesOCR | None = None) -> ResultadoOCR:
        self.llamadas.append(contenido)
        if contenido == b"IMAGEN":
            raise self.error
        return self.resultados.pop(0)


def _errores_rescatables():
    from google.api_core import exceptions
    from pytesseract import TesseractError

    return [TimeoutError("tiempo"), MemoryError(), RuntimeError("Tesseract process timeout"),
            exceptions.DeadlineExceeded("plazo"), TesseractError(-9, ""),
            TesseractError(1, "std::bad_alloc")]


def _errores_definitivos():
    from google.api_core import exceptions
    from PIL import Image
    from pytesseract import TesseractError

    from radicacion.transversal.resiliencia import CircuitoAbierto

    return [exceptions.ResourceExhausted("cuota"), exceptions.TooManyRequests("cuota"), CircuitoAbierto("ocr"),
            exceptions.PermissionDenied("permiso"), exceptions.Unauthenticated("credencial"),
            exceptions.InvalidArgument("imagen demasiado grande"), Image.DecompressionBombError("100000x100000"),
            TesseractError(1, "Error opening data file"), RuntimeError("caído"), OSError("binario ausente")]


@pytest.mark.parametrize("error", _errores_rescatables(), ids=lambda e: type(e).__name__)
def test_tiempo_agotado_o_memoria_del_motor_se_rescata(error):
    ocr = OCRQueFallaCon(error, resultado_sintetico(LEIDO, 0.85))
    pagina = leer_pagina("", b"IMAGEN", "image/png", motores(ocr))
    assert (pagina.origen, pagina.estado) == (Origen.OCR_REINTENTO, EstadoPagina.ACEPTADA)
    assert ocr.llamadas == [b"IMAGEN", b"PREPROCESADA"]


@pytest.mark.parametrize("error", _errores_definitivos(), ids=lambda e: f"{type(e).__name__}:{e}")
def test_cuota_circuito_permiso_o_imagen_invalida_no_se_rescatan_ni_se_paga_otra_llamada(error):
    ocr = OCRQueFallaCon(error, resultado_sintetico(LEIDO, 0.85))
    with pytest.raises(type(error)):
        leer_pagina("", b"IMAGEN", "image/png", motores(ocr))
    assert ocr.llamadas == [b"IMAGEN"]


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="requiere Tesseract instalado")
@pytest.mark.parametrize("nivel", ["ruido_fuerte", "inclinacion_2", "inclinacion_5", "rotacion_90", "foto_celular"])
def test_escaneo_degradado_se_lee_con_tesseract_real(nivel):
    from radicacion.adaptadores.ocr_tesseract import OCRTesseract
    from radicacion.config import Config
    from radicacion.evaluacion import escaneos
    from radicacion.p1_recepcion.formatos.despacho import extraer_en_trabajador
    from radicacion.seguridad import detectar_mime

    nombre, cedula, documento, siniestro, _ = escaneos.PERSONAS[0]
    contenido, extension = escaneos.degradar(escaneos.pagina(escaneos.lineas_solicitud(nombre, cedula, siniestro)),
                                             nivel)
    extraida = extraer_en_trabajador(contenido, detectar_mime(contenido, f"x.{extension}"), f"x.{extension}",
                                     Config(aislar_lectura=False), 0, None).paginas[0]
    pagina = leer_pagina("", extraida.imagen, extraida.mime_imagen, Motores(OCRTesseract(timeout_s=10)))
    assert pagina.estado == EstadoPagina.ACEPTADA and pagina.confianza >= 0.80
    assert f"C.C. {cedula}," in pagina.texto and f"No. {siniestro}." in pagina.texto


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="requiere Tesseract instalado")
def test_escaneo_inclinado_sobre_fondo_gris_conserva_el_texto_al_enderezar():
    """Rellenar de blanco las esquinas de una página de fondo gris deja la página vacía para Tesseract."""
    from radicacion.adaptadores.ocr_tesseract import OCRTesseract
    from radicacion.config import Config
    from radicacion.evaluacion import corpus
    from radicacion.p1_recepcion.formatos.despacho import extraer_en_trabajador

    contenido = corpus.png(["QUEJA", "Presento una queja por mi inconformidad con la atencion recibida.",
                            "Pedro Sintetico Tres, C.C. 80.999.888"], degradar=True)
    extraida = extraer_en_trabajador(contenido, "image/png", "x.png", Config(aislar_lectura=False), 0, None).paginas[0]
    pagina = leer_pagina("", extraida.imagen, extraida.mime_imagen, Motores(OCRTesseract(timeout_s=20)))
    assert pagina.confianza >= 0.80 and "80.999.888" in pagina.texto


FORMULARIO = "\n".join(["Formulario de solicitud de calificación del trabajador afectado",
                        "Cédula de ciudadanía C.C. 1.012.345.678 expedida en Bogotá",
                        "Siniestro No. 501234563 del empleador"])


def test_filtro_que_borra_datos_no_gana_aunque_lea_mas_texto():
    sin_datos = "\n".join(["Formulario de solicitud de calificación del trabajador afectado por la empresa",
                           "Cédula de ciudadanía expedida en la ciudad de Bogotá para el trámite",
                           "Siniestro del empleador de la solicitud presentada ante la aseguradora"])
    ocr = OCRGuion(resultado_sintetico(FORMULARIO, 0.7), resultado_sintetico(sin_datos, 0.96))
    sello_azul = Preparador(diagnostico(contraste=0.95, fondo_irregular=0.01, color=0.2))
    pagina = leer_pagina("", b"IMAGEN", "image/png", motores(ocr, preparador=sello_azul))
    assert [i.filtros for i in pagina.intentos] == [(), ("sin_color",)]
    assert "1.012.345.678" in pagina.texto and "501234563" in pagina.texto


def test_primera_lectura_con_minimo_garantizado_aunque_la_preparacion_haya_esperado():
    class Lento(Preparador):
        def __call__(self, contenido, filtros=None):
            time.sleep(0.6)
            return super().__call__(contenido, filtros)

    ocr = OCRGuion(resultado_sintetico(LEIDO, 0.95))
    leer_pagina("", b"IMAGEN", "image/png", motores(ocr, preparador=Lento(), presupuesto_s=0.5))
    assert ocr.llamadas[0][1].tiempo_maximo_s >= 20


def test_las_tareas_aisladas_reciben_lo_que_queda_del_presupuesto():
    tiempos = []

    def ejecutar(tiempo_maximo_s, funcion, *argumentos):
        tiempos.append(tiempo_maximo_s)
        return funcion(*argumentos)

    leer_pagina("", b"IMAGEN", "image/png", motores(OCRGuion(resultado_sintetico(LEIDO, 0.95)), presupuesto_s=30,
                                                     ejecutar=ejecutar))
    assert tiempos and all(t <= 30 for t in tiempos)


def test_imagen_filtrada_con_error_definitivo_se_lee_la_original():
    class FallaConFiltrada(OCRGuion):
        def leer_imagen(self, contenido, mime, opciones=None):
            if contenido == b"FILTRADA":
                self.llamadas.append((contenido, opciones))
                raise OSError("imagen inválida")
            return super().leer_imagen(contenido, mime, opciones)

    ocr = FallaConFiltrada(resultado_sintetico(LEIDO, 0.95))
    pagina = leer_pagina("", b"IMAGEN", "image/png", motores(ocr, preparador=ConFiltro()))
    assert [c for c, _ in ocr.llamadas] == [b"FILTRADA", b"IMAGEN"] and pagina.texto == LEIDO


def test_preparacion_que_excede_el_proceso_aislado_no_envia_la_original_al_motor():
    from radicacion.p1_recepcion.formatos.aislamiento import LimiteExcedido

    ocr = OCRGuion()
    pagina = leer_pagina("", b"IMAGEN", "image/png",
                         motores(ocr, preparador=Preparador(error=LimiteExcedido("limite_memoria"))))
    assert (pagina.estado, pagina.motivo, ocr.llamadas) == (EstadoPagina.BAJA_CALIDAD, "limite_memoria", [])
    sin_libre = leer_pagina("", b"IMAGEN", "image/png", motores(OCRGuion(resultado_sintetico(LEIDO, 0.95)),
                            preparador=Preparador(error=LimiteExcedido("sin_trabajador_libre"))))
    assert sin_libre.texto == LEIDO


def test_sin_relectura_los_campos_que_no_validan_quedan_dudosos():
    def sin_mosaicos(contenido, cajas, variantes, giro=0):
        raise OSError("recortes")

    ocr = OCRGuion(resultado_sintetico(PAGINA_CON_CAMPOS, 0.9))
    pagina = leer_pagina("", b"IMAGEN", "image/png", motores(ocr, preparador=ConFiltro(), releer_campos=True,
                                                              mosaicos=sin_mosaicos))
    assert [(c.campo, c.estado) for c in pagina.campos] == [("nit", "dudoso")] and pagina.requiere_revision
    sin_tiempo = leer_pagina("", b"IMAGEN", "image/png", motores(OCRGuion(resultado_sintetico(PAGINA_CON_CAMPOS, 0.9)),
                             preparador=ConFiltro(), releer_campos=True, presupuesto_s=0))
    assert [(c.campo, c.estado) for c in sin_tiempo.campos] == [("nit", "dudoso")] and sin_tiempo.requiere_revision


def test_recortes_de_campos_sobre_la_imagen_girada_por_el_motor():
    from dataclasses import replace

    giros = []

    def mosaicos_girados(contenido, cajas, variantes, giro=0):
        giros.append(giro)
        return mosaicos(contenido, cajas, variantes)

    girada = replace(resultado_sintetico(PAGINA_CON_CAMPOS, 0.9), giro=90)
    ocr = OCRGuion(girada, lectura_de_mosaico("1.012.345.618", "860.069.804-2"))
    leer_pagina("", b"IMAGEN", "image/png", motores(ocr, preparador=ConFiltro(), releer_campos=True,
                                                    mosaicos=mosaicos_girados))
    assert giros == [90]


def test_propuesta_de_campo_sin_dv_no_cambia_el_texto_y_manda_a_revision():
    pagina_ocr = resultado_sintetico("Solicitud del afectado identificado con C.C. 10123456789 para el trámite", 0.9)
    ocr = OCRGuion(pagina_ocr, lectura_de_mosaico("1012345678"), lectura_de_mosaico("1012345678"))
    pagina = leer_pagina("", b"IMAGEN", "image/png", motores(ocr, preparador=ConFiltro(), releer_campos=True))
    assert "C.C. 10123456789" in pagina.texto and pagina.requiere_revision and pagina.motivo == "campo_propuesto"
    assert [(c.campo, c.estado, c.propuesta) for c in pagina.campos] == [("cedula", "propuesto", "1012345678")]


def test_reemplazo_solo_del_token_completo():
    from radicacion.p1_recepcion.ocr.cascada import _reemplazar

    assert _reemplazar("Radicado 860.069.804-31 y NIT 860.069.804-3.", "860.069.804-3", "860.069.804-2") == \
        "Radicado 860.069.804-31 y NIT 860.069.804-2."


def test_lectura_con_palabras_dudosas_queda_en_revision_aunque_se_acepte():
    ocr = OCRGuion(resultado_sintetico(LEIDO, 0.7))
    pagina = leer_pagina("", b"IMAGEN", "image/png", motores(ocr, preparador=Preparador(diagnostico(contraste=0.95))))
    assert (pagina.estado, pagina.motivo, pagina.requiere_revision) == (EstadoPagina.ACEPTADA, "confianza_baja", True)


def test_presupuesto_por_defecto_igual_al_de_la_configuracion():
    from radicacion.config import Config

    assert Motores(OCRGuion()).presupuesto_s == Config().presupuesto_ocr_pagina_s
    with pytest.raises(ValueError, match="presupuesto_ocr_pagina_s"):
        Config(presupuesto_ocr_pagina_s=5)


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="requiere Tesseract instalado")
@pytest.mark.parametrize("papel,tinta", [(248, 170), (45, 25)], ids=["tinta_tenue", "foto_oscura"])
def test_tinta_tenue_y_foto_oscura_van_al_ocr_y_se_leen(papel, tinta):
    import io

    from PIL import Image, ImageDraw, ImageFont

    from radicacion.adaptadores.ocr_tesseract import OCRTesseract

    imagen = Image.new("L", (1800, 1400), papel)
    dibujo = ImageDraw.Draw(imagen)
    for i in range(12):
        dibujo.text((100, 100 + i * 90), "Solicito la calificación de pérdida de capacidad laboral", fill=tinta,
                    font=ImageFont.load_default(size=40))
    salida = io.BytesIO()
    imagen.save(salida, "PNG")
    pagina = leer_pagina("", salida.getvalue(), "image/png", Motores(OCRTesseract(timeout_s=20)))
    assert pagina.estado != EstadoPagina.VACIA and "capacidad laboral" in pagina.texto


CEDULA = "REPUBLICA DE COLOMBIA IDENTIFICACION PERSONAL CEDULA DE CIUDADANIA APELLIDOS NOMBRES"


def test_cedula_se_lee_por_variantes_hasta_que_dos_coinciden_en_el_numero():
    from radicacion.p1_recepcion.ocr.diagnostico import Tarjeta

    ocr = OCRGuion(resultado_sintetico(CEDULA, 0.62), resultado_sintetico("NUMERO 1.234.567.899 PRUEBA", 0.5),
                   resultado_sintetico("NUMERO 1.234.567.890 PRUEBA", 0.8), resultado_sintetico("1234567890", 0.7))
    variantes = (b"AMPLIADA", b"IGUALADA", b"LOCAL", b"LOCAL_ANCHO")
    m = motores(ocr, leer_tarjetas=True, tarjetas=lambda imagen, giro: (Tarjeta(variantes),), max_reintentos=0,
                preparador=Preparador(diagnostico(tarjetas=1)))
    pagina = leer_pagina("", b"IMAGEN", "image/png", m)
    assert pagina.texto.startswith(CEDULA) and pagina.texto.endswith("NUMERO 1.234.567.890 PRUEBA")
    assert [c for c, _ in ocr.llamadas] == [b"IMAGEN", b"AMPLIADA", b"IGUALADA", b"LOCAL"]
    assert all(o.buscar_giro is False for _, o in ocr.llamadas[1:]) and pagina.intentos[-1].filtros == ("tarjeta",)


def test_tarjeta_sin_numero_coincidente_no_agrega_texto():
    from radicacion.p1_recepcion.ocr.diagnostico import Tarjeta

    ocr = OCRGuion(resultado_sintetico(CEDULA, 0.62), resultado_sintetico("APELLIDOS PRUEBA", 0.5),
                   resultado_sintetico("NUMERO 1234567890", 0.7))
    m = motores(ocr, leer_tarjetas=True, tarjetas=lambda imagen, giro: (Tarjeta((b"A", b"B")),), max_reintentos=0,
                preparador=Preparador(diagnostico(tarjetas=1)))
    pagina = leer_pagina("", b"IMAGEN", "image/png", m)
    assert pagina.texto == CEDULA and [c for c, _ in ocr.llamadas] == [b"IMAGEN", b"A", b"B"]


def test_pagina_sin_tarjetas_a_la_vista_no_las_lee():
    ocr = OCRGuion(resultado_sintetico(CEDULA, 0.93))
    pagina = leer_pagina("", b"IMAGEN", "image/png", motores(
        ocr, leer_tarjetas=True, tarjetas=lambda *a: pytest.fail("no es una cédula")))
    assert pagina.texto == CEDULA and len(ocr.llamadas) == 1


def test_recorte_de_tarjetas_fallido_conserva_la_lectura_de_la_pagina():
    def falla(*a):
        raise MemoryError

    ocr = OCRGuion(resultado_sintetico(CEDULA, 0.9))
    pagina = leer_pagina("", b"IMAGEN", "image/png", motores(ocr, leer_tarjetas=True, tarjetas=falla,
                                                             preparador=Preparador(diagnostico(tarjetas=1))))
    assert pagina.texto == CEDULA and len(ocr.llamadas) == 1
