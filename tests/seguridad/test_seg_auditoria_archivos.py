from __future__ import annotations

import io
import signal
import socket
import struct
import threading
import time
import tracemalloc
import zipfile
import zlib
from contextlib import contextmanager

import psutil
import pytest

from muestras import generar_muestras as gm
from radicacion.config import Config
from radicacion.p1_recepcion.formatos import firmados
from radicacion.p1_recepcion.formatos.despacho import extraer_en_trabajador
from radicacion.seguridad import archivos, detectar_mime, ofimatica, solicitud, tabulares, validar_anexo

pytestmark = pytest.mark.seguridad

MB = 1024 * 1024
W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
ODF = ('xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
       'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"')
CAMPO_DDE = '<w:p><w:fldSimple w:instr="DDEAUTO c:\\\\windows\\\\system32\\\\cmd.exe &quot;/k calc&quot;"/></w:p>'


@pytest.fixture
def cfg() -> Config:
    return Config()


@pytest.fixture
def en_linea() -> Config:
    return Config(aislar_lectura=False)


def _codigos(hallazgos, severidad: str | None = None) -> set[str]:
    return {h.codigo for h in hallazgos if severidad is None or h.severidad == severidad}


def _texto(nombre: str, contenido: bytes, cfg: Config) -> str:
    documento = extraer_en_trabajador(contenido, detectar_mime(contenido, nombre), nombre, cfg, 0, None)
    return "\n".join(p.texto for p in documento.paginas)


@contextmanager
def plazo(segundos: int):
    if not hasattr(signal, "SIGALRM"):
        yield
        return

    def vencido(*_):
        raise AssertionError(f"el análisis tardó más de {segundos} s")

    anterior = signal.signal(signal.SIGALRM, vencido)
    signal.alarm(segundos)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, anterior)


def memoria_de_python(funcion):
    tracemalloc.start()
    try:
        resultado = funcion()
        return resultado, tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def memoria_del_proceso(funcion):
    proceso = psutil.Process()
    base = pico = proceso.memory_info().rss
    fin = threading.Event()

    def muestrear() -> None:
        nonlocal pico
        while not fin.wait(0.005):
            pico = max(pico, proceso.memory_info().rss)

    hilo = threading.Thread(target=muestrear, daemon=True)
    hilo.start()
    try:
        resultado = funcion()
    finally:
        fin.set()
        hilo.join()
    return resultado, max(pico, proceso.memory_info().rss) - base


def parchear(base: bytes, cambios: dict[str, bytes]) -> bytes:
    origen = zipfile.ZipFile(io.BytesIO(base))
    salida = io.BytesIO()
    with zipfile.ZipFile(salida, "w", zipfile.ZIP_DEFLATED) as z:
        for info in origen.infolist():
            z.writestr(info.filename, cambios.get(info.filename, origen.read(info)))
        for nombre in cambios.keys() - set(origen.namelist()):
            z.writestr(nombre, cambios[nombre])
    return salida.getvalue()


def docx(cuerpo: str | None = None, dtd: str = "") -> bytes:
    base = gm.docx("Carta", ["Solicito copia del dictamen."], [["Campo", "Valor"]])
    if cuerpo is None:
        return base
    documento = f'<?xml version="1.0" encoding="UTF-8"?>{dtd}<w:document {W}><w:body>{cuerpo}</w:body></w:document>'
    return parchear(base, {"word/document.xml": documento.encode()})


def odt(cuerpo: str, dtd: str = "", manifiesto: str = "<manifest:manifest/>") -> bytes:
    salida = io.BytesIO()
    with zipfile.ZipFile(salida, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "application/vnd.oasis.opendocument.text")
        z.writestr("content.xml", f'<?xml version="1.0" encoding="UTF-8"?>{dtd}<office:document-content {ODF}>'
                                  f"<office:body><office:text>{cuerpo}</office:text></office:body>"
                                  "</office:document-content>")
        z.writestr("META-INF/manifest.xml", manifiesto)
    return salida.getvalue()


