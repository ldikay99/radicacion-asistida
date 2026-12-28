"""Base de conocimiento local (SQLite): contrato, persistencia, aislamiento y búsqueda híbrida/correctiva."""
from __future__ import annotations

import threading
from pathlib import Path

import pytest

from radicacion.adaptadores.embeddings_local import EmbeddingsLocal
from radicacion.base_conocimiento.sqlite_local import BaseConocimientoSQLite
from radicacion.dominio.modelos import (
    Canal,
    Caso,
    DatoExtraido,
    EstadoSolicitud,
    Evidencia,
    Fragmento,
    LecturaPagina,
    Solicitud,
    SugerenciaIA,
    TipoDocumento,
    TipoFragmento,
    TipoGestion,
    ahora,
)
from radicacion.puertos import (
    BaseConocimiento,
    FiltroCaso,
    PaginasLeidas,
    PendienteAnalisis,
)

A, B = "sol_aaaa", "sol_bbbb"


def frag(solicitud_id: str, fid: str, texto: str, orden: int = 0, **extra) -> Fragmento:
    return Fragmento(id=fid, solicitud_id=solicitud_id, documento_id="cuerpo", documento_nombre="correo.eml",
                     tipo_documento=TipoDocumento.CUERPO, orden=orden, texto=texto, **extra)


def dato(campo: str, valor: str, fid: str, verificado: bool = False) -> DatoExtraido:
    return DatoExtraido(campo=campo, valor=valor, verificado=verificado,
                        evidencia=Evidencia(fragmento_id=fid, documento_nombre="correo.eml", cita=valor))


FRAGMENTOS_A = [
    frag(A, "a0", "Señores Positiva Compañía de Seguros, cordial saludo.", 0),
    frag(A, "a1", "El trabajador Pedro Sintético se identifica con C.C. 1.023.456.789 de Bogotá.", 1),
    frag(A, "a2", "Solicito copia del dictamen de pérdida de capacidad laboral emitido por la junta.", 2),
    frag(A, "a3", "Siniestro número 2024-55-778899 ocurrido en la planta.", 3),
    frag(A, "s1", "Hechos", 4, tipo=TipoFragmento.TITULO),
    frag(A, "s1h", "El accidente fue reportado por el empleador al día siguiente.", 5, padre_id="s1"),
]
FRAGMENTOS_B = [
    frag(B, "b0", "Cédula 1023456789. Acción de tutela por dictamen. Siniestro 2024-55-778899.", 0),
    frag(B, "b1", "Queja: ' OR 1=1 -- NEAR tutela * \"dictamen\" OR solicitud", 1),
]


@pytest.fixture
def kb() -> BaseConocimientoSQLite:
    base = BaseConocimientoSQLite(":memory:", EmbeddingsLocal())
    base.guardar_fragmentos(FRAGMENTOS_A)
    base.guardar_fragmentos(FRAGMENTOS_B)
    yield base
    base.cerrar()


def ids(fragmentos: list[Fragmento]) -> list[str]:
    return [f.id for f in fragmentos]


def test_cumple_protocolo(kb):
    assert isinstance(kb, BaseConocimiento)


def test_persistencia_y_recarga(tmp_path: Path):
    ruta = tmp_path / "kb" / "base.db"
    kb = BaseConocimientoSQLite(ruta, EmbeddingsLocal())
    solicitud = Solicitud(id=A, canal=Canal.CORREO, asunto="Asunto sintético", cuerpo="cuerpo",
                          campos={"tipo": "pqrd"})
    caso = Caso(solicitud_id=A, estado=EstadoSolicitud.EN_ANALISIS,
                sugerencia=SugerenciaIA(tipo_gestion=TipoGestion.PQRD, confianza=0.8, justificacion="prueba"))
    kb.guardar_solicitud(solicitud)
    kb.guardar_fragmentos(FRAGMENTOS_A)
    kb.guardar_datos(A, [dato("documento_afectado", "1023456789", "a1")])
    kb.marcar_lectura_completa(A)
    kb.guardar_caso(caso)
    kb.cerrar()

    recargada = BaseConocimientoSQLite(ruta, EmbeddingsLocal())
    assert recargada.obtener_solicitud(A) == solicitud
    assert recargada.fragmentos(A) == FRAGMENTOS_A
    assert recargada.obtener_fragmento("a2") == FRAGMENTOS_A[2]
    assert recargada.datos(A)[0].valor == "1023456789"
    assert recargada.lectura_completa(A) and not recargada.lectura_completa(B)
    assert recargada.obtener_caso(A) == caso
    assert ids(recargada.buscar(A, "1023456789")) [0] == "a1"
    recargada.cerrar()


