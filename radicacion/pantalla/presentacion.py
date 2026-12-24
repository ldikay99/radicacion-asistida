from __future__ import annotations

import copy
import re
import unicodedata
from collections import Counter
from functools import lru_cache

from radicacion.pantalla import ubicacion, vista
from radicacion.dominio.modelos import TipoGestion
from radicacion.p2_analisis.confianza import SUBTIPO_SIN_USO
from radicacion.p2_analisis.radicador import radicable

ESTADOS = {
    "leido": ("En la solicitud", "leido"),
    "formulario": ("En el formulario web", "leido"),
    "canal": ("Del correo", "leido"),
    "clasificado": ("Propuesto por la IA", "leido"),
    "confirmado": ("Escrito y coincide", "ok"),
    "institucional": ("Radicados anteriores", "registro"),
    "registro_publico": ("Registro público", "registro"),
    "registro": ("Confirmado", "ok"),
    "deducido": ("Deducido", "deducido"),
    "revisar": ("Por confirmar", "aviso"),
    "prellenado": ("Prellenado por PQRD", "aviso"),
    "falta": ("Falta", "falta"),
}
ORDEN = ("falta", "revisar", "prellenado", "leido", "formulario", "canal", "clasificado", "confirmado", "registro", "institucional",
         "registro_publico", "deducido")
CATEGORIAS = (("ok", "Confirmados en un registro", ("confirmado", "registro")),
              ("leido", "Escritos en la solicitud", ("leido", "formulario", "canal", "clasificado")),
              ("registro", "De radicados anteriores", ("institucional", "registro_publico")),
              ("deducido", "Deducidos", ("deducido",)),
              ("aviso", "Por confirmar", ("revisar", "prellenado")),
              ("falta", "Faltan", ("falta",)))
_ORIGEN_A_FUENTE = {"Formulario": "formulario", "Canal de recepción": "canal", "Fuente institucional": "institucional",
                    "Documento": "documento", "Clasificación": "clasificacion", "Deducido de otros datos": "derivado",
                    "Registro público": "registro_publico", "Prellenado por PQRD": "prellenado"}
_LECTURAS_DISTINTAS = "Lecturas distintas: confírmelo"
_NOTA_PRELLENADO = "Lo llenó PQRD al pedir la reclasificación: confírmelo con los documentos"
_TEXTO_OBS = {
    "discrepancia_entre_documentos": "El correo y un anexo no coinciden",
    "ia_sin_mayoria": _LECTURAS_DISTINTAS,
}
TIPO_DEL_BUZON = TipoGestion.MEDICINA_LABORAL.value
_MOTIVOS_SEGURIDAD = {"hallazgo_seguridad", "cita_fragmento_sospechoso", "documentos_solo_por_enlace"}
_MOTIVOS_DE_DATOS = {"datos_pendientes", "obligatorio_sin_evidencia", "hallazgos_por_revisar"}
_PRIORIDAD = {"hallazgo_seguridad": 0, "cita_fragmento_sospechoso": 0, "documento_protegido": 1, "documento_danado": 1,
              "documento_ilegible": 1, "documento_faltante": 1, "documentos_solo_por_enlace": 1,
              "ia_no_disponible": 1, "sin_sugerencia": 1, "tipo_no_determinado": 1,
              "posible_acuse_automatico": 1,
              "registro_publico_cancelada_por_muerte": 2, "discrepancia_documento": 2, "discrepancia_nit": 2,
              "identidad_en_conflicto": 2,
              "identidad_no_confirmada": 3, "registro_publico_nombre_no_coincide": 3,
              "registro_publico_no_registrado": 3, "afectado_sin_documento": 3, "lectura_ocr_sin_confirmar": 4,
              "cita_rechazada": 4}
_SIN_ASUNTO = "Sin asunto"


def _plural(n: int, singular: str, plural: str | None = None) -> str:
    return f"{n} {singular if n == 1 else (plural or singular + 's')}"


NO_CORRESPONDE = "No corresponde a Medicina Laboral"
SIN_TIPO_DE_SOLICITUD = "Sin tipo de solicitud de Medicina Laboral: revise si corresponde al área"


def clasificacion_legible(t: dict | None) -> dict:
    t = t or {}
    codigo = t.get("codigo")
    vacio = {"tramite": None, "tipo_solicitud": None, "no_corresponde": None}
    if not codigo or codigo == TipoGestion.NO_DETERMINADO.value:
        return vacio
    if codigo == TIPO_DEL_BUZON:
        if t.get("subtipo_codigo") == SUBTIPO_SIN_USO:
            return {**vacio, "tramite": "Medicina Laboral", "no_corresponde": SIN_TIPO_DE_SOLICITUD}
        return {**vacio, "tramite": "Medicina Laboral", "tipo_solicitud": t.get("subtipo")}
    que = t.get("subtipo") if codigo == TipoGestion.NO_CORRESPONDE.value else t.get("nombre")
    que = que if not que or que.isupper() else que[0].lower() + que[1:]
    return {**vacio, "tramite": "No corresponde",
            "no_corresponde": f"{NO_CORRESPONDE} — {que}" if que else NO_CORRESPONDE}


def propuesta_ia(t: dict | None) -> str:
    c = clasificacion_legible(t)
    if c["no_corresponde"] and c["tramite"] != "Medicina Laboral":
        return c["no_corresponde"]
    return " · ".join(x for x in (c["tramite"], c["tipo_solicitud"]) if x)


@lru_cache(maxsize=1)
def _categorias_no_corresponde() -> tuple[tuple[str, str], ...]:
    d = _catalogo().no_corresponde
    return tuple((k, s.nombre) for k, s in d.subtipos.items()) if d else ()


def opciones_cierre(t: dict | None) -> dict:
    t = t or {}
    categorias = _categorias_no_corresponde()
    sugerida = t.get("subtipo_codigo") if t.get("codigo") == TipoGestion.NO_CORRESPONDE.value else None
    return {"opciones": [list(c) for c in categorias],
            "sugerida": sugerida if any(k == sugerida for k, _ in categorias) else None}


