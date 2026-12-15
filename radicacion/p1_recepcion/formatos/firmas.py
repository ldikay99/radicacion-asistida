"""Verificación de firmas CMS."""
from __future__ import annotations

import hashlib
import hmac
import io
import os
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import TypeVar
from urllib.parse import urlsplit

import pikepdf
from asn1crypto import core
from asn1crypto import x509 as ax509
from cryptography import x509
from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.x509 import ocsp
from cryptography.x509.oid import AuthorityInformationAccessOID, ExtendedKeyUsageOID, ObjectIdentifier

from radicacion.config import Config
from radicacion.p1_recepcion.formatos.base import Aviso, ErrorFormato, Protegido
from radicacion.p1_recepcion.formatos.firmados import MAX_CAPAS, a_der, capa, nombre_interno

VALIDA = "firma_valida"
INTEGRA_SIN_CONFIANZA = "firma_integra_sin_confianza"
ALTERADA = "firma_alterada"
ALGORITMO_DEBIL = "firma_algoritmo_debil"
CERTIFICADO_VENCIDO = "firma_certificado_vencido"
CERTIFICADO_NO_APTO = "firma_certificado_no_apto"
CERTIFICADO_REVOCADO = "firma_certificado_revocado"
ANOMALA = "firma_anomala"
NO_VERIFICABLE = "firma_no_verificable"
COBERTURA_PARCIAL = "firma_cobertura_parcial"
HALLAZGOS = frozenset({ALTERADA, ALGORITMO_DEBIL, CERTIFICADO_REVOCADO, ANOMALA, COBERTURA_PARCIAL})

MAX_CADENA = 8
MAX_FIRMAS_PDF = 200
MAX_FIRMANTES = 200
MAX_CERTIFICADOS = 500
MAX_OBJETOS_PDF = 1_000_000
MAX_REVISIONES_PDF = 1000
MAX_DESCARGA = 10 * 1024 * 1024
TOLERANCIA_RELOJ = timedelta(minutes=5)
_CACHE_VIGENCIA_S = 3600.0
_CACHE_FALLA_S = 300.0
_CACHE_MAX = 256
_CACHE_MAX_BYTES = 32 * 1024 * 1024
_CACHE: OrderedDict[tuple, tuple[float, bytes | None, bytes]] = OrderedDict()
_CANDADO_CACHE = threading.Lock()
_HASHES: dict[str, type[hashes.HashAlgorithm]] = {
    "sha256": hashes.SHA256, "sha384": hashes.SHA384, "sha512": hashes.SHA512,
}
_DEBILES = frozenset({"md2", "md5", "sha1"})
_RESUMIBLES = frozenset({"md5", "sha1", *_HASHES})
_ESQUEMAS = {"rsassa_pkcs1v15": "rsa", "rsassa_pss": "rsa_pss", "ecdsa": "ecdsa"}
_USOS_DE_FIRMA = frozenset({
    ExtendedKeyUsageOID.EMAIL_PROTECTION, ExtendedKeyUsageOID.ANY_EXTENDED_KEY_USAGE,
    ObjectIdentifier("1.3.6.1.5.5.7.3.36"),        # documentSigning (RFC 9336)
    ObjectIdentifier("1.3.6.1.4.1.311.10.3.12"),
    ObjectIdentifier("1.2.840.113583.1.1.5"),
})
_RANGO_PDF = re.compile(rb"/ByteRange\s*\[\s*(\d{1,12})\s+(\d{1,12})\s+(\d{1,12})\s+(\d{1,12})\s*\]")
_FIN_REVISION_PDF = re.compile(rb"startxref\s+\d+\s*%%EOF")
_REFERENCIA_PDF = re.compile(rb"(?<![0-9])(\d{1,10})[\x00\t\n\f\r ]+(\d{1,5})[\x00\t\n\f\r ]+R(?![A-Za-z0-9])")
_OBJETO_PDF = re.compile(rb"(?<![0-9])(\d{1,10})[\x00\t\n\f\r ]+(\d{1,5})[\x00\t\n\f\r ]+obj(?![A-Za-z])")
_ERRORES_ESTRUCTURA = (ValueError, TypeError, KeyError)
_T = TypeVar("_T")


class _TiempoAgotado(Exception):
    """Se agotó el presupuesto de tiempo de la verificación."""


@dataclass(frozen=True)
class _Politica:
    momento: datetime
    raices: tuple[x509.Certificate, ...]
    revocacion: str
    crls: tuple[x509.CertificateRevocationList, ...]
    tiempo_revocacion_s: float
    antiguedad_ocsp_s: float
    limite: float

    def restante(self) -> float:
        return self.limite - time.monotonic()

    def vigilar(self) -> None:
        if self.restante() <= 0:
            raise _TiempoAgotado


@dataclass(frozen=True)
class _Firmante:
    aviso: Aviso
    certificado: x509.Certificate | None = None


class _Resumenes:
    """Digest del contenido firmado, calculado una sola vez por algoritmo."""

    def __init__(self, contenido: bytes) -> None:
        self.contenido = contenido
        self._calculados: dict[str, bytes] = {}

    def __call__(self, algoritmo: str) -> bytes:
        if algoritmo not in self._calculados:
            self._calculados[algoritmo] = hashlib.new(algoritmo, self.contenido).digest()
        return self._calculados[algoritmo]


