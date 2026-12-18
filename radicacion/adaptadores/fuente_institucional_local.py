from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Iterable
from pathlib import Path

import yaml

from radicacion.campos import clave_documento, clave_nit
from radicacion.p2_analisis.fuentes import (
    RADICADOS_RECIENTES,
    EmpresaInstitucional,
    HistorialCorreos,
    PersonaInstitucional,
    SiniestroInstitucional,
    UsoContacto,
    UsoCorreo,
)

FIXTURES = Path(__file__).with_name("fixtures_institucional.yaml")
_HISTORIAL = ("genero", "correo", "telefono", "direccion", "pais", "departamento", "municipio")


def _origenes(registro: dict) -> frozenset[str]:
    return frozenset(str(o) for o in registro.get("origenes") or ())


class HistorialDelArchivo:
    def __init__(self, empresas: Iterable[dict], fechas: dict[str, str],
                 contactos: dict[str, list[dict]] | None = None) -> None:
        self._contactos = {clave_nit(nit): sorted(((fechas.get(str(r.get("origen")), ""), str(r.get("origen")), r)
                                                   for r in radicados), key=lambda u: u[:2], reverse=True)
                           for nit, radicados in (contactos or {}).items()}
        self._usos: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
        self._sin_origen: dict[str, list[str]] = defaultdict(list)
        for e in empresas:
            for c in e.get("correos_registrados") or []:
                correo, origenes = (c["correo"], c.get("origenes") or ()) if isinstance(c, dict) else (c, ())
                correo = str(correo).strip().lower()
                if not origenes:
                    self._sin_origen[clave_nit(e["nit"])].append(correo)
                for origen in origenes:
                    self._usos[clave_nit(e["nit"])].append((fechas.get(str(origen), ""), str(origen), correo))
        for usos in self._usos.values():
            usos.sort(reverse=True)

    @staticmethod
    def _usos_visibles(usos: list[tuple[str, str, str]], hasta: str | None,
                       excluir: str | None) -> list[tuple[str, str, str]]:
        if hasta is not None:
            return [u for u in usos if u[0] and u[0] < hasta]
        return [u for u in usos if u[1] != excluir]

    def correos_de(self, nit: str, hasta: str | None = None, excluir: str | None = None) -> tuple[UsoCorreo, ...]:
        clave = clave_nit(nit)
        usos = self._usos_visibles(self._usos.get(clave, []), hasta, excluir)
        recientes = Counter(c for _, _, c in [u for u in usos if u[0]][:RADICADOS_RECIENTES])
        total = Counter(c for _, _, c in usos)
        ultima: dict[str, str | None] = {}
        for dia, _, c in usos:
            ultima.setdefault(c, dia or None)
        usados = [UsoCorreo(correo=c, recientes=recientes[c], total=n, ultima=ultima[c])
                  for c, n in sorted(total.items(), key=lambda u: (-recientes[u[0]], -u[1], u[0]))]
        return (*usados, *(UsoCorreo(correo=c) for c in dict.fromkeys(self._sin_origen.get(clave, []))
                           if c not in total))

    def contacto_de(self, nit: str, hasta: str | None = None, excluir: str | None = None) -> tuple[UsoContacto, ...]:
        from radicacion.adaptadores.historial_correos_sgdea import usos_de_contacto

        usos = self._usos_visibles(self._contactos.get(clave_nit(nit), []), hasta, excluir)
        return usos_de_contacto(r for dia, _, r in usos if dia)

    def entidades_del_correo(self, correo: str, hasta: str | None = None,
                             excluir: str | None = None) -> tuple[tuple[str, int], ...]:
        correo = (correo or "").strip().lower()
        veces = Counter({nit: n for nit, usos in self._usos.items()
                         if (n := sum(1 for _, _, c in self._usos_visibles(usos, hasta, excluir) if c == correo))})
        return tuple(veces.most_common())


