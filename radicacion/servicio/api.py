"""API del servicio: recibir solicitudes, seguir su avance en vivo, reprocesarlas y entregar el resultado."""
import asyncio
import hashlib
import hmac
import json
import logging
import re
import threading
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError, field_validator
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from radicacion.config import Config
from radicacion.dominio.modelos import Canal
from radicacion.servicio.almacenamiento import Almacenamiento, construir_almacenamiento
from radicacion.servicio.entregas import Entregas, destino_publico, validar_destinos
from radicacion.servicio.gestor import Gestor
from radicacion.servicio.procesador import Procesador
from radicacion.servicio.solicitudes import SolicitudInvalida, Solicitudes
from radicacion.servicio.trabajos import Estado, Prioridad, SolicitudRecibida, Trabajo

log = logging.getLogger(__name__)

PAUSA_EVENTOS_S = 0.25
SENAL_DE_VIDA_S = 15.0
REVISAR_PURGA_S = 3600.0
LARGO_LLAVE = 32
ENVIOS_POR_MINUTO = 300
CONSULTAS_POR_MINUTO = 3000
SEGUIMIENTOS_A_LA_VEZ = 20
ESPERA_CUERPO_S = 30.0
TOPE_CUERPO_S = 300.0
_HUELLA = re.compile(r"[0-9a-f]{64}")
_MUY_GRANDE = "la solicitud supera el tamaño máximo"
_MUY_LENTA = "la solicitud tardó demasiado en llegar"
_CABECERAS = ((b"x-content-type-options", b"nosniff"), (b"cache-control", b"no-store"), (b"referrer-policy", b"no-referrer"),
              (b"x-frame-options", b"DENY"), (b"content-security-policy", b"default-src 'none'; frame-ancestors 'none'"))
_TRANSPORTE_SEGURO = (b"strict-transport-security", b"max-age=31536000; includeSubDomains")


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
                 almacenamiento: Almacenamiento | None = None) -> None:
        local = cfg.ambiente == "local"
        self.claves = cfg.servicio_claves
        if not self.claves and not local:
            raise ServicioMalConfigurado("RAD_SERVICIO_CLAVES es obligatoria fuera del ambiente local")
        if any(not _HUELLA.fullmatch(h) for h in self.claves.values()):
            raise ServicioMalConfigurado("RAD_SERVICIO_CLAVES lleva el sha256 de cada clave, no la clave")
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
        self.cfg = cfg
        carpeta = Path(cfg.dir_datos) / "servicio"
        guarda = almacenamiento or construir_almacenamiento(cfg, carpeta)
        self.registro = guarda.trabajos
        self.solicitudes = Solicitudes(guarda.solicitudes, guarda.archivos)
        self.procesador = procesador or Procesador(cfg, self.solicitudes, guarda.archivos, carpeta)
        self.gestor = Gestor(self.registro, self.procesador.atender, personas=cfg.servicio_trabajos_a_la_vez, fondo=1,
                             publicar=self.procesador.publicar, pausa_lote_s=guarda.pausa_avance_s)
        self._entregas = guarda.entregas
        self.entregas = Entregas(guarda.entregas, self.destinos, llave, self.contenido_de_entrega, http=http,
                                 comprobar=None if local else destino_publico)
        self._fin = threading.Event()
        self.siguiendo: dict[str, int] = {}

    def iniciar(self) -> None:
        if self.destinos:
            self.entregas.iniciar()
        threading.Thread(target=self._purgar_cada_tanto, name="purga", daemon=True).start()

    def detener(self) -> None:
        self._fin.set()
        self.entregas.detener()
        self.gestor.detener()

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
        resultado = self.procesador.resultado(trabajo)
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


