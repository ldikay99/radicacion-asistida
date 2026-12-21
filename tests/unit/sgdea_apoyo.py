"""SGDEA falso sobre httpx.MockTransport (sin red) y casos sintéticos de Medicina Laboral."""
from __future__ import annotations

import email
import json
from collections.abc import Callable
from pathlib import Path

import httpx

from radicacion.adaptadores.almacen_local import AlmacenDocumentosLocal
from radicacion.adaptadores.sgdea_cliente import ClienteSGDEA, ConfigSGDEA
from radicacion.adaptadores.sgdea_radicacion import ParametrosRadicacion, RadicacionSGDEA
from radicacion.campos.sgdea import CatalogoSGDEA, cargar_catalogo_sgdea
from radicacion.campos.validadores import codigo_sgdea
from radicacion.config import RAIZ
from radicacion.dominio.modelos import (
    Anexo,
    Asignacion,
    Canal,
    Caso,
    EstadoCampo,
    EstadoSolicitud,
    OrigenDecision,
    ResultadoValidacion,
    Solicitud,
    SugerenciaIA,
    TipoGestion,
)
from radicacion.reglas.catalogo import cargar_catalogo

URL = "https://sgdea.ejemplo.test"
TOKEN_URL = "https://auth.ejemplo.test/realms/sintetico/protocol/openid-connect/token"
SECRETO = "secreto-sintetico-123"
CATALOGO = cargar_catalogo(RAIZ / "radicacion" / "reglas" / "catalogos")
RUTA_RADICAR = "/medicina/radicar-entrada"
RUTA_PRESIGN = "/api/v1/documentos/presign"
RUTA_CONFIRMAR = "/api/v1/documentos/confirm"
ALMACEN_FIRMADO = "https://almacen.ejemplo.test/firmada/"
NUMERO = "ENT20269900000001"
ID_RADICADO = "991"

VALORES = {
    "tipo_remitente": "afectado", "tipo_documento_remitente": "CC", "documento_remitente": "1012345678",
    "nombre_remitente": "Ana María Pérez Gómez", "pais_remitente": "CO", "departamento_remitente": "11",
    "municipio_remitente": "11001", "direccion_remitente": "KR 7 32 16", "correo_remitente": "ana.perez@correo.test",
    "telefono_remitente": "3005550101",
    "tipo_documento_afectado": "CC", "documento_afectado": "1012345678", "nombre_afectado": "Ana María Pérez Gómez",
    "genero_afectado": "MUJER", "pais_afectado": "CO", "departamento_afectado": "11", "municipio_afectado": "11001",
    "direccion_afectado": "KR 7 32 16", "correo_afectado": "ana.perez@correo.test", "telefono_afectado": "6015550101",
    "tipo_tramite": "medicina_laboral", "tipo_solicitud": "controversia", "tipo_evento": "enfermedad",
    "fecha_dictamen": "2026-03-15", "radicado_referenciado": "ENT20260000123456", "constancia_ejecutoria": "si",
    "numero_siniestro": "501234563",
}
CODIGOS_PRUEBA = {("tipo_evento", "accidente"): 1, ("tipo_evento", "enfermedad"): 2}


def codigos(validador: str, valor: str, tramite: TipoGestion | None = None) -> int | None:
    """Catálogo real más códigos sintéticos para los catálogos que aún no tienen código SGDEA."""
    return CODIGOS_PRUEBA.get((validador, valor), codigo_sgdea(validador, valor, tramite))


def respuesta(estado: int, json: object = None, texto: str | None = None) -> Callable[[httpx.Request], httpx.Response]:
    def crear(_: httpx.Request) -> httpx.Response:
        if texto is not None:
            return httpx.Response(estado, text=texto)
        return httpx.Response(estado, json=json if json is not None else {})
    return crear


def falla(excepcion: type[httpx.TransportError]) -> Callable[[httpx.Request], httpx.Response]:
    def lanzar(request: httpx.Request) -> httpx.Response:
        raise excepcion("falla sintética", request=request)
    return lanzar