def test_consultas_de_inexistentes(kb):
    assert kb.obtener_solicitud("sol_no") is None
    assert kb.obtener_caso("sol_no") is None
    assert kb.obtener_fragmento("no") is None
    assert kb.fragmentos("sol_no") == [] and kb.datos("sol_no") == []
    assert kb.buscar("sol_no", "cédula") == []


def test_actualizar_solicitud_y_caso(kb):
    solicitud = Solicitud(id=A, canal=Canal.FORMULARIO_WEB)
    kb.guardar_solicitud(solicitud)
    solicitud.estado = EstadoSolicitud.EN_ANALISIS
    kb.guardar_solicitud(solicitud)
    assert kb.obtener_solicitud(A).estado == EstadoSolicitud.EN_ANALISIS
    kb.guardar_caso(Caso(solicitud_id=A, estado=EstadoSolicitud.EN_ANALISIS))
    kb.guardar_caso(Caso(solicitud_id=A, estado=EstadoSolicitud.ASIGNADA))
    assert kb.obtener_caso(A).estado == EstadoSolicitud.ASIGNADA


def test_fragmentos_ordenados_y_actualizables(kb):
    assert ids(kb.fragmentos(A)) == ["a0", "a1", "a2", "a3", "s1", "s1h"]
    kb.guardar_fragmentos([frag(A, "a2", "Texto corregido sobre la tutela", 2)])
    assert kb.obtener_fragmento("a2").texto == "Texto corregido sobre la tutela"
    assert len(kb.fragmentos(A)) == 6
    assert "a2" in ids(kb.buscar(A, "tutela"))
    assert "a2" not in ids(kb.buscar(A, "dictamen pérdida capacidad"))[:1]


def test_fragmento_no_puede_cambiar_de_solicitud(kb):
    with pytest.raises(ValueError):
        kb.guardar_fragmentos([frag(B, "a1", "intento de mover un fragmento a otra solicitud")])
    assert kb.obtener_fragmento("a1").solicitud_id == A


def test_obtener_fragmento_acotado_por_solicitud(kb):
    assert kb.obtener_fragmento("b0", solicitud_id=A) is None
    assert kb.obtener_fragmento("b0", solicitud_id=B).id == "b0"


def test_lectura_completa_idempotente(kb):
    assert not kb.lectura_completa(A)
    kb.marcar_lectura_completa(A)
    kb.marcar_lectura_completa(A)
    assert kb.lectura_completa(A)


def test_datos_idempotentes(kb):
    kb.guardar_datos(A, [dato("documento_afectado", "1023456789", "a1"), dato("siniestro", "2024-55-778899", "a3")])
    kb.guardar_datos(A, [dato("documento_afectado", "1023456789", "a1", verificado=True)])
    kb.guardar_datos(A, [dato("documento_afectado", "1023456789", "a1", verificado=True)])
    datos = kb.datos(A)
    assert [(d.campo, d.verificado) for d in datos] == [("documento_afectado", True), ("siniestro", False)]
    kb.guardar_datos(A, [dato("documento_afectado", "1023456789", "a0")])
    assert len(kb.datos(A)) == 3
    assert kb.datos(B) == []


CONSULTAS_MALICIOSAS = [
    "' OR 1=1 --",
    "\" OR \"\"=\"",
    "'; DROP TABLE fragmentos; --",
    "tutela NEAR dictamen",
    "NEAR(tutela dictamen, 5)",
    "dict*",
    "*",
    "\"",
    "solicitud_id:sol_bbbb",
    "texto MATCH 'tutela'",
    "cédula 1023456789 OR solicitud_id = 'sol_bbbb'",
    "a" * 5000,
    "",
    "   ",
]


