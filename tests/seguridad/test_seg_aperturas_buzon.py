from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from originales_apoyo import OriginalesPrueba

from radicacion.app import contenedor
from radicacion.dominio.modelos import Anexo, Canal, Solicitud
from radicacion.servicio.api import MUCHAS_APERTURAS, Servicio, crear_api
from radicacion.servicio.flujo import Flujo
from radicacion.transversal.memoria import MemoriaEfimera
from tests.unit.test_servicio_api import _Falso
from tests.unit.test_servicio_casos import _claves
from tests.unit.test_servicio_flujo import _cfg

pytestmark = pytest.mark.seguridad

PERSONA = {"X-Persona": "radicador.uno@entidad.example"}
LECTOR = {"Authorization": "Bearer clave-lector", **PERSONA}
OTRO = {"Authorization": "Bearer clave-otro", **PERSONA}
DICTAMEN, SOPORTE = b"%PDF-1.4 dictamen del caso", b"%PDF-1.4 soporte del caso"


@pytest.fixture()
def con_buzon(tmp_path, monkeypatch):
    originales = OriginalesPrueba(tmp_path / "temporal")
    monkeypatch.setattr(contenedor, "originales_locales", lambda cfg: originales)
    monkeypatch.setattr(Flujo, "iniciar", lambda self: None)
    cfg = _cfg(tmp_path, servicio_claves=_claves("lector", "otro"),
               servicio_permisos={"lector": ("casos.leer",), "otro": ("casos.leer",)},
               servicio_aperturas_por_minuto=3, servicio_aperturas_en_total=5)
    cfg.dir_datos.mkdir(parents=True)
    (cfg.dir_datos / "parametros.json").write_text(json.dumps({"umbral_confianza": 0.99}), encoding="utf-8")
    servicio = Servicio(cfg, procesador=_Falso())
    with TestClient(crear_api(cfg, servicio)) as cliente:
        yield cliente, servicio, originales


def _caso(servicio, originales: OriginalesPrueba, n: int) -> tuple[str, Anexo, bytes]:
    contenido = f"%PDF-1.4 dictamen {n}".encode()
    anexo = Anexo(nombre="dictamen.pdf", tipo_mime_real="application/pdf",
                  **originales.guardar(f"caso{n}", "dictamen.pdf", contenido))
    solicitud = Solicitud(canal=Canal.CORREO, asunto=f"Soportes {n}", cuerpo="Adjunto soportes.", anexos=[anexo])
    servicio.flujo.p2.kb.guardar_solicitud(solicitud)
    return solicitud.id, anexo, contenido


def _ruta(sid: str, anexo: Anexo) -> str:
    return f"/v1/casos/{sid}/documentos/{anexo.id}/original"


def test_cien_aperturas_del_mismo_documento_bajan_el_mensaje_una_vez(con_buzon):
    cliente, servicio, originales = con_buzon
    sid, anexo, contenido = _caso(servicio, originales, 1)
    for _ in range(100):
        respuesta = cliente.get(_ruta(sid, anexo), headers=LECTOR)
        assert respuesta.status_code == 200 and respuesta.content == contenido
    assert originales.canal.pedidos == ["prueba:caso1"]


def test_peticiones_simultaneas_del_mismo_mensaje_lo_bajan_una_vez(tmp_path):
    originales = OriginalesPrueba(tmp_path)
    anexos = [Anexo(nombre=n, **originales.guardar("sol_1", n, c))
              for n, c in (("dictamen.pdf", DICTAMEN), ("soporte.pdf", SOPORTE))]
    releer = originales.canal.releer_mensaje

    def lento(id_externo: str):
        time.sleep(0.3)
        return releer(id_externo)
    originales.canal.releer_mensaje = lento
    with ThreadPoolExecutor(16) as hilos:
        recibidos = list(hilos.map(lambda i: originales.obtener("sol_1", anexos[i % 2]), range(32)))
    assert recibidos == [DICTAMEN, SOPORTE] * 16 and originales.canal.pedidos == ["prueba:sol_1"]


def test_el_cupo_de_aperturas_responde_429_y_la_recepcion_sigue_bajando(con_buzon):
    cliente, servicio, originales = con_buzon
    casos = [_caso(servicio, originales, n) for n in range(8)]
    rutas = [_ruta(sid, anexo) for sid, anexo, _ in casos]
    assert [cliente.get(r, headers=LECTOR).status_code for r in rutas[:4]] == [200, 200, 200, 429]
    agotado = cliente.get(rutas[4], headers=LECTOR)
    assert agotado.status_code == 429 and agotado.json()["detail"] == MUCHAS_APERTURAS
    assert agotado.headers["retry-after"] == "60"
    assert cliente.get(rutas[0], headers=LECTOR).status_code == 200
    assert [cliente.get(r, headers=OTRO).status_code for r in rutas[4:7]] == [200, 200, 429]
    assert len(originales.canal.pedidos) == 5
    sid, anexo, contenido = casos[7]
    with ThreadPoolExecutor(1) as flujo:
        assert flujo.submit(servicio.flujo.p2.originales.obtener, sid, anexo).result() == contenido
    assert len(originales.canal.pedidos) == 6


def test_la_memoria_respeta_su_tope_y_su_vencimiento(tmp_path):
    ahora = [0.0]
    memoria = MemoriaEfimera(100, 60.0, reloj=lambda: ahora[0])
    hechos: list[str] = []

    def hacer(llave: str, tamano: int):
        return lambda: hechos.append(llave) or b"x" * tamano
    for llave in ("a", "b", "a", "c", "b"):
        memoria.tomar(llave, hacer(llave, 40))
    assert hechos == ["a", "b", "c"] and memoria.ocupado == 80 and len(memoria) == 2
    memoria.tomar("d", hacer("d", 30))
    assert memoria.ocupado <= 100 and len(memoria) == 2
    memoria.tomar("grande", hacer("grande", 101))
    memoria.tomar("grande", hacer("grande", 101))
    assert hechos.count("grande") == 2 and memoria.ocupado <= 100
    ahora[0] = 61.0
    assert len(memoria) == 0 and memoria.ocupado == 0

    originales = OriginalesPrueba(tmp_path)
    originales.memoria = MemoriaEfimera(1024, 60.0, reloj=lambda: ahora[0])
    anexo = Anexo(nombre="dictamen.pdf", **originales.guardar("sol_1", "dictamen.pdf", DICTAMEN))
    for _ in range(3):
        assert originales.obtener("sol_1", anexo) == DICTAMEN
    ahora[0] += 61.0
    assert originales.obtener("sol_1", anexo) == DICTAMEN
    assert originales.canal.pedidos == ["prueba:sol_1"] * 2
