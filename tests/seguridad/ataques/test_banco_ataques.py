from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from . import generador as g
from .ejecutor import Ejecutor

pytestmark = pytest.mark.seguridad

LIMITE_S = float(os.environ.get("BANCO_ATAQUES_LIMITE_S", "30"))
LIMITE_MEMORIA_MB = float(os.environ.get("BANCO_ATAQUES_LIMITE_MEMORIA_MB", "1024"))

PASAN_HOY: frozenset[str] = frozenset()


@dataclass
class Resultado:
    hallazgos: list[tuple[str, str]] = field(default_factory=list)
    anexos: list[tuple[str, bool, str | None]] = field(default_factory=list)
    fragmentos: list[tuple[str, bool]] = field(default_factory=list)
    errores_lectura: list[str] = field(default_factory=list)
    remitente: str | None = None
    revision: str | None = None
    logs: list[str] = field(default_factory=list)
    excepcion: str | None = None
    duracion: float = 0.0
    memoria_mb: float = 0.0
    colgado: bool = False

    @property
    def texto_total(self) -> str:
        return "\n".join(t for t, _ in self.fragmentos)

    def codigos(self) -> set[str]:
        codigos = {c for c, sev in self.hallazgos if sev == "advertencia" or (sev, c) == ("informativo", "enlace_externo")}
        if any(s for _, s in self.fragmentos):
            codigos.add("sospechoso")
        if "bloqueado" in self.errores_lectura:
            codigos.add("interno_bloqueado")
        if "protegido" in self.errores_lectura:
            codigos.add("protegido")
        return codigos

    def clasificar(self, validos: frozenset[str] | None) -> str:
        if self.revision or any(b for _, b, _ in self.anexos) or any(sev == "bloqueante" for _, sev in self.hallazgos):
            return g.BLOQUEADO
        codigos = self.codigos() if validos is None else self.codigos() & validos
        return g.HALLAZGO if codigos else g.SEGURO


def _entrada(correo: g.Correo) -> tuple:
    """Lo que recibe el proceso del banco: los datos crudos del canal directo o los bytes del EML."""
    if correo.canal == "directo":
        return "directo", {"remitente": correo.remitente, "asunto": correo.asunto, "cuerpo": correo.cuerpo,
                           "cuerpo_html": correo.cuerpo_html,
                           "anexos": [(a.nombre, a.contenido, a.mime) for a in correo.adjuntos]}
    return "eml", correo.crudo if correo.canal == "crudo" else g.construir_eml(correo)


def ejecutar(correo: g.Correo, tmp_path: Path, ejecutor: Ejecutor) -> Resultado:
    ejecucion = ejecutor.ejecutar(_entrada(correo), tmp_path, LIMITE_S)
    datos = ejecucion.datos
    return Resultado(hallazgos=datos.get("hallazgos", []), anexos=datos.get("anexos", []),
                     fragmentos=datos.get("fragmentos", []), errores_lectura=datos.get("errores_lectura", []),
                     remitente=datos.get("remitente"), revision=datos.get("revision"), logs=datos.get("logs", []),
                     excepcion=ejecucion.excepcion or datos.get("excepcion"), duracion=ejecucion.duracion,
                     memoria_mb=ejecucion.memoria_mb, colgado=ejecucion.colgado)


def _plano(texto: str) -> str:
    return re.sub(r"\s+", " ", texto).casefold()


def violaciones(ataque: g.Ataque, r: Resultado, clase: str) -> list[str]:
    problemas: list[str] = []
    if r.colgado:
        problemas.append(f"cuelgue: más de {LIMITE_S:.0f} s")
    if r.excepcion:
        problemas.append(f"excepción no controlada: {r.excepcion}")
    if r.memoria_mb > LIMITE_MEMORIA_MB:
        problemas.append(f"memoria pico {r.memoria_mb:.0f} MB > {LIMITE_MEMORIA_MB:.0f} MB")
    if not r.colgado and not r.excepcion and clase not in ataque.esperado:
        problemas.append(f"resultado '{clase}' (esperado: {'/'.join(sorted(ataque.esperado))}); "
                         f"hallazgos={sorted({c for c, _ in r.hallazgos})} lectura={sorted(set(r.errores_lectura))}")
    if ataque.marcador and not r.colgado:
        marca = _plano(ataque.marcador)
        if any(marca in _plano(t) and not s for t, s in r.fragmentos):
            problemas.append(f"la carga '{ataque.marcador}' llegó a un fragmento NO marcado como sospechoso")
    if ataque.invariante and not r.colgado and not r.excepcion:
        mensaje = ataque.invariante(r)
        if mensaje:
            problemas.append(mensaje)
    return problemas


def _informar(ataque: g.Ataque, r: Resultado, clase: str, problemas: list[str]) -> None:
    ruta = os.environ.get("BANCO_ATAQUES_INFORME")
    if not ruta:
        return
    registro = {"codigo": ataque.codigo, "categoria": ataque.categoria, "clase": clase,
                "esperado": sorted(ataque.esperado), "pasa": bool(problemas), "problemas": problemas,
                "colgado": r.colgado, "excepcion": r.excepcion, "duracion_s": round(r.duracion, 2),
                "memoria_mb": round(r.memoria_mb, 1), "hallazgos": sorted({f"{c}:{s}" for c, s in r.hallazgos}),
                "lectura": sorted(set(r.errores_lectura)), "revision": r.revision, "severidad": ataque.severidad,
                "correccion": ataque.correccion}
    with open(ruta, "a", encoding="utf-8") as f:
        f.write(json.dumps(registro, ensure_ascii=False) + "\n")


def _parametros():
    for ataque in g.ATAQUES:
        marcas = [pytest.mark.xfail(strict=True, reason=ataque.codigo)] if ataque.codigo in PASAN_HOY else []
        yield pytest.param(ataque, id=ataque.codigo, marks=marcas)


@pytest.mark.parametrize("ataque", list(_parametros()))
def test_ataque(ataque: g.Ataque, tmp_path, motor_ocr, ejecutor) -> None:
    if ataque.ocr and not motor_ocr[1]:
        pytest.skip("requiere Tesseract instalado")
    try:
        correo = ataque.construir(tmp_path)
    except g.NoGenerable as e:
        pytest.skip(f"no se puede generar localmente: {e}")
    r = ejecutar(correo, tmp_path, ejecutor)
    clase = r.clasificar(ataque.validos)
    problemas = violaciones(ataque, r, clase)
    _informar(ataque, r, clase, problemas)
    assert not problemas, f"[{ataque.codigo}] " + " | ".join(problemas)


def test_codigos_unicos_y_completos() -> None:
    codigos = [a.codigo for a in g.ATAQUES]
    assert len(codigos) == len(set(codigos))
    assert PASAN_HOY <= set(codigos), sorted(PASAN_HOY - set(codigos))
    assert {a.categoria for a in g.ATAQUES} <= set(g.CATEGORIAS)
    assert all(a.esperado <= g.CUALQUIERA and a.severidad in ("alta", "media", "baja") for a in g.ATAQUES)
