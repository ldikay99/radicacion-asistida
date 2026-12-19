from __future__ import annotations

import threading
import time

from radicacion.p1_recepcion.formatos.aislamiento import LimiteExcedido
from radicacion.p1_recepcion.lectura import PaginasLeidas
from radicacion.p1_recepcion.ocr.cascada import Motores
from radicacion.p1_recepcion.ocr.diagnostico import Diagnostico, Preparada
from radicacion.puertos import LineaOCR, PalabraOCR, ResultadoOCR

TEXTO = "Solicito la calificación de pérdida de capacidad laboral del trabajador identificado en el anexo."


class _OCRContado:
    motor, version = "prueba", "1"

    def __init__(self, espera: float = 0.0) -> None:
        self.llamadas = 0
        self.espera = espera
        self._candado = threading.Lock()

    def leer_imagen(self, contenido, mime, opciones=None):
        with self._candado:
            self.llamadas += 1
        time.sleep(self.espera)
        palabras = tuple(PalabraOCR(p, 0.95, (0.1 + 0.05 * i, 0.1, 0.14 + 0.05 * i, 0.12))
                         for i, p in enumerate(TEXTO.split()))
        return ResultadoOCR(TEXTO, "prueba", palabras=palabras, lineas=(LineaOCR(TEXTO, 0.95, (0.1, 0.1, 0.9, 0.12)),),
                            confianza_media=0.95)


def _sin_filtros(contenido, filtros=None):
    return Preparada(None, Diagnostico(ancho=2550, alto=3300, ppp=300, contraste=0.9, tinta=0.1, ruido=0.0,
                                       fondo_irregular=False, en_blanco=False, oscura=False, renglones=1), (), 1)


def _motores(ocr) -> Motores:
    return Motores(ocr, preparar=_sin_filtros, releer_campos=False, leer_tarjetas=False)


def test_la_misma_imagen_se_lee_una_vez_y_cada_quien_recibe_su_copia():
    ocr = _OCRContado()
    paginas = PaginasLeidas(8)
    motores = _motores(ocr)
    primera = paginas.leer("", b"imagen-1", "image/png", motores)
    segunda = paginas.leer("", b"imagen-1", "image/png", motores, False, "otra-clave")
    assert ocr.llamadas == 1
    assert segunda.texto == primera.texto and segunda is not primera
    segunda.intentos.append("propio")
    assert "propio" not in primera.intentos
    paginas.leer("", b"imagen-2", "image/png", motores)
    assert ocr.llamadas == 2


def test_lecturas_simultaneas_de_la_misma_imagen_esperan_la_primera():
    ocr = _OCRContado(espera=0.3)
    paginas = PaginasLeidas(8)
    motores = _motores(ocr)
    resultados = []
    hilos = [threading.Thread(target=lambda: resultados.append(paginas.leer("", b"igual", "image/png", motores)))
             for _ in range(3)]
    for hilo in hilos:
        hilo.start()
    for hilo in hilos:
        hilo.join()
    assert ocr.llamadas == 1 and len({r.texto for r in resultados}) == 1 and len(resultados) == 3


def test_lectura_cortada_por_tiempo_no_se_reutiliza_y_el_limite_se_respeta():
    ocr = _OCRContado()
    paginas = PaginasLeidas(1)
    motores = _motores(ocr)
    paginas.leer("", b"a", "image/png", motores)
    paginas.leer("", b"b", "image/png", motores)
    paginas.leer("", b"a", "image/png", motores)
    assert ocr.llamadas == 3
    preparadas = []

    def sin_tiempo(contenido, filtros=None):
        preparadas.append(contenido)
        raise LimiteExcedido("limite_tiempo")

    cortada = Motores(ocr, preparar=sin_tiempo, releer_campos=False, leer_tarjetas=False)
    assert paginas.leer("", b"c", "image/png", cortada).tiempo_agotado
    paginas.leer("", b"c", "image/png", cortada)
    assert len(preparadas) == 2


def test_otro_texto_nativo_u_otro_motor_no_comparten_lectura():
    ocr, otro = _OCRContado(), _OCRContado()
    paginas = PaginasLeidas(8)
    paginas.leer("", b"x", "image/png", _motores(ocr))
    paginas.leer("capa nativa distinta", b"x", "image/png", _motores(ocr))
    paginas.leer("", b"x", "image/png", _motores(otro))
    assert ocr.llamadas == 2 and otro.llamadas == 1
