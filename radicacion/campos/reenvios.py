from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, tzinfo
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

from radicacion.campos.contacto import es_dominio_propio
from radicacion.texto import plegar

_CORREO = r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,}"
_MARCA = r"[ \t>*_]*"
_DE = re.compile(
    rf"^{_MARCA}(?:De|From|Desde){_MARCA}:{_MARCA}[ \t]*"
    rf"(?:(?P<nombre>[^\n<\[]*?)[ \t]*[<\[](?:mailto:)?(?P<correo>{_CORREO})[>\]]|(?P<solo>{_CORREO}))[^\n]*$",
    re.IGNORECASE | re.MULTILINE)
_FECHA = re.compile(rf"^{_MARCA}(?:Enviado(?:\s+el)?|Sent|Fecha|Date|Fecha de env[ií]o){_MARCA}:", re.IGNORECASE | re.MULTILINE)
_RESPUESTA = re.compile(
    rf"^{_MARCA}(?:El|On)\s[^\n]{{3,120}}?,\s*(?P<nombre>[^\n<(,]*?)\s*\(?<(?P<correo>{_CORREO})>\)?\s*"
    r"(?:escribi[oó]|wrote)\s*:", re.IGNORECASE | re.MULTILINE)
_LINEAS_HASTA_FECHA = 3


@dataclass(frozen=True)
class Encabezado:
    """Remitente de un mensaje anterior de la cadena. `cita` es la línea literal del texto."""
    nombre: str | None
    correo: str
    cita: str
    inicio: int

    @property
    def interno(self) -> bool:
        return es_dominio_propio(self.correo)


def encabezados(texto: str) -> list[Encabezado]:
    """Remitentes de los mensajes reenviados o respondidos, en el orden del texto (del más reciente al más antiguo)."""
    salida: list[Encabezado] = []
    for m in _DE.finditer(texto or ""):
        siguientes = texto[m.end():].split("\n", _LINEAS_HASTA_FECHA + 1)[1:_LINEAS_HASTA_FECHA + 1]
        if not any(_FECHA.match(linea) for linea in siguientes):
            continue
        correo = (m.group("correo") or m.group("solo")).lower()
        salida.append(Encabezado(_nombre(m.group("nombre")), correo, m.group(0).strip(), m.start()))
    for m in _RESPUESTA.finditer(texto or ""):
        salida.append(Encabezado(_nombre(m.group("nombre")), m.group("correo").lower(), m.group(0).strip(), m.start()))
    return sorted(salida, key=lambda e: e.inicio)


def remitente_original(texto: str, canal: str | None) -> Encabezado | None:
    if canal and not es_dominio_propio(canal):
        return None
    return next((e for e in encabezados(texto) if not e.interno), None)


def _nombre(texto: str | None) -> str | None:
    limpio = re.sub(r"\s+", " ", (texto or "").strip().strip("\"'*_ "))
    return limpio or None


_CAMPO_ENCABEZADO = re.compile(
    rf"^{_MARCA}(?P<clave>Enviado(?:\s+el)?|Sent|Fecha|Date|Para|To|CC|Cc|Asunto|Subject){_MARCA}:\s*(?P<valor>.*)$",
    re.IGNORECASE)
_CLAVES = {"enviado": "Fecha", "enviado el": "Fecha", "sent": "Fecha", "fecha": "Fecha", "date": "Fecha",
           "para": "Para", "to": "Para", "cc": "CC", "asunto": "Asunto", "subject": "Asunto"}


def mensajes(texto: str) -> list[dict[str, str]]:
    salida: list[dict[str, str]] = []
    for e in encabezados(texto or ""):
        mensaje = {"De": f"{e.nombre} <{e.correo}>" if e.nombre else e.correo}
        for linea in texto[e.inicio:].split("\n")[1:8]:
            m = _CAMPO_ENCABEZADO.match(linea)
            if not m:
                if linea.strip():
                    break
                continue
            clave = _CLAVES.get(" ".join(m.group("clave").lower().split()))
            if clave and clave not in mensaje:
                mensaje[clave] = " ".join(m.group("valor").split())[:200]
        salida.append(mensaje)
    return salida


