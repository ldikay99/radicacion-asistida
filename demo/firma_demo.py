"""Firma digital de demostración: una autoridad certificadora inventada y un PDF firmado con ella."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from asn1crypto import cms
from asn1crypto import x509 as ax509
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

_HUECO = b"<" + b"0" * 8192 + b">"
_MARCADOR = b"9999999999 9999999999 9999999999"


@dataclass(frozen=True)
class Autoridad:
    certificado_raiz: x509.Certificate
    certificado: x509.Certificate
    llave: ec.EllipticCurvePrivateKey

    def guardar_raiz(self, ruta: Path) -> Path:
        ruta.parent.mkdir(parents=True, exist_ok=True)
        ruta.write_bytes(self.certificado_raiz.public_bytes(serialization.Encoding.PEM))
        return ruta


def _nombre(cn: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn),
                      x509.NameAttribute(NameOID.COUNTRY_NAME, "CO")])


def _certificado(cn: str, llave, emisor: tuple | None, *, ca: bool, dias: int) -> x509.Certificate:
    ahora = datetime.now(UTC)
    nombre_emisor, llave_emisor = (emisor[0].subject, emisor[1]) if emisor else (_nombre(cn), llave)
    firma = not ca
    return (x509.CertificateBuilder().subject_name(_nombre(cn)).issuer_name(nombre_emisor)
            .public_key(llave.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(ahora - timedelta(days=30)).not_valid_after(ahora + timedelta(days=dias))
            .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
            .add_extension(x509.KeyUsage(
                digital_signature=firma, content_commitment=firma, key_encipherment=False, data_encipherment=False,
                key_agreement=False, key_cert_sign=ca, crl_sign=ca, encipher_only=False, decipher_only=False),
                critical=True)
            .sign(llave_emisor, hashes.SHA256()))


def crear_autoridad(firmante: str) -> Autoridad:
    llave_raiz = ec.generate_private_key(ec.SECP256R1())
    raiz = _certificado("Autoridad Certificadora de Demostración", llave_raiz, None, ca=True, dias=3650)
    llave = ec.generate_private_key(ec.SECP256R1())
    return Autoridad(raiz, _certificado(firmante, llave, (raiz, llave_raiz), ca=False, dias=365), llave)


def _cms_desacoplado(contenido: bytes, autoridad: Autoridad) -> bytes:
    atributos = cms.CMSAttributes([
        cms.CMSAttribute({"type": "content_type", "values": ["data"]}),
        cms.CMSAttribute({"type": "message_digest", "values": [hashlib.sha256(contenido).digest()]}),
        cms.CMSAttribute({"type": "signing_time", "values": [cms.Time({"utc_time": datetime.now(UTC)})]}),
    ])
    firma = autoridad.llave.sign(atributos.dump(), ec.ECDSA(hashes.SHA256()))
    hoja = ax509.Certificate.load(autoridad.certificado.public_bytes(serialization.Encoding.DER))
    firmante = cms.SignerInfo({
        "version": "v1",
        "sid": cms.SignerIdentifier({"issuer_and_serial_number": {"issuer": hoja.issuer,
                                                                  "serial_number": hoja.serial_number}}),
        "digest_algorithm": {"algorithm": "sha256"}, "signed_attrs": atributos,
        "signature_algorithm": {"algorithm": "sha256_ecdsa"}, "signature": firma,
    })
    datos = cms.SignedData({
        "version": "v1", "digest_algorithms": [{"algorithm": "sha256"}],
        "encap_content_info": {"content_type": "data"}, "signer_infos": [firmante],
        "certificates": [cms.CertificateChoices({"certificate": hoja})],
    })
    return cms.ContentInfo({"content_type": "signed_data", "content": datos}).dump()


def _revision(pdf: bytes, objetos: dict[int, bytes]) -> bytes:
    """Actualización incremental del PDF con los objetos dados."""
    raiz = int(re.findall(rb"/Root\s+(\d+)\s+0\s+R", pdf)[-1])
    previo = int(re.findall(rb"startxref\s+(\d+)", pdf)[-1])
    tamano = max(int(re.findall(rb"/Size\s+(\d+)", pdf)[-1]), max(objetos) + 1)
    salida = bytearray(pdf)
    posiciones = {}
    for numero in sorted(objetos):
        posiciones[numero] = len(salida)
        salida += b"%d 0 obj\n%s\nendobj\n" % (numero, objetos[numero])
    xref = len(salida)
    salida += b"xref\n0 1\n0000000000 65535 f \n"
    for numero in sorted(posiciones):
        salida += b"%d 1\n%010d 00000 n \n" % (numero, posiciones[numero])
    salida += b"trailer\n<< /Size %d /Root %d 0 R /Prev %d >>\nstartxref\n%d\n%%%%EOF\n" % (tamano, raiz, previo, xref)
    return bytes(salida)


def firmar_pdf(pdf: bytes, autoridad: Autoridad) -> bytes:
    """PDF con una firma CAdES desacoplada cuyo `/ByteRange` cubre todo el archivo."""
    numero = int(re.findall(rb"/Size\s+(\d+)", pdf)[-1])
    plantilla = _revision(pdf, {numero: b"<< /Type /Sig /Filter /Adobe.PPKLite /SubFilter /ETSI.CAdES.detached "
                                        b"/ByteRange [0 " + _MARCADOR + b"] /Contents " + _HUECO + b" >>"})
    b = plantilla.index(_HUECO, len(pdf))
    c = b + len(_HUECO)
    plantilla = plantilla[:len(pdf)] + plantilla[len(pdf):].replace(
        _MARCADOR, b"%010d %010d %010d" % (b, c, len(plantilla) - c), 1)
    firma = _cms_desacoplado(plantilla[:b] + plantilla[c:], autoridad)
    return plantilla[:b] + b"<" + firma.hex().encode().ljust(8192, b"0") + b">" + plantilla[c:]
