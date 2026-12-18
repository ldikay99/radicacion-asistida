"""Desenlace y causa de cada campo de la evaluación con casos reales, y resumen sin datos personales."""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable

from radicacion.campos import cargar_esquema, clave_documento, clave_nit, separar_tipo, validar
from radicacion.campos.contacto import normalizar_direccion
from radicacion.campos.personas import IGUAL, a_una_edicion, contrastar_nombres, es_razon_social
from radicacion.campos.validadores import codigo_sgdea
from radicacion.dominio.modelos import TipoGestion
from radicacion.evaluacion.reales import ResultadoCaso
from radicacion.p2_analisis.conciliacion import comparar
from radicacion.texto import buscar_fechas, colapsar_espacios, plegar, solo_digitos

DESENLACES = ("correcto", "faltante", "errado", "errado_automatico", "sobrante")
CLASIFICACION = frozenset({"tipo_tramite", "tipo_solicitud"})
_NUMEROS = frozenset({"documento", "nit", "siniestro", "radicado", "telefono"})
_DEL_TEXTO = frozenset({"documento", "nit", "siniestro", "radicado", "fecha", "nombre_persona", "nombre_o_razon_social"})
_CON_REGLAS = {"documento_afectado": "documento_identidad", "documento_remitente": "documento_identidad",
               "numero_siniestro": "numero_siniestro", "fecha_dictamen": "fecha_dictamen",
               "radicado_referenciado": "radicado_referenciado", "constancia_ejecutoria": "firmeza_ejecutoria"}
_CONTRARIO = {"afectado": "remitente", "remitente": "afectado"}
_PARTICULAS = frozenset({"de", "del", "la", "las", "los", "y", "da", "van", "von", "san"})
_CODIFICADOS = frozenset({"tipo_documento", "genero", "tipo_remitente", "tipo_evento", "pais", "departamento",
                          "municipio"})
_INTERNOS = re.compile(r"@positiva\.gov\.co$", re.IGNORECASE)
# USD por millón de tokens, gemini-2.5-flash en Vertex AI (tarifa de lista); el razonamiento se cobra como salida.
TARIFA_MILLON = {"entrada": 0.30, "cacheados": 0.03, "salida": 2.50}
_CONSUMO = ("pedidos", "llamadas", "entrada", "cacheados", "salida", "razonamiento", "herramientas", "vacias",
            "segundos_ia", "segundos_p2")


def campos_evaluados() -> list[str]:
    """Campos que se radican en SGDEA en medicina laboral."""
    esquema = cargar_esquema()
    return [c for c, d in esquema.campos.items() if d.sgdea and d.aplica_a(TipoGestion.MEDICINA_LABORAL)]


def iguales(campo: str, valor: str | None, verdad: str | None) -> bool:
    """Misma comparación de la conciliación: documentos por su clave."""
    if valor is None or verdad is None:
        return False
    validador = cargar_esquema().campos[campo].validador
    if validador in _CODIFICADOS:
        a = codigo_sgdea(validador, valor, TipoGestion.MEDICINA_LABORAL)
        b = codigo_sgdea(validador, verdad, TipoGestion.MEDICINA_LABORAL)
        if a is not None or b is not None:
            return a == b
    if validador == "direccion":
        return colapsar_espacios(plegar(normalizar_direccion(valor))) == colapsar_espacios(
            plegar(normalizar_direccion(verdad)))
    if validador in ("documento", "nit"):
        a, b = separar_tipo(valor)[1], separar_tipo(verdad)[1]
        return clave_documento(a) == clave_documento(b) or clave_nit(a) == clave_nit(b)
    if validador == "nombre_o_razon_social" and (es_razon_social(valor) or es_razon_social(verdad)) \
            and contrastar_nombres(valor, verdad, razon_social=True) == IGUAL:
        return True
    return comparar({campo: valor}, {campo: verdad}).get(campo, False)


