"""P1 · Decisión de lectura y orquestación por anexo (extracción aislada + cascada por página)."""
from __future__ import annotations

import io
import time
import zipfile

import pytest
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from muestras import generar_muestras as gm
from originales_apoyo import OriginalesPrueba
from radicacion.adaptadores.ocr_simulado import resultado_sintetico
from radicacion.campos.contacto import propios
from radicacion.campos.documentos import digito_verificacion_nit
from radicacion.config import Config
from radicacion.dominio.modelos import Canal, EstadoLecturaAnexo, TipoDocumento
from radicacion.p1_recepcion.formatos import aislamiento
from radicacion.p1_recepcion.formatos.despacho import extraer_en_trabajador
from radicacion.p1_recepcion.lectura import (
    DOC_CAMPOS,
    DOC_CUERPO,
    Lector,
    Prioridad,
    claves_candidatas,
    decidir_lectura,
    estados_anexos,
)
from radicacion.p1_recepcion.registro import crear_solicitud, registrar
from radicacion.puertos import OpcionesOCR, ResultadoOCR
from radicacion.transversal import avance


class OCRFalso:
    def __init__(self, texto: str = "Texto reconocido por el motor de OCR en la página.", falla: bool = False,
                 confianza: float = 0.95) -> None:
        self.texto = texto
        self.falla = falla
        self.confianza = confianza
        self.llamadas: list[OpcionesOCR] = []

    def leer_imagen(self, contenido: bytes, mime: str, opciones: OpcionesOCR | None = None) -> ResultadoOCR:
        self.llamadas.append(opciones or OpcionesOCR())
        if self.falla:
            raise RuntimeError("ocr caído")
        return resultado_sintetico(self.texto, self.confianza)


@pytest.fixture
def cfg() -> Config:
    return Config(paginas_prioritarias=2, max_paginas_pdf=300, aislar_lectura=False)


def _registrada(tmp_path, anexos, cuerpo: str = "Cuerpo", asunto: str = "Asunto"):
    almacen = OriginalesPrueba(tmp_path)
    s, contenidos = crear_solicitud(Canal.CORREO, asunto=asunto, cuerpo=cuerpo, anexos=anexos)
    registrada, _ = registrar(s, contenidos, almacen)
    return registrada, almacen


def _leer(tmp_path, cfg, anexos, ocr=None, **kwargs):
    s, almacen = _registrada(tmp_path, anexos, **kwargs)
    return s, Lector(cfg, almacen, ocr or OCRFalso()).ejecutar(s, decidir_lectura(s, cfg))


def pdf_con_foto(fraccion: float = 0.3) -> bytes:
    """Página nativa con una foto pegada (sin texto encima) que cubre `fraccion` de la página."""
    salida = io.BytesIO()
    lienzo = canvas.Canvas(salida, pagesize=(612, 792))
    lienzo.drawString(60, 740, "Adjunto copia de mi documento de identidad para el trámite solicitado.")
    lienzo.drawString(60, 725, "Quedo atento a la respuesta de la aseguradora sobre la calificación.")
    alto = 612 * 792 * fraccion / 500
    lienzo.drawImage(ImageReader(gm.imagen_texto(["CEDULA 1.000.123.456"], ancho=300, tamano=20)), 60, 650 - alto,
                     width=500, height=alto)
    lienzo.showPage()
    lienzo.save()
    return salida.getvalue()


def test_decision_orden_formulario_cuerpo_primeras_paginas_y_resto(cfg):
    s, _ = crear_solicitud(Canal.FORMULARIO_WEB, asunto="Asunto", cuerpo="Cuerpo", campos={"nombre": "Ana"},
                           anexos=[("a.pdf", b"", None), ("b.docx", b"", None), ("c.xlsx", b"", None)])
    s.anexos[0].tipo_mime_real = "application/pdf"
    s.anexos[1].tipo_mime_real = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    s.anexos[2].tipo_mime_real = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    pasos = decidir_lectura(s, cfg)
    assert [p.documento_id for p in pasos[:2]] == [DOC_CAMPOS, DOC_CUERPO]
    assert [p.prioridad for p in pasos] == sorted(p.prioridad for p in pasos)
    iniciales = [p for p in pasos if p.prioridad == Prioridad.PAGINAS_INICIALES]
    assert [p.documento_id for p in iniciales] == [a.id for a in s.anexos]
    assert all((p.desde, p.hasta) == (0, 2) for p in iniciales)
    resto = [p for p in pasos if p.prioridad == Prioridad.RESTO]
    assert [p.documento_id for p in resto] == [s.anexos[0].id, s.anexos[2].id]
    assert all(p.desde == 2 and p.hasta is None for p in resto)