@lru_cache(maxsize=1)
def _tipos_solicitud() -> tuple[tuple[str, str], ...]:
    d = _catalogo().tipos.get(TipoGestion.MEDICINA_LABORAL)
    return tuple((k, s.nombre) for k, s in d.subtipos.items() if s.codigo_sgdea is not None) if d else ()


def eleccion_tipo_solicitud(t: dict | None) -> dict:
    t = t or {}
    try:
        tipo = TipoGestion(t.get("codigo") or TipoGestion.NO_DETERMINADO.value)
    except ValueError:
        tipo = TipoGestion.NO_DETERMINADO
    return {"pedir": not radicable(_catalogo(), tipo, t.get("subtipo_codigo")),
            "opciones": [list(o) for o in _tipos_solicitud()]}


def texto_cierre(categoria: str | None, t: dict | None) -> str:
    if categoria:
        nombre = dict(_categorias_no_corresponde()).get(categoria)
        return clasificacion_legible({"codigo": TipoGestion.NO_CORRESPONDE.value, "subtipo": nombre})["no_corresponde"]
    c = clasificacion_legible(t)
    return c["no_corresponde"] if c["no_corresponde"] and c["tramite"] != "Medicina Laboral" else NO_CORRESPONDE


def _recortar(texto: str | None, largo: int = 90) -> str:
    plano = " ".join(str(texto or "").split())
    return plano if len(plano) <= largo else plano[:largo].rsplit(" ", 1)[0] + "…"


def _rol(campo: str) -> str | None:
    for rol in ("afectado", "remitente"):
        if campo.endswith("_" + rol):
            return rol
    return None


REGISTROS = {"institucional": "Radicados anteriores", "registro_publico": "Registro público"}
_TAMBIEN_EN = {"institucional": "También está en radicados anteriores.",
               "registro_publico": "También está en el registro público."}
_TIPO_DEL_REGISTRO = "Tipo según radicados anteriores"
_SE_BUSCAN = ("correo_", "telefono_", "direccion_", "nombre_", "documento_", "numero_")


def _aparece(f: dict, texto: str) -> bool:
    tokens = ubicacion.tokens_de_texto(texto or "")
    for seq in ubicacion.variantes(f.get("valor") or "", f.get("valor_mostrar")):
        if len("".join(seq)) >= 2 and ubicacion.buscar_valor(tokens, seq):
            return True
    return False


def _escrito(f: dict, documentos: dict) -> dict | None:
    valor = str(f.get("valor") or "").strip()
    if not f["campo"].startswith(_SE_BUSCAN) or len(ubicacion.normalizar(valor)) < 6:
        return None
    if re.fullmatch(r"[\d.\s,+()-]+", valor):
        patron = r"(?<!\d)(?<!\d[.,-])" + r"[.\s,-]?".join(ubicacion.digitos(valor)) + r"(?!\d|[.,-]\d)"
    else:
        patron = r"(?<![^\W_])" + r"[\W_]+".join(re.escape(x) for x in re.findall(r"[^\W_]+", _plano(valor))) + r"(?![^\W_])"
    for d in documentos.values():
        for p in d.get("paginas") or []:
            for x in p.get("fragmentos") or []:
                texto = x.get("texto") or ""
                m = None if x.get("sospechoso") else re.search(patron, _plano(texto))
                if m:
                    ini = max(texto.rfind("\n", 0, m.start()) + 1, m.start() - 90)
                    fin = texto.find("\n", m.end())
                    return {"documento": d["id"], "nombre": d.get("nombre"), "pagina": p.get("numero") or 1,
                            "cita": texto[ini:min(fin if fin >= 0 else len(texto), m.end() + 90)].strip()}
    return None


def _plano(texto: str) -> str:
    return "".join((unicodedata.normalize("NFD", c)[0].lower() + c)[0] for c in texto)


def _copiado_de(f: dict, por_campo: dict) -> dict | None:
    if f.get("fuente") != "derivado" or not f["campo"].endswith("_remitente"):
        return None
    otro = por_campo.get(f["campo"].removesuffix("_remitente") + "_afectado")
    origenes = {o.get("campo") for o in f.get("derivado_de") or []}
    return otro if otro and otro["campo"] in origenes and otro.get("valor") == f.get("valor") else None


