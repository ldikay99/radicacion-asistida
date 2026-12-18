from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest
from bq_falso import ConfigConsulta, instalar_modulo, parametros

from radicacion.adaptadores.fuente_formulario_web import (
    CANAL_WEB,
    OBLIGATORIOS,
    FuenteFormularioWebSGDEA,
    RadicadoAfectado,
    RadicadoWeb,
    duplicados,
    revisar,
)

FECHA = datetime(2026, 12, 10, 15, 0, tzinfo=timezone.utc)


def _completo(**cambios: Any) -> RadicadoWeb:
    datos = dict(
        numero="ENT-ML-1", fecha=FECHA, tipo_solicitud="Calificación de origen", tipo_evento=1,
        descripcion="Solicito la calificación de pérdida de capacidad laboral.", fecha_dictamen=date(2026, 11, 20),
        tipo_remitente=1, nombre_remitente="Lucía Prueba Ficticia", correo_remitente="lucia@ficticio.example",
        telefono_remitente="3000000001", tipo_documento_afectado=1, documento_afectado="1000000001",
        nombre_afectado="Mario Inventado Pérez", municipio_afectado=11001)
    datos.update(cambios)
    return RadicadoWeb(**datos)


def _otro(numero: str, horas: float, canal: int | None = 1, tipo: int | None = 1,
          documento: str = "1000000001") -> RadicadoAfectado:
    return RadicadoAfectado(numero, FECHA + timedelta(hours=horas), canal, tipo, documento)


def test_radicado_completo_sin_faltantes_ni_incoherencias():
    r = revisar(_completo(), [])
    assert r.faltantes == [] and r.incoherencias == [] and r.duplicados == []


def test_radicado_con_faltantes_lista_las_etiquetas():
    r = revisar(_completo(tipo_solicitud=None, documento_afectado=None, correo_remitente=None,
                          telefono_remitente=None), [])
    assert r.faltantes == [OBLIGATORIOS["tipo_solicitud"], OBLIGATORIOS["documento_afectado"],
                           OBLIGATORIOS["contacto"]]


def test_documento_sin_tipo_cuenta_como_faltante():
    r = revisar(_completo(tipo_documento_afectado=None), [])
    assert r.faltantes == [OBLIGATORIOS["documento_afectado"]]


def test_incoherencias_detectadas():
    r = revisar(_completo(correo_remitente="lucia.ficticio.example", telefono_remitente="300",
                          nombre_afectado="Mario 2 Inventado", descripcion="Ayuda",
                          fecha_dictamen=date(2026, 12, 11)), [])
    assert r.faltantes == []
    assert r.incoherencias == [
        "El correo de quien radica no tiene forma de correo",
        "El teléfono de quien radica no tiene entre 7 y 12 dígitos",
        "El nombre del afectado tiene números",
        "La descripción es muy corta para saber qué se pide",
        "La fecha del dictamen es posterior a la radicación",
    ]


def test_duplicado_por_correo_dentro_de_la_ventana():
    salida = duplicados(_completo(), [_otro("ENT-ML-2", 10)])
    assert salida == [{"numero": "ENT-ML-2", "fecha": (FECHA + timedelta(hours=10)).isoformat(),
                       "horas": 10.0, "canal": "correo"}]


@pytest.mark.parametrize("otro", [
    _otro("ENT-ML-3", 80),
    _otro("ENT-ML-1", 1),
    _otro("ENT-ML-4", 2, tipo=2),
    _otro("ENT-ML-5", 2, documento="1000000002"),
], ids=["fuera_de_ventana", "mismo_numero", "otro_tipo_documento", "otro_documento"])
def test_no_es_duplicado(otro):
    assert duplicados(_completo(), [otro]) == []


