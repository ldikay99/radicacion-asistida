"""Anthropic (API Messages) como `ProveedorIA`."""
from __future__ import annotations

import logging
from typing import Any

from radicacion.adaptadores.consumo_ia import anotar
from radicacion.p2_analisis.herramientas import DECLARACIONES, MAX_LLAMADAS
from radicacion.p2_analisis.respuesta_ia import ESQUEMA
from radicacion.puertos import RespuestaIAInutil

log = logging.getLogger(__name__)
_CACHE = {"type": "ephemeral"}
_FORMATO = {"format": {"type": "json_schema", "schema": ESQUEMA}}
_CIERRE = "Se agotaron las consultas: responde ahora solo con el objeto JSON."


class IAAnthropic:
    nombre = "anthropic"
    reintenta = True

    def __init__(self, modelo: str, clave_api: str, timeout_s: float = 180.0, max_tokens_salida: int = 16_000,
                 intentos: int = 4, indice: int = 0, cliente: Any = None) -> None:
        self.modelo = modelo
        self._clave_api, self._timeout_s, self._intentos = clave_api, timeout_s, intentos
        self._max_tokens, self._indice, self._cliente = max_tokens_salida, indice, cliente

    def generar(self, instrucciones_sistema: str, contenido_usuario: str) -> str:
        return self._texto(self._pedir(instrucciones_sistema, [{"role": "user", "content": contenido_usuario}]))

    def generar_con_herramientas(self, instrucciones_sistema: str, contenido_usuario: str, herramientas: Any,
                                 max_llamadas: int | None = None) -> str:
        tope = MAX_LLAMADAS if max_llamadas is None else max_llamadas
        tools = [{"name": d["name"], "description": d["description"], "input_schema": d["parameters"]}
                 for d in DECLARACIONES]
        conversacion: list[Any] = [{"role": "user", "content": contenido_usuario}]
        for ronda in range(tope + 1):
            ultima = ronda == tope
            respuesta = self._pedir(instrucciones_sistema, conversacion, tools=tools,
                                    tool_choice={"type": "none" if ultima else "auto"})
            llamadas = [b for b in respuesta.content if b.type == "tool_use"]
            if respuesta.stop_reason != "tool_use" or not llamadas or ultima:
                return self._texto(respuesta)
            resultados: list[Any] = [{"type": "tool_result", "tool_use_id": b.id,
                                      "content": herramientas.ejecutar(b.name, dict(b.input or {}))} for b in llamadas]
            if ronda + 1 == tope:
                resultados.append({"type": "text", "text": _CIERRE})
            conversacion += [{"role": "assistant", "content": respuesta.content}, {"role": "user", "content": resultados}]
        return ""

    def con_semilla(self, indice: int) -> IAAnthropic:
        """Otra respuesta independiente (para votar); comparte el cliente."""
        return IAAnthropic(self.modelo, self._clave_api, self._timeout_s, self._max_tokens, self._intentos, indice,
                           self._obtener_cliente())

    @property
    def huella(self) -> str:
        return f"{self.modelo}|voto={self._indice}|salida={self._max_tokens}"

    def _pedir(self, instrucciones: str, conversacion: list[Any], **opciones: Any) -> Any:
        respuesta = self._obtener_cliente().messages.create(
            model=self.modelo, max_tokens=self._max_tokens, messages=conversacion, output_config=_FORMATO,
            system=[{"type": "text", "text": instrucciones, "cache_control": _CACHE}], cache_control=_CACHE, **opciones)
        uso = respuesta.usage
        anotar(self.nombre, self.modelo, salida=uso.output_tokens,
               entrada=uso.input_tokens + (uso.cache_read_input_tokens or 0) + (uso.cache_creation_input_tokens or 0))
        return respuesta

    def _texto(self, respuesta: Any) -> str:
        texto = "".join(b.text for b in respuesta.content if b.type == "text")
        if respuesta.stop_reason == "refusal" or not texto:
            raise RespuestaIAInutil(f"anthropic: respuesta sin texto ({respuesta.stop_reason})")
        return texto

    def _obtener_cliente(self) -> Any:
        if self._cliente is None:
            from anthropic import Anthropic
            self._cliente = Anthropic(api_key=self._clave_api, timeout=self._timeout_s, max_retries=self._intentos)
        return self._cliente
