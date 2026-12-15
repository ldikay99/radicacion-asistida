from __future__ import annotations

import io
import struct
import threading
import time
import zipfile

import pikepdf
import pytest
from pikepdf import Array, Dictionary, Name, String

from muestras import generar_muestras as gm
from radicacion.config import Config
from radicacion.p1_recepcion.formatos import aislamiento
from radicacion.p1_recepcion.formatos import pdf as modulo_pdf
from radicacion.seguridad import archivos, detectar_mime, validar_anexo

pytestmark = pytest.mark.seguridad
EXE = b"MZ\x90\x00" + b"\x00" * 200


@pytest.fixture
def cfg() -> Config:
    return Config()


def _codigos(hallazgos, severidad: str | None = None) -> set[str]:
    return {h.codigo for h in hallazgos if severidad is None or h.severidad == severidad}


def _pdf_con_adjunto_profundo(datos: bytes) -> bytes:
    """Un adjunto visible en /AF y otro (sin /Type) en un nodo /Kids del árbol /EmbeddedFiles."""
    with pikepdf.open(io.BytesIO(gm.pdf([["Dictamen"]]))) as documento:
        visible = pikepdf.Stream(documento, b"nota de soporte")
        oculto = pikepdf.Stream(documento, datos)
        nota = Dictionary(Type=Name.Filespec, F=String("nota.txt"), UF=String("nota.txt"), EF=Dictionary(F=visible))
        anexo = Dictionary(Type=Name.Filespec, F=String("anexo.exe"), UF=String("anexo.exe"), EF=Dictionary(F=oculto))
        documento.Root.AF = Array([nota])
        documento.Root.Names = Dictionary(EmbeddedFiles=Dictionary(Kids=Array([Dictionary(
            Limits=Array([String("a"), String("z")]), Names=Array([String("a"), nota, String("b"), anexo]))])))
        salida = io.BytesIO()
        documento.save(salida, object_stream_mode=pikepdf.ObjectStreamMode.generate)
        return salida.getvalue()


def test_pdf_adjunto_en_nodo_profundo_del_arbol_de_nombres_se_valida(cfg):
    assert "ejecutable" in _codigos(validar_anexo("dictamen.pdf", _pdf_con_adjunto_profundo(EXE), cfg), "bloqueante")


def test_pdf_adjunto_que_qpdf_ve_pero_no_se_puede_extraer_se_bloquea():
    with pikepdf.open(io.BytesIO(gm.pdf([["Dictamen"]]))) as documento:
        especificacion = Dictionary(Type=Name.Filespec, F=String("nota.txt"),
                                    EF=Dictionary(F=documento.make_indirect(Dictionary(Length=4))))
        documento.Root.Names = Dictionary(EmbeddedFiles=Dictionary(Names=Array([String("nota.txt"), especificacion])))
        resultado = modulo_pdf.archivos_embebidos(documento, 1000, 1024, 4096)
    assert [(a.nombre, a.datos, a.motivo) for a in resultado] == [("nota.txt", None, "danado")]


@pytest.mark.parametrize("activo", [
    b'<img src="x"/onerror="alert(1)">',
    b'<img src="x"onerror="alert(1)">',
    b'<a href="jav&#x61;script:alert(1)">x</a>',
    b'<a href="&#x6A&#x61vascript&colon;alert(1)">x</a>',
    b'<a href=" java&#9;script:alert(1)">x</a>',
    b'<a href="VBScript:msgbox(1)">x</a>',
    b'<a href="data:text/html;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg==">x</a>',
    b"<div>" * 400 + b'<a href="jav&#x61;script:alert(1)">x</a>',
])
def test_html_con_contenido_activo_ofuscado_se_bloquea(cfg, activo):
    html = b"<!-- c --><html><body><p>Solicito copia.</p>" + activo + b"</body></html>"
    assert "contenido_activo" in _codigos(validar_anexo("respuesta.html", html, cfg), "cuarentena")


def test_html_con_script_despues_de_2_mb_se_bloquea(cfg):
    html = b"<html><body>" + b"<p>relleno</p>" * 200_000 + b"<script>alert(1)</script></body></html>"
    assert "contenido_activo" in _codigos(validar_anexo("respuesta.html", html, cfg), "cuarentena")


def test_html_ofuscado_dentro_de_comprimidos_se_bloquea(cfg):
    import py7zr

    html = b'<html><body><img src="x"/onerror="alert(1)"></body></html>'
    salida = io.BytesIO()
    with py7zr.SevenZipFile(salida, "w") as archivo:
        archivo.writestr(html, "ver.html")
    assert "contenido_activo" in _codigos(validar_anexo("x.7z", salida.getvalue(), cfg), "cuarentena")
    assert "contenido_activo" in _codigos(validar_anexo("x.zip", gm.zip_de({"ver.htm": html}), cfg), "cuarentena")


