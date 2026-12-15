"""Auditoría con hash encadenado, filtro de logs con datos personales, reintentos y corta-circuitos."""
from __future__ import annotations

import io
import json
import logging
import threading

import pytest

from radicacion.dominio.modelos import EventoAuditoria
from radicacion.puertos import RegistroAuditoria
from radicacion.transversal import (
    AuditoriaJSONL,
    AuditoriaMemoria,
    CircuitoAbierto,
    CortaCircuitos,
    FiltroPII,
    configurar_logging,
    reintentar,
)

pytestmark = pytest.mark.seguridad

PII = ("juan.perez@correo.com", "3001234567", "1.020.304.050", "Calle 45 # 12-34")


def _evento(i: int = 0, solicitud: str = "sol_1") -> EventoAuditoria:
    return EventoAuditoria(solicitud_id=solicitud, etapa="p2.sugerencia", accion=f"sugerir_{i}",
                           detalle={"nota": f"remitente juan.perez@correo.com cel 3001234567 #{i}",
                                    "cedula": "1.020.304.050", "confianza": 0.93})


def test_cumple_el_puerto(tmp_path) -> None:
    assert isinstance(AuditoriaJSONL(tmp_path / "a.jsonl"), RegistroAuditoria)
    assert isinstance(AuditoriaMemoria(), RegistroAuditoria)


def test_jsonl_registra_enmascarado_y_verifica(tmp_path) -> None:
    ruta = tmp_path / "aud" / "auditoria.jsonl"
    aud = AuditoriaJSONL(ruta)
    for i in range(5):
        aud.registrar(_evento(i))
    aud.registrar(_evento(9, "sol_2"))
    contenido = ruta.read_text(encoding="utf-8")
    assert all(p not in contenido for p in PII)
    assert aud.verificar_integridad()
    eventos = aud.eventos("sol_1")
    assert len(eventos) == 5 and eventos[0].detalle["cedula"] == "[oculto]" and eventos[0].detalle["confianza"] == 0.93


@pytest.mark.parametrize("alteracion", ["modificar", "borrar_intermedia", "reordenar", "insertar", "recalcular_hash"])
def test_jsonl_detecta_alteraciones(tmp_path, alteracion: str) -> None:
    ruta = tmp_path / "a.jsonl"
    aud = AuditoriaJSONL(ruta)
    for i in range(4):
        aud.registrar(_evento(i))
    lineas = ruta.read_text(encoding="utf-8").splitlines()
    if alteracion == "modificar":
        lineas[1] = lineas[1].replace("sugerir_1", "sugerir_X")
    elif alteracion == "borrar_intermedia":
        del lineas[1]
    elif alteracion == "reordenar":
        lineas[1], lineas[2] = lineas[2], lineas[1]
    elif alteracion == "insertar":
        lineas.insert(2, lineas[1])
    else:
        registro = json.loads(lineas[1])
        registro["evento"]["actor"] = "otro"
        from radicacion.transversal.auditoria import calcular_hash
        registro["hash"] = calcular_hash(registro["hash_anterior"], registro["seq"], registro["evento"])
        lineas[1] = json.dumps(registro)
    ruta.write_text("\n".join(lineas) + "\n", encoding="utf-8")
    assert not aud.verificar_integridad()
    assert not AuditoriaJSONL(ruta).verificar_integridad()


def test_jsonl_detecta_truncamiento_con_ancla(tmp_path) -> None:
    ruta = tmp_path / "a.jsonl"
    aud = AuditoriaJSONL(ruta)
    for i in range(3):
        aud.registrar(_evento(i))
    ancla = aud.ultimo_hash
    lineas = ruta.read_text(encoding="utf-8").splitlines()
    ruta.write_text("\n".join(lineas[:-1]) + "\n", encoding="utf-8")
    assert not aud.verificar_integridad()
    assert not AuditoriaJSONL(ruta).verificar_integridad(ancla)
    assert AuditoriaJSONL(ruta).verificar_integridad()


def test_jsonl_continua_la_cadena_entre_instancias(tmp_path) -> None:
    ruta = tmp_path / "a.jsonl"
    AuditoriaJSONL(ruta).registrar(_evento(0))
    otra = AuditoriaJSONL(ruta)
    otra.registrar(_evento(1))
    AuditoriaJSONL(ruta).registrar(_evento(2))
    assert otra.verificar_integridad() and len(otra.eventos("sol_1")) == 3


