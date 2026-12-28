"""Adaptador de BigQuery con un cliente falso (sin red ni librería de Google)."""
from __future__ import annotations

import hashlib
import re
import sys
from datetime import date, datetime, timezone
from types import SimpleNamespace
from typing import Any

import pytest
from bq_falso import Arreglo, ConfigConsulta, instalar_modulo

from radicacion.adaptadores.embeddings_local import MODELO, EmbeddingsLocal
from radicacion.base_conocimiento.bigquery import (
    BaseConocimientoBigQuery,
    CandadoNoInicializado,
    SolicitudNoRegistrada,
)
from radicacion.dominio.modelos import (
    Canal,
    Caso,
    DatoExtraido,
    EstadoCampo,
    EstadoSolicitud,
    Evidencia,
    Fragmento,
    LecturaPagina,
    ResultadoValidacion,
    Solicitud,
    TipoDocumento,
)
from radicacion.base_conocimiento.texto import compactar, palabras, preparar_consulta
from radicacion.puertos import BaseConocimiento, CandadoCorridas, FiltroCaso, PendienteAnalisis

PROYECTO, DATASET = "proyecto-prueba", "kb_radicacion"
SOL = "sol_mal' OR '1'='1 --"
OTRA = "sol_otra"
FECHA = date(2026, 11, 30)
LLAVE = b"s" * 32
LITERALES_PERMITIDOS: set[str] = set()


@pytest.fixture(autouse=True)
def modulo_bigquery_falso(monkeypatch):
    instalar_modulo(monkeypatch)


def fila_fragmento(fid: str, solicitud_id: str, texto: str, orden: int, **extra: Any) -> dict[str, Any]:
    vector = EmbeddingsLocal(dimension=64).vectorizar([texto])[0]
    fila = {"fragmento_id": fid, "solicitud_id": solicitud_id, "documento_id": "cuerpo",
            "documento_nombre": "correo.eml", "tipo_documento": "cuerpo", "pagina": None, "orden": orden,
            "tipo": "parrafo", "texto": texto, "padre_id": None, "sospechoso": False,
            "texto_compacto": compactar(texto), "palabras": palabras(texto, limite=400), "vector": vector,
            "modelo_vector": MODELO, "insertado_en": datetime(2026, 11, 30, 12, tzinfo=timezone.utc)}
    fila.update(extra)
    return fila


class ClienteFalso:
    """Registra consultas e inserciones; responde con filas preparadas según el tipo de consulta."""

    def __init__(self) -> None:
        self.consultas: list[tuple[str, ConfigConsulta]] = []
        self.inserciones: list[tuple[str, list[dict], list[str]]] = []
        self.registradas: set[str] = set()
        self.fragmentos: list[dict[str, Any]] = []

    def query(self, sql: str, job_config: ConfigConsulta) -> SimpleNamespace:
        self.consultas.append((sql, job_config))
        filas = self._responder(sql, {p.name: p for p in job_config.query_parameters})
        return SimpleNamespace(result=lambda: filas)

    def _responder(self, sql: str, parametros: dict[str, Any]) -> list[dict[str, Any]]:
        solicitud = parametros.get("solicitud_id")
        if sql.startswith("SELECT fecha_recepcion"):
            return [{"fecha_recepcion": FECHA}] if solicitud and solicitud.value in self.registradas else []
        if "AS fragmentos" in sql:
            return [{"solicitud": None, "fragmentos": self.fragmentos, "datos": [], "lecturas": 0}]
        return []

    def insert_rows_json(self, tabla: str, filas: list[dict], row_ids: list[str] | None = None) -> list:
        self.inserciones.append((tabla, filas, list(row_ids or [])))
        return []


@pytest.fixture
def cliente() -> ClienteFalso:
    falso = ClienteFalso()
    falso.registradas.update({SOL, OTRA})
    return falso


@pytest.fixture
def kb(cliente: ClienteFalso) -> BaseConocimientoBigQuery:
    return BaseConocimientoBigQuery(PROYECTO, DATASET, EmbeddingsLocal(dimension=64), cliente=cliente, job="p2",
                                    llave_seudonimo=LLAVE)


def parametros(config: ConfigConsulta) -> dict[str, Any]:
    return {p.name: p for p in config.query_parameters}


def contenidos(cliente: ClienteFalso) -> list[str]:
    return [sql for sql, _ in cliente.consultas if "AS fragmentos" in sql]


def valores_texto(config: ConfigConsulta) -> list[str]:
    valores: list[str] = []
    for p in config.query_parameters:
        valores.extend(str(v) for v in (p.values if isinstance(p, Arreglo) else [p.value]))
    return valores


def ejercitar_todo(kb: BaseConocimientoBigQuery) -> None:
    solicitud = Solicitud(id=SOL, canal=Canal.CORREO, asunto="asunto hostil ' OR 1=1 --",
                          recibido_en=datetime(2026, 11, 30, 15, tzinfo=timezone.utc))
    kb.guardar_solicitud(solicitud)
    kb.obtener_solicitud(SOL)
    kb.guardar_fragmentos([Fragmento(id="f1", solicitud_id=SOL, documento_id="cuerpo", documento_nombre="c",
                                     tipo_documento=TipoDocumento.CUERPO, texto="Cédula 1.023.456.789")])
    kb.fragmentos(SOL)
    kb.obtener_fragmento("f1", solicitud_id=SOL)
    kb.buscar(SOL, "cédula 1023456789 ' OR 1=1 -- NEAR \"tutela\" * zqxwv", k=5)
    kb.datos(SOL)
    kb.lectura_completa(SOL)
    kb.obtener_caso(SOL)
    kb.guardar_caso(Caso(solicitud_id=SOL, estado=EstadoSolicitud.EN_ANALISIS))
    kb.marcar_lista(SOL)
    kb.marcar_lectura_nueva(SOL)


