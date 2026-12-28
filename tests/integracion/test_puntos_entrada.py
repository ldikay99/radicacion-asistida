from __future__ import annotations

import subprocess
import sys

import pytest

from radicacion.adaptadores.fuente_carpeta import FuenteCarpeta
from radicacion.app import ejecutar as selector
from radicacion.app import job_p1, job_p2
from radicacion.app.contenedor import ConfiguracionIncompleta, construir_p1, construir_p2
from radicacion.config import RAIZ, Config, cargar, variables_desconocidas


@pytest.fixture()
def cfg(tmp_path):
    return Config(dir_datos=tmp_path / "datos", proveedor_ocr="simulado")


@pytest.fixture()
def muestras(tmp_path):
    destino = tmp_path / "muestras"
    subprocess.run([sys.executable, str(RAIZ / "muestras" / "generar_muestras.py"), str(destino)], check=True,
                   capture_output=True)
    ruta = destino if any(destino.glob("*.json")) else RAIZ / "muestras"
    yield ruta
    (ruta / ".procesadas").unlink(missing_ok=True)
    (ruta / ".desenlaces.jsonl").unlink(missing_ok=True)


def test_job_p1_recibe_lee_y_deja_la_cola_lista(cfg, muestras):
    c = construir_p1(cfg)
    fuente = FuenteCarpeta(muestras)
    resumen = job_p1.ejecutar(c, fuente, limite=10)
    assert (resumen["recibidas"], resumen["nuevas"], resumen["leidas"], resumen["errores"]) == (6, 6, 6, 0)
    assert list(fuente.pendientes(10)) == []
    assert {d["ingreso"] for d in fuente.desenlaces().values()} == {"nueva"}
    cola = c.kb.solicitudes_por_analizar(10)
    assert len(cola) == 6 and {p.lectura_version for p in cola} == {1}
    assert all(c.kb.obtener_caso(p.solicitud_id) is None for p in cola)


def test_job_p2_atiende_la_cola_y_envia_al_formulario_sin_esperar(cfg, muestras):
    job_p1.ejecutar(construir_p1(cfg), FuenteCarpeta(muestras), limite=10)
    c = construir_p2(cfg)
    resumen = job_p2.ejecutar(c)
    assert resumen["analisis"]["atendidas"] == 6 and resumen["analisis"]["al_formulario"] == 6
    assert resumen["analisis"]["errores"] == 0
    assert c.kb.solicitudes_por_analizar(10) == []
    segunda = job_p2.ejecutar(construir_p2(cfg))
    assert segunda["analisis"]["atendidas"] == 0


def test_p1_local_lee_la_carpeta_de_entrada_configurada(tmp_path, monkeypatch):
    monkeypatch.setenv("RAD_DIR_ENTRADA", str(tmp_path / "entrada"))
    c = construir_p1(Config(dir_datos=tmp_path / "datos", proveedor_ocr="simulado"))
    assert c.fuente.dir == (tmp_path / "entrada").resolve()


@pytest.mark.parametrize("valor", [None, "", "p3", "servidor"])
def test_selector_de_job_rechaza_valores_invalidos(valor, capsys):
    entorno = {} if valor is None else {"RAD_JOB": valor}
    assert selector.main(entorno) != 0
    assert "RAD_JOB" in capsys.readouterr().err


@pytest.mark.parametrize("valor, modulo", [("p1", job_p1), ("p2", job_p2), (" P2 ", job_p2)])
def test_selector_de_job_ejecuta_el_job_indicado(valor, modulo, monkeypatch):
    llamados = []
    for m in (job_p1, job_p2):
        monkeypatch.setattr(m, "main", lambda m=m: llamados.append(m) or 0)
    assert selector.main({"RAD_JOB": valor, "RAD_AMBIENTE": "dev"}) == 0
    assert llamados == [modulo]


@pytest.mark.parametrize("ambiente", [None, "", "  "])
def test_selector_de_job_exige_el_ambiente(ambiente, monkeypatch, capsys):
    monkeypatch.setattr(job_p1, "main", lambda: 0)
    entorno = {"RAD_JOB": "p1"} if ambiente is None else {"RAD_JOB": "p1", "RAD_AMBIENTE": ambiente}
    assert selector.main(entorno) == 2
    assert "RAD_AMBIENTE" in capsys.readouterr().err


@pytest.mark.parametrize("ambiente", ["prod", "Local", "gcp"])
def test_ambiente_desconocido_no_carga(ambiente):
    with pytest.raises(ValueError, match="RAD_AMBIENTE"):
        Config(ambiente=ambiente)


def test_variable_rad_desconocida_detiene_fuera_de_local(monkeypatch):
    assert variables_desconocidas({"RAD_JOB": "p1", "RAD_BUZON": "b", "RAD_PROYECTO_GCP": "x", "RAD_FUENTES_BANCO": "f",
                                   "RAD_SERVICIO_CLAVES": "{}", "RAD_SERVICIO_PERMISOS": "{}", "RAD_SERVICIO_PERSONAS": "{}",
                                   "PORT": "8080"}) == []
    assert variables_desconocidas({"RAD_TOKEN_DATOS_ABIERTOS": "t", "DATOS_GOV_CO_APP_TOKEN": "t"}) == \
        ["RAD_TOKEN_DATOS_ABIERTOS"]
    monkeypatch.setenv("RAD_AMBIENTE", "dev")
    monkeypatch.setenv("RAD_VOTOS_IA", "3")
    with pytest.raises(ValueError, match="RAD_VOTOS_IA"):
        cargar()
    monkeypatch.setenv("RAD_AMBIENTE", "local")
    assert cargar().ambiente == "local"


def test_cada_job_exige_solo_su_configuracion(tmp_path):
    with pytest.raises(ConfiguracionIncompleta) as p1:
        construir_p1(Config(ambiente="dev", dir_datos=tmp_path))
    with pytest.raises(ConfiguracionIncompleta) as p2:
        construir_p2(Config(ambiente="dev", dir_datos=tmp_path))
    assert "RAD_PROYECTO_GCP" in str(p1.value) and "RAD_BUZON" in str(p1.value)
    assert "RAD_SGDEA" not in str(p1.value) and "RAD_LLAVE_SEUDONIMO" not in str(p1.value)
    assert "RAD_SGDEA_URL" in str(p2.value) and "RAD_BUZON" not in str(p2.value)
    assert "RAD_LLAVE_SEUDONIMO" in str(p2.value)
    with pytest.raises(ConfiguracionIncompleta, match="RAD_LLAVE_AUDITORIA"):
        construir_p1(Config(ambiente="dev", dir_datos=tmp_path, llave_auditoria=""))


@pytest.mark.parametrize("opcion", [{"proveedor_ia": "simulado"}, {"proveedor_ocr": "simulado"}])
def test_simulados_rechazados_fuera_de_local(opcion):
    from radicacion.app import contenedor
    from radicacion.config import Config

    cfg = Config(ambiente="dev", **opcion)
    with pytest.raises(contenedor.ConfiguracionIncompleta, match="solo se permite en local"):
        if "proveedor_ia" in opcion:
            contenedor._ia(cfg)
        else:
            contenedor._ensamblar_p1(cfg, None, None, None, None)
