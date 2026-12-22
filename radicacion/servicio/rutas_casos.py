
import re
from collections.abc import Callable
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import Depends, FastAPI, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from radicacion.dominio.modelos import EstadoSolicitud
from radicacion.p2_analisis.correcciones import CorreccionNoValida
from radicacion.dominio.modelos import TipoGestion
from radicacion.p2_analisis.pipeline import NoPermitido
from radicacion.pantalla.edicion import texto_motivo
from radicacion.parametros import INTERRUPTORES, ParametrosSoloLectura
from radicacion.servicio.api import CERRAR, INTERRUPTORES as PERMISO_INTERRUPTORES, LEER, PROCESAR, RADICAR
from radicacion.servicio.casos import CASO, CONSULTAS_REPLICA, CORREO, REPLICA
from radicacion.servicio.trabajos import Estado, Prioridad, Trabajo

_ID = re.compile(r"[A-Za-z0-9_.:=+/-]{1,512}")
MAXIMO_LISTADO = 500


class PedidoReproceso(BaseModel):
    model_config = ConfigDict(extra="forbid")
    despues_de: str | None = Field(default=None, max_length=40, description="Último trabajo del caso que conoce quien "
                                   "lo pide. Sin él, si ya hubo un reproceso se devuelve ese")


class PedidoCorreo(BaseModel):
    model_config = ConfigDict(extra="forbid")
    correo: str = Field(max_length=512, description="Identificador del correo en el buzón (`id` de `/v1/correos`)")


class PedidoCierre(BaseModel):
    model_config = ConfigDict(extra="forbid")
    motivo: str = Field(min_length=1, max_length=500, description="Por qué no corresponde a Medicina Laboral")
    categoria: str | None = Field(default=None, max_length=60, description="Qué es, del catálogo `no_corresponde`")


class PedidoRadicacion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    correcciones: dict[str, str | None] = Field(default_factory=dict, max_length=100,
                                                description="Datos corregidos por la persona; null deja el dato vacío")
    tipo_solicitud: str | None = Field(default=None, max_length=60,
                                       description="Tipo de solicitud que elige la persona, del catálogo; obligatorio si "
                                       "el caso no trae uno radicable (la IA indicó que no corresponde, o sin tipo útil)")
    tipo_gestion: TipoGestion | None = Field(default=None, description="Trámite del tipo elegido; por defecto, "
                                             "Medicina Laboral")


class PedidoOpciones(BaseModel):
    model_config = ConfigDict(extra="forbid")
    campo: str = Field(min_length=1, max_length=60)
    correcciones: dict[str, str | None] = Field(default_factory=dict, max_length=100,
                                                description="Lo ya corregido: el municipio depende del departamento")


class PedidoCorreccion(PedidoOpciones):
    valor: str = Field(min_length=1, max_length=300)


class PedidoInterruptor(BaseModel):
    model_config = ConfigDict(extra="forbid")
    activo: bool
    motivo: str = Field(min_length=1, max_length=500)


class PedidoAjustes(BaseModel):
    model_config = ConfigDict(extra="forbid")
    automatico: float | None = Field(default=None, ge=0.5, le=1.0, description="Desde qué porcentaje se radica solo")
    dato: float | None = Field(default=None, ge=0.5, le=1.0, description="Porcentaje mínimo de cada dato")
    motivo: str = Field(min_length=1, max_length=500)