def test_cumple_protocolo(kb):
    assert isinstance(kb, BaseConocimiento)


@pytest.mark.parametrize("proyecto,dataset", [("p`; DROP", "d"), (PROYECTO, "kb-con-guion"), (PROYECTO, "a.b")])
def test_identificadores_invalidos(proyecto, dataset):
    with pytest.raises(ValueError):
        BaseConocimientoBigQuery(proyecto, dataset, EmbeddingsLocal(), cliente=ClienteFalso(), job="p2")


HOSTILES = ["proyecto'x", "proyecto;drop", "proyecto`x", "proyecto x", 'proyecto"x', "proyecto.x"]


@pytest.mark.parametrize("hostil", HOSTILES)
def test_identificadores_hostiles_se_rechazan_en_todos_los_adaptadores(hostil):
    from radicacion.adaptadores.auditoria_bigquery import AuditoriaBigQuery
    from radicacion.adaptadores.parametros_bigquery import ParametrosBigQuery
    from radicacion.base_conocimiento.identificadores import IdentificadorInvalido, TablasBigQuery
    dataset = hostil.replace("proyecto", "kb")
    for proyecto, ds in ((hostil, DATASET), (PROYECTO, dataset)):
        with pytest.raises(IdentificadorInvalido):
            BaseConocimientoBigQuery(proyecto, ds, EmbeddingsLocal(), cliente=ClienteFalso(), job="p2")
        with pytest.raises(IdentificadorInvalido):
            AuditoriaBigQuery(proyecto, ds, b"k" * 32, cliente=ClienteFalso(), job="p2")
        with pytest.raises(IdentificadorInvalido):
            ParametrosBigQuery(proyecto, ds, cliente=ClienteFalso(), job="p2")
    with pytest.raises(IdentificadorInvalido):
        TablasBigQuery(PROYECTO, DATASET).sql(dataset)
    assert TablasBigQuery(PROYECTO, DATASET).sql("casos") == f"`{PROYECTO}.{DATASET}.casos`"


@pytest.mark.parametrize("job,llave", [("p3", None), ("p2", b"corta")])
def test_job_y_llave_invalidos(job, llave):
    with pytest.raises(ValueError):
        BaseConocimientoBigQuery(PROYECTO, DATASET, EmbeddingsLocal(), cliente=ClienteFalso(), job=job,
                                 llave_seudonimo=llave)


def test_toda_consulta_lleva_solicitud_como_parametro_tope_y_etiquetas(kb, cliente):
    ejercitar_todo(kb)
    assert len(cliente.consultas) >= 5
    for sql, config in cliente.consultas:
        params = parametros(config)
        assert "@solicitud_id" in sql, sql
        assert params["solicitud_id"].value == SOL and params["solicitud_id"].type_ == "STRING"
        assert "fecha_recepcion" in sql and ("@fecha_recepcion" in sql or "@desde" in sql)
        assert config.maximum_bytes_billed == 1024**3
        assert config.labels["job"] == "p2" and config.labels["fase"] == "general"
        assert re.fullmatch(r"[a-z][a-z0-9_]+", config.labels["consulta"])


def test_ningun_valor_concatenado_en_sql(kb, cliente):
    ejercitar_todo(kb)
    for sql, config in cliente.consultas:
        assert set(re.findall(r"'[^']*'", sql)) <= LITERALES_PERMITIDOS, sql
        for valor in valores_texto(config):
            if re.search(r"[^A-Za-z0-9_.\-]", valor):
                assert valor not in sql, f"valor concatenado: {valor!r}"
        assert SOL not in sql and "zqxwv" not in sql and "1023456789" not in sql


def test_contenido_de_la_solicitud_en_una_sola_consulta_por_particion(kb, cliente):
    cliente.fragmentos = [fila_fragmento("a1", SOL, "Dictamen de calificación de la junta", 1)]
    kb.fragmentos(SOL)
    kb.datos(SOL)
    kb.lectura_completa(SOL)
    kb.buscar(SOL, "dictamen de calificación", k=4)
    kb.obtener_fragmento("a1", SOL)
    [sql] = contenidos(cliente)
    assert "VECTOR_SEARCH" not in sql
    for tabla in ("solicitudes", "fragmentos", "datos_extraidos", "lecturas_completas"):
        assert f"`{PROYECTO}.{DATASET}.{tabla}` WHERE fecha_recepcion = @fecha_recepcion AND solicitud_id = " \
               "@solicitud_id" in sql
    assert len(cliente.consultas) == 2


def test_busqueda_en_memoria_fusiona_y_aisla_la_solicitud(kb, cliente):
    cliente.fragmentos = [
        fila_fragmento("a1", SOL, "C.C. 1023456789", 1),
        fila_fragmento("a2", SOL, "dictamen de la junta", 2),
        fila_fragmento("a3", SOL, "otro texto", 3),
        fila_fragmento("x9", OTRA, "dictamen de otra solicitud", 0),
    ]
    resultado = kb.buscar(SOL, "cédula 1023456789 dictamen", k=5)
    assert {f.id for f in resultado} >= {"a1", "a2"} and "x9" not in {f.id for f in resultado}
    assert {f.solicitud_id for f in resultado} == {SOL}
    candidatos = kb.candidatos(SOL, preparar_consulta("cédula 1023456789 dictamen"),
                               EmbeddingsLocal(dimension=64).vectorizar(["dictamen"])[0], 10, 0.15)
    assert [i for i, _ in candidatos.exactos] == ["a1"] and ("a2", 1.0) in candidatos.palabras
    assert candidatos.significado[0][0] in {"a2", "x9"}


