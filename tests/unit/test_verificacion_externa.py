"""Verificación externa: consultas en paralelo al ritmo de la concurrencia y sin tope de consultas."""
from __future__ import annotations

import threading
import time
from datetime import UTC, datetime, timedelta

import pytest

from radicacion.adaptadores.embeddings_local import EmbeddingsLocal
from radicacion.adaptadores.registros.cadena import CadenaEmpresas, CadenaPersonas
from radicacion.adaptadores.registros.simulado import (
    VerificadorEmpresasSimulado,
    VerificadorPersonasSimulado,
)
from radicacion.base_conocimiento.sqlite_local import BaseConocimientoSQLite
from radicacion.p2_analisis.verificacion import (
    CACHE,
    CONSULTA,
    PedidoEmpresa,
    PedidoPersona,
    VerificacionExterna,
)
from radicacion.puertos import (
    CacheVerificaciones,
    EmpresaVerificada,
    PersonaVerificada,
    ResultadoVerificacion,
    VerificadorEmpresas,
    VerificadorPersonas,
)

LLAVE = b"k" * 32
REG, NO_REG, NO_DISP = (ResultadoVerificacion.REGISTRADA, ResultadoVerificacion.NO_REGISTRADA,
                        ResultadoVerificacion.NO_DISPONIBLE)


class CacheMemoria:
    def __init__(self, falla: bool = False) -> None:
        self.filas: dict[str, tuple[datetime, dict]] = {}
        self.lecturas = 0
        self.falla = falla

    def leer_verificaciones(self, huellas, desde):
        self.lecturas += 1
        if self.falla:
            raise ConnectionError("cache caída")
        return {h: d for h, (momento, d) in self.filas.items() if h in huellas and momento >= desde}

    def guardar_verificaciones(self, registros):
        if self.falla:
            raise ConnectionError("cache caída")
        for h, d in registros.items():
            self.filas[h] = (datetime.now(UTC), d)


class Personas:
    """Registro falso: (tipo, número) → persona; cuenta llamadas y concurrencia máxima."""

    def __init__(self, registros=None, demora=0.0, caidos=(), tipos=("CC", "TI", "CE", "PT", "PE", "PA")) -> None:
        self.registros = registros or {}
        self.demora = demora
        self.caidos = set(caidos)
        self.tipos = set(tipos)
        self.llamadas: list[tuple[str, str]] = []
        self._activas = 0
        self.max_activas = 0
        self._candado = threading.Lock()

    def admite(self, tipo):
        return tipo in self.tipos

    def consultar(self, tipo, numero):
        with self._candado:
            self.llamadas.append((tipo, numero))
            self._activas += 1
            self.max_activas = max(self.max_activas, self._activas)
        try:
            time.sleep(self.demora)
            if numero in self.caidos:
                return PersonaVerificada(NO_DISP)
            nombre = self.registros.get((tipo, numero))
            if nombre is None:
                return PersonaVerificada(NO_REG, fuente="falsa")
            return PersonaVerificada(REG, tipo=tipo, nombres=nombre[0], apellidos=nombre[1], fuente="falsa")
        finally:
            with self._candado:
                self._activas -= 1


class Empresas:
    def __init__(self, registros=None) -> None:
        self.registros = registros or {}
        self.llamadas: list[str] = []

    def consultar(self, nit):
        self.llamadas.append(nit)
        razon = self.registros.get(nit)
        if razon is None:
            return EmpresaVerificada(NO_REG, fuente="falsa")
        return EmpresaVerificada(REG, razon_social=razon, estado="activa", fuente="falsa")


def servicio(personas=None, empresas=None, cache=None, **opciones) -> VerificacionExterna:
    opciones.setdefault("cuando", ("no_encontrada",))
    opciones.setdefault("tipos_alternativos", ("CC", "TI", "CE"))
    return VerificacionExterna(personas or Personas(), empresas or Empresas(), cache or CacheMemoria(), LLAVE,
                               **opciones)


