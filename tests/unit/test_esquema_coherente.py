"""Esquema de BigQuery (infra/bigquery/esquema.sql) contra las columnas que escriben y leen los adaptadores."""
from __future__ import annotations

import json
import re
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from bq_falso import Escalar, instalar_modulo

from radicacion.adaptadores.auditoria_bigquery import AuditoriaBigQuery
from radicacion.adaptadores.ejemplos_bigquery import EjemplosBigQuery
from radicacion.adaptadores.ejemplos_sqlite import EjemploIndexado
from radicacion.adaptadores.embeddings_local import EmbeddingsLocal
from radicacion.adaptadores.parametros_bigquery import ParametrosBigQuery
from radicacion.base_conocimiento import tablas
from radicacion.base_conocimiento.bigquery import BaseConocimientoBigQuery
from radicacion.base_conocimiento.sqlite_local import BaseConocimientoSQLite
from radicacion.base_conocimiento.texto import preparar_consulta
from radicacion.config import RAIZ
from radicacion.dominio.modelos import (
    Canal,
    Caso,
    DatoExtraido,
    EstadoCampo,
    EstadoSolicitud,
    EventoAuditoria,
    Evidencia,
    Fragmento,
    LecturaPagina,
    ResultadoValidacion,
    Solicitud,
    TipoDocumento,
)
from radicacion.puertos import FiltroCaso

SOL = "sol_esquema"
FECHA = date(2026, 12, 1)
MOMENTO = datetime(2026, 12, 1, 8, tzinfo=UTC)
MANUALES: set[tuple[str, str]] = set()
# La base local guarda el modelo completo en `datos` y numera las filas con `secuencia`.
LOCALES = {"solicitudes": {"id"}, "fragmentos": {"secuencia", "id"}, "datos_extraidos": {"secuencia"},
           "referencias_recepcion": {"secuencia"}, "verificaciones_externas": {"secuencia"},
           "paginas_leidas": {"secuencia"}}
SOLO_LOCALES = {"vectores", "sqlite_sequence"}
AFINIDAD = {"TEXT": {"STRING", "DATE", "TIMESTAMP", "JSON"}, "INTEGER": {"INT64", "BOOL"}, "REAL": {"FLOAT64"}}


def esquema() -> dict[str, dict[str, tuple[str, bool]]]:
    texto = RAIZ.joinpath("infra", "bigquery", "esquema.sql").read_text(encoding="utf-8")
    resultado = {}
    for nombre, cuerpo in re.findall(r"CREATE TABLE IF NOT EXISTS `\$\{PROYECTO\}\.\$\{DATASET\}\.(\w+)` \((.*?)\n\)",
                                     texto, re.DOTALL):
        columnas = {}
        for linea in cuerpo.splitlines():
            definicion = linea.split("--")[0].strip().rstrip(",")
            if definicion:
                m = re.fullmatch(r"(\w+)\s+(ARRAY<\w+>|\w+)(\s+NOT NULL)?", definicion)
                assert m, definicion
                columnas[m[1]] = (m[2], bool(m[3]))
        resultado[nombre] = columnas
    return resultado


ESQUEMA = esquema()
SIN_PARTICION = {tablas.CANDADOS_CORRIDA, tablas.PARAMETROS_NEGOCIO, tablas.EJEMPLOS_CLASIFICACION,
                 tablas.EJEMPLOS_LEXICO, tablas.EJEMPLOS_RECLASIFICACION}
AGRUPABLES = {"STRING", "INT64", "BOOL", "DATE", "TIMESTAMP"}


def opciones() -> dict[str, dict[str, Any]]:
    texto = RAIZ.joinpath("infra", "bigquery", "esquema.sql").read_text(encoding="utf-8")
    resultado = {}
    for nombre, cola in re.findall(r"CREATE TABLE IF NOT EXISTS `\$\{PROYECTO\}\.\$\{DATASET\}\.(\w+)` \(.*?\n\)(.*?);",
                                   texto, re.DOTALL):
        particion = re.search(r"PARTITION BY (\w+)", cola)
        cluster = re.search(r"CLUSTER BY ([\w, ]+)", cola)
        resultado[nombre] = {"particion": particion[1] if particion else None,
                             "cluster": [c.strip() for c in cluster[1].split(",")] if cluster else [],
                             "filtro": "require_partition_filter = TRUE" in cola, "descripcion": "description =" in cola}
    return resultado