def test_padre_y_respaldo_se_resuelven_en_memoria(kb, cliente):
    cliente.fragmentos = [fila_fragmento("p1", SOL, "Hechos", 1, tipo="titulo"),
                          fila_fragmento("h1", SOL, "hijo del título", 2, padre_id="p1")]
    assert [f.id for f in kb.buscar(SOL, "hijo", k=3)] == ["p1", "h1"]
    assert [f.id for f in kb.buscar(SOL, "zqxwv", k=1)] == ["p1"]
    assert len(contenidos(cliente)) == 1


def test_escrituras_por_lotes_con_solicitud_particion_y_modelo(kb, cliente):
    fragmentos = [Fragmento(id=f"f{i}", solicitud_id=SOL, documento_id="cuerpo", documento_nombre="c",
                            tipo_documento=TipoDocumento.CUERPO, orden=i, texto=f"Siniestro 2024-{i}")
                  for i in range(3)]
    kb.guardar_fragmentos(fragmentos)
    tabla, filas, row_ids = cliente.inserciones[-1]
    assert tabla == f"{PROYECTO}.{DATASET}.fragmentos"
    assert len(filas) == len(row_ids) == 3 and len(set(row_ids)) == 3
    assert all(f["solicitud_id"] == SOL and f["fecha_recepcion"] == FECHA.isoformat() for f in filas)
    assert all(len(f["vector"]) == 64 and f["texto_compacto"] for f in filas)
    assert {f["modelo_vector"] for f in filas} == {MODELO}


def test_vector_de_otro_modelo_no_se_usa_en_la_busqueda_por_significado(kb, cliente):
    cliente.fragmentos = [fila_fragmento("v1", SOL, "dictamen de pérdida", 1),
                          fila_fragmento("v2", SOL, "dictamen de pérdida", 2, modelo_vector="otro-modelo-v1")]
    vector = EmbeddingsLocal(dimension=64).vectorizar(["dictamen de pérdida"])[0]
    candidatos = kb.candidatos(SOL, preparar_consulta("dictamen"), vector, 10, 0.15)
    assert [i for i, _ in candidatos.significado] == ["v1"]
    assert {f.id for f in kb.fragmentos(SOL)} == {"v1", "v2"}


def test_escrituras_del_proceso_actualizan_la_vista_sin_releer(kb, cliente):
    kb.fragmentos(SOL)
    kb.guardar_fragmentos([Fragmento(id="n1", solicitud_id=SOL, documento_id="cuerpo", documento_nombre="c",
                                     tipo_documento=TipoDocumento.CUERPO, texto="Nuevo fragmento 2024-9")])
    evidencia = Evidencia(fragmento_id="n1", documento_nombre="c", cita="2024-9")
    kb.guardar_datos(SOL, [DatoExtraido(campo="fecha", valor="2024-9", evidencia=evidencia, metodo="regla",
                                        verificado=True)])
    kb.marcar_lectura_completa(SOL)
    assert [f.id for f in kb.fragmentos(SOL)] == ["n1"] and kb.datos(SOL)[0].valor == "2024-9"
    assert kb.lectura_completa(SOL) and len(contenidos(cliente)) == 1
    assert [f.id for f in kb.buscar(SOL, "2024-9", k=2)] == ["n1"]


def test_escritura_sin_vista_cargada_no_deja_contenido_viejo(kb, cliente):
    kb.guardar_solicitud(Solicitud(id=SOL, canal=Canal.CORREO, recibido_en=datetime(2026, 11, 30, tzinfo=timezone.utc)))
    kb.guardar_fragmentos([Fragmento(id="n1", solicitud_id=SOL, documento_id="cuerpo", documento_nombre="c",
                                     tipo_documento=TipoDocumento.CUERPO, texto="Nuevo")])
    cliente.fragmentos = [fila_fragmento("n1", SOL, "Nuevo", 0)]
    assert [f.id for f in kb.fragmentos(SOL)] == ["n1"] and "TO_JSON_STRING(datos) FROM" not in contenidos(cliente)[0]


def test_datos_se_deduplican_en_el_lote_sin_metodo_ni_verificacion(kb, cliente):
    evidencia = Evidencia(fragmento_id="f1", documento_nombre="c", cita="1023456789")
    dato = DatoExtraido(campo="documento_afectado", valor="1023456789", evidencia=evidencia)
    kb.guardar_datos(SOL, [dato, dato, dato])
    _, filas, _ = cliente.inserciones[-1]
    assert len(filas) == 1 and filas[0]["solicitud_id"] == SOL
    assert "metodo" not in filas[0] and "verificado" not in filas[0]


def test_escribir_sin_solicitud_registrada_falla(kb, cliente):
    cliente.registradas.clear()
    with pytest.raises(SolicitudNoRegistrada):
        kb.guardar_fragmentos([Fragmento(id="f", solicitud_id="sol_nueva", documento_id="c", documento_nombre="c",
                                         tipo_documento=TipoDocumento.CUERPO, texto="x")])
    with pytest.raises(SolicitudNoRegistrada):
        kb.marcar_lectura_completa("sol_nueva")
    assert cliente.inserciones == []


def test_lecturas_de_solicitud_inexistente_no_consultan_contenido(kb, cliente):
    cliente.registradas.clear()
    assert kb.buscar("sol_x", "tutela") == []
    assert kb.fragmentos("sol_x") == [] and kb.datos("sol_x") == []
    assert all(sql.startswith("SELECT fecha_recepcion") for sql, _ in cliente.consultas)


def test_obtener_fragmento_sin_solicitud_usa_ventana_de_particion(kb, cliente):
    kb.obtener_fragmento("f1")
    sql, config = cliente.consultas[-1]
    assert "fecha_recepcion >= @desde" in sql and "@fragmento_id" in sql
    assert parametros(config)["fragmento_id"].value == "f1"


