"""Registro del servicio en Firestore: lo comparten todas las instancias del servicio."""
from __future__ import annotations

import hashlib
import json
import random
import secrets
import threading
import time
import zlib
from collections.abc import Callable, Iterator, Sequence
from dataclasses import replace
from itertools import groupby
from typing import Any, TypeVar

from google.api_core.exceptions import (
    Aborted,
    AlreadyExists,
    DeadlineExceeded,
    FailedPrecondition,
    NotFound,
    ServiceUnavailable,
)
from google.cloud import firestore
from google.cloud.firestore_v1.base_query import FieldFilter

from radicacion.servicio.trabajos import Entrega, Estado, Evento, Prioridad, SolicitudRecibida, Toma, Trabajo

R = TypeVar("R")
CAMBIO_ANTES = (FailedPrecondition, AlreadyExists, NotFound)
PASAJEROS = (Aborted, DeadlineExceeded, ServiceUnavailable)
PREFIJO = "servicio"
PAUSA_AVANCE_S = 0.5
CANDIDATOS = 5
REVISAR_CAIDOS_S = 15.0
ESPERA_CONTIENDA_S = 30.0
MAXIMO_PARTE = 900_000
MAXIMO_LOTE = 3_000_000
PARTES_POR_LECTURA = 40
_CAMPOS = ("clave", "huella", "prioridad", "estado", "intentos", "creado_en", "iniciado_en", "terminado_en", "error")


class _Base:
    def __init__(self, cliente: firestore.Client, prefijo: str = PREFIJO) -> None:
        self._db = cliente
        self._trabajos = cliente.collection(f"{prefijo}_trabajos")
        self._claves = cliente.collection(f"{prefijo}_claves")
        self._solicitudes = cliente.collection(f"{prefijo}_solicitudes")

    def _insistir(self, funcion: Callable[[], R]) -> R:
        """Repite `funcion`, que lee y escribe de nuevo, mientras otro se le adelante."""
        limite = time.monotonic() + ESPERA_CONTIENDA_S
        espera = 0.02
        while True:
            try:
                return funcion()
            except (*CAMBIO_ANTES, *PASAJEROS):
                if time.monotonic() >= limite:
                    raise
            time.sleep(espera * (0.5 + random.random()))  # nosec B311 - solo reparte los reintentos
            espera = min(espera * 2, 1.0)

    def _en_transaccion(self, funcion: Callable[[firestore.Transaction], R]) -> R:
        def una_vez() -> R:
            try:
                return firestore.transactional(funcion)(self._db.transaction(max_attempts=1))
            except ValueError as error:
                if isinstance(error.__cause__, PASAJEROS):
                    raise error.__cause__ from None
                raise
        return self._insistir(una_vez)

    def _si_no_cambio(self, lote: firestore.WriteBatch, visto: firestore.DocumentSnapshot, cambios: dict[str, Any]) -> None:
        lote.update(visto.reference, _sin_nulos(cambios), option=self._db.write_option(last_update_time=visto.update_time))

    def _cambiar(self, visto: firestore.DocumentSnapshot, cambios: dict[str, Any]) -> bool:
        """Escribe solo si el documento sigue como se leyó; False si otro lo cambió antes."""
        lote = self._db.batch()
        self._si_no_cambio(lote, visto, cambios)
        try:
            lote.commit()
        except (*CAMBIO_ANTES, *PASAJEROS):
            return False
        return True

    def _de_clave(self, coleccion: firestore.CollectionReference, clave: str) -> firestore.DocumentReference:
        return coleccion.document(hashlib.sha256(clave.encode()).hexdigest()[:40])


def _trabajo(doc: firestore.DocumentSnapshot) -> Trabajo:
    d = doc.to_dict()
    v = {c: d.get(c) for c in _CAMPOS}
    return Trabajo(doc.id, **{**v, "prioridad": Prioridad(v["prioridad"]), "estado": Estado(v["estado"])})


def _sin_nulos(d: dict[str, Any]) -> dict[str, Any]:
    return {c: firestore.DELETE_FIELD if v is None else v for c, v in d.items()}