def test_jsonl_concurrente(tmp_path) -> None:
    aud = AuditoriaJSONL(tmp_path / "a.jsonl")
    hilos = [threading.Thread(target=lambda k=k: [aud.registrar(_evento(k * 100 + j)) for j in range(20)])
             for k in range(5)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join()
    assert aud.verificar_integridad() and len(aud.eventos("sol_1")) == 100


def test_jsonl_no_permite_encadenar_sobre_archivo_corrupto(tmp_path) -> None:
    ruta = tmp_path / "a.jsonl"
    ruta.write_text("esto no es json\n", encoding="utf-8")
    with pytest.raises(RuntimeError):
        AuditoriaJSONL(ruta).registrar(_evento())


def test_memoria_detecta_alteracion() -> None:
    aud = AuditoriaMemoria()
    for i in range(3):
        aud.registrar(_evento(i))
    assert aud.verificar_integridad() and "3001234567" not in json.dumps(aud.registros)
    aud.registros[0]["evento"]["accion"] = "otra"
    assert not aud.verificar_integridad()


def test_logging_json_sin_pii() -> None:
    flujo = io.StringIO()
    handler = configurar_logging("DEBUG", flujo)
    try:
        log = logging.getLogger("radicacion.p1.prueba")
        log.info("Correo de %s con cel %s", "juan.perez@correo.com", "3001234567", extra={"cedula": "1.020.304.050"})
        log.warning("Dirección: %s", "Calle 45 # 12-34")
        try:
            raise ValueError("falló con juan.perez@correo.com")
        except ValueError:
            log.exception("error procesando C.C. 1.020.304.050")
    finally:
        logging.getLogger().removeHandler(handler)
    salida = flujo.getvalue()
    assert all(p not in salida for p in PII), salida
    lineas = [json.loads(x) for x in salida.strip().splitlines()]
    assert len(lineas) == 3 and lineas[0]["severity"] == "INFO" and "[correo]" in lineas[0]["message"]
    assert lineas[0]["cedula"] == "[oculto]" and "exception" in lineas[2]


def test_filtro_pii_antes_de_cualquier_handler() -> None:
    recibidos: list[logging.LogRecord] = []

    class Captura(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            recibidos.append(record)

    captura = Captura()
    captura.addFilter(FiltroPII())
    log = logging.getLogger("radicacion.prueba.captura")
    log.addHandler(captura)
    log.propagate = False
    try:
        log.error("Paciente: Ana María Ruiz, CC %s, %s", "1020304050", {"correo": "juan.perez@correo.com"})
    finally:
        log.removeHandler(captura)
    record = recibidos[0]
    assert record.args is None and "1020304050" not in record.msg and "juan.perez" not in record.msg
    assert "Ana María" not in record.msg


def test_configurar_logging_es_idempotente() -> None:
    raiz = logging.getLogger()
    antes = len(raiz.handlers)
    h1 = configurar_logging("INFO", io.StringIO())
    h2 = configurar_logging("INFO", io.StringIO())
    try:
        assert len(raiz.handlers) == antes + 1 and h1 not in raiz.handlers
    finally:
        raiz.removeHandler(h2)


def test_reintentar_con_backoff_y_jitter() -> None:
    esperas: list[float] = []
    llamadas = {"n": 0}

    def inestable() -> str:
        llamadas["n"] += 1
        if llamadas["n"] < 3:
            raise ConnectionError("caído")
        return "ok"

    assert reintentar(inestable, 4, 1.0, (ConnectionError,), dormir=esperas.append, azar=lambda: 1.0) == "ok"
    assert esperas == [1.0, 2.0]
    esperas.clear()
    llamadas["n"] = 0
    reintentar(inestable, 4, 1.0, (ConnectionError,), dormir=esperas.append, azar=lambda: 0.0)
    assert esperas == [0.5, 1.0]


def test_reintentar_agota_y_propaga() -> None:
    def siempre_falla() -> None:
        raise TimeoutError("sin respuesta")

    with pytest.raises(TimeoutError):
        reintentar(siempre_falla, 3, 0.01, (TimeoutError,), dormir=lambda _: None)


def test_reintentar_no_reintenta_otras_excepciones() -> None:
    llamadas = {"n": 0}

    def error_de_logica() -> None:
        llamadas["n"] += 1
        raise ValueError("respuesta inválida")

    with pytest.raises(ValueError):
        reintentar(error_de_logica, 5, 0.01, (ConnectionError,), dormir=lambda _: None)
    assert llamadas["n"] == 1


def test_reintentar_tope_de_espera() -> None:
    esperas: list[float] = []

    def falla() -> None:
        raise ConnectionError

    with pytest.raises(ConnectionError):
        reintentar(falla, 8, 10.0, (ConnectionError,), espera_max=15.0, dormir=esperas.append, azar=lambda: 1.0)
    assert max(esperas) == 15.0


class _Reloj:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def _falla() -> None:
    raise ConnectionError("IA caída")


def test_corta_circuitos_abre_falla_rapido_y_se_recupera() -> None:
    reloj = _Reloj()
    cc = CortaCircuitos(fallas_max=3, tiempo_reapertura=30, reloj=reloj, nombre="ia")
    for _ in range(3):
        with pytest.raises(ConnectionError):
            cc.llamar(_falla)
    assert cc.estado == CortaCircuitos.ABIERTO
    llamadas = {"n": 0}

    def contar() -> str:
        llamadas["n"] += 1
        return "ok"

    with pytest.raises(CircuitoAbierto):
        cc.llamar(contar)
    assert llamadas["n"] == 0
    reloj.t = 31
    assert cc.estado == CortaCircuitos.SEMIABIERTO
    assert cc.llamar(contar) == "ok" and cc.estado == CortaCircuitos.CERRADO


def test_corta_circuitos_semiabierto_que_falla_reabre() -> None:
    reloj = _Reloj()
    cc = CortaCircuitos(fallas_max=1, tiempo_reapertura=10, reloj=reloj)
    with pytest.raises(ConnectionError):
        cc.llamar(_falla)
    reloj.t = 11
    with pytest.raises(ConnectionError):
        cc.llamar(_falla)
    assert cc.estado == CortaCircuitos.ABIERTO


def test_corta_circuitos_exito_reinicia_conteo() -> None:
    cc = CortaCircuitos(fallas_max=2, tiempo_reapertura=10)
    with pytest.raises(ConnectionError):
        cc.llamar(_falla)
    cc.llamar(lambda: None)
    with pytest.raises(ConnectionError):
        cc.llamar(_falla)
    assert cc.estado == CortaCircuitos.CERRADO


def test_reintentar_no_insiste_con_circuito_abierto() -> None:
    cc = CortaCircuitos(fallas_max=1, tiempo_reapertura=60)
    with pytest.raises(ConnectionError):
        cc.llamar(_falla)
    esperas: list[float] = []
    with pytest.raises(CircuitoAbierto):
        reintentar(lambda: cc.llamar(_falla), 5, 1.0, (Exception,), dormir=esperas.append)
    assert esperas == []