def test_obtener_fragmento_sin_solicitud_lee_solo_su_ubicacion_y_resuelve_en_la_vista(kb, cliente, monkeypatch):
    cliente.fragmentos = [fila_fragmento("a1", OTRA, "Dictamen 2024-1", 1)]
    responder = cliente._responder

    def ubicar(sql, parametros):
        if "@fragmento_id" in sql:
            return [{"solicitud_id": OTRA, "fecha_recepcion": FECHA}]
        return responder(sql, parametros)

    monkeypatch.setattr(cliente, "_responder", ubicar)
    fragmento = kb.obtener_fragmento("a1")
    assert fragmento is not None and fragmento.solicitud_id == OTRA and fragmento.texto == "Dictamen 2024-1"
    [ubicacion, contenido] = [sql for sql, _ in cliente.consultas]
    assert ubicacion.startswith("SELECT solicitud_id, fecha_recepcion FROM") and "texto" not in ubicacion
    assert "fecha_recepcion = @fecha_recepcion AND solicitud_id = @solicitud_id" in contenido
    assert kb.obtener_fragmento("a1", OTRA) == fragmento and len(cliente.consultas) == 2


def test_sin_libreria_falla_solo_al_usarla(monkeypatch):
    for modulo in ("google", "google.cloud", "google.cloud.bigquery"):
        monkeypatch.setitem(sys.modules, modulo, None)
    kb = BaseConocimientoBigQuery(PROYECTO, DATASET, EmbeddingsLocal(), cliente=ClienteFalso(), job="p1")
    with pytest.raises(ImportError):
        kb.obtener_solicitud("sol_1")


def test_actualizar_caso_merge_condicionado_a_la_version(kb, cliente):
    respuestas = iter([1, 0])
    consulta = cliente.query

    def con_filas_afectadas(sql, job_config):
        trabajo = consulta(sql, job_config)
        if sql.startswith(("MERGE", "UPDATE")):
            trabajo.num_dml_affected_rows = next(respuestas)
        return trabajo

    cliente.query = con_filas_afectadas
    assert kb.actualizar_caso(Caso(solicitud_id=SOL, estado=EstadoSolicitud.ASIGNADA, version=1), 0)
    assert not kb.actualizar_caso(Caso(solicitud_id=SOL, estado=EstadoSolicitud.RADICADA, version=3), 2)
    nuevo, condicionado = [(s, c) for s, c in cliente.consultas if s.startswith(("MERGE", "UPDATE"))]
    for sql, config in (nuevo, condicionado):
        assert "COALESCE(LAX_INT64(T.datos.version), 0) = @version_esperada" in sql
        assert "T.fecha_recepcion = @fecha_recepcion" in sql and SOL not in sql
        assert set(re.findall(r"'[^']*'", sql)) <= LITERALES_PERMITIDOS
    assert "WHEN NOT MATCHED BY TARGET THEN INSERT" in nuevo[0]
    assert condicionado[0].startswith("UPDATE") and "INSERT" not in condicionado[0]
    assert parametros(condicionado[1])["version_esperada"].value == 2


def test_casos_por_estado_filtra_columnas_materializadas_sin_leer_datos(kb, cliente):
    assert kb.casos_por_estado([EstadoSolicitud.RADICADA], 7, filtro=FiltroCaso.ADJUNTOS_PENDIENTES) == []
    sql, config = cliente.consultas[-1]
    assert "fecha_recepcion >= @desde" in sql and "estado IN UNNEST(@estados)" in sql and "LIMIT @limite" in sql
    assert "adjuntos_pendientes > 0" in sql and "datos" not in sql
    params = parametros(config)
    assert params["estados"].values == ["radicada"] and params["limite"].value == 7
    assert config.maximum_bytes_billed and set(re.findall(r"'[^']*'", sql)) <= LITERALES_PERMITIDOS
    kb.casos_por_estado([EstadoSolicitud.ENVIADA_FORMULARIO], 3, filtro=FiltroCaso.FORMULARIO_SIN_ENVIAR)
    assert "NOT COALESCE(formulario_enviado, FALSE)" in cliente.consultas[-1][0]
    assert "proximo_envio_formulario <= CURRENT_TIMESTAMP()" in cliente.consultas[-1][0]
    assert "datos" not in cliente.consultas[-1][0]
    antes = len(cliente.consultas)
    assert kb.casos_por_estado([]) == [] and len(cliente.consultas) == antes


def test_casos_por_estado_lee_el_caso_solo_en_las_particiones_y_solicitudes_listadas(kb, cliente):
    listados = [{"solicitud_id": "sol_b", "fecha_recepcion": date(2026, 11, 2)},
                {"solicitud_id": "sol_a", "fecha_recepcion": date(2026, 11, 20)}]
    casos = [{"datos": Caso(solicitud_id=s, estado=EstadoSolicitud.APLAZADA).model_dump_json()}
             for s in ("sol_a", "sol_b")]
    consulta = cliente._responder

    def responder(sql, p):
        if "TO_JSON_STRING(datos)" in sql:
            return casos
        if "ORDER BY actualizado_en" in sql:
            return listados
        return consulta(sql, p)

    cliente._responder = responder
    resultado = kb.casos_por_estado([EstadoSolicitud.APLAZADA], 5)
    assert [c.solicitud_id for c in resultado] == ["sol_b", "sol_a"]
    sql, config = cliente.consultas[-1]
    params = parametros(config)
    assert "fecha_recepcion IN UNNEST(@fechas)" in sql and "solicitud_id IN UNNEST(@ids)" in sql
    assert "BETWEEN" not in sql and "fecha_min" not in params
    assert params["fechas"].array_type == "DATE"
    assert sorted(params["fechas"].values) == [date(2026, 11, 2), date(2026, 11, 20)]
    assert params["ids"].values == ["sol_b", "sol_a"] and SOL not in sql
    antes = len(cliente.consultas)
    kb.obtener_caso("sol_a")
    assert len(cliente.consultas) == antes + 1