def test_html_con_enlaces_e_imagenes_normales_se_permite(cfg):
    html = (b'<html><body><p>Adjunto el sello del portal.</p><a href="https://positiva.gov.co">'
            b'portal</a><img src="data:image/png;base64,iVBORw0KGgo=" alt="sello"></body></html>')
    assert not _codigos(validar_anexo("respuesta.html", html, cfg), "bloqueante")


def _paquete(entradas: dict[str, bytes]) -> bytes:
    salida = io.BytesIO()
    with zipfile.ZipFile(salida, "w") as z:
        for nombre, datos in entradas.items():
            z.writestr(nombre, datos)
    return salida.getvalue()


ODT_CON_EXE = {"mimetype": b"application/vnd.oasis.opendocument.text", "content.xml": b"<x/>", "factura.exe": EXE}
DOCX_CON_EXE = {"word/document.xml": b"<x/>", "factura.exe": EXE}


@pytest.mark.parametrize("entradas", [ODT_CON_EXE, DOCX_CON_EXE])
def test_paquete_con_extension_zip_valida_cada_entrada(cfg, entradas):
    h = validar_anexo("documentos.zip", _paquete(entradas), cfg)
    assert "ejecutable" in _codigos(h, "bloqueante") and "extension_no_coincide" in _codigos(h)


@pytest.mark.parametrize("entradas,nombre", [(ODT_CON_EXE, "carta.odt"), (DOCX_CON_EXE, "carta.docx")])
def test_paquete_con_entradas_ajenas_al_formato_las_valida(cfg, entradas, nombre):
    h = validar_anexo(nombre, _paquete(entradas), cfg)
    assert "ejecutable" in _codigos(h, "bloqueante") and "paquete_con_entradas_ajenas" in _codigos(h, "advertencia")


def test_zip_comun_con_extension_de_paquete_queda_en_cuarentena(cfg):
    assert "extension_no_coincide" in _codigos(
        validar_anexo("carta.docx", gm.zip_de({"nota.txt": b"hola"}), cfg), "cuarentena")


RTF_OBJETO = rb"{\rtx1\ansi{\object\objemb\objclass Equation.3{\*\objdata 0105000002000000}}}"


@pytest.mark.parametrize("nombre", ["factura.doc", "factura.rtf"])
def test_rtf_con_cabecera_corta_se_revisa_como_rtf(cfg, nombre):
    assert detectar_mime(RTF_OBJETO, nombre) == "application/rtf"
    assert "rtf_objeto_incrustado" in _codigos(validar_anexo(nombre, RTF_OBJETO, cfg), "cuarentena")


XHTML = b'<?xml version="1.0"?><html xmlns="http://www.w3.org/1999/xhtml"><body><script>alert(1)</script></body></html>'


@pytest.mark.parametrize("nombre,contenido", [
    ("a.xml", XHTML), ("a.shtml", XHTML), ("a.xht", XHTML),
    ("b.xml", b"<!-- c --><html><body><script>alert(1)</script></body></html>"),
    ("c.xml", b'<?xml version="1.0"?><datos><script xmlns="http://www.w3.org/1999/xhtml">alert(1)</script></datos>'),
    ("d.shtml", b"Hola<br><script>alert(1)</script>"),
])
def test_marcado_con_otro_nombre_pasa_por_la_revision_de_marcado(cfg, nombre, contenido):
    assert detectar_mime(contenido, nombre) == "text/html"
    assert "contenido_activo" in _codigos(validar_anexo(nombre, contenido, cfg), "cuarentena")


@pytest.mark.parametrize("nombre", ["acceso.url", "consulta.iqy", "conexion.rdp", "carta.pdf"])
def test_texto_con_extension_que_no_es_de_texto_se_bloquea(cfg, nombre):
    """."""
    contenido = b"[InternetShortcut]\r\nURL=file://servidor/compartido/factura.exe\r\n"
    h = validar_anexo(nombre, contenido, cfg)
    assert "extension_no_coincide" in _codigos(h)
    assert _codigos(h, "bloqueante") if nombre != "carta.pdf" else "extension_no_coincide" in _codigos(h, "cuarentena")


@pytest.mark.parametrize("nombre", ["nota.txt", "datos.csv", "datos.tsv", "factura.xml", "correo.eml", "sin_extension"])
def test_texto_con_extension_de_texto_se_permite(cfg, nombre):
    assert not _codigos(validar_anexo(nombre, b"Radicado 2026-0001; valor 150000", cfg), "bloqueante")


def _pdf_con_hijos(hijos: list[bytes], etiqueta: str) -> bytes:
    with pikepdf.open(io.BytesIO(gm.pdf([[etiqueta]]))) as documento:
        for i, hijo in enumerate(hijos):
            documento.attachments[f"h{i}.pdf"] = pikepdf.AttachedFileSpec(documento, hijo, filename=f"h{i}.pdf")
        salida = io.BytesIO()
        documento.save(salida)
        return salida.getvalue()


