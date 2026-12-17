"""OpenAI (API Responses) como `ProveedorIA`."""
from __future__ import annotations

import json
import logging
from typing import Any

from radicacion.adaptadores.consumo_ia import anotar
from radicacion.p2_analisis.herramientas import DECLARACIONES, MAX_LLAMADAS
from radicacion.p2_analisis.respuesta_ia import ESQUEMA
from radicacion.puertos import RespuestaIAInutil

log = logging.getLogger(__name__)
_FORMATO = {"format": {"type": "json_schema", "name": "respuesta", "schema": ESQUEMA, "strict": True}}
_CIERRE = "Se agotaron las consultas: responde ahora solo con el objeto JSON."


class IAOpenAI:
    nombre = "openai"
    reintenta = True

    def __init__(self, modelo: str, clave_api: str, timeout_s: float = 180.0, max_tokens_salida: int = 25_000,
                 intentos: int = 4, indice: int = 0, cliente: Any = None) -> None:
        self.modelo = modelo
        self._clave_api, self._timeout_s, self._intentos = clave_api, timeout_s, intentos
        self._max_tokens, self._indice, self._cliente = max_tokens_salida, indice, cliente

    def generar(self, instrucciones_sistema: str, contenido_usuario: str) -> str:
        return self._texto(self._pedir(instrucciones_sistema, [{"role": "user", "content": contenido_usuario}]))

    def generar_con_herramientas(self, instrucciones_sistema: str, contenido_usuario: str, herramientas: Any,
                                 max_llamadas: int | None = None) -> str:
        tope = MAX_LLAMADAS if max_llamadas is None else max_llamadas
        tools = [{"type": "function", "strict": False, **d} for d in DECLARACIONES]
        conversacion: list[Any] = [{"role": "user", "content": contenido_usuario}]
        for ronda in range(tope + 1):
            ultima = ronda == tope
            respuesta = self._pedir(instrucciones_sistema, conversacion, tools=tools,
                                    tool_choice="none" if ultima else "required" if ronda == 0 else "auto")
            llamadas = [x for x in respuesta.output if x.type == "function_call"]
            if not llamadas or ultima:
                return self._texto(respuesta)
            conversacion += [x.to_dict() for x in respuesta.output]
            conversacion += [{"type": "function_call_output", "call_id": x.call_id,
                              "output": herramientas.ejecutar(x.name, _argumentos(x.arguments))} for x in llamadas]
            if ronda + 1 == tope:
                conversacion.append({"role": "user", "content": _CIERRE})
        return ""

    def con_semilla(self, indice: int) -> IAOpenAI:
        """Otra respuesta independiente (para votar); comparte el cliente."""
        return IAOpenAI(self.modelo, self._clave_api, self._timeout_s, self._max_tokens, self._intentos, indice,
                        self._obtener_cliente())

    @property
    def huella(self) -> str:
        return f"{self.modelo}|voto={self._indice}|salida={self._max_tokens}"

    def _pedir(self, instrucciones: str, conversacion: list[Any], **opciones: Any) -> Any:
        respuesta = self._obtener_cliente().responses.create(
            model=self.modelo, instructions=instrucciones, input=conversacion, text=_FORMATO,
            max_output_tokens=self._max_tokens, store=False, **opciones)
        uso = respuesta.usage
        if uso is not None:
            anotar(self.nombre, self.modelo, entrada=uso.input_tokens, salida=uso.output_tokens,
                   razonamiento=getattr(uso.output_tokens_details, "reasoning_tokens", 0))
        return respuesta

    def _texto(self, respuesta: Any) -> str:
        if respuesta.output_text:
            return respuesta.output_text
        detalle = getattr(respuesta.incomplete_details, "reason", None) or respuesta.status
        raise RespuestaIAInutil(f"openai: respuesta sin texto ({detalle})")

    def _obtener_cliente(self) -> Any:
        if self._cliente is None:
            from openai import OpenAI
            self._cliente = OpenAI(api_key=self._clave_api, timeout=self._timeout_s, max_retries=self._intentos)
        return self._cliente


def _argumentos(crudo: str) -> dict:
    try:
        argumentos = json.loads(crudo or "{}")
    except json.JSONDecodeError:
        return {}
    return argumentos if isinstance(argumentos, dict) else {}
