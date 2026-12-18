from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timezone

from radicacion.adaptadores.ejemplos_sqlite import EjemploIndexado, EjemplosSQLite
from radicacion.adaptadores.embeddings_local import EmbeddingsLocal
from radicacion.app.carga_reclasificaciones import cargar, etiqueta, id_ejemplo
from radicacion.base_conocimiento.ejemplos import IndiceEjemplos, Seudonimizador
from radicacion.dominio.modelos import (
    Canal,
    DecisionReclasificacion,
    OrigenReclasificacion,
    PertinenciaReclasificacion,
)
from radicacion.p1_recepcion.registro import crear_solicitud
from radicacion.p2_analisis import pertinencia
from radicacion.p2_analisis.reclasificacion import no_corresponde
from radicacion.puertos import EjemploClasificacion

COPIAS = "La EPS solicita copia del dictamen y de la constancia de envío del expediente a la junta regional."
CALIFICACION = "Solicito la calificación de pérdida de capacidad laboral por enfermedad laboral, adjunto historia clínica."


def _fila(i: int, estado: str, texto: str, respuesta: str | None = None, dia: int = 1) -> dict:
    return {"id": i, "estado": estado, "fecha_solicitud": datetime(2026, 10, dia, tzinfo=timezone.utc),
            "fecha_respuesta": datetime(2026, 10, dia + 1, tzinfo=timezone.utc), "motivo_rechazo": respuesta,
            "motivo_reclasificacion": "Corresponde a Medicina Laboral", "nota": None, "numero_pqrd": f"ENT2026{i:08d}",
            "texto_pqrd": texto + f" Ver ENT2026{i + 100:08d}.", "asunto_original": None, "descripcion": None,
            "nombre_remitente": "Rosa Ficticia Prueba", "nombre_afectado": None}


class _Fuente:
    def __init__(self, filas):
        self.filas = filas

    def decididas(self, desde, hasta):
        return self.filas


def _solicitud(texto: str, dia: int = 20):
    s, _ = crear_solicitud(Canal.RECLASIFICACION_PQRD, asunto="Reclasificación del radicado ENT-9", cuerpo=texto,
                           recibido_en=datetime(2026, 10, dia, tzinfo=timezone.utc))
    s.reclasificacion = OrigenReclasificacion(id=9, estado="EN_PROCESO", numero_pqrd="ENT-9", motivo="Para ML")
    return s


class _IA:
    nombre = "prueba"

    def __init__(self, respuesta: dict):
        self.respuesta, self.pedidos = respuesta, []

    def generar(self, sistema: str, usuario: str) -> str:
        self.pedidos.append((sistema, usuario))
        return json.dumps(self.respuesta)


def test_la_carga_separa_los_rechazos_por_contenido_de_los_de_tramite(tmp_path):
    assert etiqueta(_fila(1, "APROBADA", CALIFICACION)) == pertinencia.APROBADA
    assert etiqueta(_fila(2, "RECHAZADA", COPIAS, "EPS solicita copia de documentos, no corresponde a ML")) \
        == pertinencia.RECHAZADA
    assert etiqueta(_fila(3, "RECHAZADA", COPIAS, "Vencimiento del plazo de respuesta")) is None
    assert etiqueta(_fila(4, "RECHAZADA", COPIAS, "Se rechaza: no cuenta con la justificación del motivo")) is None
    assert etiqueta(_fila(5, "RECHAZADA", CALIFICACION, "Pertenece a ML pero está duplicado con ENT-1")) \
        == pertinencia.APROBADA
    filas = [_fila(1, "APROBADA", CALIFICACION),
             _fila(2, "RECHAZADA", COPIAS + " Firma Rosa Ficticia Prueba",
                   "EPS Rosa Ficticia Prueba solicita copia, no corresponde a ML, ver ENT20260000000001. QXYZ"),
             _fila(3, "RECHAZADA", COPIAS, "Vencimiento del plazo de respuesta"), _fila(6, "APROBADA", CALIFICACION)]
    destino = EjemplosSQLite(tmp_path / "r.db")
    resumen = cargar(_Fuente(filas), destino, EmbeddingsLocal(), lexico=[], desde=date(2026, 1, 1),
                     hasta=date(2026, 12, 1), excluir={6})
    assert resumen["conteo"] == {"medicina_laboral": 1, "no_medicina_laboral": 1, "rechazos_de_tramite": 1,
                                 "excluidos": 1, "cargados": 2}
    rechazo = destino.etiquetas([id_ejemplo(2)])[id_ejemplo(2)]
    assert rechazo.respuesta == "EPS [nombre] solicita copia, no corresponde a ML, ver [radicado]" and rechazo.fecha == "2026-10-02"
    assert "Rosa" not in rechazo.texto and "ENT2026" not in rechazo.texto and "[radicado]" in rechazo.texto
    assert cargar(_Fuente(filas), destino, EmbeddingsLocal(), lexico=[], desde=date(2026, 1, 1),
                  hasta=date(2026, 12, 1))["conteo"]["ya_cargados"] == 2


