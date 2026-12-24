"""API del servicio: recibir solicitudes, seguir su avance en vivo, reprocesarlas y entregar el resultado."""
import asyncio
import hashlib
import hmac
import json
import logging
import re
import threading
import time
from collections.abc import AsyncIterator, Collection, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError, field_validator
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from radicacion.adaptadores.originales import aperturas_de
from radicacion.config import Config
from radicacion.dominio.modelos import Canal
from radicacion.puertos import AperturasAgotadas
from radicacion.servicio.almacenamiento import Almacenamiento, construir_almacenamiento
from radicacion.servicio.casos import CASO, REPLICA, Casos, del_flujo
from radicacion.servicio.entregas import Entregas, destino_publico, validar_destinos
from radicacion.servicio.gestor import Gestor
from radicacion.servicio.identidad_sgdea import (
    CACHE_S,
    RECIENTE_S,
    SISTEMA,
    Identidad,
    IdentidadSgdea,
    MsAuthEnPausa,
    MsAuthNoDisponible,
    TokenDescartado,
    TokenNoValido,
    actor_de,
    es_token,
    se_descarta,
)
from radicacion.servicio.procesador import Procesador, SolicitudSinProcesar
from radicacion.servicio.salud import OK, Salud
from radicacion.servicio.solicitudes import SolicitudInvalida, Solicitudes
from radicacion.servicio.trabajos import Estado, Prioridad, SolicitudRecibida, Trabajo
from radicacion.transversal import avance
from radicacion.transversal.cupos import Cupos, Turno

log = logging.getLogger(__name__)

PAUSA_EVENTOS_S = 0.25
SENAL_DE_VIDA_S = 15.0
REVISAR_PURGA_S = 3600.0
LARGO_LLAVE = 32
ENVIOS_POR_MINUTO = 300
CONSULTAS_POR_MINUTO = 3000
SEGUIMIENTOS_A_LA_VEZ = 20
SEGUIMIENTOS_EN_TOTAL = 100
SEGUIMIENTO_SIN_ABRIR_S = 60.0
CLAVES_INVALIDAS_POR_MINUTO = 10
SESIONES_RECHAZADAS_POR_MINUTO = 300
SESIONES_NUEVAS_CON_RECHAZOS = 60
APERTURAS_A_LA_VEZ = 2
ESPERA_APERTURA_S = 5.0
MAXIMO_OPERACION = 256 * 1024
ESPERA_CUERPO_S = 30.0
TOPE_CUERPO_S = 300.0
_HUELLA = re.compile(r"[0-9a-f]{64}")
_PERSONA = re.compile(r"[\w.@+-]{1,120}")
_CON_ARCHIVOS = "/v1/solicitudes"
_SIN_CUERPO = ("GET", "HEAD", "OPTIONS")
_MUCHOS_INTENTOS = "demasiados intentos con claves inválidas"
_MUY_GRANDE = "la solicitud supera el tamaño máximo"
_MUY_LENTA = "la solicitud tardó demasiado en llegar"
MUCHAS_APERTURAS = "Demasiadas aperturas de documentos, intente en un momento"
_CABECERAS = ((b"x-content-type-options", b"nosniff"), (b"cache-control", b"no-store"), (b"referrer-policy", b"no-referrer"),
              (b"x-frame-options", b"DENY"), (b"content-security-policy", b"default-src 'none'; frame-ancestors 'none'"))
_TRANSPORTE_SEGURO = (b"strict-transport-security", b"max-age=31536000; includeSubDomains")


SOLICITUDES, LEER, PROCESAR, CERRAR, RADICAR, INTERRUPTORES = (
    "solicitudes", "casos.leer", "casos.procesar", "casos.cerrar", "casos.radicar", "interruptores")
PERMISOS = (SOLICITUDES, LEER, PROCESAR, CERRAR, RADICAR, INTERRUPTORES)
PERMISOS_POR_DEFECTO = (SOLICITUDES,)
PERMISOS_DE_PERSONA = frozenset(PERMISOS) - {SOLICITUDES}
_DECIDEN = frozenset({PROCESAR, CERRAR, RADICAR, INTERRUPTORES})

# Los canales internos los asigna el propio sistema; quien llama no puede declararlos.
_CANALES_EXTERNOS = frozenset({Canal.CORREO, Canal.FORMULARIO_WEB, Canal.VENTANILLA, Canal.OTRO})


class ServicioMalConfigurado(RuntimeError):
    pass


class DatosSolicitud(BaseModel):
    """Una solicitud que no llega como correo: formulario, ventanilla u otro sistema."""
    model_config = ConfigDict(extra="forbid")
    canal: Canal = Canal.OTRO
    remitente: str | None = Field(default=None, max_length=320)
    asunto: str | None = Field(default=None, max_length=1000)
    cuerpo: str = Field(default="", max_length=2_000_000)
    campos: dict[str, str] = Field(default_factory=dict, max_length=200)
    recibido_en: AwareDatetime | None = None

    @field_validator("canal")
    @classmethod
    def _canal_externo(cls, canal: Canal) -> Canal:
        if canal not in _CANALES_EXTERNOS:
            raise ValueError("canal no admitido")
        return canal


