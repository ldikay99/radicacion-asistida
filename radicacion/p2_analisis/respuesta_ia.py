"""Formato de la respuesta de la IA: el esquema que se le pide y la lectura tolerante de lo que devuelve."""
from __future__ import annotations

import logging
import re

from radicacion.dominio.modelos import TipoGestion
from radicacion.texto import plegar

log = logging.getLogger(__name__)

_CLAVES_DATO = ("campo", "candidato", "valor", "fragmento_id", "cita")
_CLAVES_CITA = ("fragmento_id", "cita")
_VACIOS = frozenset({"", "null", "none", "n/a"})


def _objeto(propiedades: dict) -> dict:
    return {"type": "object", "properties": propiedades, "required": list(propiedades), "additionalProperties": False}


_TEXTO = {"type": "string"}
_OPCIONAL = {"type": ["string", "null"]}
ESQUEMA = _objeto({
    "tipo_gestion": {"type": "string", "enum": [t.value for t in TipoGestion]},
    "subtipo": _OPCIONAL,
    "confianza": {"type": "number"},
    "justificacion": _TEXTO,
    "evidencias_clasificacion": {"type": "array", "items": _objeto({c: _TEXTO for c in _CLAVES_CITA})},
    "datos": {"type": "array", "items": _objeto({"campo": _TEXTO, **{c: _OPCIONAL for c in _CLAVES_DATO[1:]}})},
    "discrepancias": {"type": "array", "items": _TEXTO},
})


def normalizar(objeto: dict) -> dict:
    """La misma respuesta en el formato esperado. Lo que no se entiende baja la confianza; nunca borra los datos."""
    tipo = _clave(objeto.get("tipo_gestion"))
    if tipo not in TipoGestion:
        log.warning("respuesta IA con un tipo de gestion desconocido: queda sin determinar")
        tipo = TipoGestion.NO_DETERMINADO.value
    justificacion = objeto.get("justificacion")
    return {
        "tipo_gestion": tipo,
        "subtipo": _clave(objeto.get("subtipo")) or None,
        "confianza": _confianza(objeto.get("confianza")),
        "justificacion": justificacion if isinstance(justificacion, str) else "",
        "evidencias_clasificacion": [_elegidas(e, _CLAVES_CITA) for e in _lista(objeto.get("evidencias_clasificacion"))
                                     if isinstance(e, dict)],
        "datos": [_elegidas(d, _CLAVES_DATO) for d in _datos(objeto.get("datos")) if isinstance(d, dict)],
        "discrepancias": [c for d in _lista(objeto.get("discrepancias"))
                          if (c := _texto(d.get("campo") if isinstance(d, dict) else d))],
    }


def _clave(valor: object) -> str:
    texto = re.sub(r"[\s-]+", "_", plegar(valor).strip()) if isinstance(valor, str) else ""
    return "" if texto in _VACIOS else texto


def _confianza(valor: object) -> float:
    """De 0 a 1; acepta texto y porcentaje. Lo demás es 0: decide una persona."""
    if isinstance(valor, bool):
        return 0.0
    texto = str(valor).strip().replace(",", ".")
    porcentaje = texto.endswith("%")
    try:
        numero = float(texto.rstrip("% "))
    except ValueError:
        return 0.0
    if porcentaje or (numero.is_integer() and 2 <= numero <= 100):
        numero /= 100
    return numero if 0.0 <= numero <= 1.0 else 0.0


def _lista(valor: object) -> list:
    return valor if isinstance(valor, list) else [valor] if isinstance(valor, dict) else []


def _datos(valor: object) -> list:
    """Admite también un objeto por campo: {"nombre_afectado": {"valor": ...}}."""
    if isinstance(valor, dict) and "campo" not in valor:
        return [{"campo": campo, **dato} for campo, dato in valor.items() if isinstance(dato, dict)]
    return _lista(valor)


def _elegidas(elemento: dict, claves: tuple[str, ...]) -> dict:
    return {c: texto for c in claves if (texto := _texto(elemento.get(c))) is not None}


def _texto(valor: object) -> str | None:
    if isinstance(valor, float) and valor.is_integer():
        valor = int(valor)
    if isinstance(valor, int) and not isinstance(valor, bool):
        valor = str(valor)
    return valor if isinstance(valor, str) and valor.strip().casefold() not in _VACIOS else None
