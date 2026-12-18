"""Job de P1 sobre un buzón simulado: desenlaces, aplazamiento, reanudación, presupuestos y que nada se pierda."""
from __future__ import annotations

import json
from datetime import timedelta

import httpx
import pytest
from graph_falso import BuzonGraph, mime

from radicacion.adaptadores.fuente_carpeta import FuenteCarpeta
from radicacion.adaptadores.conciliacion_local import ConciliacionSimulada
from radicacion.adaptadores.sgdea_simulado import SGDEASimulado
from radicacion.app import job_p2
from radicacion.app.contenedor import construir_p1, construir_p2
from radicacion.app.job_p1 import ProcesadorRecepcion
from radicacion.config import Config
from radicacion.transversal.resiliencia import Presupuesto, es_falla_transitoria

DESENLACES = ("RAD:NUEVA", "RAD:COMPLEMENTO", "RAD:DUPLICADO", "RAD:COMPLEMENTO-RADICADO", "RAD:REVISION")


@pytest.fixture()
def c(tmp_path):
    return construir_p1(Config(dir_datos=tmp_path / "datos", proveedor_ocr="simulado", aislar_lectura=False))


def _correr(c, fuente, limite: int = 20, **kw) -> dict[str, int]:
    return ProcesadorRecepcion(c.p1, fuente, **kw).ejecutar(limite)


def _p2(c):
    return construir_p2(c.cfg, sgdea=SGDEASimulado(), conciliacion=ConciliacionSimulada())


def _ciclo(c, c2, fuente) -> list[str]:
    """Corrida del job P1 y luego, por separado, del job P2. Devuelve las solicitudes que tocó P1."""
    procesador = ProcesadorRecepcion(c.p1, fuente)
    procesador.ejecutar(20)
    job_p2.ejecutar(c2)
    return procesador.solicitudes


def _desenlace(categorias: list[str]) -> str | None:
    return next((x for x in categorias if x.startswith(DESENLACES)), None)


def _nada_se_pierde(buzon: BuzonGraph) -> None:
    """Todo mensaje tiene desenlace, o sigue en la carpeta de entrada sin reclamo vigente."""
    for m in buzon.mensajes.values():
        assert _desenlace(m.categorias) or (m.carpeta == "entrada" and not any("EN-PROCESO" in x for x in m.categorias))


def _solicitudes(c) -> int:
    return c.kb._consultar("SELECT COUNT(1) FROM solicitudes")[0][0]


def test_corrida_marca_nueva_duplicado_y_complemento(c):
    buzon = BuzonGraph()
    buzon.agregar("m1", mime("Copia de dictamen"), hilo="h1")
    buzon.agregar("m2", mime("Copia de dictamen"), hilo="h2")
    buzon.agregar("m3", mime("RE: Copia de dictamen", cuerpo="Adjunto el soporte faltante.",
                             adjuntos=(("adicional.pdf", b"%PDF-1.4 otro soporte"),)), hilo="h1")
    resumen = _correr(c, buzon.fuente())
    assert (resumen["nuevas"], resumen["duplicadas"], resumen["complementos"], resumen["errores"]) == (1, 1, 1, 0)
    s1 = next(x for x in buzon.categorias("m1") if x.startswith("RAD:SOLICITUD:")).split(":")[2]
    assert buzon.categorias("m1")[0] == "RAD:NUEVA"
    assert buzon.categorias("m2")[0] == "RAD:DUPLICADO" and f"RAD:ASOCIADA:{s1}" in buzon.categorias("m2")
    assert buzon.categorias("m3") == ["RAD:COMPLEMENTO", f"RAD:SOLICITUD:{s1}"]
    assert {m.carpeta for m in buzon.mensajes.values()} == {"procesadas"}
    assert _solicitudes(c) == 2
    _nada_se_pierde(buzon)