def agregar_rutas(api: FastAPI, servicio, autorizado: Callable[[str, Any], Callable[..., str]], envios, consultas,
                  persona: Callable[..., str], aperturas: Callable[[str], Any]) -> None:
    casos = servicio.casos
    lee, procesa = autorizado(LEER, consultas), autorizado(PROCESAR, envios)
    cierra, radica = autorizado(CERRAR, envios), autorizado(RADICAR, envios)
    cambia, corrige = autorizado(PERMISO_INTERRUPTORES, envios), autorizado(RADICAR, consultas)

    def actor(quien: str, nombre: str) -> str:
        return f"{quien}/{nombre}"

    def en_turno(trabajo: Trabajo, nuevo: bool, respuesta: Response) -> dict[str, Any]:
        respuesta.status_code = 202 if trabajo.activo else 200
        respuesta.headers["Location"] = f"/v1/trabajos/{trabajo.id}"
        return {**servicio.estado(trabajo), "nuevo": nuevo}

    def rechazo(error: NoPermitido) -> HTTPException:
        return HTTPException(404 if str(error) == "caso_inexistente" else 409, str(error))

    def no_valida(error: CorreccionNoValida) -> HTTPException:
        return HTTPException(422, [{"campo": error.campo, "motivo": error.motivo, "texto": texto_motivo(error.motivo)}])

    def solicitud_valida(solicitud_id: str) -> str:
        if not _ID.fullmatch(solicitud_id):
            raise HTTPException(404, "el caso no existe")
        return solicitud_id

    @api.get("/v1/casos", tags=["Casos"])
    def listar(quien: Annotated[str, Depends(lee)],
               estado: Annotated[list[EstadoSolicitud] | None, Query()] = None,
               limite: Annotated[int, Query(ge=1, le=MAXIMO_LISTADO)] = 100) -> list[dict[str, Any]]:
        return casos.listar(list(estado or []), limite)

    @api.get("/v1/casos/{solicitud_id}", tags=["Casos"])
    def detalle(solicitud_id: str, quien: Annotated[str, Depends(lee)]) -> dict[str, Any]:
        datos = casos.detalle(solicitud_valida(solicitud_id))
        if datos is None:
            raise HTTPException(404, "el caso no existe")
        ultimo = servicio.registro.ultimo(f"{CASO}{solicitud_id}")
        return {**datos, "trabajo": servicio.estado(ultimo) if ultimo else None}

    @api.get("/v1/casos/{solicitud_id}/documentos/{documento_id}", tags=["Casos"])
    def paginas(solicitud_id: str, documento_id: str, quien: Annotated[str, Depends(lee)]) -> list[dict[str, Any]]:
        salida = casos.paginas(solicitud_valida(solicitud_id), documento_id)
        if salida is None:
            raise HTTPException(404, "el documento no existe")
        return salida

    @api.get("/v1/casos/{solicitud_id}/documentos/{documento_id}/original", tags=["Casos"])
    def original(solicitud_id: str, documento_id: str, quien: Annotated[str, Depends(lee)],
                 pide: Annotated[str, Depends(persona)]) -> Response:
        with aperturas(quien):
            archivo = casos.original(solicitud_valida(solicitud_id), documento_id)
        if archivo is None:
            raise HTTPException(404, "el documento no existe o está en cuarentena")
        contenido, nombre = archivo
        casos.auditar(solicitud_id, "original_entregado", actor(quien, pide), documento=documento_id)
        return Response(contenido, media_type="application/octet-stream", headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(nombre, safe='')}",
            "Content-Security-Policy": "default-src 'none'; sandbox"})

    @api.post("/v1/casos/{solicitud_id}/reprocesar", status_code=202, tags=["Casos"])
    def reprocesar(solicitud_id: str, pedido: PedidoReproceso, respuesta: Response,
                   quien: Annotated[str, Depends(procesa)], nombre: Annotated[str, Depends(persona)]) -> dict[str, Any]:
        try:
            casos.exigir_reprocesable(solicitud_valida(solicitud_id))
        except NoPermitido as error:
            raise rechazo(error) from None
        trabajo, nuevo = servicio.pedir_flujo(f"{CASO}{solicitud_id}", despues_de=pedido.despues_de)
        if nuevo:
            casos.auditar(solicitud_id, "reproceso_pedido", actor(quien, nombre), trabajo=trabajo.id)
        return en_turno(trabajo, nuevo, respuesta)

    @api.post("/v1/casos/{solicitud_id}/cerrar-sin-radicar", tags=["Casos"])
    def cerrar(solicitud_id: str, pedido: PedidoCierre, quien: Annotated[str, Depends(cierra)],
               nombre: Annotated[str, Depends(persona)]) -> dict[str, Any]:
        try:
            return casos.cerrar(solicitud_valida(solicitud_id), actor(quien, nombre), pedido.categoria, pedido.motivo)
        except NoPermitido as error:
            raise rechazo(error) from None

    @api.post("/v1/casos/{solicitud_id}/correcciones/validar", tags=["Casos"])
    def revisar_correccion(solicitud_id: str, pedido: PedidoCorreccion,
                           quien: Annotated[str, Depends(corrige)]) -> dict[str, Any]:
        try:
            return casos.revisar_correccion(solicitud_valida(solicitud_id), pedido.campo, pedido.valor, pedido.correcciones)
        except CorreccionNoValida as error:
            raise no_valida(error) from None
        except NoPermitido as error:
            raise rechazo(error) from None

    @api.post("/v1/casos/{solicitud_id}/correcciones/opciones", tags=["Casos"])
    def opciones(solicitud_id: str, pedido: PedidoOpciones, quien: Annotated[str, Depends(corrige)]) -> dict[str, Any]:
        try:
            return {"opciones": casos.opciones(solicitud_valida(solicitud_id), pedido.campo, pedido.correcciones)}
        except NoPermitido as error:
            raise rechazo(error) from None

    @api.post("/v1/casos/{solicitud_id}/radicar", tags=["Casos"])
    def radicar(solicitud_id: str, pedido: PedidoRadicacion, quien: Annotated[str, Depends(radica)],
                nombre: Annotated[str, Depends(persona)]) -> dict[str, Any]:
        try:
            return casos.radicar(solicitud_valida(solicitud_id), actor(quien, nombre), pedido.correcciones,
                                 pedido.tipo_solicitud, pedido.tipo_gestion)
        except CorreccionNoValida as error:
            raise no_valida(error) from None
        except NoPermitido as error:
            raise rechazo(error) from None

    @api.get("/v1/correos", tags=["Casos"])
    def correos(quien: Annotated[str, Depends(lee)],
                limite: Annotated[int, Query(ge=1, le=MAXIMO_LISTADO)] = 50) -> list[dict[str, Any]]:
        return casos.correos(limite)

    @api.post("/v1/correos/procesar", status_code=202, tags=["Casos"])
    def procesar(pedido: PedidoCorreo, respuesta: Response, quien: Annotated[str, Depends(procesa)],
                 nombre: Annotated[str, Depends(persona)]) -> dict[str, Any]:
        if not _ID.fullmatch(pedido.correo):
            raise HTTPException(422, "identificador de correo no válido")
        trabajo, nuevo = servicio.pedir_flujo(f"{CORREO}{pedido.correo}")
        if nuevo:
            casos.auditar("", "proceso_pedido", actor(quien, nombre), trabajo=trabajo.id)
        return en_turno(trabajo, nuevo, respuesta)

    @api.get("/v1/interruptores", tags=["Interruptores"])
    def interruptores(quien: Annotated[str, Depends(lee)]) -> dict[str, bool]:
        return casos.interruptores()

    @api.put("/v1/interruptores/{interruptor}", tags=["Interruptores"])
    def cambiar(interruptor: str, pedido: PedidoInterruptor, quien: Annotated[str, Depends(cambia)],
                nombre: Annotated[str, Depends(persona)]) -> dict[str, bool]:
        if interruptor not in INTERRUPTORES:
            raise HTTPException(404, "el interruptor no existe")
        try:
            return casos.cambiar_interruptor(interruptor, pedido.activo, actor(quien, nombre), pedido.motivo)
        except ParametrosSoloLectura:
            raise HTTPException(409, "los interruptores no se pueden cambiar en este ambiente") from None

    @api.get("/v1/ajustes", tags=["Ajustes"])
    def ajustes(quien: Annotated[str, Depends(lee)]) -> dict[str, float]:
        return casos.ajustes()

    @api.put("/v1/ajustes", tags=["Ajustes"])
    def cambiar_ajustes(pedido: PedidoAjustes, quien: Annotated[str, Depends(cambia)],
                        nombre: Annotated[str, Depends(persona)]) -> dict[str, float]:
        valores = {n: v for n, v in (("automatico", pedido.automatico), ("dato", pedido.dato)) if v is not None}
        try:
            return casos.cambiar_ajustes(valores, actor(quien, nombre), pedido.motivo)
        except ParametrosSoloLectura:
            raise HTTPException(409, "los ajustes no se pueden cambiar en este ambiente") from None

    @api.get("/v1/replica/{consulta}", tags=["Réplica"])
    def replica(consulta: str, quien: Annotated[str, Depends(lee)]) -> dict[str, Any]:
        clave = _consulta(consulta)
        ultimo = servicio.registro.ultimo(clave)
        terminado = servicio.registro.ultimo(clave, Estado.TERMINADO)
        return {"consulta": consulta, "cargando": bool(ultimo and ultimo.activo),
                "error": ultimo.error if ultimo and ultimo.estado == Estado.FALLIDO else None,
                "trabajo": servicio.estado(ultimo) if ultimo else None,
                "resultado": servicio.resultado(terminado) if terminado else None}

    @api.post("/v1/replica/{consulta}/reintentar", status_code=202, tags=["Réplica"])
    def reintentar(consulta: str, respuesta: Response, quien: Annotated[str, Depends(procesa)],
                   nombre: Annotated[str, Depends(persona)]) -> dict[str, Any]:
        clave = _consulta(consulta)
        ultimo = servicio.registro.ultimo(clave)
        trabajo, nuevo = servicio.pedir_flujo(clave, Prioridad.PERSONA,
                                              ultimo.id if ultimo and not ultimo.activo else None)
        if nuevo:
            casos.auditar("", "consulta_replica_pedida", actor(quien, nombre), consulta=consulta, trabajo=trabajo.id)
        return en_turno(trabajo, nuevo, respuesta)

    def _consulta(consulta: str) -> str:
        if consulta in CONSULTAS_REPLICA and not servicio.cfg.revision_activa(consulta):
            raise HTTPException(404, f"flujo no activo: la consulta {consulta} no está habilitada")
        if consulta not in CONSULTAS_REPLICA or consulta not in casos.consultas:
            raise HTTPException(404, "la consulta no existe o la réplica no está configurada")
        return f"{REPLICA}{consulta}"