def verificar(contenido: bytes, cfg: Config, recepcion: datetime | None = None, documento: bytes | None = None,
              documento_id: str = "", tiempo_s: float | None = None) -> list[Aviso]:
    """Avisos de firma de un P7M/P7S (por capas) o de un PDF firmado: uno por firmante."""
    politica = _politica(cfg, recepcion or datetime.now(UTC), cfg.firma_tiempo_maximo_s if tiempo_s is None
                         else tiempo_s)
    avisos: list[Aviso] = []
    datos = contenido
    try:
        for numero in range(1, MAX_CAPAS + 1):
            der = a_der(datos)
            if der is None:
                break
            prefijo = f"capa {numero}"
            try:
                firmado, interno = capa(der)
            except Protegido:
                return avisos
            except (ErrorFormato, *_ERRORES_ESTRUCTURA):
                return [*avisos, Aviso(ANOMALA, f"{prefijo}: estructura_danada")]
            if interno is None:
                if documento is None:
                    return [*avisos, Aviso(NO_VERIFICABLE, f"{prefijo}: documento_no_recibido")]
                prefijo = f"{prefijo} desacoplada de {documento_id}"
                return avisos + [f.aviso for f in _firmantes(firmado, documento, politica, prefijo)]
            avisos += [f.aviso for f in _firmantes(firmado, interno, politica, prefijo)]
            datos = interno
        if b"%PDF-" in datos[:1024]:
            avisos += _firmas_pdf(datos, politica)
    except _TiempoAgotado:
        avisos.append(Aviso(NO_VERIFICABLE, "tiempo_agotado"))
    return avisos


def digests_desacoplados(contenido: bytes) -> tuple[tuple[str, bytes], ...] | None:
    datos = contenido
    for _ in range(MAX_CAPAS):
        der = a_der(datos)
        if der is None:
            return None
        try:
            firmado, interno = capa(der)
            if interno is None:
                return tuple(d for d in (_digest_firmado(f) for f in list(firmado["signer_infos"])[:MAX_FIRMANTES])
                             if d is not None)
        except (ErrorFormato, *_ERRORES_ESTRUCTURA):
            return None
        datos = interno
    return None


def documento_de_firma(nombre_firma: str, digests: Sequence[tuple[str, bytes]], candidatos: Sequence[tuple[_T, str]],
                       resumen: Callable[[_T, str], bytes | None]) -> _T | None:
    base = nombre_interno(nombre_firma).lower()

    def mismo_nombre(nombre: str) -> bool:
        nombre = nombre.lower()
        return nombre == base or ("." not in base and nombre.rsplit(".", 1)[0] == base)

    por_nombre = [clave for clave, nombre in candidatos if mismo_nombre(nombre)]
    otros = [clave for clave, nombre in candidatos if not mismo_nombre(nombre)]
    for clave in (*por_nombre, *otros):
        if any(resumen(clave, algoritmo) == digest for algoritmo, digest in digests):
            return clave
    return por_nombre[0] if len(por_nombre) == 1 or (por_nombre and digests) else None


def _digest_firmado(firmante) -> tuple[str, bytes] | None:
    atributos = firmante["signed_attrs"]
    if isinstance(atributos, core.Void):
        return None
    algoritmo = firmante["digest_algorithm"]["algorithm"].native
    declarado = _atributo(atributos, "message_digest")
    return (algoritmo, declarado) if algoritmo in _RESUMIBLES and isinstance(declarado, bytes) else None


def _politica(cfg: Config, momento: datetime, tiempo_s: float) -> _Politica:
    if momento.tzinfo is None:
        momento = momento.replace(tzinfo=UTC)
    crls = _crls(_huellas(cfg.firma_crls)) if cfg.firma_revocacion != "desactivada" else ()
    return _Politica(momento, _raices(_huellas(cfg.firma_raices)), cfg.firma_revocacion, crls,
                     cfg.firma_timeout_revocacion_s, cfg.firma_antiguedad_maxima_ocsp_s, time.monotonic() + tiempo_s)


def _huellas(rutas: tuple[Path, ...]) -> tuple[tuple[Path, int], ...]:
    """Rutas con su fecha de modificación: un archivo reemplazado se vuelve a cargar."""
    return tuple((r, r.stat().st_mtime_ns) for r in rutas)


@lru_cache(maxsize=4)
def _raices(huellas: tuple[tuple[Path, int], ...]) -> tuple[x509.Certificate, ...]:
    certificados: list[x509.Certificate] = []
    for ruta, _ in huellas:
        datos = ruta.read_bytes()
        certificados += (x509.load_pem_x509_certificates(datos) if b"-----BEGIN" in datos
                         else [x509.load_der_x509_certificate(datos)])
    return tuple(certificados)


@lru_cache(maxsize=4)
def _crls(huellas: tuple[tuple[Path, int], ...]) -> tuple[x509.CertificateRevocationList, ...]:
    return tuple(_cargar_crl(ruta.read_bytes()) for ruta, _ in huellas)


def _cargar_crl(datos: bytes) -> x509.CertificateRevocationList:
    return x509.load_pem_x509_crl(datos) if b"-----BEGIN" in datos else x509.load_der_x509_crl(datos)