def _cierre(estado: Estado, ahora: float, error: str | None = None) -> dict[str, Any]:
    return {"estado": estado.value, "terminado_en": ahora, "error": error, "testigo": None, "vence_en": None, "turno": None}


def _al_turno(doc: firestore.DocumentSnapshot) -> dict[str, Any]:
    return {"estado": Estado.EN_TURNO.value, "testigo": None, "vence_en": None,
            "turno": _turno(doc.get("prioridad"), doc.get("creado_en"), doc.id)}


def _turno(prioridad: int, creado_en: float, trabajo_id: str) -> str:
    return f"{int(prioridad)}:{creado_en:017.6f}:{trabajo_id}"


class TrabajosFirestore(_Base):
    """`claves` apunta al último trabajo de cada clave; el trabajo activo, si lo hay, siempre es ese."""

    def __init__(self, cliente: firestore.Client, *, prefijo: str = PREFIJO, vencimiento_s: float = 60.0,
                 max_intentos: int = 3, reloj: Callable[[], float] = time.time) -> None:
        super().__init__(cliente, prefijo)
        self._vencimiento_s = vencimiento_s
        self._max_intentos = max_intentos
        self._reloj = reloj
        self._candado = threading.Lock()
        self._revisado_en = float("-inf")
        self._anotados: dict[str, int] = {}

    def solicitar(self, clave: str, huella: str, prioridad: Prioridad,
                  despues_de: str | None = None) -> tuple[Trabajo, bool]:
        ref = self._de_clave(self._claves, clave)
        nuevo_id = f"tra_{secrets.token_hex(8)}"

        def una_vez() -> tuple[Trabajo, bool]:
            apunta = ref.get()
            doc = self._doc_apuntado(apunta)
            previo = _trabajo(doc) if doc else None
            if previo is not None and previo.id == nuevo_id:
                return previo, True
            if previo is not None and previo.huella == huella and (previo.activo or previo.id != despues_de):
                if previo.activo and prioridad < previo.prioridad:
                    cambios = {"prioridad": int(prioridad)}
                    if previo.estado == Estado.EN_TURNO:
                        cambios["turno"] = _turno(prioridad, previo.creado_en, previo.id)
                    lote = self._db.batch()
                    self._si_no_cambio(lote, doc, cambios)
                    lote.commit()
                    previo = replace(previo, prioridad=prioridad)
                return previo, False
            ahora = self._reloj()
            nuevo = Trabajo(nuevo_id, clave, huella, prioridad, Estado.EN_TURNO, 0, ahora)
            lote = self._db.batch()
            if apunta.exists:
                self._si_no_cambio(lote, apunta, {"ultimo": nuevo.id})
            else:
                lote.create(ref, {"clave": clave, "ultimo": nuevo.id})
            if previo is not None and previo.activo:
                self._si_no_cambio(lote, doc, _cierre(Estado.REEMPLAZADO, ahora))
            lote.create(self._trabajos.document(nuevo.id), {
                "clave": clave, "huella": huella, "prioridad": int(prioridad), "estado": nuevo.estado.value,
                "intentos": 0, "creado_en": ahora, "turno": _turno(prioridad, ahora, nuevo.id)})
            lote.commit()
            return nuevo, True
        return self._insistir(una_vez)

    def tomar(self, prioridad: Prioridad) -> Toma | None:
        self._recuperar()
        while True:
            en_turno = list(self._en_turno(prioridad).limit(CANDIDATOS).stream())
            for doc in en_turno:
                toma = self._tomar(doc)
                if toma is not None:
                    return toma
            if not en_turno:
                return None

    def _tomar(self, doc: firestore.DocumentSnapshot) -> Toma | None:
        ahora, testigo, previo = self._reloj(), secrets.token_hex(16), _trabajo(doc)
        tomado = replace(previo, estado=Estado.EN_PROCESO, iniciado_en=ahora, intentos=previo.intentos + 1)
        libre = self._cambiar(doc, {"estado": tomado.estado.value, "testigo": testigo, "turno": None, "iniciado_en": ahora,
                                    "vence_en": ahora + self._vencimiento_s, "intentos": tomado.intentos})
        return Toma(tomado, testigo) if libre else None

    def _recuperar(self) -> None:
        """Devuelve al turno lo que dejó sin terminar un proceso caído."""
        ahora = self._reloj()
        with self._candado:
            if ahora - self._revisado_en < REVISAR_CAIDOS_S:
                return
            self._revisado_en = ahora

        for doc in list(self._trabajos.where(filter=FieldFilter("vence_en", "<", ahora)).stream()):
            agotado = doc.get("intentos") >= self._max_intentos
            self._cambiar(doc, _cierre(Estado.FALLIDO, ahora, "intentos_agotados") if agotado else _al_turno(doc))

    def _con_toma(self, toma: Toma, cambio: Callable[[firestore.Transaction, firestore.DocumentSnapshot], None]) -> bool:
        ref = self._trabajos.document(toma.trabajo.id)

        def correr(t: firestore.Transaction) -> bool:
            doc = ref.get(transaction=t)
            if not doc.exists or doc.to_dict().get("testigo") != toma.testigo:
                return False
            cambio(t, doc)
            return True
        return self._en_transaccion(correr)

    def latir(self, toma: Toma) -> bool:
        return self._con_toma(toma, lambda t, doc: t.update(doc.reference, {"vence_en": self._reloj() + self._vencimiento_s}))

    def terminar(self, toma: Toma, estado: Estado, error: str | None = None) -> bool:
        def cerrar(t: firestore.Transaction, doc: firestore.DocumentSnapshot) -> None:
            solicitud = self._de_clave(self._solicitudes, toma.trabajo.clave).get(transaction=t)
            destino = solicitud.to_dict().get("destino") if solicitud.exists and estado in POR_ENTREGAR else None
            ahora = self._reloj()
            entrega = _por_entregar(destino, ahora) if destino else {}
            t.update(doc.reference, _sin_nulos({**_cierre(estado, ahora, error), **entrega}))
        self._anotados.pop(toma.testigo, None)
        return self._con_toma(toma, cerrar)

    def soltar(self, toma: Toma) -> bool:
        self._anotados.pop(toma.testigo, None)
        return self._con_toma(toma, lambda t, doc: t.update(
            doc.reference, _sin_nulos({**_al_turno(doc), "intentos": doc.get("intentos") - 1})))

    def cancelar(self, trabajo_id: str) -> bool:
        ref = self._trabajos.document(trabajo_id)

        def una_vez() -> bool:
            doc = ref.get()
            if not doc.exists or not _trabajo(doc).activo:
                return False
            lote = self._db.batch()
            self._si_no_cambio(lote, doc, _cierre(Estado.CANCELADO, self._reloj()))
            lote.commit()
            return True
        return self._insistir(una_vez)

    def anotar(self, toma: Toma, eventos: list[tuple[str, float, dict[str, Any]]]) -> bool:
        avance = self._trabajos.document(toma.trabajo.id).collection("avance")
        n = self._anotados.get(toma.testigo)
        if n is None:
            n = next((d.get("hasta") for d in avance.order_by("hasta", direction="DESCENDING").limit(1).stream()), 0)
        for lote in _lotes(eventos):
            desde, hasta = n + 1, n + len(lote)
            datos = zlib.compress(f"[{','.join(lote)}]".encode())
            partes = [datos[k:k + MAXIMO_PARTE] for k in range(0, len(datos), MAXIMO_PARTE)]

            def escribir(t: firestore.Transaction, _: firestore.DocumentSnapshot, desde=desde, hasta=hasta,
                         partes=partes) -> None:
                for k, parte in enumerate(partes):
                    t.set(avance.document(f"{desde:09d}-{k:03d}"),
                          {"desde": desde, "hasta": hasta, "partes": len(partes), "datos": parte})
            if not self._con_toma(toma, escribir):
                return False
            n = self._anotados[toma.testigo] = hasta
        return True

    def eventos(self, trabajo_id: str, desde: int = 0, limite: int = 500) -> list[Evento]:
        docs = self._trabajos.document(trabajo_id).collection("avance").where(
            filter=FieldFilter("hasta", ">", desde)).order_by("hasta").limit(PARTES_POR_LECTURA).stream()
        salida: list[Evento] = []
        for inicio, grupo in groupby(docs, key=lambda d: d.get("desde")):
            partes = list(grupo)
            if len(partes) < partes[0].get("partes") or len(salida) >= limite:
                break
            lote = json.loads(zlib.decompress(b"".join(p.get("datos") for p in partes)))
            salida += [Evento(n, *e) for n, e in enumerate(lote, start=inicio) if n > desde]
        return salida[:limite]

    def trabajo(self, trabajo_id: str) -> Trabajo | None:
        if not trabajo_id or "/" in trabajo_id:
            return None
        doc = self._trabajos.document(trabajo_id).get()
        return _trabajo(doc) if doc.exists else None

    def activo(self, clave: str) -> Trabajo | None:
        ultimo = self.ultimo(clave)
        return ultimo if ultimo is not None and ultimo.activo else None

    def ultimo(self, clave: str, estado: Estado | None = None) -> Trabajo | None:
        ultimo = self._apuntado(self._de_clave(self._claves, clave).get())
        if ultimo is None or estado is None or ultimo.estado == estado:
            return ultimo
        todos = [_trabajo(d) for d in self._trabajos.where(filter=FieldFilter("clave", "==", clave)).stream()]
        return max((x for x in todos if x.estado == estado), key=lambda x: x.creado_en, default=None)

    def ultimos(self, claves: Sequence[str]) -> dict[str, Trabajo]:
        """El último trabajo de cada clave, en dos lecturas por lotes."""
        refs = [self._de_clave(self._claves, c) for c in claves]
        de_id = {ref.id: c for ref, c in zip(refs, claves, strict=True)}
        apuntados = {d.get("ultimo"): de_id[d.id] for d in self._varios(refs)}
        return {apuntados[d.id]: _trabajo(d) for d in self._varios([self._trabajos.document(i) for i in apuntados])}

    def _varios(self, refs: list[firestore.DocumentReference]) -> list[firestore.DocumentSnapshot]:
        return [d for d in self._db.get_all(refs) if d.exists] if refs else []

    def antes(self, trabajo_id: str) -> int:
        doc = self._trabajos.document(trabajo_id).get(["turno", "prioridad"])
        turno = doc.to_dict().get("turno") if doc.exists else None
        if turno is None:
            return 0
        return int(self._en_turno(doc.get("prioridad"), turno).count().get()[0][0].value)

    def purgar(self, antes_de: float) -> list[str]:
        viejos = []
        for doc in self._trabajos.where(filter=FieldFilter("terminado_en", "<", antes_de)).stream():
            apunta = self._de_clave(self._claves, doc.get("clave")).get()
            if apunta.exists and apunta.get("ultimo") == doc.id:
                try:
                    apunta.reference.delete(option=self._db.write_option(last_update_time=apunta.update_time))
                except CAMBIO_ANTES:
                    pass
            self._db.recursive_delete(doc.reference)
            viejos.append(doc.id)
        return viejos

    def _en_turno(self, prioridad: int, hasta: str | None = None) -> firestore.Query:
        return self._trabajos.where(filter=FieldFilter("turno", ">=", f"{int(prioridad)}:")).where(
            filter=FieldFilter("turno", "<", hasta or f"{int(prioridad)};")).order_by("turno")

    def _doc_apuntado(self, clave: firestore.DocumentSnapshot) -> firestore.DocumentSnapshot | None:
        doc = self._trabajos.document(clave.get("ultimo")).get() if clave.exists else None
        return doc if doc is not None and doc.exists else None

    def _apuntado(self, clave: firestore.DocumentSnapshot) -> Trabajo | None:
        doc = self._doc_apuntado(clave)
        return _trabajo(doc) if doc else None