def desenlace(r: ResultadoCaso, campo: str) -> str | None:
    verdad = r.verdad.get(campo)
    valor = (r.campos.get(campo) or {}).get("valor")
    if verdad is None:
        return "sobrante" if valor is not None else None
    if valor is not None and iguales(campo, valor, verdad):
        return "correcto"
    if valor is None:
        return "faltante"
    return "errado_automatico" if r.decision == "automatica" else "errado"


def _texto_numerico(texto: str) -> str:
    return re.sub(r"(?<=\d)[.\s,'](?=\d)", "", texto)


def _numero_en(texto: str, digitos: str) -> bool:
    return bool(digitos) and re.search(rf"(?<!\d){re.escape(digitos)}(?!\d)", _texto_numerico(texto)) is not None


def _numero_cercano(texto: str, digitos: str) -> bool:
    return any(a_una_edicion(digitos, n) for n in re.findall(r"\d{4,}", _texto_numerico(texto)))


def _palabras(texto: str) -> list[str]:
    return re.findall(r"[a-z0-9ñ]+", plegar(texto))


def _nombre_en(texto: str, nombre: str, cercano: bool = False) -> bool:
    buscadas = [p for p in _palabras(nombre) if p not in _PARTICULAS]
    if not buscadas:
        return False
    presentes = set(_palabras(texto))
    faltan = [p for p in buscadas if p not in presentes]
    if not faltan:
        return True
    return cercano and len(faltan) == 1 and len(buscadas) >= 2 and any(
        a_una_edicion(faltan[0], p) for p in presentes if abs(len(p) - len(faltan[0])) <= 1)


def presente(validador: str, verdad: str, textos: Iterable[str], cercano: bool = False) -> bool:
    """El valor verdadero (o, con `cercano`, uno a un carácter) está escrito en alguno de los textos."""
    textos = list(textos)
    if validador in _NUMEROS:
        digitos = clave_nit(verdad) if validador == "nit" else solo_digitos(separar_tipo(verdad)[1])
        return any((_numero_cercano if cercano else _numero_en)(t, digitos) for t in textos)
    if validador == "fecha":
        return not cercano and any(f.isoformat() == verdad for t in textos for f, _, _ in buscar_fechas(t))
    if validador in ("nombre_persona", "nombre_o_razon_social"):
        return any(_nombre_en(t, verdad, cercano) for t in textos)
    plano = plegar(verdad)
    return not cercano and any(plano in plegar(t) for t in textos)


def _rol(campo: str) -> str | None:
    grupo = cargar_esquema().campos[campo].grupo
    return grupo if grupo in _CONTRARIO else None


def _normalizado(campo: str, valor: str) -> str:
    d = cargar_esquema().campos.get(campo)
    if d is None:
        return valor
    resultado = validar(d.validador, valor)
    return resultado.normalizado if resultado.utilizable and resultado.normalizado else valor


def _propuestos(r: ResultadoCaso, campo: str) -> list[str]:
    return [_normalizado(campo, d["valor"]) for d in r.datos_ia if d["campo"] == campo and d.get("valor")]


def causas(r: ResultadoCaso, campo: str) -> list[str]:
    """Causas de un faltante o un errado, la principal primero."""
    if campo in CLASIFICACION:
        return ["clasificacion"]
    esquema = cargar_esquema()
    d = esquema.campos[campo]
    verdad = r.verdad[campo]
    estado = r.campos.get(campo) or {}
    valor = estado.get("valor")
    rol = _rol(campo)
    if campo == "correo_remitente" and valor is not None and estado.get("fuente") == "canal":
        return ["canal_no_es_remitente" if _INTERNOS.search(valor) else "fuente_difiere"]
    if d.validador in _DEL_TEXTO or campo in _CON_REGLAS:
        return _causas_texto(r, campo, d.validador, verdad, valor, estado, rol)
    return _causas_derivadas(r, campo, valor, estado, rol)


