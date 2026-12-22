from __future__ import annotations

from radicacion.campos import validadores
from radicacion.campos.documentos import catalogo_tipos
from radicacion.campos.esquema import cargar_esquema
from radicacion.campos.sgdea import cargar_catalogo_sgdea
from radicacion.dominio.modelos import Caso, EstadoCampo

MAX_VALOR = 300
FUENTE_PERSONA = "persona"


class CorreccionNoValida(ValueError):
    def __init__(self, campo: str, motivo: str) -> None:
        super().__init__(f"{campo}:{motivo}")
        self.campo, self.motivo = campo, motivo


def editables() -> set[str]:
    return {n for n, d in cargar_esquema().campos.items() if d.sgdea and n not in ("tipo_tramite", "tipo_solicitud")}


def validar_uno(campo: str, valor: str, actuales: dict[str, str | None]) -> tuple[str, str | None]:
    """Valor normalizado y el motivo si queda para revisar."""
    if campo not in editables():
        raise CorreccionNoValida(campo, "no_editable")
    definicion = cargar_esquema().campos[campo]
    contexto = {k: actuales.get(origen) for k, origen in definicion.contexto.items()}
    r = validadores.validar(definicion.validador, valor.strip()[:MAX_VALOR], contexto)
    if not r.utilizable or not r.normalizado:
        raise CorreccionNoValida(campo, r.motivo or "valor_invalido")
    if r.normalizado in no_radicables(campo):
        raise CorreccionNoValida(campo, "no_radicable")
    return r.normalizado, None if r.valido else r.motivo


def valores_actuales(caso: Caso, correcciones: dict[str, str | None]) -> dict[str, str | None]:
    return {**{c.campo: c.valor for c in (caso.validacion.campos if caso.validacion else [])}, **correcciones}


def validar(correcciones: dict[str, str | None], caso: Caso) -> dict[str, str | None]:
    permitidos, actuales = editables(), valores_actuales(caso, correcciones)
    salida: dict[str, str | None] = {}
    for campo, valor in correcciones.items():
        if campo not in permitidos:
            raise CorreccionNoValida(campo, "no_editable")
        if valor is None or not valor.strip():
            salida[campo] = None
            continue
        salida[campo] = validar_uno(campo, valor, actuales)[0]
    return salida


def aplicar(caso: Caso, correcciones: dict[str, str | None]) -> list[str]:
    if not correcciones or caso.validacion is None:
        return []
    por_campo = {c.campo: c for c in caso.validacion.campos}
    cambiados = []
    for campo, valor in correcciones.items():
        estado = por_campo.get(campo)
        if estado is None:
            estado = EstadoCampo(campo=campo)
            caso.validacion.campos.append(estado)
        if estado.valor == (valor or None):
            continue
        estado.valor, estado.fuente, estado.metodo = valor or None, FUENTE_PERSONA, FUENTE_PERSONA
        estado.confianza, estado.evidencia, estado.advertencias, estado.opciones = 1.0, None, [], []
        cambiados.append(campo)
    return cambiados


def no_radicables(campo: str) -> set[str]:
    codigos = set(cargar_catalogo_sgdea().no_radicables.get(campo, []))
    if not codigos or not campo.startswith("tipo_documento"):
        return set()
    return {k for k, d in catalogo_tipos().tipos.items() if d.codigo_sgdea in codigos}