def respaldo(f: dict, a: dict, documentos: dict | None = None, _vistos: frozenset = frozenset()) -> dict | None:
    if not f.get("valor"):
        return None
    por_campo = {x["campo"]: x for x in a.get("campos") or []}
    vistos, fuente, rol = _vistos | {f["campo"]}, f.get("fuente"), _rol(f["campo"])
    propio = {"valor": f["valor"], "mostrado": f.get("valor_mostrar"), "campo": f["campo"]}
    ub = f.get("ubicacion") or {}
    if f.get("cita") and ub.get("documento"):
        literal = fuente != "clasificacion" and _aparece(f, f["cita"])
        return {"documento": ub["documento"], "nombre": ub.get("nombre"), "pagina": ub.get("pagina") or 1,
                "cita": f["cita"], **propio, "tipo": "escrito" if literal else "entendido",
                "nota": _TAMBIEN_EN.get(fuente, "")}
    mensaje = {"documento": "cuerpo", "nombre": "Mensaje del correo", "pagina": 1, "cita": None, **propio}
    if fuente == "canal":
        return {**mensaje, "tipo": "correo", "marca": "de", "nota": "Es la dirección desde la que llegó el correo."}
    if fuente == "formulario":
        return {**mensaje, "tipo": "formulario", "marca": "campos", "nota": "Lo escribió quien envió la solicitud."}
    if fuente == "prellenado":
        return {**mensaje, "tipo": "formulario", "marca": "campos", "nota": _NOTA_PRELLENADO}
    if fuente == "clasificacion":
        for ev in (a.get("tipo") or {}).get("evidencias") or []:
            donde = ev.get("ubicacion") or {}
            if ev.get("cita") and donde.get("documento"):
                return {"documento": donde["documento"], "nombre": donde.get("nombre"), "pagina": donde.get("pagina") or 1,
                        "cita": ev["cita"], "valor": None, "mostrado": None, "campo": f["campo"], "tipo": "entendido",
                        "nota": ""}
        return None
    copia = _copiado_de(f, por_campo)
    igual = "Es el mismo del afectado, porque es quien envía." if copia else ""
    escrito = _escrito(f, documentos or {})
    if escrito:
        return {**escrito, **propio, "tipo": "escrito", "nota": igual or ("También está en radicados anteriores."
                                                                          if fuente == "institucional" else "")}
    if fuente in REGISTROS:
        return {"documento": fuente, "nombre": REGISTROS[fuente], "pagina": 1, "cita": None, **propio,
                "fila": f["campo"], "llave": f"documento_{rol or 'afectado'}", "tipo": "registro", "nota": ""}
    if copia:
        r = respaldo(copia, a, documentos, vistos) if copia["campo"] not in vistos else None
        return {**r, "nota": igual} if r else None
    candidatos = [o.get("campo") for o in f.get("derivado_de") or []]
    if fuente == "derivado" and rol:
        candidatos += [f"documento_{rol}", f"nombre_{rol}"]
    for nombre in candidatos:
        otro = por_campo.get(nombre)
        r = respaldo(otro, a, documentos, vistos) if otro is not None and nombre not in vistos else None
        if r is None:
            continue
        if r.get("cita") and _aparece(f, r["cita"]):
            return {**r, **propio, "tipo": "escrito", "nota": ""}
        motivo = legible(f.get("regla")) or "Se deduce de otro dato."
        if f["campo"].startswith("tipo_documento_") and r["tipo"] == "registro":
            motivo = _TIPO_DEL_REGISTRO
        return {**r, "tipo": "registro" if r["tipo"] == "registro" else "deducido", "nota": motivo,
                "resaltado": otro.get("etiqueta") or nombre}
    return None


_CITA_RECHAZADA = "Frase no encontrada"
_SIN_FRASE_PROPIA = "Deducido de otro dato"


def _revision_por_campo(codigos: list[str], observaciones: list[dict]) -> dict[str, str]:
    salida: dict[str, str] = {}
    for i, codigo in enumerate(codigos):
        partes = codigo.split(":")
        if partes[0] == "revision" and len(partes) >= 3:
            texto = (observaciones[i]["texto"].split(": ", 1)[-1] if i < len(observaciones) else partes[2])
            salida.setdefault(partes[1], _TEXTO_OBS.get(partes[2], texto))
        elif partes[0] == "cita_rechazada" and len(partes) >= 2:
            salida.setdefault(partes[1], _CITA_RECHAZADA)
        elif partes[0] == "discrepancia_reglas" and len(partes) >= 2:
            salida.setdefault(partes[1], _LECTURAS_DISTINTAS)
    return salida


_NOTAS_FUENTE = {
    ("formato_invalido", ""): "No está en la solicitud y el de radicados anteriores no es válido",
    ("forma_registrada", "nomenclatura_no_reconocida"): "No parece una dirección completa",
    ("forma_registrada", "fijo_sin_indicativo"): "Es un fijo sin indicativo",
    ("forma_registrada", ""): "Tiene un formato poco usual",
}


def _notas_fuente(codigos: list[str]) -> dict[str, str]:
    salida: dict[str, str] = {}
    for codigo in codigos:
        partes = codigo.split(":") + ["", ""]
        if partes[0] == "fuente" and partes[2]:
            nota = _NOTAS_FUENTE.get((partes[1], partes[3])) or _NOTAS_FUENTE.get((partes[1], ""))
            if nota:
                salida.setdefault(partes[2], nota)
    return salida


def estado_dato(f: dict, a: dict, revision: dict[str, str]) -> dict:
    fuente = f.get("fuente") or _ORIGEN_A_FUENTE.get(f.get("origen") or "")
    metodo = f.get("metodo_codigo")
    quien, linea, codigo = _origen(f, a, fuente, metodo)
    nota = _notas_fuente(a.get("codigos") or []).get(f["campo"])
    if not f.get("valor"):
        if f.get("obligatorio"):
            codigo, quien, linea = "falta", "", nota or "No está en la solicitud"
        elif f.get("pendiente"):
            codigo, quien = "revisar", "IA"
            linea = "La IA lo propuso sin respaldo: se descartó"
        else:
            codigo, linea = "", ""
    else:
        motivo = (f.get("advertencias") or [None])[0] or revision.get(f["campo"])
        if motivo is None and f.get("pendiente"):
            motivo = "Sin frase que lo respalde"
        if motivo is None and f.get("valido") is False:
            motivo = nota or "Formato raro"
        if motivo == _CITA_RECHAZADA and fuente != "documento":
            motivo = _SIN_FRASE_PROPIA
        if motivo:
            codigo, linea = "revisar", legible(motivo)
        elif (veces := f.get("documentos") or 0) > 1:
            linea += f" · Está en {veces} documentos"
        if not motivo and f["campo"].startswith(("telefono_", "correo_", "direccion_")) and f.get("otros_valores"):
            linea += f" · La solicitud trae otro: {', '.join(f['otros_valores'])}"
    rotulo, nivel = ESTADOS.get(codigo, ("", "neutra"))
    return {"codigo": codigo, "rotulo": rotulo, "nivel": nivel, "quien": quien, "linea": linea}


