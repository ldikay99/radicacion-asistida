from __future__ import annotations

import hashlib
import logging
import re
import threading
import time
from collections import Counter, OrderedDict
from collections.abc import Iterable
from concurrent.futures import Future, wait
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import IntEnum

from radicacion.campos.contacto import es_dominio_propio, propios
from radicacion.campos.documentos import digito_verificacion_nit, menciones
from radicacion.campos.reenvios import remitente_confiable
from radicacion.config import Config
from radicacion.dominio.modelos import (
    Anexo,
    Canal,
    EstadoLecturaAnexo,
    HallazgoSeguridad,
    LecturaPagina,
    Solicitud,
    TipoDocumento,
)
from radicacion.p1_recepcion.formatos import aislamiento, firmas
from radicacion.p1_recepcion.formatos.base import (
    DESBLOQUEADO,
    Aviso,
    DocumentoExtraido,
    Estado,
    PaginaExtraida,
)
from radicacion.p1_recepcion.formatos.firmados import MIME_P7M
from radicacion.p1_recepcion.formatos.despacho import es_paginado, extraer_en_trabajador, por_bloques
from radicacion.p1_recepcion.lectores import Lectores, capacidad, compartidos
from radicacion.p1_recepcion.ocr import diagnostico, disposicion, preprocesamiento
from radicacion.p1_recepcion.ocr.cascada import (
    Cupo,
    EstadoPagina,
    Motores,
    Origen,
    PaginaLeida,
    leer_pagina,
    tiempo_agotado,
)
from radicacion.p1_recepcion.registro import sha256
from radicacion.puertos import OCR, AlmacenDocumentos, LectorRegiones
from radicacion.seguridad import detectar_mime, validar_anexo
from radicacion.texto import solo_digitos
from radicacion.transversal import avance
from radicacion.transversal.observabilidad import ALERTA_P1_ORIGINAL_ALTERADO

log = logging.getLogger(__name__)

DOC_CUERPO = "cuerpo"
DOC_CAMPOS = "campos"
NOMBRE_CUERPO = "Cuerpo de la solicitud"
NOMBRE_CAMPOS = "Campos del formulario"
NOMBRE_PRELLENADO = "Prellenado por PQRD"
MAX_SOLICITUDES_EN_CURSO = 10_000
MAX_CLAVES_CANDIDATAS = 300
MAX_REGIONES_VISION = 50
MAX_IMAGENES_VISION_SOLICITUD = 500
MAX_REINTENTOS_OCR = 2
MAX_PAGINAS_EN_MEMORIA = 512
_MARGEN_FIRMAS_S = 5.0
_EN_TURNO_POR_LECTOR = 8
_NUMEROS = re.compile(r"(\d(?<![\d.,]\d)(?:\d{0,2}(?:[.,]\d{3}){1,3}|\d{5,11}))(?!\d)")


class Prioridad(IntEnum):
    CUERPO_Y_FORMULARIO = 0
    PAGINAS_INICIALES = 1
    RESTO = 2


@dataclass(frozen=True)
class PasoLectura:
    prioridad: Prioridad
    documento_id: str
    documento_nombre: str
    tipo_documento: TipoDocumento
    desde: int = 0
    hasta: int | None = None
    relectura: bool = False


@dataclass
class TextoLeido:
    documento_id: str
    documento_nombre: str
    tipo_documento: TipoDocumento
    pagina: int | None
    texto: str
    campo: str | None = None
    origen: str = Origen.NATIVO.value
    confianza: float | None = None
    estado: str = EstadoPagina.ACEPTADA.value
    requiere_revision: bool = False
    campos_ocr: tuple[CampoOCR, ...] = ()
    pares: tuple[str, ...] = ()
    tablas: tuple[str, ...] = ()


@dataclass(frozen=True)
class CampoOCR:
    campo: str
    leido: str
    propuesta: str | None
    estado: str


@dataclass
class ErrorLectura:
    documento_id: str
    codigo: str
    detalle: str = ""
    pagina: int | None = None
    por_tiempo: bool = False
    corte: bool = False
    hasta: int | None = None
    intentada: bool = True


@dataclass(frozen=True)
class Tramo:
    """Tramo de un anexo leído hasta el final, sin corte de tiempo ni falla que lo interrumpiera."""
    anexo_id: str
    desde: int
    hasta: int | None


@dataclass
class ResultadoLectura:
    textos: list[TextoLeido] = field(default_factory=list)
    errores: list[ErrorLectura] = field(default_factory=list)
    tramos: list[Tramo] = field(default_factory=list)
    reabiertos: set[str] = field(default_factory=set)
    liberados: set[str] = field(default_factory=set)
    paginas: list[LecturaPagina] = field(default_factory=list)

    def agregar(self, otro: ResultadoLectura) -> None:
        self.textos += otro.textos
        self.errores += otro.errores
        self.tramos += otro.tramos
        self.paginas += otro.paginas


@dataclass
class _Abierto:
    anexo: Anexo | None = None
    paso: PasoLectura | None = None
    paginado: bool = False
    resultado: ResultadoLectura = field(default_factory=ResultadoLectura)
    paginas: list[tuple[PaginaExtraida, Future[PaginaLeida]]] = field(default_factory=list)
    en_turno: list[Future[PaginaLeida]] = field(default_factory=list)
    extraido: bool = False
    empezo: bool = False
    total_paginas: int = 0
    totales: dict[str, int | None] = field(default_factory=dict)

    def cancelar(self) -> None:
        for futuro in self.en_turno:
            self.empezo |= not futuro.cancel()


class AnexoBloqueado(Exception):
    ...


class OriginalAlterado(Exception):
    """El original del almacén no coincide con el sha256 registrado al recibirlo: no se lee."""


CON_CLAVE = frozenset({"pdf_con_clave_usuario", "comprimido_con_clave", "office_con_clave"})
TIEMPO_OCR = "tiempo_ocr"
SIN_LEER = "sin_leer"


