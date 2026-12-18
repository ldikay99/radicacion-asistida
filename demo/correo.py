from __future__ import annotations

import hashlib
import html
import json
import re
from email import policy
from email.parser import BytesParser
from email.utils import getaddresses, parseaddr, parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path

from radicacion.texto import reparar_codificacion

_BLOQUES = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "table", "blockquote", "hr"}
EXTRACTO = 180


class _Texto(HTMLParser):
    """HTML → texto visible, con saltos de línea en los bloques y sin scripts ni estilos."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.partes: list[str] = []
        self._oculto = 0

    def _salto(self, forzado: bool = False) -> None:
        """Un salto por bloque: abrir y cerrar bloques seguidos no deja líneas vacías; <br> siempre salta."""
        if forzado or (self.partes and not "".join(self.partes[-2:]).endswith("\n")):
            self.partes.append("\n")

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head", "title"):
            self._oculto += 1
        elif tag in _BLOQUES:
            self._salto(forzado=tag == "br")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head", "title"):
            self._oculto = max(0, self._oculto - 1)
        elif tag in _BLOQUES and tag != "br":
            self._salto()

    def handle_data(self, data):
        if not self._oculto:
            self.partes.append(data)


def html_a_texto(contenido: str) -> str:
    lector = _Texto()
    lector.feed(contenido)
    texto = html.unescape("".join(lector.partes)).replace("\xa0", " ")
    texto = re.sub(r"[ \t]+", " ", texto)
    texto = re.sub(r" *\n *", "\n", texto)
    return re.sub(r"\n{3,}", "\n\n", texto).strip()


def _direccion(valor: str | None) -> dict:
    nombre, correo = parseaddr(reparar_codificacion(valor or ""))
    return {"nombre": nombre or correo, "correo": correo}


def adjuntos(ruta: Path) -> list[tuple[str, bytes, str]]:
    with ruta.open("rb") as archivo:
        mensaje = BytesParser(policy=policy.default).parse(archivo)
    return [(adjunto.get_filename() or "adjunto", adjunto.get_payload(decode=True) or b"", adjunto.get_content_type())
            for adjunto in mensaje.iter_attachments()]


def leer(ruta: Path) -> dict:
    """Cabeceras, cuerpo de texto y adjuntos de un .eml; para un .json del formulario web, sus datos equivalentes."""
    if ruta.suffix.lower() == ".json":
        datos = json.loads(ruta.read_text(encoding="utf-8"))
        adjuntos = []
        for relativa in datos.get("anexos", []):
            archivo = ruta.parent / relativa
            if archivo.is_file():
                adjuntos.append({"nombre": archivo.name, "tipo": _tipo_por_nombre(archivo.name),
                                 "tamano_bytes": archivo.stat().st_size})
        campos = datos.get("campos") or {}
        cuerpo = datos.get("cuerpo") or campos.get("descripcion") or "\n".join(f"{k}: {v}" for k, v in campos.items())
        return {"formato": "formulario", "de": _direccion(datos.get("remitente")), "para": [], "cc": [],
                "fecha": datos.get("recibido_en"), "asunto": datos.get("asunto") or "", "cuerpo": cuerpo,
                "tiene_html": False, "adjuntos": adjuntos}
    mensaje = BytesParser(policy=policy.default).parsebytes(ruta.read_bytes())
    cuerpo, tiene_html = "", False
    parte = mensaje.get_body(preferencelist=("plain", "html"))
    if parte is not None:
        contenido = reparar_codificacion(parte.get_content())
        if parte.get_content_type() == "text/html":
            cuerpo = html_a_texto(contenido)
        else:
            cuerpo = contenido.replace("\r\n", "\n").strip()
    tiene_html = any(p.get_content_type() == "text/html" for p in mensaje.walk())
    adjuntos = []
    for adjunto in mensaje.iter_attachments():
        contenido = adjunto.get_payload(decode=True) or b""
        adjuntos.append({"nombre": reparar_codificacion(adjunto.get_filename() or "adjunto"), "tipo": adjunto.get_content_type(),
                         "tamano_bytes": len(contenido)})
    try:
        fecha = parsedate_to_datetime(str(mensaje["Date"])).isoformat() if mensaje["Date"] else None
    except (TypeError, ValueError):
        fecha = str(mensaje["Date"])
    return {"formato": "correo", "de": _direccion(str(mensaje["From"] or "")),
            "para": [{"nombre": n or c, "correo": c} for n, c in getaddresses([str(mensaje["To"] or "")]) if c],
            "cc": [{"nombre": n or c, "correo": c} for n, c in getaddresses([str(mensaje["Cc"] or "")]) if c],
            "fecha": fecha, "asunto": reparar_codificacion(str(mensaje["Subject"] or "")), "cuerpo": cuerpo, "tiene_html": tiene_html,
            "adjuntos": adjuntos}


def huella(ruta: Path) -> str:
    """Identifica el mensaje: el mismo correo en dos buzones, o entregado dos veces, da la misma huella."""
    contenido = ruta.read_bytes()
    cabeceras = BytesParser(policy=policy.compat32).parsebytes(contenido, headersonly=True)
    propia = "".join(str(cabeceras["Message-ID"] or "").split())
    datos = "\n".join((propia, parseaddr(str(cabeceras["From"] or ""))[1].lower(), str(cabeceras["Date"] or "").strip()))
    return hashlib.sha256(datos.encode("utf-8", "replace") if propia else contenido).hexdigest()


def extracto(texto: str, largo: int = EXTRACTO) -> str:
    plano = re.sub(r"\s+", " ", texto or "").strip()
    return plano if len(plano) <= largo else plano[:largo].rsplit(" ", 1)[0] + "…"


def _tipo_por_nombre(nombre: str) -> str:
    import mimetypes
    return mimetypes.guess_type(nombre)[0] or "application/octet-stream"