OPCIONES = opciones()


class Registro:
    """Cliente de BigQuery falso que guarda cada consulta y cada fila insertada."""

    def __init__(self) -> None:
        self.consultas: list[tuple[str, list[Any]]] = []
        self.filas: list[tuple[str, dict[str, Any]]] = []

    def query(self, sql: str, job_config) -> SimpleNamespace:
        self.consultas.append((sql, job_config.query_parameters))
        filas = self._responder(sql)
        return SimpleNamespace(result=lambda: filas, num_dml_affected_rows=0)

    def insert_rows_json(self, tabla: str, filas: list[dict], row_ids: list[str]) -> list:
        self.filas += [(tabla.rsplit(".", 1)[1], f) for f in filas]
        return []

    @staticmethod
    def _responder(sql: str) -> list[dict[str, Any]]:
        if sql.startswith("SELECT fecha_recepcion"):
            return [{"fecha_recepcion": FECHA}]
        if "AS escaneada" in sql:
            return [{"solicitud": Solicitud(id=SOL, canal=Canal.CORREO).model_dump_json(), "caso": CASO.model_dump_json(),
                     "actualizado_en": MOMENTO, "escaneada": True}]
        if "AS fragmentos" in sql:
            return [{"solicitud": None, "fragmentos": [], "datos": [], "lecturas": 0}]
        if sql.startswith("SELECT corrida_id"):
            return [{"corrida_id": "otra", "vence_en": MOMENTO, "actualizado_en": MOMENTO}]
        if f".{tablas.CASOS}`" in sql and "TO_JSON_STRING(datos) AS datos" in sql:
            return [{"solicitud_id": SOL, "fecha_recepcion": FECHA, "datos": CASO.model_dump_json()}]
        if f".{tablas.SOLICITUDES}`" in sql and "TO_JSON_STRING(datos) AS datos" in sql:
            return [{"datos": Solicitud(id=SOL, canal=Canal.CORREO).model_dump_json()}]
        if sql.startswith("SELECT solicitud_id, fecha_recepcion"):
            return [{"solicitud_id": SOL, "fecha_recepcion": FECHA}]
        return []


CASO = Caso(solicitud_id=SOL, estado=EstadoSolicitud.EN_ANALISIS, validacion=ResultadoValidacion(
    valido=True, campos=[EstadoCampo(campo="documento_afectado", valor="ab-12345")]))
SIN_CONSULTA = {"buscar", "candidatos", "por_ids", "primeros", "huella_documento", "recuperador", "proyecto",
                "dataset", "ventana_dias", "olvidar", "al_guardar_caso"}