def _firmantes(firmado, contenido: bytes, politica: _Politica, prefijo: str) -> list[_Firmante]:
    try:
        firmantes = list(firmado["signer_infos"])
        tipo = firmado["encap_content_info"]["content_type"].native
        certificados = _certificados(firmado)
    except _ERRORES_ESTRUCTURA:
        return [_Firmante(Aviso(ANOMALA, f"{prefijo}: estructura_danada"))]
    if not firmantes:
        return [_Firmante(Aviso(ANOMALA, f"{prefijo}: sin_firmantes"))]
    if len(firmantes) > MAX_FIRMANTES:
        return [_Firmante(Aviso(NO_VERIFICABLE, f"{prefijo}: demasiados_firmantes={len(firmantes)}"))]
    if certificados is None:
        return [_Firmante(Aviso(NO_VERIFICABLE, f"{prefijo}: demasiados_certificados"))]
    resumenes = _Resumenes(contenido)
    resultado = []
    for i, firmante in enumerate(firmantes, start=1):
        certificado = None
        try:
            politica.vigilar()
            codigo, motivo, algoritmo, certificado = _firmante(firmante, resumenes, tipo, certificados, politica)
        except _TiempoAgotado:
            codigo, motivo, algoritmo = NO_VERIFICABLE, "tiempo_agotado", "?"
        except _ERRORES_ESTRUCTURA:
            codigo, motivo, algoritmo = ANOMALA, "estructura_danada", "?"
        resultado.append(_Firmante(Aviso(codigo, f"{prefijo} firmante {i}/{len(firmantes)}: {algoritmo}; {motivo}"),
                                   certificado))
    return resultado


def _certificados(firmado) -> list[tuple[object, x509.Certificate]] | None:
    """Certificados incluidos en la firma."""
    conjunto = firmado["certificates"]
    if isinstance(conjunto, core.Void):
        return []
    if len(conjunto) > MAX_CERTIFICADOS:
        return None
    certificados = []
    for opcion in conjunto:
        if opcion.name != "certificate":
            continue
        try:
            certificados.append((opcion.chosen, x509.load_der_x509_certificate(opcion.chosen.dump())))
        except ValueError:
            continue
    return certificados


def _firmante(firmante, resumenes: _Resumenes, tipo: str, certificados,
              politica: _Politica) -> tuple[str, str, str, x509.Certificate | None]:
    """(código, motivo, algoritmo, certificado del firmante si la firma es íntegra) de un firmante."""
    digest = firmante["digest_algorithm"]["algorithm"].native
    algoritmo_firma = firmante["signature_algorithm"]
    try:
        esquema = algoritmo_firma.signature_algo
    except ValueError:
        esquema = None
    hash_firma = _hash_declarado(algoritmo_firma) or digest
    nombre = f"{hash_firma}-{_ESQUEMAS.get(esquema, esquema)}" if esquema else digest
    atributos = firmante["signed_attrs"]
    con_atributos = not isinstance(atributos, core.Void)
    if con_atributos:
        declarado = _atributo(atributos, "message_digest")
        if not isinstance(declarado, bytes):
            return ANOMALA, "sin_digest", nombre, None
        if _atributo(atributos, "content_type") not in (None, tipo):
            return ALTERADA, "tipo_de_contenido", nombre, None
        if digest not in _RESUMIBLES:
            return ANOMALA, "algoritmo_no_soportado", nombre, None
        if len(declarado) != hashlib.new(digest).digest_size or not _protegido_coincide(atributos, firmante):
            return ANOMALA, "algoritmo_no_coincide", nombre, None
        if not hmac.compare_digest(resumenes(digest), declarado):
            return ALTERADA, "contenido", nombre, None
    mgf = _mgf(algoritmo_firma) if esquema == "rsassa_pss" else hash_firma
    debiles = sorted({digest, hash_firma, mgf} & _DEBILES)
    if debiles:
        return ALGORITMO_DEBIL, debiles[0], nombre, None
    if esquema not in _ESQUEMAS or not {digest, hash_firma, mgf} <= _HASHES.keys():
        return ANOMALA, "algoritmo_no_soportado", nombre, None
    certificado = _certificado_de(firmante["sid"], certificados)
    if certificado is None:
        return ANOMALA, "sin_certificado", nombre, None
    llave = certificado.public_key()
    if (esquema == "ecdsa") != isinstance(llave, ec.EllipticCurvePublicKey) or \
            (esquema != "ecdsa" and not isinstance(llave, rsa.RSAPublicKey)):
        return ANOMALA, "llave_no_corresponde", nombre, None
    debil = _llave_debil(llave)
    if debil:
        return ALGORITMO_DEBIL, debil, nombre, None
    datos_firmados = b"\x31" + atributos.dump()[1:] if con_atributos else resumenes.contenido
    relleno = (padding.PSS(padding.MGF1(_HASHES[mgf]()), algoritmo_firma["parameters"]["salt_length"].native)
               if esquema == "rsassa_pss" else padding.PKCS1v15())
    if not _firma_valida(llave, firmante["signature"].native, datos_firmados, _HASHES[hash_firma](), relleno):
        return ALTERADA, "firma", nombre, None
    fecha_firma = _atributo(atributos, "signing_time") if con_atributos else None
    codigo, motivo = _certificado_y_confianza(certificado, [c for _, c in certificados], fecha_firma, politica)
    return codigo, motivo, nombre, certificado


def _protegido_coincide(atributos, firmante) -> bool:
    """El atributo firmado CMSAlgorithmProtection (RFC 6211)."""
    protegido = _atributo(atributos, "cms_algorithm_protection")
    if protegido is None:
        return True
    firma = protegido.get("signature_algorithm") or {}
    return (protegido["digest_algorithm"]["algorithm"] == firmante["digest_algorithm"]["algorithm"].native
            and firma.get("algorithm") == firmante["signature_algorithm"]["algorithm"].native)


def _hash_declarado(algoritmo) -> str | None:
    try:
        return algoritmo.hash_algo
    except ValueError:
        return None


def _mgf(algoritmo) -> str:
    """Hash de MGF1 de una firma RSA-PSS."""
    return algoritmo["parameters"]["mask_gen_algorithm"]["parameters"]["algorithm"].native


def _llave_debil(llave) -> str | None:
    if isinstance(llave, rsa.RSAPublicKey) and llave.key_size < 2048:
        return f"rsa_{llave.key_size}"
    if isinstance(llave, ec.EllipticCurvePublicKey) and llave.curve.key_size < 256:
        return f"ec_{llave.curve.key_size}"
    return None