@pytest.mark.parametrize(("mime", "con_resto"), [
    ("image/tiff", True), ("application/zip", True), ("application/vnd.ms-outlook", True),
    ("application/pkcs7-mime", True), ("image/png", True), ("image/jpeg", False), ("text/plain", False),
])
def test_decision_resto_segun_formato(cfg, mime, con_resto):
    s, _ = crear_solicitud(Canal.CORREO, anexos=[("x", b"", None)])
    s.anexos[0].tipo_mime_real = mime
    assert any(p.prioridad == Prioridad.RESTO for p in decidir_lectura(s, cfg)) is con_resto


def test_decision_excluye_anexos_bloqueados(cfg):
    s, _ = crear_solicitud(Canal.CORREO, cuerpo="x", anexos=[("a.pdf", b"", None), ("b.pdf", b"", None)])
    pasos = decidir_lectura(s, cfg, bloqueados={s.anexos[0].id})
    assert s.anexos[0].id not in {p.documento_id for p in pasos}
    assert s.anexos[1].id in {p.documento_id for p in pasos}


def test_decision_sin_campos_ni_cuerpo_solo_anexos(cfg):
    s, _ = crear_solicitud(Canal.CORREO, anexos=[("a.txt", b"", None)])
    assert [p.prioridad for p in decidir_lectura(s, cfg)] == [Prioridad.PAGINAS_INICIALES]


def test_lector_pdf_nativo_por_fases_sin_ocr(tmp_path, cfg):
    ocr = OCRFalso()
    contenido = gm.pdf([[f"Contenido de la página número {i} con texto suficiente."] for i in range(1, 6)])
    s, almacen = _registrada(tmp_path, [("a.pdf", contenido, None)])
    pasos = decidir_lectura(s, cfg)
    lector = Lector(cfg, almacen, ocr)
    prioritario = lector.ejecutar(s, [p for p in pasos if p.prioridad != Prioridad.RESTO])
    resto = lector.ejecutar(s, [p for p in pasos if p.prioridad == Prioridad.RESTO])
    assert [t.pagina for t in prioritario.textos if t.tipo_documento == TipoDocumento.ANEXO] == [1, 2]
    assert [t.pagina for t in resto.textos] == [3, 4, 5]
    assert all(t.origen == "nativo" and t.confianza is None for t in resto.textos)
    assert ocr.llamadas == []


def test_lector_pdf_por_bloques_conserva_orden(tmp_path):
    cfg = Config(paginas_prioritarias=1, paginas_por_bloque=2, aislar_lectura=False)
    contenido = gm.pdf([[f"Folio {i} del expediente con texto nativo suficiente."] for i in range(1, 8)])
    s, r = _leer(tmp_path, cfg, [("a.pdf", contenido, None)])
    assert [t.pagina for t in r.textos if t.tipo_documento == TipoDocumento.ANEXO] == list(range(1, 8))


def test_lector_pdf_escaneado_usa_ocr_con_origen_y_clave(tmp_path, cfg):
    ocr = OCRFalso()
    s, r = _leer(tmp_path, cfg, [("escaneo.pdf", gm.pdf_escaneado([["DICTAMEN"], ["ANEXO"]]), None)], ocr)
    anexo = [t for t in r.textos if t.tipo_documento == TipoDocumento.ANEXO]
    assert [(t.pagina, t.origen, t.confianza) for t in anexo] == [(1, "ocr", 0.95), (2, "ocr", 0.95)]
    assert sorted(o.clave for o in ocr.llamadas) == [f"{s.anexos[0].sha256}:1", f"{s.anexos[0].sha256}:2"]