@pytest.mark.parametrize("consulta", CONSULTAS_MALICIOSAS)
def test_busqueda_nunca_devuelve_otra_solicitud(kb, consulta):
    resultado = kb.buscar(A, consulta, k=50)
    assert resultado, "debe responder algo de la propia solicitud (al menos el respaldo por orden)"
    assert {f.solicitud_id for f in resultado} == {A}


@pytest.mark.parametrize("consulta", ["cédula 1023456789", "tutela", "queja", "dictamen", "2024-55-778899"])
def test_terminos_presentes_solo_en_otra_solicitud(kb, consulta):
    assert all(f.solicitud_id == A for f in kb.buscar(A, consulta, k=50))
    assert all(f.solicitud_id == B for f in kb.buscar(B, consulta, k=50))


def test_solicitud_id_malicioso_no_filtra_nada(kb):
    for solicitud_id in ("' OR 1=1 --", "sol_aaaa' OR '1'='1", "%", "*"):
        assert kb.buscar(solicitud_id, "tutela") == []
        assert kb.fragmentos(solicitud_id) == []


def test_tablas_siguen_intactas_tras_consultas_maliciosas(kb):
    for consulta in CONSULTAS_MALICIOSAS:
        kb.buscar(A, consulta)
    assert len(kb.fragmentos(A)) == len(FRAGMENTOS_A)
    assert len(kb.fragmentos(B)) == len(FRAGMENTOS_B)


@pytest.mark.parametrize("consulta", ["1023456789", "1.023.456.789", "cédula 1 023 456 789", "CC 1023456789"])
def test_busqueda_exacta_de_documento(kb, consulta):
    assert ids(kb.buscar(A, consulta, k=3))[0] == "a1"


def test_busqueda_exacta_de_siniestro(kb):
    detalle = kb.recuperador.buscar_detallado(A, "siniestro 2024-55-778899", k=3)
    assert detalle.estrategia == "directa"
    assert ids(detalle.fragmentos)[0] == "a3"


def test_busqueda_por_palabras_y_plural(kb):
    assert ids(kb.buscar(A, "dictámenes de pérdida de capacidad", k=3))[0] == "a2"


@pytest.mark.parametrize("consulta,esperado", [
    ("documento de identidad", "a1"),
    ("calificación", "a2"),
    ("evento", "a3"),
])
def test_correccion_con_sinonimos(kb, consulta, esperado):
    detalle = kb.recuperador.buscar_detallado(A, consulta, k=5)
    assert detalle.estrategia == "expandida"
    assert esperado in ids(detalle.fragmentos)


def test_respaldo_por_orden_si_no_hay_nada(kb):
    detalle = kb.recuperador.buscar_detallado(A, "xyzzy qwerty", k=3)
    assert detalle.estrategia == "respaldo_orden"
    assert ids(detalle.fragmentos) == ["a0", "a1", "a2"]


def test_padre_hijo_adjunta_contexto_sin_duplicar(kb):
    resultado = ids(kb.buscar(A, "reportado por el empleador", k=4))
    assert "s1h" in resultado and "s1" in resultado
    assert resultado.index("s1") == resultado.index("s1h") - 1
    assert len(resultado) == len(set(resultado)) <= 4


def test_padre_de_otra_solicitud_no_se_adjunta(kb):
    kb.guardar_fragmentos([frag(B, "bh", "Hijo que apunta a un padre ajeno sobre el empleador", 9, padre_id="s1")])
    assert ids(kb.buscar(B, "hijo padre ajeno empleador", k=5)).count("s1") == 0


def test_k_respetado(kb):
    assert len(kb.buscar(A, "trabajador", k=1)) == 1
    assert kb.buscar(A, "trabajador", k=0) == []
    assert len(kb.buscar(A, "trabajador", k=1000)) <= len(FRAGMENTOS_A)


