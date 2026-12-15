"""Neutralizar y leer."""
from __future__ import annotations

import io

import pikepdf
import pytest

from muestras import generar_muestras as gm
from radicacion.config import Config
from radicacion.p1_recepcion.formatos.base import Estado
from radicacion.p1_recepcion.formatos.despacho import extraer_en_trabajador
from radicacion.seguridad import detectar_mime, validar_anexo
from radicacion.seguridad.archivos import CODIGOS_NEUTRALIZABLES, MIMES_EJECUTABLES
from tests import formatos_sinteticos as fs

pytestmark = pytest.mark.seguridad

PE = b"MZ\x90\x00" + b"\x00" * 56 + (64).to_bytes(4, "little") + b"PE\x00\x00" + b"\x00" * 64
TEXTO = b"Solicitud de copia del dictamen del siniestro 601248753."


@pytest.fixture
def cfg() -> Config:
    return Config(aislar_lectura=False)


def _severidades(hallazgos) -> dict[str, set[str]]:
    salida: dict[str, set[str]] = {}
    for h in hallazgos:
        salida.setdefault(h.severidad, set()).add(h.codigo)
    return salida


def _texto(contenido: bytes, nombre: str, cfg: Config) -> str:
    doc = extraer_en_trabajador(contenido, detectar_mime(contenido, nombre), nombre, cfg, 0, None)
    assert doc.estado == Estado.LEIDO, doc.motivo
    return "\n".join(p.texto for p in doc.paginas)


@pytest.mark.parametrize("nombre", ["factura.exe", "instalador.msi", "abrir.bat", "abrir.cmd", "script.js",
                                    "script.vbs", "script.ps1", "protector.scr", "programa.jar", "app.apk",
                                    "acceso.lnk", "pagina.hta", "programa.com", "complemento.xlam", "disco.iso",
                                    "consulta.iqy", "abrir.bat::$DATA"])
def test_ejecutables_e_instaladores_siguen_bloqueados(cfg, nombre):
    assert "extension_peligrosa" in _severidades(validar_anexo(nombre, TEXTO, cfg)).get("bloqueante", set())


@pytest.mark.parametrize("nombre", ["factura.pdf", "foto.jpg", "datos.xlsx", "sin_extension"])
def test_un_programa_con_nombre_de_documento_sigue_bloqueado(cfg, nombre):
    assert "ejecutable" in _severidades(validar_anexo(nombre, PE, cfg, renombrable=True)).get("bloqueante", set())


def test_un_ole_que_no_es_documento_sigue_bloqueado(cfg):
    msi = gm.cfb({"\x05SummaryInformation": b"\x00" * 64, "\u4840\u3b3f\u4577": b"x" * 64})
    assert "ole_no_reconocido" in _severidades(validar_anexo("instalador.doc", msi, cfg)).get("bloqueante", set())


def test_ninguna_neutralizacion_alcanza_a_los_ejecutables():
    assert not {"ejecutable", "extension_peligrosa", "ole_no_reconocido", "zip_bomba", "pdf_bomba",
                "imagen_demasiado_grande"} & CODIGOS_NEUTRALIZABLES
    assert "application/x-msdownload" in MIMES_EJECUTABLES


def _pdf_con_js(texto: str) -> bytes:
    with pikepdf.open(io.BytesIO(gm.pdf([[texto]]))) as documento:
        documento.Root.OpenAction = documento.make_indirect(pikepdf.Dictionary(
            S=pikepdf.Name.JavaScript, JS=pikepdf.String("app.alert(1)")))
        salida = io.BytesIO()
        documento.save(salida)
    return salida.getvalue()


CASOS_ACTIVOS = [
    pytest.param("carta.docm", lambda: fs.docm("Cédula 1000456123"), {"macros"}, id="docm_vba"),
    pytest.param("carta.doc", lambda: fs.doc("Cédula 1000456123\r", flujos={"Macros/VBA/dir": b"x"}),
                 {"office_antiguo", "macros"}, id="doc_macros"),
    pytest.param("carta.doc", lambda: fs.doc("Cédula 1000456123 \x13 DDEAUTO c:\\\\windows\\\\cmd.exe \x14x\x15\r"),
                 {"office_antiguo", "ole_dde"}, id="doc_dde"),
    pytest.param("dictamen.rtf", lambda: rb"{\rtf1 C\'e9dula 1000456123{\object\objemb{\*\objdata 01050000}}}",
                 {"rtf_objeto_incrustado"}, id="rtf_objeto"),
    pytest.param("aviso.html", lambda: "<html><body>Cédula 1000456123<script>alert(1)</script></body></html>".encode(),
                 {"contenido_activo"}, id="html_script"),
    pytest.param("plano.svg", lambda: '<svg xmlns="http://www.w3.org/2000/svg"><text>Cédula 1000456123</text>'
                                      '<script>alert(1)</script></svg>'.encode(), {"contenido_activo"}, id="svg_script"),
    pytest.param("factura.pdf", lambda: _pdf_con_js("Cedula 1000456123"), {"pdf_javascript", "pdf_accion_automatica"},
                 id="pdf_js"),
    pytest.param("datos.csv", lambda: "NOMBRE;CÉDULA;NOTA\nAna;1000456123;=cmd|' /C calc'!A0\n".encode(),
                 {"csv_formula_ejecutable"}, id="csv_dde"),
    pytest.param("foto.jpg", lambda: gm.a_bytes(gm.imagen_texto(["Cedula 1000456123"]), "JPEG")
                 + b"<html><script>alert(1)</script></html>", {"imagen_poliglota"}, id="imagen_poliglota"),
]


@pytest.mark.parametrize("nombre,fabrica,codigos", CASOS_ACTIVOS)
def test_contenido_activo_queda_en_cuarentena_y_el_texto_se_lee(cfg, nombre, fabrica, codigos):
    contenido = fabrica()
    severidades = _severidades(validar_anexo(nombre, contenido, cfg, renombrable=True))
    assert codigos <= severidades.get("cuarentena", set()) and not severidades.get("bloqueante")
    if nombre != "foto.jpg":
        assert "1000456123" in _texto(contenido, nombre, cfg)


def test_zip_con_entrada_cifrada_queda_en_cuarentena_y_se_leen_las_demas(cfg):
    from ataques.generador import zip_manual

    contenido = zip_manual([{"nombre": b"carta.txt", "datos": "Cédula 1000456123".encode()},
                            {"nombre": b"secreto.txt", "datos": b"cifrado sintetico", "flags": 0x1}])
    severidades = _severidades(validar_anexo("soportes.zip", contenido, cfg))
    assert "zip_cifrado" in severidades.get("cuarentena", set()) and not severidades.get("bloqueante")
    doc = extraer_en_trabajador(contenido, "application/zip", "soportes.zip", cfg, 0, None)
    assert "1000456123" in "\n".join(p.texto for p in doc.paginas)
    assert any(a.codigo == "protegido" for a in doc.avisos)


def test_dentro_de_un_comprimido_el_hijo_activo_se_lee_y_el_ejecutable_no(cfg):
    contenido = gm.zip_de({"carta.docm": fs.docm("Cédula 1000456123"), "factura.exe": PE})
    severidades = _severidades(validar_anexo("soportes.zip", contenido, cfg))
    assert "macros" in severidades["cuarentena"] and "ejecutable" in severidades["bloqueante"]
    doc = extraer_en_trabajador(contenido, "application/zip", "soportes.zip", cfg, 0, None)
    assert "1000456123" in "\n".join(p.texto for p in doc.paginas)
    assert any(a.codigo == "bloqueado" for a in doc.avisos)
