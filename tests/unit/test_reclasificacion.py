from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from bq_falso import instalar_modulo, parametros

from radicacion.adaptadores.fuente_carpeta import FuenteCarpeta, como_json
from radicacion.adaptadores.fuente_reclasificaciones import FuenteReclasificacionesSGDEA, de_id_externo, id_externo
from radicacion.app import job_p1, job_p2
from radicacion.app.contenedor import construir_p1, construir_p2, construir_reclasificaciones
from radicacion.campos.esquema import PRELLENADO
from radicacion.config import Config
from radicacion.dominio.modelos import (
    Canal,
    DecisionReclasificacion,
    EstadoSolicitud,
    MotivoRevision,
    TipoDocumento,
)
from radicacion.p1_recepcion.lectura import NOMBRE_PRELLENADO
from radicacion.puertos import MensajeEntrada, MensajeNoDisponible
from radicacion.reglas.catalogo import cargar_catalogo

_ESCRITURA = ("INSERT ", "UPDATE ", "DELETE ", "MERGE ", "CREATE ", "DROP ", "TRUNCATE ")
CORREO = "remitente@eps-ficticia.example"
ASUNTO = "Solicitud de calificación de pérdida de capacidad laboral"
CUERPO = ("Buenos días. Solicito la calificación de pérdida de capacidad laboral de la trabajadora afiliada, "
          "por enfermedad laboral diagnosticada, con su historia clínica completa adjunta para el trámite.")
PQRD = datetime(2026, 12, 10, 14, 0, tzinfo=timezone.utc)

PRELLENADO_CRUDO = {
    "tipo_remitente_id": 1, "tipo_documento_remitente_id": 1, "numero_documento_remitente": "1000000001",
    "nombre_remitente": "Ana Prueba Ficticia", "email_remitente": CORREO, "telefono_remitente": None,
    "direccion_remitente": None, "pais_remitente_id": 425, "departamento_remitente_id": 2,
    "municipio_remitente_id": 1, "tipo_documento_afectado_id": 1, "numero_documento_afectado": "1000000001",
    "nombre_afectado": "Ana Prueba Ficticia", "genero_id": 2, "correo_electronico": CORREO,
    "telefono_afectado": 3000000000, "tipo_evento_id": 2, "fecha_dictamen": None, "constancia": False,
    "tipo_solicitud_id": 3, "tipo_tramite": "MEDICINA_LABORAL", "descripcion": "Solicita calificación de PCL",
}


class _ClienteBQ:
    def __init__(self, filas: dict[str, list[dict]]) -> None:
        self.filas, self.consultas = filas, []

    def query(self, sql, job_config):
        self.consultas.append((sql, job_config))
        return SimpleNamespace(result=lambda: list(self.filas.get(job_config.labels["consulta"], [])))


def _detalle(estado: str = "EN_PROCESO") -> dict:
    return {"id": 77, "estado": estado, "fecha_solicitud": datetime(2026, 12, 11, tzinfo=timezone.utc),
            "motivo_reclasificacion": "Corresponde a Medicina Laboral", "nota": None, "pqrd_id": 9,
            "numero_pqrd": "ENT-PQRD-1", "fecha_pqrd": PQRD, "texto_pqrd": CUERPO, "asunto_original": ASUNTO,
            "correo_original": CORREO.upper(), "prellenado": json.dumps(PRELLENADO_CRUDO)}


def _fuente(monkeypatch, filas: dict[str, list[dict]]) -> tuple[FuenteReclasificacionesSGDEA, _ClienteBQ]:
    instalar_modulo(monkeypatch)
    bq = _ClienteBQ(filas)
    esquema = cargar_catalogo(Config().dir_catalogos).esquema
    return FuenteReclasificacionesSGDEA("proyecto-replica", "replica_sgdea", esquema, "proyecto-p1", bq,
                                        max_bytes_facturados=55_000_000), bq


def _filas(estado: str = "EN_PROCESO", radicados: list[dict] | None = None) -> dict[str, list[dict]]:
    return {
        "reclasificaciones_pendientes": [{"id": 77, "estado": estado, "fecha_solicitud": "2026-12-11T00:00:00"}],
        "reclasificacion": [_detalle(estado)],
        "reclasificacion_documentos": [{"nombre": "historia_clinica.pdf", "formato": "pdf", "tamano_bytes": 61000}],
        "reclasificacion_radicados": radicados or [],
    }


def test_pendientes_de_pqrd_a_ml_con_parametros_tope_y_solo_lectura(monkeypatch):
    fuente, bq = _fuente(monkeypatch, _filas())
    mensajes = list(fuente.pendientes(5))
    assert [m.id_externo for m in mensajes] == ["sgdea-reclasificacion:77:EN_PROCESO"]
    assert mensajes[0].recibido_en == datetime(2026, 12, 11, tzinfo=timezone.utc)
    (sql, config), = bq.consultas
    assert "`proyecto-replica.replica_sgdea.public_solicitud_reclasificacion`" in sql
    assert not any(p in sql.upper() for p in _ESCRITURA)
    p = parametros(config)
    assert (p["origen"], p["destino"], p["estados"], p["limite"]) == (8, 12, ["PENDIENTE", "EN_PROCESO"], 5)
    assert config.maximum_bytes_billed == 55_000_000 and config.labels["job"] == "p1"
    assert fuente.reclamar(mensajes[0]) is mensajes[0] and fuente.aplazar(mensajes[0], "x") is True