def test_toda_escritura_de_estado_filtra_la_particion_donde_bigquery_la_reconoce(kb, cliente):
    kb.marcar_lista(SOL)
    kb.guardar_solicitud(Solicitud(id=SOL, canal=Canal.CORREO, recibido_en=datetime(2026, 11, 30, tzinfo=timezone.utc)))
    for version in (0, 1):
        kb.actualizar_caso(Caso(solicitud_id=SOL, estado=EstadoSolicitud.ASIGNADA, version=version + 1), version)
    escrituras = [s for s, _ in cliente.consultas if s.startswith(("MERGE", "UPDATE"))]
    assert len(escrituras) == 4
    for sql in escrituras:
        if sql.startswith("MERGE"):
            assert "AS S ON FALSE" in sql and "WHEN NOT MATCHED BY SOURCE AND T.fecha_recepcion = @fecha_recepcion" in sql
            assert "WHERE fecha_recepcion = @fecha_recepcion AND solicitud_id = @solicitud_id" in sql
        else:
            assert "WHERE T.fecha_recepcion = @fecha_recepcion AND T.solicitud_id = @solicitud_id" in sql


def test_un_rechazo_de_bigquery_queda_en_el_registro_con_su_motivo_y_sin_datos(kb, cliente, caplog):
    def rechazar(sql, job_config):
        raise RuntimeError("Cannot query over table 'p.d.cola_analisis' without a filter over column(s) 'x' valor-privado")

    kb.marcar_lista(SOL)
    cliente.query = rechazar
    with pytest.raises(RuntimeError):
        kb.marcar_lista(SOL)
    assert "consulta=cola tabla=cola_analisis motivo=falta_filtro_de_particion" in caplog.text
    assert "valor-privado" not in caplog.text and SOL not in caplog.text


def test_marcas_de_cola_con_merge_por_particion(kb, cliente):
    kb.marcar_lista(SOL)
    kb.marcar_lectura_nueva(SOL)
    marcas = [(s, c) for s, c in cliente.consultas if s.startswith("MERGE") and "cola_analisis" in s]
    assert len(marcas) == 2
    for sql, config in marcas:
        assert "T.fecha_recepcion = @fecha_recepcion" in sql and "lectura_version = T.lectura_version + 1" in sql
        assert parametros(config)["fecha_recepcion"].value == FECHA
        assert "estado" not in sql and "estado" not in parametros(config)


def test_cola_y_conciliacion_leen_columnas_de_estado_en_la_ventana(kb, cliente):
    momento = datetime(2026, 12, 3, 12, tzinfo=timezone.utc)
    filas = {"cola_analisis": [{"solicitud_id": "sol_n", "fecha_recepcion": "2026-12-01", "lectura_version": 2}],
             "proxima_conciliacion": [{"solicitud_id": "sol_c", "fecha_recepcion": date(2026, 12, 2)}]}
    consulta = cliente._responder

    def responder(sql, p):
        return next((f for clave, f in filas.items() if clave in sql), None) or consulta(sql, p)

    cliente._responder = responder
    assert kb.solicitudes_por_analizar(4) == [PendienteAnalisis("sol_n", 2)]
    assert kb.casos_por_conciliar(momento, 9) == ["sol_c"]
    cola, conciliar = cliente.consultas[-2:]
    assert "q.fecha_recepcion >= @desde" in cola[0] and "WHERE fecha_recepcion >= @desde" in cola[0]
    assert "COALESCE(c.lectura_evaluada, 0) < q.lectura_version" in cola[0] and "datos" not in cola[0]
    assert "conciliacion = @pendiente AND proxima_conciliacion <= @hasta" in conciliar[0]
    assert "fecha_recepcion >= @desde" in conciliar[0] and "TO_JSON_STRING(datos)" not in conciliar[0]
    assert parametros(conciliar[1])["hasta"].value == momento and parametros(conciliar[1])["limite"].value == 9
    for sql, _ in (cola, conciliar):
        assert set(re.findall(r"'[^']*'", sql)) <= LITERALES_PERMITIDOS
    antes = len(cliente.consultas)
    kb.obtener_caso("sol_c")
    assert len(cliente.consultas) == antes + 1


def test_merge_del_caso_escribe_columnas_de_cola(kb, cliente):
    from radicacion.dominio.modelos import Conciliacion, ResultadoRadicacion
    momento = datetime(2026, 12, 3, 12, tzinfo=timezone.utc)
    caso = Caso(solicitud_id=SOL, estado=EstadoSolicitud.ENVIADA_FORMULARIO, lectura_evaluada=3,
                conciliacion=Conciliacion(desde=momento, proxima_consulta=momento))
    kb.guardar_caso(caso)
    sql, config = cliente.consultas[-1]
    params = parametros(config)
    assert "lectura_evaluada = @lectura_evaluada" in sql and "proxima_conciliacion = @proxima_conciliacion" in sql
    assert (params["lectura_evaluada"].value, params["conciliacion"].value) == (3, "pendiente")
    assert params["proxima_conciliacion"].value == momento and "version_esperada" not in params
    for columna in ("adjuntos_pendientes", "formulario_enviado", "numero_radicado", "proximo_envio_formulario",
                    "huella_documento"):
        assert f"{columna} = @{columna}" in sql and f"S.{columna}" in sql.split("WHEN NOT MATCHED")[1]
    assert (params["adjuntos_pendientes"].value, params["formulario_enviado"].value) == (0, False)
    assert params["numero_radicado"].value is None and params["huella_documento"].value is None
    assert params["proximo_envio_formulario"].value is None
    radicado = Caso(solicitud_id=SOL, estado=EstadoSolicitud.RADICADA, formulario_enviado_en=momento,
                    radicacion=ResultadoRadicacion(exitoso=True, numero_radicado="ENT1", adjuntos_pendientes=["a", "b"]))
    kb.guardar_caso(radicado)
    params = parametros(cliente.consultas[-1][1])
    assert (params["adjuntos_pendientes"].value, params["formulario_enviado"].value) == (2, True)
    assert params["numero_radicado"].value == "ENT1"
    pendiente = Caso(solicitud_id=SOL, estado=EstadoSolicitud.ENVIADA_FORMULARIO, proximo_envio_formulario=momento,
                     validacion=ResultadoValidacion(valido=True, campos=[
                         EstadoCampo(campo="documento_afectado", valor="ab-12345")]))
    kb.guardar_caso(pendiente)
    params = parametros(cliente.consultas[-1][1])
    assert params["proximo_envio_formulario"].value == momento
    huella = params["huella_documento"].value
    assert huella and "12345" not in huella and huella == kb.huella_documento("AB12345")