def _causas_texto(r: ResultadoCaso, campo: str, validador: str, verdad: str, valor: str | None, estado: dict,
                  rol: str | None) -> list[str]:
    propuestos = _propuestos(r, campo)
    if any(iguales(campo, p, verdad) for p in propuestos):
        if any(o.startswith("ia:") and o.endswith(f":{campo}") for o in r.observaciones):
            return ["validacion_rechazo"]
        return ["eleccion"]
    salida: list[str] = []
    contrario = f"{campo.rsplit('_', 1)[0]}_{_CONTRARIO[rol]}" if rol else None
    if contrario and contrario in r.campos:
        if any(iguales(contrario, p, verdad) for p in _propuestos(r, contrario)) or (
                valor is not None and contrario in r.verdad and iguales(campo, valor, r.verdad[contrario])):
            salida.append("ia_rol_equivocado")
    textos = [f["texto"] for f in r.fragmentos]
    leidos = [f["texto"] for f in r.fragmentos if (f.get("origen") or "") not in ("", "nativo")]
    if validador == "si_no":
        en_texto = True
    elif presente(validador, verdad, textos):
        en_texto = True
    else:
        en_texto = False
        salida.append("ocr_mal_leido" if presente(validador, verdad, leidos, cercano=True) else "no_en_texto")
    if en_texto:
        if propuestos and (valor is None or estado.get("metodo") == "ia") and "ia_rol_equivocado" not in salida:
            salida.append("ia_valor_errado")
        elif not propuestos and "ia_rol_equivocado" not in salida:
            salida.append("ia_no_propuso")
        regla = _CON_REGLAS.get(campo)
        if regla and not any(x["campo"] == regla and (validador == "si_no" or iguales(campo, x["valor"], verdad))
                             for x in r.datos_p1):
            salida.append("regla_no_encontro")
    if estado.get("fuente") in ("institucional", "derivado") and valor is not None:
        salida.append("fuente_difiere" if estado.get("fuente") == "institucional" else "depende_de_documento")
    return salida or ["sin_diagnostico"]


def _causas_derivadas(r: ResultadoCaso, campo: str, valor: str | None, estado: dict, rol: str | None) -> list[str]:
    fuente = estado.get("fuente")
    if rol:
        documento = f"documento_{rol}"
        if documento in r.verdad and desenlace(r, documento) != "correcto" and campo != documento:
            return ["depende_de_documento"]
    if valor is not None:
        if fuente == "institucional":
            return ["fuente_difiere"]
        if fuente == "derivado":
            return ["depende_de_documento"]
        return ["ia_valor_errado"] if estado.get("metodo") == "ia" else ["sin_diagnostico"]
    if rol:
        if any(o.startswith("fuente:identidad_no_confirmada") and o.endswith(rol) for o in r.observaciones):
            return ["fuente_no_confirmo"]
        no_encontrado = {"afectado": ("fuente:persona_no_encontrada",),
                         "remitente": ("fuente:remitente_no_encontrado", "fuente:empresa_no_encontrada")}[rol]
        if any(o.startswith(no_encontrado) for o in r.observaciones):
            return ["fuente_no_encontro"]
        return ["fuente_sin_dato"]
    if campo == "tipo_evento":
        if "numero_siniestro" in r.verdad and desenlace(r, "numero_siniestro") != "correcto":
            return ["depende_de_documento"]
        return ["ia_no_propuso"]
    return ["sin_diagnostico"]


def _vacio() -> Counter[str]:
    return Counter({d: 0 for d in DESENLACES})


