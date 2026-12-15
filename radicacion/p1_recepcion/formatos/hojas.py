"""Texto de una hoja de cálculo que conserva la posición de cada columna (XLSX, XLSM, XLS, XLSB, ODS, CSV y TSV)."""
from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

FILAS_BUSQUEDA_ENCABEZADO = 30
MAX_FILAS_ENCABEZADO = 3
MAX_COLUMNAS_COMBINADA = 1024
_MAX_ROTULO = 80
_NUMERICO = re.compile(r"[\s$€£(+\-]*\d[\d\s.,'’/:%\-]*\)?\s*%?\s*", re.UNICODE)


@dataclass
class Hoja:
    nombre: str
    filas: Iterable[tuple[int, list[str]]]
    combinadas: list[tuple[int, int, int, int]] = field(default_factory=list)
    oculta: bool = False


def letra_columna(numero: int) -> str:
    letras = ""
    while numero > 0:
        numero, resto = divmod(numero - 1, 26)
        letras = chr(65 + resto) + letras
    return letras


def texto_hoja(hoja: Hoja, max_caracteres: int) -> str:
    """Texto de la hoja completo (sin recortes); vacío si la hoja no tiene datos."""
    lineas = list(_lineas(hoja, max(max_caracteres, 200)))
    if not lineas:
        return ""
    return f"Hoja: {hoja.nombre}{' (oculta)' if hoja.oculta else ''}\n\n" + "\n".join(lineas).strip("\n")


class _Combinadas:
    def __init__(self, rangos: list[tuple[int, int, int, int]]) -> None:
        self._rangos = rangos
        self._vistos = 0
        self._activos: list[list] = []

    def aplicar(self, numero: int, valores: list[str], ancho: int) -> list[str]:
        nuevos = self._rangos[self._vistos:]
        self._vistos = len(self._rangos)
        self._activos += [[*r, None] for r in sorted(nuevos)]
        self._activos = [a for a in self._activos if a[2] >= numero]
        if not self._activos:
            return valores
        propios = any(valores)
        for activo in self._activos:
            fila1, col1, _, col2, valor = activo
            if fila1 > numero:
                continue
            if fila1 == numero:
                activo[4] = valor = valores[col1 - 1] if col1 - 1 < len(valores) else ""
            if not valor or (fila1 < numero and not propios):
                continue
            fin = min(col2, max(ancho, col1), col1 + MAX_COLUMNAS_COMBINADA)
            if len(valores) < fin:
                valores = valores + [""] * (fin - len(valores))
            for c in range(col1 - 1, fin):
                if not valores[c]:
                    valores[c] = valor
        return valores


def _rotulo(valor: str) -> bool:
    return bool(valor) and len(valor) <= _MAX_ROTULO and not _NUMERICO.fullmatch(valor)


def _candidata(valores: list[str]) -> bool:
    """Fila que puede ser encabezado: dos o más rótulos distintos."""
    llenos = [v for v in valores if v]
    return len(set(llenos)) >= 2 and all(_rotulo(v) and not v.endswith(":") for v in llenos)


def _con_grupos(valores: list[str]) -> bool:
    """Fila de grupos: celdas combinadas en horizontal (valores repetidos seguidos) o con huecos."""
    llenos = [v for v in valores if v]
    return any(a and a == b for a, b in zip(valores, valores[1:])) or len(llenos) < len(valores)


def _buscar_encabezado(filas: list[tuple[int, list[str]]]) -> tuple[int, int] | None:
    """(primera, cantidad) de filas de encabezado dentro de `filas`, o None."""
    for i, (_, valores) in enumerate(filas):
        if not _candidata(valores) or i + 1 >= len(filas):
            continue
        cantidad = 1
        while (cantidad < MAX_FILAS_ENCABEZADO and i + cantidad + 1 < len(filas)
               and _candidata(filas[i + cantidad][1]) and _con_grupos(filas[i + cantidad - 1][1])
               and _subtitulos(filas[i + cantidad - 1][1], filas[i + cantidad][1])):
            cantidad += 1
        return i, cantidad
    return None


def _subtitulos(arriba: list[str], abajo: list[str]) -> bool:
    """La fila de abajo detalla la de arriba: tiene más rótulos distintos."""
    return len({v for v in abajo if v}) > len({v for v in arriba if v})