class FuenteInstitucionalLocal:
    """Solo lectura, en memoria. Compara por clave normalizada: tolera puntos, ceros a la izquierda y mayúsculas."""

    def __init__(self, ruta: Path = FIXTURES, historial: HistorialCorreos | None = None) -> None:
        ruta = Path(ruta)
        with open(ruta, encoding="utf-8") as f:
            datos = (json.load(f) if ruta.suffix.lower() == ".json" else yaml.safe_load(f)) or {}
        self._fechas: dict[str, str] = {str(k): str(v)[:10] for k, v in (datos.get("fechas") or {}).items() if v}
        self._personas: dict[str, list[tuple[PersonaInstitucional, frozenset[str]]]] = {}
        self._historiales: dict[tuple[str, int], list[dict]] = {}
        for p in datos.get("personas", []):
            persona = PersonaInstitucional(**p)
            registros = self._personas.setdefault(clave_documento(persona.documento), [])
            registros.append((persona, _origenes(p)))
            if p.get("historial"):
                self._historiales[(clave_documento(persona.documento), len(registros) - 1)] = sorted(
                    (h for h in p["historial"] if self._fechas.get(str(h.get("origen")))),
                    key=lambda h: (self._fechas[str(h["origen"])], str(h["origen"])), reverse=True)
        self._siniestros: dict[str, list[tuple[SiniestroInstitucional, frozenset[str]]]] = {}
        for s in datos.get("siniestros", []):
            siniestro = SiniestroInstitucional(**s)
            self._siniestros.setdefault(clave_documento(siniestro.documento_afectado), []).append(
                (siniestro, _origenes(s)))
        self._empresas = {clave_nit(e["nit"]): (EmpresaInstitucional(**{k: v for k, v in e.items()
                                                                       if k != "correos_registrados"}), _origenes(e))
                          for e in datos.get("empresas", [])}
        self._historial = historial or HistorialDelArchivo(datos.get("empresas", []), self._fechas,
                                                           datos.get("contactos_radicados"))
        self._excluido: str | None = None
        self._hasta: str | None = None
        self._por_fecha = False

    def _vista(self, **cambios) -> FuenteInstitucionalLocal:
        vista = object.__new__(FuenteInstitucionalLocal)
        vista.__dict__.update(self.__dict__)
        vista.__dict__.update(cambios)
        return vista

    def sin_origen(self, origen: str | None) -> FuenteInstitucionalLocal:
        """Vista que omite los registros cuyo único origen es `origen` (comparte los datos, no los copia)."""
        if self._por_fecha and origen:
            return self.antes_de(origen)
        return self._vista(_excluido=str(origen) if origen else None)

    @property
    def tiene_fechas(self) -> bool:
        return bool(self._fechas)

    def antes_de(self, origen: str) -> FuenteInstitucionalLocal:
        """Vista con solo lo radicado antes del día del caso `origen` (lo que SGDEA tenía al recibirlo)."""
        if not self._fechas:
            raise ValueError("la fuente no trae las fechas de los radicados")
        return self._vista(_excluido=None, _hasta=self._fechas.get(str(origen), ""), _por_fecha=False)

    def por_fecha(self) -> FuenteInstitucionalLocal:
        """Fuente cuya vista de cada caso (`sin_origen`) es `antes_de`."""
        if not self._fechas:
            raise ValueError("la fuente no trae las fechas de los radicados")
        return self._vista(_por_fecha=True)

    def _visible(self, origenes: frozenset[str]) -> bool:
        if self._hasta is not None:
            return not origenes or any(self._fechas.get(o, "\uffff") < self._hasta for o in origenes)
        return not (self._excluido and origenes == {self._excluido})

    def _a_la_fecha(self, clave: str, indice: int, persona: PersonaInstitucional) -> PersonaInstitucional:
        """Contacto de la persona según los radicados anteriores al caso: por dato, el del más reciente que lo trae."""
        historial = self._historiales.get((clave, indice))
        if self._hasta is None or historial is None:
            return persona
        anteriores = [h for h in historial if self._fechas[str(h["origen"])] < self._hasta]
        datos = {c: next((h[c] for h in anteriores if h.get(c) not in (None, "")), None) for c in _HISTORIAL}
        return persona.model_copy(update=datos)

    def _visibles(self, registros: Iterable[tuple[object, frozenset[str]]]) -> list:
        return [r for r, origenes in registros if self._visible(origenes)]

    def personas(self, documento: str, tipo: str | None = None) -> list[PersonaInstitucional]:
        clave = clave_documento(documento)
        if not clave:
            return []
        return [self._a_la_fecha(clave, i, p) for i, (p, origenes) in enumerate(self._personas.get(clave, []))
                if self._visible(origenes)]

    def siniestros(self, documento: str, tipo: str | None = None) -> list[SiniestroInstitucional]:
        clave = clave_documento(documento)
        return self._visibles(self._siniestros.get(clave, [])) if clave else []

    def empresas_registradas(self) -> list[EmpresaInstitucional]:
        """Todas las empresas del registro (juntas, EPS y ARL)."""
        return self._visibles(self._empresas.values())

    def empresa(self, nit: str) -> EmpresaInstitucional | None:
        clave = clave_nit(nit)
        encontrada = self._empresas.get(clave) if clave else None
        visibles = self._visibles([encontrada]) if encontrada else []
        if not visibles:
            return None
        correos = self._historial.correos_de(clave, self._hasta, self._excluido)
        return visibles[0].model_copy(update={"correos_radicados": correos}) if correos else visibles[0]

    def entidades_del_correo(self, correo: str) -> tuple[tuple[str, int], ...]:
        return self._historial.entidades_del_correo(correo, self._hasta, self._excluido)

    def contacto_radicado(self, nit: str) -> tuple[UsoContacto, ...]:
        consulta = getattr(self._historial, "contacto_de", None)
        return consulta(nit, self._hasta, self._excluido) if consulta and clave_nit(nit) else ()
