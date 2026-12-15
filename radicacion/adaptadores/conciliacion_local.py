"""Conciliación simulada: radicados de SGDEA en memoria o en un archivo JSON (demostración local y pruebas)."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from radicacion.campos.sgdea import clave_documento_conciliacion
from radicacion.dominio.modelos import OrigenDecision, ahora
from radicacion.puertos import ConsultaConciliacion, RadicadoExistente


@dataclass
class ConciliacionSimulada:
    """Implementa `ConciliacionRadicacion`."""
    ruta: Path | None = None
    habilitada: bool = True
    por_documento: bool = True
    fallar: bool = False
    radicados: list[RadicadoExistente] = field(default_factory=list)
    consultas: int = 0

    def __post_init__(self) -> None:
        if self.ruta is not None and Path(self.ruta).is_file():
            self.radicados = [_desde_json(r) for r in json.loads(Path(self.ruta).read_text(encoding="utf-8"))]

    def consultar(self, consulta: ConsultaConciliacion) -> list[RadicadoExistente]:
        self.consultas += 1
        if self.fallar:
            raise ConnectionError("SGDEA simulado no disponible")
        clave = clave_documento_conciliacion(consulta.documento)
        return [r for r in self.radicados
                if r.numero_radicado == consulta.numero_radicado
                or consulta.documento is None or clave_documento_conciliacion(r.documento) == clave]

    def registrar(self, radicado: RadicadoExistente) -> None:
        self.radicados.append(radicado)
        if self.ruta is not None:
            Path(self.ruta).write_text(json.dumps([_a_json(r) for r in self.radicados], ensure_ascii=False, indent=2),
                                       encoding="utf-8")

    def radicar_desde_formulario(self, resumen: dict, usuario: str = "radicador.local") -> RadicadoExistente:
        """Simula que el radicador radica en SGDEA el caso del formulario."""
        valores = {c["campo"]: str(c["valor"]) for c in resumen.get("campos", []) if c.get("valor") is not None}
        radicado = RadicadoExistente(
            numero_radicado=f"SGDEA-LOCAL-{len(self.radicados) + 1:06d}", estado="radicado", radicado_en=ahora(),
            usuario=usuario, textos=(f"{resumen['referencia']} {resumen.get('asunto') or ''}".strip(),),
            documento=valores.get("documento_afectado"), valores=valores)
        self.registrar(radicado)
        return radicado


def _a_json(radicado: RadicadoExistente) -> dict:
    datos = asdict(radicado)
    datos["radicado_en"] = radicado.radicado_en.isoformat() if radicado.radicado_en else None
    datos["valores"] = dict(radicado.valores)
    return datos


def _desde_json(datos: dict) -> RadicadoExistente:
    datos = dict(datos)
    datos["radicado_en"] = datetime.fromisoformat(datos["radicado_en"]) if datos.get("radicado_en") else None
    datos["textos"] = tuple(datos.get("textos") or ())
    datos["documentos"] = tuple(datos["documentos"]) if datos.get("documentos") is not None else None
    datos["no_comparables"] = tuple(datos.get("no_comparables") or ())
    datos["origen"] = OrigenDecision(datos["origen"]) if datos.get("origen") else None
    return RadicadoExistente(**datos)
