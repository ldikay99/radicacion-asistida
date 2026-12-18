from __future__ import annotations

from typing import Any


def crear_cliente(genai: Any, *, proyecto: str | None, region: str, http_options: Any = None) -> Any:
    return genai.Client(vertexai=True, project=proyecto, location=region, http_options=http_options)
