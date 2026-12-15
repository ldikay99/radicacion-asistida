"""Punto de entrada único de la imagen."""
from __future__ import annotations

import importlib
import os
import sys
from collections.abc import Mapping

JOBS = {"p1": "radicacion.app.job_p1", "p2": "radicacion.app.job_p2", "servicio": "radicacion.servicio.__main__"}


def main(entorno: Mapping[str, str] = os.environ) -> int:
    job = (entorno.get("RAD_JOB") or "").strip().lower()
    if job not in JOBS:
        sys.stderr.write(f"RAD_JOB debe ser uno de: {', '.join(JOBS)} (recibido: {job or 'vacío'!r})\n")
        return 2
    return importlib.import_module(JOBS[job]).main()


if __name__ == "__main__":
    sys.exit(main())