def test_descarga_traduce_el_prellenado_y_trae_documentos_y_radicados(monkeypatch):
    fuente, bq = _fuente(monkeypatch, _filas(radicados=[
        {"id_radicado": "ENT-ML-1", "fecha_radicacion": datetime(2026, 12, 10, 13, tzinfo=timezone.utc),
         "tipo_solicitud_id": 3, "mismo_correo": True}]))
    solicitud, contenidos = fuente.descargar(MensajeEntrada(id_externo(77, "EN_PROCESO")))
    assert solicitud.canal == Canal.RECLASIFICACION_PQRD and contenidos == {} and solicitud.cuerpo == CUERPO
    assert solicitud.remitente == CORREO and solicitud.enviado_en == PQRD
    campos = solicitud.campos
    assert (campos["tipo_documento_afectado"], campos["genero_afectado"], campos["tipo_remitente"]) == \
        ("CC", "MUJER", "afectado")
    assert (campos["pais_remitente"], campos["departamento_remitente"],
            campos["municipio_remitente"], campos["tipo_evento"]) == ("CO", "05", "05001", "enfermedad")
    assert campos["constancia_ejecutoria"] == "no" and campos["telefono_afectado"] == "3000000000"
    assert not {"telefono_remitente", "direccion_remitente", "fecha_dictamen"} & set(campos)
    origen = solicitud.reclasificacion
    assert (origen.numero_pqrd, origen.tipo_solicitud_prellenado, origen.correo_original) == ("ENT-PQRD-1", 3, CORREO)
    assert [d.nombre for d in origen.documentos] == ["historia_clinica.pdf"]
    assert origen.radicados_ml[0].mismo_correo and origen.radicados_ml[0].horas == 1
    p = parametros(bq.consultas[-1][1])
    assert (p["documento"], p["tipo_documento"], p["numero_pqrd"], p["correo"]) == ("1000000001", 1, "ENT-PQRD-1", CORREO)
    assert all(not any(x in sql.upper() for x in _ESCRITURA) for sql, _ in bq.consultas)


@pytest.mark.parametrize("id_ext", ["sgdea-reclasificacion:77:PENDIENTE", "otro:77:EN_PROCESO", "sgdea-reclasificacion:x:y"])
def test_si_cambio_de_estado_o_no_es_suya_no_esta_disponible(monkeypatch, id_ext):
    fuente, _ = _fuente(monkeypatch, _filas())
    with pytest.raises(MensajeNoDisponible):
        fuente.descargar(MensajeEntrada(id_ext))
    assert de_id_externo("sgdea-reclasificacion:77:EN_PROCESO") == (77, "EN_PROCESO")


def test_sin_replica_la_fuente_queda_apagada(tmp_path):
    assert construir_reclasificaciones(Config(dir_datos=tmp_path)) is None
    assert construir_p1(Config(dir_datos=tmp_path, proveedor_ocr="simulado")).reclasificaciones is None


@pytest.fixture()
def cfg(tmp_path):
    return Config(dir_datos=tmp_path / "datos", proveedor_ocr="simulado", aislar_lectura=False)


def _reclasificacion(monkeypatch, carpeta, radicados=None, cuerpo: str | None = None) -> FuenteCarpeta:
    fuente, _ = _fuente(monkeypatch, _filas(radicados=radicados))
    solicitud, _ = fuente.descargar(MensajeEntrada(id_externo(77, "EN_PROCESO")))
    solicitud.cuerpo = cuerpo or solicitud.cuerpo
    carpeta.mkdir(exist_ok=True)
    (carpeta / "reclasificacion.json").write_text(json.dumps(como_json(solicitud)), encoding="utf-8")
    return FuenteCarpeta(carpeta)


def _analizar(cfg, *fuentes):
    p1 = construir_p1(cfg)
    for fuente in fuentes:
        job_p1.ejecutar(p1, fuente, 10)
    c2 = construir_p2(cfg)
    job_p2.ejecutar(c2)
    reclasificada = next(s for s in (c2.kb.obtener_solicitud(c.solicitud_id) for c in
                                     c2.kb.casos_por_estado(list(EstadoSolicitud), 20))
                         if s.canal == Canal.RECLASIFICACION_PQRD)
    return c2, reclasificada, c2.kb.obtener_caso(reclasificada.id)