def test_lector_foto_pegada_en_pagina_nativa_se_lee_aparte(tmp_path, cfg):
    ocr = OCRFalso("CEDULA 1.000.123.456 expedida en Bogotá")
    s, r = _leer(tmp_path, cfg, [("carta.pdf", pdf_con_foto(0.3), None)], ocr)
    pagina = [t for t in r.textos if t.tipo_documento == TipoDocumento.ANEXO]
    assert [t.origen for t in pagina] == ["nativo", "ocr"]
    assert pagina[1].pagina == 1 and "CEDULA" in pagina[1].texto
    assert ocr.llamadas[0].clave.endswith(":1:r1")
    assert [(p.pagina, p.origen_texto, p.estado) for p in r.paginas] == [(1, "nativo", "aceptada")]


def test_lector_registra_como_se_leyo_cada_pagina(tmp_path, cfg):
    s, r = _leer(tmp_path, cfg, [("escaneo.pdf", gm.pdf_escaneado([["DICTAMEN"], ["ANEXO"]]), None),
                                 ("nota.txt", "Texto válido".encode(), None)])
    escaneo, nota = s.anexos
    assert [(p.documento_id, p.documento_nombre, p.pagina, p.total_paginas, p.origen_texto, p.estado,
             p.confianza_lectura, p.giro) for p in r.paginas if p.documento_id == escaneo.id] == [
        (escaneo.id, "escaneo.pdf", 1, 2, "ocr", "aceptada", 0.95, 0),
        (escaneo.id, "escaneo.pdf", 2, 2, "ocr", "aceptada", 0.95, 0)]
    assert [(p.origen_texto, p.estado, p.confianza_lectura) for p in r.paginas if p.documento_id == nota.id] == [
        ("nativo", "aceptada", None)]


def test_lector_registra_las_paginas_que_quedaron_sin_leer(tmp_path, cfg):
    s, r = _leer(tmp_path, cfg, [("foto.png", gm.png_con_texto(["x"]), None)], OCRFalso(falla=True))
    assert [(p.documento_id, p.pagina, p.origen_texto, p.estado, p.motivo) for p in r.paginas] == [
        (s.anexos[0].id, 1, "ocr", "sin_leer", "error_lectura")]
    cfg = Config(max_paginas_ocr_anexo=1, aislar_lectura=False)
    s, r = _leer(tmp_path / "tope", cfg, [("largo.tif", gm.tiff([["Uno"], ["Dos"], ["Tres"]]), None)])
    assert sorted((p.pagina, p.estado, p.motivo or "") for p in r.paginas) == [
        (1, "aceptada", ""), (2, "sin_leer", "max_paginas_ocr_anexo"), (3, "sin_leer", "max_paginas_ocr_anexo")]


def test_lector_docx_imagen_pegada_va_a_ocr_en_orden(tmp_path, cfg):
    contenido = gm.docx_completo(["Primer párrafo.", "Último párrafo."], gm.png_con_texto(["Radicado 123"]),
                                 "Fecha 12/03/2026", "Encabezado", "Pie")
    s, r = _leer(tmp_path, cfg, [("carta.docx", contenido, None)], OCRFalso("Radicado ENT20260077889 recibido"))
    anexo = [t for t in r.textos if t.tipo_documento == TipoDocumento.ANEXO]
    assert [t.origen for t in anexo] == ["nativo", "ocr", "nativo"]
    assert "Fecha 12/03/2026" in anexo[0].texto and "Último párrafo." in anexo[2].texto


def test_lector_no_lee_anexo_peligroso_aunque_no_venga_marcado(tmp_path, cfg):
    s, r = _leer(tmp_path, cfg, [("factura.pdf", b"MZ\x90\x00" + b"\x00" * 60, None),
                                 ("nota.txt", "Texto válido".encode(), None)])
    assert {t.documento_id for t in r.textos} == {DOC_CUERPO, s.anexos[1].id}
    assert [(e.documento_id, e.codigo) for e in r.errores] == [(s.anexos[0].id, "bloqueado")]


def test_lector_falla_del_ocr_no_detiene_los_demas(tmp_path, cfg):
    s, r = _leer(tmp_path, cfg, [("foto.png", gm.png_con_texto(["x"]), None),
                                 ("nota.txt", "Texto válido".encode(), None)], OCRFalso(falla=True))
    assert any(t.texto == "Texto válido" for t in r.textos)
    assert [(e.documento_id, e.codigo, e.detalle) for e in r.errores] == [(s.anexos[0].id, "error_lectura",
                                                                            "RuntimeError")]


