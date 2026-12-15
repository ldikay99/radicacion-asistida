"""Enmascarado de datos personales para logs y auditoría (Ley 1581 de 2012; datos de salud = sensibles)."""
from __future__ import annotations

import re
from typing import Any

_MAYUS = "A-ZÁÉÍÓÚÑÜ"
_MINUS = "a-záéíóúñü"
_PALABRA_NOMBRE = rf"[{_MAYUS}][{_MAYUS}{_MINUS}'-]+"
_NOMBRE = rf"{_PALABRA_NOMBRE}(?:\s+(?:(?:de|del|la|las|los|y)\s+)?{_PALABRA_NOMBRE}){{0,4}}"
_DISPARADORES_NOMBRE = (
    r"(?i:señora?|sra?\.|srta\.?|don|doña|paciente|afectad[oa]|accionante|accionad[oa]|tutelante|demandante|"
    r"peticionari[oa]|trabajador(?:a)?|afiliad[oa]|ciudadan[oa]|usuari[oa]|beneficiari[oa]|causante|menor|"
    r"apoderad[oa]|dr\.?|dra\.?|doctor(?:a)?|nombres?(?:\s+y\s+apellidos)?|apellidos?)"
)
_VIA = r"(?:calle|cll|cl|carrera|cra|kra|kr|cr|avenida|av|avda|diagonal|dg|transversal|tv|tr|autopista|ak|ac)"

_REGLAS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(?<![\w.+'-])[\w.+'-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63}){1,8}"), "[correo]"),
    (re.compile(rf"(?i)\b{_VIA}\.?\s*\d+\s*[a-z]?(?:\s*bis)?(?:\s*[a-z])?\s*(?:#|no\.?|n[°º]|numero|número)\s*"
                r"\d+\s*[a-z]?(?:\s*-\s*\d+[a-z]?)?(?:\s*(?:apto|apartamento|int|interior|torre|casa|of|oficina)"
                r"\.?\s*\w+)?"), "[direccion]"),
    (re.compile(r"(?<![\w.])\d{3}\.?\d{3}\.?\d{3}\s*-\s*\d(?![\w])"), "[nit]"),
    (re.compile(r"(?i)(\b(?:c\.?\s?c|t\.?\s?i|c\.?\s?e|nuip|nit|c[ée]dula(?:\s+de\s+ciudadan[íi]a)?|pasaporte|"
                r"documento(?:\s+de\s+identidad)?|identificaci[óo]n)\.?\s*(?:no\.?|n[°º]\.?|n[úu]mero|#|:)?\s*)"
                r"\d[\d.\s-]{4,}\d"), r"\1[documento]"),
    (re.compile(r"(?<![\w])(?:\+?57[\s.-]?)?3\d{2}[\s.-]?\d{3}[\s.-]?\d{4}(?![\w])"), "[celular]"),
    (re.compile(r"(?<![\w])(?:\+?57[\s.-]?)?\(?60\d\)?[\s.-]?\d{3}[\s.-]?\d{4}(?![\w])"), "[telefono]"),
    (re.compile(r"(?<![\w.])\d{1,3}(?:\.\d{3}){2,4}(?![\w])"), "[documento]"),
    (re.compile(r"(?<![\w.])\d{6,}(?![\w])"), "[numero]"),
    (re.compile(rf"(\b{_DISPARADORES_NOMBRE}\s*[:,]?\s+){_NOMBRE}"), r"\1[nombre]"),
]

_CLAVES_SENSIBLES = re.compile(
    r"^(nombres?|apellidos?|nombre_.*|.*_nombre|nombre_completo|cedula|documento_(?:identidad|afectado|remitente)|"
    r"numero_documento|nit|nit_.*|fecha_nacimiento.*|genero.*|numero_siniestro|"
    r"identificacion|correo.*|email|e-?mail|telefono.*|celular|movil|direccion.*|remitente|destinatario|"
    r"diagnostico.*|historia_clinica|cuerpo|texto|asunto)$", re.IGNORECASE)
_CLAVES_SECRETAS = re.compile(r"(password|contrasena|contraseña|clave|secret|secreto|token|api_?key|authorization|"
                              r"credencial|private_key)", re.IGNORECASE)
_CLAVES_NUMERICAS_SEGURAS = re.compile(r"(tamano|bytes|paginas|cantidad|conteo|total|duracion|_ms$|segundos|"
                                       r"longitud|intentos|orden|version)", re.IGNORECASE)
_MAX_PROFUNDIDAD = 20


def enmascarar(texto: str) -> str:
    """Reemplaza datos personales por marcadores ([correo], [celular], [documento], [nit], [direccion], [nombre]...)."""
    if not texto:
        return texto
    for patron, reemplazo in _REGLAS:
        texto = patron.sub(reemplazo, texto)
    return texto


def enmascarar_dict(datos: Any, _profundidad: int = 0) -> Any:
    """Copia enmascarada de un dict/list (recursiva). Claves sensibles -> valor oculto; secretos -> '[secreto]'."""
    if _profundidad > _MAX_PROFUNDIDAD:
        return "[profundidad_maxima]"
    if isinstance(datos, dict):
        return {k: _enmascarar_valor(str(k), v, _profundidad) for k, v in datos.items()}
    if isinstance(datos, (list, tuple, set, frozenset)):
        return [enmascarar_dict(v, _profundidad + 1) for v in datos]
    if isinstance(datos, str):
        return enmascarar(datos)
    if isinstance(datos, int) and not isinstance(datos, bool) and abs(datos) >= 100_000:
        return "[numero]"
    return datos


def _enmascarar_valor(clave: str, valor: Any, profundidad: int) -> Any:
    if _CLAVES_SECRETAS.search(clave):
        return "[secreto]"
    if _CLAVES_SENSIBLES.match(clave) and isinstance(valor, (str, int, float)) and not isinstance(valor, bool):
        return "[oculto]" if valor != "" else valor
    if isinstance(valor, int) and _CLAVES_NUMERICAS_SEGURAS.search(clave):
        return valor
    return enmascarar_dict(valor, profundidad + 1)
