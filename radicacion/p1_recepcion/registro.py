from __future__ import annotations

import hashlib
import re
import threading
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta

from radicacion.campos.contacto import es_dominio_propio
from radicacion.campos.reenvios import remitente_confiable, traslado
from radicacion.config import CAMPOS_VOLATILES_FORMULARIO
from radicacion.dominio.modelos import Anexo, AutenticacionRemitente, Canal, Solicitud
from radicacion.puertos import AlmacenDocumentos
from radicacion.seguridad import detectar_mime
from radicacion.texto import colapsar_espacios, plegar

_PREFIJOS_RESPUESTA = re.compile(r"^\s*((re|rv|fw|fwd|res|enc|tr)\s*(\[\d+\])?\s*:\s*)+", re.IGNORECASE)


def normalizar_texto(texto: str | None) -> str:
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
    cuerpo_texto_plano: str | None = None,
    respuesta_automatica: str | None = None,
    campos: Mapping[str, object] | None = None,
    anexos: Iterable[tuple[str, bytes, str | None]] = (),
    id_externo: str | None = None,
    recibido_en: datetime | None = None,
    enviado_en: datetime | None = None,
    autenticacion_remitente: AutenticacionRemitente | None = None,
) -> tuple[Solicitud, dict[str, bytes]]:
    canal_ok = canal if isinstance(canal, Canal) else _canal(canal)
    lista: list[Anexo] = []
    contenidos: dict[str, bytes] = {}
    for nombre, contenido, mime in anexos:
        anexo = Anexo(nombre=nombre or "anexo", tipo_mime_declarado=mime)
        lista.append(anexo)
        contenidos[anexo.id] = contenido
    solicitud = Solicitud(
        canal=canal_ok, remitente=remitente, remitente_nombre=remitente_nombre or None, asunto=asunto, cuerpo=cuerpo or "", cuerpo_html=cuerpo_html,
        cuerpo_texto_plano=cuerpo_texto_plano, respuesta_automatica=respuesta_automatica,
        campos={str(k): "" if v is None else str(v) for k, v in (campos or {}).items()},
        anexos=lista, id_externo=id_externo, enviado_en=enviado_en, autenticacion_remitente=autenticacion_remitente,
        **({"recibido_en": recibido_en} if recibido_en else {}),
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
                          hilo: str | None = None, clave: str | None = None,
                          traslado: str | None = None) -> dict[str, str]:
    clave = clave or clave_deduplicacion(solicitud, contenidos)
    referencias = {CAPA_CONTENIDO: huella_referencia(CAPA_CONTENIDO, clave)}
    if solicitud.id_externo:
        referencias[CAPA_ID_EXTERNO] = huella_referencia(CAPA_ID_EXTERNO, solicitud.id_externo)
    if hilo:
        referencias[CAPA_HILO] = huella_referencia(CAPA_HILO, hilo)
    if traslado:
        referencias[CAPA_TRASLADO] = traslado
    return referencias


CAPA_TRASLADO = "traslado"


@dataclass(frozen=True)
class Original:
    remitente: str
    asunto: str
    fecha: datetime
    reenvio: str | None = None
    otra_lectura: datetime | None = None

    @property
    def lecturas(self) -> tuple[datetime, ...]:
        return (self.fecha,) if self.otra_lectura is None else (self.fecha, self.otra_lectura)


def original_de(solicitud: Solicitud) -> Original | None:
    if solicitud.canal != Canal.CORREO or not solicitud.remitente:
        return None
    # Un remitente que el servidor de correo no pudo probar no asocia su mensaje al caso de otro.
    if not remitente_confiable(solicitud.remitente, solicitud.autenticacion_remitente):
        return None
    t = traslado(solicitud.remitente, solicitud.asunto, solicitud.cuerpo)
    if t is not None:
        return Original(t.remitente, normalizar_asunto(t.asunto), t.fecha, t.origen, t.otra_lectura) \
            if t.fecha else None
    if es_dominio_propio(solicitud.remitente):
        return None
    return Original(solicitud.remitente.lower(), normalizar_asunto(solicitud.asunto),
                    solicitud.enviado_en or solicitud.recibido_en)


def mismo_original(a: Original, b: Original, tolerancia: timedelta) -> bool:
    return (a.reenvio is not None or b.reenvio is not None) and (a.remitente, a.asunto) == (b.remitente, b.asunto) \
        and any(abs(x - y) <= tolerancia for x in a.lecturas for y in b.lecturas)


_PALABRA = re.compile(r"[a-z0-9]{3,}")
# Medido en el buzón: el original y su reenvío comparten ≥ 0,96 de las palabras del más corto.
_TEXTO_COMUN = 0.8


def documentos(solicitud: Solicitud, contenidos: Mapping[str, bytes] | None = None) -> frozenset[str]:
    # Sin imágenes: firmas y logos se repiten entre correos distintos del mismo remitente.
    huellas = set()
    for a in solicitud.anexos:
        mime = (a.tipo_mime_real or a.tipo_mime_declarado or "").lower()
        if mime.startswith("image/"):
            continue
        huella = a.sha256 or (sha256(contenidos[a.id]) if contenidos and a.id in contenidos else None)
        if huella:
            huellas.add(huella)
    return frozenset(huellas)


def mismo_contenido(a: Solicitud, documentos_a: frozenset[str], b: Solicitud, documentos_b: frozenset[str]) -> bool:
    if documentos_a and documentos_b:
        return bool(documentos_a & documentos_b)
    corto, largo = sorted((set(_PALABRA.findall(plegar(a.cuerpo or ""))), set(_PALABRA.findall(plegar(b.cuerpo or "")))),
                          key=len)
    return bool(corto) and len(corto & largo) >= _TEXTO_COMUN * len(corto)


def huellas_traslado(original: Original, tolerancia: timedelta, antes: timedelta = timedelta(0)) -> list[str]:
    paso = max(tolerancia.total_seconds(), 60.0)
    tramos: dict[int, None] = {}
    for fecha in original.lecturas:
        tramo = int(fecha.timestamp() // paso)
        previos = range(tramo - 2, int((fecha - antes).timestamp() // paso) - 1, -1)
        tramos.update(dict.fromkeys((tramo, tramo - 1, tramo + 1, *previos)))
    return [huella_referencia(CAPA_TRASLADO, "\x1f".join((original.remitente, original.asunto, str(t))))
            for t in tramos]


def original_reclasificado(solicitud: Solicitud) -> Original | None:
    origen = solicitud.reclasificacion
    if origen is None or not origen.correo_original or not origen.asunto_original or origen.fecha_pqrd is None:
        return None
    return Original(origen.correo_original.lower(), normalizar_asunto(origen.asunto_original), origen.fecha_pqrd)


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