def test_los_contratos_se_cumplen():
    assert isinstance(Personas(), VerificadorPersonas) and isinstance(Empresas(), VerificadorEmpresas)
    assert isinstance(CacheMemoria(), CacheVerificaciones)
    assert isinstance(CadenaPersonas([]), VerificadorPersonas) and isinstance(CadenaEmpresas([]), VerificadorEmpresas)
    assert isinstance(BaseConocimientoSQLite(":memory:", EmbeddingsLocal(dimension=16)), CacheVerificaciones)


def test_persona_registrada_y_empresa_en_paralelo():
    personas = Personas({("CC", "1012345678"): ("Laura", "Sintética Uno"), ("CC", "52123456"): ("Marta", "Dos")},
                        demora=0.2)
    v = servicio(personas, Empresas({"860069804": "Empresa Sintética A S.A.S."}))
    inicio = time.monotonic()
    r = v.verificar({"afectado": PedidoPersona("1.012.345.678", "CC"), "remitente": PedidoEmpresa("860.069.804-2"),
                     "otro": PedidoPersona("52123456", "CC")})
    assert time.monotonic() - inicio < 0.39
    assert r["afectado"].registro.nombre == "Laura Sintética Uno" and r["afectado"].origen == CONSULTA
    assert r["remitente"].registro.razon_social == "Empresa Sintética A S.A.S."
    assert r["otro"].registro.resultado == REG


def test_tope_de_concurrencia_del_proceso():
    personas = Personas(demora=0.05)
    v = servicio(personas, concurrencia=2)
    v.verificar({f"p{i}": PedidoPersona(f"10{i}2345678", "CC") for i in range(6)})
    assert personas.max_activas <= 2 and len(personas.llamadas) >= 6


def test_tipos_alternativos_solo_si_no_esta_registrada_con_el_pedido():
    personas = Personas({("TI", "1034567890"): ("Camilo", "Sintético Once")})
    r = servicio(personas).verificar({"afectado": PedidoPersona("1034567890", "CC")})["afectado"]
    assert r.registro.resultado == REG and r.registro.tipo == "TI"
    assert personas.llamadas[0] == ("CC", "1034567890")
    personas = Personas()
    servicio(personas).verificar({"afectado": PedidoPersona("AB12345", "CE")})
    assert personas.llamadas == [("CE", "AB12345")]
    personas = Personas({("CC", "52123456"): ("Marta", "Sintética Dos")})
    servicio(personas).verificar({"afectado": PedidoPersona("52123456", "CC")})
    assert personas.llamadas == [("CC", "52123456")]


def test_sin_registro_en_ningun_tipo_es_no_registrada():
    r = servicio().verificar({"afectado": PedidoPersona("1034567890", "CC")})["afectado"]
    assert r.registro.resultado == NO_REG


def test_caida_es_no_disponible_y_no_se_guarda():
    cache = CacheMemoria()
    personas = Personas(caidos={"1099999999"})
    v = servicio(personas, cache=cache)
    assert v.verificar({"a": PedidoPersona("1099999999", "CC")})["a"].registro.resultado == NO_DISP
    assert not cache.filas


def test_cache_por_huella_sin_numero_en_claro_y_con_vigencia():
    cache = CacheMemoria()
    personas = Personas({("CC", "1012345678"): ("Laura", "Sintética Uno")})
    v = servicio(personas, cache=cache, vigencia_dias=30, tipos_alternativos=())
    v.verificar({"a": PedidoPersona("1012345678", "CC"), "b": PedidoPersona("52123456", "CC")})
    assert len(personas.llamadas) == 2 and len(cache.filas) == 2
    assert all("1012345678" not in h and len(h) == 64 for h in cache.filas)
    segunda = servicio(personas, cache=cache, tipos_alternativos=()).verificar({"a": PedidoPersona("001.012.345.678", "CC"),
                                                          "b": PedidoPersona("52123456", "CC")})
    assert len(personas.llamadas) == 2
    assert segunda["a"].origen == CACHE and segunda["a"].registro.nombre == "Laura Sintética Uno"
    assert segunda["b"].origen == CACHE and segunda["b"].registro.resultado == NO_REG
    for huella, (_, datos) in list(cache.filas.items()):
        cache.filas[huella] = (datetime.now(UTC) - timedelta(days=31), datos)
    servicio(personas, cache=cache, vigencia_dias=30).verificar({"a": PedidoPersona("1012345678", "CC")})
    assert len(personas.llamadas) == 3