def ejercitar_base(kb: BaseConocimientoBigQuery) -> set[str]:
    fragmento = Fragmento(id="f1", solicitud_id=SOL, documento_id="anx_1", documento_nombre="a.pdf",
                          tipo_documento=TipoDocumento.ANEXO, pagina=1, texto="Dictamen 2024-1",
                          origen_texto="ocr", confianza_lectura=0.9)
    dato = DatoExtraido(campo="documento_afectado", valor="1", evidencia=Evidencia(
        fragmento_id="f1", documento_nombre="a.pdf", pagina=1, cita="1"))
    pagina = LecturaPagina(documento_id="anx_1", documento_nombre="a.pdf", origen_texto="ocr", estado="aceptada",
                           pagina=1, total_paginas=1, confianza_lectura=0.9, giro=90)
    llamadas = {
        "obtener_solicitud": lambda: kb.obtener_solicitud(SOL),
        "guardar_solicitud": lambda: kb.guardar_solicitud(Solicitud(id=SOL, canal=Canal.CORREO, recibido_en=MOMENTO)),
        "filas_de_casos": lambda: [kb.filas_de_casos(None), kb.filas_de_casos(MOMENTO)],
        "filas_por_id": lambda: kb.filas_por_id([SOL]),
        "fragmentos_de": lambda: kb.fragmentos_de([SOL]),
        "solicitudes_por_releer": lambda: kb.solicitudes_por_releer(5),
        "obtener_fragmento": lambda: kb.obtener_fragmento("f1"),
        "fragmentos": lambda: kb.fragmentos(SOL),
        "guardar_fragmentos": lambda: kb.guardar_fragmentos([fragmento]),
        "guardar_datos": lambda: kb.guardar_datos(SOL, [dato]),
        "datos": lambda: kb.datos(SOL),
        "lectura_completa": lambda: kb.lectura_completa(SOL),
        "marcar_lectura_completa": lambda: kb.marcar_lectura_completa(SOL),
        "guardar_paginas": lambda: kb.guardar_paginas(SOL, [pagina]),
        "paginas_leidas": lambda: kb.paginas_leidas(SOL),
        "obtener_caso": lambda: kb.obtener_caso(SOL),
        "guardar_caso": lambda: kb.guardar_caso(CASO),
        "actualizar_caso": lambda: kb.actualizar_caso(CASO, 0),
        "recalcular_huellas": kb.recalcular_huellas,
        "casos_por_estado": lambda: [kb.casos_por_estado([EstadoSolicitud.EN_ANALISIS], 5, filtro=f) for f in FiltroCaso],
        "casos_por_conciliar": lambda: kb.casos_por_conciliar(MOMENTO, 5),
        "solicitudes_por_radicado": lambda: kb.solicitudes_por_radicado(["ENT1"]),
        "conciliaciones_pendientes_por_documento":
            lambda: kb.conciliaciones_pendientes_por_documento("AB12345", FECHA, FECHA),
        "adquirir_candado": lambda: kb.adquirir_candado("p2", "corrida", 60),
        "renovar_candado": lambda: kb.renovar_candado("p2", "corrida", 60),
        "liberar_candado": lambda: kb.liberar_candado("p2", "corrida"),
        "marcar_lista": lambda: kb.marcar_lista(SOL),
        "marcar_lectura_nueva": lambda: kb.marcar_lectura_nueva(SOL),
        "solicitudes_por_analizar": lambda: kb.solicitudes_por_analizar(5),
        "registrar_referencias": lambda: kb.registrar_referencias(SOL, {"contenido": "h1"}),
        "buscar_referencias": lambda: kb.buscar_referencias({"contenido": "h1"}),
        "leer_verificaciones": lambda: kb.leer_verificaciones(["h1"], MOMENTO),
        "guardar_verificaciones": lambda: kb.guardar_verificaciones({"h1": {"resultado": "registrada"}}),
    }
    for llamada in llamadas.values():
        llamada()
    kb.candidatos(SOL, preparar_consulta("dictamen"), [0.0] * 16, 5, 0.1)
    return set(llamadas)


@pytest.fixture()
def registro(monkeypatch) -> Registro:
    instalar_modulo(monkeypatch)
    cliente = Registro()
    kb = BaseConocimientoBigQuery("proyecto-prueba", "kb", EmbeddingsLocal(dimension=16), cliente=cliente, job="p2",
                                  llave_seudonimo=b"s" * 32)
    llamados = ejercitar_base(kb)
    publicos = {n for n in dir(kb) if not n.startswith("_")}
    assert publicos - SIN_CONSULTA == llamados, "método nuevo de la base: agregarlo a ejercitar_base"
    auditoria = AuditoriaBigQuery("proyecto-prueba", "kb", b"a" * 32, cliente, job="p2")
    auditoria.registrar(EventoAuditoria(solicitud_id=SOL, etapa="p1", accion="lectura", actor="sistema"))
    auditoria.eventos(SOL)
    auditoria.eventos_de([SOL])
    auditoria.verificar_rango(FECHA, FECHA)
    auditoria.verificar_contra_resguardo("kb_resguardo", FECHA, FECHA, FECHA)
    parametros = ParametrosBigQuery("proyecto-prueba", "kb", cliente, job="p2")
    parametros.leer()
    parametros.escribir("radicar_activo", False, "bandeja/radicador.uno", "mantenimiento")
    ejemplos = EjemplosBigQuery("proyecto-prueba", "kb", cliente)
    ejemplos.ids()
    ejemplos.guardar([EjemploIndexado("e1", "texto", "medicina_laboral", "controversia", "afectado", "2026-08-04")],
                     [[0.1, 0.2]], "modelo-v1")
    ejemplos.modelo_vectores()
    ejemplos.guardar_lexico(["ana"])
    ejemplos.lexico()
    reclasificaciones = EjemplosBigQuery("proyecto-prueba", "kb", cliente, tabla=tablas.EJEMPLOS_RECLASIFICACION)
    reclasificaciones.ids()
    reclasificaciones.guardar([EjemploIndexado("r1", "texto", "no_medicina_laboral", fecha="2026-08-04",
                                               respuesta="eps solicita copia")], [[0.1, 0.2]], "modelo-v1")
    reclasificaciones.etiquetas(["r1"])
    return cliente