class EstadoTrabajo(BaseModel):
    trabajo: str
    solicitud: str
    estado: Estado
    antes: int = Field(description="Trabajos que van antes en el turno")
    intentos: int
    creado_en: float
    iniciado_en: float | None
    terminado_en: float | None
    error: str | None
    entrega: str | None = Field(default=None, description="pendiente, entregada o agotada, si se pidió un destino")


class Recibida(EstadoTrabajo):
    nuevo: bool = Field(description="False: el mismo contenido ya estaba en proceso o procesado, no se repite")


class PedidoReproceso(BaseModel):
    model_config = ConfigDict(extra="forbid")
    despues_de: str = Field(max_length=40, description="Último trabajo que conoce quien lo pide. Si ya hay uno "
                            "posterior, se devuelve ese")


class Servicio:
    """Une el registro de trabajos, el procesamiento y las entregas en una carpeta de trabajo."""

    def __init__(self, cfg: Config, *, http: Any = None, procesador: Any = None,
                 almacenamiento: Almacenamiento | None = None, flujo: Any = None) -> None:
        local = cfg.ambiente == "local"
        self.claves = cfg.servicio_claves
        if any(not _HUELLA.fullmatch(h) for h in self.claves.values()):
            raise ServicioMalConfigurado("RAD_SERVICIO_CLAVES lleva el sha256 de cada clave, no la clave")
        if SISTEMA in self.claves:
            raise ServicioMalConfigurado(f"RAD_SERVICIO_CLAVES no admite un sistema llamado {SISTEMA}: es el de las personas")
        if self.claves and set(cfg.servicio_permisos) - set(self.claves) or \
                any(set(p) - set(PERMISOS) for p in cfg.servicio_permisos.values()):
            raise ServicioMalConfigurado(f"RAD_SERVICIO_PERMISOS: cada sistema de RAD_SERVICIO_CLAVES con permisos "
                                         f"de {', '.join(PERMISOS)}")
        self.permisos = {n: frozenset(cfg.servicio_permisos.get(n, PERMISOS_POR_DEFECTO)) for n in self.claves}
        if self.claves and set(cfg.servicio_personas) - set(self.claves) or any(
                not p or any(not _PERSONA.fullmatch(x) for x in p) for p in cfg.servicio_personas.values()):
            raise ServicioMalConfigurado("RAD_SERVICIO_PERSONAS: cada sistema de RAD_SERVICIO_CLAVES con al menos una "
                                         "persona de hasta 120 letras, dígitos o . @ + - _")
        self.personas = {n: frozenset(x.casefold() for x in p) for n, p in cfg.servicio_personas.items()}
        for nombre in sorted(n for n, p in self.permisos.items() if p & _DECIDEN and n not in self.personas):
            log.warning("el sistema %s decide sobre casos y no tiene personas en RAD_SERVICIO_PERSONAS: la persona de "
                        "cada operación es la que el sistema declare", nombre)
        llave = cfg.servicio_llave_firma.get_secret_value().encode() if cfg.servicio_llave_firma else b""
        self.destinos = validar_destinos(cfg.servicio_destinos, local=local)
        if self.destinos and len(llave) < LARGO_LLAVE:
            raise ServicioMalConfigurado("RAD_SERVICIO_LLAVE_FIRMA debe tener al menos 32 caracteres")
        if cfg.servicio_registro == "firestore" and not local and not (cfg.proyecto_gcp and cfg.servicio_bucket):
            raise ServicioMalConfigurado("con RAD_SERVICIO_REGISTRO=firestore son obligatorias RAD_PROYECTO_GCP y "
                                         "RAD_SERVICIO_BUCKET")
        if not local:
            from radicacion.app.contenedor import exigir_servicio
            exigir_servicio(cfg)
            if not self.claves and not cfg.ms_auth_url:
                raise ServicioMalConfigurado("falta RAD_MS_AUTH_URL o RAD_SERVICIO_CLAVES: sin ellas la API queda abierta")
        self.sgdea = IdentidadSgdea(cfg.ms_auth_url) if cfg.ms_auth_url else None
        self.cfg = cfg
        carpeta = Path(cfg.dir_datos) / "servicio"
        guarda = almacenamiento or construir_almacenamiento(cfg, carpeta)
        self.registro = guarda.trabajos
        self.solicitudes = Solicitudes(guarda.solicitudes, guarda.archivos)
        self.procesador = procesador or Procesador(cfg, self.solicitudes, guarda.archivos, carpeta)
        self.cupos = Cupos(cfg.casos_a_la_vez)
        if flujo is None and cfg.flujo:
            from radicacion.servicio.flujo import Flujo
            flujo = Flujo(cfg, cupos=self.cupos, al_observar=lambda nombre, bien: self.salud.anotar(nombre, bien),
                          al_tocar_pendientes=self.pedir_replicas)
        self.flujo = flujo
        self.casos = Casos(flujo, guarda.archivos) if flujo is not None else None
        self.salud = Salud({"registro": lambda: self.registro.trabajo(""), **self._comprobaciones()})
        self.apagando = threading.Event()
        self.gestor = Gestor(self.registro, self._atender, personas=cfg.casos_a_la_vez, fondo=cfg.casos_a_la_vez,
                             publicar=self._publicar, pausa_lote_s=guarda.pausa_avance_s)
        self._entregas = guarda.entregas
        self.entregas = Entregas(guarda.entregas, self.destinos, llave, self.contenido_de_entrega, http=http,
                                 comprobar=None if local else destino_publico)
        self._fin = threading.Event()
        self.seguimientos = Seguimientos()
        self.aperturas = Aperturas(cfg.servicio_aperturas_por_minuto, cfg.servicio_aperturas_en_total)

    def _comprobaciones(self) -> dict[str, Any]:
        if self.flujo is None:
            return {}
        p1, p2 = self.flujo.p1, self.flujo.p2
        comprobar_ia = getattr(p2.ia, "comprobar", None) or (lambda: None)
        return {"buzon": p1.fuente.comprobar, "base_conocimiento": lambda: p2.kb.obtener_caso("comprobacion"),
                "ia": comprobar_ia}

    def iniciar(self) -> None:
        if self.destinos:
            self.entregas.iniciar()
        threading.Thread(target=self._purgar_cada_tanto, name="purga", daemon=True).start()
        if self.flujo is not None:
            self.flujo.iniciar()

    def interrumpir(self) -> None:
        self.apagando.set()
        self.gestor.interrumpir()
        if self.flujo is not None:
            self.flujo.interrumpir()

    def detener(self) -> None:
        self.apagando.set()
        self._fin.set()
        if self.flujo is not None:
            self.flujo.detener()
        self.entregas.detener()
        self.gestor.detener()

    def vivo(self) -> bool:
        self.registro.trabajo("")
        return not self.apagando.is_set() and (
            self.flujo is None or all(c.vivo and not c.atascado for c in self.flujo.ciclos))

    def listo(self) -> dict[str, Any]:
        componentes = self.salud.estado()
        tareas = {c.nombre: {"estado": "atascada" if c.atascado else "con_turno" if c.con_turno else
                             "en_espera" if c.vivo else "detenida",
                             "fallando": c.fallando, "ultima_vuelta": c.ultima_vuelta, "ultima_falla": c.ultima_falla}
                  for c in self.flujo.ciclos} if self.flujo is not None else {}
        bien = all(v == OK for v in componentes.values()) and not self.apagando.is_set() and \
            all(t["estado"] not in ("detenida", "atascada") and not t["fallando"] for t in tareas.values())
        return {"estado": "listo" if bien else "no_listo", "componentes": componentes, "tareas": tareas}

    def pedir_flujo(self, clave: str, prioridad: Prioridad = Prioridad.PERSONA,
                    despues_de: str | None = None) -> tuple[Trabajo, bool]:
        return self.gestor.solicitar(clave, hashlib.sha256(clave.encode()).hexdigest(), prioridad,
                                     despues_de=despues_de)

    def pedir_replicas(self, prioridad: Prioridad = Prioridad.FONDO) -> dict[str, tuple[Trabajo, bool]]:
        pedidos = {}
        for nombre in self.casos.consultas if self.casos is not None else ():
            clave = f"replica:{nombre}"
            ultimo = self.registro.ultimo(clave)
            pedidos[nombre] = self.pedir_flujo(clave, prioridad, ultimo.id if ultimo and not ultimo.activo else None)
        return pedidos

    def _atender(self, trabajo: Trabajo) -> None:
        if trabajo.clave.startswith(REPLICA):
            self._atender_ya(trabajo)
            return
        turno = Turno.PERSONA if trabajo.prioridad == Prioridad.PERSONA else Turno.LECTURA
        with self.cupos.ocupar(turno, avance.seguir):
            self._atender_ya(trabajo)

    def _atender_ya(self, trabajo: Trabajo) -> None:
        if not del_flujo(trabajo.clave):
            self.procesador.atender(trabajo)
        elif self.casos is None:
            raise SolicitudSinProcesar("flujo_apagado")
        else:
            self.casos.atender(trabajo)

    def _publicar(self, trabajo: Trabajo) -> None:
        (self.casos if del_flujo(trabajo.clave) else self.procesador).publicar(trabajo)

    def resultado(self, trabajo: Trabajo) -> dict[str, Any] | None:
        if del_flujo(trabajo.clave):
            return self.casos.resultado(trabajo) if self.casos is not None else None
        return self.procesador.resultado(trabajo)

    def purgar(self) -> None:
        antes_de = time.time() - self.cfg.servicio_retencion_dias * 86400
        for trabajo_id in self.registro.purgar(antes_de):
            self.procesador.olvidar(trabajo_id)
        self.solicitudes.purgar(antes_de, lambda s: self.registro.ultimo(s) is not None)
        self.procesador.limpiar(lambda t: (x := self.registro.trabajo(t)) is not None and x.activo)

    def _purgar_cada_tanto(self) -> None:
        while not self._fin.is_set():
            try:
                self.purgar()
            except Exception as error:
                log.error("purga interrumpida error=%s", type(error).__name__)
            self._fin.wait(REVISAR_PURGA_S)

    def estado(self, trabajo: Trabajo) -> dict[str, Any]:
        return {"trabajo": trabajo.id, "solicitud": trabajo.clave, "estado": trabajo.estado,
                "antes": self.registro.antes(trabajo.id), "intentos": trabajo.intentos, "creado_en": trabajo.creado_en,
                "iniciado_en": trabajo.iniciado_en, "terminado_en": trabajo.terminado_en, "error": trabajo.error,
                "entrega": self._entregas.estado(trabajo.id)}

    def contenido_de_entrega(self, trabajo_id: str) -> dict[str, Any] | None:
        trabajo = self.registro.trabajo(trabajo_id)
        if trabajo is None:
            return None
        resultado = self.resultado(trabajo)
        if trabajo.estado == Estado.TERMINADO and resultado is None:
            return None
        return {"trabajo": trabajo.id, "solicitud": trabajo.clave, "estado": trabajo.estado.value,
                "error": trabajo.error, "resultado": resultado}


