from __future__ import annotations

import dataclasses
import re
from collections.abc import Mapping
from datetime import date, time
from enum import Enum
from typing import Any

_MAYUS = "A-ZÁÉÍÓÚÑÜ"
_MINUS = "a-záéíóúñü"
_PALABRA_NOMBRE = rf"[{_MAYUS}][{_MAYUS}{_MINUS}'-]+"
_PARTICULA = r"(?:(?:de|del|la|las|los|y)\s+)"
_NOMBRE = rf"{_PALABRA_NOMBRE}(?:\s+{_PARTICULA}{{0,2}}{_PALABRA_NOMBRE}){{0,4}}"
_DISPARADORES_NOMBRE = (
    r"(?i:señora?|sra?\.|srta\.?|don|doña|paciente|afectad[oa]|accionante|accionad[oa]|tutelante|demandante|"
    r"peticionari[oa]|trabajador(?:a)?|afiliad[oa]|ciudadan[oa]|usuari[oa]|beneficiari[oa]|causante|menor|"
    r"apoderad[oa]|dr\.?|dra\.?|doctor(?:a)?|nombres?(?:\s+y\s+apellidos)?|apellidos?|atentamente|cordialmente|"
    r"firmad[oa]\s+por|suscrit[oa]|yo|remitente|destinatario|representante\s+legal|c[óo]nyuge|titular|cotizante)"
)
_TRATAMIENTO = r"(?:señora?|sra?\.?|srta\.?|don|doña|dra?\.?|doctora?)"
_VIA = (r"(?:calle|cll|cl|carrera|cra|kra|kr|cr|avenida|av|avda|diagonal|diag|dg|transversal|transv|tv|tr|autopista|"
        r"circular|circunvalar|ak|ac)")
_CARDINAL = r"(?:sur|norte|este|oeste|oriente|occidente)"
_NUMERAL = r"(?:#|no\.?|n[°º]\.?|n[uú]mero|nro\.?)"
_COMPLEMENTO = (r"(?:[^\S\r\n]*,?[^\S\r\n]*(?:apto|apartamento|ap|int|interior|torre|casa|of|oficina|piso|bloque|bl|"
                r"local|lote|manzana|mz|etapa|barrio)\.?[^\S\r\n]*\w+){0,4}")
_DOMINIO = r"[\w-]{1,63}(?:\.[\w-]{1,63}){1,8}"
_CORREO = rf"(?:\"[^\"\n@]{{1,64}}\"|(?<![\w.+'-])[\w.+'-]{{1,64}})@{_DOMINIO}"
_SEPARADOR_DOC = r"(?:no\.?|n[°º]\.?|n[úu]mero|nro\.?|#|:)"
_MES = (r"(?:ene(?:ro)?|feb(?:rero)?|mar(?:zo)?|abr(?:il)?|may(?:o)?|jun(?:io)?|jul(?:io)?|ago(?:sto)?|"
        r"sep(?:tiembre)?|set(?:iembre)?|oct(?:ubre)?|nov(?:iembre)?|dic(?:iembre)?)")
_FECHA = (rf"(?:\d{{1,2}}[/.-]\d{{1,2}}[/.-]\d{{2,4}}|\d{{4}}[/.-]\d{{1,2}}[/.-]\d{{1,2}}|"
          rf"\d{{1,2}}\s+de\s+{_MES}\.?\s+(?:de\s+|del\s+)?\d{{4}})")
_CLAVE_SECRETA = (r"(?:pass(?:word|wd)?|pwd|contrase[nñ]a|clave|secret[o]?|token(?!s\b|s_|_url|_type|_endpoint)|"
                  r"api[_-]?key|apikey|authorization|credencial(?:es)?|private[_-]?key|llave|signature|assertion)")
_ESQUEMA = r"(?:(?:bearer|basic|digest|negotiate)\s+)?"

