from __future__ import annotations

import io
import json
import logging
import re
import subprocess
import sys
import threading
from dataclasses import fields, is_dataclass

import pytest
from pydantic import BaseModel, SecretStr, ValidationError

from radicacion.adaptadores.fuente_graph import ConfigGraph
from radicacion.adaptadores.registros.base import ConfigRegistro
from radicacion.adaptadores.sgdea_cliente import ConfigSGDEA
from radicacion.config import RAIZ, Config
from radicacion.seguridad.pii import enmascarar, enmascarar_dict
from radicacion.transversal.registro_logs import configurar_logging

pytestmark = pytest.mark.seguridad

# Las muestras se arman por partes: enteras en el archivo, el buscador de secretos del pipeline las reportaría.
SECRETO = "-".join(("s3cr3t0", "de", "prueba", "0123456789"))
GUIONES = "-" * 5
NOMBRE_SECRETO = re.compile(r"secret|contrasena|password|llave|(?<!margen_)token(?!_url)|clave|credencial",
                            re.IGNORECASE)


@pytest.fixture()
def registros():
    flujo = io.StringIO()
    previos = (sys.excepthook, threading.excepthook)
    handler = configurar_logging("DEBUG", flujo)
    yield lambda: flujo.getvalue()
    logging.getLogger().removeHandler(handler)
    logging.captureWarnings(False)
    sys.excepthook, threading.excepthook = previos


def test_la_configuracion_del_buzon_no_muestra_el_secreto(registros) -> None:
    cfg = ConfigGraph(tenant_id="t", client_id="c", client_secret=SECRETO, buzon="buzon@entidad.example")
    assert SECRETO not in repr(cfg) and SECRETO not in str(cfg)
    try:
        raise RuntimeError(f"no se pudo conectar con {cfg}")
    except RuntimeError:
        logging.getLogger("radicacion.prueba").exception("fallo %s", cfg, extra={"configuracion": cfg})
    assert SECRETO not in registros() and "buzon@entidad" not in registros()


@pytest.mark.parametrize("cfg", [
    ConfigGraph(tenant_id="t", client_id="c", client_secret=SECRETO, buzon="b@entidad.example"),
    ConfigSGDEA(url="https://sgdea.ejemplo.test/api", token_url="https://auth.ejemplo.test/token", client_id="c",
                client_secret=SECRETO, usuario="u", contrasena=SECRETO),
    ConfigRegistro(token_aplicacion=SECRETO),
])
def test_ninguna_configuracion_de_adaptador_muestra_secretos(cfg) -> None:
    assert is_dataclass(cfg) and SECRETO not in repr(cfg)
    visibles = [c.name for c in fields(cfg) if c.repr and NOMBRE_SECRETO.search(c.name)]
    assert not visibles, visibles


def test_los_secretos_de_la_configuracion_no_salen_al_mostrarla_ni_al_serializarla(registros) -> None:
    secretos = {n: c for n, c in Config.model_fields.items() if NOMBRE_SECRETO.search(n)}
    expuestos = [n for n, c in secretos.items() if SecretStr not in getattr(c.annotation, "__args__", (c.annotation,))
                 and c.repr]
    assert not expuestos, expuestos
    valores = {n: [SECRETO] if getattr(c.annotation, "__origin__", None) is tuple else SECRETO
               for n, c in secretos.items() if SecretStr in getattr(c.annotation, "__args__", ())}
    assert {"graph_client_secret", "sgdea_client_secret", "sgdea_contrasena", "llave_auditoria", "llave_seudonimo",
            "llaves_auditoria_anteriores", "servicio_llave_firma", "token_datos_abiertos"} <= set(valores)
    valores["DATOS_GOV_CO_APP_TOKEN"] = valores.pop("token_datos_abiertos")
    cfg = Config(_env_file=None, servicio_claves={"gestor": "a" * 64}, **valores)
    assert cfg.graph_client_secret.get_secret_value() == SECRETO
    assert SECRETO not in repr(cfg) and "a" * 64 not in repr(cfg)
    assert SECRETO not in cfg.model_dump_json() and SECRETO not in json.dumps(cfg.model_dump(), default=str)
    logging.getLogger("radicacion.prueba").error("configuracion %s", cfg, extra={"cfg": cfg})
    assert SECRETO not in registros() and "a" * 64 not in registros()