def identificadores(sql: str) -> tuple[list[str], set[str], set[str]]:
    # La instantánea del resguardo (eventos_auditoria_AAAAMMDD) tiene el esquema de su tabla.
    referidas = [re.sub(r"_\d{8}$", "", t) for t in re.findall(r"`[^`]*\.(\w+)`", sql)]
    limpio = re.sub(r"`[^`]*`|'[^']*'|@\w+", " ", sql)
    limpio = re.sub(r"\bdatos(\.\w+)+", "datos", limpio)
    alias = set(re.findall(r"\bAS\s+([a-z_]\w*)", limpio))
    return referidas, set(re.findall(r"\b[a-z_][a-z0-9_]*\b", limpio)), alias


def _compatible(tipo: str, valor: Any) -> bool:
    if tipo.startswith("ARRAY<"):
        return isinstance(valor, list) and all(_compatible(tipo[6:-1], v) for v in valor)
    comprobar = {
        "STRING": lambda v: isinstance(v, str),
        "INT64": lambda v: isinstance(v, int) and not isinstance(v, bool),
        "FLOAT64": lambda v: isinstance(v, int | float) and not isinstance(v, bool),
        "BOOL": lambda v: isinstance(v, bool),
        "DATE": lambda v: isinstance(v, str) and date.fromisoformat(v) is not None,
        "TIMESTAMP": lambda v: isinstance(v, str) and datetime.fromisoformat(v) is not None,
        "JSON": lambda v: isinstance(v, str) and json.loads(v) is not None,
    }
    return comprobar[tipo](valor)


def test_las_tablas_del_esquema_son_las_del_codigo():
    assert set(ESQUEMA) == tablas.TODAS


def test_filas_insertadas_con_todas_las_columnas_y_su_tipo(registro):
    insertadas = {t for t, _ in registro.filas}
    assert insertadas == {tablas.FRAGMENTOS, tablas.DATOS_EXTRAIDOS, tablas.LECTURAS_COMPLETAS, tablas.PAGINAS_LEIDAS,
                          tablas.REFERENCIAS_RECEPCION, tablas.VERIFICACIONES_EXTERNAS, tablas.EVENTOS_AUDITORIA,
                          tablas.EJEMPLOS_CLASIFICACION, tablas.EJEMPLOS_LEXICO, tablas.EJEMPLOS_RECLASIFICACION}
    for tabla, fila in registro.filas:
        assert set(fila) == set(ESQUEMA[tabla]), tabla
        for columna, valor in fila.items():
            tipo, obligatoria = ESQUEMA[tabla][columna]
            assert (valor is None and not obligatoria) or _compatible(tipo, valor), (tabla, columna, valor)


def test_consultas_solo_usan_columnas_del_esquema_con_su_tipo(registro):
    for sql, parametros in registro.consultas:
        referidas, nombres, alias = identificadores(sql)
        assert referidas and set(referidas) <= set(ESQUEMA), sql
        columnas = {c: t for tabla in referidas for c, (t, _) in ESQUEMA[tabla].items()}
        assert nombres - alias <= set(columnas), (nombres - alias - set(columnas), sql)
        for p in parametros:
            if isinstance(p, Escalar) and p.name in columnas and p.name in nombres:
                assert p.type_ == columnas[p.name] or (columnas[p.name], p.type_) == ("JSON", "STRING"), (p.name, sql)