def _origen(f: dict, a: dict, fuente: str | None, metodo: str | None) -> tuple[str, str, str]:
    ub = f.get("ubicacion") or {}
    donde = ""
    if ub:
        donde = "el mensaje" if ub.get("documento") in ("cuerpo", "campos") else f"«{ub.get('nombre')}»" + (
            f", página {ub['pagina']}" if ub.get("pagina") and ub.get("pagina") > 1 else "")
    rol = _rol(f["campo"])
    confirmado = (a.get("registro_publico") or {}).get(rol) if rol else None
    if fuente == "documento":
        quien = "IA" if metodo == "ia" else "Reglas de lectura"
        if confirmado and (f["campo"].startswith("nombre_") or f["campo"].startswith("documento_")):
            return quien, f"Leído en {donde or 'la solicitud'} y confirmado en {confirmado}", "registro"
        frase = f.get("cita") or f.get("frase")
        if frase:
            return quien, f"«{_recortar(frase)}»" + (f" — {donde}" if donde else ""), "leido"
        return quien, "Leído de la solicitud", "leido"
    if fuente == "formulario":
        return "Formulario web", "Lo escribió quien envió la solicitud", "formulario"
    if fuente == "prellenado":
        return "Prellenado por PQRD", _NOTA_PRELLENADO, "prellenado"
    if fuente == "canal":
        return "Correo recibido", "Dirección desde la que llegó el correo", "canal"
    if fuente == "institucional":
        if (f.get("respaldo") or {}).get("tipo") == "escrito":
            return "", "En la solicitud y en radicados anteriores", "confirmado"
        return "", "De radicados anteriores", "institucional"
    if fuente == "registro_publico":
        return "Registro público", "Del registro público" + (f" ({confirmado})" if confirmado else ""), \
            "registro_publico"
    copia = _copiado_de(f, {x["campo"]: x for x in a.get("campos") or []})
    if copia is not None and copia.get("fuente") != "derivado":
        _, _, codigo = _origen(copia, a, copia.get("fuente"), copia.get("metodo_codigo"))
        return "", "Igual al del afectado", codigo
    if fuente == "derivado" and (f.get("respaldo") or {}).get("nota") == _TIPO_DEL_REGISTRO:
        return "", _TIPO_DEL_REGISTRO, "deducido"
    if fuente == "derivado":
        return "", legible(f.get("regla")) or "Deducido de otros datos", "deducido"
    if fuente == "clasificacion":
        tipo = a.get("tipo") or {}
        n = len(tipo.get("evidencias") or [])
        return "IA", (f"{_plural(n, 'frase lo respalda', 'frases lo respaldan')}" if n else
                      "Sin frase que lo respalde"), "clasificado"
    return "", "", "leido"


def _agregar_opcionales(a: dict) -> None:
    """Los casos analizados antes de existir un dato opcional también lo muestran en el formulario."""
    campos = a.get("campos") or []
    presentes = {f["campo"] for f in campos}
    if "genero_afectado" in presentes:
        a["campos"] = [*campos, *(vista.campo_vacio(c) for c in vista.SOLO_FORMULARIO if c not in presentes)]


def resumen_datos(a: dict) -> dict:
    revision = _revision_por_campo(a.get("codigos") or [], a.get("observaciones") or [])
    conteo: Counter = Counter()
    faltan, revisar = [], []
    _agregar_opcionales(a)
    for f in a.get("campos") or []:
        estado = estado_dato(f, a, revision)
        f["estado"] = estado
        f["visible"] = bool(estado["codigo"])
        if not estado["codigo"]:
            continue
        conteo[estado["codigo"]] += 1
        if estado["codigo"] == "falta":
            faltan.append(f["etiqueta"])
        elif estado["codigo"] in ("revisar", "prellenado"):
            revisar.append({"etiqueta": f["etiqueta"], "motivo": estado["linea"]})
    categorias = [{"nivel": nivel, "rotulo": rotulo, "cantidad": sum(conteo[e] for e in estados)}
                  for nivel, rotulo, estados in CATEGORIAS]
    return {"conteo": {k: conteo[k] for k in ORDEN if conteo[k]}, "total": sum(conteo.values()),
            "categorias": [c for c in categorias if c["cantidad"]],
            "faltan": faltan, "revisar": revisar, "atencion": len(faltan) + len(revisar),
            "frase": frase_atencion(len(faltan), len(revisar))}


def frase_atencion(faltan: int, revisar: int) -> str:
    partes = []
    if faltan:
        partes.append(f"Falta{'n' if faltan != 1 else ''} {_plural(faltan, 'dato obligatorio', 'datos obligatorios')}")
    if revisar:
        partes.append(f"{'h' if partes else 'H'}ay {_plural(revisar, 'dato')} por confirmar")
    return " y ".join(partes) if partes else "Todos los datos tienen valor y respaldo"


def frase_corta(faltan: int, revisar: int) -> str:
    partes = [f"falta{'n' if faltan != 1 else ''} {faltan}" if faltan else "",
              f"{revisar} por confirmar" if revisar else ""]
    return ", ".join(p for p in partes if p)


_POR_DATO = {"identidad_no_confirmada": ("fuente:identidad_no_confirmada:", "documento_", "no está en radicados anteriores"),
             "lectura_ocr_sin_confirmar": ("lectura_sin_confirmar:", "", "leído de un escaneo, compárelo"),
             "cita_rechazada": ("cita_rechazada:", "", "frase no encontrada")}


def _datos_del_motivo(codigo: str, observaciones: list[str], d: dict,
                      campos: list[dict]) -> tuple[list[str], str] | None:
    if codigo == "dato_bajo_el_minimo":
        umbral = d.get("minimo", d.get("umbral")) or 0
        bajos = sorted((f for f in campos if f.get("valor") and f.get("confianza") is not None
                        and f["confianza"] < umbral), key=lambda f: f["confianza"])
        return ([bajos[0].get("etiqueta") or vista.etiqueta(bajos[0]["campo"])],
                f"seguridad baja ({_pct(bajos[0]['confianza'])})") if bajos else None
    if codigo not in _POR_DATO:
        return None
    prefijo, antes, que = _POR_DATO[codigo]
    nombres = list(dict.fromkeys(antes + o[len(prefijo):].split(":")[0] for o in observaciones if o.startswith(prefijo)))
    return ([vista.etiqueta(c) for c in nombres], que) if nombres else None


