from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from bq_falso import ConfigConsulta, instalar_modulo

from radicacion.adaptadores.embeddings_local import EmbeddingsLocal
from radicacion.app.contenedor import construir_p1
from radicacion.base_conocimiento.bigquery import BaseConocimientoBigQuery
from radicacion.base_conocimiento.sqlite_local import BaseConocimientoSQLite
from radicacion.config import Config
from radicacion.dominio.modelos import Canal, Caso, EstadoSolicitud, ResultadoRadicacion
from radicacion.p1_recepcion.registro import (
    CAPA_CONTENIDO,
    CAPA_HILO,
    IndiceDeduplicacion,
    crear_solicitud,
    huella_referencia,
)
from radicacion.puertos import MensajeEntrada, RegistroReferencias, TipoIngreso

EXE = b"MZ\x90\x00" + b"\x00" * 64


def _solicitud(id_externo: str, cuerpo: str = "Solicito copia del dictamen del caso 2026-001.",
               anexos=(("dictamen.txt", b"Dictamen de calificacion 2026-001", "text/plain"),), asunto="Copia dictamen"):
    return crear_solicitud(Canal.CORREO, remitente="persona@ejemplo.co", asunto=asunto, cuerpo=cuerpo,
                           anexos=list(anexos), id_externo=id_externo)


def _mensaje(id_externo: str, hilo: str | None = None) -> MensajeEntrada:
    return MensajeEntrada(id_externo, hilo=hilo)


@pytest.fixture()
def crear(tmp_path):
    def _crear():
        return construir_p1(Config(dir_datos=tmp_path / "datos", proveedor_ocr="simulado", aislar_lectura=False))
    return _crear


def _radicar(c, solicitud_id: str, numero: str = "RAD-2026-000123") -> None:
    c.kb.guardar_caso(Caso(solicitud_id=solicitud_id, estado=EstadoSolicitud.RADICADA,
                           radicacion=ResultadoRadicacion(exitoso=True, numero_radicado=numero)))


def test_sqlite_persiste_referencias_entre_instancias(tmp_path):
    ruta = tmp_path / "kb.db"
    a = BaseConocimientoSQLite(ruta, EmbeddingsLocal(dimension=16))
    b = BaseConocimientoSQLite(ruta, EmbeddingsLocal(dimension=16))
    assert isinstance(a, RegistroReferencias)
    assert a.registrar_referencias("sol_1", {CAPA_CONTENIDO: "h1", CAPA_HILO: "h2"}) == {}
    assert b.registrar_referencias("sol_2", {CAPA_CONTENIDO: "h1", CAPA_HILO: "h3"}) == {CAPA_CONTENIDO: ["sol_1"]}
    assert a.registrar_referencias("sol_1", {CAPA_CONTENIDO: "h1"}) == {}
    assert b.buscar_referencias({"x": "h1", "y": "no_existe"}) == {"x": ["sol_1", "sol_2"]}
    a.cerrar()
    c = BaseConocimientoSQLite(ruta, EmbeddingsLocal(dimension=16))
    assert c.buscar_referencias({CAPA_HILO: "h2"}) == {CAPA_HILO: ["sol_1"]}


def test_indice_en_memoria_cumple_el_mismo_contrato():
    indice = IndiceDeduplicacion()
    assert isinstance(indice, RegistroReferencias)
    assert indice.registrar_referencias("s1", {"c": "h"}) == {}
    assert indice.registrar_referencias("s2", {"c": "h"}) == {"c": ["s1"]}
    assert indice.buscar_referencias({"c": "h", "d": "otra"}) == {"c": ["s1", "s2"]}


class ClienteReferencias:
    """Cliente falso que guarda las filas insertadas y responde la consulta de referencias."""

    def __init__(self) -> None:
        self.filas: list[dict[str, Any]] = []
        self.consultas: list[tuple[str, ConfigConsulta]] = []

    def insert_rows_json(self, tabla: str, filas: list[dict], row_ids=None) -> list:
        assert tabla.endswith(".referencias_recepcion")
        self.filas.extend(filas)
        return []

    def query(self, sql: str, job_config: ConfigConsulta) -> SimpleNamespace:
        self.consultas.append((sql, job_config))
        params = {p.name: p for p in job_config.query_parameters}
        huellas = set(params["huellas"].values)
        vistas, resultado = set(), []
        for fila in sorted(self.filas, key=lambda f: (f["huella"], f["registrado_en"], f["solicitud_id"])):
            clave = (fila["huella"], fila["solicitud_id"])
            if fila["huella"] in huellas and clave not in vistas:
                vistas.add(clave)
                resultado.append(fila)
        return SimpleNamespace(result=lambda: resultado)


@pytest.fixture()
def bigquery_falso(monkeypatch):
    instalar_modulo(monkeypatch)