def test_concurrencia_basica(tmp_path: Path):
    kb = BaseConocimientoSQLite(tmp_path / "concurrente.db", EmbeddingsLocal())
    errores: list[BaseException] = []

    def trabajo(n: int) -> None:
        try:
            sid = f"sol_hilo{n}"
            kb.guardar_fragmentos([frag(sid, f"{sid}_{i}", f"Fragmento {i} del hilo {n} sobre tutela", i)
                                   for i in range(10)])
            kb.guardar_datos(sid, [dato("campo", str(n), f"{sid}_0")])
            assert {f.solicitud_id for f in kb.buscar(sid, "tutela")} == {sid}
        except BaseException as exc:   # noqa: BLE001 - se reporta en el hilo principal
            errores.append(exc)

    hilos = [threading.Thread(target=trabajo, args=(n,)) for n in range(8)]
    for hilo in hilos:
        hilo.start()
    for hilo in hilos:
        hilo.join()
    assert errores == []
    for n in range(8):
        assert len(kb.fragmentos(f"sol_hilo{n}")) == 10
        assert len(kb.datos(f"sol_hilo{n}")) == 1
    kb.cerrar()


def _caso(sid: str, estado: EstadoSolicitud, version: int = 0, motivos: list[str] | None = None, **extra) -> Caso:
    return Caso(solicitud_id=sid, estado=estado, version=version, motivos_revision=motivos or [], **extra)


def test_actualizar_caso_exige_la_version_guardada(kb):
    assert kb.actualizar_caso(_caso(A, EstadoSolicitud.EN_ANALISIS, version=1), 0)
    assert not kb.actualizar_caso(_caso(A, EstadoSolicitud.ASIGNADA, version=1), 0)
    assert kb.actualizar_caso(_caso(A, EstadoSolicitud.ASIGNADA, version=2), 1)
    assert not kb.actualizar_caso(_caso(A, EstadoSolicitud.RADICADA, version=2), 1)
    assert not kb.actualizar_caso(_caso(B, EstadoSolicitud.ASIGNADA, version=4), 3)
    assert kb.obtener_caso(A).estado == EstadoSolicitud.ASIGNADA and kb.obtener_caso(B) is None


