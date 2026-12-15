"""Registro de entrada (paso 1 de P1): normaliza lo recibido en una `Solicitud` y guarda los originales."""
from __future__ import annotations

import hashlib
import re
import threading
import unicodedata
from collections.abc import Iterable, Mapping
from datetime import datetime

from radicacion.config import CAMPOS_VOLATILES_FORMULARIO
from radicacion.dominio.modelos import Anexo, Canal, Solicitud
from radicacion.puertos import AlmacenDocumentos
from radicacion.seguridad import detectar_mime
from radicacion.texto import colapsar_espacios

_PREFIJOS_RESPUESTA = re.compile(r"^\s*((re|rv|fw|fwd|res|enc|tr)\s*(\[\d+\])?\s*:\s*)+", re.IGNORECASE)


def normalizar_texto(texto: str | None) -> str:
    """Unicode NFC, saltos de línea uniformes y sin espacios sobrantes al inicio/fin."""
    if not texto:
        return ""
    limpio = unicodedata.normalize("NFC", texto).replace("\r\n", "\n").replace("\r", "\n")
    return limpio.replace("\x00", "").strip()


def normalizar_asunto(asunto: str | None) -> str:
    """Asunto comparable: sin prefijos RE/RV/FW/FWD/RES, en minúsculas y con espacios colapsados."""
    sin_prefijos = _PREFIJOS_RESPUESTA.sub("", normalizar_texto(asunto))
    return colapsar_espacios(sin_prefijos).lower()


def _normalizar_para_clave(texto: str | None) -> str:
    return colapsar_espacios(normalizar_texto(texto)).lower()


def normalizar_solicitud(solicitud: Solicitud) -> Solicitud:
    """Devuelve una copia con texto, remitente y campos normalizados (no altera el original)."""
    campos = {normalizar_texto(k): normalizar_texto(v) for k, v in solicitud.campos.items() if normalizar_texto(k)}
    return solicitud.model_copy(update={
        "remitente": normalizar_texto(solicitud.remitente).lower() or None,
        "asunto": normalizar_texto(solicitud.asunto) or None,
        "cuerpo": normalizar_texto(solicitud.cuerpo),
        "campos": campos,
    })


def crear_solicitud(
    canal: Canal | str,
    *,
    remitente: str | None = None,
    remitente_nombre: str | None = None,
    asunto: str | None = None,
    cuerpo: str = "",
    cuerpo_html: str | None = None,
    campos: Mapping[str, object] | None = None,
    anexos: Iterable[tuple[str, bytes, str | None]] = (),
    id_externo: str | None = None,
    recibido_en: datetime | None = None,
) -> tuple[Solicitud, dict[str, bytes]]:
    """Arma una `Solicitud` desde datos crudos de un canal. anexos."""
    canal_ok = canal if isinstance(canal, Canal) else _canal(canal)
    lista: list[Anexo] = []
    contenidos: dict[str, bytes] = {}
    for nombre, contenido, mime in anexos:
        anexo = Anexo(nombre=nombre or "anexo", tipo_mime_declarado=mime)
        lista.append(anexo)
        contenidos[anexo.id] = contenido
    solicitud = Solicitud(
        canal=canal_ok, remitente=remitente, remitente_nombre=remitente_nombre or None, asunto=asunto, cuerpo=cuerpo or "", cuerpo_html=cuerpo_html,
        campos={str(k): "" if v is None else str(v) for k, v in (campos or {}).items()},
        anexos=lista, id_externo=id_externo, **({"recibido_en": recibido_en} if recibido_en else {}),
    )
    return normalizar_solicitud(solicitud), contenidos


def _canal(valor: str) -> Canal:
    try:
        return Canal(valor.strip().lower())
    except ValueError:
        return Canal.OTRO


def sha256(contenido: bytes) -> str:
    return hashlib.sha256(contenido).hexdigest()


def contenidos_por_id(solicitud: Solicitud, contenidos: Mapping[str, bytes]) -> dict[str, bytes]:
    """Acepta contenidos indexados por id de anexo o por nombre; devuelve siempre id -> bytes."""
    resultado: dict[str, bytes] = {}
    for anexo in solicitud.anexos:
        if anexo.id in contenidos:
            resultado[anexo.id] = contenidos[anexo.id]
        elif anexo.nombre in contenidos:
            resultado[anexo.id] = contenidos[anexo.nombre]
    return resultado


def guardar_anexos(solicitud: Solicitud, contenidos: Mapping[str, bytes], almacen: AlmacenDocumentos) -> Solicitud:
    """Guarda cada anexo original y completa sha256, tamaño, tipo real y ruta en el almacén."""
    anexos: list[Anexo] = []
    for anexo in solicitud.anexos:
        contenido = contenidos.get(anexo.id, b"")
        ruta = almacen.guardar(solicitud.id, anexo.id, contenido)
        anexos.append(anexo.model_copy(update={
            "sha256": sha256(contenido),
            "tamano_bytes": len(contenido),
            "tipo_mime_real": detectar_mime(contenido, anexo.nombre),
            "ruta_almacen": ruta,
        }))
    return solicitud.model_copy(update={"anexos": anexos})


def registrar(solicitud: Solicitud, contenidos: Mapping[str, bytes],
              almacen: AlmacenDocumentos) -> tuple[Solicitud, dict[str, bytes]]:
    """Registro de entrada: normaliza la solicitud y guarda los originales. Devuelve (solicitud, id -> bytes)."""
    normalizada = normalizar_solicitud(solicitud)
    por_id = contenidos_por_id(normalizada, contenidos)
    return guardar_anexos(normalizada, por_id, almacen), por_id


