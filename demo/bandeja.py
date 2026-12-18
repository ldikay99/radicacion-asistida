"""Bandeja de la demostración: los casos ficticios del repositorio o los de una carpeta externa."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from demo import casos, correo

MENSAJE = "mensaje.eml"
MENSAJE_JSON = "mensaje.json"
VERDAD = "verdad.json"
_NO_ID = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True)
class CasoBandeja:
    id: str
    origen: str
    carpeta: Path
    archivo: str
    canal: str = "correo"
    titulo: str = ""
    que_muestra: str = ""
    verdad: Path | None = None
    resumen: dict = field(default_factory=dict, compare=False, repr=False)

    @property
    def ruta_mensaje(self) -> Path:
        return self.carpeta / self.archivo

    def archivos_de_entrada(self) -> list[Path]:
        if self.archivo.endswith(".eml"):
            return [self.ruta_mensaje]
        return [p for p in self.carpeta.iterdir()]


def _identificador(nombre: str, usados: set[str]) -> str:
    base = _NO_ID.sub("-", nombre.lower()).strip("-")[:48] or "caso"
    candidato, n = base, 2
    while candidato in usados:
        candidato, n = f"{base}-{n}", n + 1
    usados.add(candidato)
    return candidato


def _con_resumen(caso: CasoBandeja) -> CasoBandeja:
    datos = correo.leer(caso.ruta_mensaje)
    resumen = {"de": datos["de"], "asunto": datos["asunto"], "fecha": datos["fecha"],
               "extracto": correo.extracto(datos["cuerpo"]), "adjuntos": [
                   {"nombre": a["nombre"], "tipo": a["tipo"], "tamano_kb": max(1, round(a["tamano_bytes"] / 1024))}
                   for a in datos["adjuntos"]]}
    return CasoBandeja(caso.id, caso.origen, caso.carpeta, caso.archivo, caso.canal, caso.titulo, caso.que_muestra,
                       caso.verdad, resumen)


def ficticia(dir_trabajo: Path) -> dict[str, CasoBandeja]:
    salida = {}
    for c in casos.CASOS:
        caso = CasoBandeja(c.id, "ficticio", casos.carpeta(dir_trabajo, c.id), c.archivo, c.canal, c.titulo,
                           c.que_muestra)
        salida[c.id] = _con_resumen(caso)
    return salida


def uno(carpeta: Path, caso_id: str, origen: str, *, archivo: str = MENSAJE, canal: str = "correo") -> CasoBandeja:
    return _con_resumen(CasoBandeja(caso_id, origen, carpeta, archivo, canal))


def externa(carpeta: Path, origen: str = "externo") -> dict[str, CasoBandeja]:
    """Cada subcarpeta con `mensaje.eml` es un caso (las que empiezan por "_" o "." se ignoran)."""
    carpeta = Path(carpeta).expanduser()
    if not carpeta.is_dir():
        raise FileNotFoundError("la carpeta de casos no existe")
    usados: set[str] = set()
    salida: dict[str, CasoBandeja] = {}
    for sub in sorted(p for p in carpeta.iterdir() if p.is_dir() and not p.name.startswith(("_", "."))):
        if not (sub / MENSAJE).is_file():
            continue
        verdad = sub / VERDAD
        caso = CasoBandeja(_identificador(sub.name, usados), origen, sub, MENSAJE,
                           verdad=verdad if verdad.is_file() else None)
        try:
            caso = _con_resumen(caso)
        except Exception:
            continue
        salida[caso.id] = caso
    return salida


def leer_verdad(ruta: Path) -> dict[str, dict]:
    """Campo → valor final en SGDEA."""
    datos = json.loads(ruta.read_text(encoding="utf-8"))
    if isinstance(datos, dict) and isinstance(datos.get("campos"), dict):
        datos = datos["campos"]
    if not isinstance(datos, dict):
        return {}
    planos: dict[str, object] = {}
    for clave, valor in datos.items():
        if clave in ("remitente", "afectado", "tramite") and isinstance(valor, dict):
            planos.update(valor)
        elif clave not in ("sistema", "notas", "radicado"):
            planos[clave] = valor
    salida: dict[str, dict] = {}
    for campo, valor in planos.items():
        if isinstance(valor, dict):
            entrada = {k: v for k, v in valor.items() if k not in ("valor", "sgdea")}
            entrada["crudo"] = valor.get("valor")
        else:
            entrada = {"crudo": valor}
        if isinstance(entrada["crudo"], bool):
            entrada["crudo"] = "true" if entrada["crudo"] else "false"
        if entrada["crudo"] in (None, "") and not entrada.get("subtipo") and not entrada.get("tipo_gestion"):
            continue
        entrada["crudo"] = None if entrada["crudo"] is None else str(entrada["crudo"])
        salida[str(campo)] = entrada
    return salida