def test_entra_al_pipeline_con_el_prellenado_como_evidencia_y_nunca_se_radica(cfg, tmp_path, monkeypatch):
    c2, solicitud, caso = _analizar(cfg, _reclasificacion(monkeypatch, tmp_path / "r"))
    assert caso.estado == EstadoSolicitud.PROPUESTA and caso.radicacion is None
    assert caso.formulario_enviado_en is None and caso.asignacion is None
    assert MotivoRevision.RECLASIFICACION_PQRD.value in caso.motivos_revision
    prellenados = [f for f in c2.kb.fragmentos(solicitud.id) if f.tipo_documento == TipoDocumento.CAMPOS_FORMULARIO]
    assert prellenados and {f.documento_nombre for f in prellenados} == {NOMBRE_PRELLENADO}
    campos = {c.campo: c for c in caso.validacion.campos}
    assert campos["documento_afectado"].valor == "1000000001"
    assert campos["documento_afectado"].fuente == PRELLENADO
    assert campos["documento_afectado"].confianza < 0.9
    p = caso.propuesta
    assert p.decision == DecisionReclasificacion.APROBAR and p.numero_pqrd == "ENT-PQRD-1"
    assert {"direccion_remitente", "fecha_dictamen"} <= set(p.faltantes) and "telefono_remitente" in p.completados
    assert "documento_afectado" not in p.confirmados and not p.cambios


def test_radicado_ml_del_mismo_correo_y_tramite_queda_como_aviso_y_se_propone_aprobar(cfg, tmp_path, monkeypatch):
    radicados = [{"id_radicado": "ENT-ML-1", "fecha_radicacion": datetime(2026, 12, 10, 13, tzinfo=timezone.utc),
                  "tipo_solicitud_id": 3, "mismo_correo": True}]
    _, _, caso = _analizar(cfg, _reclasificacion(monkeypatch, tmp_path / "r", radicados))
    p = caso.propuesta
    assert p.decision == DecisionReclasificacion.APROBAR and [r.numero for r in p.duplicados] == ["ENT-ML-1"]
    assert caso.estado == EstadoSolicitud.PROPUESTA and caso.radicacion is None


def test_correo_ya_recibido_del_mismo_original_queda_enlazado(cfg, tmp_path, monkeypatch):
    correos = tmp_path / "c"
    correos.mkdir()
    (correos / "correo.json").write_text(json.dumps({
        "canal": "correo", "remitente": CORREO, "asunto": ASUNTO, "cuerpo": CUERPO, "id_externo": "graph-1",
        "recibido_en": "2026-12-10T13:50:00+00:00", "enviado_en": "2026-12-10T13:40:00+00:00"}), encoding="utf-8")
    c2, solicitud, caso = _analizar(cfg, FuenteCarpeta(correos), _reclasificacion(monkeypatch, tmp_path / "r"))
    correo = next(s for s in (c2.kb.obtener_solicitud(c.solicitud_id) for c in
                              c2.kb.casos_por_estado(list(EstadoSolicitud), 20)) if s.canal == Canal.CORREO)
    assert solicitud.reclasificacion.correos == [correo.id] and solicitud.duplicado_de is None
    assert caso.propuesta.decision == DecisionReclasificacion.APROBAR
    assert caso.propuesta.correos == [correo.id] and caso.sugerencia is not None


def test_el_documento_confirma_el_prellenado_o_queda_la_diferencia_para_elegir(cfg, tmp_path, monkeypatch):
    igual = CUERPO + " Afectada: Ana Prueba Ficticia, cédula de ciudadanía 1000000001."
    _, _, caso = _analizar(cfg, _reclasificacion(monkeypatch, tmp_path / "r", cuerpo=igual))
    documento = {c.campo: c for c in caso.validacion.campos}["documento_afectado"]
    assert (documento.valor, documento.fuente) == ("1000000001", "documento") and documento.confianza >= 0.9
    assert "documento_afectado" in caso.propuesta.confirmados
    assert [d.campo for d in caso.propuesta.diferencias] == ["tipo_solicitud"]
    assert caso.propuesta.tipo_solicitud == 3

    otro = CUERPO + " Afectada: Ana Prueba Ficticia, cédula de ciudadanía 1000000002."
    _, _, caso = _analizar(Config(dir_datos=tmp_path / "otra", proveedor_ocr="simulado", aislar_lectura=False),
                           _reclasificacion(monkeypatch, tmp_path / "r2", cuerpo=otro))
    documento = {c.campo: c for c in caso.validacion.campos}["documento_afectado"]
    assert (documento.valor, documento.fuente) == ("1000000001", PRELLENADO)
    assert documento.opciones[:2] == ["1000000001", "1000000002"] and documento.confianza < 0.85
    diferencia, = [d for d in caso.propuesta.diferencias if d.campo == "documento_afectado"]
    assert (diferencia.prellenado, diferencia.sugerido) == ("1000000001", "1000000002")
    assert {c.campo: c for c in caso.validacion.campos}["tipo_remitente"].fuente == PRELLENADO
