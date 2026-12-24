from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from bq_falso import instalar_modulo, parametros
from sgdea_apoyo import ID_RADICADO, NUMERO, RUTA_RADICAR, SGDEAFalso, almacen, caso, falla, radicacion, solicitud

from radicacion.adaptadores.sgdea_cliente import ErrorConfiguracion
from radicacion.adaptadores.sgdea_radicacion import ALERTA_CONFIGURACION, REENVIO
from radicacion.adaptadores.verificacion_replica_sgdea import VerificacionReplicaSGDEA
from radicacion.app.contenedor import construir_verificacion_replica
from radicacion.base_conocimiento.consultas_bigquery import EscrituraNoPermitida
from radicacion.config import Config
from radicacion.dominio.modelos import Desenlace, EstadoSolicitud, ResultadoRadicacion
from radicacion.p2_analisis.radicacion import en_curso, radicar
from radicacion.puertos import RadicadoExistente, VerificacionRadicacion

ENVIO = datetime(2026, 12, 21, 15, 0, tzinfo=timezone.utc)
MARCA = "[RAD-IA:sol_sintetica0001]"
_ESCRITURA = ("INSERT ", "UPDATE ", "DELETE ", "MERGE ", "CREATE ", "DROP ", "TRUNCATE ")


class _ClienteBQ:
    def __init__(self, filas=(), error: Exception | None = None, bytes_secos: int = 0) -> None:
        self.filas, self.error, self.bytes_secos, self.consultas = list(filas), error, bytes_secos, []

    def query(self, sql, job_config):
        self.consultas.append((sql, job_config))
        if getattr(job_config, "dry_run", False):
            return SimpleNamespace(total_bytes_processed=self.bytes_secos)
        if self.error is not None:
            raise self.error
        return SimpleNamespace(result=lambda: list(self.filas))


def _replica(monkeypatch, **cliente) -> tuple[VerificacionReplicaSGDEA, _ClienteBQ]:
    instalar_modulo(monkeypatch)
    bq = _ClienteBQ(**cliente)
    return VerificacionReplicaSGDEA("proyecto-replica", "replica_sgdea", "proyecto-p2", bq,
                                    max_bytes_facturados=250_000_000), bq


def test_consulta_de_solo_lectura_parametrizada_con_tope_y_hora_de_colombia(monkeypatch):
    replica, bq = _replica(monkeypatch, filas=[{"id_sgdea": ID_RADICADO, "numero": NUMERO},
                                               {"id_sgdea": "992", "numero": None}])
    hallados = replica.radicados_con_marca(MARCA, 7701, ENVIO - timedelta(hours=1), ENVIO + timedelta(hours=1))
    assert hallados == [RadicadoExistente(numero_radicado=NUMERO, id_sgdea=ID_RADICADO)]
    (sql, config), = bq.consultas
    assert sql.lstrip().upper().startswith("SELECT") and not any(p in sql.upper() for p in _ESCRITURA)
    assert "`proyecto-replica.replica_sgdea.public_medicina_laboral_solicitud`" in sql and MARCA not in sql
    assert "STARTS_WITH(LTRIM(s.descripcion, @blancos), @marca)" in sql and "m.usuario_creador = @usuario" in sql
    p = parametros(config)
    assert (p["marca"], p["usuario"]) == (MARCA, 7701)
    # 14:00 y 16:00 UTC son 09:00 y 11:00 en Colombia, que es lo que guarda SGDEA.
    assert (p["desde"], p["hasta"]) == ("2026-12-21 09:00:00", "2026-12-21 11:00:00")
    assert config.maximum_bytes_billed == 250_000_000 and config.labels["job"] == "p2"
    assert config.labels["consulta"] == "verificacion_referencia"


def test_dry_run_mide_los_bytes_sin_ejecutar(monkeypatch):
    replica, bq = _replica(monkeypatch, bytes_secos=170_000_000)
    assert replica.bytes_estimados(MARCA, 7701, ENVIO, ENVIO) == 170_000_000
    (_, config), = bq.consultas
    assert config.dry_run is True and config.use_query_cache is False and config.maximum_bytes_billed == 250_000_000


def test_la_replica_es_de_solo_lectura(monkeypatch):
    replica, _ = _replica(monkeypatch)
    with pytest.raises(EscrituraNoPermitida):
        replica._bq.consultar("DELETE FROM x WHERE TRUE", [], "verificacion_referencia")
    with pytest.raises(EscrituraNoPermitida):
        replica._bq.estimar("SELECT 1; DROP TABLE x", [], "verificacion_referencia")
    with pytest.raises(ValueError):
        replica.parametros("  ", 7701, ENVIO, ENVIO)