_SECRETOS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"-----BEGIN ([A-Z0-9 ]+)-----[\s\S]*?(?:-----END \1-----|\Z)"), "[secreto]"),
    (re.compile(r"(?i)\b(bearer|basic|digest|negotiate)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 [secreto]"),
    (re.compile(r"\beyJ[\w-]{5,}\.[\w-]{5,}(?:\.[\w-]*)?"), "[secreto]"),
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]{1,15}://)[^\s/@:\"'<>]*:[^\s/@\"'<>]*@"), r"\1[secreto]@"),
    (re.compile(r"\b(?:AIza[\w-]{30,}|ya29\.[\w-]{20,}|GOCSPX-[\w-]{20,}|gh[pousr]_\w{30,}|xox[baprs]-[\w-]{10,}|"
                r"(?:AKIA|ASIA)[0-9A-Z]{16})|(?<![\w~.-])[\w~.-]{3}\dQ~[\w~.-]{30,}"), "[secreto]"),
    (re.compile(r"(?i)\b((?:set-)?cookie[\"']?\s*[:=]\s*[\"']?)[^\r\n\"']+"), r"\1[secreto]"),
    (re.compile(rf"(?i)({_CLAVE_SECRETA}[\w.-]{{0,40}}[\"']?\s*(?:=|:\s|[\"']:)\s*[\"']?)(?!{_ESQUEMA}\[secreto\])"
                r"[^\s\"'&,;)}\]]{3,}"), r"\1[secreto]"),
    (re.compile(r"(?i)([?&](?:sig|signature|code|key|subscription-key)=)[^&\s\"'<>]+"), r"\1[secreto]"),
    (re.compile(r"input_value=.*?, input_type=", re.DOTALL), "input_value=[oculto], input_type="),
]

_REGLAS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(rf"(?:\"[^\"\n<>]{{1,80}}\"|(?<![\w'-]){_NOMBRE})\s*<\s*{_CORREO}\s*>"), "[nombre] <[correo]>"),
    (re.compile(_CORREO), "[correo]"),
    (re.compile(rf"(?i)(?<![\w.+'-])[\w.+'-]{{1,64}}\s*[(\[{{]\s*(?:arroba|at)\s*[)\]}}]\s*{_DOMINIO}"), "[correo]"),
    (re.compile(rf"(?i)\b{_VIA}\.?[^\S\r\n]*\d{{1,3}}[^\S\r\n]*[a-z]{{0,2}}(?:[^\S\r\n]*bis)?(?:[^\S\r\n]*[a-z])?"
                rf"(?:[^\S\r\n]+{_CARDINAL})?[^\S\r\n]*{_NUMERAL}?[^\S\r\n]*\d{{1,3}}[^\S\r\n]*[a-z]{{0,2}}"
                rf"(?:[^\S\r\n]+{_CARDINAL})?[^\S\r\n]*[-–—][^\S\r\n]*\d{{1,3}}[a-z]?(?:[^\S\r\n]+{_CARDINAL})?"
                rf"{_COMPLEMENTO}"), "[direccion]"),
    (re.compile(rf"(?i)\b{_VIA}\.?[^\S\r\n]+(?:[a-záéíóúñü.]{{2,20}}[^\S\r\n]+){{1,4}}?{_NUMERAL}[^\S\r\n]*\d{{1,3}}"
                rf"[^\S\r\n]*[a-z]?[^\S\r\n]*[-–—][^\S\r\n]*\d{{1,3}}[a-z]?{_COMPLEMENTO}"), "[direccion]"),
    (re.compile(r"(?i)\b(?:manzana|mz)\.?[^\S\r\n]*\w{1,3}[^\S\r\n]*,?[^\S\r\n]*(?:casa|cs|lote|lt)\.?[^\S\r\n]*"
                r"\w{1,4}"), "[direccion]"),
    (re.compile(rf"\b((?i:vereda|finca|corregimiento|barrio|urbanizaci[óo]n)\s+){_NOMBRE}"), r"\1[direccion]"),
    (re.compile(r"(?<![\w.])\d{3}\.?\d{3}\.?\d{3}\s*-\s*\d(?![\w])"), "[nit]"),
    (re.compile(rf"(?i)(\b(?:c\.?\s?c|t\.?\s?i|c\.?\s?e|nuip|nit|ppt|pep|c[ée]dula(?:\s+de\s+(?:ciudadan[íi]a|"
                rf"extranjer[íi]a))?|tarjeta\s+de\s+identidad|registro\s+civil|pasaporte|"
                rf"documento(?:\s+de\s+identidad)?|identificaci[óo]n)\.?\s*{_SEPARADOR_DOC}?\s*)"
                r"(?:[a-z]{1,3}[ -]?)?\d[\d.,' \t-]{3,}\d"), r"\1[documento]"),
    (re.compile(rf"(?i)(\b(?:siniestro|p[óo]liza|historia\s+cl[íi]nica)\.?\s*{_SEPARADOR_DOC}?\s*)[a-z]{{0,3}}-?"
                r"\d[\d.-]{2,}\d"), r"\1[numero]"),
    (re.compile(rf"(?i)(\b(?:naci[óo]|nacid[oa]s?|nacimiento|f\.?\s*nac|fecha\s+nac|dob)[^\d\n]{{0,25}}){_FECHA}"),
     r"\1[fecha]"),
    (re.compile(r"(?<![\w+])(?:\(?\+?57\)?[\s.-]?)?\(?3\d{2}\)?(?:[\s.-]?\d){7}(?![\w])"), "[celular]"),
    (re.compile(r"(?<![\w])(?:\+?57[\s.-]?)?\(?60\d\)?[\s.-]?\d{3}[\s.-]?\d{4}(?![\w])"), "[telefono]"),
    (re.compile(r"(?<![\w])\(0?\d{1,2}\)\s?\d{3}[\s.-]?\d{4}(?![\w])"), "[telefono]"),
    (re.compile(r"(?i)(\b(?:tel[eé]fonos?|tel|fijo|pbx|fax|cel|celular|m[oó]vil|whatsapp|contacto)\.?\s*:?\s*)"
                r"\d{3}[\s.-]\d{4}(?![\w])"), r"\1[telefono]"),
    (re.compile(r"(?<![\w.,])\d{1,3}(?:[.,' ]\d{3}){2,4}(?![\w])"), "[documento]"),
    (re.compile(r"(?<![\w-])\d{4}(?:[ -]\d{4}){3}(?![\w-])"), "[numero]"),
    (re.compile(r"(?<![\w.])\d{6,}(?![\w])"), "[numero]"),
    (re.compile(r"(?<![\w.-])[A-TV-Z]\d{2}\.\d{1,2}[A-Z]?(?![\w.])"), "[diagnostico]"),
    (re.compile(r"(?i)(\b(?:diagn[óo]stic[oa]s?|dx|cie-?\s?10|c[óo]digo\s+cie)\W{1,12})[a-tv-z]\d{2,3}[a-z]?\b"),
     r"\1[diagnostico]"),
    (re.compile(rf"(\b{_DISPARADORES_NOMBRE}\s*[:,]?\s+){_NOMBRE}"), r"\1[nombre]"),
]

