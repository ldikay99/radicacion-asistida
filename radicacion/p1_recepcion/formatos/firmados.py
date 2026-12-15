"""Contenedores firmados CAdES (P7M "attached", P7S) con `asn1crypto` (MIT)."""
from __future__ import annotations

import base64
import binascii
import hashlib
import re
import time

from radicacion.p1_recepcion.formatos.base import (
    Aviso,
    Contexto,
    Danado,
    DocumentoExtraido,
    Estado,
    Excedido,
    Formato,
    NoSoportado,
    Protegido,
    SinContenido,
)

MIME_P7M = "application/pkcs7-mime"
MAX_CAPAS = 5
_OID_SIGNED_DATA = bytes.fromhex("06092a864886f70d010702")
_OID_ENVELOPED_DATA = bytes.fromhex("06092a864886f70d010703")
_PEM = re.compile(rb"-----BEGIN (?:PKCS7|CMS|PKCS #7 SIGNED DATA)-----(.+?)-----END [A-Z #0-9]+-----", re.DOTALL)
_BASE64 = re.compile(rb"^[A-Za-z0-9+/=\s]+$")
_SUFIJOS = (".p7m", ".p7s", ".p7b")


def a_der(contenido: bytes) -> bytes | None:
    """Bytes DER de un CMS en DER, PEM o base64 sin cabecera; None si no lo parece."""
    if es_cms_der(contenido):
        return contenido
    texto = contenido.strip()
    pem = _PEM.search(texto)
    candidato = pem.group(1) if pem else (texto if texto[:4096] and _BASE64.match(texto[:4096]) else None)
    if candidato is None:
        return None
    try:
        der = base64.b64decode(b"".join(candidato.split()), validate=True)
    except (binascii.Error, ValueError):
        return None
    return der if es_cms_der(der) else None


def es_cms_der(contenido: bytes) -> bool:
    cabecera = contenido[:64]
    return cabecera[:1] == b"\x30" and (_OID_SIGNED_DATA in cabecera or _OID_ENVELOPED_DATA in cabecera)


def capa(der: bytes):
    """(SignedData, contenido encapsulado o None si la firma es desacoplada) de un CMS en DER."""
    from asn1crypto import cms

    info = cms.ContentInfo.load(der)
    tipo = info["content_type"].native
    if tipo == "enveloped_data":
        raise Protegido("cms_cifrado")
    if tipo != "signed_data":
        raise NoSoportado(f"cms_{tipo}")
    firmado = info["content"]
    interno = firmado["encap_content_info"]["content"]
    if interno is None or interno.native is None:
        return firmado, None
    return firmado, interno.native if isinstance(interno.native, bytes) else interno.contents


def desenvolver(contenido: bytes) -> tuple[bytes, int]:
    """Contenido firmado y número de firmantes acumulado en todas las capas."""
    datos, firmantes = contenido, 0
    for _ in range(MAX_CAPAS):
        der = a_der(datos)
        if der is None:
            return datos, firmantes
        try:
            firmado, interno = capa(der)
            firmantes += len(firmado["signer_infos"])
        except (ValueError, TypeError, KeyError) as e:
            recuperado = _tallar_pdf(der)
            if recuperado is None:
                raise Danado("cms_danado") from e
            return recuperado, firmantes
        if interno is None:
            raise SinContenido("firma_desacoplada_sin_contenido")
        datos = interno
    if a_der(datos) is not None:
        raise Excedido("capas_de_firma")
    return datos, firmantes


def _tallar_pdf(datos: bytes) -> bytes | None:
    inicio, fin = datos.find(b"%PDF-"), datos.rfind(b"%%EOF")
    return datos[inicio:fin + 5] if 0 <= inicio < fin else None


def extraer_p7m(contenido: bytes, ctx: Contexto) -> DocumentoExtraido:
    from radicacion.p1_recepcion.formatos.despacho import extraer
    from radicacion.seguridad import detectar_mime, validar_anexo

    interno, _ = desenvolver(contenido)
    nombre = nombre_interno(ctx.nombre)
    bloqueantes = [h.codigo for h in validar_anexo(nombre, interno, ctx.cfg, validaciones=ctx.validaciones)
                   if h.severidad == "bloqueante"]
    if bloqueantes:
        return DocumentoExtraido(Estado.BLOQUEADO, ",".join(sorted(set(bloqueantes))))
    return extraer(interno, detectar_mime(interno, nombre), ctx.derivado(nombre=nombre))


def nombre_interno(nombre: str) -> str:
    base = nombre
    while base.lower().endswith(_SUFIJOS):
        base = base[:-4]
    return base or "documento_firmado"


def con_firma(contenido: bytes) -> bool:
    """CMS firmado (P7M o P7S) o PDF con firma."""
    return a_der(contenido) is not None or (b"%PDF-" in contenido[:1024] and b"/ByteRange" in contenido)


class FirmasDeHijos:
    """Firmas de los documentos de un contenedor."""

    def __init__(self, ctx: Contexto) -> None:
        self.ctx = ctx
        self.hijos: list[tuple[str, str, bytes]] = []

    def agregar(self, sufijo: str, nombre: str, datos: bytes, extraido: DocumentoExtraido) -> None:
        """Registra un documento del contenedor que pasó la validación (en el primer tramo de la lectura)."""
        if self.ctx.inicio and extraido.estado != Estado.BLOQUEADO and \
                extraido.motivo != "profundidad_de_contenedores":
            self.hijos.append((sufijo, nombre, datos))

    def avisos(self) -> list[Aviso]:
        from radicacion.p1_recepcion.formatos import firmas

        limite = time.monotonic() + self.ctx.cfg.firma_tiempo_maximo_s
        resumenes: dict[tuple[int, str], bytes] = {}

        def resumen(indice: int, algoritmo: str) -> bytes:
            if (indice, algoritmo) not in resumenes:
                resumenes[(indice, algoritmo)] = hashlib.new(algoritmo, self.hijos[indice][2]).digest()
            return resumenes[(indice, algoritmo)]

        avisos: list[Aviso] = []
        for sufijo, nombre, datos in self.hijos:
            if not con_firma(datos):
                continue
            restante = limite - time.monotonic()
            try:
                encontrados = (self._verificar(nombre, datos, resumen, restante) if restante > 0
                               else [Aviso(firmas.NO_VERIFICABLE, "tiempo_agotado")])
            except Exception as e:  # noqa: BLE001 - una firma que no se pudo verificar no detiene la extracción
                encontrados = [Aviso(firmas.NO_VERIFICABLE, type(e).__name__)]
            avisos += [Aviso(a.codigo, a.detalle, sufijo) for a in encontrados]
        return avisos

    def _verificar(self, nombre: str, datos: bytes, resumen, tiempo_s: float) -> list[Aviso]:
        from radicacion.p1_recepcion.formatos import firmas

        digests = firmas.digests_desacoplados(datos)
        pares = [(i, n) for i, (_, n, d) in enumerate(self.hijos) if a_der(d) is None]
        elegido = None if digests is None else firmas.documento_de_firma(nombre, digests, pares, resumen)
        if elegido is None:
            return firmas.verificar(datos, self.ctx.cfg, self.ctx.recepcion, tiempo_s=tiempo_s)
        sufijo, _, documento = self.hijos[elegido]
        return firmas.verificar(datos, self.ctx.cfg, self.ctx.recepcion, documento, f"entrada {sufijo}", tiempo_s)

FORMATOS = (Formato("p7m", frozenset({MIME_P7M}), extraer_p7m, paginado=True),)
