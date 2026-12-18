"""Índice de radicados históricos para la clasificación: seudonimización, consulta y búsqueda por significado."""
from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import Protocol

import yaml

from radicacion.base_conocimiento.recuperacion import SINONIMOS, FuenteCandidatos, RecuperadorHibrido
from radicacion.base_conocimiento.texto import PALABRAS_VACIAS
from radicacion.dominio.modelos import Fragmento, Solicitud, TipoDocumento
from radicacion.puertos import EjemploClasificacion, Embeddings
from radicacion.seguridad import detectar_instrucciones_ocultas, enmascarar
from radicacion.texto import plegar

log = logging.getLogger(__name__)

COLECCION = "ejemplos_clasificacion"
NOMBRE = "[nombre]"
_PERSONA = "[persona]"

_ENCABEZADO = re.compile(r"(?im)^(\s*(?:de|from|para|to|cc|cco|bcc|enviado por|sent by|responder a|reply-to)\s*:)"
                         r"[^\n]*$")
_ENLACE = re.compile(r"(?i)\b(?:https?://|www\.)\S+")
_NUMERO = re.compile(r"(?<![\w])\d(?:[\d.,'/\- ]*\d)?(?![\w])")
_PALABRA = re.compile(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ][A-Za-zÁÉÍÓÚÜÑáéíóúüñ'’-]*")
_MARCAS_SEGUIDAS = re.compile(r"\[nombre\](?:[\s,.]*\[nombre\])+")
_PARTICULAS = frozenset({"de", "del", "la", "las", "los", "y", "e", "da", "do", "dos", "van", "von", "di", "mc"})
_CALENDARIO = frozenset(["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "setiembre", "octubre", "noviembre", "diciembre", "lunes", "martes", "miercoles", "jueves", "viernes", "sabado", "domingo"])


@lru_cache(maxsize=1)
def vocabulario_del_dominio() -> frozenset[str]:
    from radicacion.campos.personas import RUTA_PALABRAS
    from radicacion.config import Config
    from radicacion.reglas.catalogo import cargar_catalogo

    catalogo = cargar_catalogo(Config().dir_catalogos)
    textos: list[str] = []
    for tipo in catalogo.tipos.values():
        textos += [tipo.nombre, tipo.descripcion, *tipo.palabras_guia]
        for clave, sub in tipo.subtipos.items():
            textos += [clave.replace("_", " "), sub.nombre, sub.descripcion, *sub.palabras_guia]
    textos += [c.descripcion for c in catalogo.campos.values()]
    palabras_yaml = yaml.safe_load(RUTA_PALABRAS.read_text(encoding="utf-8"))
    textos += [str(p) for clave in ("empresa", "formulario") for p in palabras_yaml.get(clave, [])]
    textos += [t for grupo in SINONIMOS for t in grupo]
    return frozenset(p for t in textos for p in re.findall(r"[a-z]+", plegar(t)) if len(p) > 2) | _CALENDARIO


class Seudonimizador:
    """Reemplaza por marcas los datos personales de un texto libre."""

    def __init__(self, lexico: Iterable[str] = (), dominio: Iterable[str] | None = None) -> None:
        self._dominio = frozenset(dominio) if dominio is not None else vocabulario_del_dominio()
        self._lexico = frozenset(p for p in (_clave(x) for x in lexico) if len(p) > 2) - self._dominio - _PARTICULAS \
            - PALABRAS_VACIAS

    @property
    def lexico(self) -> frozenset[str]:
        return self._lexico

    def __call__(self, texto: str, nombres: Iterable[str] = ()) -> str:
        if not texto:
            return ""
        texto = _ENCABEZADO.sub(lambda m: f"{m.group(1)} {_PERSONA}", texto)
        texto = _ENLACE.sub("[enlace]", texto)
        texto = enmascarar(texto)
        texto = _NUMERO.sub(lambda m: "[numero]" if sum(c.isdigit() for c in m.group(0)) >= 3 else m.group(0), texto)
        propios = {p for n in nombres if n for p in (_clave(x) for x in _PALABRA.findall(n))
                   if len(p) > 1 and p not in _PARTICULAS}
        texto = self._nombres(texto, self._lexico | propios)
        return _MARCAS_SEGUIDAS.sub(NOMBRE, texto)

    def _nombres(self, texto: str, nombres: frozenset[str] | set[str]) -> str:
        palabras = list(_PALABRA.finditer(texto))
        marcar = [_clave(m.group(0)) in nombres for m in palabras]
        cambio = True
        while cambio:
            cambio = False
            for i, m in enumerate(palabras):
                if marcar[i] or not self._parece_nombre(m.group(0)):
                    continue
                vecinos = [j for j in (i - 1, i + 1) if 0 <= j < len(palabras) and marcar[j]
                           and _contiguas(texto, palabras[min(i, j)], palabras[max(i, j)])]
                if vecinos:
                    marcar[i] = cambio = True
        partes, fin = [], 0
        for m, marcada in zip(palabras, marcar):
            if marcada:
                partes += [texto[fin:m.start()], NOMBRE]
                fin = m.end()
        return "".join(partes) + texto[fin:]

    def _parece_nombre(self, palabra: str) -> bool:
        clave = _clave(palabra)
        return (palabra[:1].isupper() and len(clave) > 1 and clave not in self._dominio
                and clave not in _PARTICULAS)


def _clave(palabra: str) -> str:
    return re.sub(r"[^a-z]", "", plegar(palabra))


def _contiguas(texto: str, a: re.Match, b: re.Match) -> bool:
    """Dos palabras seguidas, separadas solo por espacios (sin salto de párrafo ni puntuación)."""
    entre = texto[a.end():b.start()]
    return bool(entre) and not entre.strip(" \t") and entre.count("\n") == 0


def texto_de_consulta(solicitud: Solicitud, seudonimizar: Seudonimizador) -> str:
    """Lo que se compara con los ejemplos: el asunto y el cuerpo de la solicitud, seudonimizados igual que el índice."""
    partes = [solicitud.asunto or "", solicitud.cuerpo or ""]
    partes += [f"{k}: {v}" for k, v in solicitud.campos.items() if v]
    return seudonimizar("\n".join(p for p in partes if p).strip(), [solicitud.remitente_nombre or ""])


def apto(texto: str) -> bool:
    return bool(texto and texto.strip()) and not detectar_instrucciones_ocultas(texto)


class FuenteEjemplos(FuenteCandidatos, Protocol):
    """Almacén de ejemplos: candidatos por canal para el recuperador híbrido (en la colección `COLECCION`)."""
    def etiquetas(self, ids: Sequence[str]) -> dict[str, EjemploClasificacion]: ...
    def modelo_vectores(self) -> str | None: ...
    def lexico(self) -> frozenset[str]: ...


@dataclass
class IndiceEjemplos:
    fuente: FuenteEjemplos
    embeddings: Embeddings
    similitud_minima: float = 0.15

    def __post_init__(self) -> None:
        self._recuperador = RecuperadorHibrido(self.fuente, self.embeddings, similitud_minima=self.similitud_minima)
        self._activo: bool | None = None

    @property
    def activo(self) -> bool:
        if self._activo is None:
            modelo = self.fuente.modelo_vectores()
            self._activo = modelo is not None and modelo == self.embeddings.modelo
            if modelo is not None and not self._activo:
                log.warning("ejemplos: el indice se calculo con otro modelo de vectores; queda apagado")
        return self._activo

    def lexico(self) -> frozenset[str]:
        try:
            return self.fuente.lexico()
        except Exception as error:  # noqa: BLE001 - sin léxico se seudonimiza solo con los nombres del caso
            log.warning("ejemplos: lexico no disponible error=%s", type(error).__name__)
            return frozenset()

    def parecidos(self, texto: str, k: int) -> list[EjemploClasificacion]:
        if k <= 0 or not texto.strip() or not self.activo:
            return []
        resultado = self._recuperador.buscar_detallado(COLECCION, texto, k)
        if resultado.estrategia in ("respaldo_orden", "vacia"):
            return []
        ids = [f.id for f in resultado.fragmentos]
        etiquetas = self.fuente.etiquetas(ids)
        return [replace(etiquetas[i], similitud=round(resultado.puntajes.get(i, 0.0), 6)) for i in ids if i in etiquetas]


def fragmento_de_ejemplo(ejemplo_id: str, texto: str, orden: int = 0) -> Fragmento:
    """Un ejemplo como fragmento de la colección (lo que entiende el recuperador)."""
    return Fragmento(id=ejemplo_id, solicitud_id=COLECCION, documento_id="historico", documento_nombre="historico",
                     tipo_documento=TipoDocumento.CUERPO, orden=orden, texto=texto)