@pytest.mark.parametrize("estado", [400, 403, 404])
def test_falla_permanente_de_bigquery_es_de_configuracion(monkeypatch, estado):
    replica, _ = _replica(monkeypatch, error=type("Falla", (Exception,), {"code": estado})("sintética"))
    with pytest.raises(ErrorConfiguracion):
        replica.radicados_con_marca(MARCA, 7701, ENVIO, ENVIO)


def test_falla_transitoria_de_bigquery_se_propaga(monkeypatch):
    replica, _ = _replica(monkeypatch, error=type("Falla", (Exception,), {"code": 503})("sintética"))
    with pytest.raises(Exception) as info:
        replica.radicados_con_marca(MARCA, 7701, ENVIO, ENVIO)
    assert not isinstance(info.value, ErrorConfiguracion)


class _Replica:
    def __init__(self, *respuestas) -> None:
        self.respuestas, self.pedidos, self.al_dia = list(respuestas), [], False

    def radicados_con_marca(self, marca, usuario_creador, desde, hasta):
        self.pedidos.append((marca, usuario_creador, desde, hasta))
        r = self.respuestas.pop(0) if len(self.respuestas) > 1 else self.respuestas[0]
        if isinstance(r, Exception):
            raise r
        return r

    def al_dia_desde(self, momento):
        return self.al_dia


class _Reloj:
    def __init__(self) -> None:
        self.t = ENVIO + timedelta(minutes=2)

    def __call__(self) -> datetime:
        return self.t


def _sin_confirmar() -> ResultadoRadicacion:
    return ResultadoRadicacion(exitoso=False, desenlace=Desenlace.POR_VERIFICAR, motivo="sin_respuesta_tras_envio",
                               enviado_en=ENVIO)


def _con_replica(servidor, a, replica, reloj, **parametros):
    conector = radicacion(servidor, a, **parametros)
    conector._verificacion, conector._reloj = replica, reloj
    return conector


ENCONTRADO = [RadicadoExistente(numero_radicado=NUMERO, id_sgdea=ID_RADICADO)]


def test_la_replica_atrasada_se_reintenta_y_confirma_sin_reenviar(tmp_path):
    servidor = SGDEAFalso()
    servidor.documentos[ID_RADICADO] = [f"{NUMERO}.pdf", "solicitud.txt", "acta.pdf"]
    replica, reloj, a = _Replica([], [], ENCONTRADO), _Reloj(), almacen(tmp_path)
    actual = caso()
    actual.radicacion = _sin_confirmar()
    for _ in range(2):
        actual = radicar(actual, solicitud(a), _con_replica(servidor, a, replica, reloj, max_verificaciones=1))
        assert actual.radicacion.desenlace == Desenlace.POR_VERIFICAR and actual.radicacion.intentos_verificacion == 0
        reloj.t += timedelta(minutes=10)
    actual = radicar(actual, solicitud(a), _con_replica(servidor, a, replica, reloj, max_verificaciones=1))
    assert actual.estado == EstadoSolicitud.RADICADA and actual.radicacion.numero_radicado == NUMERO
    assert actual.radicacion.id_sgdea == ID_RADICADO and "verificado_en_replica" in actual.radicacion.observaciones
    assert servidor.a("POST", RUTA_RADICAR) == []
    marca, usuario, desde, hasta = replica.pedidos[-1]
    assert (marca, usuario) == (MARCA, 77) and desde == ENVIO - timedelta(hours=1)
    assert hasta == reloj.t + timedelta(hours=1)


def test_sin_radicado_se_reenvia_solo_con_la_replica_al_dia(tmp_path):
    servidor, replica, reloj, a = SGDEAFalso(), _Replica([]), _Reloj(), almacen(tmp_path)
    actual = caso()
    actual.radicacion = _sin_confirmar()
    for _ in range(5):
        actual = radicar(actual, solicitud(a), _con_replica(servidor, a, replica, reloj, max_verificaciones=2))
        reloj.t += timedelta(minutes=2)
    assert actual.radicacion.desenlace == Desenlace.POR_VERIFICAR and actual.radicacion.intentos_verificacion == 0
    reloj.t = ENVIO + timedelta(minutes=61)
    actual = radicar(actual, solicitud(a), _con_replica(servidor, a, replica, reloj, max_verificaciones=2))
    assert actual.radicacion.desenlace == Desenlace.POR_VERIFICAR and actual.radicacion.intentos_verificacion == 1
    actual = radicar(actual, solicitud(a), _con_replica(servidor, a, replica, reloj, max_verificaciones=2))
    assert actual.radicacion.desenlace == Desenlace.POR_VERIFICAR and servidor.a("POST", RUTA_RADICAR) == []
    replica.al_dia = True
    actual = radicar(actual, solicitud(a), _con_replica(servidor, a, replica, reloj, max_verificaciones=2))
    assert actual.radicacion.desenlace == Desenlace.APLAZADO and actual.estado == EstadoSolicitud.APLAZADA
    assert actual.radicacion.observaciones == [REENVIO] and servidor.a("POST", RUTA_RADICAR) == []


