from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from radicacion.campos import divipola, validadores
from radicacion.campos.documentos import catalogo_tipos
from radicacion.campos.esquema import cargar_esquema
from radicacion.campos.sgdea import cargar_catalogo_sgdea
from radicacion.dominio.modelos import Caso, EstadoCampo

MAX_VALOR = 300
_MOTIVOS = {
    "vacio": "Escriba un valor",
    "longitud_invalida": "La longitud no es válida para este dato",
    "formato_invalido": "El formato no es válido",
    "caracteres_no_numericos": "Solo admite números",
    "correo_de_relleno": "Ese correo no es de una persona",
    "correo_de_la_entidad": "Ese correo es de la entidad, no de la persona",
    "dv_invalido": "El dígito de verificación no coincide",
    "fecha_futura": "La fecha no puede ser futura",
    "municipio_de_otro_departamento": "El municipio no es de ese departamento",
}


def _texto(motivo: str | None) -> str:
    if not motivo:
        return "El valor no es válido"
    return _MOTIVOS.get(motivo) or (motivo.replace("_", " ").capitalize())


class Ediciones:
    """Correcciones de la persona por caso. Se guardan en disco y prevalecen sobre lo sugerido al radicar."""

    def __init__(self, archivo: Path) -> None:
        self._archivo = archivo
        self._candado = threading.Lock()
        try:
            self._datos: dict[str, dict[str, str]] = json.loads(archivo.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self._datos = {}

    def de(self, caso_id: str) -> dict[str, str]:
        return dict(self._datos.get(caso_id) or {})

    def poner(self, caso_id: str, campo: str, valor: str | None) -> None:
        with self._candado:
            propias = dict(self._datos.get(caso_id) or {})
            if valor is None:
                propias.pop(campo, None)
            else:
                propias[campo] = valor
            nuevos = {**self._datos, caso_id: propias}
            temporal = self._archivo.with_suffix(".tmp")
            self._archivo.parent.mkdir(parents=True, exist_ok=True)
            with temporal.open("w", encoding="utf-8") as f:
                json.dump(nuevos, f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            temporal.replace(self._archivo)
            self._datos = nuevos


class ValorNoValido(ValueError):
    pass


def editables() -> set[str]:
    return {n for n, d in cargar_esquema().campos.items() if d.sgdea and n not in ("tipo_tramite", "tipo_solicitud")}


def validar(campo: str, valor: str, actuales: dict[str, str | None]) -> tuple[str, str | None]:
    """Valor normalizado y un aviso si queda para revisar. ValorNoValido si no se puede usar."""
    definicion = cargar_esquema().campos.get(campo)
    if definicion is None or campo not in editables():
        raise ValorNoValido("Este dato no se puede editar")
    valor = valor.strip()[:MAX_VALOR]
    contexto = {k: actuales.get(origen) for k, origen in definicion.contexto.items()}
    r = validadores.validar(definicion.validador, valor, contexto)
    if not r.utilizable or not r.normalizado:
        raise ValorNoValido(_texto(r.motivo))
    if r.normalizado in _no_radicables(campo):
        raise ValorNoValido("El gestor documental no acepta este valor por este medio")
    return r.normalizado, (_texto(r.motivo) if not r.valido else None)


def _no_radicables(campo: str) -> set[str]:
    codigos = set(cargar_catalogo_sgdea().no_radicables.get(campo, []))
    if not codigos or not campo.startswith("tipo_documento"):
        return set()
    return {k for k, d in catalogo_tipos().tipos.items() if d.codigo_sgdea in codigos}


def opciones(campo: str, actuales: dict[str, str | None]) -> list[list[str]] | None:
    """[valor, texto] para los datos con lista cerrada; None si se escriben libremente."""
    definicion = cargar_esquema().campos.get(campo)
    if definicion is None:
        return None
    v = definicion.validador
    if v == "tipo_documento":
        fuera = _no_radicables(campo)
        return [[k, d.nombre] for k, d in catalogo_tipos().tipos.items() if k not in fuera]
    if v in ("genero", "tipo_remitente", "tipo_evento"):
        from demo.vista import VALORES
        nombres = VALORES.get(campo) or {}
        return [[k, nombres.get(k) or k.replace("_", " ").capitalize()] for k in validadores.valores_catalogo()[v]]
    if v == "si_no":
        return [["si", "Sí"], ["no", "No"]]
    d = divipola._cargar()
    if v == "pais":
        return sorted(([k, n.title()] for k, n in d.paises.items()), key=lambda x: (x[0] != "CO", x[1]))
    if v == "departamento":
        return sorted(([k, n.title()] for k, n in d.departamentos.items()), key=lambda x: x[1])
    if v == "municipio":
        dpto = actuales.get(definicion.contexto.get("departamento", ""))
        return sorted(([k, m.nombre.title()] for k, m in d.municipios.items() if not dpto or m.departamento == dpto),
                      key=lambda x: x[1])
    return None


def aplicar(caso: Caso, propias: dict[str, str]) -> list[str]:
    """Pone en el caso lo que la persona corrigió. Devuelve los campos cambiados."""
    if not propias or caso.validacion is None:
        return []
    por_campo = {c.campo: c for c in caso.validacion.campos}
    cambiados = []
    for campo, valor in propias.items():
        estado = por_campo.get(campo)
        if estado is None:
            estado = EstadoCampo(campo=campo)
            caso.validacion.campos.append(estado)
        if estado.valor == (valor or None):
            continue
        estado.valor, estado.fuente, estado.metodo = valor or None, "persona", "persona"
        estado.confianza, estado.evidencia, estado.advertencias, estado.opciones = 1.0, None, [], []
        cambiados.append(campo)
    return cambiados
