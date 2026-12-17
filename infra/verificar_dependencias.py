"""Verifica que los archivos bloqueados (requirements/*.txt) cubran lo que declara pyproject.toml."""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

RAIZ = Path(__file__).resolve().parent.parent
_PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;\\]+)")


def bloqueadas(archivo: Path) -> dict[str, str]:
    versiones: dict[str, str] = {}
    for linea in archivo.read_text(encoding="utf-8").splitlines():
        coincidencia = _PIN.match(linea)
        if coincidencia:
            versiones[canonicalize_name(coincidencia[1])] = coincidencia[2]
    return versiones


def declaradas(extras: tuple[str, ...]) -> list[Requirement]:
    proyecto = tomllib.loads((RAIZ / "pyproject.toml").read_text(encoding="utf-8"))
    textos = list(proyecto["project"]["dependencies"])
    for extra in extras:
        textos += proyecto["project"]["optional-dependencies"][extra]
    textos += proyecto["build-system"]["requires"]
    return [Requirement(t) for t in textos]


def diferencias(archivo: Path, extras: tuple[str, ...]) -> list[str]:
    versiones = bloqueadas(archivo)
    problemas = []
    for requisito in declaradas(extras):
        version = versiones.get(canonicalize_name(requisito.name))
        if version is None:
            problemas.append(f"{archivo.name}: falta {requisito.name}")
        elif not requisito.specifier.contains(version, prereleases=True):
            problemas.append(f"{archivo.name}: {requisito.name}=={version} no cumple '{requisito.specifier}'")
    return problemas


def main() -> int:
    problemas = (diferencias(RAIZ / "requirements" / "imagen.txt", ("gcp", "ia"))
                 + diferencias(RAIZ / "requirements" / "ci.txt", ("gcp", "ia", "dev")))
    for problema in problemas:
        print(problema)
    if problemas:
        print("Regenere los archivos bloqueados (el comando está al inicio de cada uno).")
        return 1
    print("Archivos bloqueados al día con pyproject.toml")
    return 0


if __name__ == "__main__":
    sys.exit(main())
