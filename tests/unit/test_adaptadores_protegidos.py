from __future__ import annotations

import pytest

from radicacion.adaptadores.protegidos import IAProtegida, RadicacionProtegida
from radicacion.dominio.modelos import Caso, Canal, EstadoSolicitud, ResultadoRadicacion, Solicitud
from radicacion.puertos import ProveedorIA, SistemaRadicacion
from radicacion.transversal.resiliencia import CircuitoAbierto, CortaCircuitos


class IAQueFalla:
    nombre = "prueba"

    def __init__(self, fallas: int) -> None:
        self.fallas = fallas
        self.llamadas = 0

    def generar(self, instrucciones_sistema: str, contenido_usuario: str) -> str:
        self.llamadas += 1
        if self.llamadas <= self.fallas:
            raise TimeoutError("sin respuesta")
        return "{}"


class SGDEAQueFalla:
    def __init__(self) -> None:
        self.llamadas = 0

    def radicar(self, caso: Caso, solicitud: Solicitud) -> ResultadoRadicacion:
        self.llamadas += 1
        raise ConnectionError("timeout")


def _caso() -> tuple[Caso, Solicitud]:
    s = Solicitud(canal=Canal.CORREO)
    return Caso(solicitud_id=s.id, estado=EstadoSolicitud.ASIGNADA), s


def test_cumplen_los_puertos():
    assert isinstance(IAProtegida(IAQueFalla(0), CortaCircuitos()), ProveedorIA)
    assert isinstance(RadicacionProtegida(SGDEAQueFalla(), CortaCircuitos()), SistemaRadicacion)


def test_ia_reintenta_fallas_transitorias():
    ia = IAQueFalla(fallas=2)
    protegida = IAProtegida(ia, CortaCircuitos(fallas_max=10), intentos=3, espera_base=0)
    assert protegida.generar("s", "u") == "{}"
    assert ia.llamadas == 3


def test_ia_caida_abre_el_circuito_y_deja_de_llamar():
    ia = IAQueFalla(fallas=100)
    protegida = IAProtegida(ia, CortaCircuitos(fallas_max=1, tiempo_reapertura=60), intentos=3, espera_base=0)
    with pytest.raises(TimeoutError):
        protegida.generar("s", "u")
    assert ia.llamadas == 3
    with pytest.raises(CircuitoAbierto):
        protegida.generar("s", "u")
    assert ia.llamadas == 3


def test_un_tropiezo_en_cada_consulta_a_la_vez_no_deja_el_caso_sin_ia():
    """Seis consultas, cada una con dos cortes pasajeros: todas responden y el circuito sigue cerrado."""
    circuito = CortaCircuitos(fallas_max=5)
    for _ in range(6):
        assert IAProtegida(IAQueFalla(fallas=2), circuito, intentos=3, espera_base=0).generar("s", "u") == "{}"
    assert circuito.estado == CortaCircuitos.CERRADO


class _ErrorDelServicio(Exception):
    def __init__(self, code: int) -> None:
        super().__init__(code)
        self.code = code


class _Modelos:
    def __init__(self, *errores: Exception) -> None:
        self.errores = list(errores)
        self.llamadas = 0

    def generate_content(self, **_):
        self.llamadas += 1
        if self.errores:
            raise self.errores.pop(0)
        return "respuesta"


def test_gemini_repite_solo_la_llamada_que_fallo_y_solo_si_es_pasajera(monkeypatch):
    from types import SimpleNamespace

    from radicacion.adaptadores import ia_gemini

    monkeypatch.setattr(ia_gemini, "ESPERA_BASE_S", 0)
    ia = ia_gemini.IAGemini("m", "p", "r", intentos=3)
    pasajeras = _Modelos(_ErrorDelServicio(429), ConnectionError("cortada"))
    assert ia._pedir(SimpleNamespace(models=pasajeras)) == "respuesta" and pasajeras.llamadas == 3
    definitiva = _Modelos(_ErrorDelServicio(400))
    with pytest.raises(_ErrorDelServicio):
        ia._pedir(SimpleNamespace(models=definitiva))
    assert definitiva.llamadas == 1
    assert IAProtegida(ia, CortaCircuitos(), intentos=3)._intentos == 1


def test_radicacion_no_se_reintenta():
    sgdea = SGDEAQueFalla()
    caso, solicitud = _caso()
    with pytest.raises(ConnectionError):
        RadicacionProtegida(sgdea, CortaCircuitos()).radicar(caso, solicitud)
    assert sgdea.llamadas == 1


def test_gemini_exige_proyecto(tmp_path):
    from radicacion.app.contenedor import construir_p2
    from radicacion.config import Config
    with pytest.raises(ValueError, match="RAD_PROYECTO_GCP"):
        construir_p2(Config(dir_datos=tmp_path, proveedor_ia="gemini"))