def _certificado_de(sid, certificados) -> x509.Certificate | None:
    elegido = sid.chosen
    for asn1, certificado in certificados:
        if sid.name == "issuer_and_serial_number":
            if asn1.serial_number == elegido["serial_number"].native and asn1.issuer == elegido["issuer"]:
                return certificado
        elif asn1.key_identifier == elegido.native:
            return certificado
    return None


def _atributo(atributos, tipo: str):
    for atributo in atributos:
        if atributo["type"].native == tipo:
            valores = atributo["values"]
            return valores[0].native if len(valores) == 1 else None
    return None


def _firma_valida(llave, firma: bytes, datos: bytes, algoritmo: hashes.HashAlgorithm,
                  relleno: padding.AsymmetricPadding | None = None) -> bool:
    try:
        if isinstance(llave, rsa.RSAPublicKey):
            llave.verify(firma, datos, relleno or padding.PKCS1v15(), algoritmo)
        elif isinstance(llave, ec.EllipticCurvePublicKey):
            llave.verify(firma, datos, ec.ECDSA(algoritmo))
        else:
            return False
    except (InvalidSignature, UnsupportedAlgorithm, ValueError):
        return False
    return True


def _certificado_y_confianza(certificado: x509.Certificate, incluidos: list[x509.Certificate],
                             fecha_firma: datetime | None, politica: _Politica) -> tuple[str, str]:
    for fecha, motivo in ((fecha_firma, "en_fecha_de_firma"), (politica.momento, "en_recepcion")):
        if fecha is not None and not _vigente(certificado, fecha):
            return CERTIFICADO_VENCIDO, motivo
    no_apto = _no_apto(certificado)
    if no_apto:
        return CERTIFICADO_NO_APTO, no_apto
    if not politica.raices:
        return INTEGRA_SIN_CONFIANZA, "sin_raices_configuradas"
    cadena = _cadena(certificado, incluidos, politica.raices, politica.momento)
    if cadena is None:
        return INTEGRA_SIN_CONFIANZA, "cadena_no_confiable"
    if politica.revocacion == "desactivada":
        return VALIDA, "revocacion_no_consultada"
    revocado = _revocado(cadena, politica)
    if revocado is None:
        return INTEGRA_SIN_CONFIANZA, "revocacion_desconocida"
    return (CERTIFICADO_REVOCADO, "revocado") if revocado else (VALIDA, "revocacion_consultada")


def _vigente(certificado: x509.Certificate, fecha: datetime) -> bool:
    return certificado.not_valid_before_utc <= fecha <= certificado.not_valid_after_utc


def _no_apto(certificado: x509.Certificate) -> str | None:
    """Motivo por el que el certificado no sirve para firmar documentos: es de una CA."""
    if _es_de_ca(certificado):
        return "certificado_de_ca"
    try:
        uso = certificado.extensions.get_extension_for_class(x509.KeyUsage).value
        if not (uso.digital_signature or uso.content_commitment):
            return "uso_de_llave"
    except x509.ExtensionNotFound:
        pass
    try:
        extendido = certificado.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    except x509.ExtensionNotFound:
        return None
    return None if set(extendido) & _USOS_DE_FIRMA else "uso_extendido"


def _es_de_ca(certificado: x509.Certificate) -> bool:
    try:
        return certificado.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
    except x509.ExtensionNotFound:
        return False


def _es_ca(certificado: x509.Certificate) -> bool:
    """CA que puede emitir certificados: `CA=true` y, si declara uso de llave, firma de certificados."""
    if not _es_de_ca(certificado):
        return False
    try:
        return certificado.extensions.get_extension_for_class(x509.KeyUsage).value.key_cert_sign
    except x509.ExtensionNotFound:
        return True


def _emitido_por(certificado: x509.Certificate, emisor: x509.Certificate) -> bool:
    try:
        certificado.verify_directly_issued_by(emisor)
    except (ValueError, TypeError, InvalidSignature, UnsupportedAlgorithm):
        return False
    return True


def _cadena(hoja: x509.Certificate, incluidos: list[x509.Certificate], raices: tuple[x509.Certificate, ...],
            momento: datetime) -> list[x509.Certificate] | None:
    """Del certificado del firmante a una raíz configurada."""
    cadena = [hoja]
    while len(cadena) <= MAX_CADENA:
        actual = cadena[-1]
        if actual in raices:
            return cadena
        raiz = next((r for r in raices if _vigente(r, momento) and _emitido_por(actual, r)), None)
        if raiz is not None:
            return [*cadena, raiz]
        emisor = next((c for c in incluidos if c not in cadena and _es_ca(c) and _vigente(c, momento)
                       and _emitido_por(actual, c)), None)
        if emisor is None:
            return None
        cadena.append(emisor)
    return None


def _revocado(cadena: list[x509.Certificate], politica: _Politica) -> bool | None:
    """True si un certificado de la cadena está revocado; False si todos constan vigentes; None si no se supo."""
    for certificado, emisor in zip(cadena, cadena[1:]):
        estado = _por_crl(certificado, emisor, politica.crls, politica)
        if estado is None and politica.revocacion == "en_linea":
            estado = _en_linea(certificado, emisor, politica)
        if estado is None or estado:
            return estado
    return False


