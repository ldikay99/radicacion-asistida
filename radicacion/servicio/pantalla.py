import asyncio
import io
import json
import re
import threading
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable
from email.utils import parseaddr
from pathlib import Path
from types import SimpleNamespace
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse, StreamingResponse

from radicacion.dominio.modelos import EstadoSolicitud, Solicitud, ahora
from radicacion.p2_analisis.correcciones import editables
from radicacion.p2_analisis.radicacion import cerrado_sin_radicar, por_verificar, ya_radicado
from radicacion.puertos import OriginalNoDisponible
from radicacion.servicio.casos import CASO

ESTATICOS = Path(__file__).resolve().parents[1] / "pantalla" / "static"
CSP_PAGINA = ("default-src 'none'; script-src 'self'; style-src 'self'; style-src-attr 'unsafe-inline'; "
              "img-src 'self' data:; font-src 'self'; connect-src 'self'; manifest-src 'self'; base-uri 'none'; "
              "form-action 'none'; frame-ancestors 'none'")
_TIPOS = {".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".svg": "image/svg+xml",
          ".png": "image/png", ".ico": "image/x-icon", ".woff2": "font/woff2",
          ".webmanifest": "application/manifest+json"}
_NOMBRE = re.compile(r"[A-Za-z0-9_.-]{1,120}")
_IMAGEN = re.compile(r"([A-Za-z0-9_]{1,200})-(\d{1,4})(-mini)?\.png")
_ID = re.compile(r"[A-Za-z0-9_.:=+/-]{1,512}")
_PQRD = "reclasificacion"
PAUSA_AVANCE_S = 0.25
PAUSA_ESTADO_S = 2.0
MAXIMO_AVANCE_S = 3600.0
LEIDAS_S = 10.0


def _tomado(caso) -> bool:
    return caso is not None and caso.reclamado_por is not None and caso.reclamado_hasta is not None \
        and caso.reclamado_hasta > ahora()


class _Sin:
    def __init__(self, objeto: Any = None) -> None:
        self._objeto = objeto

    def carga(self, _: str) -> None:
        return None

    def resumen(self, solicitud_id: str) -> dict | None:
        resumen = getattr(self._objeto, "resumen", None)
        return resumen(solicitud_id) if resumen else None


class _Memoria(OrderedDict):
    def __init__(self, tope: int) -> None:
        super().__init__()
        self._tope, self._candado = tope, threading.Lock()

    def tomar(self, llave: Any, hacer: Callable[[], Any]) -> Any:
        with self._candado:
            if llave in self:
                self.move_to_end(llave)
                return self[llave]
        valor = hacer()
        with self._candado:
            self[llave] = valor
            while len(self) > self._tope:
                self.popitem(last=False)
        return valor