_CLAVE_SENSIBLE_TEXTO = (
    r"(?:nombres?|apellidos?|nombre_\w{1,30}|razon_social|remitente|destinatario|asunto|subject|cuerpo|body|"
    r"direccion\w{0,20}|diagnostico\w{0,20}|historia_clinica|paciente|afectado|fecha_nacimiento\w{0,20}|cedula|"
    r"identificacion|(?:numero_?|nro_?)?documento(?:_identidad|_afectado|_remitente)?|nit|celular|telefono\w{0,20}|"
    r"correo\w{0,20}|e-?mail)")
_CLAVE_SENSIBLE_SUELTA = (
    r"(?:nombres|apellidos?|nombre_completo|razon_social|remitente|destinatario|asunto|subject|direccion\w{0,20}|"
    r"diagnostico\w{0,20}|paciente|afectado|fecha_nacimiento\w{0,20}|cedula|identificacion|"
    r"(?:numero_?|nro_?)documento|celular|telefono\w{0,20}|correo\w{0,20}|e-?mail|\$search|\$filter)")
_TECNICAS = frozenset(
    "HTTP HTTPS GET POST PUT PATCH DELETE HEAD OPTIONS SELECT FROM WHERE AND OR NOT NULL IS IN INSERT INTO UPDATE SET "
    "VALUES JOIN LEFT RIGHT OUTER INNER FULL CROSS ON GROUP BY ORDER LIMIT AS UNION ALL MERGE USING WHEN MATCHED THEN "
    "CREATE TABLE WITH HAVING DISTINCT ASC DESC OK ERROR WARNING INFO DEBUG CRITICAL OCR IA SGDEA PDF JSON XML HTML "
    "URL API ID TRUE FALSE NONE UTC TLS SSL TCP DNS".split())