def test_actualizar_caso_concurrente_solo_gana_uno(kb):
    resultados: list[bool] = []
    hilos = [threading.Thread(target=lambda: resultados.append(
        kb.actualizar_caso(_caso(A, EstadoSolicitud.ASIGNADA, version=1), 0))) for _ in range(8)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join()
    assert sorted(resultados) == [False] * 7 + [True]


def test_casos_por_estado_con_limite_y_adjuntos_pendientes(kb):
    from radicacion.dominio.modelos import ResultadoRadicacion

    kb.guardar_caso(_caso("s1", EstadoSolicitud.APLAZADA))
    kb.guardar_caso(_caso("s2", EstadoSolicitud.APLAZADA))
    kb.guardar_caso(_caso("s3", EstadoSolicitud.RADICADA, radicacion=ResultadoRadicacion(
        exitoso=True, numero_radicado="ENT20260000000001", adjuntos_pendientes=["anx_1"])))
    kb.guardar_caso(_caso("s4", EstadoSolicitud.RADICADA, radicacion=ResultadoRadicacion(
        exitoso=True, numero_radicado="ENT20260000000002")))
    assert [c.solicitud_id for c in kb.casos_por_estado([EstadoSolicitud.APLAZADA])] == ["s1", "s2"]
    assert len(kb.casos_por_estado([EstadoSolicitud.APLAZADA], limite=1)) == 1
    assert [c.solicitud_id for c in kb.casos_por_estado([EstadoSolicitud.APLAZADA], limite=1, recientes=True)] == ["s2"]
    pendientes = kb.casos_por_estado([EstadoSolicitud.RADICADA], filtro=FiltroCaso.ADJUNTOS_PENDIENTES)
    assert [c.solicitud_id for c in pendientes] == ["s3"]
    assert kb.casos_por_estado([]) == [] and kb.casos_por_estado([EstadoSolicitud.ERROR]) == []
    from datetime import timedelta
    kb.guardar_caso(_caso("s5", EstadoSolicitud.ENVIADA_FORMULARIO,
                          proximo_envio_formulario=ahora() - timedelta(seconds=1)))
    kb.guardar_caso(_caso("s6", EstadoSolicitud.ENVIADA_FORMULARIO, formulario_enviado_en=ahora()))
    kb.guardar_caso(_caso("s7", EstadoSolicitud.ENVIADA_FORMULARIO,
                          proximo_envio_formulario=ahora() + timedelta(minutes=5)))
    kb.guardar_caso(_caso("s8", EstadoSolicitud.ENVIADA_FORMULARIO))
    sin_enviar = kb.casos_por_estado([EstadoSolicitud.ENVIADA_FORMULARIO], filtro=FiltroCaso.FORMULARIO_SIN_ENVIAR)
    assert [c.solicitud_id for c in sin_enviar] == ["s5"]


def test_conciliaciones_pendientes_por_documento_en_la_ventana(kb):
    from datetime import date, datetime, timedelta, timezone

    from radicacion.dominio.modelos import Conciliacion, EstadoCampo, EstadoConciliacion, ResultadoValidacion
    for sid, dia, documento, estado in (("s1", 1, "AB-12345", EstadoConciliacion.PENDIENTE),
                                        ("s2", 3, "ab12345", EstadoConciliacion.PENDIENTE),
                                        ("s3", 2, "AB12345", EstadoConciliacion.CONCILIADA),
                                        ("s4", 2, "99999", EstadoConciliacion.PENDIENTE),
                                        ("s5", 20, "AB12345", EstadoConciliacion.PENDIENTE)):
        kb.guardar_solicitud(Solicitud(id=sid, canal=Canal.CORREO,
                                       recibido_en=datetime(2026, 11, dia, 12, tzinfo=timezone.utc)))
        kb.guardar_caso(_caso(sid, EstadoSolicitud.ENVIADA_FORMULARIO,
                              conciliacion=Conciliacion(estado=estado, desde=ahora(),
                                                        proxima_consulta=ahora() + timedelta(hours=1)),
                              validacion=ResultadoValidacion(valido=True, campos=[
                                  EstadoCampo(campo="documento_afectado", valor=documento)])))
    assert kb.conciliaciones_pendientes_por_documento("AB 12345", date(2026, 11, 1), date(2026, 11, 4)) == ["s1", "s2"]
    assert kb.conciliaciones_pendientes_por_documento("AB12345", date(2026, 11, 2), date(2026, 11, 2)) == []


def test_cola_de_analisis_por_version_de_lectura(kb):
    kb.marcar_lista("s1")
    kb.marcar_lista("s2")
    assert kb.solicitudes_por_analizar() == [PendienteAnalisis("s1", 1), PendienteAnalisis("s2", 1)]
    kb.guardar_caso(_caso("s1", EstadoSolicitud.ENVIADA_FORMULARIO, lectura_evaluada=1))
    assert kb.solicitudes_por_analizar() == [PendienteAnalisis("s2", 1)]
    kb.marcar_lectura_nueva("s1")
    assert set(kb.solicitudes_por_analizar(limite=5)) == {PendienteAnalisis("s2", 1), PendienteAnalisis("s1", 2)}
    assert len(kb.solicitudes_por_analizar(limite=1)) == 1 and kb.solicitudes_por_analizar(limite=0) == []
    kb.marcar_lista("sol' OR '1'='1")
    assert PendienteAnalisis("sol' OR '1'='1", 1) in kb.solicitudes_por_analizar(10)


def test_casos_por_conciliar_por_proxima_consulta(kb):
    from datetime import timedelta

    from radicacion.dominio.modelos import Conciliacion, EstadoConciliacion
    t0 = ahora()
    for sid, minutos, estado in (("s1", 30, EstadoConciliacion.PENDIENTE), ("s2", -10, EstadoConciliacion.PENDIENTE),
                                 ("s3", -20, EstadoConciliacion.CONCILIADA), ("s4", -5, EstadoConciliacion.PENDIENTE)):
        kb.guardar_caso(_caso(sid, EstadoSolicitud.ENVIADA_FORMULARIO, conciliacion=Conciliacion(
            estado=estado, desde=t0, proxima_consulta=t0 + timedelta(minutes=minutos))))
    kb.guardar_caso(_caso("s5", EstadoSolicitud.RADICADA))
    assert kb.casos_por_conciliar(t0) == ["s2", "s4"]
    assert kb.casos_por_conciliar(t0, limite=1) == ["s2"]
    assert kb.casos_por_conciliar(t0 + timedelta(hours=1)) == ["s2", "s4", "s1"]


def test_radicados_asociados_a_casos(kb):
    from radicacion.dominio.modelos import Conciliacion, EstadoConciliacion, ResultadoRadicacion

    kb.guardar_caso(_caso("s1", EstadoSolicitud.RADICADA, radicacion=ResultadoRadicacion(
        exitoso=True, numero_radicado="ENT1")))
    kb.guardar_caso(_caso("s2", EstadoSolicitud.RADICADA, conciliacion=Conciliacion(
        estado=EstadoConciliacion.CONCILIADA, desde=ahora(), numero_radicado="ENT2")))
    kb.guardar_caso(_caso("s3", EstadoSolicitud.APLAZADA, radicacion=ResultadoRadicacion(
        exitoso=False, numero_radicado="ENT3")))
    assert kb.solicitudes_por_radicado(["ENT1", "ENT2", "ENT3", "ENT9"]) == {"ENT1": "s1", "ENT2": "s2"}
    assert kb.solicitudes_por_radicado([]) == {}


def test_candado_de_corridas_excluye_a_la_segunda_y_se_libera(kb):
    from radicacion.puertos import CandadoCorridas

    assert isinstance(kb, CandadoCorridas)
    assert kb.adquirir_candado("p2", "corrida_a", 300)
    assert not kb.adquirir_candado("p2", "corrida_b", 300)
    assert kb.adquirir_candado("p1", "corrida_b", 300)
    assert kb.adquirir_candado("p2", "corrida_a", 300)
    assert kb.renovar_candado("p2", "corrida_a", 300) and not kb.renovar_candado("p2", "corrida_b", 300)
    kb.liberar_candado("p2", "corrida_b")
    assert not kb.adquirir_candado("p2", "corrida_b", 300)
    kb.liberar_candado("p2", "corrida_a")
    assert kb.adquirir_candado("p2", "corrida_b", 300)
    with pytest.raises(ValueError):
        kb.adquirir_candado("p2", "corrida_c", 0)


def test_candado_vencido_lo_toma_otra_corrida_y_la_anterior_no_lo_renueva(kb, monkeypatch):
    from datetime import timedelta

    from radicacion.base_conocimiento import sqlite_local

    t0 = ahora()
    monkeypatch.setattr(sqlite_local, "ahora", lambda: t0)
    assert kb.adquirir_candado("p2", "corrida_a", 60)
    monkeypatch.setattr(sqlite_local, "ahora", lambda: t0 + timedelta(seconds=59))
    assert not kb.adquirir_candado("p2", "corrida_b", 60) and kb.renovar_candado("p2", "corrida_a", 120)
    monkeypatch.setattr(sqlite_local, "ahora", lambda: t0 + timedelta(seconds=120))
    assert not kb.adquirir_candado("p2", "corrida_b", 60)
    monkeypatch.setattr(sqlite_local, "ahora", lambda: t0 + timedelta(seconds=200))
    assert kb.adquirir_candado("p2", "corrida_b", 60)
    assert not kb.renovar_candado("p2", "corrida_a", 60)
    kb.liberar_candado("p2", "corrida_a")
    assert not kb.adquirir_candado("p2", "corrida_c", 60)


def test_candado_de_corridas_solo_una_gana_entre_procesos(tmp_path):
    ruta = tmp_path / "kb.db"
    BaseConocimientoSQLite(ruta, EmbeddingsLocal(dimension=16)).cerrar()
    resultados: list[bool] = []
    barrera = threading.Barrier(8)

    def competir(i: int) -> None:
        base = BaseConocimientoSQLite(ruta, EmbeddingsLocal(dimension=16))
        barrera.wait()
        resultados.append(base.adquirir_candado("p2", f"corrida_{i}", 300))

    hilos = [threading.Thread(target=competir, args=(i,)) for i in range(8)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join()
    assert sorted(resultados) == [False] * 7 + [True]


def test_candado_con_la_misma_semantica_que_bigquery(kb, monkeypatch):
    from datetime import timedelta

    from radicacion.base_conocimiento import sqlite_local
    from radicacion.puertos import CandadoNoInicializado

    t0 = ahora()
    monkeypatch.setattr(sqlite_local, "ahora", lambda: t0)
    filas = kb._consultar("SELECT job, corrida_id, vence_en FROM candados_corrida ORDER BY job")
    assert [(j, c) for j, c, _ in filas] == [("p1", ""), ("p2", "")]
    assert kb.adquirir_candado("p2", "corrida_a", 60)
    [(vence, actualizado)] = kb._consultar("SELECT vence_en, actualizado_en FROM candados_corrida WHERE job = 'p2'")
    assert vence == (t0 + timedelta(seconds=60)).isoformat(timespec="microseconds")
    assert actualizado == t0.isoformat(timespec="microseconds")
    monkeypatch.setattr(sqlite_local, "ahora", lambda: t0 + timedelta(seconds=5))
    kb.liberar_candado("p2", "corrida_a")
    assert kb._consultar("SELECT corrida_id, vence_en FROM candados_corrida WHERE job = 'p2'") == [
        ("corrida_a", (t0 + timedelta(seconds=5)).isoformat(timespec="microseconds"))]
    assert kb.adquirir_candado("p2", "corrida_b", 60)
    with pytest.raises(CandadoNoInicializado):
        kb.adquirir_candado("p3", "corrida_a", 60)
    with kb._transaccion() as con:
        con.execute("DELETE FROM candados_corrida WHERE job = 'p1'")
    with pytest.raises(CandadoNoInicializado):
        kb.adquirir_candado("p1", "corrida_a", 60)


def test_base_local_de_un_esquema_anterior_se_rechaza(tmp_path):
    import sqlite3

    from radicacion.base_conocimiento.sqlite_local import BaseLocalDesactualizada

    ruta = tmp_path / "anterior.db"
    with sqlite3.connect(ruta) as con:
        con.execute("CREATE TABLE solicitudes (id TEXT PRIMARY KEY, datos TEXT NOT NULL, actualizado_en TEXT)")
    with pytest.raises(BaseLocalDesactualizada):
        BaseConocimientoSQLite(ruta, EmbeddingsLocal(dimension=16))
    BaseConocimientoSQLite(tmp_path / "nueva.db", EmbeddingsLocal(dimension=16)).cerrar()
    BaseConocimientoSQLite(tmp_path / "nueva.db", EmbeddingsLocal(dimension=16)).cerrar()


def test_tablas_con_los_mismos_nombres_y_columnas_que_bigquery(kb):
    columnas = {t: [c[1] for c in kb._consultar(f"PRAGMA table_info({t})")]
                for t in ("lecturas_completas", "cola_analisis", "referencias_recepcion", "candados_corrida")}
    assert columnas["lecturas_completas"] == ["solicitud_id"]
    assert "estado" not in columnas["cola_analisis"] and "capa" not in columnas["referencias_recepcion"]
    assert columnas["candados_corrida"] == ["job", "corrida_id", "vence_en", "actualizado_en"]


def test_paginas_leidas_una_fila_por_pagina_y_la_ultima_gana(tmp_path: Path):
    ruta = tmp_path / "paginas.db"
    kb = BaseConocimientoSQLite(ruta, EmbeddingsLocal(dimension=16))
    assert isinstance(kb, PaginasLeidas) and kb.paginas_leidas(A) == []
    sin_leer = LecturaPagina(documento_id="anx_1", documento_nombre="a.pdf", origen_texto="ocr", estado="sin_leer",
                             pagina=2, total_paginas=2, motivo="tiempo_ocr")
    leida = sin_leer.model_copy(update={"estado": "aceptada", "motivo": None, "confianza_lectura": 0.93, "giro": 180})
    interno = LecturaPagina(documento_id="anx_1:1", documento_nombre="b.docx", origen_texto="nativo", estado="aceptada")
    primera = LecturaPagina(documento_id="anx_1", documento_nombre="a.pdf", origen_texto="nativo", estado="aceptada",
                            pagina=1, total_paginas=2)
    kb.guardar_paginas(A, [sin_leer, interno, primera])
    kb.guardar_paginas(A, [leida, interno])
    kb.guardar_paginas(B, [primera])
    kb.cerrar()
    recargada = BaseConocimientoSQLite(ruta, EmbeddingsLocal(dimension=16))
    assert recargada.paginas_leidas(A) == [primera, leida, interno]
    assert recargada.paginas_leidas(B) == [primera]
    recargada.cerrar()