@pytest.mark.parametrize("reenvios,desenlace", [(0, Desenlace.APLAZADO), (2, Desenlace.RECHAZO_DATO)])
def test_un_caso_que_sgdea_siempre_rechaza_lo_revisa_una_persona(tmp_path, reenvios, desenlace):
    replica, reloj, a = _Replica([]), _Reloj(), almacen(tmp_path)
    replica.al_dia, reloj.t = True, ENVIO + timedelta(hours=3)
    actual = caso()
    actual.radicacion = _sin_confirmar()
    actual.radicacion.observaciones = [*[REENVIO] * reenvios, "error_sgdea:ML-RADICAR-0001"]
    actual = radicar(actual, solicitud(a), _con_replica(SGDEAFalso(), a, replica, reloj, max_verificaciones=1))
    assert actual.radicacion.desenlace == desenlace


def test_varios_radicados_con_la_marca_van_al_radicador(tmp_path):
    otro = RadicadoExistente(numero_radicado="ENT20269900000002", id_sgdea="993")
    servidor, a = SGDEAFalso(), almacen(tmp_path)
    actual = caso()
    actual.radicacion = _sin_confirmar()
    actual = radicar(actual, solicitud(a), _con_replica(servidor, a, _Replica([*ENCONTRADO, otro]), _Reloj()))
    assert actual.radicacion.desenlace == Desenlace.RADICACION_AMBIGUA and actual.radicacion.numero_radicado is None
    assert "referencia_en_varios_radicados:2" in actual.radicacion.observaciones
    assert servidor.a("POST", RUTA_RADICAR) == []


def test_replica_mal_configurada_cuenta_el_intento_y_alerta(tmp_path, caplog):
    servidor, a = SGDEAFalso(), almacen(tmp_path)
    replica = _Replica(ErrorConfiguracion("verificar_en_replica", 403))
    actual = caso()
    actual.radicacion = _sin_confirmar()
    with caplog.at_level(logging.ERROR):
        actual = radicar(actual, solicitud(a), _con_replica(servidor, a, replica, _Reloj(), max_verificaciones=2))
    assert actual.radicacion.desenlace == Desenlace.POR_VERIFICAR and actual.radicacion.intentos_verificacion == 1
    assert any(getattr(r, "alerta", None) == ALERTA_CONFIGURACION for r in caplog.records)


def test_replica_caida_no_cuenta_el_intento(tmp_path):
    servidor, a, reloj = SGDEAFalso(), almacen(tmp_path), _Reloj()
    reloj.t = ENVIO + timedelta(hours=3)
    actual = caso()
    actual.radicacion = _sin_confirmar()
    for _ in range(3):
        actual = radicar(actual, solicitud(a), _con_replica(servidor, a, _Replica(TimeoutError()), reloj,
                                                            max_verificaciones=2))
    assert actual.radicacion.desenlace == Desenlace.POR_VERIFICAR and actual.radicacion.intentos_verificacion == 0
    assert servidor.a("POST", RUTA_RADICAR) == []


def test_un_envio_sin_respuesta_guarda_su_momento(tmp_path):
    servidor, a, reloj = SGDEAFalso(), almacen(tmp_path), _Reloj()
    servidor.en("POST", RUTA_RADICAR, falla(httpx.ReadTimeout))
    resultado = _con_replica(servidor, a, _Replica([]), reloj).radicar(caso(), solicitud(a))
    assert resultado.desenlace == Desenlace.POR_VERIFICAR and resultado.enviado_en == reloj.t
    assert en_curso().enviado_en is not None


def test_contenedor_conecta_la_replica_solo_si_esta_configurada():
    assert construir_verificacion_replica(Config(ambiente="local")) is None
    verificacion = construir_verificacion_replica(Config(ambiente="local", replica_sgdea_proyecto="proyecto-replica",
                                                         proyecto_gcp="proyecto-p2"))
    assert isinstance(verificacion, VerificacionRadicacion)
    assert verificacion._bq.solo_lectura and verificacion._bq.proyecto == "proyecto-p2"