class Limite:

    def __init__(self, por_minuto: int, reloj: Any = time.monotonic) -> None:
        self._por_minuto, self._reloj = por_minuto, reloj
        self._ventanas: dict[str, tuple[float, int]] = {}
        self._candado = threading.Lock()

    def pasa(self, quien: str) -> bool:
        with self._candado:
            ahora = self._reloj()
            desde, cuenta = self._ventanas.get(quien, (ahora, 0))
            if ahora - desde >= 60:
                desde, cuenta = ahora, 0
            self._ventanas[quien] = (desde, cuenta + 1)
            return cuenta < self._por_minuto


class Aperturas:

    def __init__(self, por_minuto: int, en_total: int, reloj: Any = time.monotonic) -> None:
        self._sistema, self._total = Limite(por_minuto, reloj), Limite(en_total, reloj)
        # Graph admite pocas peticiones a la vez por buzón: la recepción conserva las demás.
        self._a_la_vez = threading.BoundedSemaphore(APERTURAS_A_LA_VEZ)

    @contextmanager
    def abrir(self, quien: str) -> Iterator[None]:
        if not self._sistema.pasa(quien) or not self._total.pasa(""):
            raise AperturasAgotadas(quien)
        if not self._a_la_vez.acquire(timeout=ESPERA_APERTURA_S):
            raise AperturasAgotadas(quien)
        try:
            yield
        finally:
            self._a_la_vez.release()