def test_lector_detecta_original_alterado(tmp_path, cfg):
    almacen = OriginalesPrueba(tmp_path)
    s, contenidos = crear_solicitud(Canal.CORREO, anexos=[("nota.txt", b"original", None)], id_externo="prueba:m1")
    s, _ = registrar(s, contenidos, almacen)
    almacen.descartar(s.id)
    almacen.canal.mensajes["prueba:m1"] = [("nota.txt", b"alterado")]
    r = Lector(cfg, almacen, OCRFalso()).ejecutar(s, decidir_lectura(s, cfg))
    assert [(e.documento_id, e.codigo, e.detalle) for e in r.errores] == [(s.anexos[0].id, "error_lectura",
                                                                            "integridad_sha256")]
    assert all(t.documento_id != s.anexos[0].id for t in r.textos)


def test_lector_cuerpo_incluye_asunto_y_campos_uno_por_uno(tmp_path, cfg):
    s, _ = crear_solicitud(Canal.FORMULARIO_WEB, asunto="Queja", cuerpo="Detalle",
                           campos={"nombre": "Ana", "vacio": " ", "correo": "ana@correo-ejemplo.co"})
    r = Lector(cfg, OriginalesPrueba(tmp_path), OCRFalso()).ejecutar(s, decidir_lectura(s, cfg))
    campos = [t for t in r.textos if t.tipo_documento == TipoDocumento.CAMPOS_FORMULARIO]
    assert [(t.campo, t.texto) for t in campos] == [("nombre", "Ana"), ("correo", "ana@correo-ejemplo.co")]
    cuerpo = next(t for t in r.textos if t.documento_id == DOC_CUERPO)
    assert cuerpo.texto == "Asunto: Queja\n\nDetalle"


def test_claves_candidatas_en_orden():
    s, _ = crear_solicitud(Canal.CORREO, asunto="Caso 590123456", cuerpo="Mi cédula es 1.000.234.567, tel 3001234"
                           "567890123, código 12345 y radicado 2026-00123. Repito 590123456.", campos={"nit": "800197268"})
    claves = claves_candidatas(s, 300, ["El trabajador, C.C. 52.345.678, tel. 6017654321"])
    entidad = next(iter(propios()["nits"]))
    assert claves[:4] == ("590123456", "1000234567", "800197268", "8001972684")
    assert entidad in claves and f"{entidad}{digito_verificacion_nit(entidad)}" in claves
    assert claves.index("52345678") < claves.index("6017654321")
    assert claves_candidatas(s, 1) == ("590123456",)


def test_claves_candidatas_del_nombre_del_anexo(tmp_path, cfg):
    contenido = gm.pdf_cifrado(gm.pdf([["Dictamen con clave de apertura y texto suficiente."]]), usuario="1000234567")
    _, r = _leer(tmp_path, cfg, [("Dictamen_1000234567_final.pdf", contenido, None)], cuerpo="Adjunto dictamen")
    assert any("Dictamen con clave" in t.texto for t in r.textos)


def test_pdf_con_el_nit_de_la_entidad_que_lo_recibe(tmp_path, cfg):
    contenido = gm.pdf_cifrado(gm.pdf([["Dictamen con clave de apertura y texto suficiente."]]),
                               usuario=next(iter(propios()["nits"])))
    _, r = _leer(tmp_path, cfg, [("dictamen.pdf", contenido, None)], cuerpo="La clave es el NIT de la entidad")
    assert any("Dictamen con clave" in t.texto for t in r.textos)


def test_pdf_con_clave_del_cuerpo_se_abre_sin_registrar_la_clave(tmp_path, cfg):
    contenido = gm.pdf_cifrado(gm.pdf([["Dictamen con clave de apertura y texto suficiente."]]), usuario="1000234567")
    s, r = _leer(tmp_path, cfg, [("dictamen.pdf", contenido, None)], cuerpo="Clave: 1.000.234.567")
    assert any("Dictamen con clave" in t.texto for t in r.textos)
    assert [(e.codigo, e.detalle) for e in r.errores] == [("documento_desbloqueado",
                                                          "abierto con una contraseña candidata de la solicitud")]
    assert all("1000234567" not in e.detalle for e in r.errores)