_COMUNES = frozenset(
    "Internal Server Error Bad Request Requests Not Found Too Many Service Unavailable Gateway Timeout Time The This "
    "File Traceback Cloud Google Microsoft Graph Vertex Run Storage Secret Manager Document Logging Content Type "
    "Length Unauthorized Forbidden Method Allowed Unprocessable Entity Payload Large Client Connection Read Write "
    "Connect Pool Protocol Remote Local Exception Warning Deadline Exceeded Resource Exhausted Permission Denied "
    "Invalid Argument Failed Precondition Quota Rate Limit Unknown Application Started Waiting Shutting Finished "
    "Uvicorn Python Input Field Value During Above".split())


def _nombre_en_mayusculas(coincidencia: re.Match[str]) -> str:
    return coincidencia[0] if all(p in _TECNICAS for p in coincidencia[0].split()) else "[nombre]"


def _nombre_capitalizado(coincidencia: re.Match[str]) -> str:
    return coincidencia[0] if any(p in _COMUNES for p in coincidencia[0].split()) else "[nombre]"


# Solo para registros: en la auditoría y en los ejemplos estas reglas borrarían títulos y frases que no son personales.
_REGLAS_ESTRICTAS: list[tuple[re.Pattern[str], Any]] = [
    (re.compile(rf"(?i)([\"']?\b{_CLAVE_SENSIBLE_TEXTO}[\"']?\s*[=:]\s*)([\"'])(?:(?!\2)[^\n]){{1,300}}\2"),
     r"\1\2[oculto]\2"),
    (re.compile(rf"(?i)((?:(?<![\w.]){_CLAVE_SENSIBLE_SUELTA}|[?&](?:nombre|documento|nit))=)(?![\"'\[])"
                r"[^&\s\"',;)]+"), r"\1[oculto]"),
    (re.compile(r"(?i)(\b(?:diagn[óo]stic[oa]s?|dx|impresi[óo]n\s+diagn[óo]stica|patolog[íi]as?)\b[^\S\r\n]*"
                r"(?:principal(?:es)?|relacionad[oa]s?|de\s+(?:egreso|ingreso)|m[ée]dic[oa]s?)?"
                r"(?:[^\S\r\n]*[:=-][^\S\r\n]*|[^\S\r\n]+(?:(?:de|es|con)[^\S\r\n]+)?))[^\n.|\"]{3,120}"),
     r"\1[diagnostico]"),
    (re.compile(r"(?i)(\b(?:pcl|p[ée]rdida\s+de\s+(?:la\s+)?capacidad\s+laboral)\b[^\d\n%]{0,40})\d{1,3}"
                r"(?:[.,]\d{1,2})?\s*(?:%|por\s+ciento)"), r"\1[oculto]"),
    (re.compile(rf"(?i)(\b{_TRATAMIENTO}\s+)(?!\[)[{_MINUS}]{{2,}}(?:\s+[{_MINUS}]{{2,}}){{0,3}}"), r"\1[nombre]"),
    (re.compile(rf"(?<![\w-])[{_MAYUS}]{{2,}}(?:[^\S\r\n]+[{_MAYUS}]{{2,}}){{2,5}}(?![\w-])"), _nombre_en_mayusculas),
    (re.compile(rf"(?<![\w.-])[{_MAYUS}][{_MINUS}]+\b(?:[^\S\r\n]+{_PARTICULA}{{0,2}}[{_MAYUS}][{_MINUS}]+\b){{2,5}}"),
     _nombre_capitalizado),
]

_CLAVES_SENSIBLES = re.compile(
    r"^(nombres?|apellidos?|nombre_.*|.*_nombre|nombre_completo|cedula|documento_(?:identidad|afectado|remitente)|"
    r"numero_documento|nit|nit_.*|fecha_nacimiento.*|genero.*|numero_siniestro|"
    r"identificacion|correo.*|email|e-?mail|telefono.*|celular|movil|direccion.*|remitente|destinatario|"
    r"diagnostico.*|historia_clinica|cuerpo|texto|asunto|paciente|razon_social)$", re.IGNORECASE)
