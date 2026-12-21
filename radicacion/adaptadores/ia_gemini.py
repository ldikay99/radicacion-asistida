"""Gemini en Vertex AI como `ProveedorIA`."""
from __future__ import annotations

import logging
import re
from typing import Any

from radicacion.adaptadores.consumo_ia import anotar
from radicacion.transversal import avance
from radicacion.transversal.observabilidad import ALERTA_IA_MODELO
from radicacion.transversal.resiliencia import es_falla_transitoria, reintentar

log = logging.getLogger(__name__)
ESPERA_BASE_S = 2.0
_REINTENTOS_VACIA = 2
_VERSION_GEMINI = re.compile(r"gemini-(\d+)")
# Gemini 3 en adelante rechaza el presupuesto en tokens y pide un nivel: LOW es el más bajo que admiten todos
# los Flash 3.x y MEDIUM, el de fábrica de 3.8 Flash. La equivalencia es propia; Google no publica una.
_NIVELES = ((256, "LOW"), (4096, "MEDIUM"))


class IAGemini:
    """Cliente mínimo: una llamada `generate_content` por solicitud, sin function calling."""

    nombre = "gemini"
    reintenta = True

    def __init__(self, modelo: str, proyecto: str, region: str, timeout_s: float = 30.0,
                 max_tokens_salida: int = 8192, tokens_razonamiento: int = 1024, semilla: int = 7,
                 intentos: int = 4) -> None:
        self.modelo = modelo
        self._intentos = intentos
        self._semilla = semilla
        self._proyecto = proyecto
        self._region = region
        self._timeout_ms = int(timeout_s * 1000)
        self._max_tokens = max_tokens_salida
        self._tokens_razonamiento = tokens_razonamiento
        self._cliente: Any = None

    def comprobar(self) -> None:
        genai, types = self._sdk()
        self._obtener_cliente(genai, types).models.count_tokens(model=self.modelo, contents="comprobacion")

    def generar(self, instrucciones_sistema: str, contenido_usuario: str) -> str:
        genai, types = self._sdk()
        respuesta = self._pedir(
            self._obtener_cliente(genai, types),
            model=self.modelo,
            contents=contenido_usuario,
            config=types.GenerateContentConfig(
                system_instruction=instrucciones_sistema,
                temperature=0, top_p=1, top_k=1, seed=self._semilla,
                response_mime_type="application/json",
                max_output_tokens=self._max_tokens,
                thinking_config=config_razonamiento(types, self.modelo, self._tokens_razonamiento),
                tools=None,
                automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            ),
        )
        if _cortada(respuesta):
            log.warning("gemini respuesta cortada por el tope de salida modelo=%s", self.modelo)
        _registrar_consumo(respuesta, self.modelo)
        log.info("gemini respuesta recibida modelo=%s", self.modelo)
        return getattr(respuesta, "text", None) or ""

    def generar_con_herramientas(self, instrucciones_sistema: str, contenido_usuario: str, herramientas: Any,
                                 max_llamadas: int | None = None) -> str:
        from radicacion.p2_analisis.herramientas import DECLARACIONES, MAX_LLAMADAS
        from radicacion.p2_analisis.sugerencia import extraer_respuesta

        genai, types = self._sdk()
        cliente = self._obtener_cliente(genai, types)
        tope = MAX_LLAMADAS if max_llamadas is None else max_llamadas
        declaraciones = [types.FunctionDeclaration(name=d["name"], description=d["description"],
                                                   parameters_json_schema=d["parameters"]) for d in DECLARACIONES]
        contenidos: list[Any] = [types.Content(role="user", parts=[types.Part(text=contenido_usuario)])]
        vacias = 0
        ronda = 0
        while ronda <= tope:
            ultima = ronda == tope
            # Cada pedido fija el razonamiento de la ronda obligada a consultar y el de las demás; sin él, el completo.
            presupuesto = getattr(herramientas, "razonamiento", (None, None))[0 if ronda == 0 else 1]
            razonamiento = self._tokens_razonamiento if presupuesto is None else presupuesto
            config = types.GenerateContentConfig(
                system_instruction=instrucciones_sistema, temperature=0, top_p=1, top_k=1, seed=self._semilla,
                max_output_tokens=self._max_tokens,
                thinking_config=config_razonamiento(types, self.modelo, razonamiento),
                tools=[types.Tool(function_declarations=declaraciones)],
                tool_config=types.ToolConfig(function_calling_config=types.FunctionCallingConfig(
                    mode="NONE" if ultima else ("ANY" if ronda == 0 else "AUTO"))),
                automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True))
            respuesta = self._pedir(cliente, model=self.modelo, contents=contenidos, config=config)
            _registrar_consumo(respuesta, self.modelo)
            llamadas = list(getattr(respuesta, "function_calls", None) or [])
            if not llamadas:
                texto = getattr(respuesta, "text", None) or ""
                if extraer_respuesta(texto) is None and vacias < _REINTENTOS_VACIA:
                    vacias += 1
                    contenidos.append(types.Content(role="user", parts=[types.Part(
                        text="Responde ahora solo con el objeto JSON, con lo que ya consultaste.")]))
                    ronda = tope
                    continue
                if _cortada(respuesta):
                    log.warning("gemini respuesta cortada por el tope de salida modelo=%s", self.modelo)
                log.info("gemini respuesta recibida modelo=%s rondas=%d", self.modelo, ronda)
                return texto
            candidato = (getattr(respuesta, "candidates", None) or [None])[0]
            if candidato is not None and getattr(candidato, "content", None) is not None:
                contenidos.append(candidato.content)
            partes = [types.Part.from_function_response(
                name=llamada.name, response={"resultado": herramientas.ejecutar(llamada.name, dict(llamada.args or {}))})
                for llamada in llamadas]
            contenidos.append(types.Content(role="user", parts=partes))
            if ronda + 1 == tope:
                contenidos.append(types.Content(role="user", parts=[types.Part(
                    text="Se agotaron las consultas: responde ahora solo con el objeto JSON.")]))
            ronda += 1
        return ""

    def _pedir(self, cliente: Any, **pedido: Any) -> Any:
        def pasajera(error: BaseException) -> bool:
            log.warning("gemini llamada fallida error=%s codigo=%s", type(error).__name__, getattr(error, "code", None))
            avisar_modelo_no_encontrado(error, self.modelo, self._region)
            avance.emitir("ia_reintento", error=type(error).__name__)
            return es_falla_transitoria(error)
        return reintentar(lambda: cliente.models.generate_content(**pedido), intentos=self._intentos,
                          espera_base=ESPERA_BASE_S, si=pasajera)

    def con_semilla(self, indice: int) -> IAGemini:
        """El mismo proveedor con otra semilla (para votar); comparte el cliente."""
        otra = IAGemini(self.modelo, self._proyecto, self._region, self._timeout_ms / 1000, self._max_tokens,
                        self._tokens_razonamiento, semilla=self._semilla + 1000 * indice, intentos=self._intentos)
        otra._cliente = self._cliente
        return otra

    @property
    def huella(self) -> str:
        """Lo que cambia la respuesta además del prompt (para la llave de una caché)."""
        return (f"{self.modelo}|t0|k1|semilla={self._semilla}|razonamiento={self._tokens_razonamiento}"
                f"|salida={self._max_tokens}")

    @staticmethod
    def _sdk() -> tuple[Any, Any]:
        from google import genai
        from google.genai import types
        return genai, types

    def _obtener_cliente(self, genai: Any, types: Any) -> Any:
        if self._cliente is None:
            from radicacion.adaptadores.cliente_genai import crear_cliente
            self._cliente = crear_cliente(genai, proyecto=self._proyecto, region=self._region,
                                          http_options=types.HttpOptions(timeout=self._timeout_ms))
        return self._cliente