@dataclass
class _EnCurso:
    limite: float
    cupo_vision: Cupo
    tiempo_firmas: float
    claves: tuple[str, ...] | None = None
    cerrados: dict[str, set[str]] = field(default_factory=dict)
    clave_de: dict[str, str] = field(default_factory=dict, repr=False)
    adelantados: dict[PasoLectura, _Abierto] = field(default_factory=dict)
    con_fallas: set[str] = field(default_factory=set)
    paginas_ocr: Counter[str] = field(default_factory=Counter)
    ocr_agotado: set[str] = field(default_factory=set)
    en_turno: list[Future[PaginaLeida]] = field(default_factory=list)


def decidir_lectura(solicitud: Solicitud, cfg: Config, bloqueados: set[str] | frozenset[str] = frozenset()
                    ) -> list[PasoLectura]:
    pasos: list[PasoLectura] = []
    if solicitud.campos:
        pasos.append(PasoLectura(Prioridad.CUERPO_Y_FORMULARIO, DOC_CAMPOS, nombre_campos(solicitud),
                                 TipoDocumento.CAMPOS_FORMULARIO))
    if solicitud.asunto or solicitud.cuerpo:
        pasos.append(PasoLectura(Prioridad.CUERPO_Y_FORMULARIO, DOC_CUERPO, NOMBRE_CUERPO, TipoDocumento.CUERPO))
    n = max(cfg.paginas_prioritarias, 1)
    legibles = [a for a in solicitud.anexos if a.id not in bloqueados]
    for anexo in legibles:
        pasos.append(PasoLectura(Prioridad.PAGINAS_INICIALES, anexo.id, anexo.nombre, TipoDocumento.ANEXO, 0, n))
    for anexo in legibles:
        if es_paginado(_mime(anexo)):
            pasos.append(PasoLectura(Prioridad.RESTO, anexo.id, anexo.nombre, TipoDocumento.ANEXO, n, None))
    return sorted(pasos, key=lambda p: p.prioridad)


def _mime(anexo: Anexo) -> str | None:
    return anexo.tipo_mime_real or anexo.tipo_mime_declarado


