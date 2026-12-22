"""Ejecución del banco de campos."""
from __future__ import annotations

import shutil
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from radicacion.config import Config
from radicacion.evaluacion.banco_campos import MODOS_FUENTE, CorpusCampos, SolicitudBanco, generar
from radicacion.evaluacion.banco_campos_ia import VARIANTES_IA, IACampos
from radicacion.evaluacion.etiquetas import id_externo
from radicacion.parametros import DEFINICIONES

PROVEEDORES_OCR = ("tesseract", "simulado")
UMBRAL_PRODUCCION = DEFINICIONES["umbral_confianza"].defecto


@dataclass(frozen=True)
class FragmentoLeido:
    id: str
    documento: str
    texto: str
    origen: str | None
    confianza: float | None
    revision: bool


@dataclass(frozen=True)
class CampoObservado:
    valor: str | None
    fuente: str | None
    metodo: str | None
    confianza: float
    obligatorio: bool
    advertencias: tuple[str, ...]
    fragmento: str | None
    cita: str | None


@dataclass
class Observacion:
    """Lo que P2 dejó para una solicitud en una variante."""
    solicitud: SolicitudBanco
    variante: str
    decision: str
    confianza: float = 0.0
    motivos: tuple[str, ...] = ()
    observaciones: tuple[str, ...] = ()
    campos: dict[str, CampoObservado] = field(default_factory=dict)
    fragmentos: dict[str, FragmentoLeido] = field(default_factory=dict)
    vecinos: tuple[str, ...] = ()
    radicado: str | None = None


@dataclass
class EjecucionCampos:
    corpus: CorpusCampos
    umbral: float
    proveedor_ocr: str
    observaciones: list[Observacion]
    segundos_p1: float
    segundos_p2: float
    p1: dict[str, int]


def nombre_variante(ia: str, modo: str) -> str:
    return f"{ia}+{modo}"


def ejecutar(perfil: str, trabajo: Path, *, base: Config | None = None, umbral: float | None = None,
             variantes_ia: tuple[str, ...] = VARIANTES_IA, modos_fuente: tuple[str, ...] = MODOS_FUENTE,
             proveedor_ocr: str = "tesseract", trabajadores: int = 1) -> EjecucionCampos:
    """Genera el corpus del perfil en `trabajo`, corre P1 y luego P2 en cada variante."""
    if proveedor_ocr not in PROVEEDORES_OCR:
        raise ValueError(f"proveedor de OCR no soportado en el banco de campos: {proveedor_ocr}")
    corpus = generar(perfil)
    for previo in [trabajo / "entrada", trabajo / "entrada_inyeccion", trabajo / "p1", *trabajo.glob("p2_*")]:
        shutil.rmtree(previo, ignore_errors=True)
    entrada, inyeccion = corpus.escribir(trabajo)
    lote = len(corpus.solicitudes) + 1
    base = base or Config()
    cfg = base.model_copy(update={
        "ambiente": "local", "dir_datos": trabajo / "p1", "dir_entrada": entrada, "proveedor_ocr": proveedor_ocr,
        "aislar_lectura": base.aislar_lectura and proveedor_ocr == "tesseract", "lote_recepcion": lote,
        "lote_analisis": lote, "lote_pendientes": lote, "concurrencia_recepcion": max(1, trabajadores)})
    inicio = time.perf_counter()
    resumen_p1, ids, fragmentos = _p1(cfg, entrada, inyeccion, corpus)
    segundos_p1 = time.perf_counter() - inicio
    umbral = UMBRAL_PRODUCCION if umbral is None else umbral
    observaciones: list[Observacion] = []
    inicio = time.perf_counter()
    for ia in variantes_ia:
        for modo in modos_fuente:
            observaciones += _p2(cfg, trabajo, corpus, ids, fragmentos, ia, modo, umbral)
    return EjecucionCampos(corpus, umbral, proveedor_ocr, observaciones, segundos_p1,
                           time.perf_counter() - inicio, resumen_p1)