def test_indice_anterior_sin_respuesta_se_actualiza_al_abrirlo(tmp_path):
    ruta = tmp_path / "viejo.db"
    con = sqlite3.connect(ruta)
    con.execute("CREATE TABLE ejemplos (secuencia INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE, "
                "texto TEXT NOT NULL, texto_compacto TEXT NOT NULL, tipo_gestion TEXT NOT NULL, subtipo TEXT, "
                "tipo_remitente TEXT, fecha TEXT)")
    con.commit()
    con.close()
    indice = EjemplosSQLite(ruta)
    indice.guardar([EjemploIndexado("e1", "texto", "medicina_laboral", fecha="2026-01-02")], [[1.0, 0.0]], "m")
    assert indice.etiquetas(["e1"])["e1"] == EjemploClasificacion("texto", "medicina_laboral", fecha="2026-01-02")


def test_solo_casos_decididos_antes_de_la_solicitud_y_la_respuesta_de_ml_va_al_pedido(tmp_path):
    filas = [_fila(i, "RECHAZADA", COPIAS, "EPS solicita copia, no corresponde a ML", dia=i) for i in (1, 2)]
    filas += [_fila(30, "RECHAZADA", COPIAS, "EPS solicita copia, no corresponde a ML", dia=25)]
    destino = EjemplosSQLite(tmp_path / "r.db")
    cargar(_Fuente(filas), destino, EmbeddingsLocal(), lexico=[], desde=date(2026, 1, 1), hasta=date(2026, 12, 1))
    indice = IndiceEjemplos(destino, EmbeddingsLocal())
    solicitud = _solicitud(COPIAS)
    parecidas = pertinencia.parecidas(indice, solicitud, Seudonimizador([], dominio=[]))
    assert sorted(e.fecha for e in parecidas) == ["2026-10-02", "2026-10-03"]
    ia = _IA({"corresponde": False, "confianza": 0.9, "motivo": "La EPS pide copias de documentos."})
    resultado = pertinencia.evaluar(ia, solicitud, parecidas, {3: "Calificación de PCL"})
    assert resultado == PertinenciaReclasificacion(corresponde=False, confianza=0.9,
                                                   motivo="La EPS pide copias de documentos.", parecidas=2,
                                                   parecidas_rechazadas=2)
    _, usuario = ia.pedidos[0]
    assert "<<<DATOS SOLICITUD" in usuario and "<<<DATOS CASO 1" in usuario
    assert "Respondió: EPS solicita copia, no corresponde a ML" in usuario and "rechazó 2" in usuario


def test_respuesta_sin_decision_no_propone_rechazar():
    resultado = pertinencia.evaluar(_IA({"motivo": "sin datos"}), _solicitud(CALIFICACION), [])
    assert resultado.corresponde is None and resultado.confianza == 0.0 and not no_corresponde(resultado)


def test_decision_por_la_ia_o_por_los_casos_parecidos_rechazados():
    assert not no_corresponde(None)
    assert not no_corresponde(PertinenciaReclasificacion(corresponde=False, confianza=0.6, parecidas=8))
    assert no_corresponde(PertinenciaReclasificacion(corresponde=False, confianza=0.9, parecidas=8))
    assert no_corresponde(PertinenciaReclasificacion(corresponde=True, confianza=0.9, parecidas=8,
                                                     parecidas_rechazadas=2))
    assert not no_corresponde(PertinenciaReclasificacion(corresponde=True, confianza=0.9, parecidas=8,
                                                         parecidas_rechazadas=1))
    assert DecisionReclasificacion.RECHAZAR_NO_ML.value == "rechazar_no_ml"
