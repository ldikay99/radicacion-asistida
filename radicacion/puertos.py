"""Contratos (puertos) entre la lógica y la infraestructura."""
from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum
from typing import NamedTuple, Protocol, runtime_checkable

from radicacion.dominio.modelos import (
    Anexo,
    Caso,
    DatoExtraido,
    EstadoSolicitud,
    EventoAuditoria,
    Fragmento,
    LecturaPagina,
    OrigenDecision,
    RadicadoRelacionado,
    ResultadoRadicacion,
    Solicitud,
)


class TipoIngreso(str, Enum):
    """Cómo entra un mensaje al proceso. El valor es el código estable."""
    NUEVA = "nueva"
    COMPLEMENTO = "complemento"                            # anexos agregados a una solicitud abierta del mismo hilo
    DUPLICADO = "duplicado"                                # mismo contenido, o hilo radicado sin anexos nuevos
    COMPLEMENTO_DE_RADICADO = "complemento_de_radicado"    # anexos nuevos en un hilo ya radicado


@dataclass(frozen=True)
class MensajeEntrada:
    """Referencia liviana a un mensaje pendiente del canal (sin contenido)."""
    id_externo: str
    hilo: str | None = None                # conversación del canal (conversationId)
    recibido_en: datetime | None = None    # llegada al buzón o al canal (receivedDateTime en el correo)
    version: str | None = None             # ETag vigente
    marcas: tuple[str, ...] = ()
    reclamos: int = 0
    reintentos: int = 0
    remitente: str | None = None
    asunto: str | None = None


@dataclass(frozen=True)
class Cierre:
    """Desenlace que se marca en el mensaje. `ingreso=None` significa revisión humana con `motivo`."""
    ingreso: TipoIngreso | None
    solicitud_id: str | None = None
    asociada_a: str | None = None
    numero_radicado: str | None = None
    motivo: str | None = None

    @classmethod
    def revision(cls, motivo: str, solicitud_id: str | None = None) -> Cierre:
        return cls(None, solicitud_id=solicitud_id, motivo=motivo)


class MensajeNoDisponible(LookupError):
    """El mensaje ya no está en la carpeta (movido o eliminado)."""


@runtime_checkable
class FuenteRecepcion(Protocol):
    """Un canal de entrada (correo, formulario web, ...)."""
    def pendientes(self, limite: int = 20) -> Iterator[MensajeEntrada]: ...
    def reclamar(self, mensaje: MensajeEntrada) -> MensajeEntrada | None: ...      # None: otro proceso lo tiene
    def descargar(self, mensaje: MensajeEntrada) -> tuple[Solicitud, dict[str, bytes]]: ...
    def aplazar(self, mensaje: MensajeEntrada, motivo: str) -> bool: ...          # False: pasó a revisión
    def cerrar(self, mensaje: MensajeEntrada, cierre: Cierre) -> str | None: ...  # id final; None si ya no es suyo


class FilaCaso(NamedTuple):
    solicitud: Solicitud
    caso: Caso | None
    escaneada: bool                      # alguna página se leyó de una imagen
    actualizado_en: datetime | None


@runtime_checkable
class LecturaPorLotes(Protocol):
    """Lo que muestra la bandeja y cada caso, de muchas solicitudes en una consulta."""
    al_guardar_caso: Callable[[Caso], None] | None
    def filas_de_casos(self, desde: datetime | None) -> list[FilaCaso]: ...
    def filas_por_id(self, ids: Sequence[str]) -> list[FilaCaso]: ...
    def fragmentos_de(self, ids: Sequence[str]) -> dict[str, list[Fragmento]]: ...


@runtime_checkable
class RegistroReferencias(Protocol):
    """Huellas de recepción (id externo, contenido, hilo) persistidas para deduplicar entre corridas e instancias."""
    def registrar_referencias(self, solicitud_id: str, referencias: Mapping[str, str]) -> dict[str, list[str]]: ...
    def buscar_referencias(self, referencias: Mapping[str, str]) -> dict[str, list[str]]: ...


@runtime_checkable
class RelecturasPendientes(Protocol):
    """Solicitudes con partes de anexos sin leer por tiempo que aún tienen intentos (`Anexo.relectura.pendiente`)."""
    def solicitudes_por_releer(self, limite: int = 20) -> list[str]: ...


@runtime_checkable
class PaginasLeidas(Protocol):
    """Cómo se leyó cada página de los anexos: la última lectura de cada documento y página."""
    def guardar_paginas(self, solicitud_id: str, paginas: list[LecturaPagina]) -> None: ...
    def paginas_leidas(self, solicitud_id: str) -> list[LecturaPagina]: ...