def test_pdf_con_clave_desconocida_queda_protegido(tmp_path, cfg):
    contenido = gm.pdf_cifrado(gm.pdf([["Dictamen con clave."]]))
    s, r = _leer(tmp_path, cfg, [("dictamen.pdf", contenido, None)], cuerpo="Sin números útiles")
    assert [(e.codigo, e.detalle) for e in r.errores] == [("protegido", "pdf_con_clave_usuario")]
    assert not [t for t in r.textos if t.tipo_documento == TipoDocumento.ANEXO]


class AisladorConDocumentoLento:
    def __init__(self, nombre: str, paginas: int, segundos_por_pagina: float) -> None:
        self.nombre = nombre
        self.paginas = paginas
        self.segundos_por_pagina = segundos_por_pagina

    def ejecutar(self, funcion, *argumentos, tiempo_maximo: float):
        if funcion is extraer_en_trabajador and argumentos[2] == self.nombre:
            desde, hasta = argumentos[4], argumentos[5]
            tramo = max(min(self.paginas if hasta is None else hasta, self.paginas) - desde, 0)
            if tramo * self.segundos_por_pagina > tiempo_maximo:
                raise aislamiento.LimiteExcedido("limite_tiempo")
        return funcion(*argumentos)


def test_documento_que_excede_el_tiempo_queda_excedido_y_sigue_la_solicitud(tmp_path):
    cfg = Config(paginas_prioritarias=40, paginas_por_bloque=40, tiempo_maximo_documento_s=1.5, aislar_lectura=False)
    pesado = gm.pdf_escaneado([["PAGINA"]] * 40)
    s, almacen = _registrada(tmp_path, [("pesado.pdf", pesado, None), ("nota.txt", "Texto válido".encode(), None)])
    lector = Lector(cfg, almacen, OCRFalso(), aislador=AisladorConDocumentoLento("pesado.pdf", 40, 1.0))
    r = lector.ejecutar(s, decidir_lectura(s, cfg))
    assert any(t.texto == "Texto válido" for t in r.textos)
    assert [(e.documento_id, e.codigo, e.detalle) for e in r.errores] == [(s.anexos[0].id, "excedido",
                                                                            "limite_tiempo")]


def test_presupuesto_de_la_solicitud_agotado(tmp_path):
    cfg = Config(tiempo_maximo_solicitud_s=0.0, aislar_lectura=False)
    s, r = _leer(tmp_path, cfg, [("nota.txt", b"texto", None)])
    assert [(e.codigo, e.detalle) for e in r.errores] == [("excedido", "limite_tiempo_solicitud")]
    assert {t.documento_id for t in r.textos} == {DOC_CUERPO}


class OCRLento(OCRFalso):
    def __init__(self, segundos: float) -> None:
        super().__init__()
        self.segundos = segundos

    def leer_imagen(self, contenido: bytes, mime: str, opciones: OpcionesOCR | None = None) -> ResultadoOCR:
        time.sleep(self.segundos)
        return super().leer_imagen(contenido, mime, opciones)


def test_ocr_cuenta_en_el_tiempo_de_la_solicitud_y_cancela_las_paginas_pendientes(tmp_path):
    cfg = Config(tiempo_maximo_solicitud_s=1.0, hilos_ocr=1, aislar_lectura=False)
    ocr = OCRLento(0.25)
    inicio = time.monotonic()
    s, r = _leer(tmp_path, cfg, [("escaneo.tif", gm.tiff([[f"Página {i}"] for i in range(20)]), None)], ocr)
    assert time.monotonic() - inicio < 2.5
    assert len(ocr.llamadas) < 8
    assert (s.anexos[0].id, "excedido", "limite_tiempo_solicitud") in {(e.documento_id, e.codigo, e.detalle)
                                                                      for e in r.errores}
    assert estados_anexos(decidir_lectura(s, cfg), r) == {s.anexos[0].id: EstadoLecturaAnexo.INCOMPLETO}
    assert {(p.estado, p.motivo) for p in r.paginas if p.estado == "sin_leer"} == {
        ("sin_leer", "limite_tiempo_solicitud")}