def test_falla_transitoria_se_aplaza_y_la_siguiente_corrida_la_procesa(c):
    buzon = BuzonGraph()
    buzon.agregar("m1", mime("Uno"))
    buzon.fallas["descargar"] = [503] * 4
    resumen = _correr(c, buzon.fuente())
    assert (resumen["aplazadas"], resumen["recibidas"]) == (1, 0)
    assert buzon.categorias("m1") == ["RAD:REINTENTO:1"]
    _nada_se_pierde(buzon)
    resumen = _correr(c, buzon.fuente())
    assert resumen["nuevas"] == 1
    assert buzon.categorias("m1")[:2] == ["RAD:REINTENTO:1", "RAD:NUEVA"]


def test_reintentos_agotados_pasan_a_revision(c):
    buzon = BuzonGraph()
    buzon.agregar("m1", mime("Uno"))
    for esperado in ("aplazadas", "revision"):
        buzon.fallas["descargar"] = [503] * 4
        assert _correr(c, buzon.fuente(max_reintentos=1))[esperado] == 1
    assert buzon.categorias("m1") == ["RAD:REINTENTO:1", "RAD:REVISION:reintentos_agotados"]
    _nada_se_pierde(buzon)


def test_error_del_caso_pasa_a_revision_con_motivo(c, monkeypatch):
    buzon = BuzonGraph()
    buzon.agregar("m1", mime("Uno"))
    monkeypatch.setattr(c.p1, "ingresar", lambda *a, **k: (_ for _ in ()).throw(ValueError("dato")))
    resumen = _correr(c, buzon.fuente())
    assert (resumen["revision"], resumen["aplazadas"]) == (1, 0)
    assert buzon.categorias("m1") == ["RAD:REVISION:ValueError"]
    _nada_se_pierde(buzon)


def test_corrida_interrumpida_antes_del_cierre_se_reanuda_sin_duplicar(c):
    buzon = BuzonGraph()
    buzon.agregar("m1", mime("Uno"))
    fuente = buzon.fuente()
    original = fuente.cerrar

    def cierre_caido(*_a, **_k):
        raise httpx.ConnectError("sin red")
    fuente.cerrar = cierre_caido
    assert _correr(c, fuente)["errores"] == 1
    assert any("EN-PROCESO" in x for x in buzon.categorias("m1"))
    fuente.cerrar = original
    assert _correr(c, buzon.fuente())["recibidas"] == 0
    buzon.ahora += timedelta(hours=1)
    resumen = _correr(c, buzon.fuente())
    assert (resumen["reanudadas"], resumen["nuevas"]) == (1, 1)
    assert buzon.categorias("m1")[0] == "RAD:NUEVA"
    assert _solicitudes(c) == 1


def test_presupuesto_agotado_deja_pendientes_sin_reclamar(c):
    buzon = BuzonGraph()
    for i in range(3):
        buzon.agregar(f"m{i}", mime(f"Asunto {i}"))
    reloj = [0.0]

    def avanzar(_solicitud_id: str) -> None:
        reloj[0] += 6
    resumen = _correr(c, buzon.fuente(), presupuesto=Presupuesto(15, reloj=lambda: reloj[0]),
                      presupuesto_solicitud_s=10, al_avanzar=avanzar)
    assert (resumen["nuevas"], resumen["sin_tiempo"]) == (1, 1)
    assert buzon.categorias("m1") == [] and buzon.categorias("m2") == []
    _nada_se_pierde(buzon)


def test_fallas_transitorias_seguidas_detienen_la_corrida(c):
    buzon = BuzonGraph()
    for i in range(4):
        buzon.agregar(f"m{i}", mime(f"Asunto {i}"))
    buzon.fallas["descargar"] = [503] * 40
    resumen = _correr(c, buzon.fuente(), max_fallas_seguidas=2)
    assert (resumen["aplazadas"], resumen["detenida_por_fallas"]) == (2, 1)
    assert buzon.categorias("m2") == [] and buzon.categorias("m3") == []
    _nada_se_pierde(buzon)


