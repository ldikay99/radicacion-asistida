"""Cliente de google-genai: con la clave de la API de Gemini (`GEMINI_API_KEY`) si está definida."""
from __future__ import annotations

from typing import Any


def crear_cliente(genai: Any, *, clave_api: str | None, proyecto: str | None, region: str,
                  http_options: Any = None) -> Any:
    if clave_api:
        return genai.Client(api_key=clave_api, http_options=http_options)
    return genai.Client(vertexai=True, project=proyecto, location=region, http_options=http_options)