def _por_crl(certificado: x509.Certificate, emisor: x509.Certificate,
             crls: tuple[x509.CertificateRevocationList, ...], politica: _Politica) -> bool | None:
    """Con las CRL del emisor."""
    ahora = datetime.now(UTC)
    for crl in sorted((c for c in crls if c.issuer == emisor.subject), key=lambda c: c.last_update_utc, reverse=True):
        if crl.last_update_utc > ahora + TOLERANCIA_RELOJ or \
                (crl.next_update_utc is not None and crl.next_update_utc < politica.momento):
            continue
        alcance = _alcance(crl, certificado)
        if alcance is None or not _crl_firmada(crl, emisor):
            continue
        if crl.get_revoked_certificate_by_serial_number(certificado.serial_number) is not None:
            return True
        if alcance == "completa":
            return False
    return None


def _alcance(crl: x509.CertificateRevocationList, certificado: x509.Certificate) -> str | None:
    """"completa"."""
    try:
        extensiones = crl.extensions
        if any(isinstance(e.value, x509.DeltaCRLIndicator) for e in extensiones):
            return None
        punto = extensiones.get_extension_for_class(x509.IssuingDistributionPoint).value
    except x509.ExtensionNotFound:
        return "completa"
    except ValueError:
        return None
    es_ca = _es_de_ca(certificado)
    if punto.indirect_crl or punto.only_contains_attribute_certs or punto.relative_name is not None \
            or (punto.only_contains_ca_certs and not es_ca) or (punto.only_contains_user_certs and es_ca):
        return None
    if punto.full_name and not set(punto.full_name) & set(_puntos_de_distribucion(certificado)):
        return None
    return "parcial" if punto.only_some_reasons else "completa"


def _crl_firmada(crl: x509.CertificateRevocationList, emisor: x509.Certificate) -> bool:
    try:
        return crl.is_signature_valid(emisor.public_key())
    except (TypeError, UnsupportedAlgorithm):
        return False


def _puntos_de_distribucion(certificado: x509.Certificate) -> list[x509.GeneralName]:
    try:
        valor = certificado.extensions.get_extension_for_class(x509.CRLDistributionPoints).value
    except x509.ExtensionNotFound:
        return []
    return [n for punto in valor for n in (punto.full_name or [])]


def _en_linea(certificado: x509.Certificate, emisor: x509.Certificate, politica: _Politica) -> bool | None:
    """OCSP y luego las CRL publicadas."""
    for url in _urls_ocsp(certificado):
        estado = _ocsp(url, certificado, emisor, politica)
        if estado is not None:
            return estado
    for nombre in _puntos_de_distribucion(certificado):
        if not isinstance(nombre, x509.UniformResourceIdentifier):
            continue
        datos, _ = _consultar(("crl", nombre.value), nombre.value, politica)
        if datos is None:
            continue
        try:
            estado = _por_crl(certificado, emisor, (_cargar_crl(datos),), politica)
        except ValueError:
            continue
        if estado is not None:
            return estado
    return None


def _urls_ocsp(certificado: x509.Certificate) -> list[str]:
    try:
        valor = certificado.extensions.get_extension_for_class(x509.AuthorityInformationAccess).value
    except x509.ExtensionNotFound:
        return []
    return [d.access_location.value for d in valor if d.access_method == AuthorityInformationAccessOID.OCSP
            and isinstance(d.access_location, x509.UniformResourceIdentifier)]


def _ocsp(url: str, certificado: x509.Certificate, emisor: x509.Certificate, politica: _Politica) -> bool | None:
    def solicitud() -> tuple[bytes, bytes]:
        nonce = os.urandom(16)
        peticion = (ocsp.OCSPRequestBuilder().add_certificate(certificado, emisor, hashes.SHA256())
                    .add_extension(x509.OCSPNonce(nonce), critical=False).build())
        return peticion.public_bytes(serialization.Encoding.DER), nonce

    clave = ("ocsp", url, emisor.fingerprint(hashes.SHA256()), certificado.serial_number)
    datos, nonce = _consultar(clave, url, politica, solicitud)
    if datos is None:
        return None
    try:
        respuesta = ocsp.load_der_ocsp_response(datos)
        if respuesta.response_status != ocsp.OCSPResponseStatus.SUCCESSFUL \
                or not _respuesta_del_emisor(respuesta, emisor) or not _nonce_valido(respuesta, nonce):
            return None
        unica = next((r for r in respuesta.responses if r.serial_number == certificado.serial_number
                      and _del_emisor(r, emisor)), None)
        if unica is None or not _respuesta_vigente(unica, politica) \
                or unica.certificate_status == ocsp.OCSPCertStatus.UNKNOWN:
            return None
        return unica.certificate_status == ocsp.OCSPCertStatus.REVOKED
    except ValueError:
        return None


def _respuesta_del_emisor(respuesta: ocsp.OCSPResponse, emisor: x509.Certificate) -> bool:
    """Firmada por el emisor o por un respondedor delegado: certificado vigente."""
    algoritmo = respuesta.signature_hash_algorithm
    if algoritmo is None or algoritmo.name not in _HASHES:
        return False
    ahora = datetime.now(UTC)
    respondedores = [emisor] + [c for c in respuesta.certificates
                                if _delegado_ocsp(c) and _vigente(c, ahora) and _emitido_por(c, emisor)]
    return any(_firma_valida(r.public_key(), respuesta.signature, respuesta.tbs_response_bytes, algoritmo)
               for r in respondedores)


def _delegado_ocsp(certificado: x509.Certificate) -> bool:
    try:
        usos = certificado.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    except x509.ExtensionNotFound:
        return False
    return ExtendedKeyUsageOID.OCSP_SIGNING in usos


