from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from radicacion.dominio.modelos import Fragmento, TipoFragmento
from radicacion.p1_recepcion.lectura import TextoLeido
from radicacion.seguridad import detectar_instrucciones_ocultas

MAX_TITULO = 100
_ORDINALES = re.compile(
    r"^(PRIMERO|SEGUNDO|TERCERO|CUARTO|QUINTO|SEXTO|S[ÉE]PTIMO|OCTAVO|NOVENO|D[ÉE]CIMO)\b\s*[:.\-–]?")
_ETIQUETAS = re.compile(
    r"^(ASUNTO|REF|REFERENCIA|HECHOS|PRETENSIONES|RESUELVE|CONSIDERANDO|ANTECEDENTES|PETICI[OÓ]N|PRUEBAS)\s*[:.]",
    re.IGNORECASE)
_NUMERADO = re.compile(r"^\d{1,2}(\.\d{1,2})*[.)]\s+\S")
_FIN_ORACION = re.compile(r"[.!?;:]\s+|\n")
_FIN_FILA = re.compile(r"\n")
_ESPACIO = re.compile(r"\s")
_SEPARADORES_NOMBRE = re.compile(r"[_\-.+/\\]+")
_UNION = 400


@dataclass
class _Bloque:
    tipo: TipoFragmento
    texto: str


def es_titulo(linea: str) -> bool:
    s = linea.strip()
    if not s or len(s) > MAX_TITULO or es_fila_tabla(s):
        return False
    if _ETIQUETAS.match(s) or _ORDINALES.match(s):
        return True
    if _NUMERADO.match(s):
        return len(s) <= 80 and not s.endswith((".", ","))
    letras = [c for c in s if c.isalpha()]
    return len(letras) >= 3 and all(c.isupper() for c in letras) and len(s) <= 80 and len(s.split()) <= 12


def es_fila_tabla(linea: str) -> bool:
    s = linea.strip()
    if " | " in s or s.startswith("|"):
        return len([c for c in s.split("|") if c.strip()]) >= 2
    return len([c for c in s.split("\t") if c.strip()]) >= 2


def _titulo_fuerte(linea: str) -> bool:
    """Título que puede ir pegado al texto que lo sigue: todo en mayúsculas o terminado en ':'."""
    letras = [c for c in linea if c.isalpha()]
    return linea.endswith(":") or (len(letras) >= 3 and all(c.isupper() for c in letras))


def _grupos(texto: str) -> list[list[str]]:
    grupos: list[list[str]] = [[]]
    for linea in texto.split("\n"):
        limpia = linea.strip()
        if limpia:
            grupos[-1].append(limpia)
        elif grupos[-1]:
            grupos.append([])
    return [g for g in grupos if g]


def bloques(texto: str) -> list[_Bloque]:
    resultado: list[_Bloque] = []
    for grupo in _grupos(texto):
        parrafo: list[str] = []
        tabla: list[str] = []
        previo_titulo = True
        for linea in grupo:
            titulo = es_titulo(linea) and (len(grupo) == 1 or (previo_titulo and _titulo_fuerte(linea)))
            if es_fila_tabla(linea):
                _cerrar(resultado, parrafo, TipoFragmento.PARRAFO)
                tabla.append(linea)
            elif titulo:
                _cerrar(resultado, parrafo, TipoFragmento.PARRAFO)
                _cerrar(resultado, tabla, TipoFragmento.TABLA)
                resultado.append(_Bloque(TipoFragmento.TITULO, linea))
            else:
                _cerrar(resultado, tabla, TipoFragmento.TABLA)
                parrafo.append(linea)
            previo_titulo = titulo
        _cerrar(resultado, parrafo, TipoFragmento.PARRAFO)
        _cerrar(resultado, tabla, TipoFragmento.TABLA)
    return resultado


def _cerrar(resultado: list[_Bloque], lineas: list[str], tipo: TipoFragmento) -> None:
    if lineas:
        resultado.append(_Bloque(tipo, "\n".join(lineas)))
        lineas.clear()


def partir_texto(texto: str, maximo: int, cortes: re.Pattern[str] = _FIN_ORACION) -> list[str]:
    """Parte en piezas de máximo `maximo` caracteres. Corta por oración (o fila); si no hay, por espacio; si no, duro."""
    maximo = max(maximo, 20)
    piezas: list[str] = []
    inicio = 0
    while len(texto) - inicio > maximo:
        fin = _mejor_corte(texto, inicio, inicio + maximo, cortes)
        pieza = texto[inicio:fin].strip()
        if pieza:
            piezas.append(pieza)
        inicio = fin
    resto = texto[inicio:].strip()
    if resto:
        piezas.append(resto)
    return piezas


def _mejor_corte(texto: str, inicio: int, limite: int, cortes: re.Pattern[str]) -> int:
    candidatos = [m.end() for m in cortes.finditer(texto, inicio, limite) if inicio < m.end() <= limite]
    if candidatos:
        return candidatos[-1]
    espacios = [m.end() for m in _ESPACIO.finditer(texto, inicio, limite) if m.end() > inicio + 1]
    return espacios[-1] if espacios else limite