class Pantalla:
    def __init__(self, servicio) -> None:
        from radicacion.pantalla import presentacion, vista

        self.servicio, self.vista, self.presentacion = servicio, vista, presentacion
        casos = servicio.casos
        flujo = casos.flujo
        self.cfg = flujo.cfg
        self.kb = flujo.p2.kb
        self.e = SimpleNamespace(cfg=flujo.cfg, kb=flujo.p2.kb, originales=flujo.p2.originales, catalogo=casos._catalogo,
                                 parametros=flujo.parametros, formulario=_Sin(getattr(flujo.p2, "formulario", None)),
                                 radicacion=_Sin())
        self.ia = {"real": bool(self.cfg.ia_configurada),
                   "rotulo": "IA activa" if self.cfg.ia_configurada else "IA apagada (prueba)"}
        self._resumenes = _Memoria(2000)
        self._documentos = _Memoria(4)
        self._imagenes = self.e.originales.memoria
        self._correos: tuple[float, list[dict]] = (0.0, [])
        self._leidas: tuple[float, list[str]] = (0.0, [])

    def _ultimo(self, sid: str):
        return self.servicio.registro.ultimo(f"{CASO}{sid}")

    def _eventos(self, sid: str) -> list[dict]:
        eventos = getattr(self.servicio.casos.flujo.p2.auditoria, "eventos", None)
        return [e.model_dump(mode="json") for e in sorted(eventos(sid), key=lambda e: e.momento)] if eventos else []

    def _caso_vista(self, solicitud: Solicitud) -> dict:
        canal = solicitud.canal.value
        return {"id": solicitud.id, "titulo": "", "que_muestra": "", "origen": self._origen(solicitud),
                "canal": self.vista.CANALES.get(canal, canal), "con_verdad": False}

    @staticmethod
    def _origen(solicitud: Solicitud) -> str:
        return _PQRD if solicitud.reclasificacion else "buzon"

    @staticmethod
    def _de(solicitud: Solicitud) -> dict:
        nombre, correo = parseaddr(solicitud.remitente or "")
        return {"nombre": nombre or correo or solicitud.remitente, "correo": correo or solicitud.remitente}

    def _correo(self, solicitud: Solicitud) -> dict:
        return {"formato": "correo", "de": self._de(solicitud), "para": [], "cc": [],
                "fecha": solicitud.recibido_en.isoformat(), "asunto": solicitud.asunto or ""}

    def _resultado(self, solicitud: Solicitud, eventos: list[dict]) -> dict:
        return self.vista.armar(self.e, solicitud.id, eventos, self._caso_vista(solicitud), self.ia["real"],
                                self._correo(solicitud))

    def _ligero(self, caso, solicitud: Solicitud) -> tuple[dict | None, bool]:
        llave = (solicitud.id, caso.estado.value, str(caso.estado_desde))

        def hacer() -> tuple[dict | None, bool]:
            por_id = {f.id: f for f in self.kb.fragmentos(solicitud.id)}
            r = {"analisis": self.vista._analisis(self.e, caso, por_id, {}, []),
                 "decision": self.vista._decision(self.e, caso, solicitud),
                 "reclasificacion": self.vista._reclasificacion(self.e, caso, solicitud)
                 if solicitud.reclasificacion else None}
            escaneados = any(x.origen_texto in ("ocr", "ocr_reintento", "vision")
                             for x in self.kb.paginas_leidas(solicitud.id))
            return self.presentacion.resumen_caso(r), escaneados
        return self._resumenes.tomar(llave, hacer)

    def radicacion(self, caso) -> dict:
        salida = {"estado": None, "numero": None, "momento": None, "motivos": [], "cierre": None,
                  "anexos_pendientes": 0, "sin_mover": None, "corregidos": [], "correo": None}
        if caso is None:
            return salida
        r = caso.radicacion
        if cerrado_sin_radicar(caso):
            c = caso.cierre
            categoria = c.subtipo if c and c.tipo_gestion and c.tipo_gestion.value == "no_corresponde" else None
            salida.update(estado="cerrado", cierre=self.presentacion.texto_cierre(categoria, None))
        elif ya_radicado(caso):
            salida.update(estado="radicado", numero=r.numero_radicado, anexos_pendientes=len(r.adjuntos_pendientes))
        elif por_verificar(caso):
            salida.update(estado="por_verificar")
        elif r is not None and not r.exitoso:
            motivos = [f"{self.vista.etiqueta(x.campo)}: {self.presentacion.legible(x.motivo)}" for x in r.rechazos]
            salida.update(estado="sin_radicar",
                          motivos=motivos or [self.presentacion.legible(r.motivo or "") or "No se envió."])
        return salida

    def item(self, solicitud: Solicitud, caso) -> dict:
        ultimo = self._ultimo(solicitud.id)
        pedido = bool(ultimo and ultimo.activo)
        en_curso = pedido or _tomado(caso)
        resumen, escaneados = self._ligero(caso, solicitud) if caso is not None else (None, None)
        rad = self.radicacion(caso)
        cuerpo = " ".join((solicitud.cuerpo or "").split())
        adjuntos = [{"nombre": a.nombre, "tipo": a.tipo_mime_real or a.tipo_mime_declarado,
                     "peso": f"{max(1, round((a.tamano_bytes or 0) / 1024))} KB"} for a in solicitud.anexos]
        return {"id": solicitud.id, "origen": self._origen(solicitud), "titulo": "", "que_muestra": "",
                "canal": self.vista.CANALES.get(solicitud.canal.value, solicitud.canal.value),
                "canal_codigo": solicitud.canal.value, "de": self._de(solicitud), "asunto": solicitud.asunto or "",
                "extracto": cuerpo[:200], "recibido": solicitud.recibido_en.isoformat(), "adjuntos": adjuntos,
                "con_adjuntos": bool(adjuntos), "escaneados": escaneados, "con_verdad": False, "en_curso": en_curso,
                "sin_avance": en_curso and not pedido, "cambio_en": caso.estado_desde.isoformat()
                if caso is not None and caso.estado_desde else None,
                "corrida": solicitud.id, "vista": ultimo.id if ultimo and not ultimo.activo else None,
                "fallo": bool(ultimo and ultimo.estado.value == "fallido"), "radicado": rad["numero"],
                "cerrado": rad["cierre"], "procesado_en": None,
                "duracion_s": None, "asociado_a": None, "asociados": [], "resultado": resumen,
                "pqrd": self._pqrd(solicitud) if solicitud.reclasificacion else None}

    @staticmethod
    def _pqrd(solicitud: Solicitud) -> dict:
        o = solicitud.reclasificacion
        return {"numero_pqrd": o.numero_pqrd, "fecha_pqrd": o.fecha_pqrd.isoformat() if o.fecha_pqrd else None,
                "estado": o.estado, "documentos": len(o.documentos), "correos": len(o.correos)}

    def correos(self) -> list[dict]:
        momento, lista = self._correos
        if time.monotonic() - momento > 30:
            try:
                lista = self.servicio.casos.correos(50)
            except Exception:
                lista = []
            self._correos = (time.monotonic(), lista)
        return [self._sin_leer(m) for m in lista]

    def _en_el_flujo(self, con_caso: set[str]) -> list[dict]:
        """Lo que el flujo del buzón lee en este momento y lo ya leído que espera su análisis."""
        flujo = self.servicio.flujo
        leyendo = [{**self._sin_leer({"id": m.id_externo, "remitente": m.remitente, "asunto": m.asunto,
                                    "recibido_en": m.recibido_en}), "en_curso": True, "sin_avance": True}
                   for m in flujo.leyendo()]
        momento, leidas = self._leidas
        if time.monotonic() - momento > LEIDAS_S:
            try:
                leidas = [p.solicitud_id for p in self.kb.solicitudes_por_analizar(50)]
            except Exception:
                leidas = []
            self._leidas = (time.monotonic(), leidas)
        solicitudes = [self.kb.obtener_solicitud(s) for s in leidas if s not in con_caso]
        return leyendo + [{**self.item(s, None), "en_turno": True} for s in solicitudes if s]

    def _sin_leer(self, m: dict) -> dict:
        return {"id": f"correo:{m['id']}", "origen": "buzon", "titulo": "", "que_muestra": "",
                 "canal": self.vista.CANALES["correo"], "canal_codigo": "correo",
                 "de": {"nombre": parseaddr(m["remitente"] or "")[0] or m["remitente"],
                        "correo": parseaddr(m["remitente"] or "")[1] or m["remitente"]},
                 "asunto": m["asunto"] or "", "extracto": "", "recibido": m["recibido_en"].isoformat() if m["recibido_en"] else "", "adjuntos": [],
                 "con_adjuntos": False, "escaneados": None, "con_verdad": False, "en_curso": False, "corrida": None,
                 "vista": None, "fallo": False, "procesado_en": None, "duracion_s": None,
                 "resultado": None}

    def bandeja(self, cantidad: int, buscar: str) -> dict:
        casos = self.kb.casos_por_estado(list(EstadoSolicitud), 500)
        items, pqrd = [], []
        con_caso: set[str] = set()
        for caso in casos:
            solicitud = self.kb.obtener_solicitud(caso.solicitud_id)
            if solicitud is None:
                continue
            con_caso.add(f"correo:{solicitud.id_externo}")
            item = self.item(solicitud, caso)
            (pqrd if item["origen"] == _PQRD else items).append(item)
        items += self._en_el_flujo({caso.solicitud_id for caso in casos})
        vistos = con_caso | {i["id"] for i in items}
        items += [c for c in self.correos() if c["id"] not in vistos]
        items.sort(key=lambda i: i["recibido"], reverse=True)
        palabras = self._plegar(buscar).split()
        if palabras:
            items = [i for i in items if all(p in self._plegar(" ".join(str(x or "") for x in (
                i["de"]["nombre"], i["de"]["correo"], i["asunto"], i["extracto"]))) for p in palabras)]
        visibles, grupos = self.presentacion.por_grupos(items, cantidad)
        return {"operacion": True, "ia": self.ia, "ajustes": self.servicio.casos.ajustes(), "origen": "externo", "aviso": None,
                "bandeja": visibles, "grupos": grupos, "coinciden": len(items), "buzon": None, "llaves": None,
                "automatico": None, "reclasificaciones": None, "formulario_web": None, "pqrd": pqrd,
                "resumen": self.presentacion.resumen_bandeja(items)}

    @staticmethod
    def _plegar(texto: str) -> str:
        from radicacion.texto import plegar
        return plegar(texto or "")

    def corrida(self, sid: str) -> dict | None:
        solicitud = self.kb.obtener_solicitud(sid)
        if solicitud is None:
            return None
        caso = self.kb.obtener_caso(sid)
        ultimo = self._ultimo(sid)
        en_curso = bool(ultimo and ultimo.activo)
        fallo = bool(ultimo and ultimo.estado.value == "fallido") and (caso is None or caso.sugerencia is None)
        eventos = [] if en_curso else self._eventos(sid)
        nombres = {a.id: a.nombre for a in solicitud.anexos}
        return self.presentacion.corrida({
            **self.estado(sid, ultimo), "estado": "en_curso" if en_curso else "error" if fallo else "terminada",
            "duracion_s": round(ultimo.terminado_en - ultimo.iniciado_en, 1)
            if ultimo and ultimo.terminado_en and ultimo.iniciado_en else None,
            "procesado_en": None,
            "pasos": [] if en_curso else self.vista.linea_de_tiempo(eventos, nombres=nombres),
            "resultado": None if en_curso else self._resultado(solicitud, eventos), "despues": None,
            "radicacion": self.radicacion(caso), "mensaje": self.item(solicitud, caso), "ediciones": {},
            "editables": sorted(editables()) if caso is not None and caso.validacion is not None else []})

    def estado(self, sid: str, trabajo) -> dict:
        activo = bool(trabajo and trabajo.activo)
        return {"id": sid, "caso": sid, "estado": "en_curso" if activo else
                "error" if trabajo and trabajo.estado.value == "fallido" else "terminada",
                "etapa": "recepcion" if activo else "listo",
                "antes": self.servicio.registro.antes(trabajo.id) if activo else 0,
                "error": trabajo.error if trabajo else None}

    async def avance(self, sid: str, desde: int) -> AsyncIterator[str]:
        registro = self.servicio.registro
        trabajo = await asyncio.to_thread(self._ultimo, sid)

        def enviar(datos: Any, tipo: str = "message", n: int | None = None) -> str:
            marca = f"id: {n}\n" if n is not None else ""
            return f"{marca}event: {tipo}\ndata: {json.dumps(datos, ensure_ascii=False, default=str)}\n\n"

        limite, visto_en = time.monotonic() + MAXIMO_AVANCE_S, time.monotonic()
        while trabajo is not None and time.monotonic() < limite and not self.servicio.apagando.is_set():
            trabajo = await asyncio.to_thread(registro.trabajo, trabajo.id)
            if trabajo is None:
                break
            lote = await asyncio.to_thread(registro.eventos, trabajo.id, desde)
            if lote:
                desde, visto_en = lote[-1].n, time.monotonic()
                yield enviar([v for v in map(self.presentacion.evento, lote) if v], n=desde)
                continue
            if not trabajo.activo:
                break
            if time.monotonic() - visto_en >= PAUSA_ESTADO_S:
                visto_en = time.monotonic()
                yield enviar(await asyncio.to_thread(self.estado, sid, trabajo), "estado")
            await asyncio.sleep(PAUSA_AVANCE_S)
        yield enviar(await asyncio.to_thread(lambda: self.estado(sid, self._ultimo(sid))), "fin")

    def imagen(self, sid: str, archivo: str) -> bytes | None:
        hallado = _IMAGEN.fullmatch(archivo)
        if hallado is None:
            return None
        nombre, numero, mini = hallado.group(1), int(hallado.group(2)), bool(hallado.group(3))
        return self._imagenes.tomar(("pagina", sid, archivo), lambda: self._dibujar(sid, nombre, numero, mini))

    def _dibujar(self, sid: str, nombre: str, numero: int, mini: bool) -> bytes | None:
        from radicacion.pantalla import paginas

        solicitud = self.kb.obtener_solicitud(sid)
        if solicitud is None:
            return None
        fragmentos = self.kb.fragmentos(sid)
        documentos = {a.id for a in solicitud.anexos} | {f.documento_id for f in fragmentos}
        documento = next((d for d in documentos if d.replace(":", "_") == nombre), None)
        anexo = next((a for a in solicitud.anexos if documento and a.id == documento.split(":")[0]), None)
        if anexo is None or anexo.bloqueado:
            return None

        def abrir() -> tuple[bytes, str | None]:
            try:
                original = self.e.originales.obtener(sid, anexo)
            except OriginalNoDisponible:
                return b"", None
            return paginas.por_mostrar(original,
                                       anexo.tipo_mime_real or anexo.tipo_mime_declarado, documento.partition(":")[2],
                                       self.vista.claves_de(solicitud, fragmentos, self.cfg), self.vista.MAXIMO_INTERNO)
        contenido, mime = self._documentos.tomar((sid, documento), abrir)
        if not contenido:
            return None
        if ":" not in documento:
            mime = anexo.tipo_mime_real or anexo.tipo_mime_declarado
        imagen = paginas.pagina(contenido, mime, numero)
        if imagen is None:
            return None
        copia = imagen.copy()
        ancho = paginas.ANCHO_MINIATURA if mini else paginas.ANCHO_PAGINA
        copia.thumbnail((ancho, ancho * 3))
        salida = io.BytesIO()
        copia.save(salida, "PNG")
        return salida.getvalue()


