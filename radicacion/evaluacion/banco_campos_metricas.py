"""Métricas del banco de campos: desenlace de cada campo, camino de cada valor errado y decisión automática."""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable

from radicacion.campos import cargar_esquema, clave_documento, clave_nit, separar_tipo
from radicacion.evaluacion.banco_campos_ejecucion import CampoObservado, EjecucionCampos, Observacion
from radicacion.p2_analisis.conciliacion import comparar
from radicacion.texto import plegar

CLASIFICACION = frozenset({"tipo_tramite", "tipo_solicitud"})
DESENLACES = ("correcto", "faltante", "errado_formulario", "errado_automatico")
_NUMERICOS = {"documento", "nit", "siniestro", "telefono"}


def iguales(campo: str, valor: str, verdad: str) -> bool:
    validador = cargar_esquema().campos[campo].validador
    if validador in ("documento", "nit"):
        a, b = separar_tipo(valor)[1], separar_tipo(verdad)[1]
        return clave_documento(a) == clave_documento(b) or clave_nit(a) == clave_nit(b)
    return comparar({campo: valor}, {campo: verdad}).get(campo, False)


def desenlace(o: Observacion, campo: str) -> str | None:
    """Desenlace del campo en la observación; None si no hay verdad ni valor."""
    verdad = o.solicitud.verdad.get(campo)
    estado = o.campos.get(campo)
    valor = estado.valor if estado else None
    if verdad is None and valor is None:
        return None
    if valor is not None and verdad is not None and iguales(campo, valor, verdad):
        return "correcto"
    if valor is None:
        return "faltante"
    return "errado_automatico" if o.decision == "automatica" else "errado_formulario"


def _aparece(valor: str, textos: Iterable[str]) -> bool:
    """El valor está escrito en el texto verdadero de la solicitud (entonces no es un error de lectura)."""
    plano = plegar(valor)
    clave = clave_documento(separar_tipo(valor)[1])
    for texto in textos:
        if plano in plegar(texto):
            return True
        if clave and clave.isalnum() and any(clave_documento(t) == clave for t in re.findall(r"[\w.\-]+", texto)):
            return True
    return False


def _rol(campo: str) -> str | None:
    grupo = cargar_esquema().campos[campo].grupo
    return grupo if grupo in ("afectado", "remitente") else None


def origen(o: Observacion, campo: str, errados: set[str]) -> str:
    """Por qué el valor es errado."""
    if campo in CLASIFICACION:
        return "clasificacion_ia"
    estado = o.campos[campo]
    rol = _rol(campo)
    identidad = f"documento_{rol}" if rol else None
    if estado.fuente in ("institucional", "derivado"):
        if identidad and identidad != campo and identidad in errados:
            return "identidad_equivocada"
        return "derivado_de_errado" if estado.fuente == "derivado" else "fuente_institucional"
    if estado.fuente == "formulario":
        return "digitacion"
    if estado.fuente == "canal":
        return "canal"
    if estado.fuente == "documento":
        fragmento = o.fragmentos.get(estado.fragmento or "")
        if _aparece(estado.valor or "", o.solicitud.textos):
            return "extraccion"
        return "lectura_ocr" if fragmento and (fragmento.origen or "").startswith("ocr") else "extraccion"
    return "otro"


def defensas(o: Observacion, campo: str, causa: str, umbral: float) -> list[str]:
    """Defensas que debían atajar un errado radicado automáticamente y no lo hicieron."""
    estado = o.campos[campo]
    rol = _rol(campo)
    salida: list[str] = []
    raiz = o.campos.get(f"documento_{rol}") if causa == "identidad_equivocada" and rol else estado
    if causa in ("lectura_ocr", "identidad_equivocada", "extraccion") and raiz is not None:
        fragmento = o.fragmentos.get(raiz.fragmento or "")
        if fragmento and (fragmento.origen or "").startswith("ocr") and not fragmento.revision:
            salida.append(f"lectura_dudosa: la página no quedó marcada para revisión (confianza OCR "
                          f"{fragmento.confianza if fragmento.confianza is not None else '-'})")
        validador = cargar_esquema().campos[campo if raiz is estado else f"documento_{rol}"].validador
        if raiz.metodo in ("ia", "regla") and validador in _NUMERICOS | {"fecha"}:
            salida.append("discrepancia_reglas: reglas e IA leen el mismo texto; si el error está en todas las "
                          "menciones (o solo en la primera, que es la que se conserva) no hay lecturas distintas")
        elif raiz.metodo in ("ia", "regla"):
            salida.append("discrepancia_reglas: una sola lectura del documento, sin otra fuente que la contradiga")
    if causa in ("identidad_equivocada", "digitacion", "lectura_ocr", "extraccion") and rol and rol in o.vecinos:
        salida.append("fuente:persona_no_encontrada: el número existe en la fuente (es otra persona) y la consulta "
                      "lo da por confirmado (confianza 0,95)")
        nombre = o.campos.get(f"nombre_{rol}")
        if nombre and "nombre_no_coincide_institucional" not in nombre.advertencias:
            salida.append("nombre_no_coincide_institucional: el nombre de la solicitud y el de la fuente "
                          "comparten al menos la mitad de las palabras (apellidos en común)")
        siniestro = o.campos.get("numero_siniestro")
        if rol == "afectado" and (siniestro is None or siniestro.valor is None):
            salida.append("siniestro_no_corresponde: la solicitud no trae siniestro con qué contrastar")
        elif rol == "remitente":
            salida.append("siniestro_no_corresponde: solo contrasta al afectado, no al remitente")
    if not estado.obligatorio:
        salida.append("campo no obligatorio: su confianza no entra al mínimo de la decisión")
    salida.append(f"umbral: confianza ajustada {o.confianza:.2f} ≥ {umbral:.2f}, campo {estado.confianza:.2f}")
    return salida