class Lector:
    """Ejecuta los pasos de lectura. Lee los originales desde el almacén; nunca desde el canal."""

    def __init__(self, cfg: Config, almacen: AlmacenDocumentos, ocr: OCR, vision: LectorRegiones | None = None,
                 aislador: aislamiento.Aislador | None = None, lectores: Lectores | None = None) -> None:
        self.cfg = cfg
        hilos, procesos = capacidad(cfg.hilos_ocr, cfg.procesos_lectura, cfg.memoria_maxima_lectura_mb)
        self.lectores = lectores or compartidos(hilos)
        self.almacen = almacen
        self.ocr = ocr
        if aislador is None and cfg.aislar_lectura:
            aislador = aislamiento.compartido(procesos, cfg.memoria_maxima_lectura_mb)
        self.aislador = aislador
        self.paginas = PaginasLeidas(MAX_PAGINAS_EN_MEMORIA)
        local = cfg.proveedor_ocr != "documentai"
        self.motores = Motores(ocr, vision, preparar=diagnostico.preparar, mosaicos=diagnostico.mosaicos,
                               recortar=preprocesamiento.recortar, ejecutar=self._tarea_acotada,
                               max_regiones=MAX_REGIONES_VISION,
                               max_reintentos=MAX_REINTENTOS_OCR if local else 1,
                               presupuesto_s=cfg.presupuesto_ocr_pagina_s,
                               releer_campos=local, leer_tarjetas=local)
        self._en_curso: OrderedDict[str, _EnCurso] = OrderedDict()
        self._validaciones: OrderedDict[str, dict[tuple[str, str], list[HallazgoSeguridad]]] = OrderedDict()
        self._candado = threading.Lock()

    def ejecutar(self, solicitud: Solicitud, pasos: list[PasoLectura],
                 siguientes: Iterable[PasoLectura] = ()) -> ResultadoLectura:
        """Lee los pasos. `siguientes`: los de la próxima fase; sus páginas entran al turno detrás de las de esta."""
        resultado = ResultadoLectura()
        anexos = {a.id: a for a in solicitud.anexos}
        en_curso = self._presupuesto(solicitud.id)
        motores = replace(self.motores, cupo_vision=en_curso.cupo_vision)
        if en_curso.claves is None:
            en_curso.claves = claves_candidatas(solicitud, MAX_CLAVES_CANDIDATAS)
        abiertos: list[_Abierto] = []
        try:
            for paso in pasos:
                abiertos.append(abierto := en_curso.adelantados.pop(paso, None) or _Abierto())
                if abierto.anexo is not None:
                    continue
                if paso.documento_id == DOC_CAMPOS:
                    abierto.resultado.textos.extend(textos_campos(solicitud))
                elif paso.documento_id == DOC_CUERPO:
                    abierto.resultado.textos.extend(mensaje := texto_cuerpo(solicitud))
                    for parte in mensaje:
                        avance.emitir("pagina", documento=DOC_CUERPO, nombre=NOMBRE_CUERPO, pagina=None,
                                      como_imagen=False, calidad=None, estado=EstadoPagina.ACEPTADA.value,
                                      texto=parte.texto)
                elif paso.documento_id in anexos:
                    self._esperar_lectores(en_curso)
                    if time.monotonic() >= en_curso.limite:
                        abierto.resultado.errores.append(ErrorLectura(
                            paso.documento_id, Estado.EXCEDIDO.value, "limite_tiempo_solicitud", paso.desde + 1,
                            por_tiempo=True, corte=True, hasta=paso.hasta, intentada=False))
                        continue
                    if paso.desde and paso.documento_id in en_curso.cerrados.get(paso.documento_id, ()):
                        continue
                    self._abrir_anexo(abierto, solicitud, anexos[paso.documento_id], paso, motores, en_curso)
            paginas = {a.paso.documento_id: a.total_paginas for a in abiertos if a.paso is not None}
            for paso in siguientes:
                if paginas.get(paso.documento_id, 0) <= paso.desde:
                    continue
                self._esperar_lectores(en_curso)
                if time.monotonic() < en_curso.limite:
                    en_curso.adelantados[paso] = siguiente = _Abierto()
                    self._abrir_anexo(siguiente, solicitud, anexos[paso.documento_id], paso, motores, en_curso)
            for abierto in abiertos:
                self._cerrar_anexo(abierto, resultado, en_curso)
        finally:
            for abierto in abiertos:
                abierto.cancelar()
        self._reintentar_con_clave(solicitud, anexos, pasos, resultado, motores, en_curso)
        en_curso.con_fallas |= {e.documento_id.split(":", 1)[0] for e in resultado.errores
                                if e.codigo in _LECTURA_PARCIAL and e.detalle not in CON_CLAVE}
        resultado.liberados = {a for a in {e.documento_id.split(":", 1)[0] for e in resultado.errores
                                           if e.codigo == DESBLOQUEADO}
                               if not en_curso.cerrados.get(a) and self._solo_por_clave(solicitud.id, anexos.get(a))}
        return resultado

    def _solo_por_clave(self, solicitud_id: str, anexo: Anexo | None) -> bool:
        """La recepción dejó el anexo en cuarentena solo porque traía contraseña y no se podía revisar."""
        if anexo is None:
            return False
        with self._candado:
            hallazgos = self._validaciones.get(solicitud_id, {}).get((anexo.sha256, anexo.nombre)) or []
        return {h.codigo for h in hallazgos if h.severidad in ("bloqueante", "cuarentena")} == {"zip_cifrado"}

    def _reintentar_con_clave(self, solicitud: Solicitud, anexos: dict[str, Anexo], pasos: list[PasoLectura],
                              resultado: ResultadoLectura, motores: Motores, en_curso: _EnCurso) -> None:
        for documento_id in _con_clave(resultado.errores):
            en_curso.cerrados.setdefault(documento_id.split(":", 1)[0], set()).add(documento_id)
        if not en_curso.cerrados:
            return
        previas = en_curso.claves or ()
        nuevas = tuple(c for c in claves_candidatas(solicitud, MAX_CLAVES_CANDIDATAS,
                                                    [t.texto for t in resultado.textos]) if c not in previas)
        if not nuevas:
            return
        en_curso.claves = nuevas + previas
        for paso in pasos:
            cerrados = en_curso.cerrados.get(paso.documento_id)
            if not cerrados or paso.documento_id not in anexos or time.monotonic() >= en_curso.limite:
                continue
            intento, abierto = ResultadoLectura(), _Abierto()
            try:
                self._abrir_anexo(abierto, solicitud, anexos[paso.documento_id], replace(paso, desde=0), motores,
                                  en_curso, solo=cerrados)
                self._cerrar_anexo(abierto, intento, en_curso)
            finally:
                abierto.cancelar()
            siguen = _con_clave(intento.errores)
            if siguen >= cerrados:
                continue
            resultado.errores[:] = [e for e in resultado.errores if e.documento_id not in cerrados]
            resultado.errores += [e for e in intento.errores if e not in resultado.errores and (
                e.por_tiempo or e.documento_id == paso.documento_id or _dentro_de(e.documento_id, cerrados))]
            resultado.textos += intento.textos
            resultado.paginas += intento.paginas
            if paso.documento_id in cerrados:
                resultado.tramos += intento.tramos
            en_curso.cerrados[paso.documento_id] = siguen
            if not siguen and paso.documento_id not in en_curso.con_fallas:
                resultado.reabiertos.add(paso.documento_id)

    def iniciar(self, solicitud_id: str) -> None:
        self._soltar(solicitud_id)
        self._presupuesto(solicitud_id)

    def finalizar(self, solicitud_id: str) -> None:
        self._soltar(solicitud_id)
        with self._candado:
            self._validaciones.pop(solicitud_id, None)

    def _soltar(self, solicitud_id: str) -> None:
        with self._candado:
            en_curso = self._en_curso.pop(solicitud_id, None)
        for abierto in en_curso.adelantados.values() if en_curso else ():
            abierto.cancelar()

    def recordar_validaciones(self, solicitud_id: str,
                              validaciones: dict[tuple[str, str], list[HallazgoSeguridad]]) -> None:
        with self._candado:
            self._validaciones.setdefault(solicitud_id, {}).update(validaciones)
            self._validaciones.move_to_end(solicitud_id)
            while len(self._validaciones) > MAX_SOLICITUDES_EN_CURSO:
                self._validaciones.popitem(last=False)

    def _presupuesto(self, solicitud_id: str) -> _EnCurso:
        with self._candado:
            if solicitud_id not in self._en_curso:
                self._en_curso[solicitud_id] = _EnCurso(time.monotonic() + self.cfg.tiempo_maximo_solicitud_s,
                                                        Cupo(MAX_IMAGENES_VISION_SOLICITUD),
                                                        self.cfg.firma_tiempo_maximo_s)
                while len(self._en_curso) > MAX_SOLICITUDES_EN_CURSO:
                    self._en_curso.popitem(last=False)
            return self._en_curso[solicitud_id]

    def _abrir_anexo(self, abierto: _Abierto, solicitud: Solicitud, anexo: Anexo, paso: PasoLectura,
                     motores: Motores, en_curso: _EnCurso, solo: set[str] | None = None) -> None:
        resultado = abierto.resultado
        abierto.anexo, abierto.paso = anexo, paso
        try:
            contenido = self._contenido_verificado(anexo, solicitud.id)
        except AnexoBloqueado as e:
            log.warning("Anexo %s no se lee: bloqueado por seguridad", anexo.id)
            resultado.errores.append(ErrorLectura(anexo.id, "bloqueado", str(e)))
            return
        except OriginalAlterado:
            log.error("Anexo %s no se lee: el original del almacén no coincide con el recibido", anexo.id,
                      extra={"alerta": ALERTA_P1_ORIGINAL_ALTERADO, "solicitud_id": solicitud.id, "anexo_id": anexo.id})
            resultado.errores.append(ErrorLectura(anexo.id, "error_lectura", "integridad_sha256"))
            return
        except Exception as e:  # noqa: BLE001 - el error de un anexo no detiene la solicitud
            log.warning("Anexo %s no se pudo leer (%s)", anexo.id, type(e).__name__)
            resultado.errores.append(ErrorLectura(anexo.id, "error_lectura", type(e).__name__))
            return
        mime = _mime(anexo) or detectar_mime(contenido, anexo.nombre)
        avance.emitir("anexo", documento=anexo.id, nombre=anexo.nombre, paginas=None)
        if paso.desde == 0 and not paso.relectura:
            self._verificar_firmas(solicitud, anexo, contenido, mime, resultado.errores, en_curso)
        limite = min(time.monotonic() + self.cfg.tiempo_maximo_documento_s, en_curso.limite)
        abierto.paginado = es_paginado(mime)
        propia = en_curso.clave_de.get(anexo.id)
        claves = ((propia,) if propia else ()) + (en_curso.claves or ())
        for documento in self._extraer(contenido, mime, abierto, claves, limite, solicitud.recibido_en, en_curso):
            if documento.clave:
                en_curso.clave_de[anexo.id] = documento.clave
            if documento.estado == Estado.LEIDO:
                abierto.total_paginas = documento.total_paginas or 0
                abierto.totales.update(_totales(anexo, documento))
            self._registrar_documento(anexo.id, documento, paso.desde, resultado.errores)
            _avisar_paginas(anexo, documento)
            for pagina in documento.paginas:
                if solo is None or _dentro_de(_documento_id(anexo, pagina), solo):
                    self._encolar(abierto, solicitud.id, pagina, motores, en_curso)
            if anexo.id in en_curso.ocr_agotado and not any(p.texto.strip() for p in documento.paginas):
                abierto.extraido = True
                break

    def _cerrar_anexo(self, abierto: _Abierto, resultado: ResultadoLectura, en_curso: _EnCurso) -> None:
        anexo, paso = abierto.anexo, abierto.paso
        if anexo is not None and self._recoger(abierto, en_curso.limite) and abierto.extraido:
            abierto.resultado.tramos.append(Tramo(anexo.id, paso.desde, paso.hasta if abierto.paginado else None))
        resultado.agregar(abierto.resultado)

    def _verificar_firmas(self, solicitud: Solicitud, anexo: Anexo, contenido: bytes, mime: str,
                          errores: list[ErrorLectura], en_curso: _EnCurso) -> None:
        if mime != MIME_P7M and not (mime == "application/pdf" and b"/ByteRange" in contenido):
            return
        inicio = time.monotonic()
        try:
            avisos = self._avisos_de_firma(solicitud, anexo, contenido, mime, inicio + en_curso.tiempo_firmas)
        except aislamiento.LimiteExcedido as e:
            avisos = [Aviso(firmas.NO_VERIFICABLE, "tiempo_agotado" if str(e) == "limite_tiempo" else str(e))]
        except Exception as e:  # noqa: BLE001 - una firma que no se pudo verificar no detiene la lectura
            avisos = [Aviso(firmas.NO_VERIFICABLE, type(e).__name__)]
        usado = time.monotonic() - inicio
        en_curso.tiempo_firmas -= usado
        en_curso.limite += usado
        for aviso in avisos:
            (log.warning if aviso.codigo in firmas.HALLAZGOS else log.info)("Anexo %s: %s", anexo.id, aviso.codigo)
            errores.append(ErrorLectura(anexo.id, aviso.codigo, aviso.detalle))

    def _avisos_de_firma(self, solicitud: Solicitud, anexo: Anexo, contenido: bytes, mime: str,
                         limite: float) -> list[Aviso]:
        if time.monotonic() >= limite:
            return [Aviso(firmas.NO_VERIFICABLE, "tiempo_agotado")]
        documento = None
        if mime == MIME_P7M:
            digests = self._tarea_hasta(limite + _MARGEN_FIRMAS_S, firmas.digests_desacoplados, contenido)
            documento = None if digests is None else self._documento_de_firma(solicitud, anexo, digests)
        contenido_documento = None
        if documento is not None:
            try:
                contenido_documento = self._contenido_verificado(documento, solicitud.id)
            except Exception:  # noqa: BLE001 - sin su documento la firma desacoplada queda no verificable
                documento = None
        return self._tarea_hasta(limite + _MARGEN_FIRMAS_S, firmas.verificar, contenido, self.cfg,
                                 solicitud.recibido_en, contenido_documento, documento.id if documento else "",
                                 limite - time.monotonic())

    def _documento_de_firma(self, solicitud: Solicitud, anexo: Anexo,
                            digests: tuple[tuple[str, bytes], ...]) -> Anexo | None:
        candidatos = [(a, a.nombre) for a in solicitud.anexos
                      if a.id != anexo.id and not a.bloqueado and _mime(a) != MIME_P7M]

        def resumen(candidato: Anexo, algoritmo: str) -> bytes | None:
            if algoritmo == "sha256" and candidato.sha256:
                return bytes.fromhex(candidato.sha256)
            try:
                return hashlib.new(algoritmo, self._contenido_verificado(candidato, solicitud.id)).digest()
            except Exception:  # noqa: BLE001 - un candidato ilegible no es el documento de la firma
                return None

        return firmas.documento_de_firma(anexo.nombre, digests, candidatos, resumen)

    def _encolar(self, abierto: _Abierto, solicitud_id: str, pagina: PaginaExtraida, motores: Motores,
                 en_curso: _EnCurso) -> None:
        """Envía la página y sus regiones a los lectores. La imagen solo la guarda la tarea: se suelta al leerla."""
        anexo, errores = abierto.anexo, abierto.resultado.errores
        documento = (_documento_id(anexo, pagina), _nombre(anexo, pagina))
        leer = avance.enlazar(self.paginas.leer_avisando)
        ligera = replace(pagina, imagen=None, regiones=[])

        def enviar(leida: PaginaExtraida, *argumentos) -> None:
            futuro = self.lectores.enviar(solicitud_id, leer, *documento, *argumentos,
                                          de_fondo=self.cfg.lectura_de_fondo)
            abierto.en_turno.append(futuro)
            en_curso.en_turno.append(futuro)
            abierto.paginas.append((leida, futuro))

        def con_su_texto() -> None:
            futuro: Future[PaginaLeida] = Future()
            futuro.set_result(self.paginas.leer_avisando(*documento, pagina.numero, pagina.texto, None, None, motores))
            abierto.paginas.append((ligera, futuro))

        if pagina.imagen is not None and not self._cupo_ocr(anexo.id, pagina.numero, en_curso, errores):
            if pagina.texto.strip():
                con_su_texto()
            else:
                _registrar_pagina(abierto.resultado, anexo, pagina, abierto.totales.get(documento[0]),
                                  Origen.OCR.value, SIN_LEER, motivo="max_paginas_ocr_anexo")
            return
        if pagina.imagen is None:
            con_su_texto()
        else:
            enviar(ligera, pagina.numero, pagina.texto, pagina.imagen, pagina.mime_imagen, motores, pagina.mixta,
                   pagina.clave)
        for k, region in enumerate(pagina.regiones, start=1):
            if not self._cupo_ocr(anexo.id, pagina.numero, en_curso, errores):
                break
            enviar(_pagina_de_region(pagina, k), pagina.numero, "", region.imagen, region.mime, motores, False,
                   f"{pagina.clave}:r{k}", region.baja_resolucion)

    def _esperar_lectores(self, en_curso: _EnCurso) -> float:
        """Con muchas páginas en turno no se extraen más: sus imágenes ocupan memoria. Devuelve lo que esperó."""
        inicio = time.monotonic()
        en_curso.en_turno = [f for f in en_curso.en_turno if not f.done()]
        sobran = len(en_curso.en_turno) - _EN_TURNO_POR_LECTOR * self.lectores.cantidad
        if sobran > 0:
            wait(en_curso.en_turno[:sobran], timeout=max(en_curso.limite - inicio, 0.0))
        return time.monotonic() - inicio

    def _cupo_ocr(self, anexo_id: str, pagina: int | None, en_curso: _EnCurso, errores: list[ErrorLectura]) -> bool:
        if en_curso.paginas_ocr[anexo_id] < self.cfg.max_paginas_ocr_anexo:
            en_curso.paginas_ocr[anexo_id] += 1
            return True
        if anexo_id not in en_curso.ocr_agotado:
            en_curso.ocr_agotado.add(anexo_id)
            errores.append(ErrorLectura(anexo_id, Estado.EXCEDIDO.value, "max_paginas_ocr_anexo", pagina))
        return False

    def _recoger(self, abierto: _Abierto, limite: float) -> bool:
        anexo, pendientes, resultado, hasta = abierto.anexo, abierto.paginas, abierto.resultado, abierto.paso.hasta
        for i, (pagina, futuro) in enumerate(pendientes):
            wait([futuro], timeout=max(limite - time.monotonic(), 0.0))
            if not futuro.done():
                abierto.cancelar()
                resto = [p for p, _ in pendientes[i:]]
                for p in resto:
                    _registrar_pagina(resultado, anexo, p, abierto.totales.get(_documento_id(anexo, p)),
                                      Origen.OCR.value, SIN_LEER, motivo="limite_tiempo_solicitud")
                desde = 1 if any(p.sufijo for p in resto) else \
                    min((p.numero for p in resto if p.numero is not None), default=pagina.numero)
                resultado.errores.append(ErrorLectura(anexo.id, Estado.EXCEDIDO.value, "limite_tiempo_solicitud",
                                                      desde, por_tiempo=True, corte=True, hasta=hasta,
                                                      intentada=abierto.empezo))
                if any((p.sufijo, p.numero) == (pagina.sufijo, pagina.numero) for p, _ in pendientes[:i]):
                    resultado.errores.append(ErrorLectura(_documento_id(anexo, pagina), Estado.EXCEDIDO.value,
                                                          "limite_tiempo_solicitud", pagina.numero, por_tiempo=True))
                return False
            self._agregar_pagina(anexo, pagina, futuro, resultado, abierto.totales.get(_documento_id(anexo, pagina)))
        return True

    def _extraer(self, contenido: bytes, mime: str, abierto: _Abierto, claves: tuple[str, ...], limite: float,
                 recepcion: datetime, en_curso: _EnCurso):
        """Genera los tramos extraídos; los formatos paginados se piden por bloques dentro del tiempo máximo."""
        anexo, paso, errores = abierto.anexo, abierto.paso, abierto.resultado.errores
        bloque = max(self.cfg.paginas_por_bloque, 1) if por_bloques(mime) else None
        desde = paso.desde
        while True:
            if desde > paso.desde:
                limite = min(limite + self._esperar_lectores(en_curso), en_curso.limite)
            if desde > paso.desde and time.monotonic() >= limite:
                errores.append(ErrorLectura(anexo.id, Estado.EXCEDIDO.value, "limite_tiempo", desde + 1,
                                            por_tiempo=True, corte=True, hasta=paso.hasta))
                return
            hasta = paso.hasta if bloque is None else _minimo(paso.hasta, desde + bloque)
            try:
                documento = self._tarea_hasta(limite, extraer_en_trabajador, contenido, mime, anexo.nombre, self.cfg,
                                              desde, hasta, claves, recepcion)
            except aislamiento.LimiteExcedido as e:
                tiempo = tiempo_agotado(e)
                errores.append(ErrorLectura(anexo.id, Estado.EXCEDIDO.value, str(e), desde + 1, por_tiempo=tiempo,
                                            corte=tiempo, hasta=paso.hasta if tiempo else None))
                return
            except Exception as e:  # noqa: BLE001 - fallo inesperado del extractor: se informa y se sigue
                log.warning("Anexo %s: extracción fallida (%s)", anexo.id, type(e).__name__)
                errores.append(ErrorLectura(anexo.id, "error_lectura", type(e).__name__))
                return
            yield documento
            if bloque is None or documento.estado != Estado.LEIDO or documento.total_paginas is None:
                abierto.extraido = True
                return
            fin = _minimo(paso.hasta, documento.total_paginas)
            if hasta >= fin:
                abierto.extraido = True
                return
            desde = hasta

    def _registrar_documento(self, anexo_id: str, documento: DocumentoExtraido, desde: int,
                             errores: list[ErrorLectura]) -> None:
        if documento.estado != Estado.LEIDO and desde == 0:
            errores.append(ErrorLectura(anexo_id, documento.estado.value, documento.motivo))
        for aviso in documento.avisos:
            errores.append(ErrorLectura(f"{anexo_id}:{aviso.sufijo}" if aviso.sufijo else anexo_id,
                                        aviso.codigo, aviso.detalle))

    def _agregar_pagina(self, anexo: Anexo, pagina: PaginaExtraida, futuro: Future[PaginaLeida],
                        resultado: ResultadoLectura, total: int | None = None) -> None:
        documento_id = _documento_id(anexo, pagina)
        try:
            leida = futuro.result()
        except Exception as e:  # noqa: BLE001 - una página que el OCR no pudo leer no detiene el documento
            if tiempo_agotado(e):
                log.warning("Anexo %s página %s: OCR sin terminar por tiempo", anexo.id, pagina.numero)
                resultado.errores.append(ErrorLectura(documento_id, Estado.EXCEDIDO.value, TIEMPO_OCR, pagina.numero,
                                                      por_tiempo=True))
                _registrar_pagina(resultado, anexo, pagina, total, Origen.OCR.value, SIN_LEER, motivo=TIEMPO_OCR)
                return
            log.warning("Anexo %s página %s: OCR fallido (%s)", anexo.id, pagina.numero, type(e).__name__)
            resultado.errores.append(ErrorLectura(documento_id, "error_lectura", type(e).__name__, pagina.numero))
            _registrar_pagina(resultado, anexo, pagina, total, Origen.OCR.value, SIN_LEER, motivo="error_lectura")
            return
        _registrar_pagina(resultado, anexo, pagina, total, leida.origen.value,
                          SIN_LEER if leida.tiempo_agotado else leida.estado.value,
                          motivo=TIEMPO_OCR if leida.tiempo_agotado else leida.motivo,
                          confianza_lectura=leida.confianza, requiere_revision=leida.requiere_revision,
                          giro=leida.giro)
        log.info("Anexo %s página %s: origen=%s estado=%s confianza=%s intentos=%s", anexo.id, pagina.numero,
                 leida.origen.value, leida.estado.value, leida.confianza,
                 [(i.origen.value, i.motor, i.version, i.confianza, i.rechazo) for i in leida.intentos])
        if leida.tiempo_agotado:
            resultado.errores.append(ErrorLectura(documento_id, Estado.EXCEDIDO.value, TIEMPO_OCR, pagina.numero,
                                                  por_tiempo=True))
        elif leida.estado == EstadoPagina.BAJA_CALIDAD:
            resultado.errores.append(ErrorLectura(documento_id, "baja_calidad", leida.motivo or "", pagina.numero))
        elif leida.estado == EstadoPagina.VACIA and leida.motivo == "en_blanco":
            resultado.errores.append(ErrorLectura(documento_id, "pagina_en_blanco", "", pagina.numero))
        revisar = tuple(CampoOCR(c.campo, c.texto_ocr, c.propuesta, c.estado) for c in leida.campos
                        if c.estado != "confirmado" and c.campo != "numero")
        for campo in revisar:
            resultado.errores.append(ErrorLectura(documento_id, f"campo_ocr_{campo.estado}", campo.campo,
                                                  pagina.numero))
        if not leida.texto.strip():
            return
        resultado.textos.append(TextoLeido(
            documento_id=documento_id,
            documento_nombre=_nombre(anexo, pagina),
            tipo_documento=TipoDocumento.ANEXO, pagina=pagina.numero, texto=leida.texto,
            origen=leida.origen.value, confianza=leida.confianza, estado=leida.estado.value,
            requiere_revision=leida.requiere_revision, campos_ocr=revisar,
            pares=tuple(p.con_region() for p in leida.disposicion.pares if not disposicion.en_texto(p, leida.texto)),
            tablas=tuple("\n".join(t.con_region()) for t in leida.disposicion.tablas),
        ))

    def _tarea_acotada(self, tiempo_maximo_s: float, funcion, *argumentos):
        """Tarea de imagen aislada con el menor entre `timeout_ocr_s` y lo que le queda a la página."""
        return self._tarea_hasta(time.monotonic() + min(self.cfg.timeout_ocr_s, tiempo_maximo_s), funcion, *argumentos)

    def _tarea_hasta(self, limite: float, funcion, *argumentos):
        if self.aislador is None:
            return funcion(*argumentos)
        return self.aislador.ejecutar(funcion, *argumentos, tiempo_maximo=limite - time.monotonic())

    def _contenido_verificado(self, anexo: Anexo, solicitud_id: str) -> bytes:
        """Lee el original y repite los controles: integridad (sha256) y tipo/tamaño permitidos."""
        if not anexo.ruta_almacen:
            raise FileNotFoundError("anexo_sin_ruta")
        contenido = self.almacen.leer(anexo.ruta_almacen)
        huella = sha256(contenido)
        if anexo.sha256 and huella != anexo.sha256:
            raise OriginalAlterado(anexo.id)
        codigos = [h.codigo for h in self._hallazgos(solicitud_id, anexo, contenido, huella)
                   if h.severidad == "bloqueante"]
        if codigos:
            raise AnexoBloqueado(",".join(codigos))
        return contenido

    def _hallazgos(self, solicitud_id: str, anexo: Anexo, contenido: bytes, huella: str) -> list[HallazgoSeguridad]:
        clave = (huella, anexo.nombre)
        with self._candado:
            previos = self._validaciones.get(solicitud_id, {}).get(clave)
        if previos is not None:
            return previos
        hallazgos = validar_anexo(anexo.nombre, contenido, self.cfg, anexo.id, renombrable=True)
        self.recordar_validaciones(solicitud_id, {clave: hallazgos})
        return hallazgos