def _nombres(encabezado: list[list[str]], ancho: int) -> tuple[list[str], list[str]]:
    """(cortos, completos) por columna."""
    completos, cortos = [], []
    encabezado = [_hacia_la_derecha(f, ancho) for f in encabezado[:-1]] + encabezado[-1:]
    for c in range(ancho):
        partes: list[str] = []
        for fila in encabezado:
            valor = fila[c] if c < len(fila) else ""
            if valor and (not partes or partes[-1] != valor):
                partes.append(valor)
        completos.append(" / ".join(partes) if partes else f"Columna {letra_columna(c + 1)}")
        cortos.append(partes[-1] if partes else completos[-1])
    repetidos = {n for n in cortos if cortos.count(n) > 1}
    return [completos[c] if cortos[c] in repetidos else cortos[c] for c in range(ancho)], completos


def _hacia_la_derecha(fila: list[str], ancho: int) -> list[str]:
    salida, actual = [], ""
    for c in range(ancho):
        valor = fila[c] if c < len(fila) else ""
        actual = valor or actual
        salida.append(actual)
    return salida


def _lineas(hoja: Hoja, max_caracteres: int) -> Iterator[str]:
    combinadas = _Combinadas(hoja.combinadas)
    filas = iter(hoja.filas)
    inicio: list[tuple[int, list[str]]] = []
    for numero, valores in filas:
        if any(valores) or any(r[0] <= numero <= r[2] for r in hoja.combinadas):
            inicio.append((numero, valores))
        if len(inicio) >= FILAS_BUSQUEDA_ENCABEZADO:
            break
    ancho = max((_ultima(v) for _, v in inicio), default=0)
    inicio = [(n, v) for n, v in ((n, combinadas.aplicar(n, list(v), ancho)) for n, v in inicio) if any(v)]
    encontrado = _buscar_encabezado(inicio)
    if encontrado is None:
        for numero, valores in inicio:
            yield _sin_encabezado(valores)
        for numero, valores in filas:
            valores = combinadas.aplicar(numero, list(valores), ancho)
            if any(valores):
                yield _sin_encabezado(valores)
        return
    primera, cantidad = encontrado
    for _, valores in inicio[:primera]:
        yield _sin_encabezado(valores)
    encabezado = [v for _, v in inicio[primera:primera + cantidad]]
    ancho = max([_ultima(v) for v in encabezado] + [_ultima(v) for _, v in inicio[primera + cantidad:]])
    cortos, completos = _nombres(encabezado, ancho)
    grupo = _Grupo(" | ".join(cortos), max_caracteres)
    yield ""
    for _, valores in inicio[primera + cantidad:]:
        yield from grupo.fila(valores, completos)
    for numero, valores in filas:
        valores = combinadas.aplicar(numero, list(valores), ancho)
        if any(valores):
            yield from grupo.fila(valores, completos)


def _ultima(valores: list[str]) -> int:
    for i in range(len(valores) - 1, -1, -1):
        if valores[i]:
            return i + 1
    return 0


def _sin_encabezado(valores: list[str]) -> str:
    """Fila sin encabezado: celdas en su lugar con ' | '."""
    valores = valores[:_ultima(valores)]
    valores = [v for i, v in enumerate(valores) if not (v and i and valores[i - 1] == v)]
    partes: list[str] = []
    i = 0
    while i < len(valores):
        if valores[i].endswith(":") and i + 1 < len(valores) and valores[i + 1]:
            partes.append(f"{valores[i]} {valores[i + 1]}")
            i += 2
            continue
        partes.append(valores[i])
        i += 1
    return " | ".join(partes)


class _Grupo:
    """Filas tabuladas y rotuladas en grupos que caben en un fragmento, cada uno con el encabezado al comienzo."""

    def __init__(self, encabezado: str, max_caracteres: int) -> None:
        self.encabezado = encabezado
        self.maximo = max_caracteres
        self.usado = 0

    def fila(self, valores: list[str], nombres: list[str]) -> Iterator[str]:
        ancho = max(len(nombres), _ultima(valores))
        valores = valores[:ancho] + [""] * (ancho - min(len(valores), ancho))
        tabulada = " | ".join(valores)
        rotulada = " | ".join(f"{_nombre(nombres, c)}: {v}".rstrip() for c, v in enumerate(valores))
        largo = len(tabulada) + len(rotulada) + 2
        if self.usado == 0 or self.usado + largo > self.maximo:
            if self.usado:
                yield ""
            yield self.encabezado
            self.usado = len(self.encabezado) + 1
        self.usado += largo
        yield tabulada
        yield rotulada


def _nombre(nombres: list[str], columna: int) -> str:
    return nombres[columna] if columna < len(nombres) else f"Columna {letra_columna(columna + 1)}"
