"""Extensión que no coincide con el contenido: se corrige si el tipo real es seguro y pasa todas sus validaciones."""
from __future__ import annotations

import io
import zipfile

import pytest

from muestras import generar_muestras as gm
from radicacion.config import Config
from radicacion.dominio.modelos import Anexo, Canal, Solicitud
from radicacion.seguridad import detectar_mime, nombre_con_extension_real, validar_anexo, validar_solicitud

pytestmark = pytest.mark.seguridad
TEXTO = b"Radicado 2026-0001. Solicito copia del dictamen del siniestro."
EXE = b"MZ\x90\x00" + b"\x00" * 200


@pytest.fixture
def cfg() -> Config:
    return Config()


def _codigos(hallazgos, severidad: str | None = None) -> set[str]:
    return {h.codigo for h in hallazgos if severidad is None or h.severidad == severidad}


def _validar(nombre: str, contenido: bytes, cfg: Config):
    return validar_anexo(nombre, contenido, cfg, renombrable=True)


def _docx() -> bytes:
    return gm.docx("Carta", ["Solicito copia del dictamen."], [["Campo", "Valor"]])


def _paquete(entradas: dict[str, bytes]) -> bytes:
    return gm.zip_de(entradas)


BENIGNOS = [
    ("factura.pdf", TEXTO, "factura.txt"),
    ("soportes.docx", _paquete({"nota.txt": b"hola", "dictamen.pdf": gm.pdf([["Dictamen"]])}), "soportes.zip"),
    ("carta.doc", _docx(), "carta.docx"),
    ("carta.xls", _docx(), "carta.docx"),
    ("cuadro.xls", gm.xlsx({"Hoja": [["Campo", "Valor"], ["siniestro", 501234563]]}), "cuadro.xlsx"),
]


@pytest.mark.parametrize("nombre,contenido,real", BENIGNOS)
def test_extension_que_no_coincide_se_corrige_sin_bloquear(cfg, nombre, contenido, real):
    h = _validar(nombre, contenido, cfg)
    assert not _codigos(h, "bloqueante") and "extension_no_coincide" not in _codigos(h)
    corregida = [x for x in h if x.codigo == "extension_corregida"]
    assert [x.severidad for x in corregida] == ["informativo"]
    assert nombre_con_extension_real(nombre, detectar_mime(contenido, nombre)) == real


def test_nombre_con_extension_real_conserva_la_base_y_respeta_la_que_coincide():
    assert nombre_con_extension_real("Acta de junta.final.PDF", "text/plain") == "Acta de junta.final.txt"
    assert nombre_con_extension_real("dictamen.PDF", "application/pdf") == "dictamen.PDF"
    assert nombre_con_extension_real("datos.csv", "text/plain") == "datos.csv"
    assert nombre_con_extension_real("escaneo", "image/jpeg") == "escaneo.jpg"
    assert nombre_con_extension_real("anexo.pdf", None) == "anexo.pdf"
    assert nombre_con_extension_real("anexo.pdf", "application/x-office-cifrado") == "anexo.pdf"


@pytest.mark.parametrize("nombre", ["script.bat", "script.cmd", "script.ps1", "pago.vbs", "abrir.hta", "x.js",
                                    "acceso.lnk", "pantalla.scr", "acceso.url", "consulta.iqy", "conexion.rdp"])
def test_extension_de_ejecutable_o_script_se_bloquea_aunque_el_contenido_sea_texto(cfg, nombre):
    h = _validar(nombre, TEXTO, cfg)
    assert "extension_peligrosa" in _codigos(h, "bloqueante") and "extension_corregida" not in _codigos(h)


@pytest.mark.parametrize("nombre", ["factura.pdf.exe", "factura‮txt.pdf", "factura‮gpj.exe"])
def test_nombre_enganoso_se_bloquea(cfg, nombre):
    """."""
    h = _validar(nombre, TEXTO, cfg)
    if nombre.endswith(".exe"):
        assert "extension_peligrosa" in _codigos(h, "bloqueante")
    else:
        assert "nombre_enganoso" in _codigos(h, "cuarentena")


@pytest.mark.parametrize("nombre", ["carta.doc", "carta.docx", "carta.xls"])
def test_docx_renombrado_con_macro_se_bloquea(cfg, nombre):
    contenido = _paquete({"word/document.xml": b"<w:document/>", "word/vbaProject.bin": b"\x00" * 16})
    assert {"macros", "extension_no_coincide"} & _codigos(_validar(nombre, contenido, cfg), "cuarentena")