def zip_de(entradas: dict[str, bytes]) -> bytes:
    salida = io.BytesIO()
    with zipfile.ZipFile(salida, "w", zipfile.ZIP_DEFLATED) as z:
        for nombre, datos in entradas.items():
            z.writestr(nombre, datos)
    return salida.getvalue()


def zip_crudo(nombre: str, comprimido: bytes, declarado: int, crc: int) -> bytes:
    n = nombre.encode()
    local = struct.pack("<4sHHHHHIIIHH", b"PK\x03\x04", 20, 0, 8, 0, 0x21, crc, len(comprimido), declarado, len(n), 0)
    central = struct.pack("<4sHHHHHHIIIHHHHHII", b"PK\x01\x02", 20, 20, 0, 8, 0, 0x21, crc, len(comprimido), declarado,
                          len(n), 0, 0, 0, 0, 0, 0) + n
    inicio = len(local) + len(n) + len(comprimido)
    fin = struct.pack("<4sHHHHIIH", b"PK\x05\x06", 0, 0, 1, 1, len(central), inicio, 0)
    return local + n + comprimido + central + fin


def ceros_comprimidos(megabytes: int) -> tuple[bytes, int]:
    compresor = zlib.compressobj(9, zlib.DEFLATED, -15)
    bloque = bytes(MB)
    partes, crc = [], 0
    for _ in range(megabytes):
        partes.append(compresor.compress(bloque))
        crc = zlib.crc32(bloque, crc)
    return b"".join(partes) + compresor.flush(), crc


def bomba_de_entidades(raiz: str, niveles: int = 9) -> str:
    dtd = f'<!DOCTYPE {raiz} [<!ENTITY l0 "{"ja" * 10}">'
    for i in range(1, niveles + 1):
        dtd += f'<!ENTITY l{i} "{f"&l{i - 1};" * 10}">'
    return dtd + "]>"


COSTO_ACOTADO = {
    "tipo_con_comentarios_repetidos": lambda: detectar_mime(b"<!---->" * 60 + b"nota de texto", "nota.txt"),
    "tipo_con_instrucciones_repetidas": lambda: detectar_mime(b"<??>" * 60 + b"nota de texto", "nota.txt"),
    "marcado_con_meta_sin_cerrar": lambda: archivos._RE_ACTIVO_MARCADO.search(b"<meta " * 200_000),
    "marcado_con_charset_y_espacios": lambda: archivos._utf7(b"charset=" + b" " * 200_000 + b"x"),
    "csv_de_tabuladores": lambda: tabulares.celdas_peligrosas(b"\t" * 300_000 + b"\n"),
    "csv_con_numero_interminable": lambda: tabulares.celdas_peligrosas(b"a,+" + b"1" * 300_000 + b"x\n"),
    "sylk_con_campos_repetidos": lambda: tabulares.es_sylk(b"ID;P\nC" + b";X1" * 300_000 + b"\n"),
    "cuerpo_con_etiquetas_sin_cerrar": lambda: solicitud._html_en_cuerpo("<p " * 300_000),
    "pem_con_inicios_repetidos": lambda: firmados.a_der(b"-----BEGIN PKCS7-----\n" * 100_000),
}


@pytest.mark.parametrize("caso", sorted(COSTO_ACOTADO))
def test_el_analisis_de_un_texto_repetitivo_termina_enseguida(caso):
    inicio = time.monotonic()
    with plazo(5):
        COSTO_ACOTADO[caso]()
    assert time.monotonic() - inicio < 3


@pytest.mark.parametrize("contenido,tipo", [
    (b"<!-- generado --><?xml version='1.0'?>\n<html><body>hola</body></html>", "text/html"),
    (b"<!doctype html><p>hola</p>", "text/html"),
    (b"<!DOCTYPE note SYSTEM 'nota.dtd'>\n<!-- c -->\n<body>hola</body>", "text/html"),
    (b"<!-- comentario --> texto de una nota", "text/plain"),
    (b"<!---->" * 60 + b"nota de texto", "text/plain"),
])
def test_el_tipo_de_un_texto_con_marcado_se_reconoce_igual(contenido, tipo):
    with plazo(5):
        assert detectar_mime(contenido, "nota.txt") == tipo