def usa_nivel_de_razonamiento(modelo: str) -> bool:
    version = _VERSION_GEMINI.match(modelo or "")
    return bool(version) and int(version.group(1)) >= 3


def nivel_de_razonamiento(presupuesto: int) -> str:
    return next((nivel for tope, nivel in _NIVELES if presupuesto <= tope), "HIGH")


def config_razonamiento(types: Any, modelo: str, presupuesto: int) -> Any:
    if usa_nivel_de_razonamiento(modelo):
        return types.ThinkingConfig(thinking_level=getattr(types.ThinkingLevel, nivel_de_razonamiento(presupuesto)))
    return types.ThinkingConfig(thinking_budget=presupuesto)


def avisar_modelo_no_encontrado(error: BaseException, modelo: str, region: str) -> None:
    if getattr(error, "code", None) == 404:
        log.error("modelo de IA no encontrado en Vertex AI (retirado o mal escrito): cambiar RAD_MODELO_IA "
                  "modelo=%s region=%s", modelo, region, extra={"alerta": ALERTA_IA_MODELO})


def _registrar_consumo(respuesta: Any, modelo: str) -> None:
    uso = getattr(respuesta, "usage_metadata", None)
    if uso is not None:
        anotar("gemini", modelo, entrada=getattr(uso, "prompt_token_count", 0),
               salida=getattr(uso, "candidates_token_count", 0), razonamiento=getattr(uso, "thoughts_token_count", 0),
               cacheados=getattr(uso, "cached_content_token_count", 0))


def _cortada(respuesta: Any) -> bool:
    """True si el modelo terminó por el tope de tokens (la respuesta JSON está incompleta)."""
    for candidato in getattr(respuesta, "candidates", None) or []:
        if "MAX_TOKENS" in str(getattr(candidato, "finish_reason", "") or ""):
            return True
    return False
