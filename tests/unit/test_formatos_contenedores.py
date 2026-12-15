"""Formatos · contenedores: EML, MSG, P7M/P7S, ZIP y 7z (hijos validados, numerados y con profundidad acotada)."""
from __future__ import annotations

import io
import zipfile
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser

import py7zr
import pytest
from asn1crypto import cms

from muestras import generar_muestras as gm
from radicacion.config import Config
from radicacion.p1_recepcion.correo import MAX_PROFUNDIDAD_MIME, CorreoNoProcesable, parsear_correo, parsear_msg
from radicacion.p1_recepcion.formatos import comprimidos, correo
from radicacion.p1_recepcion.formatos.base import Estado
from radicacion.p1_recepcion.formatos.despacho import extraer_en_trabajador
from radicacion.p1_recepcion.formatos.firmados import desenvolver
from radicacion.seguridad import detectar_mime, validar_anexo

EXE = b"MZ\x90\x00" + b"\x00" * 60


@pytest.fixture
def cfg() -> Config:
    return Config(aislar_lectura=False)


def _extraer(contenido: bytes, cfg: Config, nombre: str = "x", desde: int = 0, hasta: int | None = None):
    return extraer_en_trabajador(contenido, detectar_mime(contenido, nombre), nombre, cfg, desde, hasta)


def hacer_eml(adjuntos: list[tuple[str, bytes, str, str]], cuerpo: str = "Cuerpo del correo interno.") -> bytes:
    m = EmailMessage()
    m["From"] = "remitente@correo-ejemplo.co"
    m["Subject"] = "Correo reenviado"
    m.set_content(cuerpo)
    for nombre, contenido, tipo, subtipo in adjuntos:
        m.add_attachment(contenido, maintype=tipo, subtype=subtipo, filename=nombre)
    return m.as_bytes()


def test_eml_cuerpo_y_adjuntos_con_numeracion(cfg):
    contenido = hacer_eml([("nota.txt", "Texto del adjunto".encode(), "text", "plain"),
                           ("acta.pdf", gm.pdf([["Acta con texto nativo suficiente."]]), "application", "pdf")])
    doc = _extraer(contenido, cfg, "c.eml")
    assert doc.paginas[0].sufijo is None and "Asunto: Correo reenviado" in doc.paginas[0].texto
    assert [(p.sufijo, p.nombre_interno) for p in doc.paginas[1:]] == [("1", "nota.txt"), ("2", "acta.pdf")]


def _con_sellos(contenido: bytes) -> bytes:
    """El mismo correo después de pasar por varios servidores: miles de bytes de sellos antes de From y Subject."""
    sello = b"".join(b"ARC-Seal: i=%d; a=rsa-sha256; d=servidor.example;\r\n b=%s\r\n" % (i, b"QUJD" * 400) for i in range(4))
    return b"Received: from a.example (192.0.2.1) by b.example\r\n with HTTPS; Mon, 5 Jan 2026\r\n" + sello + contenido


def test_eml_con_sellos_largos_se_lee_como_correo(cfg):
    contenido = _con_sellos(hacer_eml([("acta.pdf", gm.pdf([["Acta con texto nativo suficiente."]]), "application", "pdf")]))
    assert detectar_mime(contenido, "NOTIFICACION.eml") == "message/rfc822"
    doc = _extraer(contenido, cfg, "NOTIFICACION.eml")
    assert doc.paginas[0].texto == "De: remitente@correo-ejemplo.co\nAsunto: Correo reenviado\n\nCuerpo del correo interno."
    assert [(p.sufijo, p.nombre_interno) for p in doc.paginas[1:]] == [("1", "acta.pdf")]


def test_texto_con_cabeceras_citadas_en_el_medio_sigue_siendo_texto():
    nota = b"Buenos dias, adjunto lo pedido.\n" + b"relleno " * 600 + b"\nFrom: a@b.co\nSubject: otro\n"
    assert detectar_mime(nota, "nota.txt") == "text/plain"


