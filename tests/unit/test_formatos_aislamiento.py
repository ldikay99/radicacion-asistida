"""Aislamiento: cada tarea en un proceso trabajador con tiempo máximo; un documento colgado no tumba nada."""
from __future__ import annotations

import os
import time

import pytest

from radicacion.p1_recepcion.formatos.aislamiento import Aislador, LimiteExcedido


def colgarse(segundos: float) -> str:
    time.sleep(segundos)
    return "terminó"


def identificar() -> int:
    return os.getpid()


def fallar() -> None:
    raise ValueError("contenido inválido")


def agotar_memoria() -> None:
    raise MemoryError


@pytest.fixture(scope="module")
def aislador():
    grupo = Aislador(procesos=1)
    yield grupo
    grupo.cerrar()


def test_tarea_normal_corre_en_otro_proceso(aislador):
    assert aislador.ejecutar(identificar, tiempo_maximo=30) != os.getpid()


def test_documento_que_se_cuelga_queda_excedido_en_el_tiempo_limite(aislador):
    inicio = time.monotonic()
    with pytest.raises(LimiteExcedido, match="limite_tiempo"):
        aislador.ejecutar(colgarse, 60, tiempo_maximo=0.5)
    assert time.monotonic() - inicio < 10
    assert aislador.ejecutar(colgarse, 0, tiempo_maximo=30) == "terminó"


def test_error_del_contenido_viaja_sin_matar_el_trabajador(aislador):
    pid = aislador.ejecutar(identificar, tiempo_maximo=30)
    with pytest.raises(ValueError, match="contenido inválido"):
        aislador.ejecutar(fallar, tiempo_maximo=30)
    assert aislador.ejecutar(identificar, tiempo_maximo=30) == pid


def test_memoria_agotada_es_limite(aislador):
    with pytest.raises(LimiteExcedido, match="limite_memoria"):
        aislador.ejecutar(agotar_memoria, tiempo_maximo=30)


def test_trabajador_se_recicla():
    grupo = Aislador(procesos=1, tareas_por_trabajador=1)
    try:
        assert grupo.ejecutar(identificar, tiempo_maximo=30) != grupo.ejecutar(identificar, tiempo_maximo=30)
    finally:
        grupo.cerrar()


def test_la_espera_por_un_trabajador_libre_tiene_tope():
    aislador = Aislador(procesos=1)
    ocupado = aislador._libres.get()
    try:
        with pytest.raises(LimiteExcedido, match="sin_trabajador_libre"):
            aislador.ejecutar(len, b"x", tiempo_maximo=0.2)
    finally:
        aislador._libres.put(ocupado)
        aislador.cerrar()


def decodificador_que_se_cae() -> None:
    """Simula un exploit que corrompe la memoria del decodificador: el proceso muere con SIGSEGV."""
    import ctypes

    ctypes.string_at(0)


@pytest.mark.skipif(os.name != "posix", reason="señales POSIX")
def test_un_decodificador_que_se_cae_solo_tumba_el_proceso_aislado(aislador):
    pid = aislador.ejecutar(identificar, tiempo_maximo=30)
    with pytest.raises(LimiteExcedido, match="proceso_terminado"):
        aislador.ejecutar(decodificador_que_se_cae, tiempo_maximo=30)
    assert aislador.ejecutar(identificar, tiempo_maximo=30) not in (pid, os.getpid())


@pytest.mark.skipif(os.name != "posix", reason="grupos de procesos de POSIX")
def test_la_senal_de_apagado_del_servidor_no_llega_al_lector(aislador):
    assert os.getpgid(aislador.ejecutar(identificar, tiempo_maximo=30)) != os.getpgid(0)
