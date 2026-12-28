from __future__ import annotations

import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
import yaml
from bq_falso import instalar_modulo, parametros
from p2_apoyo import CATALOGO, MOTOR, AuditoriaMemoria, KBMemoria, registrar

from radicacion.adaptadores.formulario_local import FormularioLocal
from radicacion.adaptadores.fuente_formulario_web import CANAL_WEB, FuenteFormularioWebSGDEA
from radicacion.adaptadores.fuente_institucional_local import FIXTURES, FuenteInstitucionalLocal
from radicacion.adaptadores.ia_simulada import IASimulada
from radicacion.adaptadores.sgdea_simulado import SGDEASimulado
from radicacion.config import Config
from radicacion.dominio.modelos import EstadoSolicitud, MotivoRevision, OrigenDecision, TipoGestion, ahora
from radicacion.p2_analisis.pipeline import OBS_RADICADO_WEB, ProyectoAnalisis
from radicacion.parametros import Parametros, ParametrosFijos

DOCUMENTO = "1000000042"
USUARIO_WEB = 7
TOPE = 54321
CONTROVERSIA = CATALOGO.tipo(TipoGestion.MEDICINA_LABORAL).subtipos["controversia"].codigo_sgdea
TEXTO = ("Asunto: controversia contra el dictamen de calificación\n"
         "Presento controversia y apelación frente al dictamen de la junta regional de calificación.\n"
         f"Afectada Laura Sintética Cuarenta, con cédula {DOCUMENTO}, siniestro 501234563.\n"
         "Empresa remitente Empresa Sintética E S.A.S., NIT 830.999.990-5, medicina laboral. "
         "Correo notificaciones@empresa-sintetica-e.example")
ESCRITURAS = ("INSERT ", "UPDATE ", "DELETE ", "MERGE ", "DROP ", "CREATE ", "ALTER ", "TRUNCATE ")


class Replica:

    def __init__(self, filas: list[dict] | None = None, falla: bool = False) -> None:
        self.filas, self.falla = filas or [], falla
        self.consultas: list[tuple[str, object]] = []

    def query(self, sql: str, job_config) -> SimpleNamespace:
        self.consultas.append((sql, job_config))
        if self.falla:
            raise ConnectionError("réplica no disponible")
        return SimpleNamespace(result=lambda: self.filas)


@pytest.fixture()
def bigquery_falso(monkeypatch):
    instalar_modulo(monkeypatch)


def _fila(numero: str, canal: int = CANAL_WEB, usuario: int = USUARIO_WEB, tipo: int = CONTROVERSIA) -> dict:
    return {"id_radicado": numero, "fecha_radicacion": ahora() - timedelta(hours=10), "canal_radicacion_id": canal,
            "tipo_documento_id": 1, "numero_documento": DOCUMENTO, "usuario_creador": usuario,
            "tipo_solicitud_id": tipo}


def _institucional(tmp_path) -> FuenteInstitucionalLocal:
    datos = yaml.safe_load(FIXTURES.read_text(encoding="utf-8"))
    persona = next(p for p in datos["personas"] if p["documento"] == "1012345678")
    persona.update(documento=DOCUMENTO, nombre="Laura Sintética Cuarenta", correo="laura.cuarenta@ficticio.example")
    for s in datos["siniestros"]:
        if s["documento_afectado"] == "1012345678":
            s["documento_afectado"] = DOCUMENTO
    ruta = tmp_path / "institucional.json"
    ruta.write_text(json.dumps(datos), encoding="utf-8")
    return FuenteInstitucionalLocal(ruta)


def _analizar(tmp_path, replica: Replica | None):
    web = None if replica is None else FuenteFormularioWebSGDEA(
        "proyecto-replica", "replica", cliente=replica, max_bytes_facturados=TOPE, job="p2", usuario_web=USUARIO_WEB)
    kb, sgdea, auditoria = KBMemoria(), SGDEASimulado(), AuditoriaMemoria()
    p2 = ProyectoAnalisis(Config(), kb, IASimulada(CATALOGO), FormularioLocal(tmp_path), sgdea,
                          _institucional(tmp_path), auditoria, MOTOR, CATALOGO,
                          parametros=Parametros(ParametrosFijos(), defectos={"umbral_confianza": 0.9}),
                          radicados_web=web)
    sid = registrar(kb, [TEXTO])
    caso = p2.analizar(sid)
    return caso, sgdea, [e for e in auditoria.eventos(sid) if e.etapa == "p2.duplicados"]


@pytest.mark.parametrize("filas", [
    [], [_fila("ENT-WEB-2", canal=1)], [_fila("ENT-WEB-3", usuario=99)], [_fila("ENT-WEB-4", tipo=CONTROVERSIA + 1)],
], ids=["sin_radicados", "otro_canal", "otro_usuario", "otro_tipo"])
def test_sin_radicado_web_del_mismo_pedido_se_radica_solo(tmp_path, bigquery_falso, filas):
    caso, sgdea, eventos = _analizar(tmp_path, Replica(filas))
    assert caso.origen_decision == OrigenDecision.AUTOMATICA and caso.estado == EstadoSolicitud.RADICADA
    assert sgdea.llamadas == 1
    assert [(e.accion, e.detalle["radicados_web"]) for e in eventos] == [("formulario_web_consultado", [])]


def test_radicado_web_del_mismo_afectado_y_tipo_va_al_radicador_con_el_enlace(tmp_path, bigquery_falso):
    replica = Replica([_fila("ENT-WEB-1"), _fila("ENT-WEB-2", canal=1)])
    caso, sgdea, eventos = _analizar(tmp_path, replica)

    assert caso.origen_decision == OrigenDecision.RADICADOR and caso.estado == EstadoSolicitud.ENVIADA_FORMULARIO
    assert MotivoRevision.DUPLICADO.value in caso.motivos_revision and sgdea.llamadas == 0
    assert f"{OBS_RADICADO_WEB}:ENT-WEB-1" in caso.validacion.observaciones
    assert f"{OBS_RADICADO_WEB}:ENT-WEB-2" not in caso.validacion.observaciones
    assert [(e.accion, e.detalle["radicados_web"]) for e in eventos] == [("formulario_web_consultado", ["ENT-WEB-1"])]

    [(sql, config)] = replica.consultas
    assert sql.lstrip().upper().startswith("SELECT")
    assert not any(p in sql.upper() for p in ESCRITURAS)
    assert config.maximum_bytes_billed == TOPE and config.labels["job"] == "p2"
    p = parametros(config)
    assert p["documentos"] == [DOCUMENTO]
    assert p["hasta"] - p["desde"] == timedelta(hours=144)


def test_replica_caida_no_frena_el_analisis_y_no_radica_solo(tmp_path, bigquery_falso):
    caso, sgdea, eventos = _analizar(tmp_path, Replica(falla=True))
    assert caso.origen_decision == OrigenDecision.RADICADOR and caso.estado == EstadoSolicitud.ENVIADA_FORMULARIO
    assert caso.motivos_revision == [MotivoRevision.FUENTE_NO_DISPONIBLE.value] and sgdea.llamadas == 0
    assert [(e.accion, e.detalle["error"]) for e in eventos] == [("formulario_web_no_disponible", "ConnectionError")]


def test_sin_replica_configurada_se_radica_y_queda_auditado(tmp_path):
    caso, sgdea, eventos = _analizar(tmp_path, None)
    assert caso.estado == EstadoSolicitud.RADICADA and sgdea.llamadas == 1
    assert [(e.accion, e.detalle["motivo"]) for e in eventos] == [("formulario_web_sin_consultar",
                                                                   "replica_no_configurada")]