def test_documento_interno_por_numero():
    pdf, nota = gm.pdf([["Acta."]]), b"Texto"
    eml = _con_sellos(hacer_eml([("nota.txt", nota, "text", "plain"), ("acta.pdf", pdf, "application", "pdf")]))
    assert correo.interno(eml, "message/rfc822", 2) == ("acta.pdf", pdf)
    assert correo.interno(eml, "message/rfc822", 3) is None
    memoria = io.BytesIO()
    with zipfile.ZipFile(memoria, "w") as z:
        z.writestr("acta.pdf", pdf)
    assert comprimidos.interno(memoria.getvalue(), "application/zip", "a.zip", 1, 10**8) == ("acta.pdf", pdf)
    assert comprimidos.interno(memoria.getvalue(), "application/zip", "a.zip", 2, 10**8) is None
    assert comprimidos.interno(b"PK", "application/zip", "a.zip", 1, 10) is None


def test_eml_anidado_respeta_la_profundidad(cfg):
    nivel = hacer_eml([("profundo.txt", b"NIVEL MAS PROFUNDO", "text", "plain")])
    for _ in range(3):
        nivel = hacer_eml([("reenviado.eml", nivel, "application", "octet-stream")])
    doc = _extraer(nivel, Config(max_profundidad_contenedores=3, aislar_lectura=False), "c.eml")
    assert all("NIVEL MAS PROFUNDO" not in p.texto for p in doc.paginas)
    assert ("excedido", "1:1:1:1") in {(a.codigo, a.sufijo) for a in doc.avisos}
    assert any("NIVEL MAS PROFUNDO" in p.texto for p in _extraer(nivel, cfg, "c.eml").paginas)
    menos = _extraer(nivel, Config(max_profundidad_contenedores=4, aislar_lectura=False), "c.eml")
    assert any("NIVEL MAS PROFUNDO" in p.texto for p in menos.paginas)


def _multipart_anidado(niveles: int) -> bytes:
    partes = [b"From: a@correo-ejemplo.co\r\nSubject: anidado\r\nMIME-Version: 1.0\r\n"]
    for i in range(niveles):
        partes.append(f'Content-Type: multipart/mixed; boundary="b{i}"\r\n\r\n--b{i}\r\n'.encode())
    partes.append(b"Content-Type: text/plain\r\n\r\nhola\r\n")
    partes += [f"--b{i}--\r\n".encode() for i in reversed(range(niveles))]
    return b"".join(partes)


@pytest.mark.parametrize("niveles", [MAX_PROFUNDIDAD_MIME + 1, 400, 3000])
def test_correo_con_mime_demasiado_profundo_no_se_procesa(niveles):
    with pytest.raises(CorreoNoProcesable) as error:
        parsear_correo(_multipart_anidado(niveles))
    assert error.value.motivo == "mime_demasiado_profundo"


def test_correo_legitimo_con_reenvios_y_alternativas_se_procesa():
    nivel = hacer_eml([("acta.pdf", gm.pdf([["Acta"]]), "application", "pdf")])
    for _ in range(6):
        m = EmailMessage()
        m["From"] = "remitente@correo-ejemplo.co"
        m["Subject"] = "Reenvío"
        m.set_content("Texto plano")
        m.add_alternative("<p>Texto <b>HTML</b></p>", subtype="html")
        m.add_attachment(BytesParser(policy=policy.default).parsebytes(nivel), filename="reenviado.eml")
        nivel = m.as_bytes()
    assert parsear_correo(_multipart_anidado(MAX_PROFUNDIDAD_MIME - 1)).cuerpo == "hola"
    correo = parsear_correo(nivel)
    assert correo.cuerpo == "Texto plano" and [a.nombre for a in correo.adjuntos] == ["reenviado.eml"]


def test_eml_adjunto_peligroso_queda_bloqueado(cfg):
    doc = _extraer(hacer_eml([("factura.pdf", EXE, "application", "pdf")]), cfg, "c.eml")
    assert len(doc.paginas) == 1
    assert [(a.codigo, a.sufijo) for a in doc.avisos] == [("bloqueado", "1")]
    assert _extraer(hacer_eml([("factura.pdf", EXE, "application", "pdf")]), cfg, "c.eml", desde=2).avisos == []


