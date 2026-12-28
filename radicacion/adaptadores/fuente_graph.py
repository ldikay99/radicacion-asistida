"""Fuente de recepción sobre un buzón de Microsoft 365 (Graph, permisos de aplicación)."""
from __future__ import annotations

import logging
import re
import secrets
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import httpx

from radicacion.campos.reenvios import fecha_de_encabezado
from radicacion.dominio.modelos import Canal, Solicitud
from radicacion.p1_recepcion.correo import parsear_correo
from radicacion.p1_recepcion.registro import crear_solicitud
from radicacion.puertos import Cierre, MensajeEntrada, MensajeNoDisponible, TipoIngreso

log = logging.getLogger(__name__)

GRAPH = "https://graph.microsoft.com/v1.0"
PREFIJO_ID = "graph:"
_REINTENTABLES = {429, 500, 502, 503, 504}
_CONFLICTO = frozenset({409, 412})
_INTENTOS_ESCRITURA = 3
_TAMANO_PAGINA = 50
_SELECT = "id,categories,conversationId,lastModifiedDateTime,receivedDateTime,from,subject"
_MOTIVO_VALIDO = re.compile(r"[^A-Za-z0-9_.-]")

ETIQUETAS = {
    "en_proceso": "EN-PROCESO", "reintento": "REINTENTO",
    "nueva": "NUEVA", "complemento": "COMPLEMENTO", "duplicado": "DUPLICADO",
    "complemento_de_radicado": "COMPLEMENTO-RADICADO", "revision": "REVISION",
    "solicitud": "SOLICITUD", "asociada": "ASOCIADA", "radicado": "RADICADO",
}
_DESENLACES = ("nueva", "complemento", "duplicado", "complemento_de_radicado", "revision")
_POR_INGRESO = {TipoIngreso.NUEVA: "nueva", TipoIngreso.COMPLEMENTO: "complemento",
                TipoIngreso.DUPLICADO: "duplicado", TipoIngreso.COMPLEMENTO_DE_RADICADO: "complemento_de_radicado"}


class CategoriasCorreo:
    """Construye e interpreta las categorías de estado. Solo toca las que llevan su prefijo."""

    def __init__(self, prefijo: str = "RAD", nombres: dict[str, str] | None = None) -> None:
        desconocidas = set(nombres or {}) - set(ETIQUETAS)
        if not prefijo or ":" in prefijo or desconocidas:
            raise ValueError("prefijo o nombres de categorías no válidos")
        self.prefijo = prefijo
        self._etiquetas = {**ETIQUETAS, **(nombres or {})}
        if any(not e or ":" in e for e in self._etiquetas.values()) or \
                len({e.casefold() for e in self._etiquetas.values()}) != len(self._etiquetas):
            raise ValueError("nombres de categorías vacíos, con ':' o repetidos")
        self._por_etiqueta = {e.casefold(): k for k, e in self._etiquetas.items()}

    def categoria(self, clave: str, *valores: object) -> str:
        return ":".join([self.prefijo, self._etiquetas[clave], *(str(v) for v in valores)])

    def _partes(self, categoria: str) -> tuple[str, list[str]] | None:
        partes = categoria.split(":")
        if len(partes) < 2 or partes[0].casefold() != self.prefijo.casefold():
            return None
        clave = self._por_etiqueta.get(partes[1].casefold())
        return (clave, partes[2:]) if clave else None

    def propia(self, categoria: str) -> bool:
        return categoria.casefold().startswith(self.prefijo.casefold() + ":")

    def manuales(self, marcas: list[str] | tuple[str, ...]) -> list[str]:
        return [c for c in marcas if not self.propia(c)]

    def de_clave(self, marcas: list[str] | tuple[str, ...], clave: str) -> list[list[str]]:
        return [p[1] for p in map(self._partes, marcas) if p and p[0] == clave]

    def contador(self, marcas: list[str] | tuple[str, ...], clave: str) -> int:
        valores = [int(v[0]) for v in self.de_clave(marcas, clave) if v and v[0].isdigit()]
        return max(valores, default=0)

    def desenlace(self, marcas: list[str] | tuple[str, ...]) -> str | None:
        return next((p[0] for p in map(self._partes, marcas) if p and p[0] in _DESENLACES), None)

    def historial(self, marcas: list[str] | tuple[str, ...]) -> list[str]:
        n = self.contador(marcas, "reintento")
        return [self.categoria("reintento", n)] if n else []

    def de_cierre(self, cierre: Cierre) -> list[str]:
        if cierre.ingreso is None:
            categorias = [self.revision(cierre.motivo or "sin_motivo")]
        else:
            categorias = [self.categoria(_POR_INGRESO[cierre.ingreso])]
        if cierre.solicitud_id:
            categorias.append(self.categoria("solicitud", cierre.solicitud_id))
        if cierre.asociada_a and cierre.asociada_a != cierre.solicitud_id:
            categorias.append(self.categoria("asociada", cierre.asociada_a))
        if cierre.numero_radicado:
            categorias.append(self.categoria("radicado", cierre.numero_radicado))
        return categorias

    def revision(self, motivo: str) -> str:
        return self.categoria("revision", _MOTIVO_VALIDO.sub("_", motivo)[:60] or "sin_motivo")