def _camino(estado: CampoObservado, causa: str) -> str:
    return f"{causa} · fuente {estado.fuente or '-'} ({estado.metodo or '-'})"


def _vacio() -> Counter[str]:
    return Counter({d: 0 for d in DESENLACES})


def _resumen(conteo: Counter[str]) -> dict:
    evaluados = sum(conteo[d] for d in DESENLACES)
    return {"evaluados": evaluados, **{d: conteo[d] for d in DESENLACES}}


def evaluar(ejecucion: EjecucionCampos) -> dict:
    variantes: dict[str, list[Observacion]] = {}
    for o in ejecucion.observaciones:
        variantes.setdefault(o.variante, []).append(o)
    informe = {
        "perfil": ejecucion.corpus.perfil, "umbral": ejecucion.umbral, "ocr": ejecucion.proveedor_ocr,
        "solicitudes": len(ejecucion.corpus.solicitudes),
        "por_canal": dict(Counter(s.canal for s in ejecucion.corpus.solicitudes)),
        "segundos": {"p1": round(ejecucion.segundos_p1, 1), "p2": round(ejecucion.segundos_p2, 1)},
        "p1": ejecucion.p1,
        "variantes": {v: _variante(obs, ejecucion.umbral) for v, obs in variantes.items()},
    }
    informe["errados_automaticos"] = sum(v["datos"]["errado_automatico"] for v in informe["variantes"].values())
    return informe


def _variante(observaciones: list[Observacion], umbral: float) -> dict:
    datos, clasificacion = _vacio(), _vacio()
    por_campo: dict[str, Counter[str]] = {}
    por_canal: dict[str, Counter[str]] = {}
    por_escenario: dict[str, Counter[str]] = {}
    errados: list[dict] = []
    caminos: Counter[str] = Counter()
    atajados: Counter[str] = Counter()
    automaticas = correctas = 0
    for o in observaciones:
        desenlaces = {c: d for c in o.solicitud.verdad if (d := desenlace(o, c))}
        malos = {c for c, d in desenlaces.items() if d.startswith("errado")}
        mal_datos = malos - CLASIFICACION
        if o.decision == "automatica":
            automaticas += 1
            correctas += not mal_datos
        elif mal_datos:
            atajados.update(_atajo(o))
        for grupo in (por_canal.setdefault(o.solicitud.canal, Counter()),
                      por_escenario.setdefault(o.solicitud.escenario, Counter())):
            grupo["solicitudes"] += 1
            grupo["automaticas"] += o.decision == "automatica"
            grupo["automaticas_correctas"] += o.decision == "automatica" and not mal_datos
        for campo, d in desenlaces.items():
            (clasificacion if campo in CLASIFICACION else datos)[d] += 1
            por_campo.setdefault(campo, _vacio())[d] += 1
            if campo not in CLASIFICACION:
                por_canal[o.solicitud.canal][d] += 1
                por_escenario[o.solicitud.escenario][d] += 1
            if not d.startswith("errado"):
                continue
            causa = origen(o, campo, malos)
            estado = o.campos[campo]
            camino = _camino(estado, causa)
            if campo not in CLASIFICACION:
                caminos[f"{'automatico' if d == 'errado_automatico' else 'formulario'} · {camino}"] += 1
            errados.append({
                "solicitud": o.solicitud.id, "canal": o.solicitud.canal, "escenario": o.solicitud.escenario,
                "plantilla": o.solicitud.plantilla, "campo": campo, "desenlace": d, "valor": estado.valor,
                "verdad": o.solicitud.verdad.get(campo), "fuente": estado.fuente, "metodo": estado.metodo,
                "confianza_campo": estado.confianza, "confianza_caso": o.confianza, "origen": causa,
                "camino": camino, "advertencias": list(estado.advertencias), "cita": estado.cita,
                "defensas_no_activadas": defensas(o, campo, causa, umbral) if d == "errado_automatico" else [],
                "atajado_por": [] if d == "errado_automatico" else list(o.motivos)})
    total = len(observaciones)
    return {
        "decision": {"solicitudes": total, "automaticas": automaticas,
                     "tasa_automatica": round(automaticas / total, 4) if total else 0.0,
                     "automaticas_sin_errados": correctas,
                     "precision_automatica": round(correctas / automaticas, 4) if automaticas else None,
                     "al_formulario": sum(o.decision == "formulario" for o in observaciones),
                     "sin_caso": sum(o.decision == "sin_caso" for o in observaciones)},
        "datos": _resumen(datos), "clasificacion": _resumen(clasificacion),
        "por_campo": {c: _resumen(v) for c, v in por_campo.items()},
        "por_canal": {c: {**_resumen(v), **_decision(v)} for c, v in sorted(por_canal.items())},
        "por_escenario": {e: {**_resumen(v), **_decision(v)} for e, v in sorted(por_escenario.items())},
        "caminos": dict(caminos.most_common()),
        "defensas_que_atajaron": dict(atajados.most_common()),
        "motivos_formulario": dict(Counter(m for o in observaciones if o.decision == "formulario"
                                           for m in o.motivos).most_common()),
        "errados": errados,
    }