def test_caso_cerrado_sin_radicar_sale_de_las_colas(kb, cliente):
    from radicacion.dominio.modelos import CierreSinRadicar
    caso = Caso(solicitud_id=SOL, estado=EstadoSolicitud.CERRADA_SIN_RADICAR,
                cierre=CierreSinRadicar(causa="no_corresponde_al_area"))
    kb.guardar_caso(caso)
    params = parametros(cliente.consultas[-1][1])
    assert params["estado"].value == "cerrada_sin_radicar"
    assert params["conciliacion"].value is None and params["proxima_conciliacion"].value is None
    assert params["proximo_envio_formulario"].value is None and params["numero_radicado"].value is None


def test_huella_del_documento_es_hmac_con_llave(kb, cliente):
    sin_sal = hashlib.sha256(b"AB12345").hexdigest()
    otra = BaseConocimientoBigQuery(PROYECTO, DATASET, EmbeddingsLocal(), cliente=cliente, job="p2",
                                    llave_seudonimo=b"t" * 32)
    assert kb.huella_documento("ab-12345") == kb.huella_documento("AB 12345") != sin_sal
    assert otra.huella_documento("AB12345") != kb.huella_documento("AB12345")
    assert kb.huella_documento(None) is None and kb.huella_documento("--") is None
    sin_llave = BaseConocimientoBigQuery(PROYECTO, DATASET, EmbeddingsLocal(), cliente=cliente, job="p1")
    with pytest.raises(RuntimeError, match="RAD_LLAVE_SEUDONIMO"):
        sin_llave.huella_documento("AB12345")


def test_recalcular_huellas_de_los_casos_pendientes(kb, cliente):
    pendientes = [Caso(solicitud_id=s, estado=EstadoSolicitud.ENVIADA_FORMULARIO, validacion=ResultadoValidacion(
        valido=True, campos=[EstadoCampo(campo="documento_afectado", valor=v)] if v else []))
        for s, v in (("sol_a", "ab-12345"), ("sol_b", None))]
    consulta = cliente._responder
    cliente._responder = lambda sql, p: [
        {"solicitud_id": c.solicitud_id, "fecha_recepcion": FECHA, "datos": c.model_dump_json()} for c in pendientes
    ] if "conciliacion = @pendiente" in sql and sql.startswith("SELECT") else consulta(sql, p)
    assert kb.recalcular_huellas() == 1
    sql, config = cliente.consultas[-1]
    params = parametros(config)
    assert sql.startswith("UPDATE") and "fecha_recepcion IN UNNEST(@fechas)" in sql
    assert params["ids"].values == ["sol_a"] and params["huellas"].values == [kb.huella_documento("AB12345")]
    assert "12345" not in str(valores_texto(config))


def test_merge_de_la_solicitud_escribe_la_columna_de_relectura(kb, cliente):
    from radicacion.dominio.modelos import Anexo, ParteSinLeer, RelecturaAnexo
    solicitud = Solicitud(id=SOL, canal=Canal.CORREO, recibido_en=datetime(2026, 11, 30, 15, tzinfo=timezone.utc))
    kb.guardar_solicitud(solicitud)
    sql, config = cliente.consultas[-1]
    assert "relectura_pendiente = @relectura_pendiente" in sql
    assert "S.relectura_pendiente" in sql.split("WHEN NOT MATCHED")[1]
    assert parametros(config)["relectura_pendiente"].value is False
    parte = ParteSinLeer(documento_id="anx_1", pagina=2)
    solicitud.anexos = [Anexo(id="anx_1", nombre="a.pdf", relectura=RelecturaAnexo(partes=[parte], pendiente=True))]
    kb.guardar_solicitud(solicitud)
    assert parametros(cliente.consultas[-1][1])["relectura_pendiente"].value is True


def test_solicitudes_por_releer_leen_columnas_de_estado_en_la_ventana(kb, cliente):
    consulta = cliente._responder
    cliente._responder = lambda sql, p: [{"solicitud_id": "sol_r", "fecha_recepcion": date(2026, 12, 2)}] \
        if "relectura_pendiente" in sql and sql.startswith("SELECT") else consulta(sql, p)
    assert kb.solicitudes_por_releer(0) == []
    assert kb.solicitudes_por_releer(7) == ["sol_r"]
    sql, config = cliente.consultas[-1]
    assert "fecha_recepcion >= @desde AND relectura_pendiente" in sql and "datos" not in sql
    assert "ORDER BY fecha_recepcion" in sql and parametros(config)["limite"].value == 7
    assert set(re.findall(r"'[^']*'", sql)) <= LITERALES_PERMITIDOS
    antes = len(cliente.consultas)
    kb.obtener_solicitud("sol_r")
    assert len(cliente.consultas) == antes + 1