def test_los_patrones_acotados_siguen_reconociendo_lo_mismo(en_linea):
    assert archivos._RE_ACTIVO_MARCADO.search(b'<META name=x HTTP-EQUIV = "Refresh" content="0;url=//x">')
    assert not archivos._RE_ACTIVO_MARCADO.search(b'<meta name="description" content="refresh de datos">')
    assert archivos._utf7(b'<meta charset = "utf-7">') and not archivos._utf7(b'<meta charset="utf-8">')
    assert tabulares.es_sylk(b'ID;PWXL;N;E\nC;Y1;X1;K"dato"\nC;X2;K"otro"\nE\n')
    assert not tabulares.es_sylk(b"ID;PWXL;N;E\nB;Y1;X1\nE\n")
    assert tabulares.celdas_peligrosas(b"nombre,valor\nana,+57 300 123 4567\nluis,\"-1.234,56\"\npaz,-12%\n") == []
    assert tabulares.celdas_peligrosas(b'a,"\t=1+1"\n') and tabulares.celdas_peligrosas(b"a\t\t=1+1\n")
    assert solicitud._html_en_cuerpo('<p class="x">hola</p>') and not solicitud._html_en_cuerpo("3 < 5 y 7 > 2")
    firmado = gm.p7m(b"contenido firmado", pem=True)
    assert firmados.a_der(firmado) is not None
    assert not _codigos(validar_anexo("oficio.p7m", firmado, en_linea, renombrable=True), "bloqueante")


def test_una_formula_con_una_cadena_sin_cerrar_no_consume_memoria():
    formula = '="' + "a" * 3_000_000
    with plazo(10):
        resultado, memoria = memoria_de_python(lambda: ofimatica.formula_peligrosa(formula))
    assert resultado is None
    assert memoria < 64 * MB
    assert ofimatica.formula_peligrosa('=CONCATENAR("a|b";"CALL(")') is None
    assert ofimatica.formula_peligrosa("=cmd|' /C calc'!A0") == "dde"
    assert ofimatica.formula_peligrosa('="texto"&WEBSERVICE("http://x")') == "funcion"


def tabla_rtf(celdas: list[str]) -> bytes:
    fila = "".join(f"{celda}\\cell " for celda in celdas)
    return ("{\\rtf1\\ansi\\deff0 {\\fonttbl{\\f0 Arial;}}\\trowd " + fila
            + "\\row\\pard Fin del documento\\par}").encode()


def tabla_html(celdas: list[str]) -> bytes:
    fila = "".join(f"<td>{celda}</td>" for celda in celdas)
    return f"<html><body><table><tr>{fila}</tr></table><p>Fin del documento</p></body></html>".encode()


@pytest.mark.parametrize("nombre,tabla", [("tabla.rtf", tabla_rtf), ("tabla.html", tabla_html)])
def test_una_fila_con_muchas_celdas_vacias_se_lee_enseguida(en_linea, nombre, tabla):
    inicio = time.monotonic()
    with plazo(10):
        texto = _texto(nombre, tabla(["Radicado"] + [""] * 60 + ["2024-001"]), en_linea)
    assert time.monotonic() - inicio < 5
    assert "Radicado" in texto and "2024-001" in texto and "Fin del documento" in texto
    assert _texto(nombre, tabla(["Nombre", "Ana", "", ""]), en_linea).splitlines()[0] == "Nombre | Ana"


def test_zip_que_declara_menos_de_lo_que_trae_no_se_descomprime_entero(en_linea):
    comprimido, crc = ceros_comprimidos(200)
    contenido = zip_crudo("datos.csv", comprimido, 100, crc)
    hallazgos, memoria = memoria_de_python(lambda: validar_anexo("datos.zip", contenido, en_linea, renombrable=True))
    assert "zip_corrupto" in _codigos(hallazgos, "bloqueante")
    assert memoria < 16 * MB