def test_tope_de_paginas_a_ocr_por_anexo(tmp_path):
    cfg = Config(max_paginas_ocr_anexo=3, aislar_lectura=False)
    ocr = OCRFalso()
    largo, corto = gm.tiff([[f"Página {i}"] for i in range(8)]), gm.tiff([["Uno"], ["Dos"]])
    s, r = _leer(tmp_path, cfg, [("largo.tif", largo, None), ("corto.tif", corto, None)], ocr)
    assert len(ocr.llamadas) == 5
    assert [(e.documento_id, e.codigo, e.detalle) for e in r.errores] == [
        (s.anexos[0].id, "excedido", "max_paginas_ocr_anexo")]
    assert estados_anexos(decidir_lectura(s, cfg), r) == {s.anexos[0].id: EstadoLecturaAnexo.INCOMPLETO,
                                                         s.anexos[1].id: EstadoLecturaAnexo.LEIDO}


def test_documento_escaneado_dentro_de_los_topes_se_lee_completo(tmp_path, cfg):
    ocr = OCRFalso()
    s, r = _leer(tmp_path, cfg, [("escaneo.tif", gm.tiff([[f"Página {i}"] for i in range(6)]), None)], ocr)
    assert len(ocr.llamadas) == 6 and r.errores == []
    assert estados_anexos(decidir_lectura(s, cfg), r) == {s.anexos[0].id: EstadoLecturaAnexo.LEIDO}


def test_estado_de_lectura_por_anexo():
    from radicacion.dominio.modelos import EstadoLecturaAnexo as E
    from radicacion.p1_recepcion.lectura import ErrorLectura, PasoLectura, Prioridad, ResultadoLectura, TextoLeido
    from radicacion.p1_recepcion.lectura import estados_anexos

    def paso(i, desde=0):
        return PasoLectura(Prioridad.PAGINAS_INICIALES if desde == 0 else Prioridad.RESTO, i, i,
                           TipoDocumento.ANEXO, desde)

    pasos = [paso("a"), paso("b"), paso("c"), paso("d"), paso("e", 2), paso("f"), paso("g"), paso("h", 2)]
    resultado = ResultadoLectura(
        textos=[TextoLeido("a:zip1", "a", TipoDocumento.ANEXO, 1, "texto"),
                TextoLeido("f", "f", TipoDocumento.ANEXO, 1, "texto")],
        errores=[ErrorLectura("a:zip2", "protegido"), ErrorLectura("b", "protegido"),
                 ErrorLectura("c", "baja_calidad", pagina=1), ErrorLectura("c", "danado"),
                 ErrorLectura("f", "excedido", "limite_tiempo_solicitud", 2),
                 ErrorLectura("g", "excedido", "limite_tiempo_solicitud", 1),
                 ErrorLectura("h", "excedido", "limite_tiempo_solicitud", 3)])
    assert estados_anexos(pasos, resultado) == {"a": E.INCOMPLETO, "b": E.PROTEGIDO, "c": E.DANADO, "d": E.ILEGIBLE,
                                                "f": E.INCOMPLETO, "g": E.ERROR, "h": E.INCOMPLETO}


def test_pagina_en_blanco_deja_aviso_y_no_va_al_ocr(tmp_path, cfg):
    from PIL import Image

    ocr = OCRFalso()
    blanca = gm.a_bytes(Image.new("L", (1700, 2200), 250), "PNG")
    s, r = _leer(tmp_path, cfg, [("blanca.png", blanca, None)], ocr)
    assert [(e.codigo, e.pagina) for e in r.errores] == [("pagina_en_blanco", 1)] and ocr.llamadas == []
    assert [(p.estado, p.motivo) for p in r.paginas] == [("vacia", "en_blanco")]


class OCRConCampos:
    """Página con una cédula de 11 dígitos; los recortes leen 10."""

    def leer_imagen(self, contenido: bytes, mime: str, opciones: OpcionesOCR | None = None) -> ResultadoOCR:
        if opciones is not None and opciones.modo == "bloque":
            return resultado_sintetico("1012345678", 0.9)
        return resultado_sintetico("Solicitud del afectado identificado con C.C. 10123456789 para el trámite "
                                   "de calificación de pérdida de capacidad laboral ante la aseguradora", 0.85)