ORIGINAL_NO_DISPONIBLE = "anexo_original_no_disponible"   # el mensaje ya no está en el canal
ORIGINAL_DISTINTO = "anexo_original_distinto"             # el canal devuelve otro contenido (sha256 distinto)
ORIGINALES_NO_DISPONIBLES = frozenset({ORIGINAL_NO_DISPONIBLE, ORIGINAL_DISTINTO})


class OriginalNoDisponible(LookupError):

    def __init__(self, anexo_id: str, motivo: str = ORIGINAL_NO_DISPONIBLE) -> None:
        super().__init__(motivo)
        self.anexo_id = anexo_id
        self.motivo = motivo


class AperturasAgotadas(RuntimeError):
    pass


@runtime_checkable
class RelecturaMensajes(Protocol):
    def releer_mensaje(self, id_externo: str) -> tuple[Solicitud, dict[str, bytes]] | None: ...


@runtime_checkable
class OriginalesAnexos(Protocol):
    def retener(self, solicitud_id: str, contenidos: Iterable[bytes]) -> None: ...
    def obtener(self, solicitud_id: str, anexo: Anexo) -> bytes: ...     # sha256 verificado; si no, OriginalNoDisponible
    def en_uso(self, solicitud_id: str) -> AbstractContextManager[None]: ...
    def descartar(self, solicitud_id: str) -> None: ...


@runtime_checkable
class Embeddings(Protocol):
    modelo: str                                       # nombre y versión del modelo que produce los vectores
    dimension: int
    def vectorizar(self, textos: list[str]) -> list[list[float]]: ...


Caja = tuple[float, float, float, float]          # x0, y0, x1, y1 normalizados a [0, 1], origen arriba a la izquierda


@dataclass(frozen=True)
class PalabraOCR:
    texto: str
    confianza: float
    caja: Caja | None = None


@dataclass(frozen=True)
class LineaOCR:
    texto: str
    confianza: float
    caja: Caja | None = None


@dataclass(frozen=True)
class OpcionesOCR:
    idioma: str = "es"
    calidad_imagen: bool = False                      # pedir puntuación de calidad (más latencia): solo en reintento
    clave: str | None = None                          # sha256 del documento y página: caché y trazabilidad
    modo: str = "pagina"                              # pagina | bloque | linea | palabra | disperso (segmentación)
    caracteres: str | None = None                     # lista blanca (lectura de campos); el motor que no la admite la ignora
    tiempo_maximo_s: float | None = None              # tope de esta llamada (presupuesto restante de la página)
    buscar_giro: bool = True                          # False: el giro de la página ya se buscó en otra lectura
    quiza_de_cabeza: bool = False                     # comparar los dos sentidos en una franja antes de leer la página


@dataclass(frozen=True)
class ResultadoOCR:
    texto: str
    motor: str
    version: str = ""
    palabras: tuple[PalabraOCR, ...] = ()
    lineas: tuple[LineaOCR, ...] = ()
    confianza_media: float | None = None              # ponderada por longitud; None si el motor no la da
    calidad: float | None = None                      # 0 a 1 (imageQualityScores)
    defectos: dict[str, float] = field(default_factory=dict)   # p. ej. {"blurry": 0.8}
    idioma: str | None = None
    giro: int = 0                                     # grados que el motor giró la imagen (cajas de la imagen girada)
    tamano: tuple[int, int] | None = None             # ancho y alto en píxeles de la imagen leída (la girada si hubo giro)


@runtime_checkable
class OCR(Protocol):
    """Reconoce el texto de UNA imagen (PNG, JPEG, TIFF de una página, WEBP...)."""
    def leer_imagen(self, contenido: bytes, mime: str, opciones: OpcionesOCR | None = None) -> ResultadoOCR: ...


@dataclass(frozen=True)
class LecturaRegion:
    texto: str
    legible: bool
    motor: str
    version: str = ""


@runtime_checkable
class LectorRegiones(Protocol):
    """Segunda lectura de un recorte dudoso. Nunca es definitiva: el dato queda para revisión humana."""
    def leer_region(self, contenido: bytes, mime: str) -> LecturaRegion: ...


class FiltroCaso(str, Enum):
    """Filtro adicional de `casos_por_estado`."""
    ADJUNTOS_PENDIENTES = "adjuntos_pendientes"        # radicado con adjuntos sin confirmar
    FORMULARIO_SIN_ENVIAR = "formulario_sin_enviar"    # para el formulario, sin envío confirmado y con el envío vencido