@dataclass(frozen=True)
class ConfigGraph:
    tenant_id: str
    client_id: str
    client_secret: str = field(repr=False)
    buzon: str
    carpeta_entrada: str = "inbox"
    carpeta_procesadas: str | None = None
    intentos: int = 4
    espera_maxima_s: float = 30.0
    timeout_s: float = 30.0
    prefijo_categorias: str = "RAD"
    nombres_categorias: dict[str, str] = field(default_factory=dict)
    max_reclamos: int = 5
    max_reintentos: int = 12
    reclamo_vence_s: float = 1800.0
    ventana_dias: int = 0
    ids_inmutables: bool = True

    @classmethod
    def desde_config(cls, cfg) -> ConfigGraph:
        """Arma la configuración desde `Config` (RAD_*). Falla si faltan credenciales o buzón."""
        secreto = cfg.graph_client_secret.get_secret_value() if cfg.graph_client_secret else ""
        faltan = [n for n in ("graph_tenant_id", "graph_client_id", "graph_client_secret", "buzon")
                  if not (secreto if n == "graph_client_secret" else getattr(cfg, n))]
        if faltan:
            raise ValueError("faltan parámetros: " + ", ".join(f"RAD_{n.upper()}" for n in faltan))
        return cls(tenant_id=cfg.graph_tenant_id, client_id=cfg.graph_client_id,
                   client_secret=secreto, buzon=cfg.buzon, carpeta_entrada=cfg.carpeta_entrada,
                   carpeta_procesadas=cfg.carpeta_procesadas, prefijo_categorias=cfg.correo_prefijo_categorias,
                   max_reintentos=cfg.correo_max_reintentos, ventana_dias=cfg.correo_ventana_dias)


