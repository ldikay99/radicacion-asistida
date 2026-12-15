"""Registros públicos simulados para desarrollo y pruebas (solo en `ambiente=local`)."""
from __future__ import annotations

from pathlib import Path

import yaml

from radicacion.campos import clave_documento, clave_nit
from radicacion.puertos import (
    EmpresaVerificada,
    PersonaVerificada,
    ResultadoVerificacion,
)

FIXTURES = Path(__file__).with_name("fixtures_simulado.yaml")
NOMBRE = "simulado"
TIPOS = frozenset({"CC", "TI", "CE", "PT", "PE", "PA", "RC"})


def _cargar(ruta: Path) -> dict:
    with open(ruta, encoding="utf-8") as archivo:
        return yaml.safe_load(archivo) or {}


class VerificadorPersonasSimulado:
    nombre = NOMBRE

    def __init__(self, ruta: Path = FIXTURES) -> None:
        datos = _cargar(Path(ruta))
        self._personas = {(p["tipo"], clave_documento(str(p["numero"]))): p for p in datos.get("personas", [])}
        self._caidos = {clave_documento(str(n)) for n in datos.get("no_disponibles", [])}

    def admite(self, tipo: str) -> bool:
        return tipo in TIPOS

    def consultar(self, tipo: str, numero: str) -> PersonaVerificada:
        clave = clave_documento(numero)
        if clave in self._caidos or not self.admite(tipo):
            return PersonaVerificada(ResultadoVerificacion.NO_DISPONIBLE)
        persona = self._personas.get((tipo, clave))
        if persona is None:
            return PersonaVerificada(ResultadoVerificacion.NO_REGISTRADA, fuente=NOMBRE)
        return PersonaVerificada(ResultadoVerificacion.REGISTRADA, tipo=tipo, nombres=persona.get("nombres"),
                                 apellidos=persona.get("apellidos"), fuente=NOMBRE, vigencia=persona.get("vigencia"))


class VerificadorEmpresasSimulado:
    nombre = NOMBRE

    def __init__(self, ruta: Path = FIXTURES) -> None:
        datos = _cargar(Path(ruta))
        self._empresas = {clave_nit(str(e["nit"])): e for e in datos.get("empresas", [])}
        self._caidos = {clave_nit(str(n)) for n in datos.get("no_disponibles", [])}

    def consultar(self, nit: str) -> EmpresaVerificada:
        clave = clave_nit(nit)
        if clave in self._caidos:
            return EmpresaVerificada(ResultadoVerificacion.NO_DISPONIBLE)
        empresa = self._empresas.get(clave)
        if empresa is None:
            return EmpresaVerificada(ResultadoVerificacion.NO_REGISTRADA, fuente=NOMBRE)
        return EmpresaVerificada(ResultadoVerificacion.REGISTRADA, razon_social=empresa.get("razon_social"),
                                 estado=empresa.get("estado"), fuente=NOMBRE)