@dataclass(frozen=True)
class PendienteAnalisis:
    """Solicitud lista para P2: `lectura_version` es la versión de lectura que P1 dejó."""
    solicitud_id: str
    lectura_version: int


@runtime_checkable
class BaseConocimiento(Protocol):
    def guardar_solicitud(self, solicitud: Solicitud) -> None: ...
    def obtener_solicitud(self, solicitud_id: str) -> Solicitud | None: ...
    def guardar_fragmentos(self, fragmentos: list[Fragmento]) -> None: ...
    def fragmentos(self, solicitud_id: str) -> list[Fragmento]: ...
    def obtener_fragmento(self, fragmento_id: str, solicitud_id: str | None = None) -> Fragmento | None: ...
    def buscar(self, solicitud_id: str, consulta: str, k: int = 8) -> list[Fragmento]: ...   # híbrida: exacta + palabras + significado
    def guardar_datos(self, solicitud_id: str, datos: list[DatoExtraido]) -> None: ...
    def datos(self, solicitud_id: str) -> list[DatoExtraido]: ...
    def lectura_completa(self, solicitud_id: str) -> bool: ...
    def marcar_lectura_completa(self, solicitud_id: str) -> None: ...
    def marcar_lista(self, solicitud_id: str) -> None: ...
    def marcar_lectura_nueva(self, solicitud_id: str) -> None: ...
    def solicitudes_por_analizar(self, limite: int = 50) -> list[PendienteAnalisis]: ...
    def guardar_caso(self, caso: Caso) -> None: ...
    def obtener_caso(self, solicitud_id: str) -> Caso | None: ...
    def actualizar_caso(self, caso: Caso, version_esperada: int) -> bool: ...
    def casos_por_estado(self, estados: Sequence[EstadoSolicitud], limite: int = 100, *,
                         filtro: FiltroCaso | None = None) -> list[Caso]: ...
    def casos_por_conciliar(self, hasta: datetime, limite: int = 100) -> list[str]: ...


@runtime_checkable
class ProveedorIA(Protocol):
    """Modelo de IA: recibe texto y devuelve texto (JSON)."""
    nombre: str
    def generar(self, instrucciones_sistema: str, contenido_usuario: str) -> str: ...


@dataclass(frozen=True)
class EjemploClasificacion:
    """Radicado histórico parecido a la solicitud."""
    texto: str
    tipo_gestion: str
    subtipo: str | None = None
    tipo_remitente: str | None = None
    similitud: float = 0.0
    fecha: str | None = None
    respuesta: str | None = None


@runtime_checkable
class EjemplosClasificacion(Protocol):
    def parecidos(self, texto: str, k: int) -> list[EjemploClasificacion]: ...


@runtime_checkable
class FormularioValidacion(Protocol):
    """Formulario del radicador en SGDEA, prellenado con el resumen del caso."""
    configurado: bool
    def enviar(self, caso: Caso, solicitud: Solicitud, resumen: dict) -> None: ...


@runtime_checkable
class RadicadosFormularioWeb(Protocol):
    def del_afectado(self, documento: str, momento: datetime,
                     tipo_solicitud: int | None = None) -> list[RadicadoRelacionado]: ...


@runtime_checkable
class SistemaRadicacion(Protocol):
    """Radicación oficial (real: SGDEA). Es el único punto que crea radicados."""
    def radicar(self, caso: Caso, solicitud: Solicitud) -> ResultadoRadicacion: ...


@dataclass(frozen=True)
class ConsultaConciliacion:
    """Lo que se sabe de la solicitud para encontrar su radicado final."""
    solicitud_id: str
    referencia: str                                   # marca en los textos del radicado
    recibido_en: datetime
    numero_radicado: str | None = None
    documento: str | None = None                      # documento del afectado, normalizado según su tipo
    remitente: str | None = None
    anexos: tuple[str, ...] = ()
    senales: Mapping[str, str] = field(default_factory=dict)   # valores distintivos: siniestro, radicado referenciado...
    sugeridos: Mapping[str, str] = field(default_factory=dict)  # valores internos sugeridos, por campo