def test_la_huella_depende_de_la_llave():
    cache = CacheMemoria()
    servicio(cache=cache).verificar({"a": PedidoPersona("1012345678", "CC")})
    otra = VerificacionExterna(Personas(), Empresas(), CacheMemoria(), b"z" * 32, cuando=())
    otra.verificar({"a": PedidoPersona("1012345678", "CC")})
    assert set(cache.filas).isdisjoint(otra._cache.filas)
    with pytest.raises(ValueError, match="32 bytes"):
        VerificacionExterna(Personas(), Empresas(), CacheMemoria(), b"corta", cuando=())


def test_alternativa_sin_respuesta_no_afirma_que_no_esta_registrada():
    class SoloCC(Personas):
        def consultar(self, tipo, numero):
            if tipo == "CC":
                return PersonaVerificada(NO_REG, fuente="falsa")
            return PersonaVerificada(NO_DISP)

    r = servicio(SoloCC()).verificar({"a": PedidoPersona("1034567890", "CC")})["a"]
    assert r.registro.resultado == NO_DISP


def test_persona_registrada_sin_nombres_no_se_guarda_en_cache():
    class SoloDocumento(Personas):
        def consultar(self, tipo, numero):
            self.llamadas.append((tipo, numero))
            return PersonaVerificada(REG, tipo=tipo, fuente="vigencia", vigencia="vigente")

    cache, personas = CacheMemoria(), SoloDocumento()
    for _ in range(2):
        r = servicio(personas, cache=cache).verificar({"a": PedidoPersona("52123456", "CC")})["a"]
        assert r.origen == CONSULTA and r.registro.vigencia == "vigente"
    assert len(personas.llamadas) == 2 and not cache.filas


def test_cache_caida_no_detiene_la_consulta():
    personas = Personas({("CC", "1012345678"): ("Laura", "Sintética Uno")})
    r = servicio(personas, cache=CacheMemoria(falla=True)).verificar({"a": PedidoPersona("1012345678", "CC")})
    assert r["a"].registro.resultado == REG


def test_el_mismo_documento_de_dos_roles_se_consulta_una_vez():
    personas = Personas({("CC", "1012345678"): ("Laura", "Sintética Uno")})
    r = servicio(personas).verificar({"afectado": PedidoPersona("1012345678", "CC"),
                                      "remitente": PedidoPersona("1012345678", "CC")})
    assert personas.llamadas == [("CC", "1012345678")]
    assert r["afectado"].registro == r["remitente"].registro


def test_sin_tope_de_consultas_todos_los_documentos_se_consultan():
    personas = Personas(demora=0.01)
    v = servicio(personas, concurrencia=2, tipos_alternativos=())
    for lote in range(5):
        r = v.verificar({f"p{i}": PedidoPersona(f"52{lote}{i:05d}", "CC") for i in range(40)})
        assert all(x.origen == CONSULTA and x.registro.resultado == NO_REG for x in r.values())
    assert len(personas.llamadas) == 200 and personas.max_activas <= 2


def test_un_registro_lento_se_espera_y_se_guarda():
    cache = CacheMemoria()
    personas = Personas({("CC", "1012345678"): ("Laura", "Sintética Uno")}, demora=0.3)
    r = servicio(personas, cache=cache).verificar({"a": PedidoPersona("1012345678", "CC")})
    assert r["a"].origen == CONSULTA and r["a"].registro.resultado == REG
    assert len(cache.filas) == 1


def test_numero_vacio_o_tipo_sin_registro_es_no_disponible():
    personas = Personas(tipos=("CC",))
    r = servicio(personas).verificar({"a": PedidoPersona("", "CC"), "b": PedidoPersona("AB12345", "PA"),
                                      "c": PedidoEmpresa("")})
    assert all(x.registro.resultado == NO_DISP for x in r.values()) and not personas.llamadas