def test_entrada_mayor_que_el_tope_por_anexo_no_se_descomprime():
    cfg = Config(aislar_lectura=False, tamano_maximo_anexo_mb=1)
    grande = zip_de({"datos.csv": b"a;b;c\n" * (8 * MB // 6)})
    hallazgos, memoria = memoria_de_python(lambda: validar_anexo("datos.zip", grande, cfg, renombrable=True))
    assert "tamano_excedido" in _codigos(hallazgos, "bloqueante")
    assert memoria < 4 * MB
    parte = docx("<w:p><w:r><w:t>" + "texto " * (8 * MB // 6) + "</w:t></w:r></w:p>")
    hallazgos, memoria = memoria_de_python(lambda: validar_anexo("carta.docx", parte, cfg, renombrable=True))
    assert "tamano_excedido" in _codigos(hallazgos, "bloqueante")
    assert memoria < 4 * MB
    normal = zip_de({"datos.csv": b"a;b;c\n" * 1000, "carta.docx": docx()})
    assert not _codigos(validar_anexo("datos.zip", normal, cfg, renombrable=True), "bloqueante")


def zip_de_zips(externos: int, internos: int) -> bytes:
    interno = zip_de({f"nota_{i}.txt": b"x" for i in range(internos)})
    return zip_de({f"lote_{i}.zip": interno for i in range(externos)})


def test_las_entradas_de_los_comprimidos_anidados_se_cuentan_en_conjunto(en_linea, monkeypatch):
    monkeypatch.setattr(archivos, "MAX_ENTRADAS_ANEXO", 2000)
    hallazgos = validar_anexo("lotes.zip", zip_de_zips(5, 500), en_linea, renombrable=True)
    assert "zip_demasiadas_entradas" in _codigos(hallazgos, "bloqueante")
    assert not _codigos(validar_anexo("lotes.zip", zip_de_zips(3, 500), en_linea, renombrable=True), "bloqueante")


def test_un_comprimido_de_miles_de_entradas_respeta_el_tiempo_del_anexo(en_linea):
    contenido = zip_de({f"datos_{i}.csv": b"a;b;c\n1;2;3\n" for i in range(8000)})
    breve = Config(aislar_lectura=False, tiempo_maximo_documento_s=0.02)
    inicio = time.monotonic()
    assert "presupuesto_inspeccion_excedido" in _codigos(validar_anexo("lote.zip", contenido, breve, renombrable=True),
                                                         "bloqueante")
    assert time.monotonic() - inicio < 2
    assert not _codigos(validar_anexo("lote.zip", contenido, en_linea, renombrable=True), "bloqueante")


def test_una_parte_xml_enorme_se_revisa_sin_cargarla_en_memoria(en_linea):
    parrafos = "<w:p/>" * 1_000_000
    hostil = docx(parrafos + CAMPO_DDE)
    hallazgos, memoria = memoria_del_proceso(lambda: validar_anexo("carta.docx", hostil, en_linea, renombrable=True))
    assert "ooxml_dde" in _codigos(hallazgos, "cuarentena")
    assert memoria < 96 * MB
    assert not _codigos(validar_anexo("carta.docx", docx("<w:p/>" * 50_000), en_linea, renombrable=True))


def test_una_parte_xml_enorme_respeta_el_tiempo_del_anexo():
    breve = Config(aislar_lectura=False, tiempo_maximo_documento_s=0.05)
    inicio = time.monotonic()
    hallazgos = validar_anexo("carta.docx", docx("<w:p/>" * 1_000_000), breve, renombrable=True)
    assert "presupuesto_inspeccion_excedido" in _codigos(hallazgos, "bloqueante")
    assert time.monotonic() - inicio < 2


ENTIDAD_LOCAL = '<!DOCTYPE {raiz} [<!ENTITY x SYSTEM "file://{ruta}">]>'
SVG = '<svg xmlns="http://www.w3.org/2000/svg"><text>antes {} despues</text></svg>'


def con_entidades(ruta: str) -> dict[str, bytes]:
    return {
        "carta.docx": docx("<w:p><w:r><w:t>antes &x; despues</w:t></w:r></w:p>",
                           ENTIDAD_LOCAL.format(raiz="w:document", ruta=ruta)),
        "carta.odt": odt("<text:p>antes &x; despues</text:p>",
                         ENTIDAD_LOCAL.format(raiz="office:document-content", ruta=ruta)),
        "dibujo.svg": (ENTIDAD_LOCAL.format(raiz="svg", ruta=ruta) + SVG.format("&x;")).encode(),
        "pagina.xhtml": ('<?xml version="1.0"?>' + ENTIDAD_LOCAL.format(raiz="html", ruta=ruta)
                         + '<html xmlns="http://www.w3.org/1999/xhtml"><body><p>antes &x; despues</p></body></html>'
                         ).encode(),
    }


@pytest.mark.parametrize("nombre", ["carta.docx", "carta.odt", "dibujo.svg", "pagina.xhtml"])
def test_una_entidad_externa_nunca_se_resuelve_y_deja_el_anexo_en_cuarentena(en_linea, tmp_path, nombre):
    secreto = tmp_path / "local.txt"
    secreto.write_text("CONTENIDO-LOCAL-4471", encoding="ascii")
    contenido = con_entidades(secreto.as_posix())[nombre]
    assert "xml_con_entidades" in _codigos(validar_anexo(nombre, contenido, en_linea, renombrable=True), "cuarentena")
    assert "CONTENIDO-LOCAL" not in _texto(nombre, contenido, en_linea)


def test_un_dtd_o_una_entidad_remotos_no_abren_conexiones(en_linea):
    with socket.socket() as escucha:
        escucha.bind(("127.0.0.1", 0))
        escucha.listen(4)
        escucha.settimeout(0.3)
        destino = f"http://127.0.0.1:{escucha.getsockname()[1]}/x.dtd"
        muestras = {
            "carta.docx": docx("<w:p><w:r><w:t>&x;</w:t></w:r></w:p>", f'<!DOCTYPE w:document SYSTEM "{destino}">'),
            "otra.docx": docx("<w:p><w:r><w:t>&x;</w:t></w:r></w:p>",
                              f'<!DOCTYPE w:document [<!ENTITY % e SYSTEM "{destino}"> %e;]>'),
            "carta.odt": odt("<text:p>&x;</text:p>", f'<!DOCTYPE office:document-content SYSTEM "{destino}">'),
            "dibujo.svg": (f'<?xml-stylesheet href="{destino}" type="text/xsl"?><!DOCTYPE svg SYSTEM "{destino}">'
                           + SVG.format(f'<xi:include xmlns:xi="http://www.w3.org/2001/XInclude" href="{destino}"/>')
                           ).encode(),
        }
        for nombre, contenido in muestras.items():
            validar_anexo(nombre, contenido, en_linea, renombrable=True)
            _texto(nombre, contenido, en_linea)
        with pytest.raises(TimeoutError):
            escucha.accept()


@pytest.mark.parametrize("nombre,contenido", [
    ("carta.docx", lambda: docx("<w:p><w:r><w:t>&l9;</w:t></w:r></w:p>", bomba_de_entidades("w:document"))),
    ("campo.docx", lambda: docx('<w:p><w:fldSimple w:instr="&l9;"/></w:p>', bomba_de_entidades("w:document"))),
    ("carta.odt", lambda: odt('<text:p text:style-name="&l9;">&l9;</text:p>',
                              bomba_de_entidades("office:document-content"))),
    ("dibujo.svg", lambda: (bomba_de_entidades("svg") + SVG.format("&l9;")).encode()),
])
def test_una_bomba_de_entidades_termina_enseguida_y_sin_memoria(en_linea, nombre, contenido):
    muestra = contenido()
    inicio = time.monotonic()
    with plazo(20):
        _, memoria = memoria_del_proceso(lambda: (validar_anexo(nombre, muestra, en_linea, renombrable=True),
                                                  _texto(nombre, muestra, en_linea)))
    assert time.monotonic() - inicio < 10
    assert memoria < 96 * MB


def test_documentos_legitimos_con_dtd_no_se_marcan(en_linea):
    manifiesto = ('<?xml version="1.0" encoding="UTF-8"?><!DOCTYPE manifest:manifest PUBLIC '
                  '"-//OpenOffice.org//DTD Manifest 1.0//EN" "Manifest.dtd"><manifest:manifest '
                  'xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0"/>')
    ilustracion = ('<?xml version="1.0"?><!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" '
                   '"http://www.w3.org/Graphics/SVG/1.1/DTD/svg11.dtd" [<!ENTITY ns_svg "http://www.w3.org/2000/svg">'
                   '<!ENTITY titulo "Plano del puesto de trabajo">]><svg xmlns="&ns_svg;"><text>&titulo;</text></svg>')
    for nombre, contenido in (("carta.odt", odt("<text:p>Solicitud de calificación</text:p>", manifiesto=manifiesto)),
                              ("plano.svg", ilustracion.encode()), ("carta.docx", docx())):
        assert not _codigos(validar_anexo(nombre, contenido, en_linea, renombrable=True)), nombre


ENLACE_OFUSCADO = '<a href="jav&#97;script:alert(document.domain)">ver</a>'


def test_el_contenido_activo_no_se_esconde_tras_miles_de_niveles_anidados(en_linea):
    hostil = ("<html><body>" + "<div>" * 3000 + ENLACE_OFUSCADO + "</div>" * 3000 + "</body></html>").encode()
    assert "marcado_demasiado_anidado" in _codigos(validar_anexo("pagina.html", hostil, en_linea, renombrable=True),
                                                    "cuarentena")
    oculto = docx("<w:tbl>" * 3000 + CAMPO_DDE + "</w:tbl>" * 3000)
    assert "marcado_demasiado_anidado" in _codigos(validar_anexo("carta.docx", oculto, en_linea, renombrable=True),
                                                    "cuarentena")
    legitimo = ("<html><body>" + "<div>" * 1000 + "<p>Solicitud</p>" + "</div>" * 1000 + "</body></html>").encode()
    assert not _codigos(validar_anexo("pagina.html", legitimo, en_linea, renombrable=True))
    visible = ("<html><body>" + "<div>" * 1000 + ENLACE_OFUSCADO + "</div>" * 1000 + "</body></html>").encode()
    assert "contenido_activo" in _codigos(validar_anexo("pagina.html", visible, en_linea, renombrable=True))


def test_un_html_enorme_se_analiza_en_el_proceso_aislado_con_tiempo_maximo():
    breve = Config(tiempo_maximo_documento_s=2)
    hostil = b"<html><body>" + b"<b>x</b>" * (3 * MB // 8)
    inicio = time.monotonic()
    hallazgos = validar_anexo("pagina.html", hostil, breve, renombrable=True)
    assert "marcado_inspeccion_excedida" in _codigos(hallazgos, "bloqueante")
    assert time.monotonic() - inicio < 12


def test_un_html_legitimo_grande_se_analiza_completo(cfg):
    parrafo = "<p>El trabajador solicita la calificación del origen de su enfermedad.</p>\n"
    pagina = ("<html><body>" + parrafo * 3600 + '<script>alert(1)</script></body></html>').encode()
    assert len(pagina) > archivos.MAX_MARCADO_EN_LINEA
    assert _codigos(validar_anexo("pagina.html", pagina, cfg, renombrable=True)) == {"contenido_activo"}


@pytest.mark.parametrize("nombre", ["CON", "nul.txt", "Aux.pdf", "docs/COM1.txt", "LPT9", "\uff0e\uff0e/fuera.txt",
                                    "a" * 300 + ".txt"])
def test_entrada_con_un_nombre_que_no_se_puede_guardar_queda_en_cuarentena(en_linea, nombre):
    contenido = zip_de({"carta.txt": b"Solicitud de copia", nombre: b"Solicitud de copia"})
    assert "zip_ruta_insegura" in _codigos(validar_anexo("lote.zip", contenido, en_linea, renombrable=True),
                                           "cuarentena")


@pytest.mark.parametrize("nombre", ["con permiso.txt", "auxiliar.txt", "consulta/nulidad.txt", "informe.con.txt",
                                    "comunicado1.txt", "\u5831\u544a\uff0f\u6700\u7d42.txt", "n" * 200 + ".txt"])
def test_entrada_con_un_nombre_corriente_no_se_marca(en_linea, nombre):
    contenido = zip_de({"carta.txt": b"Solicitud de copia", nombre: b"Solicitud de copia"})
    assert not _codigos(validar_anexo("lote.zip", contenido, en_linea, renombrable=True))