def test_bigquery_persiste_referencias_entre_instancias_con_consulta_parametrizada(bigquery_falso):
    cliente = ClienteReferencias()
    a = BaseConocimientoBigQuery("proyecto-prueba", "kb", EmbeddingsLocal(dimension=16), cliente=cliente, job="p1")
    b = BaseConocimientoBigQuery("proyecto-prueba", "kb", EmbeddingsLocal(dimension=16), cliente=cliente, job="p1")
    hostil = "h' OR '1'='1"
    assert isinstance(a, RegistroReferencias)
    assert a.registrar_referencias("sol_1", {CAPA_CONTENIDO: hostil}) == {}
    assert b.registrar_referencias("sol_2", {CAPA_CONTENIDO: hostil}) == {CAPA_CONTENIDO: ["sol_1"]}
    assert b.buscar_referencias({CAPA_CONTENIDO: hostil}) == {CAPA_CONTENIDO: ["sol_1", "sol_2"]}
    for sql, config in cliente.consultas:
        assert hostil not in sql and "sol_" not in sql
        assert "fecha_registro >= @desde" in sql and config.maximum_bytes_billed
        assert config.labels["job"] == "p1" and config.labels["consulta"] == "referencias"


def test_nueva_y_duplicado_por_contenido_entre_ejecuciones(crear):
    s1, c1 = _solicitud("graph:a")
    assert crear().p1.ingresar(s1, c1, _mensaje("graph:a")).tipo == TipoIngreso.NUEVA
    otra = crear()
    s2, c2 = _solicitud("graph:b", asunto="RV: Copia dictamen")
    ingreso = otra.p1.ingresar(s2, c2, _mensaje("graph:b"))
    assert (ingreso.tipo, ingreso.solicitud_id, ingreso.asociada_a) == (TipoIngreso.DUPLICADO, s2.id, s1.id)
    assert otra.kb.obtener_solicitud(s2.id).duplicado_de == s1.id
    registro = next(e for e in otra.auditoria.eventos(s2.id) if e.etapa == "p1.registro")
    assert registro.detalle["capa_duplicado"] == CAPA_CONTENIDO


def test_mensaje_en_hilo_abierto_es_complemento(crear):
    c = crear()
    s1, c1 = _solicitud("graph:a")
    c.p1.ingresar(s1, c1, _mensaje("graph:a", hilo="conv-1"))
    c.p1.leer(s1.id)
    assert [p.lectura_version for p in c.kb.solicitudes_por_analizar(5)] == [1]
    cuerpo = "Adjunto el certificado laboral pendiente.\n\nEl lun, 1 dic 2026, Ana escribió:\n> Solicito copia"
    s2, c2 = _solicitud("graph:b", cuerpo=cuerpo, anexos=[
        ("dictamen.txt", b"Dictamen de calificacion 2026-001", "text/plain"),
        ("certificado.txt", b"Certificado laboral de la empresa", "text/plain")])
    ingreso = c.p1.ingresar(s2, c2, _mensaje("graph:b", hilo="conv-1"))
    assert (ingreso.tipo, ingreso.solicitud_id, ingreso.asociada_a) == (TipoIngreso.COMPLEMENTO, s1.id, s1.id)
    assert c.kb.obtener_solicitud(s2.id) is None
    anexos = c.kb.obtener_solicitud(s1.id).anexos
    assert [a.nombre for a in anexos] == ["dictamen.txt", "certificado.txt", "mensaje_3.txt"]
    textos = " ".join(f.texto for f in c.kb.fragmentos(s1.id))
    assert "Certificado laboral" in textos and "certificado laboral pendiente" in textos
    propio = " ".join(f.texto for f in c.kb.fragmentos(s1.id) if f.documento_id == anexos[2].id)
    assert "certificado laboral pendiente" in propio and "Solicito copia" not in propio
    assert [(p.solicitud_id, p.lectura_version) for p in c.kb.solicitudes_por_analizar(5)] == [(s1.id, 2)]
    assert c.p1.reanudar("graph:b").tipo == TipoIngreso.COMPLEMENTO


def test_complemento_repetido_es_duplicado(crear):
    c = crear()
    s1, c1 = _solicitud("graph:a")
    c.p1.ingresar(s1, c1, _mensaje("graph:a", hilo="conv-1"))
    nuevo = [("certificado.txt", b"Certificado laboral", "text/plain")]
    s2, c2 = _solicitud("graph:b", cuerpo="Adjunto certificado", anexos=nuevo)
    assert c.p1.ingresar(s2, c2, _mensaje("graph:b", hilo="conv-1")).tipo == TipoIngreso.COMPLEMENTO
    s3, c3 = _solicitud("graph:c", cuerpo="Adjunto certificado", anexos=nuevo)
    ingreso = c.p1.ingresar(s3, c3, _mensaje("graph:c", hilo="conv-1"))
    assert (ingreso.tipo, ingreso.asociada_a) == (TipoIngreso.DUPLICADO, s1.id)