def test_un_puerto_que_lanza_no_detiene_el_caso():
    class Rota(Personas):
        def consultar(self, tipo, numero):
            raise RuntimeError("1012345678")

    r = servicio(Rota()).verificar({"a": PedidoPersona("1012345678", "CC")})
    assert r["a"].registro.resultado == NO_DISP


class Fuente:
    def __init__(self, nombre, respuesta, tipos=("CC",)) -> None:
        self.nombre, self.respuesta, self.tipos, self.llamadas = nombre, respuesta, tipos, 0

    def admite(self, tipo):
        return tipo in self.tipos

    def consultar(self, *args):
        self.llamadas += 1
        if isinstance(self.respuesta, Exception):
            raise self.respuesta
        return self.respuesta


def test_cadena_pasa_a_la_siguiente_si_la_primera_esta_caida():
    caida = Fuente("a", PersonaVerificada(NO_DISP))
    rota = Fuente("b", RuntimeError("falla"))
    buena = Fuente("c", PersonaVerificada(REG, tipo="CC", nombres="Laura", fuente="c"))
    sobra = Fuente("d", PersonaVerificada(NO_REG))
    assert CadenaPersonas([caida, rota, buena, sobra]).consultar("CC", "1").fuente == "c"
    assert sobra.llamadas == 0


def test_cadena_respeta_el_tipo_y_la_respuesta_definitiva():
    solo_ce = Fuente("a", PersonaVerificada(REG, tipo="CE"), tipos=("CE",))
    no_reg = Fuente("b", PersonaVerificada(NO_REG, fuente="b"))
    cadena = CadenaPersonas([solo_ce, no_reg])
    assert cadena.consultar("CC", "1").resultado == NO_REG and solo_ce.llamadas == 0
    assert cadena.admite("CE") and not cadena.admite("PA")
    assert CadenaPersonas([Fuente("x", PersonaVerificada(NO_DISP))]).consultar("CC", "1").resultado == NO_DISP


def test_cadena_de_empresas():
    caida = Fuente("a", EmpresaVerificada(NO_DISP))
    buena = Fuente("b", EmpresaVerificada(REG, razon_social="Empresa Sintética A S.A.S.", fuente="b"))
    assert CadenaEmpresas([caida, buena]).consultar("860069804").fuente == "b"
    assert CadenaEmpresas([Fuente("x", RuntimeError())]).consultar("1").resultado == NO_DISP


def test_registros_simulados():
    personas, empresas = VerificadorPersonasSimulado(), VerificadorEmpresasSimulado()
    assert personas.consultar("CC", "1.098.765.432").nombre == "Sofía Sintética Nueve"
    assert personas.consultar("CC", "1034567890").resultado == NO_REG
    assert personas.consultar("TI", "1034567890").tipo == "TI"
    assert personas.consultar("CC", "1099999999").resultado == NO_DISP
    assert personas.consultar("CC", "1077777777").vigencia == "cancelada_por_muerte"
    assert personas.consultar("CC", "1066666666").nombre is None
    assert empresas.consultar("860.069.804-2").razon_social == "Empresa Sintética A S.A.S."
    assert empresas.consultar("901234561").estado == "cancelada"
    assert empresas.consultar("900000016").resultado == NO_DISP
    assert empresas.consultar("899999999").resultado == NO_REG


def test_cache_en_sqlite_toma_la_mas_reciente_dentro_de_la_vigencia():
    kb = BaseConocimientoSQLite(":memory:", EmbeddingsLocal(dimension=16))
    kb.guardar_verificaciones({"h1": {"resultado": "no_registrada"}})
    kb.guardar_verificaciones({"h1": {"resultado": "registrada", "nombres": "Laura"}, "h2": {"resultado": "x"}})
    hace_un_dia = datetime.now(UTC) - timedelta(days=1)
    assert kb.leer_verificaciones(["h1", "h3"], hace_un_dia) == {"h1": {"resultado": "registrada", "nombres": "Laura"}}
    assert kb.leer_verificaciones(["h1"], datetime.now(UTC) + timedelta(seconds=5)) == {}