_PRIORIDAD_ESTADO = (
    ("bloqueado", EstadoLecturaAnexo.BLOQUEADO), ("protegido", EstadoLecturaAnexo.PROTEGIDO),
    ("danado", EstadoLecturaAnexo.DANADO), ("no_soportado", EstadoLecturaAnexo.NO_SOPORTADO),
    ("vacio", EstadoLecturaAnexo.ILEGIBLE), ("baja_calidad", EstadoLecturaAnexo.ILEGIBLE),
    ("excedido", EstadoLecturaAnexo.INCOMPLETO), ("error_lectura", EstadoLecturaAnexo.ERROR),
)


_LECTURA_PARCIAL = frozenset({"excedido", "paginas_truncadas", "protegido", "danado", "no_soportado", "error_lectura"})


def estados_anexos(pasos: list[PasoLectura], resultado: ResultadoLectura) -> dict[str, EstadoLecturaAnexo]:
    ids = {p.documento_id for p in pasos if p.tipo_documento == TipoDocumento.ANEXO}
    desde_inicio = {p.documento_id for p in pasos if p.tipo_documento == TipoDocumento.ANEXO and p.desde == 0}
    con_texto = {t.documento_id.split(":", 1)[0] for t in resultado.textos}
    codigos: dict[str, set[str]] = {}
    for error in resultado.errores:
        codigos.setdefault(error.documento_id.split(":", 1)[0], set()).add(error.codigo)
    estados: dict[str, EstadoLecturaAnexo] = {}
    for anexo_id in ids:
        presentes = codigos.get(anexo_id, set())
        if anexo_id in con_texto:
            parcial = bool(_LECTURA_PARCIAL & presentes)
            estados[anexo_id] = EstadoLecturaAnexo.INCOMPLETO if parcial else EstadoLecturaAnexo.LEIDO
            continue
        estado = next((e for c, e in _PRIORIDAD_ESTADO if c in presentes), None)
        if estado is None and anexo_id in desde_inicio:
            estado = EstadoLecturaAnexo.ILEGIBLE
        elif estado == EstadoLecturaAnexo.INCOMPLETO and anexo_id in desde_inicio:
            estado = EstadoLecturaAnexo.ERROR
        if estado is not None:
            estados[anexo_id] = estado
    return estados