class FuenteGraph:
    """Implementa `FuenteRecepcion` sobre una carpeta del buzón, en orden de llegada."""

    def __init__(self, cfg: ConfigGraph, cliente: httpx.Client | None = None, dormir=time.sleep,
                 reloj: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 mover: Callable[[], bool] = lambda: True) -> None:
        self._cfg = cfg
        self._puede_mover = mover
        self._http = cliente or httpx.Client(timeout=cfg.timeout_s)
        self._dormir = dormir
        self._reloj = reloj
        self._movidos = 0
        self._token: str | None = None
        self._vence = 0.0
        self._buzon = quote(cfg.buzon, safe="@.")
        self.categorias = CategoriasCorreo(cfg.prefijo_categorias, cfg.nombres_categorias)
        self.token_reclamo = secrets.token_hex(4)

    def pendientes(self, limite: int = 20) -> Iterator[MensajeEntrada]:
        """Mensajes sin desenlace ni reclamo vigente, en flujo (una página de metadatos a la vez)."""
        entregados = 0
        inicio = self._url_listado()
        vistos: set[str] = set()
        url: str | None = inicio
        while url and entregados < limite:
            movidos = self._movidos
            pagina = self._pedir("GET", url).json()
            for item in pagina.get("value", []):
                if item["id"] in vistos:
                    continue
                vistos.add(item["id"])
                mensaje = self._candidato(item)
                if mensaje is None:
                    continue
                yield mensaje
                entregados += 1
                if entregados >= limite:
                    return
            # Mover correos corre las páginas: solo entonces se vuelve a la primera.
            url = inicio if self._movidos != movidos else pagina.get("@odata.nextLink")

    def obtener(self, id_externo: str) -> MensajeEntrada | None:
        mensaje_id = self._id(id_externo)
        r = self._pedir("GET", f"{self._ruta(mensaje_id)}?$select={_SELECT}", aceptar=frozenset({404}))
        if r.status_code == 404:
            return None
        return self._candidato({**r.json(), "id": mensaje_id}, reubicar=False)

    def comprobar(self) -> None:
        self._pedir("GET", f"/users/{self._buzon}/mailFolders/{quote(self._cfg.carpeta_entrada)}?$select=id")

    def reclamar(self, mensaje: MensajeEntrada) -> MensajeEntrada | None:
        """Escribe EN-PROCESO con If-Match. None si otro proceso lo cambió o si agotó los reclamos."""
        mensaje_id = self._id(mensaje.id_externo)
        marcas, version = list(mensaje.marcas), mensaje.version
        if version is None:
            estado = self._estado(mensaje_id)
            if estado is None:
                return None
            version, marcas = estado
        if self.categorias.desenlace(marcas):
            return None
        base = self.categorias.manuales(marcas) + self.categorias.historial(marcas)
        reclamos = self.categorias.contador(marcas, "en_proceso")
        if reclamos >= self._cfg.max_reclamos:
            if self._escribir(mensaje_id, version, base + [self.categorias.revision("reclamos_agotados")]):
                log.warning("mensaje a revisión id_externo=%s motivo=reclamos_agotados", mensaje.id_externo)
            return None
        nuevas = base + [self.categorias.categoria("en_proceso", reclamos + 1, self.token_reclamo)]
        if not self._escribir(mensaje_id, version, nuevas):
            log.info("reclamo perdido id_externo=%s", mensaje.id_externo)
            return None
        return replace(mensaje, marcas=tuple(nuevas), reclamos=reclamos + 1, version=None)

    def descargar(self, mensaje: MensajeEntrada) -> tuple[Solicitud, dict[str, bytes]]:
        mensaje_id = self._id(mensaje.id_externo)
        respuesta = self._pedir("GET", f"{self._ruta(mensaje_id)}/$value", aceptar=frozenset({404}))
        if respuesta.status_code == 404:
            raise MensajeNoDisponible(mensaje.id_externo)
        return self._solicitud(mensaje_id, respuesta.content, mensaje.recibido_en)

    def releer_mensaje(self, id_externo: str) -> tuple[Solicitud, dict[str, bytes]] | None:
        mensaje_id = self._id(id_externo)
        respuesta = self._pedir("GET", f"{self._ruta(mensaje_id)}/$value", aceptar=frozenset({404}))
        if respuesta.status_code == 404:
            return None
        return self._solicitud(mensaje_id, respuesta.content, None)

    def aplazar(self, mensaje: MensajeEntrada, motivo: str) -> bool:
        """Libera el reclamo y suma un reintento. Al superar el máximo pasa a revisión y devuelve False."""
        mensaje_id = self._id(mensaje.id_externo)
        for _ in range(_INTENTOS_ESCRITURA):
            estado = self._estado(mensaje_id)
            if estado is None or not self._propio(estado[1], mensaje):
                return True
            version, marcas = estado
            reintentos = self.categorias.contador(marcas, "reintento") + 1
            agotado = reintentos > self._cfg.max_reintentos
            nuevas = self.categorias.manuales(marcas)
            if agotado:
                nuevas += [self.categorias.categoria("reintento", reintentos - 1),
                           self.categorias.revision("reintentos_agotados")]
            else:
                nuevas.append(self.categorias.categoria("reintento", reintentos))
            if self._escribir(mensaje_id, version, nuevas):
                log.warning("mensaje %s id_externo=%s reintentos=%d motivo=%s", "a revisión" if agotado else "aplazado",
                            mensaje.id_externo, reintentos, motivo)
                return not agotado
        return True

    def cerrar(self, mensaje: MensajeEntrada, cierre: Cierre) -> str | None:
        """Relee el estado, escribe el desenlace si el reclamo sigue siendo propio y mueve si corresponde."""
        mensaje_id = self._id(mensaje.id_externo)
        objetivo = self.categorias.de_cierre(cierre)
        for _ in range(_INTENTOS_ESCRITURA):
            estado = self._estado(mensaje_id)
            if estado is None:
                return None
            version, marcas = estado
            if set(objetivo) <= set(marcas):
                break
            if not self._propio(marcas, mensaje):
                log.info("cierre omitido: el mensaje cambió de dueño id_externo=%s", mensaje.id_externo)
                return None
            if self._escribir(mensaje_id, version,
                              self.categorias.manuales(marcas) + self.categorias.historial(marcas) + objetivo):
                break
        else:
            return None
        if cierre.ingreso is None or not self._cfg.carpeta_procesadas or not self._puede_mover():
            return mensaje.id_externo
        return self._mover(mensaje_id)

    def _candidato(self, item: dict, reubicar: bool = True) -> MensajeEntrada | None:
        marcas = tuple(item.get("categories") or ())
        desenlace = self.categorias.desenlace(marcas)
        if desenlace:
            if reubicar and desenlace != "revision" and self._cfg.carpeta_procesadas and self._puede_mover():
                self._reubicar(item["id"])
            return None
        reclamos = self.categorias.contador(marcas, "en_proceso")
        if reclamos and not self._vencido(item.get("lastModifiedDateTime")):
            return None
        return MensajeEntrada(id_externo=PREFIJO_ID + item["id"], hilo=item.get("conversationId"),
                              recibido_en=_momento(item.get("receivedDateTime")),
                              version=item.get("@odata.etag"), marcas=marcas, reclamos=reclamos,
                              reintentos=self.categorias.contador(marcas, "reintento"),
                              remitente=((item.get("from") or {}).get("emailAddress") or {}).get("address"),
                              asunto=item.get("subject"))

    def _propio(self, marcas: list[str], mensaje: MensajeEntrada) -> bool:
        if self.categorias.desenlace(marcas):
            return False
        reclamos = self.categorias.de_clave(marcas, "en_proceso")
        if mensaje.reclamos == 0:
            return not reclamos
        return [str(mensaje.reclamos), self.token_reclamo] in reclamos

    def _vencido(self, modificado: str | None) -> bool:
        momento = _momento(modificado)
        return momento is None or self._reloj() - momento >= timedelta(seconds=self._cfg.reclamo_vence_s)

    def _estado(self, mensaje_id: str) -> tuple[str | None, list[str]] | None:
        r = self._pedir("GET", f"{self._ruta(mensaje_id)}?$select=categories", aceptar=frozenset({404}))
        if r.status_code == 404:
            return None
        datos = r.json()
        return datos.get("@odata.etag"), list(datos.get("categories") or [])

    def _escribir(self, mensaje_id: str, version: str | None, categorias: list[str]) -> bool:
        encabezados = {"Prefer": "return=minimal"}
        if version:
            encabezados["If-Match"] = version
        r = self._pedir("PATCH", self._ruta(mensaje_id), json={"categories": categorias},
                        encabezados=encabezados, aceptar=_CONFLICTO | {404})
        return r.status_code < 300

    def _mover(self, mensaje_id: str) -> str | None:
        r = self._pedir("POST", f"{self._ruta(mensaje_id)}/move",
                        json={"destinationId": self._cfg.carpeta_procesadas}, aceptar=frozenset({404}))
        if r.status_code == 404:
            return None
        self._movidos += 1
        nuevo = (r.json() if r.content else {}).get("id") or mensaje_id
        return PREFIJO_ID + nuevo

    def _reubicar(self, mensaje_id: str) -> None:
        """Mensaje con desenlace que quedó en la carpeta de entrada (falló el movimiento anterior)."""
        try:
            self._mover(mensaje_id)
        except httpx.HTTPError as error:
            log.warning("no se pudo mover un mensaje con desenlace error=%s", type(error).__name__)

    def _url_listado(self) -> str:
        url = (f"/users/{self._buzon}/mailFolders/{quote(self._cfg.carpeta_entrada)}/messages"
               f"?$select={_SELECT}&$orderby=receivedDateTime asc&$top={_TAMANO_PAGINA}")
        if self._cfg.ventana_dias > 0:
            desde = self._reloj() - timedelta(days=self._cfg.ventana_dias)
            url += f"&$filter=receivedDateTime ge {desde.strftime('%Y-%m-%dT%H:%M:%SZ')}"
        return url

    def _ruta(self, mensaje_id: str) -> str:
        return f"/users/{self._buzon}/messages/{quote(mensaje_id, safe='')}"

    @staticmethod
    def _id(id_externo: str) -> str:
        if not id_externo.startswith(PREFIJO_ID):
            raise ValueError("id externo de otra fuente")
        return id_externo.removeprefix(PREFIJO_ID)

    @staticmethod
    def _solicitud(mensaje_id: str, mime: bytes, recibido_en: datetime | None) -> tuple[Solicitud, dict[str, bytes]]:
        """La fecha de recepción es la de llegada al buzón (receivedDateTime), no la de descarga."""
        correo = parsear_correo(mime)
        anexos = [(a.nombre, a.contenido, a.tipo_mime_declarado) for a in correo.adjuntos]
        return crear_solicitud(Canal.CORREO, remitente=correo.remitente, remitente_nombre=correo.remitente_nombre,
                               asunto=correo.asunto, cuerpo=correo.cuerpo,
                               cuerpo_html=correo.cuerpo_html, anexos=anexos, id_externo=f"{PREFIJO_ID}{mensaje_id}",
                               cuerpo_texto_plano=correo.texto_plano_omitido,
                               respuesta_automatica=correo.respuesta_automatica,
                               recibido_en=recibido_en, enviado_en=fecha_de_encabezado(correo.fecha),
                               autenticacion_remitente=correo.autenticacion)

    def _pedir(self, metodo: str, ruta: str, *, json: dict | None = None, encabezados: dict[str, str] | None = None,
               aceptar: frozenset[int] = frozenset()) -> httpx.Response:
        url = ruta if ruta.startswith("https://") else GRAPH + ruta
        if not url.startswith(GRAPH + "/"):
            raise ValueError("Graph devolvió una dirección que no es la suya")
        for intento in range(self._cfg.intentos):
            headers = {"Authorization": f"Bearer {self._vigente()}", **(encabezados or {})}
            if self._cfg.ids_inmutables:
                headers["Prefer"] = ", ".join(filter(None, ['IdType="ImmutableId"', headers.get("Prefer")]))
            respuesta = self._http.request(metodo, url, json=json, headers=headers)
            if respuesta.status_code == 401 and intento == 0:
                self._token = None
                continue
            if respuesta.status_code in _REINTENTABLES and intento < self._cfg.intentos - 1:
                self._dormir(self._espera(respuesta, intento))
                continue
            if respuesta.status_code in aceptar:
                return respuesta
            respuesta.raise_for_status()
            return respuesta
        respuesta.raise_for_status()
        return respuesta

    def _espera(self, respuesta: httpx.Response, intento: int) -> float:
        try:
            sugerida = float(respuesta.headers.get("Retry-After", ""))
        except ValueError:
            sugerida = 2.0 ** intento
        return min(max(sugerida, 0.0), self._cfg.espera_maxima_s)

    def _vigente(self) -> str:
        if self._token and time.monotonic() < self._vence:
            return self._token
        r = self._http.post(
            f"https://login.microsoftonline.com/{quote(self._cfg.tenant_id)}/oauth2/v2.0/token",
            data={"grant_type": "client_credentials", "client_id": self._cfg.client_id,
                  "client_secret": self._cfg.client_secret, "scope": "https://graph.microsoft.com/.default"})
        r.raise_for_status()
        datos = r.json()
        self._token = datos["access_token"]
        self._vence = time.monotonic() + max(int(datos.get("expires_in", 3600)) - 120, 60)
        return self._token


def _momento(valor: str | None) -> datetime | None:
    """Momento ISO 8601 de Graph (`...Z`) en UTC; None si falta o no es válido."""
    try:
        momento = datetime.fromisoformat(valor.replace("Z", "+00:00")) if valor else None
    except ValueError:
        return None
    return momento.astimezone(timezone.utc) if momento and momento.tzinfo else None