def test_reclamo_perdido_no_se_procesa(c):
    buzon = BuzonGraph()
    buzon.agregar("m1", mime("Uno"))
    primero = iter([True])
    buzon.antes_de_escribir = lambda i: next(primero, False) and buzon.tocar(i, ["RAD:EN-PROCESO:1:otro"])
    resumen = _correr(c, buzon.fuente())
    assert (resumen["omitidas"], resumen["recibidas"]) == (1, 0)
    assert buzon.categorias("m1") == ["RAD:EN-PROCESO:1:otro"]


def test_concurrencia_acotada_procesa_todo(c):
    buzon = BuzonGraph()
    for i in range(5):
        buzon.agregar(f"m{i}", mime(f"Asunto {i}"))
    resumen = _correr(c, buzon.fuente(), concurrencia=2)
    assert (resumen["nuevas"], resumen["errores"]) == (5, 0)
    _nada_se_pierde(buzon)


def test_complemento_deja_lectura_nueva_para_p2(c):
    buzon = BuzonGraph()
    buzon.agregar("m1", mime("Solicitud"), hilo="h1")
    _correr(c, buzon.fuente())
    [lista] = c.kb.solicitudes_por_analizar(10)
    assert lista.lectura_version == 1
    buzon.agregar("m2", mime("RE: Solicitud", cuerpo="Envío lo pendiente",
                             adjuntos=(("nuevo.pdf", b"%PDF-1.4 nuevo"),)), hilo="h1")
    assert _correr(c, buzon.fuente())["complementos"] == 1
    assert [(p.solicitud_id, p.lectura_version) for p in c.kb.solicitudes_por_analizar(10)] == [(lista.solicitud_id, 2)]


def test_correo_con_mime_demasiado_profundo_pasa_a_revision_con_motivo_y_la_corrida_sigue(c):
    profundo = [b"From: a@correo-ejemplo.co\r\nSubject: profundo\r\nMIME-Version: 1.0\r\n"]
    profundo += [f'Content-Type: multipart/mixed; boundary="b{i}"\r\n\r\n--b{i}\r\n'.encode() for i in range(3000)]
    profundo.append(b"Content-Type: text/plain\r\n\r\nhola\r\n")
    buzon = BuzonGraph()
    buzon.agregar("m1", b"".join(profundo))
    buzon.agregar("m2", mime("Dos"))
    resumen = _correr(c, buzon.fuente())
    assert (resumen["revision"], resumen["nuevas"], resumen["errores"]) == (1, 1, 0)
    assert buzon.categorias("m1") == ["RAD:REVISION:mime_demasiado_profundo"]
    assert buzon.categorias("m2")[0] == "RAD:NUEVA"
    _nada_se_pierde(buzon)


def test_fuente_carpeta_cumple_el_ciclo_y_registra_desenlaces(c, tmp_path):
    carpeta = tmp_path / "entrada"
    carpeta.mkdir()
    (carpeta / "1.json").write_text(json.dumps({"canal": "correo", "remitente": "a@ejemplo.co", "asunto": "Caso",
                                                "cuerpo": "Solicito información", "id_externo": "web-1",
                                                "hilo": "h1"}), encoding="utf-8")
    (carpeta / "2.json").write_text(json.dumps({"canal": "correo", "remitente": "a@ejemplo.co", "asunto": "RE: Caso",
                                                "cuerpo": "Agrego un dato nuevo", "id_externo": "web-2",
                                                "hilo": "h1"}), encoding="utf-8")
    (carpeta / "3.json").write_text("{no es json", encoding="utf-8")
    fuente = FuenteCarpeta(carpeta)
    resumen = _correr(c, fuente)
    assert (resumen["nuevas"], resumen["complementos"], resumen["revision"]) == (1, 1, 1)
    desenlaces = fuente.desenlaces()
    assert desenlaces["web-1"]["ingreso"] == "nueva"
    assert desenlaces["web-2"]["ingreso"] == "complemento"
    assert desenlaces["web-2"]["solicitud_id"] == desenlaces["web-1"]["solicitud_id"]
    assert desenlaces["archivo:3.json"]["revision"] == "JSONDecodeError"
    assert list(FuenteCarpeta(carpeta).pendientes()) == []