def _con_clave(errores: Iterable[ErrorLectura]) -> set[str]:
    return {e.documento_id for e in errores
            if e.codigo == Estado.PROTEGIDO.value and e.detalle in CON_CLAVE}


def _dentro_de(documento_id: str, documentos: set[str]) -> bool:
    return any(documento_id == d or documento_id.startswith(f"{d}:") for d in documentos)


def _documento_id(anexo: Anexo, pagina: PaginaExtraida) -> str:
    return f"{anexo.id}:{pagina.sufijo}" if pagina.sufijo else anexo.id


def _nombre(anexo: Anexo, pagina: PaginaExtraida) -> str:
    return f"{anexo.nombre} > {pagina.nombre_interno}" if pagina.nombre_interno else anexo.nombre


def _avisar_paginas(anexo: Anexo, documento: DocumentoExtraido) -> None:
    propias = documento.paginas_propias
    if propias or documento.internos:
        avance.emitir("anexo", documento=anexo.id, nombre=anexo.nombre, paginas=propias or 0)
    for sufijo, (nombre, total) in documento.internos.items():
        if total:
            avance.emitir("anexo", documento=f"{anexo.id}:{sufijo}", nombre=f"{anexo.nombre} > {nombre}", paginas=total)


def _leer_avisando(paginas: PaginasLeidas, documento_id: str, nombre: str, numero: int | None, texto: str,
                   imagen: bytes | None, *argumentos):
    if imagen is not None:
        avance.emitir("leyendo", documento=documento_id, nombre=nombre, pagina=numero)
        leida = paginas.leer(texto, imagen, *argumentos)
    else:
        leida = leer_pagina(texto, imagen, *argumentos)
    avance.emitir("pagina", documento=documento_id, nombre=nombre, pagina=numero, como_imagen=imagen is not None,
                  calidad=leida.confianza, estado=leida.estado.value, texto=leida.texto)
    return leida