def _meta(d: dict) -> str:
    return f"Seguridad {_pct(d.get('confianza'))}, meta {_pct(d.get('umbral'))}"


def razones(d: dict, datos: dict, tipo: dict | None, campos: list[dict] | None = None) -> dict:
    codigos = list(d.get("motivos_codigos") or [])
    textos = list(d.get("motivos") or [])
    if d.get("ruta") == "automatica":
        lista = [{"texto": "Datos completos y con respaldo", "nivel": "ok"}, {"texto": _meta(d), "nivel": "ok"}]
        return {"principales": lista, "resto": [], "todas": [legible(t) for t in textos]}
    observaciones = list((tipo or {}).get("_codigos") or [])
    lista: list[tuple[int, dict]] = []
    if datos["faltan"]:
        lista.append((5, {"texto": f"Falta{'n' if len(datos['faltan']) != 1 else ''} "
                                   f"{_plural(len(datos['faltan']), 'dato obligatorio', 'datos obligatorios')}",
                          "detalle": _lista(datos["faltan"]), "nivel": "falta"}))
    if datos["revisar"]:
        lista.append((6, {"texto": f"{_plural(len(datos['revisar']), 'dato')} por confirmar",
                          "detalle": _lista([r["etiqueta"] for r in datos["revisar"]]), "nivel": "aviso"}))
    hay_datos = bool(datos["faltan"] or datos["revisar"])
    alineados = len(textos) == len(codigos)
    por_dato: dict[str, list[tuple[int, str]]] = {}
    for i, codigo in enumerate(codigos):
        if codigo in _MOTIVOS_DE_DATOS and (hay_datos or d.get("incompleto")):
            continue
        if codigo == "confianza_bajo_umbral" and (hay_datos or d.get("incompleto")):
            continue
        prioridad = _PRIORIDAD.get(codigo, 7)
        del_dato = _datos_del_motivo(codigo, observaciones, d, campos or [])
        en_revision = {r["etiqueta"] for r in datos["revisar"]}
        if del_dato and codigo == "dato_bajo_el_minimo" and set(del_dato[0]) <= en_revision:
            continue
        if del_dato:
            for etiqueta in del_dato[0]:
                por_dato.setdefault(etiqueta, []).append((prioridad, del_dato[1]))
            continue
        texto = legible(textos[i] if alineados else vista.MOTIVOS.get(codigo, codigo))
        if codigo in ("no_corresponde_al_area", "subtipo_sin_uso"):
            lista.append((-1, {"texto": clasificacion_legible(tipo)["no_corresponde"] or vista.MOTIVOS[codigo],
                               "nivel": "falta", "area": True}))
            continue
        if codigo == "confianza_bajo_umbral":
            texto = _meta(d)
        if codigo == "tipo_no_determinado" or (codigo == "sin_sugerencia" and not tipo):
            texto = vista.MOTIVOS["tipo_no_determinado"]
        nivel = "falta" if codigo in _MOTIVOS_SEGURIDAD or codigo.startswith("discrepancia") else "aviso"
        lista.append((prioridad, {"texto": texto, "nivel": nivel}))
    juntos: dict[tuple[str, ...], list[str]] = {}
    for etiqueta, motivos in por_dato.items():
        juntos.setdefault(tuple(dict.fromkeys(que for _, que in sorted(motivos))), []).append(etiqueta)
    for ques, etiquetas in juntos.items():
        prioridad = min(p for e in etiquetas for p, _ in por_dato[e])
        lista.append((prioridad, {"texto": f"{_lista(etiquetas, 2)}: {'; '.join(ques)}", "nivel": "aviso"}))
    if tipo and not tipo.get("evidencias") and "sin_evidencia_clasificacion" in observaciones:
        lista.append((4, {"texto": "Trámite sin frase que lo respalde", "nivel": "aviso"}))
    ordenadas = [r for _, r in sorted(lista, key=lambda x: x[0])]
    return {"principales": ordenadas[:3], "resto": ordenadas[3:], "todas": [legible(t) for t in textos]}


def _pct(v) -> str:
    return "—" if v is None else f"{round(float(v) * 100)} %"


def _lista(nombres: list[str], tope: int = 4) -> str:
    if len(nombres) <= tope:
        return ", ".join(nombres)
    return ", ".join(nombres[:tope]) + f" y {len(nombres) - tope} más"


_EXPLICACION_HALLAZGO = {
    "pdf_texto_oculto": "Puede no verse al abrir el PDF; nunca se sigue como orden.",
    "instruccion_oculta": "Nunca se obedece; el caso va a una Persona.",
    "texto_oculto_correo": "Texto que no se ve al abrir el correo; no trae órdenes y no se lee.",
}


def _con_aviso(lista: list[dict]) -> str:
    avisos = [g for g in lista if g["nivel"] == "aviso"]
    documentos = {d for g in avisos for d in g["documentos"]}
    return _plural(len(documentos), "anexo con aviso", "anexos con aviso") if documentos else \
        _plural(len(avisos), "aviso")


def seguridad(recepcion: dict) -> dict:
    grupos: dict[str, dict] = {}
    for h in (recepcion.get("seguridad") or {}).get("hallazgos") or []:
        clave = (h.get("codigo"), h.get("nivel") or "info")
        g = grupos.setdefault(clave, {"codigo": h.get("codigo"), "texto": h.get("texto"),
                                      "nivel": h.get("nivel") or "info", "documentos": [],
                                      "explicacion": _EXPLICACION_HALLAZGO.get(h.get("codigo"), "")
                                      if (h.get("nivel") or "info") != "info" else ""})
        if h.get("documento") and h["documento"] not in g["documentos"]:
            g["documentos"].append(h["documento"])
    for g in grupos.values():
        g["resumen"] = g["texto"]
        if g["codigo"] == "anexo_sin_lectura_completa" and g["documentos"]:
            g["resumen"] = f"{_lista(g['documentos'], 3)} no se " + (
                "leyó completo" if len(g["documentos"]) == 1 else "leyeron completos")
    peso = {"alerta": 0, "aviso": 1, "info": 2}
    lista = sorted(grupos.values(), key=lambda g: peso.get(g["nivel"], 3))
    niveles = {g["nivel"] for g in lista}
    estado = ("alerta", "Revisar") if "alerta" in niveles else \
        ("aviso", _con_aviso(lista)) if "aviso" in niveles else ("ok", "Sin riesgos")
    return {"grupos": lista, "nivel": estado[0], "titulo": estado[1]}