def test_conciliaciones_pendientes_por_documento_leen_solo_columnas_de_estado(kb, cliente):
    consulta = cliente._responder
    cliente._responder = lambda sql, p: [{"solicitud_id": "sol_c", "fecha_recepcion": date(2026, 12, 2)}] \
        if "huella_documento = @huella" in sql else consulta(sql, p)
    assert kb.conciliaciones_pendientes_por_documento("AB12345", date(2026, 11, 28), date(2026, 12, 4)) == ["sol_c"]
    sql, config = cliente.consultas[-1]
    params = parametros(config)
    assert "fecha_recepcion BETWEEN @desde AND @hasta" in sql and "conciliacion = @pendiente" in sql
    assert "datos" not in sql and "AB12345" not in str([valores_texto(config)])
    assert params["huella"].value == kb.huella_documento("ab 12345")
    assert set(re.findall(r"'[^']*'", sql)) <= LITERALES_PERMITIDOS


def test_radicados_asociados_leen_solo_la_columna_del_numero(kb, cliente):
    consulta = cliente._responder
    cliente._responder = lambda sql, p: [{"numero_radicado": "ENT1", "solicitud_id": "sol_c"}] \
        if "numero_radicado IN UNNEST(@numeros)" in sql else consulta(sql, p)
    assert kb.solicitudes_por_radicado(["ENT1", "ENT2"]) == {"ENT1": "sol_c"}
    sql, config = cliente.consultas[-1]
    assert "fecha_recepcion >= @desde" in sql and "datos" not in sql
    assert parametros(config)["numeros"].values == ["ENT1", "ENT2"]
    antes = len(cliente.consultas)
    assert kb.solicitudes_por_radicado([]) == {} and len(cliente.consultas) == antes


def _con_filas_afectadas(cliente, *filas: int):
    respuestas = iter(filas)
    consulta = cliente.query

    def query(sql, job_config):
        trabajo = consulta(sql, job_config)
        trabajo.num_dml_affected_rows = next(respuestas)
        return trabajo

    cliente.query = query


def _fila_del_job(cliente, existe: bool = True) -> None:
    consulta = cliente._responder
    fila = {"corrida_id": "corrida_a", "vence_en": FECHA, "actualizado_en": FECHA}
    cliente._responder = lambda sql, p: ([fila] if existe else []) \
        if sql.startswith("SELECT corrida_id") and "candados_corrida" in sql else consulta(sql, p)


def test_candado_de_corridas_condicionado_al_vencimiento_sin_insertar(kb, cliente):
    assert isinstance(kb, CandadoCorridas)
    _fila_del_job(cliente)
    _con_filas_afectadas(cliente, 1, 0, 0, 1, 0, 1)
    assert kb.adquirir_candado("p2", "corrida_a", 300) is True
    assert kb.adquirir_candado("p2", "corrida_b", 300) is False
    assert kb.renovar_candado("p2", "corrida_a", 300) is True
    assert kb.renovar_candado("p2", "corrida_b", 300) is False
    kb.liberar_candado("p2", "corrida_a")
    (adquirir, config), _, (existe, _), (renovar, config_renovar), _, (liberar, config_liberar) = cliente.consultas
    assert adquirir.startswith("UPDATE") and "candados_corrida" in adquirir and "INSERT" not in adquirir
    assert "vence_en <= CURRENT_TIMESTAMP() OR corrida_id = @corrida_id" in adquirir
    assert "WHERE job = @job" in existe and "actualizado_en" in existe
    assert "corrida_id = @corrida_id" in renovar and "corrida_id = @corrida_id" in liberar
    assert parametros(config)["ttl_ms"].value == 300000 and parametros(config_renovar)["job"].value == "p2"
    assert parametros(config_liberar)["corrida_id"].value == "corrida_a"
    for sql, _ in cliente.consultas:
        assert "corrida_a" not in sql and set(re.findall(r"'[^']*'", sql)) <= LITERALES_PERMITIDOS
    with pytest.raises(ValueError):
        kb.adquirir_candado("p2", "corrida_a", 0)


def test_candado_sin_la_fila_del_job_falla_con_mensaje_claro(kb, cliente):
    _fila_del_job(cliente, existe=False)
    _con_filas_afectadas(cliente, 0, 0)
    with pytest.raises(CandadoNoInicializado, match="esquema.sql"):
        kb.adquirir_candado("p2", "corrida_a", 300)


def test_candado_perdido_por_escritura_concurrente_no_se_adquiere(kb, cliente):
    def conflicto(sql, job_config):
        raise RuntimeError("Could not serialize access to table due to concurrent update")

    cliente.query = conflicto
    assert kb.adquirir_candado("p2", "corrida_b", 300) is False
    assert kb.renovar_candado("p2", "corrida_b", 300) is False

    def otra_falla(sql, job_config):
        raise RuntimeError("403 acceso denegado")

    cliente.query = otra_falla
    with pytest.raises(RuntimeError):
        kb.adquirir_candado("p2", "corrida_b", 300)


def _infra(*partes: str) -> str:
    from radicacion.config import RAIZ
    return (RAIZ.joinpath("infra", "bigquery", *partes)).read_text(encoding="utf-8")


def _tabla(esquema: str, nombre: str) -> str:
    return esquema.split(f".{nombre}` (")[1].split(";")[0]


def test_esquema_de_casos_con_columnas_de_cola_y_cluster_por_estado():
    esquema = _infra("esquema.sql")
    casos = _tabla(esquema, "casos")
    columnas = ("estado", "lectura_evaluada", "conciliacion", "adjuntos_pendientes", "formulario_enviado",
                "proxima_conciliacion", "numero_radicado", "proximo_envio_formulario", "huella_documento")
    for columna in columnas:
        assert re.search(rf"^\s+{columna}\s", casos, re.MULTILINE)
    assert re.search(r"CLUSTER BY estado,", casos)
    candados = _tabla(esquema, "candados_corrida")
    assert all(c in candados for c in ("job", "corrida_id", "vence_en", "actualizado_en"))


