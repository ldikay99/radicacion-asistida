"""Correos reenviados: encabezados de los mensajes anteriores dentro del cuerpo y remitente original."""
from __future__ import annotations

import re
from dataclasses import dataclass

from radicacion.campos.contacto import es_dominio_propio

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
    """Cadena de mensajes del cuerpo, del más reciente al más antiguo."""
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