class Seguimientos:

    def __init__(self, reloj: Any = time.monotonic) -> None:
        self._reloj = reloj
        self._abiertos: dict[object, tuple[str, float | None]] = {}
        self._candado = threading.Lock()

    def tomar(self, quien: str) -> object | None:
        with self._candado:
            ahora = self._reloj()
            # Un cupo reservado cuya respuesta nunca empezó (el cliente se fue antes) no queda tomado para siempre.
            for cupo, (_, reservado) in list(self._abiertos.items()):
                if reservado is not None and ahora - reservado >= SEGUIMIENTO_SIN_ABRIR_S:
                    del self._abiertos[cupo]
            propios = sum(1 for sistema, _ in self._abiertos.values() if sistema == quien)
            if propios >= SEGUIMIENTOS_A_LA_VEZ or len(self._abiertos) >= SEGUIMIENTOS_EN_TOTAL:
                return None
            cupo = object()
            self._abiertos[cupo] = (quien, ahora)
            return cupo

    def abrir(self, cupo: object) -> None:
        with self._candado:
            if cupo in self._abiertos:
                self._abiertos[cupo] = (self._abiertos[cupo][0], None)

    def soltar(self, cupo: object) -> None:
        with self._candado:
            self._abiertos.pop(cupo, None)

    def abiertos(self, quien: str | None = None) -> int:
        with self._candado:
            return sum(1 for sistema, _ in self._abiertos.values() if quien is None or sistema == quien)


class Intentos:

    def __init__(self, por_minuto: int, reloj: Any = time.monotonic, maximo_origenes: int = 10_000) -> None:
        self._por_minuto, self._reloj, self._maximo = por_minuto, reloj, maximo_origenes
        self._fallos: dict[str, tuple[float, int]] = {}
        self._candado = threading.Lock()

    def admite(self, origen: str) -> bool:
        with self._candado:
            desde, cuenta = self._fallos.get(origen, (0.0, 0))
            if self._reloj() - desde >= 60:
                self._fallos.pop(origen, None)
                return True
            return cuenta < self._por_minuto

    def fallo(self, origen: str) -> bool:
        with self._candado:
            ahora = self._reloj()
            if len(self._fallos) >= self._maximo:
                self._fallos = {o: v for o, v in self._fallos.items() if ahora - v[0] < 60}
            desde, cuenta = self._fallos.get(origen, (ahora, 0))
            if ahora - desde >= 60:
                desde, cuenta = ahora, 0
            self._fallos[origen] = (desde, cuenta + 1)
            return cuenta + 1 == self._por_minuto


def origen_de(scope: Scope, saltos: int) -> str:
    # Tras un proxy de confianza, quien llama es la dirección que ese proxy agregó al final; lo anterior lo escribe el cliente.
    if saltos > 0:
        reenviado = dict(scope["headers"]).get(b"x-forwarded-for", b"").decode("latin-1")
        partes = [p.strip() for p in reenviado.split(",") if p.strip()]
        if len(partes) >= saltos:
            return partes[-saltos][:64]
    cliente = scope.get("client")
    return str(cliente[0]) if cliente else ""


