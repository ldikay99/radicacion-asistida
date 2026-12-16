"""Lectura de mensajes de correo."""
from __future__ import annotations

import io
import struct
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email import policy
from email.message import EmailMessage, Message
from email.parser import BytesParser
from email.utils import format_datetime, parseaddr

from radicacion.p1_recepcion.formatos.html import html_a_texto
from radicacion.texto import reparar_codificacion


@dataclass
class AdjuntoCorreo:
    nombre: str
    contenido: bytes
    tipo_mime_declarado: str | None = None


@dataclass
class CorreoParseado:
    remitente: str | None
    asunto: str
    cuerpo: str
    fecha: str | None
    cuerpo_html: str | None = None
    remitente_nombre: str | None = None
    adjuntos: list[AdjuntoCorreo] = field(default_factory=list)
    incrustados: list[tuple[str, CorreoParseado]] = field(default_factory=list)
    omitidos: list[tuple[str, str]] = field(default_factory=list)


MAX_PROFUNDIDAD_MIME = 50


class CorreoNoProcesable(ValueError):
    """El mensaje no se puede procesar de forma segura; `motivo` es el código con el que pasa a revisión."""

    def __init__(self, motivo: str) -> None:
        super().__init__(motivo)
        self.motivo = motivo


def parsear_correo(contenido: bytes, max_profundidad: int = MAX_PROFUNDIDAD_MIME) -> CorreoParseado:
    """Extrae remitente, asunto, cuerpo y adjuntos (un nivel) de un mensaje RFC 822."""
    try:
        msg: EmailMessage = BytesParser(policy=policy.default).parsebytes(contenido)  # type: ignore[assignment]
    except RecursionError as e:
        raise CorreoNoProcesable("mime_demasiado_profundo") from e
    if _profundidad_excede(msg, max_profundidad):
        raise CorreoNoProcesable("mime_demasiado_profundo")
    nombre, direccion = parseaddr(str(msg.get("From", "")))
    return CorreoParseado(
        remitente=direccion or None,
        remitente_nombre=nombre_visible(nombre, direccion),
        asunto=reparar_codificacion(str(msg.get("Subject", "") or "")),
        cuerpo=_cuerpo(msg),
        cuerpo_html=_html(msg),
        fecha=str(msg.get("Date")) if msg.get("Date") else None,
        adjuntos=_adjuntos(msg),
    )


def nombre_visible(nombre: str | None, direccion: str | None) -> str | None:
    """Nombre del encabezado From en una línea, sin comillas; None si está vacío o es la misma dirección."""
    limpio = " ".join(reparar_codificacion(nombre or "").split()).strip("\"' ")[:120]
    return limpio if limpio and limpio.lower() != (direccion or "").lower() else None


def _profundidad_excede(msg: Message, maximo: int) -> bool:
    """Alguna parte está anidada a más de `maximo` niveles (recorrido iterativo, sin recursión)."""
    pila = [(msg, 1)]
    while pila:
        parte, nivel = pila.pop()
        if nivel > maximo:
            return True
        carga = parte.get_payload()
        if isinstance(carga, list):
            pila.extend((hija, nivel + 1) for hija in carga if isinstance(hija, Message))
    return False


def _cuerpo(msg: EmailMessage) -> str:
    parte = msg.get_body(preferencelist=("plain", "html"))
    if parte is None:
        return ""
    texto = _texto_parte(parte)
    if parte.get_content_subtype() == "html":
        texto = html_a_texto(texto)
    return texto.replace("\r\n", "\n").strip()


def _html(msg: EmailMessage) -> str | None:
    parte = msg.get_body(preferencelist=("html",))
    return _texto_parte(parte) if parte is not None else None


def _texto_parte(parte: EmailMessage) -> str:
    try:
        contenido = parte.get_content()
    except (LookupError, ValueError):
        contenido = parte.get_payload(decode=True) or b""
    texto = contenido if isinstance(contenido, str) else bytes(contenido).decode("utf-8", errors="replace")
    return reparar_codificacion(texto)


def _partes_adjuntas(msg: EmailMessage) -> list[EmailMessage]:
    """Toda parte hoja que no es el cuerpo elegido, a cualquier profundidad de multipart (orden del mensaje)."""
    cuerpos = {id(p) for p in (msg.get_body(preferencelist=("plain",)), msg.get_body(preferencelist=("html",)))
               if p is not None}
    hojas: list[EmailMessage] = []
    pila: list[EmailMessage] = [msg]
    while pila:
        parte = pila.pop()
        if parte.get_content_type() != "message/rfc822" and parte.is_multipart():
            pila.extend(reversed(list(parte.iter_parts())))
        elif id(parte) not in cuerpos:
            hojas.append(parte)
    return hojas


def _adjuntos(msg: EmailMessage) -> list[AdjuntoCorreo]:
    adjuntos: list[AdjuntoCorreo] = []
    for i, parte in enumerate(_partes_adjuntas(msg), start=1):
        nombre = reparar_codificacion(parte.get_filename() or "") or f"adjunto_{i}"
        if parte.get_content_type() == "message/rfc822":
            contenido = _bytes_mensaje_adjunto(parte)
        else:
            contenido = parte.get_payload(decode=True) or b""
        adjuntos.append(AdjuntoCorreo(nombre=nombre, contenido=contenido,
                                      tipo_mime_declarado=parte.get_content_type()))
    return adjuntos