class Fragmentador:
    def __init__(self, solicitud_id: str, max_caracteres: int, existentes: Iterable[Fragmento] = ()) -> None:
        self.solicitud_id = solicitud_id
        self.max_caracteres = max_caracteres
        self._orden: dict[str, int] = {}
        self._padre: dict[str, str] = {}
        self._sospechosos: dict[str, bool] = {}
        for f in sorted(existentes, key=lambda x: x.orden):
            self._orden[f.documento_id] = max(self._orden.get(f.documento_id, 0), f.orden + 1)
            if f.tipo == TipoFragmento.TITULO:
                self._padre[f.documento_id] = f.id

    def fragmentar(self, textos: Iterable[TextoLeido]) -> list[Fragmento]:
        resultado: list[Fragmento] = []
        previos: list[Fragmento] = []
        cola = ""
        for leido in textos:
            nuevos = self._fragmentos_campo(leido) if leido.campo else self._fragmentos_texto(leido)
            _marcar_sospechosos(nuevos, leido.texto)
            if not nuevos:
                continue
            # El nombre del documento (también el de una entrada de un comprimido) va al contexto de la IA.
            nombre = _SEPARADORES_NOMBRE.sub(" ", (leido.documento_nombre or "").rpartition(".")[0])
            cabeza = leido.texto[:_UNION]
            if self._sospechoso(leido.documento_nombre or "") or self._sospechoso(nombre) \
                    or (nombre.strip() and self._partida(nombre, cabeza)):
                _marcar(nuevos)
            if cola.strip() and self._partida(cola, cabeza):
                _marcar(previos + nuevos)
            previos, cola = nuevos, leido.texto[-_UNION:]
            resultado.extend(nuevos)
        return resultado

    def _partida(self, cola: str, cabeza: str) -> bool:
        if not cabeza.strip():
            return False
        juntas = set(detectar_instrucciones_ocultas(f"{cola} {cabeza}"))
        return bool(juntas and juntas - set(detectar_instrucciones_ocultas(cola))
                    - set(detectar_instrucciones_ocultas(cabeza)))

    def _fragmentos_campo(self, leido: TextoLeido) -> list[Fragmento]:
        texto = f"{leido.campo}: {leido.texto.strip()}"
        return [self._nuevo(leido, TipoFragmento.CAMPO, pieza, None) for pieza in partir_texto(texto, self.max_caracteres)]

    def _fragmentos_texto(self, leido: TextoLeido) -> list[Fragmento]:
        fragmentos: list[Fragmento] = []
        for bloque in bloques(leido.texto):
            if bloque.tipo == TipoFragmento.TITULO:
                titulo = self._nuevo(leido, TipoFragmento.TITULO, bloque.texto, None)
                self._padre[leido.documento_id] = titulo.id
                fragmentos.append(titulo)
                continue
            cortes = _FIN_FILA if bloque.tipo == TipoFragmento.TABLA else _FIN_ORACION
            padre = self._padre.get(leido.documento_id)
            for pieza in partir_texto(bloque.texto, self.max_caracteres, cortes):
                fragmentos.append(self._nuevo(leido, bloque.tipo, pieza, padre))
        for par in leido.pares:
            fragmentos.append(self._nuevo(leido, TipoFragmento.CAMPO, par, None))
        for tabla in leido.tablas:
            for pieza in partir_texto(tabla, self.max_caracteres, _FIN_FILA):
                fragmentos.append(self._nuevo(leido, TipoFragmento.TABLA, pieza, None))
        return fragmentos

    def _nuevo(self, leido: TextoLeido, tipo: TipoFragmento, texto: str, padre_id: str | None) -> Fragmento:
        orden = self._orden.get(leido.documento_id, 0)
        self._orden[leido.documento_id] = orden + 1
        return Fragmento(
            solicitud_id=self.solicitud_id, documento_id=leido.documento_id, documento_nombre=leido.documento_nombre,
            tipo_documento=leido.tipo_documento, pagina=leido.pagina, orden=orden, tipo=tipo, texto=texto,
            padre_id=padre_id, sospechoso=self._sospechoso(texto),
            origen_texto=leido.origen, confianza_lectura=leido.confianza, requiere_revision=leido.requiere_revision,
        )

    def _sospechoso(self, texto: str) -> bool:
        """Un texto que se repite (encabezados, pies de página, firmas, relleno) se analiza una sola vez."""
        if texto not in self._sospechosos:
            self._sospechosos[texto] = bool(detectar_instrucciones_ocultas(texto))
        return self._sospechosos[texto]


def _marcar_sospechosos(fragmentos: list[Fragmento], texto_pagina: str) -> None:
    """Si la instrucción oculta quedó partida entre fragmentos, se marca toda la página (se cita, no se obedece)."""
    if fragmentos and not any(f.sospechoso for f in fragmentos) and detectar_instrucciones_ocultas(texto_pagina):
        _marcar(fragmentos)


def _marcar(fragmentos: list[Fragmento]) -> None:
    for f in fragmentos:
        f.sospechoso = True


def fragmentar(solicitud_id: str, textos: Iterable[TextoLeido], max_caracteres: int,
               existentes: Iterable[Fragmento] = ()) -> list[Fragmento]:
    return Fragmentador(solicitud_id, max_caracteres, existentes).fragmentar(textos)


__all__ = ["Fragmentador", "fragmentar", "bloques", "es_titulo", "es_fila_tabla", "partir_texto"]