def partes(request: httpx.Request) -> tuple[dict[str, str], list[tuple[str, bytes]]]:
    """Campos y archivos de un multipart."""
    cabecera = b"Content-Type: " + request.headers["content-type"].encode() + b"\r\n\r\n"
    mensaje = email.message_from_bytes(cabecera + request.content)
    campos: dict[str, str] = {}
    archivos: list[tuple[str, bytes]] = []
    for parte in mensaje.get_payload():
        datos = parte.get_payload(decode=True) or b""
        if parte.get_filename():
            archivos.append((parte.get_filename(), datos))
        else:
            campos[parte.get_param("name", header="content-disposition")] = datos.decode("utf-8")
    return campos, archivos


def ids_soporte(request: httpx.Request) -> list[str]:
    cabecera = b"Content-Type: " + request.headers["content-type"].encode() + b"\r\n\r\n"
    return [p.get_payload(decode=True).decode() for p in email.message_from_bytes(cabecera + request.content).get_payload()
            if p.get_param("name", header="content-disposition") == "storageIds"]


def reservados(servidor: "SGDEAFalso") -> list[str]:
    """Nombres de los soportes reservados antes de radicar."""
    return [a["nombre"] for r in servidor.a("POST", RUTA_PRESIGN) for a in json.loads(r.content)["archivos"]]


class SGDEAFalso:
    def __init__(self) -> None:
        self.tokens = 0
        self.datos_token: list[dict] = []
        self.respuesta_token: Callable[[httpx.Request], httpx.Response] | None = None
        self.llamadas: list[httpx.Request] = []
        self.documentos: dict[str, list[str]] = {}
        self.guardar_adjuntos = True
        self.colas: dict[tuple[str, str], list[Callable]] = {}
        self.soportes: dict[str, str] = {}
        self.cargados: dict[str, tuple[bytes, str]] = {}
        self.en("POST", RUTA_RADICAR, self._radicar)
        self.en("POST", RUTA_PRESIGN, self._reservar)
        self.en("POST", RUTA_CONFIRMAR, respuesta(200, {"id": 1}))
        self.en("PUT", "/firmada/*", self._cargar)
        self.en("POST", "/trazabilidad/crear", respuesta(200, {"ok": True}))
        self.en("GET", f"/medicina/documentos/{ID_RADICADO}", self._listar)
        self.en("POST", f"/radicados/{ID_RADICADO}/adjuntos", self._adjuntar)

    def en(self, metodo: str, ruta: str, *respuestas: Callable) -> None:
        self.colas[(metodo, ruta)] = list(respuestas)

    def a(self, metodo: str, ruta: str) -> list[httpx.Request]:
        return [r for r in self.llamadas if r.method == metodo and r.url.path == ruta]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        request.read()
        if str(request.url) == TOKEN_URL:
            self.tokens += 1
            self.datos_token.append(dict(httpx.QueryParams(request.content.decode())))
            if self.respuesta_token:
                return self.respuesta_token(request)
            return httpx.Response(200, json={"access_token": f"tok-{self.tokens}-sintetico", "expires_in": 300})
        self.llamadas.append(request)
        ruta = request.url.path
        cola = self.colas.get((request.method, "/firmada/*" if ruta.startswith("/firmada/") else ruta))
        if not cola:
            return httpx.Response(404, json={"error": "no existe"})
        manejador = cola.pop(0) if len(cola) > 1 else cola[0]
        return manejador(request)

    def _reservar(self, request: httpx.Request) -> httpx.Response:
        archivos = json.loads(request.content)["archivos"]
        reservas = []
        for a in archivos:
            sid = f"st-{len(self.soportes) + 1}"
            self.soportes[sid] = a["nombre"]
            reservas.append({"storageId": sid, "nombre": a["nombre"], "putUrl": ALMACEN_FIRMADO + sid,
                             "rechazado": False, "motivo": None})
        return httpx.Response(200, json=reservas)

    def _cargar(self, request: httpx.Request) -> httpx.Response:
        self.cargados[request.url.path.rsplit("/", 1)[-1]] = (request.content, request.headers.get("content-type"))
        return httpx.Response(200)

    def _radicar(self, request: httpx.Request) -> httpx.Response:
        _, archivos = partes(request)
        nombres = [self.soportes[s] for s in ids_soporte(request) if s in self.soportes] or [n for n, _ in archivos]
        self.documentos[ID_RADICADO] = [f"{NUMERO}.pdf"] + (nombres if self.guardar_adjuntos else [])
        return httpx.Response(200, json={"id": int(ID_RADICADO), "idRadicado": NUMERO})

    def _listar(self, request: httpx.Request) -> httpx.Response:
        nombres = self.documentos.get(ID_RADICADO, [])
        return httpx.Response(200, json=[{"id": i, "nombre": n} for i, n in enumerate(nombres)])

    def _adjuntar(self, request: httpx.Request) -> httpx.Response:
        _, archivos = partes(request)
        self.documentos.setdefault(ID_RADICADO, []).extend(n for n, _ in archivos)
        return httpx.Response(200, json={"ok": True})