def _estatico(ruta: str) -> Path | None:
    partes = ruta.split("/")
    if not 1 <= len(partes) <= 2 or not all(_NOMBRE.fullmatch(p) and not p.startswith(".") for p in partes):
        return None
    archivo = ESTATICOS.joinpath(*partes).resolve()
    if archivo.suffix not in _TIPOS or not archivo.is_relative_to(ESTATICOS.resolve()) or not archivo.is_file():
        return None
    return archivo


def agregar_pantalla(api: FastAPI, servicio, autorizado, cliente, consultas, permisos_de, en_vivo, persona,
                     aperturas) -> None:
    from radicacion.servicio.api import LEER

    pantalla = Pantalla(servicio)
    lee = autorizado(LEER, consultas)

    def caso_valido(sid: str) -> str:
        if not _ID.fullmatch(sid):
            raise HTTPException(404, "el caso no existe")
        return sid

    @api.get("/", include_in_schema=False)
    def raiz() -> RedirectResponse:
        return RedirectResponse("/operacion", 307)

    @api.get("/operacion", include_in_schema=False)
    def pagina() -> Response:
        html = (ESTATICOS / "operacion.html").read_bytes()
        return Response(html, media_type="text/html; charset=utf-8", headers={"Content-Security-Policy": CSP_PAGINA})

    @api.get("/favicon.ico", include_in_schema=False)
    def icono() -> Response:
        return Response((ESTATICOS / "marca" / "favicon.ico").read_bytes(), media_type="image/x-icon")

    @api.get("/static/{ruta:path}", include_in_schema=False)
    def estatico(ruta: str) -> Response:
        archivo = _estatico(ruta)
        if archivo is None:
            raise HTTPException(404, "no encontrado")
        return Response(archivo.read_bytes(), media_type=_TIPOS[archivo.suffix])

    @api.get("/v1/sesion", tags=["Pantalla"])
    def sesion(quien: Annotated[str, Depends(cliente)], pedido: Request) -> dict[str, Any]:
        if "x-persona" in pedido.headers:
            persona(quien, pedido.headers["x-persona"])
        return {"permisos": sorted(permisos_de(quien)), "ia": pantalla.ia,
                "consultas": list(servicio.casos.consultas)}

    @api.get("/v1/pantalla/bandeja", tags=["Pantalla"])
    def bandeja(quien: Annotated[str, Depends(lee)], cantidad: Annotated[int, Query(ge=1, le=500)] = 50,
                buscar: Annotated[str, Query(max_length=200)] = "") -> dict[str, Any]:
        return pantalla.bandeja(cantidad, buscar)

    @api.get("/v1/casos/{solicitud_id}/vista", tags=["Pantalla"])
    def vista(solicitud_id: str, quien: Annotated[str, Depends(lee)]) -> dict[str, Any]:
        with aperturas(quien):
            datos = pantalla.corrida(caso_valido(solicitud_id))
        if datos is None:
            raise HTTPException(404, "el caso no existe")
        return datos

    @api.get("/v1/casos/{solicitud_id}/imagenes/{archivo}", tags=["Pantalla"])
    def imagen(solicitud_id: str, archivo: str, quien: Annotated[str, Depends(lee)]) -> Response:
        with aperturas(quien):
            contenido = pantalla.imagen(caso_valido(solicitud_id), archivo)
        # Sin imagen (un formato que solo se lee como texto), la pantalla muestra el texto de la página.
        return Response(contenido, media_type="image/png") if contenido else Response(status_code=204)

    @api.get("/v1/casos/{solicitud_id}/avance", tags=["Pantalla"])
    async def avance(solicitud_id: str, quien: Annotated[str, Depends(lee)],
                     last_event_id: Annotated[int, Query(ge=0)] = 0) -> StreamingResponse:
        return en_vivo(quien, pantalla.avance(caso_valido(solicitud_id), last_event_id))