class PaginasLeidas:

    def __init__(self, maximo: int) -> None:
        self.maximo = maximo
        self._lecturas: OrderedDict[str, Future[PaginaLeida]] = OrderedDict()
        self._candado = threading.Lock()

    def leer(self, texto: str, imagen: bytes, mime: str | None, motores: Motores, mixta: bool = False,
             clave: str | None = None, vision_directa: bool = False) -> PaginaLeida:
        huella = hashlib.sha256(imagen).hexdigest() + hashlib.sha256(texto.encode("utf-8", "surrogatepass")).hexdigest()
        llave = f"{huella}:{mime}:{mixta}:{vision_directa}:{id(motores.ocr)}:{motores.vision is not None}"
        with self._candado:
            futuro = self._lecturas.get(llave)
            propia = futuro is None
            if propia:
                futuro = Future()
                self._lecturas[llave] = futuro
                while len(self._lecturas) > self.maximo:
                    self._lecturas.popitem(last=False)
            else:
                self._lecturas.move_to_end(llave)
        if not propia:
            return _copia(futuro.result())
        try:
            leida = leer_pagina(texto, imagen, mime, motores, mixta, clave, vision_directa)
        except BaseException as error:
            self._olvidar(llave, futuro)
            futuro.set_exception(error)
            raise
        if leida.tiempo_agotado or leida.motivo in aislamiento.MOTIVOS_DE_TIEMPO:
            self._olvidar(llave, futuro)
        futuro.set_result(leida)
        return _copia(leida)

    def leer_avisando(self, *argumentos) -> PaginaLeida:
        return _leer_avisando(self, *argumentos)

    def _olvidar(self, llave: str, futuro: Future) -> None:
        with self._candado:
            if self._lecturas.get(llave) is futuro:
                del self._lecturas[llave]


