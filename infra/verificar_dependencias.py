
from __future__ import annotations

import re
import sys
import tomllib
from importlib import metadata
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

RAIZ = Path(__file__).resolve().parent.parent
_PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;\\]+)")
_LGPL = re.compile(r"(?i)\bLGPL[\w.+-]*|(?:GNU\s+)?(?:Lesser|Library)\s+General\s+Public\s+License")
_PROHIBIDA = re.compile(r"(?i)GPL|General\s+Public\s+License|Affero|SSPL|Server\s+Side\s+Public|BUSL|Business\s+Source|"
                        r"Commons\s+Clause|CC-BY-NC|Non-?Commercial|Proprietary|Elastic\s+License")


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


def licencia_prohibida(licencia: str) -> bool:
    opciones = [o for o in re.split(r"(?i)\s+OR\s+|;", licencia) if o.strip()]
    return not opciones or all(_PROHIBIDA.search(_LGPL.sub("", opcion)) for opcion in opciones)


def licencia_declarada(distribucion: metadata.Distribution) -> str:
    datos = distribucion.metadata
    clasificadores = [c.rsplit(" :: ", 1)[-1] for c in datos.get_all("Classifier") or [] if c.startswith("License ::")]
    return (datos.get("License-Expression") or "; ".join(clasificadores)
            or (datos.get("License") or "").strip().split("\n", 1)[0][:200])


def licencias_no_permitidas() -> list[str]:
    bloqueados = bloqueadas(RAIZ / "requirements" / "imagen.txt") | bloqueadas(RAIZ / "requirements" / "ci.txt")
    problemas = []
    for distribucion in metadata.distributions():
        nombre = canonicalize_name(distribucion.metadata["Name"] or "")
        if nombre in bloqueados and licencia_prohibida(licencia_declarada(distribucion)):
            problemas.append(f"licencia no permitida: {nombre} ({licencia_declarada(distribucion) or 'sin declarar'})")
    return sorted(problemas)


def main() -> int:
    problemas = (diferencias(RAIZ / "requirements" / "imagen.txt", ("gcp",))
                 + diferencias(RAIZ / "requirements" / "ci.txt", ("gcp", "dev")))
    ilegales = licencias_no_permitidas()
    for problema in ilegales:
        print(problema)
    if ilegales:
        return 1
    for problema in problemas:
        print(problema)
    if problemas:
        print("Regenere los archivos bloqueados (el comando está al inicio de cada uno).")
        return 1
    print("Archivos bloqueados al día con pyproject.toml; licencias permitidas")
    return 0


if __name__ == "__main__":
    sys.exit(main())