def evaluar(resultados: list[ResultadoCaso], conjunto: str = "", fuente=None) -> dict:
    """Informe completo (con valores: queda fuera del repositorio) y agregados sin datos personales."""
    from radicacion.evaluacion.reales_techo import alcanzable, ubicacion

    campos = campos_evaluados()
    techo: dict[str, Counter[str]] = {c: Counter() for c in campos}
    por_campo: dict[str, Counter[str]] = {c: _vacio() for c in campos}
    causas_campo: dict[str, Counter[str]] = {c: Counter() for c in campos}
    principales: Counter[str] = Counter()
    todas: Counter[str] = Counter()
    detalle = []
    decisiones: Counter[str] = Counter()
    automaticas_limpias = 0
    for r in resultados:
        decisiones[r.decision] += 1
        filas = []
        errados = 0
        for campo in campos:
            d = desenlace(r, campo)
            if d is None:
                continue
            por_campo[campo][d] += 1
            lugar = ubicacion(r, campo, fuente) if r.verdad.get(campo) is not None else None
            if lugar:
                techo[campo][lugar] += 1
                if alcanzable(campo, lugar):
                    techo[campo]["alcanzable"] += 1
                    techo[campo][f"alcanzable_{d}"] += 1
            fila = {"campo": campo, "desenlace": d, "verdad": r.verdad.get(campo), "ubicacion": lugar,
                    **{k: (r.campos.get(campo) or {}).get(k) for k in ("valor", "fuente", "metodo", "confianza",
                                                                        "advertencias", "cita")}}
            if d in ("faltante", "errado", "errado_automatico"):
                lista = causas(r, campo)
                fila["causas"] = lista
                principales[lista[0]] += 1
                todas.update(lista)
                causas_campo[campo][lista[0]] += 1
                errados += d.startswith("errado") and campo not in CLASIFICACION
            filas.append(fila)
        automaticas_limpias += r.decision == "automatica" and not errados
        detalle.append({"caso": r.caso, "categoria": r.categoria, "decision": r.decision, "confianza": r.confianza,
                        "motivos": r.motivos, "observaciones": r.observaciones, "tipo_gestion": r.tipo_gestion,
                        "remitente_canal": r.remitente_canal, "error": r.error, "segundos": r.segundos,
                        "consumo": {**r.consumo, "costo_usd": costo(r.consumo)} if r.consumo else {},
                        "campos": filas, "datos_ia": r.datos_ia, "datos_p1": r.datos_p1})
    totales = _vacio()
    for c, v in por_campo.items():
        if c not in CLASIFICACION:
            totales.update(v)
    automaticas = decisiones["automatica"]
    return {
        "conjunto": conjunto, "casos": len(resultados), "decisiones": dict(decisiones),
        "nombres_con_documento": nombres_con_documento(resultados),
        **perdidas_por_formato(resultados),
        "automaticas_sin_errados": automaticas_limpias,
        "precision_automatica": round(automaticas_limpias / automaticas, 4) if automaticas else None,
        "totales": dict(totales),
        "por_campo": {c: {**dict(v), "con_verdad": v["correcto"] + v["faltante"] + v["errado"] + v["errado_automatico"],
                          "causas": dict(causas_campo[c].most_common())} for c, v in por_campo.items()},
        "techo": {c: dict(v) for c, v in techo.items()},
        "causas_principales": dict(principales.most_common()),
        "causas_todas": dict(todas.most_common()),
        "motivos_formulario": dict(Counter(m for r in resultados if r.decision == "formulario"
                                           for m in r.motivos).most_common()),
        "por_categoria": _por_categoria(resultados, campos),
        "consumo": consumo(resultados),
        "detalle": detalle,
    }


def costo(c: dict) -> float:
    entrada, cacheados = c.get("entrada", 0), c.get("cacheados", 0)
    return round(((entrada - cacheados) * TARIFA_MILLON["entrada"] + cacheados * TARIFA_MILLON["cacheados"]
                  + (c.get("salida", 0) + c.get("razonamiento", 0)) * TARIFA_MILLON["salida"]) / 1e6, 6)