def _del_emisor(respuesta: ocsp.OCSPSingleResponse, emisor: x509.Certificate) -> bool:
    """La respuesta individual es sobre un certificado de ese emisor (hash de su llave pública)."""
    nombre = respuesta.hash_algorithm.name
    if nombre not in _RESUMIBLES:
        return False
    llave = ax509.Certificate.load(emisor.public_bytes(serialization.Encoding.DER)).public_key["public_key"]
    return hmac.compare_digest(hashlib.new(nombre, llave.contents[1:]).digest(), respuesta.issuer_key_hash)


def _nonce_valido(respuesta: ocsp.OCSPResponse, enviado: bytes) -> bool:
    """Si la respuesta trae nonce, es el enviado."""
    try:
        recibido = respuesta.extensions.get_extension_for_class(x509.OCSPNonce).value.nonce
    except x509.ExtensionNotFound:
        return True
    return hmac.compare_digest(recibido, enviado)


def _respuesta_vigente(respuesta: ocsp.OCSPSingleResponse, politica: _Politica) -> bool:
    """`thisUpdate` no posterior a ahora (más la tolerancia de reloj)."""
    ahora = datetime.now(UTC)
    if respuesta.this_update_utc > ahora + TOLERANCIA_RELOJ:
        return False
    if respuesta.next_update_utc is not None:
        return respuesta.next_update_utc >= politica.momento
    return ahora - respuesta.this_update_utc <= timedelta(seconds=politica.antiguedad_ocsp_s)


def _consultar(clave: tuple, url: str, politica: _Politica,
               solicitud: Callable[[], tuple[bytes, bytes]] | None = None) -> tuple[bytes | None, bytes]:
    with _CANDADO_CACHE:
        guardado = _CACHE.get(clave)
        if guardado is not None and guardado[0] > time.monotonic():
            _CACHE.move_to_end(clave)
            return guardado[1], guardado[2]
    politica.vigilar()
    cuerpo, nonce = solicitud() if solicitud else (None, b"")
    datos = _descargar(url, min(politica.tiempo_revocacion_s, politica.restante()), cuerpo)
    with _CANDADO_CACHE:
        vigencia = _CACHE_VIGENCIA_S if datos is not None else _CACHE_FALLA_S
        _CACHE[clave] = (time.monotonic() + vigencia, datos, nonce)
        _CACHE.move_to_end(clave)
        while len(_CACHE) > _CACHE_MAX or (len(_CACHE) > 1 and
                                           sum(len(v[1] or b"") for v in _CACHE.values()) > _CACHE_MAX_BYTES):
            _CACHE.popitem(last=False)
    return datos, nonce


def _descargar(url: str, tiempo_s: float, cuerpo: bytes | None = None) -> bytes | None:
    """GET (CRL) o POST (OCSP) con tiempo máximo, sin redirecciones y con tamaño máximo. None si falla."""
    import httpx

    if urlsplit(url).scheme not in ("http", "https") or tiempo_s <= 0:
        return None
    try:
        with httpx.Client(timeout=tiempo_s, follow_redirects=False) as cliente:
            peticion = (cliente.build_request("GET", url) if cuerpo is None else cliente.build_request(
                "POST", url, content=cuerpo, headers={"Content-Type": "application/ocsp-request"}))
            respuesta = cliente.send(peticion, stream=True)
            try:
                if respuesta.status_code != 200:
                    return None
                datos = bytearray()
                for parte in respuesta.iter_bytes():
                    datos += parte
                    if len(datos) > MAX_DESCARGA:
                        return None
                return bytes(datos)
            finally:
                respuesta.close()
    except httpx.HTTPError:
        return None


def _firmas_pdf(datos: bytes, politica: _Politica) -> list[Aviso]:
    """Firmas de un PDF (`/ByteRange` + `/Contents`)."""
    rangos = list(dict.fromkeys(tuple(int(n) for n in m.groups()) for m in _RANGO_PDF.finditer(datos)))
    if len(rangos) > MAX_FIRMAS_PDF:
        return [Aviso(NO_VERIFICABLE, f"pdf: demasiadas_firmas={len(rangos)}")]
    avisos: list[Aviso] = []
    revisiones: list[tuple[int, list[_Firmante]]] = []
    for numero, (a, b, c, d) in enumerate(rangos, start=1):
        prefijo = f"pdf firma {numero}"
        hueco = datos[a + b:c].strip() if a == 0 and 0 < b < c and c + d <= len(datos) else b""
        if not (hueco.startswith(b"<") and hueco.endswith(b">")):
            avisos.append(Aviso(ANOMALA, f"{prefijo}: rango_invalido"))
            continue
        try:
            firmado, interno = capa(bytes.fromhex(hueco[1:-1].decode("ascii")))
        except (ErrorFormato, UnicodeDecodeError, *_ERRORES_ESTRUCTURA):
            avisos.append(Aviso(ANOMALA, f"{prefijo}: estructura_danada"))
            continue
        if interno is not None:
            avisos.append(Aviso(NO_VERIFICABLE, f"{prefijo}: contenido_encapsulado"))
            continue
        firmantes = _firmantes(firmado, datos[a:a + b] + datos[c:c + d], politica, prefijo)
        avisos += [f.aviso for f in firmantes]
        revisiones.append((c + d, firmantes))
    cobertura = _cobertura(datos, revisiones, politica)
    return [*avisos, cobertura] if cobertura else avisos


def _cobertura(datos: bytes, revisiones: list[tuple[int, list[_Firmante]]], politica: _Politica) -> Aviso | None:
    if not revisiones:
        return None
    revisiones = sorted(revisiones, key=lambda r: r[0])
    originales = {f.certificado for f in revisiones[0][1] if f.certificado is not None}
    ancla = max((fin for fin, firmantes in revisiones
                 if all(f.certificado is not None for f in firmantes)
                 and any(f.aviso.codigo == VALIDA or f.certificado in originales for f in firmantes)), default=0)
    total = len(datos.rstrip())
    if not ancla or ancla >= total:
        return None
    politica.vigilar()
    if _solo_firmas(datos[:ancla], datos, ancla):
        return None
    return Aviso(COBERTURA_PARCIAL, f"pdf: bytes_sin_firmar={total - ancla}")