def _decision(v: Counter[str]) -> dict:
    return {"solicitudes": v["solicitudes"], "automaticas": v["automaticas"],
            "automaticas_sin_errados": v["automaticas_correctas"]}


def _atajo(o: Observacion) -> list[str]:
    """Hallazgos que llevaron al formulario un caso con datos errados, sin el nombre del campo."""
    campos = cargar_esquema().campos
    codigos = []
    for obs in o.observaciones:
        partes = obs.split(":")
        if partes[0] == "revision" and len(partes) >= 3:
            partes = ["revision", partes[2]]
        elif partes[-1] in campos:
            partes = partes[:-1]
        codigos.append(":".join(partes))
    return list(dict.fromkeys(codigos)) or list(o.motivos)


def texto(informe: dict, maximo_errados: int = 12) -> str:
    lineas = [f"Banco de campos · perfil {informe['perfil']} · {informe['solicitudes']} solicitudes "
              f"({', '.join(f'{c} {n}' for c, n in informe['por_canal'].items())}) · OCR {informe['ocr']} · "
              f"umbral {informe['umbral']:.2f} · P1 {informe['segundos']['p1']} s · P2 {informe['segundos']['p2']} s"]
    lineas.append("")
    lineas.append(f"{'variante (IA+fuente)':38} {'auto':>5} {'prec.auto':>9} {'campos':>6} {'ok':>5} {'falta':>5} "
                  f"{'err→form':>8} {'ERR→AUTO':>8}  clasif. err→auto")
    for nombre, v in informe["variantes"].items():
        d, c = v["decision"], v["datos"]
        precision = "-" if d["precision_automatica"] is None else f"{d['precision_automatica']:.0%}"
        lineas.append(f"{nombre:38} {d['automaticas']:>2}/{d['solicitudes']:<2} {precision:>9} {c['evaluados']:>6} "
                      f"{c['correcto']:>5} {c['faltante']:>5} {c['errado_formulario']:>8} {c['errado_automatico']:>8}"
                      f"  {v['clasificacion']['errado_automatico']}")
    for nombre, v in informe["variantes"].items():
        lineas.append("")
        lineas.append(f"[{nombre}] por canal: canal · auto/solicitudes · ok · falta · err→form · ERR→AUTO")
        for canal, c in v["por_canal"].items():
            lineas.append(f"  {canal:18} {c['automaticas']:>2}/{c['solicitudes']:<3} {c['correcto']:>5} "
                          f"{c['faltante']:>5} {c['errado_formulario']:>5} {c['errado_automatico']:>5}")
        if v["caminos"]:
            lineas.append("  caminos de los errados (sin clasificación):")
            lineas += [f"    {n:>3} · {camino}" for camino, n in v["caminos"].items()]
        criticos = [e for e in v["errados"] if e["desenlace"] == "errado_automatico" and e["campo"] not in CLASIFICACION]
        for e in criticos[:maximo_errados]:
            lineas.append(f"  ERR→AUTO {e['solicitud']} · {e['campo']} · {e['camino']}")
            lineas += [f"      - {x}" for x in e["defensas_no_activadas"]]
        if len(criticos) > maximo_errados:
            lineas.append(f"  ... y {len(criticos) - maximo_errados} más en el informe JSON")
    lineas.append("")
    lineas.append(f"Valores errados radicados automáticamente (todas las variantes, sin clasificación): "
                  f"{informe['errados_automaticos']}")
    return "\n".join(lineas)