@pytest.mark.parametrize(("texto", "prohibido"), [
    ("Authorization: Bearer abcDEF123456ghiJKL789.mnop-qrs_tuv", "abcDEF123456"),
    ("Authorization: Basic dXN1YXJpbzpjbGF2ZQ==", "dXN1YXJpbzpjbGF2ZQ"),
    ("token ey" + "JhbGciOiJIUzI1NiJ9.ey" + "JzdWIiOiJ4In0.c2lnbmF0dXJl", "JhbGciOiJIUzI1"),
    ("https://usuario:clave-secreta@auth.ejemplo.test/t", "clave-secreta"),
    ("GET https://x.example/a?access_token=abc123secreto&x=1", "abc123secreto"),
    ("https://www.datos.example/resource/x.json?$$app_token=AbCdEf123456&nit=900123456", "AbCdEf123456"),
    ("https://cuenta.blob.example/c/o?sv=2024&sig=AbCdEf123456%3D", "AbCdEf123456"),
    (f"ConfigGraph(tenant_id='t', client_id='c', client_secret='{SECRETO}', buzon='b')", SECRETO),
    (f"client_secret={SECRETO} grant_type=client_credentials", SECRETO),
    ("password: MiClave#2026", "MiClave#2026"),
    ('{"client_secret": "' + SECRETO + '", "contraseña": "MiClave#2026"}', SECRETO),
    ("RAD_LLAVE_AUDITORIA=" + "9f86d081" * 8, "9f86d081"),
    (f"{GUIONES}BEGIN PRIVATE KEY{GUIONES}\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASC\n{GUIONES}END PRIVATE KEY{GUIONES}",
     "MIIEvQIBADANBg"),
    ("secreto abc8Q" + "~abcdefghijklmnopqrstuvwxyz0123456789", "abcdefghijklmnop"),
    ("key=AI" + "zaSyA1234567890abcdefghijklmnopqrstuvw", "zaSyA12345"),
    ("Cookie: session=abcdef0123456789abcdef; Set-Cookie: sid=zyxw9876543210", "abcdef0123456789"),
])
def test_un_secreto_en_un_mensaje_o_una_traza_no_llega_al_registro(registros, texto: str, prohibido: str) -> None:
    assert prohibido not in enmascarar(texto)
    try:
        raise RuntimeError(texto)
    except RuntimeError:
        logging.getLogger("radicacion.prueba").exception("fallo: %s", texto, extra={"detalle": {"nota": texto}})
    assert prohibido not in registros()


@pytest.mark.parametrize("texto", [
    "sgdea.error_configuracion operacion=token estado=401",
    "sgdea.error_configuracion motivo=verificar:token:401",
    "gemini consumo modelo=gemini-2.5-flash entrada=1200 salida=300 tokens=1500 tokens_entrada=1200",
    "metodo=claves_naturales token_url=https://auth.ejemplo.test/token",
    "sha256=9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
])
def test_los_codigos_operativos_no_se_toman_por_secretos(texto: str) -> None:
    assert enmascarar(texto, estricto=True) == texto


def test_claves_de_secreto_en_estructuras() -> None:
    datos = enmascarar_dict({"authorization": "Bearer x", "cookie": "sid=1", "client_secret": ["a", "b"],
                             "password": {"valor": SECRETO}, "tokens": 1500, "tokens_entrada": 1200, "token": None})
    assert datos == {"authorization": "[secreto]", "cookie": "[secreto]", "client_secret": "[secreto]",
                     "password": "[secreto]", "tokens": 1500, "tokens_entrada": 1200, "token": None}


def test_un_error_de_validacion_no_repite_el_valor_recibido(registros) -> None:
    class Persona(BaseModel):
        nombre: str
        llave: SecretStr

    try:
        Persona.model_validate({"nombre": {"completo": "Ana Gomez Ruiz"}, "llave": [SECRETO]})
    except ValidationError:
        logging.getLogger("radicacion.prueba").exception("configuración inválida")
    salida = registros()
    assert "input_value=[oculto]" in salida and "Ana Gomez" not in salida and SECRETO not in salida