def test_fuente_carpeta_aplaza_y_limita_reintentos(tmp_path):
    (tmp_path / "1.json").write_text(json.dumps({"canal": "correo", "id_externo": "web-1"}), encoding="utf-8")
    fuente = FuenteCarpeta(tmp_path, max_reintentos=1)
    mensaje = fuente.reclamar(next(fuente.pendientes()))
    assert fuente.reclamar(mensaje) is None
    assert fuente.aplazar(mensaje, "ConnectError") is True
    otra = FuenteCarpeta(tmp_path, max_reintentos=1)
    pendiente = next(otra.pendientes())
    assert pendiente.reintentos == 1
    assert otra.aplazar(otra.reclamar(pendiente), "ConnectError") is False
    assert otra.desenlaces()["web-1"]["revision"] == "reintentos_agotados"


@pytest.mark.parametrize("error,transitoria", [
    (httpx.ConnectError("x"), True),
    (httpx.HTTPStatusError("x", request=httpx.Request("GET", "https://x"), response=httpx.Response(503)), True),
    (httpx.HTTPStatusError("x", request=httpx.Request("GET", "https://x"), response=httpx.Response(429)), True),
    (httpx.HTTPStatusError("x", request=httpx.Request("GET", "https://x"), response=httpx.Response(400)), False),
    (TimeoutError(), True),
    (type("ServiceUnavailable", (Exception,), {})(), True),
    (ValueError("dato"), False),
    (KeyError("x"), False),
])
def test_clasificacion_de_fallas(error, transitoria):
    assert es_falla_transitoria(error) is transitoria


def test_duplicado_no_consulta_la_ia_y_queda_para_el_radicador(c, tmp_path):
    from radicacion.dominio.modelos import EstadoSolicitud

    carpeta = tmp_path / "entrada"
    carpeta.mkdir()
    for i in (1, 2):
        (carpeta / f"{i}.json").write_text(json.dumps({
            "canal": "correo", "remitente": "a@ejemplo.co", "asunto": "Queja por demora en el pago",
            "cuerpo": "Presento queja por la demora en el pago de mi incapacidad.", "id_externo": f"web-{i}"}),
            encoding="utf-8")
    original, duplicado = _ciclo(c, _p2(c), FuenteCarpeta(carpeta))
    acciones = [e.accion for e in c.auditoria.eventos(duplicado) if e.etapa == "p2.sugerencia"]
    assert acciones and set(acciones) == {"omitida_duplicado"}
    assert c.kb.obtener_caso(duplicado).estado == EstadoSolicitud.ENVIADA_FORMULARIO
    assert c.kb.obtener_solicitud(duplicado).duplicado_de == original
    assert "recibida" in [e.accion for e in c.auditoria.eventos(original) if e.etapa == "p2.sugerencia"]


def test_concurrencia_no_atiende_a_la_vez_mensajes_del_mismo_hilo(c):
    buzon = BuzonGraph()
    buzon.agregar("m1", mime("Solicitud"), hilo="h1")
    buzon.agregar("m2", mime("Otra solicitud"), hilo="h2")
    buzon.agregar("m3", mime("RE: Solicitud", cuerpo="Envío anexo", adjuntos=(("b.pdf", b"%PDF-1.4 b"),)), hilo="h1")
    resumen = _correr(c, buzon.fuente(), concurrencia=3)
    assert (resumen["nuevas"], resumen["complementos"], resumen["errores"]) == (2, 1, 0)
    _nada_se_pierde(buzon)


CONTROVERSIA = ("Presento controversia y apelación frente al dictamen de la junta regional de calificación. "
                "Empresa remitente Empresa Sintética A S.A.S., NIT 860.069.804-2, medicina laboral. Adjunto el dictamen.")
DICTAMEN = "Afectada Laura Sintética Uno, con cédula 1012345678, siniestro 501234563."