class Cabeceras:

    def __init__(self, app: ASGIApp, fijas: tuple[tuple[bytes, bytes], ...]) -> None:
        self._app, self._fijas = app, fijas

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        async def enviar(mensaje: Message) -> None:
            if mensaje["type"] == "http.response.start":
                puestas = {nombre.lower() for nombre, _ in mensaje.get("headers", [])}
                # La descripción interactiva (solo en local) carga su propia página.
                mensaje = {**mensaje, "headers": [*mensaje.get("headers", []), *(
                    (n, v) for n, v in self._fijas if n not in puestas
                    and not (n == b"content-security-policy" and scope["path"] == "/docs"))]}
            await send(mensaje)
        await self._app(scope, receive, enviar)


class MismoOrigen:

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and (scope["method"] not in ("GET", "HEAD") or scope["path"].startswith("/v1/")):
            cabeceras = dict(scope["headers"])
            sitio, origen = cabeceras.get(b"sec-fetch-site"), cabeceras.get(b"origin")
            ajeno = origen is not None and origen.split(b"://", 1)[-1] != cabeceras.get(b"host", b"")
            if sitio not in (None, b"same-origin", b"none") or ajeno:
                await JSONResponse({"detail": "solo desde la propia pantalla"}, 403)(scope, receive, send)
                return
        await self._app(scope, receive, send)


class LimiteDeTamano:

    def __init__(self, app: ASGIApp, maximo: int, admitir: Any = None) -> None:
        self._app, self._maximo_archivos, self._admitir = app, maximo, admitir

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        metodo, ruta = scope.get("method", "POST"), scope.get("path", "")
        con_cuerpo = metodo not in _SIN_CUERPO
        # El cuerpo se lee antes de resolver la clave en la ruta: sin clave válida no se recibe ni un byte.
        rechazo = await asyncio.to_thread(self._admitir, scope) if con_cuerpo and self._admitir is not None else None
        if rechazo is not None:
            await rechazo(scope, receive, send)
            return
        con_archivos = metodo == "POST" and ruta.rstrip("/") == _CON_ARCHIVOS
        maximo = self._maximo_archivos if con_archivos else min(MAXIMO_OPERACION, self._maximo_archivos)
        declarado = dict(scope["headers"]).get(b"content-length", b"0")
        if not declarado.isdigit() or int(declarado) > maximo:
            await JSONResponse({"detail": _MUY_GRANDE}, 413)(scope, receive, send)
            return
        recibido, completo, limite = 0, False, time.monotonic() + TOPE_CUERPO_S

        async def contar() -> Message:
            nonlocal recibido, completo
            if completo:
                return await receive()
            try:
                mensaje = await asyncio.wait_for(receive(), max(0.0, min(ESPERA_CUERPO_S, limite - time.monotonic())))
            except TimeoutError:
                raise HTTPException(408, _MUY_LENTA) from None
            recibido += len(mensaje.get("body", b""))
            if recibido > maximo:
                raise HTTPException(413, _MUY_GRANDE)
            completo = mensaje["type"] != "http.request" or not mensaje.get("more_body", False)
            return mensaje
        await self._app(scope, contar, send)


