from __future__ import annotations

import hashlib
import json
import re
from email import policy
from email.parser import BytesParser
from email.utils import getaddresses, parseaddr, parsedate_to_datetime
from pathlib import Path

from radicacion.p1_recepcion.correo import elegir_cuerpo
from radicacion.texto import reparar_codificacion

EXTRACTO = 180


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
    plano, html_cuerpo = (mensaje.get_body(preferencelist=(t,)) for t in ("plain", "html"))
    cuerpo = elegir_cuerpo(*(reparar_codificacion(p.get_content()) if p is not None else None
                             for p in (plano, html_cuerpo)))[0]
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