def _versionados() -> list[str]:
    try:
        salida = subprocess.run(["git", "-C", str(RAIZ), "ls-files", "-z"], capture_output=True, check=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        pytest.skip("sin repositorio de Git")
    return [a for a in salida.stdout.decode().split("\0") if a]


def test_no_hay_archivos_de_credenciales_versionados() -> None:
    prohibido = re.compile(r"(^|/)\.env(\..+)?$|\.(pem|key|pfx|p12|jks|keystore|tfstate|tfvars)$|"
                           r"(^|/)(id_rsa|id_ed25519|credentials?|service[-_]?account)[^/]*$", re.IGNORECASE)
    permitidos = {".env.ejemplo", "infra/terraform/ejemplo.tfvars"}
    assert [a for a in _versionados() if prohibido.search(a) and a not in permitidos] == []


FORMAS_DE_SECRETO = re.compile(
    rb"-----BEGIN [A-Z ]*PRIVATE KEY-----|\"type\"\s*:\s*\"service_account\"|\"private_key_id\"|"
    rb"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{6,}|\bAIza[0-9A-Za-z_-]{35}\b|"
    rb"\bya29\.[0-9A-Za-z_-]{20,}|"
    rb"\bGOCSPX-[0-9A-Za-z_-]{20,}|[A-Za-z0-9_~.-]{3}[0-9]Q~[A-Za-z0-9_~.-]{31,}|\b(?:AKIA|ASIA)[0-9A-Z]{16}\b|"
    rb"\bgh[pousr]_[A-Za-z0-9]{36}\b|\bxox[baprs]-[A-Za-z0-9-]{10,}|(?<![A-Za-z0-9])[a-z2-7]{52}(?![A-Za-z0-9])|"
    rb"AccountKey=[A-Za-z0-9+/=]{20,}")


def test_los_archivos_versionados_no_llevan_secretos_reconocibles() -> None:
    propios = {"tests/seguridad/test_seg_secretos.py", "tests/seguridad/test_seg_registros_pii.py"}
    hallados = []
    for archivo in _versionados():
        ruta = RAIZ / archivo
        if archivo in propios or archivo.startswith("requirements/") or not ruta.is_file():
            continue
        if FORMAS_DE_SECRETO.search(ruta.read_bytes()):
            hallados.append(archivo)
    assert hallados == []


def _patrones(nombre: str) -> set[str]:
    return {linea.strip() for linea in (RAIZ / nombre).read_text(encoding="utf-8").splitlines()
            if linea.strip() and not linea.startswith("#")}


def test_los_archivos_de_credenciales_no_entran_al_repositorio_ni_a_la_imagen() -> None:
    assert {".env", ".env.*", "!.env.ejemplo", "*.pem", "*.key", "*.pfx", "*.p12", "*.tfstate", "*.tfstate.*"} \
        <= _patrones(".gitignore")
    assert {".git", ".env*", "**/.env*", "**/*.pem", "**/*.key", "**/*.pfx", "**/*.p12", "tests", "muestras", "demo",
            "infra", "docs", ".datos"} <= _patrones(".dockerignore")


def test_la_imagen_fija_su_base_no_corre_como_administrador_y_no_lleva_secretos() -> None:
    lineas = (RAIZ / "Dockerfile").read_text(encoding="utf-8").splitlines()
    bases = [linea for linea in lineas if linea.startswith("FROM ")]
    assert bases and all(re.search(r"@sha256:[0-9a-f]{64}", linea) for linea in bases)
    usuarios = [linea.split()[1] for linea in lineas if linea.startswith("USER ")]
    assert usuarios and usuarios[-1] not in ("root", "0")
    assert not [linea for linea in lineas if linea.startswith("ARG ")]
    variables = re.findall(r"\b([A-Z][A-Z0-9_]*)=", "\n".join(lineas))
    assert not [v for v in variables if NOMBRE_SECRETO.search(v)]
    assert not [linea for linea in lineas if re.match(r"(COPY|ADD)\s+(--\S+\s+)*\.\s", linea)]
    assert not [linea for linea in lineas if "curl " in linea and "| sh" in linea or "pip install" in linea
                and "--require-hashes" not in linea and "--no-deps" not in linea]


def test_la_integracion_continua_revisa_secretos_dependencias_y_codigo() -> None:
    pipeline = (RAIZ / "azure-pipelines.yml").read_text(encoding="utf-8")
    for paso in ("gitleaks", "fetchDepth: 0", "pip-audit --strict --require-hashes", "bandit -r radicacion -ll",
                 "infra/verificar_dependencias.py", "--require-hashes --only-binary=:all: -r requirements/ci.txt"):
        assert paso in pipeline, paso
    assert not re.search(r"(?i)(password|secret|token|pat)\s*:\s*['\"]?[A-Za-z0-9+/=_-]{16,}", pipeline)


def _verificador():
    from importlib.util import module_from_spec, spec_from_file_location

    especificacion = spec_from_file_location("verificar_dependencias", RAIZ / "infra" / "verificar_dependencias.py")
    modulo = module_from_spec(especificacion)
    especificacion.loader.exec_module(modulo)
    return modulo


@pytest.mark.parametrize(("licencia", "prohibida"), [
    ("MIT", False), ("Apache-2.0 OR BSD-3-Clause", False), ("MPL-2.0", False), ("LGPL-2.1-or-later", False),
    ("GNU Lesser General Public License v2 or later (LGPLv2+)", False), ("MIT OR GPL-2.0-only", False),
    ("BSD License; Public Domain", False), ("GPL-3.0-only", True), ("GNU General Public License v3 (GPLv3)", True),
    ("AGPL-3.0-or-later", True), ("GNU Affero General Public License v3", True), ("LGPL-3.0 AND GPL-2.0", True),
    ("SSPL-1.0", True), ("CC-BY-NC-4.0", True), ("Other/Proprietary License", True), ("", True),
])
def test_licencias_que_el_proyecto_no_admite(licencia: str, prohibida: bool) -> None:
    assert _verificador().licencia_prohibida(licencia) is prohibida


def test_ninguna_dependencia_bloqueada_tiene_una_licencia_no_admitida() -> None:
    verificador = _verificador()
    assert len(verificador.bloqueadas(RAIZ / "requirements" / "imagen.txt")) > 50
    assert verificador.licencias_no_permitidas() == []