class ClienteFalso:

    def __init__(self, recientes: list[dict[str, Any]], afectados: list[dict[str, Any]] | None = None) -> None:
        self.respuestas = [recientes, afectados or []]
        self.consultas: list[tuple[str, ConfigConsulta]] = []

    def query(self, sql: str, job_config: ConfigConsulta) -> SimpleNamespace:
        filas = self.respuestas[len(self.consultas)]
        self.consultas.append((sql, job_config))
        return SimpleNamespace(result=lambda: filas)


@pytest.fixture()
def bigquery_falso(monkeypatch):
    instalar_modulo(monkeypatch)


def _fila(numero: str, usuario: int, documento: str | None = "1000000001") -> dict[str, Any]:
    return {"id_radicado": numero, "fecha_radicacion": FECHA, "usuario_creador": usuario,
            "tipo_solicitud": "Calificación de origen", "tipo_evento_id": 1,
            "descripcion": "Solicito la calificación de pérdida de capacidad laboral.", "siniestro": None,
            "fecha_dictamen": "2026-11-20", "tipo_remitente_id": 1, "nombre_remitente": "Lucía Prueba Ficticia",
            "correo_remitente": "LUCIA@FICTICIO.EXAMPLE", "telefono_remitente": "3000000001",
            "tipo_documento_afectado": 1, "documento_afectado": documento,
            "nombre_afectado": "Mario Inventado Pérez", "correo_afectado": None, "telefono_afectado": None,
            "municipio_afectado": 11001}


def test_recientes_consulta_canal_web_con_tope_y_marca_origen(bigquery_falso):
    afectados = [{"id_radicado": "ENT-ML-9", "fecha_radicacion": FECHA - timedelta(hours=10),
                  "canal_radicacion_id": 1, "tipo_documento_id": 1, "numero_documento": "1000000001"}]
    cliente = ClienteFalso([_fila("ENT-ML-1", 7), _fila("ENT-ML-2", 8)], afectados)
    fuente = FuenteFormularioWebSGDEA("proyecto-prueba", "replica", cliente=cliente, max_bytes_facturados=12345)
    radicados = fuente.recientes(FECHA - timedelta(days=1), FECHA + timedelta(hours=1), usuario_web=7)

    assert len(cliente.consultas) == 2
    for sql, config in cliente.consultas:
        assert sql.lstrip().upper().startswith("SELECT")
        assert not any(p in sql.upper() for p in ("INSERT ", "UPDATE ", "DELETE ", "MERGE ", "DROP "))
        assert config.maximum_bytes_billed == 12345
    assert parametros(cliente.consultas[0][1])["canal"] == CANAL_WEB
    assert parametros(cliente.consultas[1][1])["documentos"] == ["1000000001"]
    assert [r.del_formulario for r in radicados] == [True, False]
    assert radicados[0].correo_remitente == "lucia@ficticio.example"
    assert radicados[0].fecha_dictamen == date(2026, 11, 20)
    assert radicados[0].faltantes == [] and radicados[0].incoherencias == []
    assert [d["numero"] for d in radicados[0].duplicados] == ["ENT-ML-9"]
    assert radicados[0].duplicados[0]["canal"] == "correo"


def test_recientes_sin_documentos_no_consulta_afectados(bigquery_falso):
    cliente = ClienteFalso([_fila("ENT-ML-1", 7, documento=None)])
    fuente = FuenteFormularioWebSGDEA("proyecto-prueba", "replica", cliente=cliente)
    radicados = fuente.recientes(FECHA - timedelta(days=1), FECHA + timedelta(hours=1))

    assert len(cliente.consultas) == 1
    assert radicados[0].del_formulario is True
    assert radicados[0].faltantes == [OBLIGATORIOS["documento_afectado"]]


def test_cargue_de_dictamen_con_descripcion_corta_no_es_incoherente():
    r = RadicadoWeb(numero="ENT-ML-20", fecha=datetime(2026, 12, 1, tzinfo=timezone.utc),
                    tipo_solicitud="Juntas de calificación", descripcion="Dictamen")
    assert "La descripción es muy corta para saber qué se pide" not in revisar(r, []).incoherencias
