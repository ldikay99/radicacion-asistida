"""En cuántos documentos distintos de la solicitud aparece un mismo dato, y junto a qué."""
from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from functools import cached_property

from radicacion.campos.contacto import VIAS, es_correo_de_relleno, es_dominio_propio, normalizar_direccion, validar_telefono
from radicacion.campos.documentos import clave_documento, separar_tipo
from radicacion.dominio.modelos import Fragmento
from radicacion.texto import colapsar_espacios, fechas_en, plegar, solo_digitos

_NUMERO = re.compile(r"(?<![\w])\+?\(?\d(?:[\s.()\-]{0,3}\d){4,24}(?!\w)")
_CORREO = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}", re.IGNORECASE)
_DE_NUMERO = frozenset({"documento", "nit", "siniestro", "radicado", "radicado_judicial", "telefono"})
_DE_NOMBRE = frozenset({"nombre_persona", "nombre_o_razon_social"})
_MIN_DIGITOS = 5
_VIA = re.compile(rf"(?<!\w)(?:{'|'.join(sorted(map(re.escape, VIAS), key=len, reverse=True))})(?!\w)(?=\D{{0,12}}\d)",
                  re.IGNORECASE)
_LARGO_DIRECCION = 120


class _Texto:
    """Un fragmento con sus formas comparables, calculadas una sola vez."""

    def __init__(self, fragmento: Fragmento) -> None:
        self.fragmento = fragmento

    @cached_property
    def plano(self) -> str:
        return f" {colapsar_espacios(re.sub(r'[^\w@.+-]+', ' ', plegar(self.fragmento.texto)))} "

    @cached_property
    def numeros(self) -> frozenset[str]:
        hallados = set()
        for m in _NUMERO.finditer(self.fragmento.texto):
            hallados.add(solo_digitos(m[0]))
            hallados.update(solo_digitos(p) for p in re.split(r"\s+|-(?=\d{6})", m[0]))
        return frozenset(n for n in hallados if len(n) >= _MIN_DIGITOS)

    @cached_property
    def correos(self) -> frozenset[str]:
        return frozenset(m.lower().strip(".") for m in _CORREO.findall(self.fragmento.texto))

    @cached_property
    def direcciones(self) -> tuple[str, ...]:
        texto = colapsar_espacios(self.fragmento.texto)
        return tuple(normalizar_direccion(texto[m.start():m.start() + _LARGO_DIRECCION]) + " " for m in _VIA.finditer(texto))

    @cached_property
    def fechas(self) -> frozenset[str]:
        return frozenset(f.isoformat() for f in fechas_en(self.fragmento.texto))


class Repeticiones:
    def __init__(self, fragmentos: Iterable[Fragmento] = ()) -> None:
        vistos: dict[str, set[str]] = {}
        self._textos: list[_Texto] = []
        for f in fragmentos:
            # Un anexo enviado dos veces no confirma nada.
            contenido = plegar(colapsar_espacios(f.texto))
            if f.sospechoso or vistos.setdefault(contenido, {f.documento_id}) != {f.documento_id}:
                continue
            self._textos.append(_Texto(f))

    def de(self, validador: str, *valores: str | None) -> list[Fragmento]:
        """Fragmentos que traen el dato, en cualquiera de las formas dadas (la escrita y la normalizada)."""
        pruebas = [p for v in dict.fromkeys(valores) if v and (p := _prueba(validador, v))]
        return [t.fragmento for t in self._textos if any(p(t) for p in pruebas)]

    def otros_contactos(self, validador: str, valor: str, fragmentos: Iterable[Fragmento]) -> set[str]:
        """Los demás teléfonos o correos escritos en esos fragmentos."""
        ids = {f.id for f in fragmentos}
        hallados: set[str] = set()
        for t in self._textos:
            if t.fragmento.id not in ids:
                continue
            if validador == "telefono":
                hallados |= {r.normalizado for n in t.numeros if len(n) in (7, 10, 12)
                             and (r := validar_telefono(n)).utilizable and r.normalizado}
            else:
                hallados |= {c for c in t.correos if not es_dominio_propio(c) and not es_correo_de_relleno(c)}
        corto = valor[-7:] if validador == "telefono" else valor.lower()
        return {h for h in hallados if not h.endswith(corto)}


def posiciones_de_direccion(linea: str, valor: str) -> list[tuple[int, int]]:
    """Dónde empieza y termina, en la línea, cada vez que aparece la dirección."""
    direccion = normalizar_direccion(valor)
    if len(direccion) < 8:
        return []
    hallados = []
    for m in _VIA.finditer(linea):
        limite = min(len(linea), m.start() + _LARGO_DIRECCION)
        if not (normalizar_direccion(linea[m.start():limite]) + " ").startswith(direccion + " "):
            continue
        fin = next((e for e in range(m.start() + 1, limite + 1) if normalizar_direccion(linea[m.start():e]) == direccion), None)
        if fin is not None:
            hallados.append((m.start(), fin))
    return hallados


def documentos(fragmentos: Iterable[Fragmento]) -> list[str]:
    """Nombres de los documentos distintos."""
    return list({f.documento_id: f.documento_nombre for f in fragmentos}.values())


def _prueba(validador: str, valor: str) -> Callable[[_Texto], bool] | None:
    if validador in _DE_NUMERO:
        numero = separar_tipo(valor)[1] if validador in ("documento", "nit") else valor
        digitos = clave_documento(numero) if validador == "documento" else solo_digitos(numero)
        formas = {digitos, "57" + digitos} if validador == "telefono" else {digitos}
        return (lambda t: bool(formas & t.numeros)) if len(digitos) >= _MIN_DIGITOS else None
    if validador in _DE_NOMBRE:
        nombre = colapsar_espacios(re.sub(r"[^\w]+", " ", plegar(valor)))
        return (lambda t: f" {nombre} " in re.sub(r"[.+-]", " ", t.plano).replace("  ", " ")) if " " in nombre else None
    if validador in ("correo", "correo_persona"):
        return lambda t: valor.strip().lower() in t.correos
    if validador == "direccion":
        direccion = normalizar_direccion(valor)
        return (lambda t: any(d.startswith(direccion + " ") for d in t.direcciones)) if len(direccion) >= 8 else None
    if validador == "fecha":
        return lambda t: valor in t.fechas
    return None
