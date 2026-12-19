from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import psutil
import pytest
from pydantic import SecretStr

from radicacion.config import Config
from radicacion.p1_recepcion.formatos import aislamiento
from radicacion.p1_recepcion.formatos.aislamiento import Aislador, LimiteExcedido

pytestmark = pytest.mark.seguridad

SECRETO = "-".join(("credencial", "sintetica", "solo", "para", "pruebas", "0001"))
VARIABLES = ("RAD_GRAPH_CLIENT_SECRET", "RAD_SGDEA_CONTRASENA", "RAD_SGDEA_CLIENT_SECRET", "RAD_LLAVE_AUDITORIA",
             "RAD_LLAVE_SEUDONIMO", "RAD_SERVICIO_LLAVE_FIRMA", "RAD_SERVICIO_CLAVES", "DATOS_GOV_CO_APP_TOKEN",
             "GOOGLE_APPLICATION_CREDENTIALS", "AZURE_CLIENT_SECRET", "VARIABLE_NUEVA_SIN_CLASIFICAR")


def entorno() -> tuple[dict[str, str], bytes]:
    bloque = Path("/proc/self/environ").read_bytes() if sys.platform == "linux" else b""
    return dict(os.environ), bloque


def credenciales_de(cfg: Config) -> list[str]:
    return sorted(nombre for nombre, valor in cfg
                  if isinstance(valor, SecretStr) or (nombre == "servicio_claves" and valor))


def ajustes_de(cfg: Config) -> tuple[int, str, float]:
    return cfg.tamano_maximo_anexo_mb, cfg.firma_revocacion, cfg.tiempo_maximo_documento_s


def limites() -> dict[str, int]:
    import resource

    return {"volcado": resource.getrlimit(resource.RLIMIT_CORE)[0],
            "archivo": resource.getrlimit(resource.RLIMIT_FSIZE)[0]}


def lanzar_proceso_y_colgarse(ruta: str) -> None:
    hijo = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    Path(ruta).write_text(str(hijo.pid), encoding="ascii")
    time.sleep(120)


@pytest.fixture(scope="module")
def aislador():
    parche = pytest.MonkeyPatch()
    for variable in VARIABLES:
        parche.setenv(variable, f'{{"sistema": "{SECRETO}"}}' if variable == "RAD_SERVICIO_CLAVES" else SECRETO)
    grupo = Aislador(procesos=1)
    try:
        yield grupo
    finally:
        grupo.cerrar()
        parche.undo()


def test_el_proceso_de_lectura_no_recibe_las_credenciales_del_entorno(aislador):
    variables, bloque = aislador.ejecutar(entorno, tiempo_maximo=60)
    assert not set(VARIABLES) & set(variables)
    assert not any(SECRETO in valor for valor in variables.values())
    assert SECRETO.encode() not in bloque
    assert os.environ["RAD_GRAPH_CLIENT_SECRET"] == SECRETO


def test_el_proceso_de_lectura_conserva_las_variables_de_operacion(aislador, monkeypatch):
    for variable in ("PATH", "TMPDIR", "LC_ALL", "OMP_THREAD_LIMIT", "TESSDATA_PREFIX", "PYTHONHASHSEED"):
        monkeypatch.setenv(variable, os.environ.get(variable, "0" if variable == "PYTHONHASHSEED" else "/tmp"))
    grupo = Aislador(procesos=1)
    try:
        variables, _ = grupo.ejecutar(entorno, tiempo_maximo=60)
    finally:
        grupo.cerrar()
    assert {"PATH", "TMPDIR", "LC_ALL", "OMP_THREAD_LIMIT", "TESSDATA_PREFIX", "PYTHONHASHSEED"} <= set(variables)


def test_la_configuracion_llega_al_proceso_de_lectura_sin_credenciales(aislador):
    cfg = Config(graph_client_secret=SECRETO, sgdea_client_secret=SECRETO, sgdea_contrasena=SECRETO,
                 llave_auditoria=SECRETO, llave_seudonimo=SECRETO, servicio_llave_firma=SECRETO,
                 servicio_claves={"sistema": "0" * 64}, tamano_maximo_anexo_mb=77, firma_revocacion="local",
                 tiempo_maximo_documento_s=33.0)
    assert credenciales_de(cfg)
    assert aislador.ejecutar(credenciales_de, cfg, tiempo_maximo=60) == []
    assert aislador.ejecutar(ajustes_de, cfg, tiempo_maximo=60) == (77, "local", 33.0)
    assert cfg.graph_client_secret.get_secret_value() == SECRETO


def test_ninguna_credencial_de_la_configuracion_queda_sin_cubrir():
    secretas = {nombre: [SECRETO] if "tuple" in str(campo.annotation) else SECRETO
                for nombre, campo in Config.model_fields.items()
                if "SecretStr" in str(campo.annotation) and not campo.validation_alias}
    assert len(secretas) >= 6
    limpia = aislamiento.sin_secretos(Config(**secretas))
    assert credenciales_de(limpia) == []


@pytest.mark.skipif(os.name != "posix", reason="los límites de recursos del proceso son de Linux")
def test_el_proceso_de_lectura_no_vuelca_memoria_y_acota_los_archivos(aislador):
    assert aislador.ejecutar(limites, tiempo_maximo=60) == {"volcado": 0, "archivo": aislamiento.MAX_BYTES_ARCHIVO}


@pytest.mark.skipif(os.name != "posix", reason="los grupos de procesos son de Linux")
def test_al_vencer_el_tiempo_terminan_tambien_los_procesos_que_lanzo_la_lectura(aislador, tmp_path):
    ruta = tmp_path / "pid"
    with pytest.raises(LimiteExcedido, match="limite_tiempo"):
        aislador.ejecutar(lanzar_proceso_y_colgarse, str(ruta), tiempo_maximo=3)
    pid = int(ruta.read_text(encoding="ascii"))
    try:
        limite = time.monotonic() + 5
        while _vivo(pid) and time.monotonic() < limite:
            time.sleep(0.05)
        assert not _vivo(pid)
    finally:
        if _vivo(pid):
            os.kill(pid, 9)


def _vivo(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False