def _bytes_mensaje_adjunto(parte: EmailMessage) -> bytes:
    interno = parte.get_payload()
    if isinstance(interno, list) and interno:
        return interno[0].as_bytes(policy=policy.default.clone(refold_source="none"))
    return parte.get_payload(decode=True) or b""


_PROPIEDADES = "__properties_version1.0"
_ADJUNTO = "__attach_version1.0_#"
_MENSAJE_INCRUSTADO = "__substg1.0_3701000D"
_CABECERA_PROPIEDADES = {0: 32, 1: 24}
_METODO_ADJUNTO = 0x37050003
_FECHA_ENVIO = 0x00390040
_MAX_INCRUSTADOS = 10


class MensajeDanado(ValueError):
    """El MSG no tiene la estructura OLE esperada."""


def parsear_msg(contenido: bytes) -> CorreoParseado:
    """Remitente, asunto, cuerpo (texto o HTML), fecha, adjuntos por valor y mensajes incrustados."""
    import olefile

    try:
        ole = olefile.OleFileIO(io.BytesIO(contenido))
    except Exception as e:  # noqa: BLE001 - olefile lanza tipos variados ante un OLE dañado
        raise MensajeDanado("msg_danado") from e
    with ole:
        if not ole.exists(_PROPIEDADES):
            raise MensajeDanado("msg_sin_propiedades")
        return _mensaje(ole, [], 0)


def _mensaje(ole, raiz: list[str], nivel: int) -> CorreoParseado:
    html_crudo = _valor(ole, raiz, "1013")
    cuerpo = _valor(ole, raiz, "1000") or (html_a_texto(html_crudo) if html_crudo else "")
    correo = CorreoParseado(
        remitente=_valor(ole, raiz, "0C1F") or _valor(ole, raiz, "5D01") or _valor(ole, raiz, "0065") or None,
        remitente_nombre=nombre_visible(_valor(ole, raiz, "0C1A") or _valor(ole, raiz, "0042"), None),
        asunto=_valor(ole, raiz, "0037"),
        cuerpo=cuerpo.replace("\r\n", "\n").strip(),
        fecha=_fecha(ole, raiz, nivel),
        cuerpo_html=html_crudo or None,
    )
    almacenes = sorted({e[len(raiz)] for e in ole.listdir(streams=True, storages=True)
                        if len(e) > len(raiz) and e[:len(raiz)] == raiz and e[len(raiz)].startswith(_ADJUNTO)})
    for i, almacen in enumerate(almacenes, start=1):
        ruta = [*raiz, almacen]
        nombre = _valor(ole, ruta, "3707") or _valor(ole, ruta, "3704") or _valor(ole, ruta, "3001") or f"adjunto_{i}"
        metodo = _propiedad_entera(ole, ruta, _METODO_ADJUNTO, 8)
        if metodo == 5 and ole.exists("/".join([*ruta, _MENSAJE_INCRUSTADO])):
            if nivel + 1 > _MAX_INCRUSTADOS:
                correo.omitidos.append((nombre, "profundidad_de_contenedores"))
            else:
                correo.incrustados.append((nombre, _mensaje(ole, [*ruta, _MENSAJE_INCRUSTADO], nivel + 1)))
        elif metodo == 6:
            correo.omitidos.append((nombre, "objeto_ole_incrustado"))
        elif ole.exists("/".join([*ruta, "__substg1.0_37010102"])):
            datos = ole.openstream("/".join([*ruta, "__substg1.0_37010102"])).read()
            correo.adjuntos.append(AdjuntoCorreo(nombre, datos, _valor(ole, ruta, "370E") or None))
        else:
            correo.omitidos.append((nombre, "adjunto_por_referencia"))
    return correo


def _valor(ole, raiz: list[str], identificador: str) -> str:
    """Propiedad de cadena: Unicode (001F), ANSI (001E) o binaria (0102, p. ej. el HTML)."""
    for tipo, codificacion in (("001F", "utf-16-le"), ("001E", "cp1252"), ("0102", "utf-8")):
        ruta = "/".join([*raiz, f"__substg1.0_{identificador}{tipo}"])
        if ole.exists(ruta):
            return reparar_codificacion(
                ole.openstream(ruta).read().decode(codificacion, errors="replace").rstrip("\x00"))
    return ""


def _propiedades(ole, raiz: list[str], cabecera: int):
    ruta = "/".join([*raiz, _PROPIEDADES])
    if not ole.exists(ruta):
        return
    datos = ole.openstream(ruta).read()
    for inicio in range(cabecera, len(datos) - 15, 16):
        etiqueta, _, valor = struct.unpack_from("<IIQ", datos, inicio)
        yield etiqueta, valor


def _propiedad_entera(ole, raiz: list[str], etiqueta: int, cabecera: int) -> int | None:
    for actual, valor in _propiedades(ole, raiz, cabecera):
        if actual == etiqueta:
            return valor & 0xFFFFFFFF
    return None


def _fecha(ole, raiz: list[str], nivel: int) -> str | None:
    for actual, valor in _propiedades(ole, raiz, _CABECERA_PROPIEDADES[min(nivel, 1)]):
        if actual == _FECHA_ENVIO and valor:
            try:
                return format_datetime(datetime(1601, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=valor // 10))
            except (OverflowError, ValueError):
                return None
    return None