def test_campo_propuesto_llega_al_texto_leido_con_aviso_y_revision(tmp_path, cfg):
    from radicacion.p1_recepcion.lectura import CampoOCR

    imagen = gm.png_con_texto(["Solicitud del afectado identificado con C.C. 10123456789"] * 3)
    s, r = _leer(tmp_path, cfg, [("solicitud.png", imagen, None)], OCRConCampos())
    [texto] = [t for t in r.textos if t.tipo_documento == TipoDocumento.ANEXO]
    assert "C.C. 10123456789" in texto.texto and texto.requiere_revision
    assert texto.campos_ocr == (CampoOCR("cedula", "10123456789", "1012345678", "propuesto"),)
    assert ("campo_ocr_propuesto", "cedula") in [(e.codigo, e.detalle) for e in r.errores]


def test_cuerpo_de_un_correo_dice_quien_lo_envio():
    from radicacion.p1_recepcion.lectura import texto_cuerpo
    s, _ = crear_solicitud(Canal.CORREO, remitente="ana.ficticia@correo.example", remitente_nombre="Ana <Ficticia>",
                           asunto="Pruebas", cuerpo="Adjunto pruebas")
    assert texto_cuerpo(s)[0].texto == "De: Ana Ficticia <ana.ficticia@correo.example>\n\nAsunto: Pruebas\n\nAdjunto pruebas"
    s, _ = crear_solicitud(Canal.CORREO, remitente="ana.ficticia@correo.example", cuerpo="Adjunto pruebas")
    assert texto_cuerpo(s)[0].texto.startswith("De: ana.ficticia@correo.example\n\n")


def test_cuerpo_de_un_reenvio_desde_un_buzon_de_la_entidad_lo_dice():
    from radicacion.p1_recepcion.lectura import texto_cuerpo
    s, _ = crear_solicitud(Canal.CORREO, remitente="servicio@positiva.gov.co", remitente_nombre="Servicio",
                           cuerpo="Remito comunicado")
    assert texto_cuerpo(s)[0].texto.startswith("Reenviado desde un buzón de la entidad: Servicio <servicio@")


def test_el_avance_dice_desde_el_inicio_cuantas_paginas_trae_cada_documento_interno(tmp_path, cfg):
    def pdf(paginas: int) -> bytes:
        b = io.BytesIO()
        c = canvas.Canvas(b)
        for n in range(paginas):
            c.drawString(72, 700, f"Dictamen de calificación de prueba, página {n + 1} de {paginas}, con texto suficiente.")
            c.showPage()
        c.save()
        return b.getvalue()

    def comprimir(**archivos: bytes) -> bytes:
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z:
            for nombre, contenido in archivos.items():
                z.writestr(nombre.replace("_", "."), contenido)
        return b.getvalue()
    eventos: list[tuple[str, dict]] = []
    contenido = comprimir(a_pdf=pdf(3), dentro_zip=comprimir(b_pdf=pdf(2), nota_txt=b"Siniestro No. 601248751 reportado."))
    with avance.recibir(lambda tipo, datos: eventos.append((tipo, datos))):
        _leer(tmp_path, cfg, [("soportes.zip", contenido, "application/zip")])
    primera = next(k for k, e in enumerate(eventos) if e[0] == "pagina" and e[1]["documento"] != "cuerpo")
    totales = {d["nombre"]: d["paginas"] for tipo, d in eventos[:primera] if tipo == "anexo" and d["paginas"] is not None}
    assert eventos[0][0] == "pagina" and eventos[0][1]["documento"] == "cuerpo" and eventos[0][1]["texto"]
    leidas = {(d["nombre"], d["pagina"]) for tipo, d in eventos if tipo == "pagina" and d["documento"] != "cuerpo"}
    assert totales == {"soportes.zip": 0, "soportes.zip > a.pdf": 3, "soportes.zip > dentro.zip > b.pdf": 2,
                       "soportes.zip > dentro.zip > nota.txt": 1}
    assert len(leidas) == 6