def consumo(resultados: list[ResultadoCaso]) -> dict:
    casos = [{**r.consumo, "costo_usd": costo(r.consumo)} for r in resultados if r.consumo]
    if not casos:
        return {}
    salida: dict[str, dict] = {}
    for clave in (*_CONSUMO, "costo_usd"):
        valores = sorted(float(c.get(clave, 0)) for c in casos)
        salida[clave] = {"media": round(sum(valores) / len(valores), 4), "p50": valores[len(valores) // 2],
                         "p90": valores[min(len(valores) - 1, int(0.9 * len(valores)))],
                         "total": round(sum(valores), 4)}
    return {"casos": len(casos), **salida}


def perdidas_por_formato(resultados: list[ResultadoCaso]) -> dict[str, int]:
    """Dos conteos que deben ser 0 (solo conteos)."""
    from radicacion.evaluacion.reales import UMBRAL_PRODUCCION

    perdidos = sin_corroboracion = 0
    for r in resultados:
        for campo in campos_evaluados():
            if campo in CLASIFICACION or r.verdad.get(campo) is None:
                continue
            d = desenlace(r, campo)
            elegido = r.campos.get(campo) or {}
            if d == "correcto":
                por_diseno = f"lectura_sin_confirmar:{campo}" in r.observaciones or (
                    campo.startswith("documento_") and any(o.startswith(("fuente:persona_no_encontrada",
                                                                          "fuente:identidad_no_confirmada"))
                                                           for o in r.observaciones))
                sin_corroboracion += (elegido.get("metodo") == "ia" and not elegido.get("advertencias")
                                      and not por_diseno and (elegido.get("confianza") or 0) < UMBRAL_PRODUCCION)
                continue
            propuesto = any(x["campo"] == campo and iguales(campo, x["valor"], r.verdad[campo]) for x in r.datos_ia)
            rechazado = any(o in r.observaciones for o in (f"ia:valor_no_esta_en_cita:{campo}",
                                                             f"ia:cita_inexistente:{campo}"))
            perdidos += propuesto and rechazado
    return {"correcto_perdido_por_formato": perdidos, "ia_correcto_sin_corroboracion": sin_corroboracion}


def nombres_con_documento(resultados: list[ResultadoCaso]) -> int:
    from radicacion.campos.personas import es_razon_social, siglas_de_documento

    total = 0
    for r in resultados:
        for campo in ("nombre_afectado", "nombre_remitente"):
            valor = str((r.campos.get(campo) or {}).get("valor") or "")
            if not valor or (campo == "nombre_remitente" and es_razon_social(valor)):
                continue
            total += any(c.isdigit() for c in valor) or bool(siglas_de_documento(valor))
    return total


def _por_categoria(resultados: list[ResultadoCaso], campos: list[str]) -> dict:
    salida: dict[str, Counter[str]] = {}
    for r in resultados:
        grupo = salida.setdefault(r.categoria or "sin_categoria", _vacio())
        grupo["casos"] += 1
        grupo["automaticas"] += r.decision == "automatica"
        for campo in campos:
            d = desenlace(r, campo)
            if d and campo not in CLASIFICACION:
                grupo[d] += 1
    return {k: dict(v) for k, v in sorted(salida.items())}


def _linea_techo(campo: str, t: dict) -> str:
    verdad = sum(t.get(u, 0) for u in ("cuerpo", "anexo", "anexo_ocr", "fuente", "ninguna", "clasificacion"))
    alc = t.get("alcanzable", 0)
    ok = t.get("alcanzable_correcto", 0)
    err = t.get("alcanzable_errado", 0) + t.get("alcanzable_errado_automatico", 0)
    return (f"{campo:28} {verdad:>6} {t.get('cuerpo', 0) + t.get('clasificacion', 0):>6} {t.get('anexo', 0):>5} "
            f"{t.get('anexo_ocr', 0):>4} {t.get('fuente', 0):>6} {t.get('ninguna', 0):>4} {alc:>6} {ok:>4} "
            f"{_pct(ok, alc):>7} {t.get('alcanzable_faltante', 0):>5} {err:>4} {t.get('alcanzable_errado_automatico', 0):>5}")


def _pct(a: int, b: int) -> str:
    return f"{100 * a / b:5.1f}%" if b else "    -"


def texto(informe: dict) -> str:
    """Resumen legible, solo conteos (sin valores ni identificadores de casos)."""
    t = informe["totales"]
    con_verdad = t["correcto"] + t["faltante"] + t["errado"] + t["errado_automatico"]
    lineas = [f"Evaluación con casos reales{(' · ' + informe['conjunto']) if informe['conjunto'] else ''} · "
              f"{informe['casos']} casos · decisiones {informe['decisiones']}",
              f"Campos con verdad (sin clasificación): {con_verdad} · correctos {t['correcto']} "
              f"({_pct(t['correcto'], con_verdad).strip()}) · faltantes {t['faltante']} · errados {t['errado']} · "
              f"ERRADOS→AUTO {t['errado_automatico']} · sobrantes {t['sobrante']}",
              f"Automáticas sin errados: {informe['automaticas_sin_errados']}/{informe['decisiones'].get('automatica', 0)}",
              f"Nombres de persona con dígitos o tipo de documento: {informe.get('nombres_con_documento', 0)}",
              f"Valor correcto perdido por formato u orden: {informe.get('correcto_perdido_por_formato', 0)} · "
              f"correcto de la IA bajo el umbral solo por falta de corroboración: "
              f"{informe.get('ia_correcto_sin_corroboracion', 0)}",
              "", f"{'campo':28} {'verdad':>6} {'ok':>4} {'acierto':>7} {'falta':>5} {'err':>4} {'ERR→A':>5} "
                  f"{'sobra':>5}  causa principal de faltantes y errados"]
    for campo, v in informe["por_campo"].items():
        causas_txt = ", ".join(f"{c} {n}" for c, n in v["causas"].items())
        lineas.append(f"{campo:28} {v['con_verdad']:>6} {v['correcto']:>4} {_pct(v['correcto'], v['con_verdad']):>7} "
                      f"{v['faltante']:>5} {v['errado']:>4} {v['errado_automatico']:>5} {v['sobrante']:>5}  {causas_txt}")
    lineas += ["", "Contra lo alcanzable (correo y anexos legibles; contacto, ubicación y género: la fuente):",
               f"{'campo':28} {'verdad':>6} {'cuerpo':>6} {'anexo':>5} {'ocr':>4} {'fuente':>6} {'nada':>4} "
               f"{'alcanz':>6} {'ok':>4} {'acierto':>7} {'falta':>5} {'err':>4} {'ERR→A':>5}"]
    total_t = Counter()
    for campo, t in informe.get("techo", {}).items():
        if not t:
            continue
        if campo not in CLASIFICACION:
            total_t.update(t)
        lineas.append(_linea_techo(campo, t))
    if total_t:
        lineas.append(_linea_techo("TOTAL (sin clasificación)", total_t))
    lineas += ["", "Causas principales: " + ", ".join(f"{c} {n}" for c, n in informe["causas_principales"].items()),
               "Todas las causas: " + ", ".join(f"{c} {n}" for c, n in informe["causas_todas"].items()),
               "Motivos de formulario: " + ", ".join(f"{m} {n}" for m, n in informe["motivos_formulario"].items()),
               "", "Por categoría de remitente: casos · automáticas · ok · falta · err · ERR→A"]
    for categoria, v in informe["por_categoria"].items():
        lineas.append(f"  {categoria:22} {v.get('casos', 0):>3} {v.get('automaticas', 0):>3} {v.get('correcto', 0):>5} "
                      f"{v.get('faltante', 0):>5} {v.get('errado', 0):>4} {v.get('errado_automatico', 0):>4}")
    c = informe.get("consumo") or {}
    if c:
        lineas += ["", f"Consumo de la IA por caso ({c['casos']} casos): media · p50 · p90 · total"]
        lineas += [f"  {k:14} {v['media']:>10.4f} {v['p50']:>10.4f} {v['p90']:>10.4f} {v['total']:>12.4f}"
                   for k, v in c.items() if isinstance(v, dict)]
    return "\n".join(lineas)