def test_esquema_unico_sin_migraciones_ni_indice_vectorial():
    from radicacion.config import RAIZ
    esquema = _infra("esquema.sql")
    assert "VECTOR INDEX" not in esquema and "migraciones" not in esquema
    assert not RAIZ.joinpath("infra", "bigquery", "migraciones").exists()


def test_retencion_configurable_por_tabla_sin_plazos_fijos():
    retencion = _infra("retencion.sql")
    tablas = ("solicitudes", "fragmentos", "paginas_leidas", "datos_extraidos", "lecturas_completas", "cola_analisis",
              "casos", "referencias_recepcion", "eventos_auditoria", "verificaciones_externas")
    for tabla in tablas:
        assert re.search(rf"\.{tabla}`\s+SET OPTIONS \(partition_expiration_days = \$\{{RETENCION_{tabla.upper()}\}}\)",
                         retencion), tabla
    assert not re.search(r"partition_expiration_days = \d", retencion + _infra("esquema.sql"))
    bloques = _infra("esquema.sql").split("CREATE TABLE IF NOT EXISTS")[1:]
    particionadas = [re.match(r"\s*`[^`]*\.(\w+)`", b)[1] for b in bloques if "PARTITION BY" in b]
    assert sorted(particionadas) == sorted(tablas)


def test_cache_de_verificaciones_parametrizada_y_acotada_a_particiones(kb, cliente):
    desde = datetime(2026, 11, 1, 5, tzinfo=timezone.utc)
    assert kb.leer_verificaciones([], desde) == {} and not cliente.consultas
    kb.leer_verificaciones(["h2", "h1", "h1"], desde)
    sql, config = cliente.consultas[-1]
    p = parametros(config)
    assert p["huellas"].values == ["h1", "h2"] and p["fecha_desde"].value == date(2026, 11, 1)
    assert "fecha_consulta >= @fecha_desde" in sql and "QUALIFY ROW_NUMBER()" in sql
    assert set(re.findall(r"'[^']*'", sql)) <= LITERALES_PERMITIDOS and config.maximum_bytes_billed
    kb.guardar_verificaciones({"h1": {"resultado": "registrada", "nombres": "Laura"}})
    tabla, filas, ids = cliente.inserciones[-1]
    assert tabla.endswith(".verificaciones_externas") and len(filas) == 1 and len(ids) == 1
    assert filas[0]["huella"] == "h1" and '"nombres": "Laura"' in filas[0]["datos"] and ids[0] != "h1"


def test_esquema_de_verificaciones_externas():
    tabla = _tabla(_infra("esquema.sql"), "verificaciones_externas")
    assert "PARTITION BY fecha_consulta" in tabla and "CLUSTER BY huella" in tabla
    assert "require_partition_filter = TRUE" in tabla and "datos           JSON" in tabla


def test_muchos_casos_se_leen_en_una_sola_consulta(kb, cliente):
    ids = [f"sol_{n}" for n in range(300)]
    filas = [{"solicitud": Solicitud(id=i, canal=Canal.CORREO).model_dump_json(), "escaneada": i == "sol_7",
              "caso": Caso(solicitud_id=i, estado=EstadoSolicitud.APLAZADA).model_dump_json() if i != "sol_9" else None,
              "actualizado_en": None} for i in ids]
    consulta = cliente._responder
    cliente._responder = lambda sql, p: filas if "AS escaneada" in sql else [] if "vector" not in sql and \
        ".fragmentos`" in sql else consulta(sql, p)
    antes = len(cliente.consultas)
    leidas = {f.solicitud.id: f for f in kb.filas_por_id(ids)}
    assert set(leidas) == set(ids) and leidas["sol_9"].caso is None and leidas["sol_7"].escaneada
    assert kb.fragmentos_de(ids) == {} and len(cliente.consultas) == antes + 2
    kb.filas_de_casos(datetime(2026, 12, 1, tzinfo=timezone.utc))
    assert "actualizado_en >= @cambio" in cliente.consultas[-1][0]
    for sql, config in cliente.consultas[antes:]:
        assert "fecha_recepcion >= @desde" in sql and set(re.findall(r"'[^']*'", sql)) <= LITERALES_PERMITIDOS
    assert kb.filas_por_id([]) == [] and kb.fragmentos_de([]) == {} and len(cliente.consultas) == antes + 3


def test_paginas_leidas_solo_agrega_y_lee_la_ultima_por_pagina(kb, cliente):
    paginas = [LecturaPagina(documento_id="anx_1", documento_nombre="a.pdf", origen_texto="ocr", estado="baja_calidad",
                             pagina=2, total_paginas=3, motivo="confianza_baja", confianza_lectura=0.61,
                             requiere_revision=True, giro=90),
               LecturaPagina(documento_id="anx_1:1", documento_nombre="b.docx", origen_texto="nativo",
                             estado="aceptada")]
    kb.guardar_paginas(SOL, paginas)
    tabla, filas, ids = cliente.inserciones[-1]
    assert tabla == f"{PROYECTO}.{DATASET}.paginas_leidas" and len(filas) == len(set(ids)) == 2
    assert filas[0]["fecha_recepcion"] == FECHA.isoformat() and filas[0]["giro"] == 90 and filas[1]["pagina"] is None
    consulta = cliente._responder
    cliente._responder = lambda sql, p: [{k: v for k, v in f.items() if k not in ("solicitud_id", "fecha_recepcion",
                                                                                   "insertado_en")} for f in filas] \
        if "paginas_leidas" in sql else consulta(sql, p)
    assert kb.paginas_leidas(SOL) == paginas
    sql, config = cliente.consultas[-1]
    assert "fecha_recepcion = @fecha_recepcion" in sql and "PARTITION BY documento_id, pagina" in sql
    assert parametros(config)["solicitud_id"].value == SOL
    with pytest.raises(SolicitudNoRegistrada):
        kb.guardar_paginas("sol_x", paginas)
