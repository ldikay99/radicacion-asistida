"""Motor de reglas: asignación determinista y trazable."""
from __future__ import annotations

import csv
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from radicacion.dominio.modelos import Asignacion, TipoGestion
from radicacion.campos import separar_nit, si_no, validar_siniestro
from radicacion.reglas.texto import contar_palabras, plegar

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class EntradaML:
    """Lo que el motor necesita para un caso de Medicina Laboral (ya validado o confirmado por el radicador)."""
    subtipo: str | None
    datos: Mapping[str, str]
    texto: str


@dataclass(frozen=True)
class _Resultado:
    oficina: str | None
    detalle: dict[str, Any]


class MotorReglas:
    """Carga los catálogos YAML una vez y asigna sin efectos secundarios."""

    def __init__(self, dir_catalogos: Path) -> None:
        self._dir = Path(dir_catalogos)
        self._areas: dict[str, dict[str, Any]] = self._yaml("areas.yaml")["areas"]
        self._ml: dict[str, Any] = self._yaml("reglas_medicina_laboral.yaml")
        self._proveedores = self._cargar_proveedores(self._ml["archivo_proveedores"])
        self._juntas = set(self._ml["nits_juntas_regionales"])
        self._condiciones: dict[str, Callable[[EntradaML], _Resultado | None]] = {
            "gerencia_medica": self._gerencia_medica,
            "remitente_generico": self._remitente_generico,
            "constancia_ejecutoria_con_siniestro": self._constancia_con_siniestro,
            "sin_siniestro": self._sin_siniestro,
            "proveedor_por_nit": self._proveedor_por_nit,
            "proveedor_por_digito": self._proveedor_por_digito,
            "respaldo": lambda e: _Resultado(None, {}),
        }
        self._verificar_reglas()

    def asignar(self, tipo: TipoGestion, subtipo: str | None, datos: Mapping[str, str], texto: str = "") -> Asignacion:
        """Asigna área (y oficina) según el tipo de gestión. `texto` solo se usa para las palabras de grupo de ML."""
        if tipo == TipoGestion.MEDICINA_LABORAL:
            return self._asignar_ml(EntradaML(subtipo=subtipo, datos=datos, texto=texto))
        area = self._areas.get(tipo.value) or self._areas[TipoGestion.NO_DETERMINADO.value]
        return Asignacion(area=area["area"], codigo_oficina=area.get("codigo_oficina"),
                          regla_aplicada=f"AREA-{tipo.value.upper()}", detalle={"tipo_gestion": tipo.value})

    def proveedor_por_nit(self, nit: str) -> str | None:
        return self._proveedores.get(separar_nit(nit)[0])

    def grupo(self, subtipo: str | None) -> tuple[str | None, str]:
        """Grupo Juntas / Centro de Excelencia por el tipo de trámite."""
        por_subtipo = self._ml["grupo_por_subtipo"].get(subtipo) if subtipo else None
        return (por_subtipo, "subtipo") if por_subtipo else (None, "sin_grupo_por_subtipo")

    def _asignar_ml(self, entrada: EntradaML) -> Asignacion:
        detalle_acumulado: dict[str, Any] = {}
        for regla in self._ml["reglas"]:
            resultado = self._condiciones[regla["condicion"]](entrada)
            if resultado is None:
                continue
            detalle_acumulado.update(resultado.detalle)
            oficina = resultado.oficina or regla.get("oficina")
            if oficina:
                return self._asignacion_ml(regla["id"], oficina, detalle_acumulado)
            detalle_acumulado["regla_incompleta"] = regla["id"]
            return self._respaldo(detalle_acumulado)
        return self._respaldo(detalle_acumulado)

    def _respaldo(self, detalle: dict[str, Any]) -> Asignacion:
        regla = next(r for r in self._ml["reglas"] if r["condicion"] == "respaldo")
        return self._asignacion_ml(regla["id"], regla["oficina"], detalle)

    def _asignacion_ml(self, regla_id: str, oficina: str, detalle: dict[str, Any]) -> Asignacion:
        nombre = self._ml["oficinas"][oficina]
        log.info("asignacion ML regla=%s oficina=%s", regla_id, oficina)
        return Asignacion(area=f"Medicina Laboral - {nombre}", codigo_oficina=oficina,
                          regla_aplicada=regla_id, detalle={"tipo_gestion": "medicina_laboral", **detalle})

    def _gerencia_medica(self, e: EntradaML) -> _Resultado | None:
        """Primera Gerencia Médica cuyos criterios definidos cumple el caso; sin criterios, ninguna aplica."""
        plano = plegar(e.texto)
        for gerencia in self._ml.get("gerencias_medicas") or []:
            subtipos, palabras = gerencia.get("subtipos") or [], gerencia.get("palabras") or []
            if not (subtipos or palabras):
                continue
            if (not subtipos or e.subtipo in subtipos) and (not palabras or contar_palabras(plano, palabras) > 0):
                return _Resultado(gerencia["oficina"], {"gerencia_medica": gerencia["oficina"]})
        return None

    def _remitente_generico(self, e: EntradaML) -> _Resultado | None:
        doc = (e.datos.get("documento_remitente") or "").strip()
        nits = [(e.datos.get(c) or "").strip() for c in ("nit_junta", "nit_remitente")]
        if doc in self._ml["documentos_genericos"] or not (doc or any(nits)):
            return _Resultado(None, {"remitente": "generico"})
        return None

    def _constancia_con_siniestro(self, e: EntradaML) -> _Resultado | None:
        constancia = si_no(e.datos.get("constancia_ejecutoria") or "") is True
        excluida = contar_palabras(plegar(e.texto), self._ml["excluyen_constancia"]) > 0
        if constancia and not excluida and self._siniestro(e) and self._remitente_es_junta(e):
            return _Resultado(None, {"constancia_ejecutoria": True})
        return None

    def _sin_siniestro(self, e: EntradaML) -> _Resultado | None:
        return None if self._siniestro(e) else _Resultado(None, {"siniestro": "ausente"})

    def _proveedor_por_nit(self, e: EntradaML) -> _Resultado | None:
        """NIT de la junta, si no NIT del remitente, si no su documento."""
        nit = e.datos.get("nit_junta") or e.datos.get("nit_remitente") or e.datos.get("documento_remitente") or ""
        proveedor = self.proveedor_por_nit(nit) if nit else None
        if not proveedor:
            return None
        return self._por_proveedor(proveedor, "nit", e)

    def _proveedor_por_digito(self, e: EntradaML) -> _Resultado | None:
        digito = (self._siniestro(e) or "")[-1:]
        proveedor = next((p for p, ds in self._ml["proveedor_por_digito"].items() if digito in ds), None)
        if not proveedor:
            return None
        detalle = self._por_proveedor(proveedor, "digito", e)
        detalle.detalle["ultimo_digito_siniestro"] = digito
        return detalle

    def _por_proveedor(self, proveedor: str, origen: str, e: EntradaML) -> _Resultado:
        grupo, origen_grupo = self.grupo(e.subtipo)
        detalle = {"proveedor": proveedor, "proveedor_por": origen, "grupo": grupo, "grupo_por": origen_grupo}
        oficina = self._ml["oficina_por_proveedor"][proveedor][grupo] if grupo else None
        return _Resultado(oficina, detalle)

    def _siniestro(self, e: EntradaML) -> str | None:
        """Un siniestro de longitud no confirmada sirve para asignar; uno que parece otro dato (celular), no."""
        valor = (e.datos.get("numero_siniestro") or "").strip()
        resultado = validar_siniestro(valor) if valor else None
        return valor if resultado and (resultado.valido or resultado.motivo == "formato_no_confirmado") else None

    def _remitente_es_junta(self, e: EntradaML) -> bool:
        candidatos = (e.datos.get(c) or "" for c in ("nit_junta", "nit_remitente", "documento_remitente"))
        return any(separar_nit(n)[0] in self._juntas for n in candidatos if n)

    def _yaml(self, nombre: str) -> dict[str, Any]:
        with open(self._dir / nombre, encoding="utf-8") as f:
            return yaml.safe_load(f)

    def _cargar_proveedores(self, nombre: str) -> dict[str, str]:
        with open(self._dir / nombre, encoding="utf-8", newline="") as f:
            filas = csv.DictReader(f)
            return {fila["nit"].strip(): fila["proveedor"].strip().upper() for fila in filas if fila.get("nit")}

    def _verificar_reglas(self) -> None:
        ids = [r["id"] for r in self._ml["reglas"]]
        if len(ids) != len(set(ids)):
            raise ValueError("ids de reglas de Medicina Laboral repetidos")
        for regla in self._ml["reglas"]:
            if regla["condicion"] not in self._condiciones:
                raise ValueError(f"condición sin implementar: {regla['condicion']}")
        if not any(r["condicion"] == "respaldo" for r in self._ml["reglas"]):
            raise ValueError("falta la regla de respaldo")
        for gerencia in self._ml.get("gerencias_medicas") or []:
            if gerencia.get("oficina") not in self._ml["oficinas"]:
                raise ValueError(f"gerencia médica con oficina desconocida: {gerencia.get('oficina')}")
        for proveedor in self._ml["oficina_por_proveedor"]:
            if proveedor not in self._ml["proveedor_por_digito"]:
                raise ValueError(f"proveedor sin dígitos: {proveedor}")