_CLAVES_SECRETAS = re.compile(r"(password|contrasena|contraseña|clave|secret|secreto|token|api_?key|authorization|"
                              r"credencial|private_key|cookie)", re.IGNORECASE)
_CLAVES_NUMERICAS_SEGURAS = re.compile(r"(tamano|bytes|paginas|cantidad|conteo|total|duracion|_ms$|segundos|"
                                       r"longitud|intentos|orden|version)", re.IGNORECASE)
_MAX_PROFUNDIDAD = 20
_NUMERO_LARGO = 100_000


def enmascarar(texto: str, *, estricto: bool = False) -> str:
    if not texto:
        return texto
    for patron, reemplazo in _SECRETOS:
        texto = patron.sub(reemplazo, texto)
    if estricto:
        for patron, reemplazo in _REGLAS_ESTRICTAS[:2]:
            texto = patron.sub(reemplazo, texto)
    for patron, reemplazo in _REGLAS:
        texto = patron.sub(reemplazo, texto)
    if estricto:
        for patron, reemplazo in _REGLAS_ESTRICTAS[2:]:
            texto = patron.sub(reemplazo, texto)
    return texto


def enmascarar_dict(datos: Any, _profundidad: int = 0, *, estricto: bool = False) -> Any:
    """Copia enmascarada de un dict/list (recursiva). Claves sensibles -> valor oculto; secretos -> '[secreto]'."""
    if _profundidad > _MAX_PROFUNDIDAD:
        return "[profundidad_maxima]"
    datos = _simple(datos)
    if isinstance(datos, dict):
        salida: dict[str, Any] = {}
        for k, v in datos.items():
            clave = k if isinstance(k, str) else str(k)
            visible = enmascarar(clave, estricto=estricto)
            while visible in salida:
                visible += "_"
            salida[visible] = _enmascarar_valor(clave, v, _profundidad, estricto)
        return salida
    if isinstance(datos, (list, tuple, set, frozenset)):
        return [enmascarar_dict(v, _profundidad + 1, estricto=estricto) for v in datos]
    if isinstance(datos, str):
        return enmascarar(datos, estricto=estricto)
    if isinstance(datos, (int, float)) and not isinstance(datos, bool) and abs(datos) >= _NUMERO_LARGO:
        return "[numero]"
    return datos


def _simple(valor: Any) -> Any:
    if valor is None or isinstance(valor, (str, bool, int, float, dict, list, tuple, set, frozenset)):
        return valor
    if isinstance(valor, (bytes, bytearray, memoryview)):
        return "[bytes]"
    if isinstance(valor, Enum):
        return _simple(valor.value)
    if isinstance(valor, (date, time)):
        return valor.isoformat()
    try:
        if dataclasses.is_dataclass(valor) and not isinstance(valor, type):
            return {c.name: getattr(valor, c.name) if c.repr else "[oculto]" for c in dataclasses.fields(valor)}
        if callable(getattr(valor, "model_dump", None)):
            return valor.model_dump()
        if isinstance(valor, Mapping):
            return dict(valor)
        if isinstance(valor, BaseException):
            return f"{type(valor).__name__}: {valor}"
        return str(valor)
    except Exception:
        return "[objeto]"


def _enmascarar_valor(clave: str, valor: Any, profundidad: int, estricto: bool = False) -> Any:
    numero = isinstance(valor, (int, float)) and not isinstance(valor, bool)
    if _CLAVES_SECRETAS.search(clave) and not numero and valor is not None and not isinstance(valor, bool):
        return "[secreto]"
    if _CLAVES_SENSIBLES.match(clave) and valor is not None and not isinstance(valor, bool):
        return valor if isinstance(valor, (str, list, tuple, dict, set, frozenset)) and not valor else "[oculto]"
    if numero and _CLAVES_NUMERICAS_SEGURAS.search(clave):
        return valor
    return enmascarar_dict(valor, profundidad + 1, estricto=estricto)
