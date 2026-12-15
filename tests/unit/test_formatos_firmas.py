"""Formatos · verificación de firmas CMS (P7M, P7S desacoplado, PDF firmado) con una autoridad de prueba sintética."""
from __future__ import annotations

import hashlib
import io
import re
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage

import pikepdf
import py7zr
import pytest
from asn1crypto import cms
from asn1crypto import x509 as ax509
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.x509 import ocsp
from cryptography.x509.oid import AuthorityInformationAccessOID, ExtendedKeyUsageOID, NameOID, ObjectIdentifier

from muestras import generar_muestras as gm
from radicacion.adaptadores.almacen_local import AlmacenDocumentosLocal
from radicacion.adaptadores.ocr_simulado import resultado_sintetico
from radicacion.config import Config
from radicacion.dominio.modelos import Canal, MotivoRevision, OrigenDecision
from radicacion.p1_recepcion.formatos import aislamiento, firmas
from radicacion.p1_recepcion.formatos.base import Aviso, Estado
from radicacion.p1_recepcion.formatos.despacho import extraer_en_trabajador
from radicacion.p1_recepcion.lectura import Lector, decidir_lectura, estados_anexos
from radicacion.p1_recepcion.registro import crear_solicitud, registrar
from radicacion.seguridad import detectar_mime

AHORA = datetime.now(UTC)
FIRMANTE = "Ana Prueba Sintetica 1012345678"
TEXTO = b"Dictamen de calificacion: perdida de capacidad laboral del 30 por ciento."
URL_OCSP = "http://ocsp.ca-prueba.invalid"
DOCUMENT_SIGNING = ObjectIdentifier("1.3.6.1.5.5.7.3.36")


