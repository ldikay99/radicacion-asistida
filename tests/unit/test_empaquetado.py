"""Empaquetado: la imagen se construye con `pip install .`, así que todo archivo de datos debe estar declarado."""

import fnmatch
import importlib.util
import tomllib
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]


def test_todos_los_archivos_de_datos_del_paquete_estan_declarados() -> None:
    proyecto = tomllib.loads((RAIZ / "pyproject.toml").read_text(encoding="utf-8"))
    patrones = proyecto["tool"]["setuptools"]["package-data"]["*"]
    datos = [p for p in (RAIZ / "radicacion").rglob("*")
             if p.is_file() and p.suffix not in {".py", ".pyc"} and "__pycache__" not in p.parts]
    assert datos, "se esperaban catálogos en el paquete"
    sin_declarar = [str(p.relative_to(RAIZ)) for p in datos if not any(fnmatch.fnmatch(p.name, x) for x in patrones)]
    assert not sin_declarar, f"archivos que no entrarían en la imagen: {sin_declarar}"


def test_archivos_bloqueados_cubren_pyproject() -> None:
    especificacion = importlib.util.spec_from_file_location("verificar", RAIZ / "infra" / "verificar_dependencias.py")
    modulo = importlib.util.module_from_spec(especificacion)
    especificacion.loader.exec_module(modulo)
    assert modulo.main() == 0