def _copia(leida: PaginaLeida) -> PaginaLeida:
    return replace(leida, intentos=list(leida.intentos), regiones=list(leida.regiones), campos=list(leida.campos))


def _pagina_de_region(pagina: PaginaExtraida, indice: int) -> PaginaExtraida:
    return PaginaExtraida(pagina.numero, clave=f"{pagina.clave}:r{indice}", sufijo=pagina.sufijo,
                          nombre_interno=pagina.nombre_interno, region=True)


def _registrar_pagina(resultado: ResultadoLectura, anexo: Anexo, pagina: PaginaExtraida, total: int | None,
                      origen_texto: str, estado: str, **detalle) -> None:
    # Una región incrustada no es una página: su texto queda en los fragmentos de la página.
    if not pagina.region:
        resultado.paginas.append(LecturaPagina(
            documento_id=_documento_id(anexo, pagina), documento_nombre=_nombre(anexo, pagina),
            origen_texto=origen_texto, estado=estado, pagina=pagina.numero, total_paginas=total, **detalle))


def _totales(anexo: Anexo, documento: DocumentoExtraido) -> dict[str, int | None]:
    totales: dict[str, int | None] = {f"{anexo.id}:{sufijo}": total for sufijo, (_, total) in documento.internos.items()}
    if documento.paginas_propias:
        totales[anexo.id] = documento.paginas_propias
    return totales


