"""Gemini (Vertex AI) como `LectorRegiones`: segunda lectura de recortes de baja confianza."""
from __future__ import annotations

import json
import logging
from typing import Any

from radicacion.adaptadores.ia_gemini import avisar_modelo_no_encontrado, config_razonamiento
from radicacion.puertos import LecturaRegion

log = logging.getLogger(__name__)
INSTRUCCION = (
    "Transcribe literalmente el texto de la imagen, carácter por carácter, sin corregir ni completar nada. "
    "Si un carácter no se distingue con certeza, escribe '?' en su lugar. No infieras dígitos ni fechas. "
    "Responde solo JSON con las claves 'texto' (cadena) y 'legible' (booleano: false si hay algún '?')."
)
_ESQUEMA = {"type": "OBJECT", "properties": {"texto": {"type": "STRING"}, "legible": {"type": "BOOLEAN"}},
            "required": ["texto", "legible"]}


class VisionGemini:
    motor = "gemini"

    def __init__(self, modelo: str, proyecto: str, region: str, timeout_s: float = 30.0, cliente: Any = None,
                 tipos: Any = None) -> None:
        self.version = modelo
        self._proyecto = proyecto
        self._region = region
        self._timeout_ms = int(timeout_s * 1000)
        self._cliente = cliente
        self._tipos = tipos

    def leer_region(self, contenido: bytes, mime: str) -> LecturaRegion:
        tipos = self._sdk_tipos()
        try:
            respuesta = self._obtener_cliente().models.generate_content(
                model=self.version,
                contents=[tipos.Part.from_bytes(data=contenido, mime_type=mime), INSTRUCCION],
                config=tipos.GenerateContentConfig(
                    temperature=0, response_mime_type="application/json", response_schema=_ESQUEMA,
                    max_output_tokens=256, thinking_config=config_razonamiento(tipos, self.version, 0),
                ),
            )
        except Exception as error:
            avisar_modelo_no_encontrado(error, self.version, self._region)
            raise
        return interpretar(getattr(respuesta, "text", None) or "", self.version)

    def _sdk_tipos(self) -> Any:
        if self._tipos is None:
            from google.genai import types

            self._tipos = types
        return self._tipos

    def _obtener_cliente(self) -> Any:
        if self._cliente is None:
            from google import genai

            from radicacion.adaptadores.cliente_genai import crear_cliente

            self._cliente = crear_cliente(genai, proyecto=self._proyecto, region=self._region,
                                          http_options=self._sdk_tipos().HttpOptions(timeout=self._timeout_ms))
        return self._cliente


def interpretar(texto_json: str, version: str) -> LecturaRegion:
    """Respuesta inválida o con '?' → ilegible: nunca se completa lo que el modelo no leyó con certeza."""
    try:
        datos = json.loads(texto_json)
        texto = str(datos.get("texto", "")).strip()
        legible = bool(datos.get("legible")) and "?" not in texto and bool(texto)
    except (ValueError, AttributeError):
        log.warning("Respuesta de visión no válida")
        return LecturaRegion("", False, VisionGemini.motor, version)
    return LecturaRegion(texto, legible, VisionGemini.motor, version)