@dataclass
class _Revisiones:
    """La revisión anclada (`a`) y el PDF completo (`b`), abiertos con qpdf, con lo que consultan las reglas."""
    a: pikepdf.Pdf
    b: pikepdf.Pdf
    info: tuple[int, int] | None
    formulario: tuple[int, int] | None
    dss: set[tuple[int, int]]
    listas_anotaciones: set[tuple[int, int]]
    listas_campos: set[tuple[int, int]]


def _solo_firmas(anterior: bytes, completo: bytes, ancla: int) -> bool:
    try:
        with pikepdf.open(io.BytesIO(anterior), attempt_recovery=False) as a, \
                pikepdf.open(io.BytesIO(completo), attempt_recovery=False) as b:
            return _actualizacion_de_firmas(a, b, completo, ancla)
    except Exception:  # noqa: BLE001 - lo que qpdf no interpreta no prueba ser solo una actualización de firmas
        return False


def _actualizacion_de_firmas(a: pikepdf.Pdf, b: pikepdf.Pdf, completo: bytes, ancla: int) -> bool:
    """Ningún objeto de la revisión firmada desaparece."""
    viejas, nuevas = a.get_xref_table(), b.get_xref_table()
    if len(viejas) > MAX_OBJETOS_PDF or len(nuevas) > MAX_OBJETOS_PDF or b.Root.objgen != a.Root.objgen \
            or _valor(a.trailer.get("/Encrypt")) != _valor(b.trailer.get("/Encrypt")):
        return False
    for objgen, entrada in viejas.items():
        if entrada.type != 0 and (objgen not in nuevas or nuevas[objgen].type == 0):
            return False
    if not _definiciones_registradas(completo, ancla):
        return False
    en_cola = {og for og, e in nuevas.items() if _en_cola(e, nuevas, ancla)}
    nuevos = {og for og in en_cola if og not in viejas or viejas[og].type == 0}
    if nuevos & _referidos(a, completo[:ancla]):
        return False
    revisiones = _Revisiones(a, b, _objgen(a.trailer.get("/Info")), _objgen(a.Root.get("/AcroForm")),
                             _estructura_dss(a.Root.get("/DSS")), *_listas_de_firma(b))
    return all(_cambio_de_firma(a.get_object(og), b.get_object(og), revisiones) for og in en_cola - nuevos)


def _definiciones_registradas(completo: bytes, ancla: int) -> bool:
    """Cada objeto definido después de `ancla` figura."""
    fines = [m.end() for m in _FIN_REVISION_PDF.finditer(completo, ancla)]
    if len(fines) > MAX_REVISIONES_PDF:
        return False
    desde = ancla
    for fin in fines:
        with pikepdf.open(io.BytesIO(completo[:fin]), attempt_recovery=False) as revision:
            tabla = revision.get_xref_table()
        for coincidencia in _OBJETO_PDF.finditer(completo, desde, fin):
            entrada = tabla.get((int(coincidencia.group(1)), int(coincidencia.group(2))))
            if entrada is None or entrada.type != 1 or entrada.offset != coincidencia.start():
                return False
        desde = fin
    return _OBJETO_PDF.search(completo, desde) is None


def _en_cola(entrada, tabla: dict, ancla: int) -> bool:
    if entrada.type == 1:
        return entrada.offset >= ancla
    contenedor = tabla.get((entrada.obj_stream_number, 0)) if entrada.type == 2 else None
    return contenedor is not None and contenedor.type == 1 and contenedor.offset >= ancla


def _referidos(pdf: pikepdf.Pdf, datos: bytes) -> set[tuple[int, int]]:
    """Referencias `n g R` de la revisión firmada."""
    contenedores = {e.obj_stream_number for e in pdf.get_xref_table().values() if e.type == 2}
    textos = [datos, *(pdf.get_object((n, 0)).read_bytes() for n in contenedores)]
    return {(int(m.group(1)), int(m.group(2))) for texto in textos for m in _REFERENCIA_PDF.finditer(texto)}


def _cambio_de_firma(viejo, nuevo, r: _Revisiones) -> bool:
    """Cambios a un objeto existente que trae agregar firmas: en el catálogo."""
    if _contenido(viejo) == _contenido(nuevo):
        return True
    og = viejo.objgen
    if og == r.info or og in r.dss or (isinstance(viejo, pikepdf.Stream) and isinstance(nuevo, pikepdf.Stream)
                                       and _tipo(viejo) == _tipo(nuevo) == "/Metadata"):
        return True
    if isinstance(viejo, pikepdf.Array) and isinstance(nuevo, pikepdf.Array):
        if og in r.listas_anotaciones:
            return _agrega_solo(viejo, nuevo, _widget_de_firma)
        return og in r.listas_campos and _agrega_solo(viejo, nuevo, _de_firma)
    if not (isinstance(viejo, pikepdf.Dictionary) and isinstance(nuevo, pikepdf.Dictionary)):
        return False
    cambiadas = _claves_cambiadas(viejo, nuevo)
    if og == r.a.Root.objgen:
        return cambiadas <= {"/DSS", "/AcroForm", "/Extensions"} and (
            "/AcroForm" not in cambiadas or _formulario_de_firmas(viejo.get("/AcroForm"), nuevo.get("/AcroForm")))
    if og == r.formulario:
        return _formulario_de_firmas(viejo, nuevo)
    if _tipo(viejo) == "/Page":
        return cambiadas <= {"/Annots"} and _agrega_solo(viejo.get("/Annots"), nuevo.get("/Annots"),
                                                          _widget_de_firma)
    return _de_firma(viejo) and _firmado(viejo) is None and cambiadas <= {"/V", "/AP"}