def claves_candidatas(solicitud: Solicitud, maximo: int, textos: Iterable[str] = ()) -> tuple[str, ...]:
    vistos: dict[str, None] = {}

    def agregar(numero: str) -> None:
        if not 6 <= len(numero) <= 12:
            return
        vistos.setdefault(numero, None)
        if numero[0] in "89" and len(numero) == 9:
            vistos.setdefault(f"{numero}{digito_verificacion_nit(numero)}", None)
        elif numero[0] in "89" and len(numero) == 10 and str(digito_verificacion_nit(numero[:9])) == numero[9]:
            vistos.setdefault(numero[:9], None)

    def numeros(texto: str) -> None:
        for coincidencia in _NUMEROS.finditer(texto):
            agregar(re.sub(r"[.,]", "", coincidencia.group(1)))

    numeros("\n".join([solicitud.asunto or "", solicitud.cuerpo, *solicitud.campos.values(),
                       *(re.sub(r"[_-]", " ", a.nombre) for a in solicitud.anexos)]))
    for nit in sorted(propios()["nits"]):
        agregar(nit)
    textos = list(textos)
    for texto in textos:
        for mencion in menciones(texto):
            agregar(solo_digitos(mencion.numero))
    for texto in textos:
        numeros(texto)
    return tuple(vistos)[:max(maximo, 0)]


def _minimo(a: int | None, b: int) -> int:
    return b if a is None else min(a, b)


def nombre_campos(solicitud: Solicitud) -> str:
    return NOMBRE_PRELLENADO if solicitud.canal == Canal.RECLASIFICACION_PQRD else NOMBRE_CAMPOS


def textos_campos(solicitud: Solicitud) -> list[TextoLeido]:
    return [TextoLeido(DOC_CAMPOS, nombre_campos(solicitud), TipoDocumento.CAMPOS_FORMULARIO, None, valor, campo=nombre)
            for nombre, valor in solicitud.campos.items() if valor.strip()]


def texto_cuerpo(solicitud: Solicitud) -> list[TextoLeido]:
    partes = [_linea_de(solicitud), f"Asunto: {solicitud.asunto}" if solicitud.asunto else "", solicitud.cuerpo]
    texto = "\n\n".join(p for p in partes if p.strip())
    return [TextoLeido(DOC_CUERPO, NOMBRE_CUERPO, TipoDocumento.CUERPO, None, texto)] if texto else []


def _linea_de(solicitud: Solicitud) -> str:
    """Quién envió el correo, tal como lo dice el canal (nunca se usa como dato verificado: es contexto)."""
    if solicitud.canal != Canal.CORREO or not solicitud.remitente:
        return ""
    nombre = " ".join((solicitud.remitente_nombre or "").replace("<", " ").replace(">", " ").split())
    buzon = f"{nombre} <{solicitud.remitente}>" if nombre else solicitud.remitente
    interno = es_dominio_propio(solicitud.remitente) \
        and remitente_confiable(solicitud.remitente, solicitud.autenticacion_remitente)
    return f"Reenviado desde un buzón de la entidad: {buzon}" if interno else f"De: {buzon}"