def test_msg_se_detecta_y_se_lee(cfg):
    adjunto = gm.pdf([["Certificado de incapacidad con texto nativo suficiente."]])
    contenido = gm.msg("juzgado@correo-ejemplo.co", "Notificación", "Cuerpo del MSG con cédula 1.000.912.345.",
                       [("incapacidad.pdf", adjunto, "application/pdf")])
    assert detectar_mime(contenido, "x.msg") == "application/vnd.ms-outlook"
    assert validar_anexo("x.msg", contenido, cfg) == []
    correo = parsear_msg(contenido)
    assert (correo.remitente, correo.asunto) == ("juzgado@correo-ejemplo.co", "Notificación")
    assert correo.fecha and "2026" in correo.fecha
    assert [(a.nombre, a.contenido, a.tipo_mime_declarado) for a in correo.adjuntos] == [
        ("incapacidad.pdf", adjunto, "application/pdf")]
    doc = _extraer(contenido, cfg, "x.msg")
    assert "Cuerpo del MSG" in doc.paginas[0].texto
    assert doc.paginas[1].sufijo == "1" and "Certificado de incapacidad" in doc.paginas[1].texto


def test_msg_sin_cuerpo_y_msg_danado(cfg):
    contenido = gm.cfb({"__properties_version1.0": b"\x00" * 32, "otro": b"x"})
    doc = extraer_en_trabajador(contenido, "application/vnd.ms-outlook", "x.msg", cfg, 0, None)
    assert doc.estado == Estado.LEIDO and doc.paginas[0].texto == ""
    roto = extraer_en_trabajador(b"\xd0\xcf\x11\xe0" + b"\x00" * 600, "application/vnd.ms-outlook", "x.msg", cfg, 0,
                                 None)
    assert roto.estado == Estado.DANADO


def test_ole_de_office_antiguo_queda_en_cuarentena(cfg):
    """Un DOC se lee como datos, pero su original no se sube: queda en cuarentena."""
    doc = gm.cfb({"WordDocument": b"\x00" * 100, "1Table": b"\x00" * 100})
    assert detectar_mime(doc, "viejo.doc") == "application/msword"
    assert any(h.codigo == "office_antiguo" and h.severidad == "cuarentena" for h in validar_anexo("viejo.doc", doc, cfg))


@pytest.mark.parametrize("pem", [False, True])
def test_p7m_se_desenvuelve_y_se_lee_como_su_tipo(cfg, pem):
    interno = gm.pdf([["Sentencia notificada con firma digital."]])
    contenido = gm.p7m(interno, pem=pem)
    assert detectar_mime(contenido, "sentencia.pdf.p7m") == "application/pkcs7-mime"
    assert desenvolver(contenido) == (interno, 0)
    doc = _extraer(contenido, cfg, "sentencia.pdf.p7m")
    assert "Sentencia notificada" in doc.paginas[0].texto and doc.paginas[0].sufijo is None
    assert doc.avisos == []


def test_p7m_doble_firma(cfg):
    interno = gm.pdf([["Documento con dos firmas."]])
    assert desenvolver(gm.p7m(gm.p7m(interno)))[0] == interno


def test_p7m_con_ejecutable_queda_bloqueado(cfg):
    contenido = gm.p7m(EXE)
    assert any(h.severidad == "bloqueante" for h in validar_anexo("factura.pdf.p7m", contenido, cfg))
    assert _extraer(contenido, cfg, "factura.pdf.p7m").estado == Estado.BLOQUEADO


def test_p7s_desacoplado_no_trae_contenido(cfg):
    firmado = cms.SignedData({"version": "v1", "digest_algorithms": [], "encap_content_info": {"content_type": "data"},
                              "signer_infos": []})
    contenido = cms.ContentInfo({"content_type": "signed_data", "content": firmado}).dump()
    doc = _extraer(contenido, cfg, "firma.p7s")
    assert (doc.estado, doc.motivo) == (Estado.VACIO, "firma_desacoplada_sin_contenido")


def test_p7m_corrupto_recupera_el_pdf_tallado():
    interno = gm.pdf([["Texto"]])
    roto = gm.p7m(interno)[:-3]
    recuperado, _ = desenvolver(roto)
    assert recuperado.startswith(b"%PDF-")