class LimiteDeTamano:

    def __init__(self, app: ASGIApp, maximo: int) -> None:
        self._app, self._maximo = app, maximo

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        declarado = dict(scope["headers"]).get(b"content-length", b"0")
        if not declarado.isdigit() or int(declarado) > self._maximo:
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
            if recibido > self._maximo:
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
    api.add_middleware(LimiteDeTamano, maximo=cfg.tamano_maximo_total_mb * 1024 * 1024)
    api.add_middleware(Cabeceras, fijas=_CABECERAS if local else (*_CABECERAS, _TRANSPORTE_SEGURO))

    @api.exception_handler(Exception)
    async def falla(_: Request, __: Exception) -> JSONResponse:
        return JSONResponse({"detail": "error interno"}, 500)

    @api.exception_handler(RequestValidationError)
    async def invalida(_: Request, error: RequestValidationError) -> JSONResponse:
        return JSONResponse({"detail": [{"campo": ".".join(map(str, e["loc"])), "motivo": e["msg"]} for e in error.errors()]},
                            422)

    portador = HTTPBearer(auto_error=False)
    envios, consultas, rechazos = Limite(ENVIOS_POR_MINUTO), Limite(CONSULTAS_POR_MINUTO), Limite(30)
    siguiendo = servicio.siguiendo

    def cliente(credencial: Annotated[HTTPAuthorizationCredentials | None, Depends(portador)]) -> str:
        if not servicio.claves:
            return "local"
        huella = hashlib.sha256(credencial.credentials.encode()).hexdigest() if credencial else ""
        propios = [nombre for nombre, esperada in servicio.claves.items() if hmac.compare_digest(huella, esperada)]
        if not propios:
            if rechazos.pasa(""):
                log.warning("petición con una clave que no es de ningún sistema")
            raise HTTPException(401, "clave inválida", headers={"WWW-Authenticate": "Bearer"})
        return propios[0]

    def _con_cupo(limite: Limite, quien: str) -> str:
        if not limite.pasa(quien):
            raise HTTPException(429, "demasiadas peticiones", headers={"Retry-After": "60"})
        return quien

    def quien_envia(quien: Annotated[str, Depends(cliente)]) -> str:
        return _con_cupo(envios, quien)

    def quien_consulta(quien: Annotated[str, Depends(cliente)]) -> str:
        return _con_cupo(consultas, quien)

    def solicitud_de(solicitud_id: str, quien: str) -> SolicitudRecibida:
        recibida = servicio.solicitudes.obtener(solicitud_id)
        if recibida is None or recibida.cliente != quien:
            raise HTTPException(404, "la solicitud no existe")
        return recibida

    def trabajo_de(trabajo_id: str, quien: str) -> Trabajo:
        trabajo = servicio.registro.trabajo(trabajo_id)
        recibida = servicio.solicitudes.obtener(trabajo.clave) if trabajo else None
        if recibida is None or recibida.cliente != quien:
            raise HTTPException(404, "el trabajo no existe")
        return trabajo

    def pedir(recibida: SolicitudRecibida, prioridad: Prioridad, respuesta: Response,
              despues_de: str | None = None) -> dict[str, Any]:
        trabajo, nuevo = servicio.gestor.solicitar(recibida.id, recibida.huella, prioridad, despues_de=despues_de)
        respuesta.status_code = 202 if trabajo.activo else 200
        respuesta.headers["Location"] = f"/v1/trabajos/{trabajo.id}"
        return {**servicio.estado(trabajo), "nuevo": nuevo}

    @api.get("/salud", include_in_schema=False)
    def salud() -> dict[str, str]:
        servicio.registro.trabajo("")
        return {"estado": "disponible"}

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
    def cancelar(trabajo_id: str, quien: Annotated[str, Depends(quien_consulta)]) -> dict[str, Any]:
        servicio.gestor.cancelar(trabajo_de(trabajo_id, quien).id)
        return servicio.estado(trabajo_de(trabajo_id, quien))

    @api.get("/v1/trabajos/{trabajo_id}/eventos", response_class=StreamingResponse, tags=["Consultar"])
    async def eventos(trabajo_id: str, quien: Annotated[str, Depends(quien_consulta)],
                      last_event_id: Annotated[int, Header(ge=0)] = 0) -> StreamingResponse:
        """Avance en vivo (Server-Sent Events): cada página leída y cada paso de la IA en cuanto ocurre."""
        await asyncio.to_thread(trabajo_de, trabajo_id, quien)
        if siguiendo.get(quien, 0) >= SEGUIMIENTOS_A_LA_VEZ:
            raise HTTPException(429, "demasiados seguimientos abiertos", headers={"Retry-After": "60"})

        async def seguido() -> AsyncIterator[str]:
            siguiendo[quien] = siguiendo.get(quien, 0) + 1
            try:
                async for parte in _seguir(servicio, trabajo_id, last_event_id):
                    yield parte
            finally:
                siguiendo[quien] -= 1
        return StreamingResponse(seguido(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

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