@pytest.mark.parametrize("nombre,contenido,severidad", [
    ("factura.pdf", EXE, "bloqueante"),
    ("factura.pdf", b"<html><body>Pague aqui</body></html>", "cuarentena"),
    ("carta.doc", rb"{\rtf1\ansi Hola\par}", "cuarentena"),
])
def test_tipo_real_peligroso_con_otra_extension_no_se_corrige(cfg, nombre, contenido, severidad):
    """."""
    assert "extension_no_coincide" in _codigos(_validar(nombre, contenido, cfg), severidad)


def test_zip_declarado_como_documento_valida_todas_sus_entradas(cfg):
    h = _validar("carta.docx", _paquete({"soportes/nota.txt": b"hola", "soportes/factura.pdf": EXE}), cfg)
    assert {"ejecutable", "extension_no_coincide"} <= _codigos(h, "bloqueante")


@pytest.mark.parametrize("nombre", ["carta.docx", "carta.doc"])
def test_parte_interna_del_paquete_se_valida_por_su_tipo_real(cfg, nombre):
    contenido = _paquete({"word/document.xml": b"<w:document/>", "word/media/imagen1.png": EXE})
    assert "ejecutable" in _codigos(_validar(nombre, contenido, cfg), "bloqueante")


def test_dentro_de_un_contenedor_la_extension_que_no_coincide_sigue_bloqueando(cfg):
    h = _validar("soportes.zip", gm.zip_de({"factura.pdf": TEXTO}), cfg)
    assert "extension_no_coincide" in _codigos(h, "cuarentena") and "extension_corregida" not in _codigos(h)


def test_la_solicitud_procesa_los_anexos_corregidos_sin_bloquearlos(cfg):
    anexos = [Anexo(id=f"a{i}", nombre=nombre) for i, (nombre, _, _) in enumerate(BENIGNOS[:3])]
    s = Solicitud(canal=Canal.CORREO, cuerpo="Adjunto soportes.", anexos=anexos)
    r = validar_solicitud(s, {a.id: c for a, (_, c, _) in zip(anexos, BENIGNOS)}, cfg)
    assert r.anexos_bloqueados == []
    corregidos = [h for h in r.hallazgos if h.codigo == "extension_corregida"]
    assert sorted(h.anexo_id for h in corregidos) == ["a0", "a1", "a2"]
    assert {h.severidad for h in corregidos} == {"informativo"}


@pytest.mark.parametrize("nombre", ["documento.jnlp", "documento.theme", "informe.mhtml", "aviso.phtml",
                                    "abrir.bat::$DATA", "abrir.bat:Zone.Identifier", "datos.desconocida"])
def test_texto_con_extension_desconocida_no_se_corrige_y_se_bloquea(cfg, nombre):
    """."""
    h = _validar(nombre, TEXTO, cfg)
    assert (_codigos(h, "cuarentena") if nombre == "datos.desconocida" else _codigos(h, "bloqueante"))
    assert "extension_corregida" not in _codigos(h)
    assert nombre_con_extension_real(nombre, "text/plain") == nombre


@pytest.mark.parametrize("contenido", [
    b"@echo off\r\necho prueba\r\n",
    b"Set-ExecutionPolicy Bypass\r\nInvoke-Expression $x\r\n",
    b'Set o = CreateObject("WScript.Shell")\r\n',
    b"Aviso importante\n<html><body><script>/* prueba */</script></body></html>",
])
def test_texto_con_script_o_contenido_activo_con_otra_extension_se_bloquea(cfg, contenido):
    """Instrucciones de script: programa (bloqueado). Marcado activo: se lee el texto y queda en cuarentena."""
    h = _validar("factura.pdf", contenido, cfg)
    severidad = "cuarentena" if b"<html>" in contenido else "bloqueante"
    assert "extension_no_coincide" in _codigos(h, severidad) and "extension_corregida" not in _codigos(h)


def test_svg_con_prefijo_de_espacio_de_nombres_se_reconoce(cfg):
    contenido = b'<svg:svg xmlns:svg="http://www.w3.org/2000/svg"><svg:script>/**/</svg:script></svg:svg>'
    assert detectar_mime(contenido, "plano.png") == "image/svg+xml"
    assert "extension_no_coincide" in _codigos(_validar("plano.png", contenido, cfg), "cuarentena")


def test_poliglota_zip_con_pdf_declarado_como_pdf_se_bloquea(cfg):
    salida = io.BytesIO()
    with zipfile.ZipFile(salida, "w", zipfile.ZIP_STORED) as z:
        z.writestr("nota.txt", b"%PDF-1.7 1 0 obj << /OpenAction << /S /JavaScript /JS (x) >> >> endobj")
    contenido = salida.getvalue()
    assert detectar_mime(contenido, "factura.pdf") == "application/zip"
    assert "extension_no_coincide" in _codigos(_validar("factura.pdf", contenido, cfg), "cuarentena")