def test_hilo_radicado_con_anexos_nuevos_es_complemento_de_radicado(crear):
    c = crear()
    s1, c1 = _solicitud("graph:a")
    c.p1.ingresar(s1, c1, _mensaje("graph:a", hilo="conv-1"))
    _radicar(c, s1.id)
    s2, c2 = _solicitud("graph:b", cuerpo="Envío soporte adicional", anexos=[
        ("soporte.txt", b"Soporte adicional del caso", "text/plain")])
    ingreso = c.p1.ingresar(s2, c2, _mensaje("graph:b", hilo="conv-1"))
    assert (ingreso.tipo, ingreso.solicitud_id, ingreso.numero_radicado) == \
        (TipoIngreso.COMPLEMENTO_DE_RADICADO, s1.id, "RAD-2026-000123")
    assert [a.nombre for a in c.kb.obtener_solicitud(s1.id).anexos] == ["dictamen.txt", "soporte.txt"]
    agregado = next(e for e in c.auditoria.eventos(s1.id) if e.accion == "anexos_agregados")
    assert agregado.detalle["numero_radicado"].startswith("RAD-2026")
    assert c.p1.reanudar("graph:b").tipo == TipoIngreso.COMPLEMENTO_DE_RADICADO


def test_hilo_radicado_sin_anexos_nuevos_es_duplicado_asociado_al_radicado(crear):
    c = crear()
    s1, c1 = _solicitud("graph:a")
    c.p1.ingresar(s1, c1, _mensaje("graph:a", hilo="conv-1"))
    _radicar(c, s1.id)
    s2, c2 = _solicitud("graph:b", cuerpo="¿Cuál es el estado de mi solicitud?")
    ingreso = c.p1.ingresar(s2, c2, _mensaje("graph:b", hilo="conv-1"))
    assert (ingreso.tipo, ingreso.solicitud_id, ingreso.asociada_a, ingreso.numero_radicado) == \
        (TipoIngreso.DUPLICADO, s2.id, s1.id, "RAD-2026-000123")
    assert c.kb.obtener_solicitud(s2.id).duplicado_de == s1.id


def test_complemento_con_anexo_peligroso_queda_bloqueado_y_sin_leer(crear):
    c = crear()
    s1, c1 = _solicitud("graph:a")
    c.p1.ingresar(s1, c1, _mensaje("graph:a", hilo="conv-1"))
    s2, c2 = _solicitud("graph:b", cuerpo="", anexos=[("factura.pdf", EXE, "application/pdf")])
    c.p1.ingresar(s2, c2, _mensaje("graph:b", hilo="conv-1"))
    anexo = c.kb.obtener_solicitud(s1.id).anexos[-1]
    assert anexo.nombre == "factura.pdf" and anexo.bloqueado
    assert not any(f.documento_id == anexo.id for f in c.kb.fragmentos(s1.id))


def test_reanudar_y_mismo_id_externo(crear):
    c = crear()
    s1, c1 = _solicitud("graph:a")
    c.p1.ingresar(s1, c1, _mensaje("graph:a"))
    reanudado = c.p1.reanudar("graph:a")
    assert (reanudado.tipo, reanudado.solicitud_id, reanudado.reanudada) == (TipoIngreso.NUEVA, s1.id, True)
    assert c.p1.reanudar("graph:otro") is None
    s2, c2 = _solicitud("graph:a", cuerpo="Contenido distinto", anexos=())
    c.p1.recibir(s2, c2)
    registro = next(e for e in c.auditoria.eventos(s2.id) if e.etapa == "p1.registro")
    assert (registro.detalle["duplicado_de"], registro.detalle["capa_duplicado"]) == (s1.id, "id_externo")


def test_huellas_no_guardan_valores_en_claro():
    huella = huella_referencia("hilo", "conv-1")
    assert len(huella) == 64 and "conv" not in huella
    assert huella != huella_referencia("contenido", "conv-1")


def test_texto_propio_sin_el_mensaje_citado():
    from radicacion.p1_recepcion.registro import texto_propio

    outlook = "Adjunto la historia clínica.\n\nDe: Ana Prueba <ana@ejemplo.com>\nEnviado: lunes\nAsunto: Solicitud\n\nTexto anterior"
    assert texto_propio(outlook) == "Adjunto la historia clínica."
    gmail = "Envío el poder.\n\nEl lun, 2 mar 2026, Ana Prueba escribió:\n> Texto anterior\n> sigue"
    assert texto_propio(gmail) == "Envío el poder."


def test_texto_propio_conserva_la_respuesta_intercalada_entre_lineas_citadas():
    from radicacion.p1_recepcion.registro import texto_propio

    cuerpo = ("Respondo abajo.\n\nEl lun, 2 mar 2026, Ana Prueba escribió:\n> ¿Cuál es su número de siniestro?\n"
              "Es el 501234563.\n> ¿Tiene el dictamen?\nSí, lo adjunto.\n")
    propio = texto_propio(cuerpo)
    assert "Es el 501234563." in propio and "Sí, lo adjunto." in propio and "¿Cuál" not in propio