def _formulario_de_firmas(viejo, nuevo) -> bool:
    """Formulario que solo agrega campos de firma; uno nuevo puede traer además `/DA` y `/DR`."""
    if not isinstance(nuevo, pikepdf.Dictionary):
        return nuevo is None and viejo is None
    permitidas = {"/Fields", "/SigFlags"} | ({"/DA", "/DR"} if viejo is None else set())
    return _claves_cambiadas(viejo, nuevo) <= permitidas and _agrega_solo(
        viejo.get("/Fields") if viejo is not None else None, nuevo.get("/Fields"), _de_firma)


def _agrega_solo(viejo, nuevo, permitido: Callable[[object], bool]) -> bool:
    """`nuevo` conserva todos los elementos de `viejo` y lo que agrega cumple `permitido`."""
    if not isinstance(nuevo, pikepdf.Array):
        return nuevo is None and viejo is None
    agregados = [_valor(x) for x in nuevo]
    for elemento in viejo if isinstance(viejo, pikepdf.Array) else ():
        clave = _valor(elemento)
        if clave not in agregados:
            return False
        agregados.remove(clave)
    return all(permitido(x) for x in nuevo if _valor(x) in agregados)


def _widget_de_firma(objeto) -> bool:
    """Widget de un campo de firma."""
    return _subtipo(objeto) == "/Widget" and _de_firma(objeto) and (_firmado(objeto) is not None
                                                                   or "/AP" not in objeto)


def _de_firma(objeto) -> bool:
    """Campo de firma: `/FT /Sig` propio o heredado."""
    return str(_heredado(objeto, "/FT")) == "/Sig"


def _firmado(objeto):
    """La firma (`/V`, propio o heredado) del campo, si es un diccionario de firma o de sello de tiempo."""
    valor = _heredado(objeto, "/V")
    return valor if _tipo(valor) in ("/Sig", "/DocTimeStamp") else None


def _heredado(objeto, clave: str):
    for _ in range(8):
        if not isinstance(objeto, pikepdf.Dictionary):
            return None
        if clave in objeto:
            return objeto.get(clave)
        objeto = objeto.get("/Parent")
    return None


def _tipo(objeto) -> str | None:
    diccionario = objeto.stream_dict if isinstance(objeto, pikepdf.Stream) else objeto
    return str(diccionario.get("/Type")) if isinstance(diccionario, pikepdf.Dictionary) and \
        "/Type" in diccionario else None


def _subtipo(objeto) -> str | None:
    return str(objeto.get("/Subtype")) if isinstance(objeto, pikepdf.Dictionary) and "/Subtype" in objeto else None


def _estructura_dss(dss) -> set[tuple[int, int]]:
    """Diccionarios y listas indirectos de la DSS de la revisión firmada (sus VRI incluidas); no sus flujos."""
    encontrados: set[tuple[int, int]] = set()
    pendientes = [(dss, 0)]
    while pendientes:
        objeto, nivel = pendientes.pop()
        if nivel > 3 or not isinstance(objeto, (pikepdf.Dictionary, pikepdf.Array)):
            continue
        if objeto.is_indirect:
            encontrados.add(objeto.objgen)
        pendientes += [(h, nivel + 1) for h in _hijos(objeto)]
    return encontrados


def _listas_de_firma(b: pikepdf.Pdf) -> tuple[set[tuple[int, int]], set[tuple[int, int]]]:
    """Listas indirectas de anotaciones de las páginas y de campos del formulario del PDF completo."""
    anotaciones = {og for og in (_objgen(p.obj.get("/Annots")) for p in b.pages) if og}
    formulario = b.Root.get("/AcroForm")
    campos = _objgen(formulario.get("/Fields")) if isinstance(formulario, pikepdf.Dictionary) else None
    return anotaciones, {campos} if campos else set()


def _hijos(objeto) -> list:
    """Valores de un diccionario o elementos de una lista que son objetos PDF (no números ni nulos)."""
    if isinstance(objeto, pikepdf.Dictionary):
        valores = [objeto.get(k) for k in objeto.keys()]
    elif isinstance(objeto, pikepdf.Array):
        valores = list(objeto)
    else:
        return []
    return [v for v in valores if isinstance(v, pikepdf.Object) and (
        v.is_indirect or isinstance(v, (pikepdf.Dictionary, pikepdf.Array)))]


def _objgen(objeto) -> tuple[int, int] | None:
    return objeto.objgen if isinstance(objeto, pikepdf.Object) and objeto.is_indirect else None


def _valor(objeto) -> object:
    """Identidad de un valor: la referencia si es indirecto, su contenido si es directo."""
    if not isinstance(objeto, pikepdf.Object):
        return objeto
    return objeto.objgen if objeto.is_indirect else objeto.unparse()


def _contenido(objeto) -> object:
    if isinstance(objeto, pikepdf.Stream):
        return objeto.stream_dict.unparse(), objeto.read_raw_bytes()
    return objeto.unparse(resolved=True) if isinstance(objeto, pikepdf.Object) else objeto


def _claves_cambiadas(viejo, nuevo) -> set[str]:
    claves = set(nuevo.keys()) | (set(viejo.keys()) if viejo is not None else set())
    return {k for k in claves if _valor(viejo.get(k) if viejo is not None else None) != _valor(nuevo.get(k))}