@dataclass(frozen=True)
class RadicadoExistente:
    """Radicado encontrado en SGDEA, normalizado."""
    numero_radicado: str
    id_sgdea: str | None = None
    expediente: str | None = None
    estado: str | None = None
    radicado_en: datetime | None = None
    radicado_sin_hora: bool = False                   # SGDEA solo informó la fecha: se compara por fecha
    usuario: str | None = None
    textos: tuple[str, ...] = ()                      # descripción, trazabilidad y demás textos libres
    documento: str | None = None
    remitente: str | None = None
    documentos: tuple[str, ...] | None = None
    valores: Mapping[str, str] = field(default_factory=dict)   # campo del esquema → valor final (interno)
    no_comparables: tuple[str, ...] = ()
    origen: OrigenDecision | None = None              # automático o radicador, si la respuesta lo informa


@runtime_checkable
class VerificacionRadicacion(Protocol):
    def radicados_con_marca(self, marca: str, usuario_creador: int, desde: datetime,
                            hasta: datetime) -> list[RadicadoExistente]: ...
    def al_dia_desde(self, momento: datetime) -> bool: ...


@runtime_checkable
class ConciliacionRadicacion(Protocol):
    habilitada: bool
    por_documento: bool
    def consultar(self, consulta: ConsultaConciliacion) -> list[RadicadoExistente]: ...


class BaseConocimientoConciliacion(BaseConocimiento, Protocol):
    """Base de conocimiento con la consulta de radicados ya asociados a casos (la usa la conciliación)."""
    def solicitudes_por_radicado(self, numeros: Sequence[str]) -> dict[str, str]: ...
    def conciliaciones_pendientes_por_documento(self, documento: str, desde: date, hasta: date) -> list[str]: ...


class CandadoNoInicializado(RuntimeError):
    """La tabla de candados no tiene la fila del job (la crea la carga inicial del esquema)."""


@runtime_checkable
class CandadoCorridas(Protocol):
    """Exclusión entre ejecuciones de un mismo job: un candado por job con vencimiento, renovable."""
    def adquirir_candado(self, job: str, corrida_id: str, ttl_s: float) -> bool: ...
    def renovar_candado(self, job: str, corrida_id: str, ttl_s: float) -> bool: ...
    def liberar_candado(self, job: str, corrida_id: str) -> None: ...


class ResultadoVerificacion(str, Enum):
    """Respuesta de un registro público. El valor es el código estable para auditoría y caché."""
    REGISTRADA = "registrada"
    NO_REGISTRADA = "no_registrada"
    NO_DISPONIBLE = "no_disponible"          # caída, mantenimiento, tiempo agotado


VIGENTE = "vigente"
CANCELADA_POR_MUERTE = "cancelada_por_muerte"
NO_VIGENTE = "no_vigente"


@dataclass(frozen=True)
class PersonaVerificada:
    resultado: ResultadoVerificacion
    tipo: str | None = None
    nombres: str | None = None
    apellidos: str | None = None
    fuente: str | None = None               # código de la fuente que respondió
    vigencia: str | None = None

    @property
    def nombre(self) -> str | None:
        return " ".join(p for p in (self.nombres, self.apellidos) if p) or None


EMPRESA_ACTIVA = "activa"


@dataclass(frozen=True)
class EmpresaVerificada:
    """Empresa en un registro público. `estado`: código en minúsculas (`activa`, cancelada, suspendida...)."""
    resultado: ResultadoVerificacion
    razon_social: str | None = None
    estado: str | None = None
    fuente: str | None = None


@runtime_checkable
class VerificadorPersonas(Protocol):
    """Registro público de personas por tipo (código interno) y número."""
    def admite(self, tipo: str) -> bool: ...
    def consultar(self, tipo: str, numero: str) -> PersonaVerificada: ...


@runtime_checkable
class VerificadorEmpresas(Protocol):
    """Registro público de empresas por NIT (sin dígito de verificación). Nunca lanza: una falla es `NO_DISPONIBLE`."""
    def consultar(self, nit: str) -> EmpresaVerificada: ...


@runtime_checkable
class CacheVerificaciones(Protocol):
    """Resultados de registros públicos por huella (HMAC del tipo y el número, nunca el valor en claro)."""
    def leer_verificaciones(self, huellas: Sequence[str], desde: datetime) -> dict[str, dict]: ...
    def guardar_verificaciones(self, registros: Mapping[str, dict]) -> None: ...


@runtime_checkable
class RegistroAuditoria(Protocol):
    """Historial de decisiones: solo agregar, nunca modificar."""
    def registrar(self, evento: EventoAuditoria) -> None: ...
    def eventos(self, solicitud_id: str) -> list[EventoAuditoria]: ...
