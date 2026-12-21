from __future__ import annotations

import io
import re
import struct
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email import policy
from email.message import EmailMessage, Message
from email.parser import BytesParser
from email.utils import format_datetime, parseaddr

from radicacion.dominio.modelos import AutenticacionRemitente
from radicacion.p1_recepcion.autenticacion import autenticacion_del_remitente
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
    autenticacion: AutenticacionRemitente | None = None
    adjuntos: list[AdjuntoCorreo] = field(default_factory=list)
    incrustados: list[tuple[str, CorreoParseado]] = field(default_factory=list)
    omitidos: list[tuple[str, str]] = field(default_factory=list)
    texto_plano_omitido: str | None = None
    respuesta_automatica: str | None = None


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
    parte_texto = msg.get_body(preferencelist=("plain",))
    html = _html(msg)
    cuerpo, omitido = elegir_cuerpo(_texto_parte(parte_texto) if parte_texto is not None else None, html)
    return CorreoParseado(
        remitente=direccion or None,
        remitente_nombre=nombre_visible(nombre, direccion),
        asunto=reparar_codificacion(str(msg.get("Subject", "") or "")),
        cuerpo=cuerpo,
        cuerpo_html=html,
        texto_plano_omitido=omitido,
        respuesta_automatica=respuesta_automatica(msg, direccion),
        fecha=str(msg.get("Date")) if msg.get("Date") else None,
        autenticacion=autenticacion_del_remitente(msg),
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


_PROPORCION_MINIMA = 0.5
TIEMPO_HTML_CUERPO_S = 60.0
_URL = re.compile(r"<?\b(?:https?|mailto):[^\s<>]*>?", re.IGNORECASE)
_PALABRA = re.compile(r"[^\W\d_]{3,}")
_RELLENO = re.compile(
    r"visor\b.{0,40}\bhtml|compatible con html|requiere.{0,40}\bhtml|\bhtml\b.{0,30}\b(?:viewer|required|requires)"
    r"|(?:view|open|ver|abrir)\b.{0,40}\b(?:browser|navegador)"
    r"|(?:correo|mensaje|notificaci[oó]n)\s+(?:electr[oó]nic[oa]\s+)?certificad[oa]",
    re.IGNORECASE | re.DOTALL)
_PRECEDENCIA_AUTOMATICA = frozenset({"bulk", "auto_reply", "junk"})
_REMITENTES_DE_SISTEMA = frozenset({"postmaster", "mailer-daemon"})
_NEGATIVOS = frozenset({"", "no", "false"})


def _palabras(texto: str) -> int:
    return len(_PALABRA.findall(_URL.sub(" ", texto)))


def _visible(html: str) -> str:
    from radicacion.seguridad.archivos import MAX_MARCADO_EN_LINEA

    if len(html) <= MAX_MARCADO_EN_LINEA:
        return html_a_texto(html)
    from radicacion.p1_recepcion.formatos import aislamiento

    try:
        return aislamiento.ejecutar_acotado(html_a_texto, html, tiempo_maximo=TIEMPO_HTML_CUERPO_S)
    except (aislamiento.LimiteExcedido, MemoryError):
        return ""


def elegir_cuerpo(plano: str | None, html: str | None) -> tuple[str, str | None]:
    plano = (plano or "").replace("\r\n", "\n").strip()
    visible = _visible(html).replace("\r\n", "\n").strip() if html else ""
    if not visible:
        return plano, None
    palabras_plano, palabras_html = _palabras(plano), _palabras(visible)
    # Algunos remitentes ponen en la parte de texto solo un relleno («use un visor HTML», un aviso de entrega).
    pobre = palabras_plano < _PROPORCION_MINIMA * palabras_html or bool(_RELLENO.search(plano))
    if not plano or (pobre and palabras_html > palabras_plano):
        return visible, plano or None
    return plano, None


def respuesta_automatica(msg: Message, direccion: str | None = None) -> str | None:
    if _encabezado(msg, "Auto-Submitted").split(";")[0].strip().lower() not in _NEGATIVOS:
        return "auto_submitted"
    if _encabezado(msg, "X-Auto-Response-Suppress"):
        return "x_auto_response_suppress"
    if _encabezado(msg, "Precedence").lower() in _PRECEDENCIA_AUTOMATICA:
        return "precedence"
    if any(_encabezado(msg, h).lower() not in _NEGATIVOS for h in ("X-Autoreply", "X-Autorespond")):
        return "x_autoreply"
    if msg.get_content_type() == "multipart/report":
        return "informe_de_entrega"
    if (direccion or "").rpartition("@")[0].strip().lower() in _REMITENTES_DE_SISTEMA:
        return "remitente_de_sistema"
    return None


def _encabezado(msg: Message, nombre: str) -> str:
    return str(msg.get(nombre, "") or "").strip()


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
    ...


def parsear_msg(contenido: bytes) -> CorreoParseado:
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
    cuerpo, omitido = elegir_cuerpo(_valor(ole, raiz, "1000"), html_crudo or None)
    correo = CorreoParseado(
        remitente=_valor(ole, raiz, "0C1F") or _valor(ole, raiz, "5D01") or _valor(ole, raiz, "0065") or None,
        remitente_nombre=nombre_visible(_valor(ole, raiz, "0C1A") or _valor(ole, raiz, "0042"), None),
        asunto=_valor(ole, raiz, "0037"),
        cuerpo=cuerpo,
        fecha=_fecha(ole, raiz, nivel),
        cuerpo_html=html_crudo or None,
        texto_plano_omitido=omitido,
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
