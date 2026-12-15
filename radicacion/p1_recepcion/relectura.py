"""Relectura de lo que no se leyó por tiempo (P1)."""
from __future__ import annotations

from collections.abc import Iterable

from radicacion.config import Config
from radicacion.dominio.modelos import EstadoLecturaAnexo, ParteSinLeer, Solicitud, TipoDocumento
from radicacion.p1_recepcion.formatos.despacho import es_paginado
from radicacion.p1_recepcion.lectura import ErrorLectura, PasoLectura, Prioridad, Tramo

Unidad = tuple[str, int | None]
Clave = tuple[str, int | None, bool]

E = EstadoLecturaAnexo
_FALLAS = frozenset({E.INCOMPLETO, E.ERROR, E.PROTEGIDO, E.DANADO, E.NO_SOPORTADO})
_CON_TEXTO = frozenset({E.LEIDO, E.INCOMPLETO})


def anexo_de(documento_id: str) -> str:
    return documento_id.split(":", 1)[0]


def clave(parte: ParteSinLeer) -> Clave:
    return parte.documento_id, parte.pagina, parte.corte


def unidad(parte: ParteSinLeer) -> Unidad:
    return parte.documento_id, parte.pagina


def pendientes(partes: Iterable[ParteSinLeer], maximo: int) -> list[ParteSinLeer]:
    return [p for p in partes if p.intentos < maximo]


def perdidas(errores: Iterable[ErrorLectura]) -> dict[str, list[ParteSinLeer]]:
    salida: dict[str, dict[Clave, ParteSinLeer]] = {}
    for e in errores:
        if not e.por_tiempo:
            continue
        parte = ParteSinLeer(documento_id=e.documento_id, pagina=e.pagina, corte=e.corte,
                             hasta=e.hasta if e.corte else None, intentos=1 if e.intentada else 0)
        previa = salida.setdefault(anexo_de(e.documento_id), {}).setdefault(clave(parte), parte)
        if parte.intentos > previa.intentos:
            salida[anexo_de(e.documento_id)][clave(parte)] = parte
    return {anexo: list(partes.values()) for anexo, partes in salida.items()}


def actualizar(previas: Iterable[ParteSinLeer], nuevas: Iterable[ParteSinLeer], intentadas: set[Clave],
               tramos: Iterable[Tramo], leidas_antes: set[Unidad], leidas_despues: set[Unidad],
               paginado: bool) -> list[ParteSinLeer]:
    previas = list(previas)
    tramos = list(tramos)
    releidas = [p for p in previas if clave(p) in intentadas]
    indexadas_ahora = leidas_despues - leidas_antes
    resultado: dict[Clave, ParteSinLeer] = {}
    for parte in nuevas:
        if not parte.corte and unidad(parte) in leidas_antes:
            continue
        relacionadas = [p for p in previas if clave(p) == clave(parte)]
        relacionadas += [p for p in releidas if clave(p) != clave(parte) and _traslapan(p, parte, paginado)]
        avanzo = parte.corte and any(p.corte and p.documento_id == parte.documento_id
                                     and (p.pagina or 1) < (parte.pagina or 1) for p in relacionadas)
        intentos = (0 if avanzo else parte.intentos) + max((p.intentos for p in relacionadas), default=0)
        resultado[clave(parte)] = parte.model_copy(update={"intentos": intentos})
    for previa in previas:
        k = clave(previa)
        if k in resultado:
            continue
        if k in intentadas:
            if any(_traslapan(previa, n, paginado) for n in resultado.values()):
                continue
            if not _resuelta(previa, tramos, indexadas_ahora):
                resultado[k] = previa.model_copy(update={"intentos": previa.intentos + 1})
            continue
        if not previa.corte and unidad(previa) in indexadas_ahora:
            continue
        resultado[k] = previa
    return list(resultado.values())


def _rango(parte: ParteSinLeer) -> tuple[int, float]:
    inicio = (parte.pagina or 1) - 1
    if not parte.corte:
        return inicio, inicio + 1
    return inicio, float("inf") if parte.hasta is None else parte.hasta