_CALIDAD = {"baja_calidad", "texto_omitido", "campo_ocr_dudoso", "campo_ocr_propuesto"}


def lectura(resultado: dict) -> dict:
    docs = [d for k, d in (resultado.get("documentos") or {}).items() if k not in ("cuerpo", "campos")]
    paginas = sum(len(d.get("paginas") or []) for d in docs)
    imagen = sum(1 for d in docs for p in d.get("paginas") or [] if p.get("es_imagen"))
    dudosas = sum(1 for d in docs for p in d.get("paginas") or [] if p.get("revision"))
    firmas = [{**d["firma"], "documento": d.get("nombre")} for d in docs if d.get("firma")]
    no_leidos = [d["nombre"] for d in docs if (d.get("lectura") or {}).get("nivel") not in ("ok", None)]
    baja = sum(1 for d in docs if any(a.get("codigo") in _CALIDAD for a in d.get("avisos") or []))
    return {"anexos": sum(1 for d in docs if not d.get("dentro_de")), "paginas": paginas, "imagen": imagen, "dudosas": dudosas, "baja_calidad": baja,
            "firma": firmas[0] if firmas else None, "no_leidos": no_leidos}


def porcentajes(r: dict, datos: dict) -> dict:
    d, tipo = r.get("decision") or {}, (r.get("analisis") or {}).get("tipo") or {}
    calidades = _calidades(r.get("documentos") or {})
    return {"datos": _listos(datos), "tramite": tipo.get("confianza"),
            "lectura": round(sum(calidades) / len(calidades), 3) if calidades else None,
            "caso": None if d.get("incompleto") else d.get("confianza"), "umbral": d.get("umbral"),
            "minimo": d.get("minimo", d.get("umbral"))}


def _calidades(documentos: dict) -> list[float]:
    """Una por página de los anexos; la que no se pudo leer vale 0. Sin anexos, la del mensaje."""
    anexos = [d for k, d in documentos.items() if k not in ("cuerpo", "campos")]
    salida = []
    for d in anexos:
        paginas = d.get("paginas") or []
        salida += [1.0 if p.get("calidad") is None else p["calidad"] for p in paginas if p.get("fragmentos")]
        if d.get("dentro_de"):
            continue
        blancas = sum(a.get("veces") or 1 for a in d.get("avisos") or [] if a.get("codigo") == "pagina_en_blanco")
        sin_texto = sum(not p.get("fragmentos") for p in paginas)
        if paginas:
            salida += [0.0] * max(0, sin_texto - blancas)
        elif (d.get("lectura") or {}).get("nivel") not in ("ok", None):
            salida.append(0.0)
    if anexos:
        return salida
    return [1.0 for d in documentos.values() if any(p.get("fragmentos") for p in d.get("paginas") or [])]


def _listos(datos: dict) -> float | None:
    return round(max(0, datos["total"] - datos["atencion"]) / datos["total"], 3) if datos["total"] else None


def corrida(datos: dict) -> dict:
    r = datos.get("resultado")
    if not r or not r.get("analisis"):
        return datos
    r = {**r, "analisis": copy.deepcopy(r["analisis"]), "decision": copy.deepcopy(r.get("decision"))}
    a = r["analisis"]
    a["observaciones"] = observaciones_legibles(a)
    for f in a.get("campos") or []:
        f["advertencias"] = [legible(w) for w in f.get("advertencias") or []]
    for f in a.get("campos") or []:
        f["respaldo"] = respaldo(f, a, r.get("documentos"))
    resumen = resumen_datos(a)
    estados = {f["campo"]: f["estado"] for f in a.get("campos") or []}
    d = r.get("decision") or {}
    if d.get("formulario"):
        for c in d["formulario"].get("campos") or []:
            c["estado"] = estados.get(c.get("campo")) or {}
    tipo = {**(a.get("tipo") or {}), "_codigos": a.get("codigos") or []} if a.get("tipo") else None
    correo = r.get("correo") or {}
    t = a.get("tipo") or {}
    r["presentacion"] = {
        **clasificacion_legible(t),
        "datos": resumen,
        "porcentajes": porcentajes(r, resumen),
        "razones": razones(d, resumen, tipo, a.get("campos")) if d else None,
        "seguridad": seguridad(r.get("recepcion") or {}),
        "lectura": lectura(r),
        "clasificacion": clasificacion(a),
        "cierre": opciones_cierre(t),
        "tipo_solicitud": eleccion_tipo_solicitud(t),
        "asunto": correo.get("asunto") or (r.get("mensaje") or {}).get("asunto") or "",
        "recibido": correo.get("fecha") or (r.get("mensaje") or {}).get("recibido_en"),
    }
    lista_pasos = pasos(datos.get("pasos") or [], r["presentacion"])
    r["presentacion"]["razonamiento"] = razonamiento(r, lista_pasos)
    return {**datos, "resultado": r, "pasos": lista_pasos}


def pasos(lista: list[dict], p: dict) -> list[dict]:
    salida = []
    for paso in lista:
        if paso.get("clave") == "validacion" and p["datos"]["atencion"]:
            paso = {**paso, "detalle": frase_corta(len(p["datos"]["faltan"]), len(p["datos"]["revisar"]))}
        salida.append(paso)
    return salida