POR_ENTREGAR = (Estado.TERMINADO, Estado.FALLIDO)


def _por_entregar(destino: str, ahora: float) -> dict[str, Any]:
    return {"entrega": {"destino": destino, "estado": "pendiente", "intentos": 0}, "entrega_en": ahora}


def _lotes(eventos: list[tuple[str, float, dict[str, Any]]]) -> Iterator[list[str]]:
    lote, largo = [], 0
    for evento in eventos:
        texto = json.dumps(evento, ensure_ascii=False, default=str)
        if lote and largo + len(texto) > MAXIMO_LOTE:
            yield lote
            lote, largo = [], 0
        lote.append(texto)
        largo += len(texto)
    if lote:
        yield lote


class SolicitudesFirestore(_Base):
    def registrar(self, solicitud: SolicitudRecibida) -> None:
        ref = self._de_clave(self._solicitudes, solicitud.id)

        def una_vez() -> str | None:
            doc = ref.get()
            previa = doc.to_dict() if doc.exists else {}
            misma = previa.get("huella") == solicitud.huella
            destino = solicitud.destino or previa.get("destino")
            lote = self._db.batch()
            if not doc.exists:
                lote.create(ref, {c: v for c, v in solicitud.__dict__.items() if v is not None})
            elif not misma or destino != previa.get("destino"):
                self._si_no_cambio(lote, doc, {"huella": solicitud.huella, "destino": destino,
                                               "recibida_en": previa["recibida_en"] if misma else solicitud.recibida_en})
            else:
                return destino
            lote.commit()
            return destino
        destino = self._insistir(una_vez)
        if destino:
            self._insistir(lambda: self._entregar_lo_hecho(solicitud, destino))

    def _entregar_lo_hecho(self, solicitud: SolicitudRecibida, destino: str) -> None:
        """Un destino pedido después de terminar el trabajo también recibe su resultado."""
        apunta = self._de_clave(self._claves, solicitud.id).get()
        doc = self._trabajos.document(apunta.get("ultimo")).get() if apunta.exists else None
        if doc is None or not doc.exists:
            return
        d = doc.to_dict()
        if d["huella"] == solicitud.huella and Estado(d["estado"]) in POR_ENTREGAR and "entrega" not in d:
            lote = self._db.batch()
            self._si_no_cambio(lote, doc, _por_entregar(destino, solicitud.recibida_en))
            lote.commit()

    def obtener(self, solicitud_id: str) -> SolicitudRecibida | None:
        doc = self._de_clave(self._solicitudes, solicitud_id).get()
        if not doc.exists:
            return None
        d = doc.to_dict()
        return SolicitudRecibida(d["id"], d["cliente"], d["huella"], d.get("destino"), d["recibida_en"])

    def anteriores(self, antes_de: float) -> list[str]:
        return [d.get("id") for d in self._solicitudes.where(filter=FieldFilter("recibida_en", "<", antes_de)).stream()]

    def borrar(self, solicitud_id: str) -> None:
        self._de_clave(self._solicitudes, solicitud_id).delete()


class EntregasFirestore(_Base):
    """La entrega va en el mismo documento del trabajo: queda pendiente en la transacción que lo cierra."""

    def tomar(self, ahora: float, reserva_s: float) -> Entrega | None:
        for doc in list(self._trabajos.where(filter=FieldFilter("entrega_en", "<=", ahora)).order_by("entrega_en")
                        .limit(CANDIDATOS).stream()):
            entrega = Entrega(doc.id, doc.get("entrega.destino"), doc.get("entrega.intentos") + 1)
            if self._cambiar(doc, {"entrega.intentos": entrega.intentos, "entrega_en": ahora + reserva_s}):
                return entrega
        return None

    def cerrar(self, entrega: Entrega, estado: str, error: str | None, proximo_en: float) -> None:
        ref = self._trabajos.document(entrega.trabajo_id)
        ref.update({"entrega.estado": estado, "entrega.error": error,
                    "entrega_en": proximo_en if estado == "pendiente" else firestore.DELETE_FIELD})

    def estado(self, trabajo_id: str) -> str | None:
        doc = self._trabajos.document(trabajo_id).get(["entrega"])
        return (doc.to_dict().get("entrega") or {}).get("estado") if doc.exists else None