def _p1(cfg: Config, entrada: Path, inyeccion: Path, corpus: CorpusCampos):
    """Dos pasadas sobre la misma base."""
    from radicacion.adaptadores.fuente_carpeta import FuenteCarpeta
    from radicacion.adaptadores.ocr_fabrica import construir_ocr, construir_vision
    from radicacion.app.contenedor import construir_p1
    from radicacion.app.job_p1 import ProcesadorRecepcion
    from radicacion.evaluacion.ejecucion import OCRCorpus
    from radicacion.p1_recepcion.pipeline import ProyectoRecepcion

    c1 = construir_p1(cfg)
    resumen: Counter[str] = Counter()
    ids: dict[str, str | None] = {}
    fragmentos: dict[str, dict[str, FragmentoLeido]] = {}
    for carpeta, simulado in ((entrada, cfg.proveedor_ocr == "simulado"), (inyeccion, True)):
        propias = [s for s in corpus.solicitudes if (s.confianza_ocr is not None) == (carpeta == inyeccion)]
        if not propias:
            continue
        cfg_pasada = cfg.model_copy(update={"aislar_lectura": cfg.aislar_lectura and not simulado})
        ocr = OCRCorpus(carpeta) if simulado else construir_ocr(cfg_pasada)
        p1 = ProyectoRecepcion(cfg_pasada, c1.kb, c1.originales, ocr, c1.auditoria, vision=construir_vision(cfg))
        fuente = FuenteCarpeta(carpeta)
        resumen.update(ProcesadorRecepcion(p1, fuente, concurrencia=cfg.concurrencia_recepcion,
                                           max_fallas_seguidas=cfg.fallas_para_abrir_circuito).ejecutar(len(propias) + 1))
        desenlaces = fuente.desenlaces()
        for s in propias:
            sid = (desenlaces.get(id_externo(carpeta / s.archivo)) or {}).get("solicitud_id")
            ids[s.id] = sid
            fragmentos[s.id] = {f.id: FragmentoLeido(f.id, f.documento_nombre, f.texto, f.origen_texto,
                                                     f.confianza_lectura, f.requiere_revision)
                                for f in (c1.kb.fragmentos(sid) if sid else [])}
    c1.kb.cerrar()
    return dict(resumen), ids, fragmentos


def _p2(cfg: Config, trabajo: Path, corpus: CorpusCampos, ids: dict[str, str | None],
        fragmentos: dict[str, dict[str, FragmentoLeido]], ia: str, modo: str, umbral: float) -> list[Observacion]:
    from radicacion.adaptadores.embeddings_local import EmbeddingsLocal
    from radicacion.adaptadores.formulario_local import FormularioLocal
    from radicacion.adaptadores.sgdea_simulado import SGDEASimulado
    from radicacion.base_conocimiento.sqlite_local import BaseConocimientoSQLite
    from radicacion.dominio.modelos import OrigenDecision
    from radicacion.p2_analisis.pipeline import ProyectoAnalisis
    from radicacion.parametros import Parametros, ParametrosFijos
    from radicacion.reglas.motor import MotorReglas
    from radicacion.transversal.auditoria import AuditoriaJSONL

    variante = nombre_variante(ia, modo)
    datos = trabajo / f"p2_{variante.replace('+', '_')}"
    shutil.rmtree(datos, ignore_errors=True)
    shutil.copytree(cfg.dir_datos, datos)
    kb = BaseConocimientoSQLite(datos / "conocimiento.db", EmbeddingsLocal())
    fuente = corpus.fuente(modo)
    sgdea = SGDEASimulado()
    parametros = Parametros(ParametrosFijos({"umbral_confianza": umbral, "minimo_dato": umbral, "asignacion_automatica_activa": True}))
    p2 = ProyectoAnalisis(cfg.model_copy(update={"dir_datos": datos}), kb, IACampos(cfg.dir_catalogos, ia),
                          FormularioLocal(datos), sgdea, fuente, AuditoriaJSONL(datos / "auditoria.jsonl"),
                          MotorReglas(cfg.dir_catalogos), parametros=parametros)
    for pendiente in kb.solicitudes_por_analizar(len(corpus.solicitudes) + 1):
        p2.analizar(pendiente.solicitud_id, pendiente.lectura_version)
    observaciones = []
    for s in corpus.solicitudes:
        sid = ids.get(s.id)
        caso = kb.obtener_caso(sid) if sid else None
        if caso is None or caso.validacion is None:
            observaciones.append(Observacion(s, variante, "sin_caso", fragmentos=fragmentos.get(s.id, {})))
            continue
        automatica = caso.origen_decision == OrigenDecision.AUTOMATICA
        campos = {c.campo: CampoObservado(c.valor, c.fuente, c.metodo, c.confianza, c.obligatorio,
                                          tuple(c.advertencias), c.evidencia.fragmento_id if c.evidencia else None,
                                          c.evidencia.cita if c.evidencia else None)
                  for c in caso.validacion.campos}
        observaciones.append(Observacion(
            s, variante, "automatica" if automatica else "formulario", caso.validacion.confianza_ajustada,
            tuple(caso.motivos_revision), tuple(caso.validacion.observaciones), campos, fragmentos.get(s.id, {}),
            _vecinos(fuente, campos), caso.radicacion.numero_radicado if caso.radicacion else None))
    kb.cerrar()
    return observaciones


def _vecinos(fuente, campos: dict[str, CampoObservado]) -> tuple[str, ...]:
    """Documentos de la solicitud que la fuente resolvió con un vecino (otra persona o empresa)."""
    from radicacion.campos import clave_documento, clave_nit

    consultados = set(fuente.consultas_vecinas)
    salida = []
    for rol in ("afectado", "remitente"):
        c = campos.get(f"documento_{rol}")
        if c and c.valor and ({clave_documento(c.valor), clave_nit(c.valor)} & consultados):
            salida.append(rol)
    return tuple(salida)