class Reloj:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def config(**cambios) -> ConfigSGDEA:
    base = dict(url=URL, token_url=TOKEN_URL, client_id="radicacion-sintetico", client_secret=SECRETO)
    return ConfigSGDEA(**{**base, **cambios})


def catalogo_con(**rutas) -> CatalogoSGDEA:
    cat = cargar_catalogo_sgdea()
    return cat.model_copy(update={"rutas": cat.rutas.model_copy(update=rutas)})


def cliente(servidor: SGDEAFalso, catalogo: CatalogoSGDEA | None = None, reloj: Reloj | None = None,
            **cambios) -> ClienteSGDEA:
    return ClienteSGDEA(config(**cambios), http=httpx.Client(transport=httpx.MockTransport(servidor)),
                        catalogo=catalogo, reloj=reloj or Reloj())


def radicacion(servidor: SGDEAFalso, almacen: AlmacenDocumentosLocal, catalogo: CatalogoSGDEA | None = None,
               motivos_bloqueo=None, activos=frozenset({TipoGestion.MEDICINA_LABORAL}),
               **parametros) -> RadicacionSGDEA:
    p = ParametrosRadicacion(**{"usuario_creador": 77, **parametros})
    return RadicacionSGDEA(cliente(servidor, catalogo), almacen, CATALOGO, p, codigos=codigos,
                           motivos_bloqueo=motivos_bloqueo, activos=activos)


def caso(valores: dict[str, str | None] | None = None, tipo: TipoGestion = TipoGestion.MEDICINA_LABORAL,
         subtipo: str | None = "controversia", solicitud_id: str = "sol_sintetica0001") -> Caso:
    datos = {**VALORES, **(valores or {})}
    campos = [EstadoCampo(campo=c, valor=v, obligatorio=False) for c, v in datos.items() if v is not None]
    return Caso(solicitud_id=solicitud_id, estado=EstadoSolicitud.ASIGNADA,
                sugerencia=SugerenciaIA(tipo_gestion=tipo, subtipo=subtipo, confianza=0.95, justificacion="sintética"),
                validacion=ResultadoValidacion(valido=True, campos=campos), origen_decision=OrigenDecision.AUTOMATICA,
                asignacion=Asignacion(area="Medicina Laboral", codigo_oficina="13", regla_aplicada="regla_sintetica"))


def solicitud(almacen: AlmacenDocumentosLocal, anexos: list[tuple[str, bytes]] | None = None,
              solicitud_id: str = "sol_sintetica0001", **extra) -> Solicitud:
    lista = []
    for nombre, contenido in anexos if anexos is not None else [("acta.pdf", b"%PDF-1.4 sintetico")]:
        mime = "text/plain" if nombre.endswith(".txt") else "application/pdf"
        lista.append(Anexo(nombre=nombre, tamano_bytes=len(contenido), tipo_mime_real=mime,
                           ruta_almacen=almacen.guardar(solicitud_id, nombre, contenido)))
    datos = {"asunto": "Controversia dictamen", "cuerpo": "Solicito controversia. Cédula 1012345678.", **extra}
    return Solicitud(id=solicitud_id, canal=Canal.CORREO, remitente="ana.perez@correo.test",
                     anexos=[*lista, *datos.pop("anexos_extra", [])], **datos)


def almacen(tmp_path: Path) -> AlmacenDocumentosLocal:
    return AlmacenDocumentosLocal(tmp_path)