def clasificacion(a: dict) -> dict | None:
    t = a.get("tipo")
    if not t:
        return None
    codigos = a.get("codigos") or []
    descartada = any(c.startswith(("ia:", "reglas:")) and c.endswith(":clasificacion") for c in codigos)
    n = len(t.get("evidencias") or [])
    if n:
        linea = f"Lo propone la IA; {_plural(n, 'frase lo respalda', 'frases lo respaldan')}."
    elif descartada:
        linea = "Lo propone la IA; su frase no está en la solicitud: confirme el trámite."
    else:
        linea = "Lo propone la IA sin frase que lo respalde: confirme el trámite."
    return {"quien": "IA", "linea": linea, "respaldado": bool(n),
            "justificacion": t.get("justificacion")}


def resumen_caso(resultado: dict | None) -> dict | None:
    if not resultado or not resultado.get("analisis"):
        return None
    a = copy.deepcopy(resultado["analisis"])
    datos = resumen_datos(a)
    d = resultado.get("decision") or {}
    t = a.get("tipo") or {}
    principales = razones(d, datos, t, a.get("campos"))["principales"] if d.get("ruta") != "automatica" else []
    return {"ruta": d.get("ruta"), "tipo": t.get("nombre"), "subtipo": t.get("subtipo"),
            **clasificacion_legible(t),
            "faltan": len(datos["faltan"]), "revisar": len(datos["revisar"]), "frase": datos["frase"],
            "listos": _listos(datos),
            "motivo": legible(principales[0]["texto"]) if principales else None,
            "propuesta": {"decision": propuesta.get("decision"), "texto": propuesta.get("texto"),
                          "ya_recibida": bool(propuesta.get("duplicados") or propuesta.get("correos"))} if (
                propuesta := (resultado.get("reclasificacion") or {}).get("propuesta")) else None}


def _grupo(item: dict) -> str:
    return "en_curso" if item.get("en_curso") else "procesados" if item.get("resultado") else "pendientes"


def por_grupos(items: list[dict], cantidad: int) -> tuple[list[dict], dict[str, int]]:
    """Lo que se está procesando, lo procesado (lo último primero) y lo que falta; hasta `cantidad` de cada grupo."""
    grupos: dict[str, list[dict]] = {"en_curso": [], "procesados": [], "pendientes": []}
    for item in items:
        grupos[_grupo(item)].append(item)
    grupos["procesados"].sort(key=lambda i: str(i.get("procesado_en") or i.get("cambio_en") or ""), reverse=True)
    return [i for grupo in grupos.values() for i in grupo[:cantidad]], {k: len(v) for k, v in grupos.items()}


def resumen_bandeja(items: list[dict]) -> dict:
    procesados = [i["resultado"] for i in items if _grupo(i) == "procesados"]
    return {"total": len(items), "procesados": len(procesados),
            "en_curso": sum(1 for i in items if i.get("en_curso")),
            "automatica": sum(1 for p in procesados if p["ruta"] == "automatica"),
            "revision": sum(1 for p in procesados if p["ruta"] != "automatica"),
            "con_anexos": sum(1 for i in items if i.get("con_adjuntos")),
            "escaneados": sum(1 for i in items if i.get("escaneados")),
            "con_verdad": sum(1 for i in items if i.get("con_verdad"))}


_CODIGO_EN_TEXTO = re.compile(r"(^|[\s'\"«(])'?([a-z]+(?:_[a-z]+)+)'?(?=[\s'\"»),.;:]|$)")
_CODIGO = re.compile(r"^[a-z0-9]+(?:_[a-z0-9]+)+(?::[a-z0-9_ ]+)*$")
_ADVERTENCIAS_CODIGO = {"remitente_por_nombre_del_buzon": "tomado del nombre del buzón: confírmelo"}
_DESCARTES = {"cita_inexistente": "frase no encontrada",
              "fragmento_inexistente": "frase no encontrada",
              "valor_no_esta_en_cita": "el valor no está en su frase",
              "cita_corta": "frase muy corta",
              "formato_invalido": "formato no válido"}
_ADVERTENCIAS_LEGIBLES = {
    "remitente por nombre del buzon": "Tomado del nombre del buzón: confírmelo",
    "formato invalido": "Formato no válido",
    "ia sin mayoria": _LECTURAS_DISTINTAS,
    **{vista._humano(c).lower(): t for c, t in vista.ADVERTENCIAS.items()},
}


_NOMBRES = tuple((re.compile(p), n) for p, n in (
    (r"\bfuente institucional de la demostración \(datos ficticios\)", "fuente institucional"), (r"\b[Dd]e SGDEA\b", "del gestor documental"),
    (r"^SGDEA\b", "El gestor documental"), (r"\bSGDEA\b", "el gestor documental"),
    (r"\b[Dd]el registro institucional\b", "de los radicados anteriores"), (r"\bde la fuente institucional\b", "de los radicados anteriores"),
    (r"\b[Ll]a fuente institucional no respondió", "No se pudieron consultar los radicados anteriores"),
    (r"\b[Ll]a fuente institucional ya confirmó", "Los radicados anteriores ya confirman"),
    (r"\b(?:la fuente|el registro) institucional\b", "los radicados anteriores"), (r"\b(?:fuente|registro) institucional\b", "radicados anteriores"),
    (r"\bdel análisis automático\b", "de la IA"), (r"\bal análisis automático\b", "a la IA"), (r"\bel análisis automático\b", "la IA"),
    (r"\bEl análisis automático\b", "La IA"), (r"\b[Aa]nálisis automático\b", "IA"), (r"\bIa\b", "IA")))


def legible(texto: str | None) -> str:
    t = str(texto or "").strip()
    if not t:
        return t
    if _CODIGO.match(t):
        codigo = t.split(":")[0]
        t = vista.MOTIVOS.get(codigo) or vista.HALLAZGOS.get(codigo) or vista._humano(codigo)
    t = _ADVERTENCIAS_LEGIBLES.get(t.lower(), t)
    t = _CODIGO_EN_TEXTO.sub(lambda m: m.group(1) + m.group(2).replace("_", " "), t)
    for patron, nombre in _NOMBRES:
        t = re.sub(patron, nombre, t)
    return t