def test_cada_columna_del_esquema_se_usa(registro):
    usadas = {(t, c) for t, fila in registro.filas for c in fila}
    for sql, _ in registro.consultas:
        referidas, nombres, _ = identificadores(sql)
        usadas |= {(t, c) for t in referidas for c in nombres if c in ESQUEMA[t]}
    todas = {(t, c) for t, columnas in ESQUEMA.items() for c in columnas}
    assert todas - usadas == MANUALES


def test_base_local_con_los_mismos_nombres_que_bigquery():
    kb = BaseConocimientoSQLite(":memory:", EmbeddingsLocal(dimension=16))
    locales = {n for (n,) in kb._consultar("SELECT name FROM sqlite_master WHERE type = 'table'")
               if not n.startswith("fragmentos_fts")}
    assert locales - SOLO_LOCALES <= tablas.TODAS
    for tabla in locales - SOLO_LOCALES:
        columnas = {c[1]: c[2] for c in kb._consultar(f"PRAGMA table_info({tabla})")}
        propias = set(columnas) - LOCALES.get(tabla, set()) - {"datos"}
        assert propias <= set(ESQUEMA[tabla]), (tabla, propias - set(ESQUEMA[tabla]))
        for columna in propias:
            assert ESQUEMA[tabla][columna][0] in AFINIDAD[columnas[columna]], (tabla, columna)
    paginas = {c[1] for c in kb._consultar(f"PRAGMA table_info({tablas.PAGINAS_LEIDAS})")} - {"secuencia"}
    assert paginas == set(ESQUEMA[tablas.PAGINAS_LEIDAS]) - {"fecha_recepcion", "insertado_en"}
    kb.cerrar()


def test_particion_cluster_y_opciones_de_cada_tabla():
    assert set(OPCIONES) == set(ESQUEMA)
    assert {t for t, o in OPCIONES.items() if o["particion"] is None} == SIN_PARTICION
    for tabla, o in OPCIONES.items():
        assert o["descripcion"], tabla
        if o["particion"] is not None:
            assert ESQUEMA[tabla][o["particion"]] == ("DATE", True), tabla
            assert o["filtro"], tabla
        assert len(o["cluster"]) <= 4, tabla
        for columna in o["cluster"]:
            assert ESQUEMA[tabla][columna][0] in AGRUPABLES, (tabla, columna)


def test_retencion_cubre_exactamente_las_tablas_particionadas():
    texto = RAIZ.joinpath("infra", "bigquery", "retencion.sql").read_text(encoding="utf-8")
    sentencias = re.findall(r"ALTER TABLE `\$\{PROYECTO\}\.\$\{DATASET\}\.(\w+)`\s+SET OPTIONS "
                            r"\(partition_expiration_days = \$\{RETENCION_(\w+)\}\);", texto)
    assert len(sentencias) == texto.count("ALTER TABLE")
    assert sorted(t for t, _ in sentencias) == sorted(t for t, o in OPCIONES.items() if o["particion"])
    assert all(v == t.upper() for t, v in sentencias)


def test_cada_consulta_filtra_la_particion_de_cada_tabla_que_lee(registro):
    filtro = r"\b(?:\w+\.)?{}\s*(?:(?:=|>=|<=)\s*@\w+|BETWEEN\s+@\w+\s+AND\s+@\w+|IN\s+UNNEST\(@\w+\))"
    for sql, _ in registro.consultas:
        referidas, _, _ = identificadores(sql)
        por_columna: dict[str, int] = {}
        for tabla in referidas:
            if OPCIONES[tabla]["particion"]:
                por_columna[OPCIONES[tabla]["particion"]] = por_columna.get(OPCIONES[tabla]["particion"], 0) + 1
        for columna, lecturas in por_columna.items():
            assert len(re.findall(filtro.format(columna), sql)) >= lecturas, (columna, sql)


def test_permisos_de_terraform_sobre_tablas_del_esquema():
    texto = RAIZ.joinpath("infra", "terraform", "main.tf").read_text(encoding="utf-8")
    bloque = re.search(r"permisos_tablas = \{(.*?)\n  \}\n", texto, re.DOTALL)[1]
    permisos = dict(re.findall(r"(\w+)\s+= \"(\w+)\"", bloque))
    assert set(permisos) == set(ESQUEMA)
    assert set(permisos.values()) <= {"lectura", "escritura", "escritura_sin_lectura"}