IA_PQRD = "ia_pqrd"
BUZON_INTERNO = "buzon_interno"
_AVISO_IA = re.compile(r"(?:CORREO|REENV[IÍ]O)\s+ELECTR[OÓ]NICO\s+AUTOM[AÁ]TICO\s+CON\s+IA", re.IGNORECASE)
_ASUNTO_REENVIO = re.compile(r"^\s*(?:(?:re|res)\s*:\s*)*(?:rv|fw|fwd|tr|enc|reenv[ií]o)\s*(?:\[\d+\])?\s*:", re.IGNORECASE)
_LARGO_AVISO = 3000


@dataclass(frozen=True)
class Traslado:
    origen: str
    remitente: str
    asunto: str
    fecha: datetime | None


def traslado(remitente: str | None, asunto: str | None, cuerpo: str | None) -> Traslado | None:
    if not remitente or not es_dominio_propio(remitente):
        return None
    texto = cuerpo or ""
    automatico = bool(_AVISO_IA.search(texto[:_LARGO_AVISO]))
    if not automatico and not _ASUNTO_REENVIO.match(asunto or ""):
        return None
    for mensaje in mensajes(texto):
        correo = mensaje["De"].rpartition("<")[2].rstrip(">").strip().lower()
        if es_dominio_propio(correo):
            continue
        # El reenvío automático cita la hora en UTC sin decirlo (medido contra los originales del buzón).
        return Traslado(IA_PQRD if automatico else BUZON_INTERNO, correo, mensaje.get("Asunto") or asunto or "",
                        fecha_de_encabezado(mensaje.get("Fecha"), UTC if automatico else _ZONA))
    return None


_ZONA = ZoneInfo("America/Bogota")
_MESES = {"ene": 1, "jan": 1, "feb": 2, "mar": 3, "abr": 4, "apr": 4, "may": 5, "jun": 6, "jul": 7, "ago": 8,
          "aug": 8, "sep": 9, "set": 9, "oct": 10, "nov": 11, "dic": 12, "dec": 12}
_ZONA_NUMERICA = re.compile(r"\d:\d{2}(?::\d{2})?\s+[+-]\d{4}\s*(?:\([A-Za-z ]+\))?\s*$")
_HORA = re.compile(r"\b(?P<h>\d{1,2}):(?P<m>\d{2})(?::\d{2})?\s*(?P<p>[ap])?\.?\s*m?\.?(?![a-z])")
_NUMERICA = re.compile(r"\b(?P<a>\d{1,4})[/.-](?P<b>\d{1,2})[/.-](?P<c>\d{2,4})\b")
_TEXTUAL = re.compile(r"\b(?:(?P<d1>\d{1,2})\s+(?:de\s+)?(?P<m1>[a-z]{3,})\.?(?:\s+de)?,?\s+(?P<a1>\d{4})"
                      r"|(?P<m2>[a-z]{3,})\.?\s+(?P<d2>\d{1,2}),?\s+(?P<a2>\d{4}))\b")


def fecha_de_encabezado(valor: str | None, zona: tzinfo | None = None) -> datetime | None:
    if not valor:
        return None
    if _ZONA_NUMERICA.search(valor):
        try:
            return parsedate_to_datetime(valor)
        except (TypeError, ValueError, IndexError):
            pass
    texto = plegar(valor)
    hora = _HORA.search(texto)
    # Sin hora no se puede comparar con la tolerancia de minutos del traslado.
    dia = _dia(texto[:hora.start()] + " " + texto[hora.end():]) if hora else None
    if dia is None:
        return None
    h, m = int(hora.group("h")), int(hora.group("m"))
    if hora.group("p") == "p" and h < 12:
        h += 12
    elif hora.group("p") == "a" and h == 12:
        h = 0
    try:
        return datetime(*dia, h, m, tzinfo=zona or _ZONA)
    except ValueError:
        return None


def _dia(texto: str) -> tuple[int, int, int] | None:
    t = _TEXTUAL.search(texto)
    if t:
        mes = _MESES.get((t.group("m1") or t.group("m2"))[:3])
        if mes:
            return int(t.group("a1") or t.group("a2")), mes, int(t.group("d1") or t.group("d2"))
    n = _NUMERICA.search(texto)
    if not n:
        return None
    a, b, c = (int(n.group(x)) for x in "abc")
    if a > 31:
        return a, b, c
    return (c + 2000 if c < 100 else c), b, a