def _traslapan(a: ParteSinLeer, b: ParteSinLeer, paginado: bool) -> bool:
    if not paginado:
        return True
    if a.documento_id != b.documento_id:
        return False
    (ia, fa), (ib, fb) = _rango(a), _rango(b)
    return ia < fb and ib < fa


def _resuelta(parte: ParteSinLeer, tramos: list[Tramo], indexadas: set[Unidad]) -> bool:
    if not parte.corte and unidad(parte) in indexadas:
        return True
    inicio, fin = _rango(parte)
    return any(t.desde <= inicio and (t.hasta is None or t.hasta >= fin) for t in tramos)


def retenidas(partes: Iterable[ParteSinLeer], nuevas: Iterable[ParteSinLeer], maximo: int) -> set[Unidad]:
    """Páginas que esta lectura dejó sin leer y que aún tienen intentos: lo leído de ellas no se indexa todavía."""
    sin_leer = {clave(p) for p in nuevas if not p.corte}
    return {unidad(p) for p in partes if clave(p) in sin_leer and p.intentos < maximo}


def combinar(actual: EstadoLecturaAnexo | None, nuevo: EstadoLecturaAnexo | None) -> EstadoLecturaAnexo | None:
    """Estado de un anexo leído por fases."""
    if nuevo is None:
        return actual
    if actual in _CON_TEXTO:
        return E.INCOMPLETO if actual == E.INCOMPLETO or nuevo in _FALLAS else E.LEIDO
    if actual in _FALLAS and nuevo in _CON_TEXTO:
        return E.INCOMPLETO
    return nuevo


def estado_efectivo(sin_tiempo: EstadoLecturaAnexo | None, partes: list[ParteSinLeer],
                    con_texto: bool) -> EstadoLecturaAnexo | None:
    """Con partes sin leer por tiempo: incompleto si el anexo tiene algo indexado; si no, error (nada leído)."""
    if not partes:
        return sin_tiempo
    return E.INCOMPLETO if con_texto else E.ERROR


def pasos(solicitud: Solicitud, cfg: Config) -> tuple[list[PasoLectura], set[Clave]]:
    """Pasos que vuelven a leer las partes con intentos de cada anexo, y las claves de esas partes."""
    resultado: list[PasoLectura] = []
    intentadas: set[Clave] = set()
    for anexo in solicitud.anexos:
        if anexo.relectura is None or anexo.lectura == E.BLOQUEADO:
            continue
        partes = pendientes(anexo.relectura.partes, cfg.max_intentos_lectura)
        if not partes:
            continue
        intentadas |= {clave(p) for p in partes}

        def paso(desde: int, hasta: int | None, prioridad: Prioridad = Prioridad.RESTO) -> PasoLectura:
            return PasoLectura(prioridad, anexo.id, anexo.nombre, TipoDocumento.ANEXO, desde, hasta, relectura=True)

        if not es_paginado(anexo.tipo_mime_real or anexo.tipo_mime_declarado):
            resultado.append(paso(0, max(cfg.paginas_prioritarias, 1), Prioridad.PAGINAS_INICIALES))
            continue
        if any(p.documento_id != anexo.id for p in partes):
            resultado.append(paso(0, None))
            continue
        cortes = [_rango(p) for p in partes if p.corte]
        inicio = min((i for i, _ in cortes), default=None)
        fin = max((f for _, f in cortes), default=None)
        for i in sorted({_rango(p)[0] for p in partes if not p.corte}):
            if inicio is None or i < inicio or i >= fin:
                resultado.append(paso(i, i + 1))
        if inicio is not None:
            resultado.append(paso(inicio, None if fin == float("inf") else int(fin)))
    return sorted(resultado, key=lambda p: (p.prioridad, p.documento_id, p.desde)), intentadas


def con_relectura_pendiente(solicitud: Solicitud) -> bool:
    return any(a.relectura is not None and a.relectura.pendiente for a in solicitud.anexos)