def clave_campo(nombre: str) -> str:
    """Nombre de un campo del formulario comparable: minúsculas."""
    plano = unicodedata.normalize("NFKD", nombre or "").encode("ascii", "ignore").decode().lower()
    return "_".join(p for p in re.findall(r"[a-z0-9]+", plano) if p not in _CONECTORES_CAMPO)


_CONECTORES_CAMPO = frozenset({"de", "del", "el", "la", "y"})


def clave_deduplicacion(solicitud: Solicitud, contenidos: Mapping[str, bytes],
                        volatiles: Iterable[str] = CAMPOS_VOLATILES_FORMULARIO) -> str:
    excluidos = {clave_campo(v) for v in volatiles}
    por_id = contenidos_por_id(solicitud, contenidos)
    hashes = sorted(a.sha256 or sha256(por_id.get(a.id, b"")) for a in solicitud.anexos)
    partes = [
        solicitud.canal.value,
        _normalizar_para_clave(solicitud.remitente),
        normalizar_asunto(solicitud.asunto),
        _normalizar_para_clave(solicitud.cuerpo),
        ",".join(hashes),
    ]
    campos = {k: v for k, v in solicitud.campos.items() if clave_campo(k) not in excluidos}
    if campos:
        partes.append("\x1e".join(f"{_normalizar_para_clave(k)}={_normalizar_para_clave(v)}"
                                  for k, v in sorted(campos.items())))
    return hashlib.sha256("\x1f".join(partes).encode("utf-8")).hexdigest()


CAPA_ID_EXTERNO = "id_externo"
CAPA_CONTENIDO = "contenido"
CAPA_HILO = "hilo"
MAX_ANTERIORES = 5

_ENCABEZADO_CITA = re.compile(
    r"^-{2,}\s*(mensaje original|original message|mensaje reenviado|forwarded message)"
    r"|^\s*(de|from)\s*:.*\n\s*(enviado|sent|fecha|date)\s*:|^\s*(el|on)\b.{0,200}\b(escribió|wrote)\s*:",
    re.IGNORECASE | re.MULTILINE)
_LINEA_CITADA = re.compile(r"^\s*>")


def huella_referencia(capa: str, valor: str) -> str:
    """Huella de una referencia de recepción: no guarda el valor en claro."""
    return hashlib.sha256("\x1f".join((capa, valor)).encode("utf-8")).hexdigest()


def referencias_recepcion(solicitud: Solicitud, contenidos: Mapping[str, bytes], *,
                          hilo: str | None = None, clave: str | None = None) -> dict[str, str]:
    """Huellas por capa: id externo, contenido (clave de deduplicación, `clave` si ya se calculó) e hilo."""
    clave = clave or clave_deduplicacion(solicitud, contenidos)
    referencias = {CAPA_CONTENIDO: huella_referencia(CAPA_CONTENIDO, clave)}
    if solicitud.id_externo:
        referencias[CAPA_ID_EXTERNO] = huella_referencia(CAPA_ID_EXTERNO, solicitud.id_externo)
    if hilo:
        referencias[CAPA_HILO] = huella_referencia(CAPA_HILO, hilo)
    return referencias


def texto_propio(cuerpo: str | None) -> str:
    texto = normalizar_texto(cuerpo)
    corte = _ENCABEZADO_CITA.search(texto)
    antes, despues = (texto[:corte.start()], texto[corte.end():]) if corte else (texto, "")
    propias = [linea for linea in antes.split("\n") if not _LINEA_CITADA.match(linea)]
    siguientes = despues.split("\n")
    if any(_LINEA_CITADA.match(linea) for linea in siguientes):
        propias += [linea for linea in siguientes if linea.strip() and not _LINEA_CITADA.match(linea)]
    return "\n".join(propias).strip()


class IndiceDeduplicacion:
    """Implementa `RegistroReferencias` en memoria (thread-safe). Sirve cuando la base no persiste referencias."""

    def __init__(self) -> None:
        self._por_huella: dict[str, list[str]] = {}
        self._lock = threading.Lock()

    def registrar(self, clave: str, solicitud_id: str) -> str | None:
        """Registra la clave. Si ya existía, devuelve el id de la solicitud original (es duplicado)."""
        anteriores = self.registrar_referencias(solicitud_id, {CAPA_CONTENIDO: clave}).get(CAPA_CONTENIDO)
        return anteriores[0] if anteriores else None

    def registrar_referencias(self, solicitud_id: str, referencias: Mapping[str, str]) -> dict[str, list[str]]:
        resultado: dict[str, list[str]] = {}
        with self._lock:
            for capa, huella in referencias.items():
                lista = self._por_huella.setdefault(huella, [])
                if solicitud_id not in lista:
                    lista.append(solicitud_id)
                anteriores = lista[:lista.index(solicitud_id)][:MAX_ANTERIORES]
                if anteriores:
                    resultado[capa] = anteriores
        return resultado

    def buscar_referencias(self, referencias: Mapping[str, str]) -> dict[str, list[str]]:
        with self._lock:
            return {capa: list(self._por_huella[h][:MAX_ANTERIORES])
                    for capa, h in referencias.items() if self._por_huella.get(h)}
