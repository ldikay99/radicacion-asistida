"""Informe de la evaluación en JSON y resumen legible."""
from __future__ import annotations

import tempfile
from collections.abc import Callable
from pathlib import Path

from radicacion.config import Config
from radicacion.evaluacion import corpus as corpus_sintetico
from radicacion.evaluacion import escaneos
from radicacion.evaluacion.ejecucion import base_conocimiento, ejecutar_corpus, pares_conciliados
from radicacion.evaluacion.etiquetas import cargar_etiquetas
from radicacion.evaluacion.metricas import evaluar, lectura_ocr

SINTETICOS: dict[str, Callable[[Path], Path]] = {"sintetico": corpus_sintetico.generar,
                                                 "sintetico_escaneos": escaneos.generar}


def evaluar_corpus(corpus: Path | None, *, umbral: float, tolerancia: float = 0.0, proveedor_ia: str = "simulado",
                   proveedor_ocr: str = "simulado", base: Config | None = None, sintetico: str = "sintetico") -> dict:
    """Evalúa un corpus etiquetado; sin corpus, genera y evalúa el sintético indicado (`SINTETICOS`)."""
    with tempfile.TemporaryDirectory(prefix="evaluacion_", ignore_cleanup_errors=True) as temporal:
        trabajo = Path(temporal)
        origen = corpus or SINTETICOS[sintetico](trabajo / "corpus")
        ejecucion = ejecutar_corpus(origen, trabajo / "trabajo", umbral=umbral, proveedor_ia=proveedor_ia,
                                    proveedor_ocr=proveedor_ocr, base=base)
        etiquetas = cargar_etiquetas(origen)
    informe = evaluar(ejecucion.pares, umbral=umbral, tolerancia=tolerancia)
    return {"origen": "corpus", "corpus": str(corpus) if corpus else sintetico, "ia": proveedor_ia,
            "ocr": proveedor_ocr, "tolerancia": tolerancia, **informe,
            "lectura_ocr": lectura_ocr(ejecucion.paginas_ocr, etiquetas),
            "corridas": {"p1": ejecucion.p1, "p2": ejecucion.p2, "llamadas_ia": ejecucion.llamadas_ia}}


def evaluar_conciliacion(cfg: Config, *, umbral: float, tolerancia: float = 0.0, limite: int = 1000) -> dict:
    """Evalúa lo sugerido frente a la radicación final de los casos conciliados del ambiente configurado."""
    pares = pares_conciliados(base_conocimiento(cfg), limite)
    return {"origen": "conciliacion", "ambiente": cfg.ambiente, "tolerancia": tolerancia,
            **evaluar(pares, umbral=umbral, tolerancia=tolerancia)}


def texto(informe: dict) -> str:
    d, c = informe["decision"], informe["clasificacion"]
    lineas = [
        f"Evaluación ({informe.get('origen', 'pares')}): {informe['solicitudes']} solicitudes, "
        f"umbral {informe['umbral']:.2f}",
        "",
        f"Clasificación: exactitud {_pct(c['exactitud'])} del tipo y {_pct(c['exactitud_subtipo'])} del subtipo "
        f"({c['evaluadas']} etiquetadas)",
    ]
    lineas += [f"  confusión {k}: {v}" for k, v in c["confusiones"].items()]
    lineas += ["", "Campos                        esperados  sugeridos  precisión  cobertura"]
    lineas += [f"  {campo:<28}{m['esperados']:>9}{m['sugeridos']:>11}{_pct(m['precision']):>11}"
               f"{_pct(m['cobertura']):>11}" for campo, m in informe["campos"].items()]
    lineas += [
        "",
        f"Radicación automática: {d['automaticas']} ({_pct(d['tasa_automatica'])})",
        f"Radicación automática equivocada: {d['automaticas_equivocadas']} "
        f"({_pct(d['tasa_automatica_equivocada'])} de las automáticas, "
        f"{_pct(d['tasa_automatica_equivocada_sobre_total'])} del total)",
        f"Enviadas al formulario: {d['al_formulario']}; sin caso: {d['sin_caso']}; destino acertado: "
        f"{_pct(d['destino_acertado'])}; automatizables enviadas al formulario: "
        f"{d['automatizables_enviadas_al_formulario']}",
        "",
        "Motivos de envío al formulario:",
    ]
    lineas += [f"  {motivo}: {n}" for motivo, n in informe["motivos_formulario"].items()] or ["  (ninguno)"]
    lineas += ["", "Curva de umbral   automáticas   % automático   equivocadas   % equivocadas"]
    lineas += [f"  {p['umbral']:.2f}{p['automaticas']:>18}{_pct(p['tasa_automatica']):>15}"
               f"{p['automaticas_equivocadas']:>14}{_pct(p['tasa_automatica_equivocada']):>16}"
               for p in informe["curva_umbral"]]
    r = informe["umbral_recomendado"]
    lineas += ["", f"Umbral recomendado ({r['criterio']}): "
               + (f"{r['umbral']:.2f} → {_pct(r['tasa_automatica'])} automático, "
                  f"{_pct(r['tasa_automatica_equivocada'])} equivocado" if r["umbral"] is not None else r["motivo"])]
    lineas += _texto_ocr(informe.get("lectura_ocr"))
    equivocadas = [k for k in informe["casos"] if k["automatica_equivocada"]]
    if equivocadas:
        lineas += ["", "Radicaciones automáticas equivocadas:"]
        lineas += [f"  {k['id']}: {', '.join(k['errores']) or 'debia_ir_al_formulario'}" for k in equivocadas]
    return "\n".join(lineas) + "\n"


def _texto_ocr(lectura: dict | None) -> list[str]:
    if not lectura or not lectura["por_dificultad"]["todas"]["paginas"]:
        return []
    lineas = ["", f"Lectura OCR (visión < {lectura['umbral_vision']:.2f}, dudosa < {lectura['umbral_dudosa']:.2f})",
              "  dificultad                   páginas  primera  final  mínima  <visión  <dudosa  s/página"]
    for nombre, g in lectura["por_dificultad"].items():
        lineas.append(f"  {nombre:<28}{g['paginas']:>8}{_num(g['confianza_primera_media']):>9}"
                      f"{_num(g['confianza_final_media']):>7}{_num(g['confianza_final_minima']):>8}"
                      f"{g['bajo_vision']:>9}{g['bajo_dudosa']:>9}{_num(g['segundos_por_pagina'], 1):>10}")
    return lineas


def _num(valor: float | None, decimales: int = 2) -> str:
    return "—" if valor is None else f"{valor:.{decimales}f}"


def _pct(valor: float | None) -> str:
    return "—" if valor is None else f"{100 * valor:.1f} %"