def crear_api(cfg: Config, servicio: Servicio | None = None) -> FastAPI:
    servicio = servicio or Servicio(cfg)

    @asynccontextmanager
    async def ciclo(_: FastAPI) -> AsyncIterator[None]:
        servicio.iniciar()
        yield
        await asyncio.to_thread(servicio.detener)

    local = cfg.ambiente == "local"
    api = FastAPI(title="Radicación asistida", version="1", lifespan=ciclo, docs_url="/docs" if local else None,
                  redoc_url=None, openapi_url="/openapi.json" if local else None,
                  description="Recibe solicitudes, las lee y analiza, y entrega una propuesta.")
    intentos, saltos = Intentos(CLAVES_INVALIDAS_POR_MINUTO), 0 if local else cfg.servicio_saltos_proxy
    sesiones, nuevas = Intentos(SESIONES_RECHAZADAS_POR_MINUTO), Limite(SESIONES_NUEVAS_CON_RECHAZOS)

    def identificar(autorizacion: str, origen: str, maximo_s: float = CACHE_S) -> str:
        sgdea = servicio.sgdea
        if not servicio.claves and sgdea is None:
            return "local"
        esquema, _, credencial = autorizacion.partition(" ")
        credencial = credencial.strip() if esquema.lower() == "bearer" else ""
        if sgdea is not None and es_token(credencial):
            # Toda una oficina sale por la misma IP: los rechazos de uno le bajan el cupo al origen, no lo bloquean.
            if not (se_descarta(credencial) or sgdea.conocida(credencial) or sesiones.admite(origen)
                    or nuevas.pasa(origen)):
                raise HTTPException(429, "demasiadas sesiones no válidas", headers={"Retry-After": "60"})
            try:
                return sgdea.de(credencial, maximo_s)
            except TokenNoValido as error:
                if not isinstance(error, TokenDescartado) and sesiones.fallo(origen):
                    log.warning("origen con cupo reducido un minuto por sesiones que ms-auth rechaza origen=%s", origen)
                raise HTTPException(401, "la sesión del SGDEA no es válida",
                                    headers={"WWW-Authenticate": "Bearer"}) from None
            except MsAuthNoDisponible as error:
                if not isinstance(error, MsAuthEnPausa) and not sgdea.conocida(credencial):
                    sesiones.fallo(origen)
                if rechazos.pasa("ms-auth"):
                    log.error("ms-auth no comprobó una sesión error=%s", error)
                raise HTTPException(503, "no se pudo comprobar la sesión", headers={"Retry-After": "5"}) from None
        if not intentos.admite(origen):
            raise HTTPException(429, _MUCHOS_INTENTOS, headers={"Retry-After": "60"})
        huella = hashlib.sha256(credencial.encode()).hexdigest() if credencial else ""
        propios = [nombre for nombre, esperada in servicio.claves.items() if hmac.compare_digest(huella, esperada)]
        if not propios:
            if intentos.fallo(origen):
                log.warning("origen detenido un minuto por intentos con claves inválidas origen=%s", origen)
            elif rechazos.pasa(""):
                log.warning("petición con una clave que no es de ningún sistema")
            raise HTTPException(401, "clave inválida", headers={"WWW-Authenticate": "Bearer"})
        return propios[0]

    def admitir(scope: Scope) -> JSONResponse | None:
        if not scope["path"].startswith("/v1/"):
            return None
        try:
            scope["rad.quien"] = identificar(dict(scope["headers"]).get(b"authorization", b"").decode("latin-1"),
                                             origen_de(scope, saltos), RECIENTE_S)
        except HTTPException as error:
            return JSONResponse({"detail": error.detail}, error.status_code, headers=error.headers)
        return None

    api.add_middleware(LimiteDeTamano, maximo=cfg.tamano_maximo_total_mb * 1024 * 1024, admitir=admitir)
    api.add_middleware(MismoOrigen)
    api.add_middleware(Cabeceras, fijas=_CABECERAS if local else (*_CABECERAS, _TRANSPORTE_SEGURO))

    @api.exception_handler(Exception)
    async def falla(_: Request, __: Exception) -> JSONResponse:
        return JSONResponse({"detail": "error interno"}, 500)

    @api.exception_handler(AperturasAgotadas)
    async def sin_cupo(_: Request, __: AperturasAgotadas) -> JSONResponse:
        return JSONResponse({"detail": MUCHAS_APERTURAS}, 429, headers={"Retry-After": "60"})

    @api.exception_handler(RequestValidationError)
    async def invalida(_: Request, error: RequestValidationError) -> JSONResponse:
        return JSONResponse({"detail": [{"campo": ".".join(map(str, e["loc"])), "motivo": e["msg"]} for e in error.errors()]},
                            422)

    portador = HTTPBearer(auto_error=False)
    envios, consultas, rechazos = Limite(ENVIOS_POR_MINUTO), Limite(CONSULTAS_POR_MINUTO), Limite(30)
    seguimientos = servicio.seguimientos

    def cliente(pedido: Request,
                credencial: Annotated[HTTPAuthorizationCredentials | None, Depends(portador)]) -> str:
        # Con cuerpo, la clave ya se comprobó antes de recibirlo; repetirlo contaría dos veces un intento fallido.
        if "rad.quien" in pedido.scope:
            return pedido.scope["rad.quien"]
        return identificar(f"Bearer {credencial.credentials}" if credencial else "", origen_de(pedido.scope, saltos))

    def persona(quien: Annotated[str, Depends(cliente)],
                x_persona: Annotated[str | None, Header(description="Quién hace la operación en el sistema que llama")]
                = None) -> str:
        if isinstance(quien, Identidad):
            x_persona = quien.persona
        if x_persona is None or not _PERSONA.fullmatch(x_persona):
            raise HTTPException(422, "X-Persona es obligatoria: hasta 120 letras, dígitos o . @ + - _")
        permitidas = servicio.personas.get(quien)
        if permitidas is not None and x_persona.casefold() not in permitidas:
            raise HTTPException(403, "la persona no está autorizada para esta clave")
        return x_persona

    def _con_cupo(limite: Limite, quien: str) -> str:
        if not limite.pasa(quien):
            raise HTTPException(429, "demasiadas peticiones", headers={"Retry-After": "60"})
        return quien

    def permisos_de(quien: str) -> Collection[str]:
        if isinstance(quien, Identidad):
            return quien.permisos & PERMISOS_DE_PERSONA
        return PERMISOS if quien == "local" else servicio.permisos.get(quien, ())

    def puede(quien: str, permiso: str) -> bool:
        return permiso in permisos_de(quien)

    def exigir(quien: str, permiso: str) -> str:
        if not puede(quien, permiso):
            raise HTTPException(403, "la persona no tiene permiso para esta operación" if isinstance(quien, Identidad)
                                else "la clave no tiene permiso para esta operación")
        return quien

    def autorizado(permiso: str, limite: Limite):
        def dependencia(quien: Annotated[str, Depends(cliente)]) -> str:
            return _con_cupo(limite, exigir(quien, permiso))
        return dependencia

    def quien_envia(quien: Annotated[str, Depends(cliente)]) -> str:
        return _con_cupo(envios, exigir(quien, SOLICITUDES))

    def quien_consulta(quien: Annotated[str, Depends(cliente)]) -> str:
        return _con_cupo(consultas, quien)

    def solicitud_de(solicitud_id: str, quien: str) -> SolicitudRecibida:
        recibida = servicio.solicitudes.obtener(solicitud_id)
        if recibida is None or recibida.cliente != quien:
            raise HTTPException(404, "la solicitud no existe")
        return recibida

    def trabajo_de(trabajo_id: str, quien: str, permiso_flujo: str = LEER) -> Trabajo:
        trabajo = servicio.registro.trabajo(trabajo_id)
        if trabajo is not None and del_flujo(trabajo.clave):
            if puede(quien, permiso_flujo):
                return trabajo
            raise HTTPException(404, "el trabajo no existe")
        recibida = servicio.solicitudes.obtener(trabajo.clave) if trabajo else None
        if recibida is None or recibida.cliente != quien or not puede(quien, SOLICITUDES):
            raise HTTPException(404, "el trabajo no existe")
        return trabajo

    def pedir(recibida: SolicitudRecibida, prioridad: Prioridad, respuesta: Response,
              despues_de: str | None = None) -> dict[str, Any]:
        trabajo, nuevo = servicio.gestor.solicitar(recibida.id, recibida.huella, prioridad, despues_de=despues_de)
        respuesta.status_code = 202 if trabajo.activo else 200
        respuesta.headers["Location"] = f"/v1/trabajos/{trabajo.id}"
        return {**servicio.estado(trabajo), "nuevo": nuevo}

    @api.get("/salud", include_in_schema=False)
    def salud(respuesta: Response) -> dict[str, str]:
        if servicio.vivo():
            return {"estado": "disponible"}
        respuesta.status_code = 503
        return {"estado": "no_disponible"}

    @api.get("/listo", include_in_schema=False)
    def listo(respuesta: Response) -> dict[str, Any]:
        estado = servicio.listo()
        if estado["estado"] != "listo":
            respuesta.status_code = 503
        return estado

    @api.post("/v1/solicitudes", response_model=Recibida, status_code=202, tags=["Recibir"])
    def recibir(
        respuesta: Response, quien: Annotated[str, Depends(quien_envia)],
        mensaje: Annotated[UploadFile | None, File(description="Correo completo (.eml)")] = None,
        datos: Annotated[str | None, Form(description="JSON con los datos de la solicitud, si no es un correo: canal, "
                                          "remitente, asunto, cuerpo, campos, recibido_en")] = None,
        anexos: Annotated[list[UploadFile] | None, File(description="Anexos de `datos`")] = None,
        destino: Annotated[str | None, Form(description="Destino configurado al que se envía el resultado")] = None,
        prioridad: Annotated[Literal["persona", "fondo"], Form()] = "persona",
        idempotency_key: Annotated[str | None, Header(
            max_length=255, description="Identificador de la solicitud en el sistema que la envía")] = None,
    ) -> dict[str, Any]:
        """Recibe una solicitud y la pone en turno. Enviar lo mismo otra vez devuelve el mismo trabajo."""
        if destino is not None and destino not in servicio.destinos:
            raise HTTPException(422, "el destino no está configurado")
        if len(anexos or []) > cfg.max_anexos:
            raise HTTPException(422, f"máximo {cfg.max_anexos} anexos")
        try:
            validados = None if datos is None else \
                DatosSolicitud.model_validate_json(datos).model_dump(mode="json", exclude_none=True)
            if validados is not None and mensaje is None and not cfg.canal_activo(validados["canal"]):
                raise HTTPException(403, f"flujo no activo: el canal {validados['canal']} no está habilitado")
            recibida = servicio.solicitudes.guardar(
                quien, mensaje=mensaje.file if mensaje else None, datos=validados,
                anexos=[(a.filename, a.file) for a in anexos or []], id_externo=idempotency_key, destino=destino)
        except ValidationError as error:
            raise HTTPException(422, [{"campo": ".".join(map(str, e["loc"])), "motivo": e["msg"]}
                                      for e in error.errors(include_input=False, include_url=False)]) from None
        except SolicitudInvalida as error:
            raise HTTPException(422, str(error)) from None
        return pedir(recibida, Prioridad[prioridad.upper()], respuesta)

    @api.get("/v1/solicitudes/{solicitud_id}", response_model=EstadoTrabajo, tags=["Consultar"])
    def consultar(solicitud_id: str, quien: Annotated[str, Depends(quien_consulta)]) -> dict[str, Any]:
        """El último trabajo de la solicitud."""
        ultimo = servicio.registro.ultimo(solicitud_de(solicitud_id, quien).id)
        if ultimo is None:
            raise HTTPException(404, "la solicitud no tiene trabajos")
        return servicio.estado(ultimo)

    @api.get("/v1/solicitudes/{solicitud_id}/resultado", tags=["Consultar"])
    def resultado(solicitud_id: str, quien: Annotated[str, Depends(quien_consulta)]) -> dict[str, Any]:
        """La última propuesta terminada, aunque haya un reproceso en curso."""
        terminado = servicio.registro.ultimo(solicitud_de(solicitud_id, quien).id, Estado.TERMINADO)
        contenido = servicio.contenido_de_entrega(terminado.id) if terminado else None
        if contenido is None:
            raise HTTPException(404, "todavía no hay resultado")
        return contenido

    @api.post("/v1/solicitudes/{solicitud_id}/reprocesar", response_model=Recibida, status_code=202, tags=["Recibir"])
    def reprocesar(solicitud_id: str, pedido: PedidoReproceso, respuesta: Response,
                   quien: Annotated[str, Depends(quien_envia)]) -> dict[str, Any]:
        """Vuelve a leer y analizar la solicitud. Repetir el mismo pedido no lanza otro proceso."""
        return pedir(solicitud_de(solicitud_id, quien), Prioridad.PERSONA, respuesta, pedido.despues_de)

    @api.get("/v1/trabajos/{trabajo_id}", response_model=EstadoTrabajo, tags=["Consultar"])
    def consultar_trabajo(trabajo_id: str, quien: Annotated[str, Depends(quien_consulta)]) -> dict[str, Any]:
        return servicio.estado(trabajo_de(trabajo_id, quien))

    @api.post("/v1/trabajos/{trabajo_id}/cancelar", response_model=EstadoTrabajo, tags=["Recibir"])
    def cancelar(trabajo_id: str, quien: Annotated[str, Depends(quien_consulta)],
                 x_persona: Annotated[str | None, Header()] = None) -> dict[str, Any]:
        trabajo = trabajo_de(trabajo_id, quien, PROCESAR)
        nombre = persona(quien, x_persona) if del_flujo(trabajo.clave) and servicio.casos is not None else None
        if servicio.gestor.cancelar(trabajo.id) and nombre is not None:
            caso = trabajo.clave.removeprefix(CASO) if trabajo.clave.startswith(CASO) else ""
            servicio.casos.auditar(caso, "trabajo_cancelado", actor_de(quien, nombre), trabajo=trabajo.id)
        return servicio.estado(trabajo_de(trabajo_id, quien))

    @api.get("/v1/trabajos/{trabajo_id}/eventos", response_class=StreamingResponse, tags=["Consultar"])
    async def eventos(trabajo_id: str, pedido: Request, quien: Annotated[str, Depends(quien_consulta)],
                      last_event_id: Annotated[int, Header(ge=0)] = 0) -> StreamingResponse:
        """Avance en vivo (Server-Sent Events): cada página leída y cada paso de la IA en cuanto ocurre."""
        await asyncio.to_thread(trabajo_de, trabajo_id, quien)
        return en_vivo(quien, _seguir(servicio, trabajo_id, last_event_id), pedido)

    def sigue(pedido: Request) -> bool:
        token = pedido.headers.get("authorization", "").partition(" ")[2].strip()
        try:
            return puede(servicio.sgdea.de(token, RECIENTE_S), LEER)
        except (TokenNoValido, MsAuthNoDisponible):
            return False

    def en_vivo(quien: str, partes: AsyncIterator[str], pedido: Request) -> StreamingResponse:
        cupo = seguimientos.tomar(quien)
        if cupo is None:
            raise HTTPException(429, "demasiados seguimientos abiertos", headers={"Retry-After": "60"})

        async def seguido() -> AsyncIterator[str]:
            seguimientos.abrir(cupo)
            revisada = time.monotonic()
            try:
                async for parte in partes:
                    if isinstance(quien, Identidad) and time.monotonic() - revisada >= CACHE_S:
                        if not await asyncio.to_thread(sigue, pedido):
                            return
                        revisada = time.monotonic()
                    yield parte
            finally:
                seguimientos.soltar(cupo)
        return StreamingResponse(seguido(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    def aperturas(quien: str):
        return aperturas_de(lambda: servicio.aperturas.abrir(quien))

    if servicio.casos is not None:
        from radicacion.servicio.rutas_casos import agregar_rutas
        agregar_rutas(api, servicio, autorizado, envios, consultas, persona, aperturas)
        from radicacion.servicio.pantalla import agregar_pantalla
        agregar_pantalla(api, servicio, autorizado, cliente, consultas,
                         permisos_de, en_vivo, persona, aperturas)
    return api


async def _seguir(servicio: Servicio, trabajo_id: str, desde: int) -> AsyncIterator[str]:
    visto_en = time.monotonic()
    while True:
        trabajo = await asyncio.to_thread(servicio.registro.trabajo, trabajo_id)
        lote = await asyncio.to_thread(servicio.registro.eventos, trabajo_id, desde)
        for e in lote:
            desde = e.n
            yield _sse(e.tipo, {"momento": e.momento, **e.datos}, e.n)
        if lote:
            visto_en = time.monotonic()
            continue
        if trabajo is None or not trabajo.activo:
            yield _sse("fin", servicio.estado(trabajo) if trabajo else {})
            return
        if time.monotonic() - visto_en >= SENAL_DE_VIDA_S:
            visto_en = time.monotonic()
            yield ": en curso\n\n"
        await asyncio.sleep(PAUSA_EVENTOS_S)


def _sse(tipo: str, datos: dict[str, Any], n: int | None = None) -> str:
    marca = f"id: {n}\n" if n is not None else ""
    return f"{marca}event: {tipo}\ndata: {json.dumps(datos, ensure_ascii=False, default=str)}\n\n"