def test_zip_lee_entradas_permitidas_en_memoria(cfg):
    contenido = gm.zip_de({"soportes/acta.pdf": gm.pdf([["Acta de entrega con texto suficiente."]]),
                           "soportes/nota.txt": b"Nota del soporte", "soportes/": b""})
    doc = _extraer(contenido, cfg, "s.zip")
    assert [(p.sufijo, p.nombre_interno) for p in doc.paginas] == [("1", "soportes/acta.pdf"),
                                                                    ("2", "soportes/nota.txt")]


def test_zip_entrada_peligrosa_se_bloquea_y_las_demas_se_leen(cfg):
    doc = _extraer(gm.zip_de({"factura.pdf": EXE, "nota.txt": b"Nota legible"}), cfg, "s.zip")
    assert [p.texto for p in doc.paginas] == ["Nota legible"]
    assert ("bloqueado", "1") in {(a.codigo, a.sufijo) for a in doc.avisos}


def test_zip_nombre_cp850_recupera_tildes():
    import zipfile

    from radicacion.seguridad.archivos import nombre_entrada

    info = zipfile.ZipInfo("Petici\xa2n.txt".encode("latin-1").decode("cp437"))
    assert nombre_entrada(info) == "Petición.txt"


def siete_z(entradas: dict[str, bytes], clave: str | None = None, cifrar_encabezado: bool = False) -> bytes:
    salida = io.BytesIO()
    with py7zr.SevenZipFile(salida, "w", password=clave, header_encryption=cifrar_encabezado) as archivo:
        for nombre, datos in entradas.items():
            archivo.writestr(datos, nombre)
    return salida.getvalue()


def test_7z_lee_entradas_en_memoria_y_bloquea_las_peligrosas(cfg):
    contenido = siete_z({"soportes/acta.pdf": gm.pdf([["Acta de entrega con texto suficiente."]]),
                         "soportes/nota.txt": b"Nota del soporte", "factura.pdf": EXE})
    assert detectar_mime(contenido, "s.7z") == "application/x-7z-compressed"
    doc = _extraer(contenido, cfg, "s.7z")
    assert {(p.nombre_interno, p.texto.strip()[:15]) for p in doc.paginas} == {
        ("soportes/acta.pdf", "Acta de entrega"), ("soportes/nota.txt", "Nota del soport")}
    assert ["bloqueado"] == [a.codigo for a in doc.avisos]


@pytest.mark.parametrize("encabezado", [False, True])
def test_7z_cifrado_queda_protegido(cfg, encabezado):
    doc = _extraer(siete_z({"nota.txt": b"secreto"}, clave="clave", cifrar_encabezado=encabezado), cfg, "s.7z")
    assert (doc.estado, doc.motivo) == (Estado.PROTEGIDO, "comprimido_con_clave")


def test_7z_limites_y_danado(monkeypatch):
    from radicacion.seguridad import archivos

    monkeypatch.setattr(archivos, "MAX_BYTES_DESCOMPRIMIDOS", 2 * 1024 * 1024)
    estrecho = Config(tamano_maximo_anexo_mb=1, aislar_lectura=False)
    grande = siete_z({"grande.txt": b"x" * (1024 * 1024 + 1), "nota.txt": b"Nota legible"})
    doc = _extraer(grande, estrecho, "s.7z")
    assert [p.texto for p in doc.paginas] == ["Nota legible"]
    assert [(a.codigo, a.detalle) for a in doc.avisos] == [("excedido", "entrada_demasiado_grande")]
    bomba = siete_z({"a.txt": b"x" * (3 * 1024 * 1024)})
    assert (_extraer(bomba, estrecho, "s.7z").estado, _extraer(bomba, estrecho, "s.7z").motivo) == (
        Estado.EXCEDIDO, "zip_tamano_total")
    assert _extraer(bomba[:40], estrecho, "s.7z").estado == Estado.DANADO


def test_nombre_visible_del_remitente():
    crudo = (b"From: \"Ana Ficticia\" <ana.ficticia@correo.example>\r\nSubject: x\r\n\r\nhola")
    correo = parsear_correo(crudo)
    assert (correo.remitente, correo.remitente_nombre) == ("ana.ficticia@correo.example", "Ana Ficticia")
    assert parsear_correo(b"From: ana@correo.example\r\n\r\nhola").remitente_nombre is None