def test_documento_protegido_complemento_conciliacion_y_complemento_de_radicado(c):
    from muestras import generar_muestras as gm

    from radicacion.dominio.modelos import EstadoLecturaAnexo, EstadoSolicitud, ahora

    c2 = _p2(c)
    buzon = BuzonGraph()
    protegido = gm.pdf_cifrado(gm.pdf([[DICTAMEN]]))
    buzon.agregar("m1", mime("Controversia dictamen", cuerpo=CONTROVERSIA, adjuntos=(("dictamen.pdf", protegido),)),
                  hilo="h1")
    (sid,) = _ciclo(c, c2, buzon.fuente())
    solicitud = c.kb.obtener_solicitud(sid)
    assert [a.lectura for a in solicitud.anexos] == [EstadoLecturaAnexo.PROTEGIDO]
    caso = c.kb.obtener_caso(sid)
    assert caso.estado == EstadoSolicitud.ESPERANDO_DOCUMENTO and "documento_protegido" in caso.motivos_revision

    buzon.agregar("m2", mime("RE: Controversia dictamen", cuerpo="Envío el dictamen sin clave.",
                             adjuntos=(("dictamen_sin_clave.pdf", gm.pdf([[DICTAMEN]])),)), hilo="h1")
    assert _ciclo(c, c2, buzon.fuente()) == [sid]
    caso = c.kb.obtener_caso(sid)
    assert caso.estado == EstadoSolicitud.ENVIADA_FORMULARIO and c2.sgdea.llamadas == 0
    resumen = c2.formulario.resumen(sid)["resumen"]
    assert {"dictamen.pdf", "dictamen_sin_clave.pdf"} <= {a["nombre"] for a in resumen["anexos"]}

    radicado = c2.conciliacion.radicar_desde_formulario(resumen)
    c2.conciliador.ejecutar(10, momento=ahora() + timedelta(days=1))
    caso = c.kb.obtener_caso(sid)
    assert caso.estado == EstadoSolicitud.RADICADA and caso.radicacion.numero_radicado == radicado.numero_radicado

    buzon.agregar("m3", mime("RE: Controversia dictamen", cuerpo="Agrego un soporte.",
                             adjuntos=(("soporte.pdf", gm.pdf([["Soporte adicional del caso."]])),)), hilo="h1")
    _ciclo(c, c2, buzon.fuente())
    assert buzon.categorias("m3")[0] == "RAD:COMPLEMENTO-RADICADO"
    assert f"RAD:RADICADO:{radicado.numero_radicado}" in buzon.categorias("m3")
    caso = c.kb.obtener_caso(sid)
    soporte = next(a for a in c.kb.obtener_solicitud(sid).anexos if a.nombre == "soporte.pdf")
    assert caso.radicacion.adjuntos_pendientes == [] and soporte.id in caso.radicacion.anexos_incluidos
    assert c2.sgdea.radicados[sid]["adjuntos"] == [soporte.id]

    buzon.agregar("m4", mime("RE: Controversia dictamen", cuerpo="¿Cuál es el estado de mi solicitud?", adjuntos=()),
                  hilo="h1")
    _ciclo(c, c2, buzon.fuente())
    assert buzon.categorias("m4")[0] == "RAD:DUPLICADO"
    assert f"RAD:RADICADO:{radicado.numero_radicado}" in buzon.categorias("m4")


def test_la_fase_de_cada_job_llega_a_los_hilos_que_atienden(c, monkeypatch):
    from radicacion.transversal.observabilidad import fase_actual

    fases: list[str] = []
    reanudar = c.p1.reanudar
    monkeypatch.setattr(c.p1, "reanudar", lambda id_externo: fases.append(fase_actual()) or reanudar(id_externo))
    buzon = BuzonGraph()
    for i in range(3):
        buzon.agregar(f"m{i}", mime(f"Asunto {i}"))
    _correr(c, buzon.fuente(), concurrencia=2)
    assert fases == ["recepcion"] * 3 and fase_actual() == "general"
    vistas: list[str] = []
    job_p2._fase("conciliacion", lambda: vistas.append(fase_actual()) or {}, ())
    assert vistas == ["conciliacion"]