def observaciones_legibles(a: dict) -> list[dict]:
    salida = []
    codigos = a.get("codigos") or []
    for i, o in enumerate(a.get("observaciones") or []):
        partes = codigos[i].split(":") if i < len(codigos) else []
        texto = o.get("texto") or ""
        if partes[:1] == ["cita_rechazada"] and len(partes) >= 2:
            texto = f"{vista.etiqueta(partes[1])}: frase no encontrada"
        elif partes[:1] == ["revision"] and len(partes) >= 3 and partes[2] == "ia_sin_mayoria":
            texto = f"{vista.etiqueta(partes[1])}: lecturas distintas"
        elif partes[:1] == ["revision"] and len(partes) >= 3 and partes[2] in _ADVERTENCIAS_CODIGO:
            texto = f"{vista.etiqueta(partes[1])}: {_ADVERTENCIAS_CODIGO[partes[2]]}"
        elif partes[:1] == ["fuente"] and len(partes) >= 3 and partes[1] == "formato_invalido":
            texto = f"{vista.etiqueta(partes[2])}: el de radicados anteriores no es válido"
        salida.append({**o, "texto": legible(texto)})
    return salida


def razonamiento(r: dict, lista_pasos: list[dict]) -> dict:
    a = r.get("analisis") or {}
    justificacion = (a.get("tipo") or {}).get("justificacion")
    descartes, vistos = [], set()
    for c in a.get("codigos") or []:
        partes = c.split(":")
        if partes[0] in ("ia", "reglas") and len(partes) >= 3 and partes[2] not in vistos:
            vistos.add(partes[2])
            nombre = "Tipo de trámite" if partes[2] == "clasificacion" else vista.etiqueta(partes[2])
            motivo = _DESCARTES.get(partes[1]) or vista._MOTIVOS_IA.get(partes[1], vista._humano(partes[1]).lower())
            descartes.append({"etiqueta": nombre, "motivo": motivo})
        elif partes[0] == "cita_rechazada" and len(partes) >= 2 and partes[1] not in vistos:
            vistos.add(partes[1])
            descartes.append({"etiqueta": vista.etiqueta(partes[1]), "motivo": _DESCARTES["cita_inexistente"]})
    consultas = [{"texto": f"{q['quien']} en {q['fuente']}", "resultado": q["resultado"],
                  "nivel": "ok" if q.get("nivel") in ("ok", "neutra") else "aviso"}
                 for paso in lista_pasos if paso.get("clave") == "verificacion" for q in paso.get("consultas") or []]
    return {"explicacion": sin_siglas(legible(_recortar(justificacion, 1200))) if justificacion else "",
            "descartes": descartes, "consultas": consultas}


_SIGLAS = tuple((re.compile(rf"\b{s}\b"), n) for s, n in (
    ("PCL", "pérdida de capacidad laboral"), ("JRCI", "junta regional de calificación de invalidez"),
    ("JNCI", "junta nacional de calificación de invalidez"), ("EPS", "entidad promotora de salud"),
    ("IPS", "institución prestadora de salud"), ("ARL", "administradora de riesgos laborales"),
    ("AFP", "administradora de fondos de pensiones"), ("SST", "seguridad y salud en el trabajo"),
    ("SOAT", "seguro obligatorio de accidentes de tránsito")))


def sin_siglas(texto: str) -> str:
    for patron, nombre in _SIGLAS:
        texto = patron.sub(lambda m, n=nombre: n[0].upper() + n[1:] if _INICIO_DE_FRASE.search(m.string[:m.start()])
                           else n, texto)
    return texto


_INICIO_DE_FRASE = re.compile(r"(?:^|[.!?:]\s+)$")


@lru_cache(maxsize=1)
def _catalogo():
    from radicacion.config import cargar
    from radicacion.reglas.catalogo import cargar_catalogo
    return cargar_catalogo(cargar().dir_catalogos)


def _datos_vivos(datos: list[dict]) -> list[dict]:
    return [{**d, "etiqueta": vista.etiqueta(d["campo"]), "valor": vista._valor(d["campo"], d["valor"], _catalogo())}
            for d in datos]


_REGISTRO_VIVO = {"persona": "Consulta a un registro público de personas",
                  "empresa": "Consulta a un registro público de empresas"}


def evento(e) -> dict | None:
    d = e.datos
    if e.tipo == "paso":
        historial = {"etapa": d["etapa"], "accion": d["accion"], "detalle": d["detalle"]}
        paso = vista.paso_verificacion(historial, [], None) if d["etapa"] == "p2.verificacion" else vista._paso(historial)
        if paso and paso["clave"] == "seguridad":
            paso["anexos"] = [h["anexo_id"] for h in d["detalle"].get("hallazgos") or []
                              if h.get("anexo_id") and h.get("severidad") != "informativo"]
        return {"tipo": "paso", "momento": e.momento, **paso} if paso else None
    if e.tipo == "ia_respuesta" and d.get("valida"):
        d = {**d, "tipo_nombre": vista._valor("tipo_tramite", d["tipo"], _catalogo()),
             "subtipo_nombre": vista._valor("tipo_solicitud", d["subtipo"], _catalogo()), "datos": _datos_vivos(d["datos"])}
        d["tramite"] = propuesta_ia({"codigo": d["tipo"], "nombre": d["tipo_nombre"], "subtipo": d["subtipo_nombre"],
                                     "subtipo_codigo": d["subtipo"]})
        d.pop("tipo")
    elif e.tipo == "datos":
        d = {"campos": _datos_vivos(d["campos"])}
    elif e.tipo == "consulta":
        d = {"titulo": _REGISTRO_VIVO.get(d["clase"], "Consulta a un registro público")}
    return {**d, "tipo": e.tipo, "momento": e.momento}