def anidado(ancho: int) -> bytes:
    """PDF con `ancho` PDF embebidos que traen cada uno `ancho` PDF (todos distintos)."""
    return _pdf_con_hijos([_pdf_con_hijos([gm.pdf([[f"hoja {i}.{j}"]]) for j in range(ancho)], f"nivel {i}")
                           for i in range(ancho)], "raiz")


@pytest.fixture
def contar_inspecciones(monkeypatch):
    llamadas: list[float] = []
    original = modulo_pdf.inspeccionar

    def contar(*argumentos, **opciones):
        llamadas.append(time.monotonic())
        return original(*argumentos, **opciones)

    monkeypatch.setattr(modulo_pdf, "inspeccionar", contar)
    return llamadas


def test_pdf_anidado_respeta_el_presupuesto_de_inspecciones(contar_inspecciones):
    h = validar_anexo("dictamen.pdf", anidado(3), Config(aislar_lectura=False, max_inspecciones_anexo=5))
    assert "presupuesto_inspeccion_excedido" in _codigos(h, "bloqueante") and len(contar_inspecciones) <= 5


def test_pdf_anidado_respeta_el_tiempo_por_anexo_raiz(monkeypatch):
    original = modulo_pdf.inspeccionar

    def lenta(*argumentos, **opciones):
        time.sleep(0.2)
        return original(*argumentos, **opciones)

    monkeypatch.setattr(modulo_pdf, "inspeccionar", lenta)
    inicio = time.monotonic()
    h = validar_anexo("dictamen.pdf", anidado(3), Config(aislar_lectura=False, tiempo_maximo_documento_s=0.5))
    assert "presupuesto_inspeccion_excedido" in _codigos(h, "bloqueante") and time.monotonic() - inicio < 1.5


def test_pdf_anidado_dentro_del_presupuesto_se_permite(contar_inspecciones):
    h = validar_anexo("dictamen.pdf", anidado(2), Config(aislar_lectura=False))
    assert not _codigos(h, "bloqueante") and len(contar_inspecciones) == 7


def _tiff_paginas(paginas: int) -> bytes:
    """TIFF de `paginas` páginas de 1x1 escrito a mano (cabeceras mínimas que comparten el mismo píxel)."""
    etiquetas = 8
    tamano = 2 + etiquetas * 12 + 4
    pixel = 8 + paginas * tamano
    partes = [b"II*\x00" + struct.pack("<I", 8)]
    for i in range(paginas):
        siguiente = 8 + (i + 1) * tamano if i < paginas - 1 else 0
        entradas = [(256, 3, 1, 1), (257, 3, 1, 1), (258, 3, 1, 8), (259, 3, 1, 1), (262, 3, 1, 1),
                    (273, 4, 1, pixel), (278, 3, 1, 1), (279, 4, 1, 1)]
        partes.append(struct.pack("<H", etiquetas) + b"".join(struct.pack("<HHII", *e) for e in entradas)
                      + struct.pack("<I", siguiente))
    partes.append(b"\x80")
    return b"".join(partes)


def test_tiff_con_miles_de_paginas_se_revisa_rapido():
    contenido = _tiff_paginas(60_000)
    inicio = time.monotonic()
    h = validar_anexo("escaneo.tif", contenido, Config(aislar_lectura=False))
    assert time.monotonic() - inicio < 3
    assert "imagen_demasiadas_paginas" in _codigos(h, "advertencia") and not _codigos(h, "bloqueante")


def test_cabeceras_de_imagen_se_leen_en_el_proceso_aislado(monkeypatch, cfg):
    """."""
    tareas = []
    original = aislamiento.ejecutar_aislado
    propio = threading.get_ident()

    def registrar(cfg_, funcion, *argumentos, tiempo_maximo):
        if threading.get_ident() != propio:
            return original(cfg_, funcion, *argumentos, tiempo_maximo=tiempo_maximo)
        tareas.append((funcion.__name__, tiempo_maximo))
        return funcion(*argumentos)

    monkeypatch.setattr(aislamiento, "ejecutar_aislado", registrar)
    assert validar_anexo("escaneo.tif", gm.tiff([["uno"], ["dos"]]), cfg) == []
    assert [nombre for nombre, _ in tareas] == ["marcos_imagen"] and 0 < tareas[0][1] <= cfg.tiempo_maximo_documento_s


def test_cabecera_de_imagen_que_excede_el_tiempo_se_bloquea(monkeypatch, cfg):
    def vencer(*argumentos, **opciones):
        raise aislamiento.LimiteExcedido("limite_tiempo")

    monkeypatch.setattr(aislamiento, "ejecutar_aislado", vencer)
    h = validar_anexo("foto.heic", b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic" + b"\x00" * 32, cfg)
    assert "imagen_inspeccion_excedida" in _codigos(h, "bloqueante")


def test_marcos_imagen_no_recorre_mas_paginas_que_el_maximo():
    assert len(archivos.marcos_imagen(_tiff_paginas(500), 10)) == 10