def _nombre(cn: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def certificado(cn: str, llave, emisor: tuple | None = None, *, ca: bool = False, desde: int = -30, hasta: int = 365,
                uso_firma: bool = True, ocsp_url: str | None = None, usos_extendidos: list | None = None,
                ca_que_firma: bool = False) -> x509.Certificate:
    nombre_emisor, llave_emisor = (emisor[0].subject, emisor[1]) if emisor else (_nombre(cn), llave)
    firma = uso_firma and (not ca or ca_que_firma)
    constructor = (x509.CertificateBuilder().subject_name(_nombre(cn)).issuer_name(nombre_emisor)
                   .public_key(llave.public_key()).serial_number(x509.random_serial_number())
                   .not_valid_before(AHORA + timedelta(days=desde)).not_valid_after(AHORA + timedelta(days=hasta))
                   .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
                   .add_extension(x509.KeyUsage(
                       digital_signature=firma, content_commitment=firma, key_encipherment=not uso_firma,
                       data_encipherment=False, key_agreement=False, key_cert_sign=ca, crl_sign=ca,
                       encipher_only=False, decipher_only=False), critical=True))
    if ocsp_url:
        constructor = constructor.add_extension(x509.AuthorityInformationAccess([x509.AccessDescription(
            AuthorityInformationAccessOID.OCSP, x509.UniformResourceIdentifier(ocsp_url))]), critical=False)
    if usos_extendidos:
        constructor = constructor.add_extension(x509.ExtendedKeyUsage(usos_extendidos), critical=False)
    return constructor.sign(llave_emisor, hashes.SHA256())


@dataclass
class Pki:
    ca: x509.Certificate
    llave_ca: ec.EllipticCurvePrivateKey
    hoja: x509.Certificate
    llave: ec.EllipticCurvePrivateKey
    otra_ca: x509.Certificate
    llave_otra_ca: ec.EllipticCurvePrivateKey


@pytest.fixture(scope="module")
def pki() -> Pki:
    llave_ca = ec.generate_private_key(ec.SECP256R1())
    ca = certificado("CA de prueba", llave_ca, ca=True, desde=-3650, hasta=3650)
    llave = ec.generate_private_key(ec.SECP256R1())
    hoja = certificado(FIRMANTE, llave, (ca, llave_ca), ocsp_url=URL_OCSP)
    otra_llave = ec.generate_private_key(ec.SECP256R1())
    return Pki(ca, llave_ca, hoja, llave, certificado("Otra CA", otra_llave, ca=True), otra_llave)


@pytest.fixture(scope="module")
def llave_rsa() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(autouse=True)
def _cache_vacia(monkeypatch):
    monkeypatch.setattr(firmas, "_CACHE", OrderedDict())


def firmar(contenido: bytes, llave, cert: x509.Certificate, *, hash_: str = "sha256", esquema: str = "ecdsa",
           acoplada: bool = True, fecha_firma: datetime | None = AHORA, cadena: tuple[x509.Certificate, ...] = (),
           digest_declarado: str | None = None, certificados: bool = True, firmantes: int = 1,
           protegido: str | None = None) -> bytes:
    atributos = [cms.CMSAttribute({"type": "content_type", "values": ["data"]}),
                 cms.CMSAttribute({"type": "message_digest", "values": [hashlib.new(hash_, contenido).digest()]})]
    if fecha_firma is not None:
        atributos.append(cms.CMSAttribute({"type": "signing_time", "values": [cms.Time({"utc_time": fecha_firma})]}))
    algoritmo = getattr(hashes, hash_.upper())()
    if esquema == "ecdsa":
        firma_alg = {"algorithm": f"{hash_}_ecdsa"}
    elif esquema == "pss":
        firma_alg = {"algorithm": "rsassa_pss", "parameters": {
            "hash_algorithm": {"algorithm": hash_},
            "mask_gen_algorithm": {"algorithm": "mgf1", "parameters": {"algorithm": hash_}},
            "salt_length": algoritmo.digest_size}}
    else:
        firma_alg = {"algorithm": "rsassa_pkcs1v15"}
    if protegido:
        atributos.append(cms.CMSAttribute({"type": "cms_algorithm_protection", "values": [{
            "digest_algorithm": {"algorithm": protegido}, "signature_algorithm": firma_alg}]}))
    firmados = cms.CMSAttributes(atributos)
    if esquema == "ecdsa":
        firma = llave.sign(firmados.dump(), ec.ECDSA(algoritmo))
    elif esquema == "pss":
        firma = llave.sign(firmados.dump(), padding.PSS(padding.MGF1(algoritmo), algoritmo.digest_size), algoritmo)
    else:
        firma = llave.sign(firmados.dump(), padding.PKCS1v15(), algoritmo)
    hoja = ax509.Certificate.load(cert.public_bytes(serialization.Encoding.DER))
    firmante = cms.SignerInfo({
        "version": "v1",
        "sid": cms.SignerIdentifier({"issuer_and_serial_number": {"issuer": hoja.issuer,
                                                                  "serial_number": hoja.serial_number}}),
        "digest_algorithm": {"algorithm": digest_declarado or hash_}, "signed_attrs": firmados,
        "signature_algorithm": firma_alg, "signature": firma,
    })
    encapsulado = {"content_type": "data", "content": contenido} if acoplada else {"content_type": "data"}
    datos = {"version": "v1", "digest_algorithms": [{"algorithm": hash_}], "encap_content_info": encapsulado,
             "signer_infos": [firmante] * firmantes}
    if certificados:
        datos["certificates"] = [cms.CertificateChoices({"certificate": ax509.Certificate.load(
            c.public_bytes(serialization.Encoding.DER))}) for c in (cert, *cadena)]
    return cms.ContentInfo({"content_type": "signed_data", "content": cms.SignedData(datos)}).dump()


HUECO = b"<" + b"0" * 8192 + b">"
MARCADOR = b"9999999999 9999999999 9999999999"


def revision(pdf: bytes, objetos: dict[int, bytes]) -> bytes:
    """Actualización incremental con su tabla de referencias: `objetos` (número → cuerpo), nuevos o redefinidos."""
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


def libre(pdf: bytes) -> int:
    return int(re.findall(rb"/Size\s+(\d+)", pdf)[-1])


def estructura(pdf: bytes) -> dict:
    """Números y cuerpos del catálogo, la primera página y su contenido (revisión vigente)."""
    with pikepdf.open(io.BytesIO(pdf)) as p:
        pagina = p.pages[0].obj
        return {"catalogo": p.Root.objgen[0], "pagina": pagina.objgen[0],
                "contenido": pagina.get("/Contents").objgen[0],
                "cuerpo_catalogo": p.Root.unparse(resolved=True), "cuerpo_pagina": pagina.unparse(resolved=True)}


def con_claves(cuerpo: bytes, extra: bytes) -> bytes:
    return cuerpo.rstrip()[:-2] + b" " + extra + b" >>"


def firmar_pdf(pdf: bytes, llave, cert: x509.Certificate, *, campo: bool = False) -> bytes:
    """."""
    numero = libre(pdf)
    objetos = {numero: b"<< /Type /Sig /Filter /Adobe.PPKLite /SubFilter /ETSI.CAdES.detached /ByteRange [0 "
                       + MARCADOR + b"] /Contents " + HUECO + b" >>"}
    if campo:
        e = estructura(pdf)
        objetos[numero + 1] = (b"<< /Type /Annot /Subtype /Widget /FT /Sig /T (Firma %d) /Rect [0 0 0 0] /F 132 "
                               b"/P %d 0 R /V %d 0 R >>" % (numero, e["pagina"], numero))
        objetos[e["pagina"]] = con_claves(e["cuerpo_pagina"], b"/Annots [%d 0 R]" % (numero + 1))
        objetos[e["catalogo"]] = con_claves(e["cuerpo_catalogo"],
                                            b"/AcroForm << /Fields [%d 0 R] /SigFlags 3 >>" % (numero + 1))
    plantilla = revision(pdf, objetos)
    b = plantilla.index(HUECO, len(pdf))
    c = b + len(HUECO)
    plantilla = plantilla[:len(pdf)] + plantilla[len(pdf):].replace(
        MARCADOR, b"%010d %010d %010d" % (b, c, len(plantilla) - c), 1)
    firma = firmar(plantilla[:b] + plantilla[c:], llave, cert, acoplada=False)
    return plantilla[:b] + b"<" + firma.hex().encode().ljust(8192, b"0") + b">" + plantilla[c:]


def pdf_firmado(pki: Pki, base: bytes | None = None) -> bytes:
    return firmar_pdf(base or gm.pdf([["Oficio firmado digitalmente."]]), pki.llave, pki.hoja)


def con_contenido_nuevo(pdf: bytes) -> bytes:
    """Revisión que reemplaza el contenido de la primera página."""
    datos = b"BT /F1 10 Tf 60 700 Td (Perdida de capacidad laboral del 90 por ciento) Tj ET"
    return revision(pdf, {estructura(pdf)["contenido"]: b"<< /Length %d >>\nstream\n%s\nendstream" % (len(datos),
                                                                                                   datos)})


def con_dss(pdf: bytes, cert: x509.Certificate) -> bytes:
    """Revisión de validación a largo plazo: DSS con un certificado y el catálogo que la referencia."""
    numero, der = libre(pdf), cert.public_bytes(serialization.Encoding.DER)
    e = estructura(pdf)
    return revision(pdf, {
        numero: b"<< /Type /DSS /Certs [%d 0 R] >>" % (numero + 1),
        numero + 1: b"<< /Length %d >>\nstream\n%s\nendstream" % (len(der), der),
        e["catalogo"]: con_claves(e["cuerpo_catalogo"], b"/DSS %d 0 R" % numero),
    })


def _raiz(tmp_path, cert: x509.Certificate, nombre: str = "raices.pem"):
    ruta = tmp_path / nombre
    ruta.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return ruta


def _codigos(avisos) -> list[str]:
    return [a.codigo for a in avisos]


def _motivos(avisos) -> list[tuple[str, str]]:
    return [(a.codigo, a.detalle.rsplit(" ", 1)[-1]) for a in avisos]


@pytest.fixture
def cfg() -> Config:
    return Config(aislar_lectura=False)


def test_firma_valida_con_raiz_configurada(tmp_path, pki):
    cfg = Config(aislar_lectura=False, firma_raices=(_raiz(tmp_path, pki.ca),))
    avisos = firmas.verificar(firmar(TEXTO, pki.llave, pki.hoja), cfg, AHORA)
    assert _codigos(avisos) == [firmas.VALIDA]
    assert avisos[0].detalle == "capa 1 firmante 1/1: sha256-ecdsa; revocacion_no_consultada"


def test_firma_integra_sin_raices_no_es_confiable(cfg, pki):
    avisos = firmas.verificar(firmar(TEXTO, pki.llave, pki.hoja), cfg, AHORA)
    assert _codigos(avisos) == [firmas.INTEGRA_SIN_CONFIANZA]
    assert avisos[0].detalle.endswith("sin_raices_configuradas")


def test_firma_de_otra_autoridad_no_llega_a_la_raiz(tmp_path, pki):
    cfg = Config(aislar_lectura=False, firma_raices=(_raiz(tmp_path, pki.otra_ca),))
    avisos = firmas.verificar(firmar(TEXTO, pki.llave, pki.hoja), cfg, AHORA)
    assert _motivos(avisos) == [(firmas.INTEGRA_SIN_CONFIANZA, "cadena_no_confiable")]


def test_intermedio_incluido_en_la_firma_completa_la_cadena(tmp_path, pki):
    llave_intermedia = ec.generate_private_key(ec.SECP256R1())
    intermedia = certificado("CA intermedia", llave_intermedia, (pki.ca, pki.llave_ca), ca=True)
    llave = ec.generate_private_key(ec.SECP256R1())
    hoja = certificado(FIRMANTE, llave, (intermedia, llave_intermedia))
    cfg = Config(aislar_lectura=False, firma_raices=(_raiz(tmp_path, pki.ca),))
    assert _codigos(firmas.verificar(firmar(TEXTO, llave, hoja), cfg, AHORA)) == [firmas.INTEGRA_SIN_CONFIANZA]
    assert _codigos(firmas.verificar(firmar(TEXTO, llave, hoja, cadena=(intermedia,)), cfg, AHORA)) == [firmas.VALIDA]


def test_contenido_alterado(cfg, pki):
    alterado = firmar(TEXTO, pki.llave, pki.hoja).replace(b"30 por ciento", b"90 por ciento")
    avisos = firmas.verificar(alterado, cfg, AHORA)
    assert _codigos(avisos) == [firmas.ALTERADA] and avisos[0].detalle.endswith("contenido")
    assert firmas.ALTERADA in firmas.HALLAZGOS


def test_firma_de_otra_llave_es_alterada(cfg, pki):
    impostora = ec.generate_private_key(ec.SECP256R1())
    avisos = firmas.verificar(firmar(TEXTO, impostora, pki.hoja), cfg, AHORA)
    assert _codigos(avisos) == [firmas.ALTERADA] and avisos[0].detalle.endswith("firma")


def test_rsa_pss_y_pkcs1(cfg, pki, llave_rsa):
    hoja = certificado(FIRMANTE, llave_rsa, (pki.ca, pki.llave_ca))
    for esquema, nombre in (("pss", "sha384-rsa_pss"), ("pkcs1", "sha384-rsa")):
        avisos = firmas.verificar(firmar(TEXTO, llave_rsa, hoja, hash_="sha384", esquema=esquema), cfg, AHORA)
        assert _codigos(avisos) == [firmas.INTEGRA_SIN_CONFIANZA] and nombre in avisos[0].detalle


@pytest.mark.parametrize("hash_", ["sha1", "md5"])
def test_algoritmo_debil_se_rechaza(cfg, pki, llave_rsa, hash_):
    hoja = certificado(FIRMANTE, llave_rsa, (pki.ca, pki.llave_ca))
    avisos = firmas.verificar(firmar(TEXTO, llave_rsa, hoja, hash_=hash_, esquema="pkcs1"), cfg, AHORA)
    assert _codigos(avisos) == [firmas.ALGORITMO_DEBIL] and avisos[0].detalle.endswith(hash_)


def test_llave_rsa_corta_es_debil(cfg, pki):
    corta = rsa.generate_private_key(public_exponent=65537, key_size=1024)
    hoja = certificado(FIRMANTE, corta, (pki.ca, pki.llave_ca))
    avisos = firmas.verificar(firmar(TEXTO, corta, hoja, esquema="pkcs1"), cfg, AHORA)
    assert _codigos(avisos) == [firmas.ALGORITMO_DEBIL] and avisos[0].detalle.endswith("rsa_1024")


def test_p7m_alterado_sin_certificados_sigue_alterado(cfg, pki):
    sin_certificados = firmar(TEXTO, pki.llave, pki.hoja, certificados=False)
    assert _motivos(firmas.verificar(sin_certificados.replace(b"30 por", b"90 por"), cfg, AHORA)) == [
        (firmas.ALTERADA, "contenido")]
    assert _motivos(firmas.verificar(sin_certificados, cfg, AHORA)) == [(firmas.ANOMALA, "sin_certificado")]


def test_digest_algorithm_cambiado_es_anomalo(cfg, pki):
    no_soportado = firmar(TEXTO, pki.llave, pki.hoja, digest_declarado="1.2.3.4.5")
    assert _motivos(firmas.verificar(no_soportado.replace(b"30 por", b"90 por"), cfg, AHORA)) == [
        (firmas.ANOMALA, "algoritmo_no_soportado")]
    otro_soportado = firmar(TEXTO, pki.llave, pki.hoja, digest_declarado="sha512")
    assert _motivos(firmas.verificar(otro_soportado, cfg, AHORA)) == [(firmas.ANOMALA, "algoritmo_no_coincide")]
    protegido_distinto = firmar(TEXTO, pki.llave, pki.hoja, protegido="sha384")
    assert _motivos(firmas.verificar(protegido_distinto, cfg, AHORA)) == [(firmas.ANOMALA, "algoritmo_no_coincide")]
    protegido_igual = firmar(TEXTO, pki.llave, pki.hoja, protegido="sha256")
    assert _codigos(firmas.verificar(protegido_igual, cfg, AHORA)) == [firmas.INTEGRA_SIN_CONFIANZA]
    assert firmas.ANOMALA in firmas.HALLAZGOS


def test_p7m_sin_firmantes_es_anomalo(cfg, pki):
    vacio = firmar(TEXTO, pki.llave, pki.hoja, firmantes=0)
    assert [(a.codigo, a.detalle) for a in firmas.verificar(vacio, cfg, AHORA)] == [
        (firmas.ANOMALA, "capa 1: sin_firmantes")]


def test_estructura_corrupta_es_anomala(cfg, pki):
    rota = firmar(TEXTO, pki.llave, pki.hoja)[:-40]
    assert _codigos(firmas.verificar(rota, cfg, AHORA)) == [firmas.ANOMALA]
    assert [a.detalle for a in firmas.verificar(gm.p7m(TEXTO), cfg, AHORA)] == ["capa 1: sin_firmantes"]


def test_certificado_con_llave_de_otro_tipo_es_anomalo(cfg, pki, llave_rsa):
    hoja_rsa = certificado(FIRMANTE, llave_rsa, (pki.ca, pki.llave_ca))
    assert _motivos(firmas.verificar(firmar(TEXTO, pki.llave, hoja_rsa), cfg, AHORA)) == [
        (firmas.ANOMALA, "llave_no_corresponde")]


def test_certificado_vencido_en_la_recepcion(cfg, pki):
    llave = ec.generate_private_key(ec.SECP256R1())
    vencido = certificado(FIRMANTE, llave, (pki.ca, pki.llave_ca), desde=-400, hasta=-10)
    firmado = firmar(TEXTO, llave, vencido, fecha_firma=AHORA - timedelta(days=100))
    avisos = firmas.verificar(firmado, cfg, AHORA)
    assert _codigos(avisos) == [firmas.CERTIFICADO_VENCIDO] and avisos[0].detalle.endswith("en_recepcion")
    firmado_tarde = firmar(TEXTO, llave, vencido, fecha_firma=AHORA - timedelta(days=5))
    assert firmas.verificar(firmado_tarde, cfg, AHORA)[0].detalle.endswith("en_fecha_de_firma")


def test_certificado_sin_uso_de_firma(cfg, pki):
    llave = ec.generate_private_key(ec.SECP256R1())
    cifrado = certificado(FIRMANTE, llave, (pki.ca, pki.llave_ca), uso_firma=False)
    assert _motivos(firmas.verificar(firmar(TEXTO, llave, cifrado), cfg, AHORA)) == [
        (firmas.CERTIFICADO_NO_APTO, "uso_de_llave")]


@pytest.mark.parametrize("usos, esperado", [
    ([ExtendedKeyUsageOID.SERVER_AUTH], (firmas.CERTIFICADO_NO_APTO, "uso_extendido")),
    ([ExtendedKeyUsageOID.CLIENT_AUTH, ExtendedKeyUsageOID.EMAIL_PROTECTION],
     (firmas.INTEGRA_SIN_CONFIANZA, "sin_raices_configuradas")),
    ([DOCUMENT_SIGNING], (firmas.INTEGRA_SIN_CONFIANZA, "sin_raices_configuradas")),
    ([ExtendedKeyUsageOID.ANY_EXTENDED_KEY_USAGE], (firmas.INTEGRA_SIN_CONFIANZA, "sin_raices_configuradas")),
])
def test_uso_extendido_del_certificado(cfg, pki, usos, esperado):
    llave = ec.generate_private_key(ec.SECP256R1())
    cert = certificado(FIRMANTE, llave, (pki.ca, pki.llave_ca), usos_extendidos=usos)
    assert _motivos(firmas.verificar(firmar(TEXTO, llave, cert), cfg, AHORA)) == [esperado]


def test_certificado_de_ca_no_es_apto_para_firmar(tmp_path, pki):
    llave = ec.generate_private_key(ec.SECP256R1())
    ca_firmante = certificado("CA que firma", llave, (pki.ca, pki.llave_ca), ca=True, ca_que_firma=True)
    cfg = Config(aislar_lectura=False, firma_raices=(_raiz(tmp_path, pki.ca),))
    assert _motivos(firmas.verificar(firmar(TEXTO, llave, ca_firmante), cfg, AHORA)) == [
        (firmas.CERTIFICADO_NO_APTO, "certificado_de_ca")]
    assert firmas.CERTIFICADO_NO_APTO not in firmas.HALLAZGOS


def test_detalle_sin_datos_del_firmante(tmp_path, pki):
    cfg = Config(aislar_lectura=False, firma_raices=(_raiz(tmp_path, pki.ca),))
    for avisos in (firmas.verificar(firmar(TEXTO, pki.llave, pki.hoja), cfg, AHORA),
                   firmas.verificar(firmar(TEXTO, pki.llave, pki.hoja).replace(b"30 por", b"90 por"), cfg, AHORA)):
        for aviso in avisos:
            assert "Ana" not in aviso.detalle and "1012345678" not in aviso.detalle and "CA de" not in aviso.detalle


def test_p7s_desacoplado_con_y_sin_su_documento(cfg, pki):
    firma = firmar(TEXTO, pki.llave, pki.hoja, acoplada=False)
    con = firmas.verificar(firma, cfg, AHORA, TEXTO, "anx_doc")
    assert _codigos(con) == [firmas.INTEGRA_SIN_CONFIANZA] and con[0].detalle.startswith("capa 1 desacoplada de anx_doc")
    assert _codigos(firmas.verificar(firma, cfg, AHORA, TEXTO + b" ")) == [firmas.ALTERADA]
    sin = firmas.verificar(firma, cfg, AHORA)
    assert [(a.codigo, a.detalle) for a in sin] == [(firmas.NO_VERIFICABLE, "capa 1: documento_no_recibido")]
    assert firmas.NO_VERIFICABLE not in firmas.HALLAZGOS


def test_cms_cifrado_no_tiene_firma_que_verificar(cfg):
    sobre = cms.EnvelopedData({
        "version": "v0", "recipient_infos": [],
        "encrypted_content_info": {"content_type": "data",
                                   "content_encryption_algorithm": {"algorithm": "aes256_cbc",
                                                                    "parameters": b"\x00" * 16},
                                   "encrypted_content": b"\x01" * 32},
    })
    cifrado = cms.ContentInfo({"content_type": "enveloped_data", "content": sobre}).dump()
    assert firmas.verificar(cifrado, cfg, AHORA) == []
    doc = extraer_en_trabajador(cifrado, detectar_mime(cifrado, "x.p7m"), "x.p7m", cfg, 0, None)
    assert (doc.estado, doc.motivo) == (Estado.PROTEGIDO, "cms_cifrado")


def test_firma_sobre_firma_verifica_cada_capa(cfg, pki):
    interna = firmar(TEXTO, pki.llave, pki.hoja)
    externa = firmar(interna, pki.llave, pki.hoja)
    avisos = firmas.verificar(externa, cfg, AHORA)
    assert [a.detalle.split(":")[0] for a in avisos] == ["capa 1 firmante 1/1", "capa 2 firmante 1/1"]
    assert set(_codigos(avisos)) == {firmas.INTEGRA_SIN_CONFIANZA}


def test_tope_de_firmantes(cfg, pki, monkeypatch):
    """Pasar el tope técnico no es un hallazgo: la firma queda no verificable, con aviso."""
    monkeypatch.setattr(firmas, "MAX_FIRMANTES", 3)
    avisos = firmas.verificar(firmar(TEXTO, pki.llave, pki.hoja, firmantes=4), cfg, AHORA)
    assert [(a.codigo, a.detalle) for a in avisos] == [(firmas.NO_VERIFICABLE, "capa 1: demasiados_firmantes=4")]
    assert not {a.codigo for a in avisos} & firmas.HALLAZGOS


def test_el_contenido_se_resume_una_vez_por_algoritmo(cfg, pki, monkeypatch):
    original, llamadas = hashlib.new, []

    def contar(nombre, datos=b"", **k):
        if datos == TEXTO:
            llamadas.append(nombre)
        return original(nombre, datos, **k)

    firmado = firmar(TEXTO, pki.llave, pki.hoja, firmantes=3)
    monkeypatch.setattr(firmas.hashlib, "new", contar)
    avisos = firmas.verificar(firmado, cfg, AHORA)
    assert _codigos(avisos) == [firmas.INTEGRA_SIN_CONFIANZA] * 3 and llamadas == ["sha256"]


def test_presupuesto_agotado_no_es_verificable(cfg, pki):
    avisos = firmas.verificar(firmar(TEXTO, pki.llave, pki.hoja), cfg, AHORA, tiempo_s=0)
    assert _motivos(avisos) == [(firmas.NO_VERIFICABLE, "tiempo_agotado")]


def test_pdf_firmado_integro_alterado_y_con_contenido_suelto_agregado(cfg, pki):
    pdf = pdf_firmado(pki)
    assert _codigos(firmas.verificar(pdf, cfg, AHORA)) == [firmas.INTEGRA_SIN_CONFIANZA]
    alterado = pdf[:20] + bytes([pdf[20] ^ 1]) + pdf[21:]
    assert _codigos(firmas.verificar(alterado, cfg, AHORA)) == [firmas.ALTERADA]
    suelto = pdf + b"3 0 obj\n<< /Annot >>\nendobj\n%%EOF\n"
    assert _codigos(firmas.verificar(suelto, cfg, AHORA)) == [firmas.INTEGRA_SIN_CONFIANZA, firmas.COBERTURA_PARCIAL]


def test_pdf_con_contenido_nuevo_despues_de_firmar_es_hallazgo(cfg, pki):
    avisos = firmas.verificar(con_contenido_nuevo(pdf_firmado(pki)), cfg, AHORA)
    assert _codigos(avisos) == [firmas.INTEGRA_SIN_CONFIANZA, firmas.COBERTURA_PARCIAL]
    assert firmas.COBERTURA_PARCIAL in firmas.HALLAZGOS


@pytest.mark.parametrize("con_raices", [False, True])
def test_pdf_modificado_y_refirmado_con_autofirmado_no_se_limpia(tmp_path, pki, con_raices):
    llave = ec.generate_private_key(ec.SECP256R1())
    autofirmado = certificado("Firmante autofirmado", llave)
    pdf = firmar_pdf(con_contenido_nuevo(pdf_firmado(pki)), llave, autofirmado, campo=True)
    cfg = Config(aislar_lectura=False, firma_raices=(_raiz(tmp_path, pki.ca),) if con_raices else ())
    original = firmas.VALIDA if con_raices else firmas.INTEGRA_SIN_CONFIANZA
    assert _codigos(firmas.verificar(pdf, cfg, AHORA)) == [original, firmas.INTEGRA_SIN_CONFIANZA,
                                                            firmas.COBERTURA_PARCIAL]


@pytest.mark.parametrize("con_raices", [False, True])
def test_pdf_que_solo_agrega_una_segunda_firma_valida_no_es_hallazgo(tmp_path, pki, con_raices):
    llave = ec.generate_private_key(ec.SECP256R1())
    segundo = certificado("Segundo firmante", llave, (pki.ca, pki.llave_ca))
    pdf = firmar_pdf(pdf_firmado(pki), llave, segundo, campo=True)
    cfg = Config(aislar_lectura=False, firma_raices=(_raiz(tmp_path, pki.ca),) if con_raices else ())
    esperado = firmas.VALIDA if con_raices else firmas.INTEGRA_SIN_CONFIANZA
    assert _codigos(firmas.verificar(pdf, cfg, AHORA)) == [esperado, esperado]


def test_pdf_que_solo_agrega_dss_no_es_hallazgo(cfg, pki):
    pdf = con_dss(pdf_firmado(pki), pki.ca)
    assert _codigos(firmas.verificar(pdf, cfg, AHORA)) == [firmas.INTEGRA_SIN_CONFIANZA]
    llave = ec.generate_private_key(ec.SECP256R1())
    segundo = certificado("Segundo firmante", llave, (pki.ca, pki.llave_ca))
    con_todo = con_dss(firmar_pdf(pdf, llave, segundo, campo=True), segundo)
    assert _codigos(firmas.verificar(con_todo, cfg, AHORA)) == [firmas.INTEGRA_SIN_CONFIANZA] * 2


def test_pdf_con_campo_de_firma_sin_firmar_pero_con_apariencia_es_hallazgo(cfg, pki):
    pdf = pdf_firmado(pki)
    e, numero = estructura(pdf), libre(pdf)
    dibujo = b"BT /F1 24 Tf 60 700 Td (APROBADO) Tj ET"
    agregado = revision(pdf, {
        numero: b"<< /Type /Annot /Subtype /Widget /FT /Sig /T (Sello) /Rect [0 0 612 792] /P %d 0 R "
                b"/AP << /N %d 0 R >> >>" % (e["pagina"], numero + 1),
        numero + 1: b"<< /Type /XObject /Subtype /Form /BBox [0 0 612 792] /Length %d >>\nstream\n%s\nendstream"
                    % (len(dibujo), dibujo),
        e["pagina"]: con_claves(e["cuerpo_pagina"], b"/Annots [%d 0 R]" % numero),
    })
    assert _codigos(firmas.verificar(agregado, cfg, AHORA)) == [firmas.INTEGRA_SIN_CONFIANZA,
                                                                 firmas.COBERTURA_PARCIAL]


def test_pdf_que_llena_un_objeto_referenciado_antes_de_firmar_es_hallazgo(cfg, pki):
    base = gm.pdf([["Oficio con una referencia pendiente."]])
    e, numero = estructura(base), libre(base) + 5
    preparado = revision(base, {e["pagina"]: con_claves(e["cuerpo_pagina"], b"/Annots [%d 0 R]" % numero)})
    lleno = revision(pdf_firmado(pki, preparado), {
        numero: b"<< /Type /Annot /Subtype /FreeText /Rect [50 650 550 750] /Contents (Perdida del 90 por ciento) "
                b"/DA (/Helv 18 Tf 0 g) >>"})
    assert _codigos(firmas.verificar(lleno, cfg, AHORA)) == [firmas.INTEGRA_SIN_CONFIANZA, firmas.COBERTURA_PARCIAL]


def test_p7m_que_envuelve_un_pdf_firmado_verifica_ambas(cfg, pki):
    avisos = firmas.verificar(firmar(pdf_firmado(pki), pki.llave, pki.hoja), cfg, AHORA)
    assert [a.detalle.split(" firmante")[0] for a in avisos] == ["capa 1", "pdf firma 1"]


def test_pdf_con_mas_firmas_que_el_tope_queda_sin_verificar_sin_hallazgo(cfg):
    """Pasar el tope técnico no convierte un documento en hallazgo: la firma queda no verificable, con aviso."""
    rangos = b"".join(b"/ByteRange [0 %d %d 10]\n" % (10 + i, 20 + i) for i in range(firmas.MAX_FIRMAS_PDF + 1))
    pdf = gm.pdf([["Oficio."]]) + rangos
    avisos = firmas.verificar(pdf, cfg, AHORA)
    assert [(a.codigo, a.detalle) for a in avisos] == [
        (firmas.NO_VERIFICABLE, f"pdf: demasiadas_firmas={firmas.MAX_FIRMAS_PDF + 1}")]
    assert not {a.codigo for a in avisos} & firmas.HALLAZGOS


def test_pdf_con_30_firmas_verifica_todas(cfg, pki):
    pdf = pdf_firmado(pki)
    for _ in range(29):
        pdf = firmar_pdf(pdf, pki.llave, pki.hoja)
    assert _codigos(firmas.verificar(pdf, cfg, AHORA)) == [firmas.INTEGRA_SIN_CONFIANZA] * 30


def _crl(pki: Pki, revocados: list[x509.Certificate], ruta, *, emitida: timedelta = timedelta(days=1),
         punto: x509.IssuingDistributionPoint | None = None):
    constructor = (x509.CertificateRevocationListBuilder().issuer_name(pki.ca.subject)
                   .last_update(AHORA - emitida).next_update(AHORA + timedelta(days=7)))
    for cert in revocados:
        constructor = constructor.add_revoked_certificate(x509.RevokedCertificateBuilder().serial_number(
            cert.serial_number).revocation_date(AHORA - timedelta(hours=1)).build())
    if punto is not None:
        constructor = constructor.add_extension(punto, critical=True)
    ruta.write_bytes(constructor.sign(pki.llave_ca, hashes.SHA256()).public_bytes(serialization.Encoding.PEM))
    return ruta


def _punto(**opciones) -> x509.IssuingDistributionPoint:
    valores = {"full_name": None, "relative_name": None, "only_contains_user_certs": False,
               "only_contains_ca_certs": False, "only_some_reasons": None, "indirect_crl": False,
               "only_contains_attribute_certs": False, **opciones}
    return x509.IssuingDistributionPoint(**valores)


def test_revocacion_local(tmp_path, pki):
    raiz = _raiz(tmp_path, pki.ca)
    firmado = firmar(TEXTO, pki.llave, pki.hoja)
    sin_crl = Config(aislar_lectura=False, firma_raices=(raiz,), firma_revocacion="local")
    assert firmas.verificar(firmado, sin_crl, AHORA)[0].detalle.endswith("revocacion_desconocida")
    vigente = Config(aislar_lectura=False, firma_raices=(raiz,), firma_revocacion="local",
                     firma_crls=(_crl(pki, [], tmp_path / "vigente.crl"),))
    assert _codigos(firmas.verificar(firmado, vigente, AHORA)) == [firmas.VALIDA]
    revocado = vigente.model_copy(update={"firma_crls": (_crl(pki, [pki.hoja], tmp_path / "revocado.crl"),)})
    assert _codigos(firmas.verificar(firmado, revocado, AHORA)) == [firmas.CERTIFICADO_REVOCADO]


@pytest.mark.parametrize("orden", [0, 1])
def test_se_usa_la_crl_mas_reciente(tmp_path, pki, orden):
    antigua = _crl(pki, [pki.hoja], tmp_path / "antigua.crl", emitida=timedelta(days=2))
    reciente = _crl(pki, [], tmp_path / "reciente.crl", emitida=timedelta(hours=1))
    crls = (antigua, reciente) if orden else (reciente, antigua)
    cfg = Config(aislar_lectura=False, firma_raices=(_raiz(tmp_path, pki.ca),), firma_revocacion="local",
                 firma_crls=crls)
    assert _codigos(firmas.verificar(firmar(TEXTO, pki.llave, pki.hoja), cfg, AHORA)) == [firmas.VALIDA]


@pytest.mark.parametrize("punto, revocados, esperado", [
    (_punto(only_contains_ca_certs=True), True, "revocacion_desconocida"),
    (_punto(only_contains_user_certs=True), True, "revocado"),
    (_punto(only_some_reasons=frozenset({x509.ReasonFlags.key_compromise})), False, "revocacion_desconocida"),
    (_punto(only_some_reasons=frozenset({x509.ReasonFlags.key_compromise})), True, "revocado"),
    (_punto(full_name=[x509.UniformResourceIdentifier("http://crl.otro-punto.invalid/a.crl")]), True,
     "revocacion_desconocida"),
])
def test_crl_con_punto_de_distribucion_emisor(tmp_path, pki, punto, revocados, esperado):
    crl = _crl(pki, [pki.hoja] if revocados else [], tmp_path / "parcial.crl", punto=punto)
    cfg = Config(aislar_lectura=False, firma_raices=(_raiz(tmp_path, pki.ca),), firma_revocacion="local",
                 firma_crls=(crl,))
    assert firmas.verificar(firmar(TEXTO, pki.llave, pki.hoja), cfg, AHORA)[0].detalle.endswith(esperado)


def _respondedor(pki: Pki, consultas: list | None = None, *, estado=ocsp.OCSPCertStatus.GOOD,
                 desde: timedelta = timedelta(0), hasta: timedelta | None = timedelta(days=1), nonce="eco",
                 firmante: tuple | None = None):
    def responder(url, tiempo_s, cuerpo=None):
        if consultas is not None:
            consultas.append(url)
        solicitud = ocsp.load_der_ocsp_request(cuerpo)
        assert solicitud.serial_number == pki.hoja.serial_number
        ahora = datetime.now(UTC)
        revocacion = (ahora - timedelta(hours=1), None) if estado == ocsp.OCSPCertStatus.REVOKED else (None, None)
        cert, llave = firmante or (pki.ca, pki.llave_ca)
        constructor = (ocsp.OCSPResponseBuilder()
                       .add_response(pki.hoja, pki.ca, hashes.SHA256(), estado, ahora + desde,
                                     None if hasta is None else ahora + hasta, *revocacion)
                       .responder_id(ocsp.OCSPResponderEncoding.HASH, cert))
        if firmante:
            constructor = constructor.certificates([cert])
        if nonce == "eco":
            constructor = constructor.add_extension(
                solicitud.extensions.get_extension_for_class(x509.OCSPNonce).value, critical=False)
        elif nonce:
            constructor = constructor.add_extension(x509.OCSPNonce(nonce), critical=False)
        return constructor.sign(llave, hashes.SHA256()).public_bytes(serialization.Encoding.DER)

    return responder


def _en_linea(tmp_path, pki: Pki) -> Config:
    return Config(aislar_lectura=False, firma_raices=(_raiz(tmp_path, pki.ca),), firma_revocacion="en_linea")


@pytest.mark.parametrize("estado, esperado", [(ocsp.OCSPCertStatus.GOOD, firmas.VALIDA),
                                              (ocsp.OCSPCertStatus.REVOKED, firmas.CERTIFICADO_REVOCADO)])
def test_revocacion_en_linea_por_ocsp(tmp_path, pki, monkeypatch, estado, esperado):
    consultas = []
    monkeypatch.setattr(firmas, "_descargar", _respondedor(pki, consultas, estado=estado))
    assert _codigos(firmas.verificar(firmar(TEXTO, pki.llave, pki.hoja), _en_linea(tmp_path, pki), AHORA)) == [
        esperado]
    assert consultas == [URL_OCSP]


@pytest.mark.parametrize("opciones, esperado", [
    ({}, "revocacion_consultada"),
    ({"desde": timedelta(days=1), "hasta": timedelta(days=2)}, "revocacion_desconocida"),
    ({"desde": -timedelta(hours=3), "hasta": -timedelta(hours=2)}, "revocacion_desconocida"),
    ({"desde": -timedelta(hours=2), "hasta": None}, "revocacion_desconocida"),
    ({"desde": -timedelta(minutes=10), "hasta": None}, "revocacion_consultada"),
    ({"nonce": None}, "revocacion_consultada"),
    ({"nonce": b"\x07" * 16}, "revocacion_desconocida"),
])
def test_vigencia_y_nonce_de_la_respuesta_ocsp(tmp_path, pki, monkeypatch, opciones, esperado):
    monkeypatch.setattr(firmas, "_descargar", _respondedor(pki, **opciones))
    avisos = firmas.verificar(firmar(TEXTO, pki.llave, pki.hoja), _en_linea(tmp_path, pki), AHORA)
    assert avisos[0].detalle.endswith(esperado)


@pytest.mark.parametrize("usos, de_la_ca, esperado", [
    ([ExtendedKeyUsageOID.OCSP_SIGNING], True, "revocacion_consultada"),
    ([ExtendedKeyUsageOID.CLIENT_AUTH], True, "revocacion_desconocida"),
    ([ExtendedKeyUsageOID.OCSP_SIGNING], False, "revocacion_desconocida"),
])
def test_respondedor_ocsp_delegado(tmp_path, pki, monkeypatch, usos, de_la_ca, esperado):
    llave = ec.generate_private_key(ec.SECP256R1())
    emisor = (pki.ca, pki.llave_ca) if de_la_ca else (pki.otra_ca, pki.llave_otra_ca)
    delegado = certificado("Respondedor OCSP", llave, emisor, usos_extendidos=usos)
    monkeypatch.setattr(firmas, "_descargar", _respondedor(pki, firmante=(delegado, llave)))
    avisos = firmas.verificar(firmar(TEXTO, pki.llave, pki.hoja), _en_linea(tmp_path, pki), AHORA)
    assert avisos[0].detalle.endswith(esperado)


def test_la_respuesta_ocsp_se_guarda_en_la_cache_del_proceso(tmp_path, pki, monkeypatch):
    consultas = []
    monkeypatch.setattr(firmas, "_descargar", _respondedor(pki, consultas))
    cfg = _en_linea(tmp_path, pki)
    for _ in range(3):
        assert _codigos(firmas.verificar(firmar(TEXTO, pki.llave, pki.hoja), cfg, AHORA)) == [firmas.VALIDA]
    assert consultas == [URL_OCSP]


def test_sin_revocacion_ni_raices_no_hay_consultas_de_red(cfg, pki, monkeypatch):
    monkeypatch.setattr(firmas, "_descargar", lambda *a, **k: pytest.fail("consulta de red"))
    firmas.verificar(firmar(TEXTO, pki.llave, pki.hoja), cfg, AHORA)
    en_linea_sin_raices = Config(aislar_lectura=False, firma_revocacion="en_linea")
    firmas.verificar(firmar(TEXTO, pki.llave, pki.hoja), en_linea_sin_raices, AHORA)


def test_configuracion_de_firma_invalida(tmp_path):
    with pytest.raises(ValueError):
        Config(firma_revocacion="siempre")
    with pytest.raises(ValueError):
        Config(firma_raices=(tmp_path / "no_existe.pem",))


def _hijos(contenido: bytes, nombre: str, cfg: Config, recepcion: datetime = AHORA):
    doc = extraer_en_trabajador(contenido, detectar_mime(contenido, nombre), nombre, cfg, 0, None, (), recepcion)
    return [(a.codigo, a.sufijo) for a in doc.avisos if a.codigo.startswith("firma_")], doc


def test_p7m_dentro_de_un_zip_se_verifica_al_extraer(cfg, pki):
    documento = gm.pdf([["Acta firmada dentro de un comprimido."]])
    contenido = gm.zip_de({"acta.pdf.p7m": firmar(documento, pki.llave, pki.hoja)})
    assert _hijos(contenido, "s.zip", cfg)[0] == [(firmas.INTEGRA_SIN_CONFIANZA, "1")]


def test_pdf_firmado_dentro_de_un_zip_se_verifica_al_extraer(cfg, pki):
    pdf = pdf_firmado(pki)
    alterado = pdf[:20] + bytes([pdf[20] ^ 1]) + pdf[21:]
    contenido = gm.zip_de({"nota.txt": b"Soportes adjuntos.", "acta.pdf": pdf, "oficio.pdf": alterado,
                           "cambiado.pdf": con_contenido_nuevo(pdf)})
    assert _hijos(contenido, "s.zip", cfg)[0] == [
        (firmas.INTEGRA_SIN_CONFIANZA, "2"), (firmas.ALTERADA, "3"),
        (firmas.INTEGRA_SIN_CONFIANZA, "4"), (firmas.COBERTURA_PARCIAL, "4")]


def test_p7s_dentro_de_un_zip_se_empareja_por_contenido(cfg, pki):
    documento = gm.pdf([["Oficio con firma desacoplada dentro de un comprimido."]])
    firma = firmar(documento, pki.llave, pki.hoja, acoplada=False)
    contenido = gm.zip_de({"documento_1.pdf": documento, "oficio.pdf.p7s": firma})
    avisos, doc = _hijos(contenido, "s.zip", cfg)
    assert avisos == [(firmas.INTEGRA_SIN_CONFIANZA, "2")]
    assert "desacoplada de entrada 1" in next(a.detalle for a in doc.avisos if a.codigo == firmas.INTEGRA_SIN_CONFIANZA)


def test_firmados_dentro_de_7z_y_de_correo_se_verifican(cfg, pki):
    salida = io.BytesIO()
    with py7zr.SevenZipFile(salida, "w") as archivo:
        archivo.writestr(pdf_firmado(pki), "acta.pdf")
    assert _hijos(salida.getvalue(), "s.7z", cfg)[0] == [(firmas.INTEGRA_SIN_CONFIANZA, "1")]
    correo = EmailMessage()
    correo["From"] = "remitente@correo-ejemplo.co"
    correo["Subject"] = "Reenvío de acta"
    correo.set_content("Se adjunta el acta firmada.")
    correo.add_attachment(firmar(TEXTO, pki.llave, pki.hoja), maintype="application", subtype="pkcs7-mime",
                          filename="acta.txt.p7m")
    assert _hijos(correo.as_bytes(), "c.eml", cfg)[0] == [(firmas.INTEGRA_SIN_CONFIANZA, "1")]


def test_firmado_dentro_de_un_contenedor_se_evalua_en_la_fecha_de_recepcion(cfg, pki):
    llave = ec.generate_private_key(ec.SECP256R1())
    vencido_hoy = certificado(FIRMANTE, llave, (pki.ca, pki.llave_ca), desde=-30, hasta=-2)
    contenido = gm.zip_de({"acta.txt.p7m": firmar(TEXTO, llave, vencido_hoy, fecha_firma=AHORA - timedelta(days=10))})
    assert _hijos(contenido, "s.zip", cfg, AHORA - timedelta(days=5))[0] == [(firmas.INTEGRA_SIN_CONFIANZA, "1")]
    assert _hijos(contenido, "s.zip", cfg)[0] == [(firmas.CERTIFICADO_VENCIDO, "1")]


class _OCR:
    def leer_imagen(self, contenido, mime, opciones=None):
        return resultado_sintetico("Texto reconocido por OCR.", 0.95)


def _leer(tmp_path, cfg, anexos):
    almacen = AlmacenDocumentosLocal(tmp_path / "almacen")
    s, contenidos = crear_solicitud(Canal.CORREO, asunto="Asunto", cuerpo="Cuerpo", anexos=anexos)
    registrada, _ = registrar(s, contenidos, almacen)
    pasos = decidir_lectura(registrada, cfg)
    resultado = Lector(cfg, almacen, _OCR()).ejecutar(registrada, pasos)
    return registrada, pasos, resultado


def _de_firma(resultado):
    return [e for e in resultado.errores if e.codigo.startswith("firma_")]


def test_lectura_firma_alterada_no_impide_leer_el_contenido(tmp_path, cfg, pki):
    documento = b"Sentencia notificada con firma digital y texto suficiente para leer."
    alterado = firmar(documento, pki.llave, pki.hoja).replace(b"Sentencia", b"Sentenzia")
    s, pasos, resultado = _leer(tmp_path, cfg, [("sentencia.txt.p7m", alterado, None)])
    anexo = s.anexos[0]
    assert [(e.documento_id, e.codigo) for e in _de_firma(resultado)] == [(anexo.id, firmas.ALTERADA)]
    assert any("Sentenzia notificada" in t.texto for t in resultado.textos)
    assert estados_anexos(pasos, resultado)[anexo.id].value == "leido"


def test_lectura_p7s_con_su_documento_en_la_misma_solicitud(tmp_path, cfg, pki):
    documento = gm.pdf([["Oficio con firma desacoplada y texto suficiente."]])
    firma = firmar(documento, pki.llave, pki.hoja, acoplada=False)
    s, _, resultado = _leer(tmp_path, cfg, [("oficio.pdf", documento, None), ("oficio.pdf.p7s", firma, None)])
    documento_id, firma_id = s.anexos[0].id, s.anexos[1].id
    avisos = _de_firma(resultado)
    assert [(e.documento_id, e.codigo) for e in avisos] == [(firma_id, firmas.INTEGRA_SIN_CONFIANZA)]
    assert f"desacoplada de {documento_id}" in avisos[0].detalle


@pytest.mark.parametrize("hash_", ["sha256", "sha512"])
def test_lectura_p7s_con_su_documento_renombrado_se_empareja_por_contenido(tmp_path, cfg, pki, hash_):
    documento = gm.pdf([["Oficio firmado que llegó con otro nombre."]])
    firma = firmar(documento, pki.llave, pki.hoja, acoplada=False, hash_=hash_)
    s, _, resultado = _leer(tmp_path, cfg, [("oficio.pdf", gm.pdf([["Otro oficio distinto."]]), None),
                                            ("anexo_1.pdf", documento, None), ("oficio.pdf.p7s", firma, None)])
    avisos = _de_firma(resultado)
    assert [(e.documento_id, e.codigo) for e in avisos] == [(s.anexos[2].id, firmas.INTEGRA_SIN_CONFIANZA)]
    assert f"desacoplada de {s.anexos[1].id}" in avisos[0].detalle


def test_lectura_p7s_con_nombres_repetidos_no_toma_el_primero(tmp_path, cfg, pki):
    documento = gm.pdf([["Oficio firmado: segunda copia con el mismo nombre."]])
    firma = firmar(documento, pki.llave, pki.hoja, acoplada=False)
    s, _, resultado = _leer(tmp_path, cfg, [("oficio.pdf", gm.pdf([["Borrador sin firma."]]), None),
                                            ("oficio.pdf", documento, None), ("oficio.pdf.p7s", firma, None)])
    avisos = _de_firma(resultado)
    assert [e.codigo for e in avisos] == [firmas.INTEGRA_SIN_CONFIANZA]
    assert f"desacoplada de {s.anexos[1].id}" in avisos[0].detalle


def test_lectura_p7s_con_su_documento_alterado_sale_alterado(tmp_path, cfg, pki):
    documento = gm.pdf([["Oficio con firma desacoplada."]])
    firma = firmar(documento, pki.llave, pki.hoja, acoplada=False)
    alterado = gm.pdf([["Oficio con firma desacoplada, alterado."]])
    _, _, resultado = _leer(tmp_path, cfg, [("oficio.pdf", alterado, None), ("oficio.pdf.p7s", firma, None)])
    assert [e.codigo for e in _de_firma(resultado)] == [firmas.ALTERADA]


def test_lectura_p7s_sin_su_documento(tmp_path, cfg, pki):
    firma = firmar(TEXTO, pki.llave, pki.hoja, acoplada=False)
    _, _, resultado = _leer(tmp_path, cfg, [("oficio.pdf.p7s", firma, None)])
    assert {(e.codigo, e.detalle) for e in resultado.errores} >= {
        ("vacio", "firma_desacoplada_sin_contenido"), (firmas.NO_VERIFICABLE, "capa 1: documento_no_recibido")}


def test_lectura_sin_presupuesto_de_firmas_lee_el_contenido(tmp_path, pki):
    cfg = Config(aislar_lectura=False, firma_tiempo_maximo_s=0)
    documento = b"Acta firmada que se lee aunque no haya tiempo para verificar la firma."
    _, _, resultado = _leer(tmp_path, cfg, [("acta.txt.p7m", firmar(documento, pki.llave, pki.hoja), None)])
    assert [(e.codigo, e.detalle) for e in _de_firma(resultado)] == [(firmas.NO_VERIFICABLE, "tiempo_agotado")]
    assert any("Acta firmada" in t.texto for t in resultado.textos)


def test_la_verificacion_de_firmas_no_consume_el_tiempo_de_lectura(tmp_path, pki, monkeypatch):
    def lenta(*argumentos):
        time.sleep(1.2)
        return [Aviso(firmas.INTEGRA_SIN_CONFIANZA, "capa 1 firmante 1/1: sha256-ecdsa; lenta")]

    monkeypatch.setattr(firmas, "verificar", lenta)
    cfg = Config(aislar_lectura=False, tiempo_maximo_solicitud_s=1.0, tiempo_maximo_documento_s=1.0)
    documento = b"Acta firmada con una verificacion lenta y texto suficiente."
    _, _, resultado = _leer(tmp_path, cfg, [("acta.txt.p7m", firmar(documento, pki.llave, pki.hoja), None)])
    assert [e.codigo for e in resultado.errores] == [firmas.INTEGRA_SIN_CONFIANZA]
    assert any("Acta firmada" in t.texto for t in resultado.textos)


def test_lectura_aislada_verifica_en_el_trabajador(tmp_path, pki):
    aislador = aislamiento.Aislador(procesos=1)
    try:
        cfg = Config(firma_raices=(_raiz(tmp_path, pki.ca),))
        almacen = AlmacenDocumentosLocal(tmp_path / "almacen")
        s, contenidos = crear_solicitud(Canal.CORREO, asunto="Asunto", cuerpo="Cuerpo", anexos=[
            ("acta.txt.p7m", firmar(b"Acta de entrega firmada con texto suficiente.", pki.llave, pki.hoja), None)])
        registrada, _ = registrar(s, contenidos, almacen)
        resultado = Lector(cfg, almacen, _OCR(), aislador=aislador).ejecutar(registrada, decidir_lectura(registrada,
                                                                                                         cfg))
    finally:
        aislador.cerrar()
    assert [e.codigo for e in resultado.errores] == [firmas.VALIDA]
    assert any("Acta de entrega" in t.texto for t in resultado.textos)


def _p1_p2(tmp_path, nombre: str, contenido: bytes):
    from radicacion.app.contenedor import construir_p1, construir_p2

    cfg = Config(dir_datos=tmp_path / "datos", proveedor_ocr="simulado", aislar_lectura=False)
    p1 = construir_p1(cfg).p1
    s, contenidos = crear_solicitud(Canal.CORREO, asunto="Queja por demora", anexos=[(nombre, contenido, None)],
                                    cuerpo="Presento queja por la demora en el pago de mi incapacidad.")
    p1.recibir(s, contenidos)
    p1.leer(s.id)
    p2 = construir_p2(cfg)
    return p2.kb.obtener_solicitud(s.id), p2.p2.analizar(s.id)


def test_p7m_alterado_lleva_el_caso_al_radicador_con_hallazgo_de_seguridad(tmp_path, pki):
    documento = b"Oficio de queja firmado digitalmente por la demora en el pago de la incapacidad."
    alterado = firmar(documento, pki.llave, pki.hoja).replace(b"Oficio", b"Ofizio")
    solicitud, caso = _p1_p2(tmp_path, "oficio.txt.p7m", alterado)
    anexo = solicitud.anexos[0]
    assert anexo.hallazgo_firma and not anexo.bloqueado and anexo.lectura.value == "leido"
    assert caso.origen_decision == OrigenDecision.RADICADOR
    assert MotivoRevision.HALLAZGO_SEGURIDAD.value in caso.motivos_revision


def test_pdf_modificado_dentro_de_un_zip_lleva_el_caso_al_radicador(tmp_path, pki):
    solicitud, caso = _p1_p2(tmp_path, "soportes.zip", gm.zip_de({"acta.pdf": con_contenido_nuevo(pdf_firmado(pki))}))
    assert solicitud.anexos[0].hallazgo_firma
    assert MotivoRevision.HALLAZGO_SEGURIDAD.value in caso.motivos_revision


def test_p7m_integro_sin_raices_sigue_el_flujo_normal(tmp_path, pki):
    documento = b"Oficio de queja firmado digitalmente por la demora en el pago de la incapacidad."
    solicitud, caso = _p1_p2(tmp_path, "oficio.txt.p7m", firmar(documento, pki.llave, pki.hoja))
    assert not solicitud.anexos[0].hallazgo_firma
    assert MotivoRevision.HALLAZGO_SEGURIDAD.value not in caso.motivos_revision
