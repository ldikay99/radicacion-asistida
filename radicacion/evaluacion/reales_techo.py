"""Techo alcanzable de la evaluación con casos reales: dónde está el valor verdadero de cada campo."""
from __future__ import annotations

import re

from radicacion.campos import cargar_esquema, clave_documento, separar_tipo
from radicacion.campos.validadores import valores_catalogo
from radicacion.evaluacion.reales import ResultadoCaso
from radicacion.evaluacion.reales_diagnostico import CLASIFICACION, iguales, presente
from radicacion.texto import plegar

ALCANZABLES = frozenset({"cuerpo", "anexo", "clasificacion"})
ALCANZABLES_FUENTE = frozenset({"fuente"})
_NOMBRE_CUERPO = "Cuerpo de la solicitud"
_DERIVADOS_DEL_DOCUMENTO = {"tipo_documento_afectado": "documento_afectado",
                            "tipo_documento_remitente": "documento_remitente",
                            "tipo_remitente": "documento_remitente"}
_CONTACTO = ("pais", "departamento", "municipio", "direccion", "correo", "telefono", "genero")


def _textos(r: ResultadoCaso) -> tuple[list[str], list[str], list[str]]:
    cuerpo = [f["texto"] for f in r.fragmentos if f.get("documento") == _NOMBRE_CUERPO]
    anexos = [f["texto"] for f in r.fragmentos if f.get("documento") != _NOMBRE_CUERPO]
    leidos = [f["texto"] for f in r.fragmentos if f.get("documento") != _NOMBRE_CUERPO
              and (f.get("origen") or "") not in ("", "nativo")]
    return cuerpo, anexos, leidos


def _en_texto(r: ResultadoCaso, validador: str, verdad: str) -> str | None:
    cuerpo, anexos, leidos = _textos(r)
    if presente(validador, verdad, cuerpo):
        return "cuerpo"
    if presente(validador, verdad, anexos):
        return "anexo"
    if leidos and presente(validador, verdad, leidos, cercano=True):
        return "anexo_ocr"
    return None


def _evento_en_texto(r: ResultadoCaso, verdad: str) -> str | None:
    alias = valores_catalogo()["tipo_evento"].get(verdad, [])
    patron = re.compile("|".join(rf"(?<!\w){re.escape(a)}(?!\w)" for a in alias if " " in a))
    cuerpo, anexos, _ = _textos(r)
    for nombre, textos in (("cuerpo", cuerpo), ("anexo", anexos)):
        if any(patron.search(plegar(t)) for t in textos):
            return nombre
    return None


def _en_fuente(fuente, r: ResultadoCaso, campo: str, verdad: str) -> bool:
    """La fuente (sin los registros del propio caso) trae el valor verdadero para la persona o empresa verdadera."""
    if fuente is None:
        return False
    vista = fuente.sin_origen(r.caso) if hasattr(fuente, "sin_origen") else fuente
    rol = "afectado" if campo.endswith("_afectado") or campo == "genero_afectado" else "remitente"
    documento = r.verdad.get(f"documento_{rol}")
    if not documento:
        return False
    if campo == "tipo_evento":
        siniestro = r.verdad.get("numero_siniestro")
        return any(s.numero == siniestro and s.tipo_evento == verdad
                   for s in vista.siniestros(r.verdad.get("documento_afectado") or ""))
    registros = list(vista.personas(documento))
    empresa = vista.empresa(documento) if r.verdad.get(f"tipo_documento_{rol}") == "NIT" else None
    if empresa is not None:
        registros.append(empresa)
    base = campo.removesuffix(f"_{rol}")
    for registro in registros:
        if base == "tipo_documento":
            valor = getattr(registro, "tipo_documento", None) or ("NIT" if registro is empresa else None)
        elif base == "nombre":
            valor = getattr(registro, "nombre", None) or getattr(registro, "razon_social", None)
        elif base == "documento":
            valor = getattr(registro, "documento", None) or getattr(registro, "nit", None)
        else:
            valor = getattr(registro, base, None)
        if base == "genero" and valor:
            from radicacion.campos import validar
            resultado = validar("genero", str(valor), {"catalogo_genero": getattr(registro, "catalogo_genero", None) or ""})
            valor = resultado.normalizado if resultado.utilizable else None
        if valor and _igual_fuente(campo, str(valor), verdad):
            return True
    return False


def _igual_fuente(campo: str, valor: str, verdad: str) -> bool:
    try:
        return iguales(campo, valor, verdad)
    except Exception:  # noqa: BLE001 - un valor crudo de la fuente puede no tener código
        return plegar(valor) == plegar(verdad)


def ubicacion(r: ResultadoCaso, campo: str, fuente=None) -> str | None:
    """Dónde está el valor verdadero del campo (None si no hay verdad)."""
    verdad = r.verdad.get(campo)
    if verdad is None:
        return None
    if campo in CLASIFICACION:
        return "clasificacion"
    if campo in _DERIVADOS_DEL_DOCUMENTO:
        base = ubicacion(r, _DERIVADOS_DEL_DOCUMENTO[campo], fuente)
        if base in ALCANZABLES or campo == "tipo_remitente":
            return base
        return "fuente" if _en_fuente(fuente, r, campo, verdad) else (base or "ninguna")
    definicion = cargar_esquema().campos[campo]
    validador = definicion.validador
    if "documento" not in definicion.fuentes and campo != "correo_remitente":
        return "fuente" if _en_fuente(fuente, r, campo, verdad) else "ninguna"
    if campo == "tipo_evento":
        lugar = _evento_en_texto(r, verdad)
    elif validador == "si_no":
        lugar = _firmeza_en_texto(r) if verdad == "si" else None
    elif validador in ("documento", "nit") and len(clave_documento(separar_tipo(verdad)[1])) < 3:
        lugar = None
    else:
        lugar = _en_texto(r, validador, verdad)
    if lugar:
        return lugar
    return "fuente" if _en_fuente(fuente, r, campo, verdad) else "ninguna"


def _firmeza_en_texto(r: ResultadoCaso) -> str | None:
    patron = re.compile(r"ejecutori|firmeza|en firme", re.IGNORECASE)
    cuerpo, anexos, _ = _textos(r)
    return "cuerpo" if any(patron.search(t) for t in cuerpo) else ("anexo" if any(patron.search(t) for t in anexos)
                                                                   else None)


def alcanzable(campo: str, lugar: str | None) -> bool:
    definicion = cargar_esquema().campos[campo]
    solo_fuente = "documento" not in definicion.fuentes and campo != "correo_remitente"
    if solo_fuente and campo not in CLASIFICACION and campo not in _DERIVADOS_DEL_DOCUMENTO:
        return lugar in ALCANZABLES_FUENTE
    return lugar in ALCANZABLES
