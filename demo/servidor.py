"""Servidor HTTP de la demostración (solo biblioteca estándar)."""
from __future__ import annotations

import hmac
import ipaddress
import json
import logging
import mimetypes
import re
import secrets
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from demo import cierre, edicion, entorno, presentacion, reclasificaciones, vista
from demo.buzon import ORIGEN
from demo.llaves import AUTOMATICO, LlaveApagada, LlaveNoDisponible
from demo.motor import Motor
from demo.radicacion_real import CERRADO, NoSeRadica
from radicacion.adaptadores.buzon_lectura import BuzonNoDisponible
from radicacion.parametros import AJUSTES
from radicacion.texto import plegar

log = logging.getLogger(__name__)
ESTATICOS = Path(__file__).resolve().parents[1] / "radicacion" / "pantalla" / "static"
_TIPOS = {".woff2": "font/woff2", ".svg": "image/svg+xml", ".ico": "image/x-icon", ".webmanifest": "application/manifest+json"}
_NOMBRE_SEGURO = re.compile(r"^[A-Za-z0-9_.-]{1,120}$")
_ID_CORRIDA = re.compile(r"^[a-z0-9-]{1,80}$")
_ID_DOCUMENTO = re.compile(r"^[A-Za-z0-9_-]{1,64}(:\d{1,4}){0,6}$", re.ASCII)
_NUMERO = re.compile(r"^[0-9]{1,6}$")

ANFITRIONES = {"localhost", "127.0.0.1"}
ENCABEZADO_SESION = "X-Sesion"
_MARCA_SESION = "__SESION__"
_SIN_DATOS_S = 30
_SERVIDOS = frozenset({".css", ".js", ".svg", ".png", ".ico", ".woff2", ".webmanifest"})
_PROPIO = ("same-origin", "none")
_CSP_PAGINA = ("default-src 'none'; script-src 'self'; style-src 'self'; style-src-attr 'unsafe-inline'; "
               "img-src 'self' data:; font-src 'self'; connect-src 'self'; manifest-src 'self'; base-uri 'none'; "
               "form-action 'none'; frame-ancestors 'none'")
_CSP_DATOS = "default-src 'none'; frame-ancestors 'none'; sandbox"
_SIEMPRE = {"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
            "Cross-Origin-Opener-Policy": "same-origin", "Cross-Origin-Resource-Policy": "same-origin",
            "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()"}
ACCIONES_BUZON = {"agregar": lambda b, _: b.agregar(), "otra": lambda b, _: b.otra_forma(),
                  "cancelar": lambda b, _: b.cancelar(), "ver": lambda b, i: b.ver(i),
                  "reconectar": lambda b, i: b.reconectar(i), "desconectar": lambda b, i: b.desconectar(i),
                  "quitar": lambda b, i: b.quitar(i), "carpeta": lambda b, i: b.elegir(i),
                  "destino": lambda b, i: b.destino(i)}
_MAX_CUERPO = 4096
ACCIONES_CASO = {"radicar": lambda m, c, q: m.radicar(c.id, q or None), "cerrar": lambda m, c, q: cierre.cerrar(m, c.id, q or None),
                 "mover": lambda m, c, _: m.buzon.mover(c.caso_id),
                 "devolver": lambda m, c, _: m.buzon.devolver(c.caso_id),
                 "liberar": lambda m, c, _: m.radicaciones.liberar(c.caso_id)}


def _ve_buzon(motor: Motor, consulta: dict) -> bool:
    return motor.buzon is not None and motor.buzon.conectado and not consulta.get("guardados")


def bandeja(motor: Motor, del_buzon: bool) -> list[dict]:
    """Mensajes de la bandeja como en un cliente de correo: remitente, asunto, extracto, fecha y adjuntos."""
    en_curso = _en_curso(motor)
    if del_buzon:
        return [_del_buzon(motor, m, en_curso) for m in motor.buzon.lista()]
    return [_item(motor, caso, en_curso) for caso in list(motor.casos.values())
            if caso.origen not in ("buzon", reclasificaciones.ORIGEN)]


def pendientes_pqrd(motor: Motor) -> dict | None:
    r = motor.reclasificaciones
    if r is None:
        return None
    en_curso = _en_curso(motor)
    return {**r.estado(), "lista": [{**_item(motor, motor.casos[c], en_curso),
                                     "pqrd": r.resumen(motor.casos[c])} for c in r.lista()]}


def formulario_web(motor: Motor) -> dict | None:
    f = getattr(motor, "formulario_web", None)
    return f.estado() if f is not None else None


CONSULTAS = ("reclasificaciones", "formulario_web")


def _consulta(motor: Motor, cual: str):
    return {"reclasificaciones": motor.reclasificaciones, "formulario_web": getattr(motor, "formulario_web", None)}.get(cual)


def radicacion(motor: Motor, caso_id: str) -> dict | None:
    """Lo radicado de un correo del buzón y dónde está el correo. None en los casos del histórico."""
    if motor.casos[caso_id].origen != ORIGEN:
        return None
    r = motor.radicaciones.de(caso_id) or {}
    resultado = r.get("resultado") or {}
    motivos = [f"{vista.etiqueta(x['campo'])}: {presentacion.legible(x['motivo'])}" for x in resultado.get("rechazos") or []]
    if not motivos and r.get("estado") == "sin_radicar":
        motivos = [r.get("motivo") or presentacion.legible(resultado.get("motivo") or "") or "No se envió."]
    return {"estado": r.get("estado"), "numero": r.get("numero"), "momento": r.get("momento"), "motivos": motivos,
            "cierre": (r.get("cierre") or {}).get("texto") if r.get("estado") == CERRADO else None,
            "anexos_pendientes": len(resultado.get("adjuntos_pendientes") or []), "sin_mover": r.get("sin_mover"),
            "corregidos": r.get("corregidos") or [],
            "correo": motor.buzon.movimiento(caso_id) if motor.buzon else None}


def ediciones(motor: Motor, caso_id: str) -> dict:
    return {k: {"valor": v, "mostrar": vista.valor_legible(k, v) if v else ""} for k, v in motor.ediciones.de(caso_id).items()}


def mensaje(motor: Motor, caso_id: str) -> dict:
    """El mensaje de un caso, esté o no en la parte de la bandeja que se ve."""
    return _item(motor, motor.casos[caso_id], _en_curso(motor))


def _en_curso(motor: Motor) -> set[str]:
    return {c.caso_id for c in list(motor.corridas.values()) if c.estado == "en_curso"} | set(motor.trayendo)


def _del_buzon(motor: Motor, m: dict, en_curso: set[str]) -> dict:
    if m["id"] in motor.casos:
        return {**_item(motor, motor.casos[motor.original(m["id"])], en_curso), "recibido": m["fecha"]}
    return {"id": m["id"], "origen": "buzon", "titulo": "", "que_muestra": "", "canal": vista.CANALES["correo"],
            "canal_codigo": "correo", "de": m["de"], "asunto": m["asunto"], "extracto": m["extracto"],
            "recibido": m["fecha"], "adjuntos": m.get("adjuntos", []), "con_adjuntos": m["con_adjuntos"],
            "escaneados": None, "con_verdad": False, "en_curso": m["id"] in en_curso, "sin_avance": m["id"] in en_curso, "corrida": None, "vista": None, "fallo": False,
            "procesado_en": None, "duracion_s": None, "resultado": presentacion.resumen_caso(None)}


def _pagina(motor: Motor, items: list[dict], consulta: dict) -> tuple[list[dict], dict[str, int]]:
    """Los mensajes que se ven: con el buzón conectado, los que coinciden con la búsqueda y hasta donde se ha bajado."""
    if not _ve_buzon(motor, consulta):
        return presentacion.por_grupos(items, len(items))
    palabras = plegar(consulta.get("buscar", [""])[0]).split()
    if palabras:
        items = [i for i in items if all(p in plegar(" ".join(str(x or "") for x in (
            i["de"]["nombre"], i["de"]["correo"], i["asunto"], i["extracto"], *(a["nombre"] for a in i["adjuntos"]))))
            for p in palabras)]
    visibles, grupos = presentacion.por_grupos(items, max(_entero(consulta.get("cantidad", [""])[0], 50), 1))
    motor.buzon.detallar([i["id"] for i in visibles if i["id"] not in motor.casos])
    return visibles, grupos


def _item(motor: Motor, caso, en_curso: set[str]) -> dict:
    r = caso.resumen
    primero = motor.primero(caso.id)
    ultima = motor.ultimas.get(primero)
    escaneados = None
    if ultima is not None and ultima.resultado and ultima.resultado.get("correo"):
        escaneados = any(a["escaneado"] for a in ultima.resultado["correo"]["adjuntos"])
    return {"id": caso.id, "origen": caso.origen, "titulo": caso.titulo, "que_muestra": caso.que_muestra,
            "canal": vista.CANALES.get(caso.canal, caso.canal), "canal_codigo": caso.canal,
            "de": r.get("de"), "asunto": r.get("asunto"), "extracto": r.get("extracto"),
            "recibido": r.get("fecha"), "adjuntos": r.get("adjuntos", []),
            "con_adjuntos": bool(r.get("adjuntos")), "escaneados": escaneados,
            "con_verdad": caso.verdad is not None, "en_curso": primero in en_curso,
            "corrida": ultima.id if ultima is not None else None, "vista": motor.vigente(primero),
            "fallo": motor.fallo(primero), "radicado": (decidido := motor.radicaciones.de(primero) or {}).get("numero"),
            "cerrado": (decidido.get("cierre") or {}).get("texto") if decidido.get("estado") == CERRADO else None,
            "procesado_en": ultima.terminada_en if ultima is not None else None,
            "duracion_s": ultima.duracion_s if ultima is not None else None,
            "asociado_a": _otro(motor, primero) if primero != caso.id else None,
            "asociados": [_otro(motor, a) for a in motor.asociados(caso.id)],
            "resultado": presentacion.resumen_caso(ultima.resultado if ultima is not None else None)}


def _otro(motor: Motor, caso_id: str) -> dict:
    r = motor.casos[caso_id].resumen
    return {"id": caso_id, "de": r.get("de"), "asunto": r.get("asunto"), "recibido": r.get("fecha"),
            "adjuntos": len(r.get("adjuntos") or [])}


class SoloEsteEquipo(ValueError):
    pass


class PedidoNoValido(ValueError):
    pass


def _entero(texto: str | None, defecto: int) -> int:
    if not texto:
        return defecto
    if not _NUMERO.match(texto):
        raise PedidoNoValido(texto)
    return int(texto)


def _estatico(partes: list[str]) -> Path | None:
    if not all(_NOMBRE_SEGURO.match(p) and not p.startswith(".") for p in partes):
        return None
    ruta = ESTATICOS.joinpath(*partes).resolve()
    return ruta if ruta.suffix in _SERVIDOS and ruta.is_relative_to(ESTATICOS.resolve()) else None


def _ajustes(motor: Motor) -> dict[str, float]:
    return {nombre: motor.ajustes.vigente(p) for nombre, p in AJUSTES.items()}


def crear_manejador(motor: Motor, ia_real: bool, aviso: str | None = None, sesion: str | None = None):
    sesion = sesion or secrets.token_urlsafe(32)

    class Manejador(BaseHTTPRequestHandler):
        timeout = _SIN_DATOS_S

        def version_string(self) -> str:
            return "Demostracion"

        def log_message(self, formato, *args):
            return

        def handle(self) -> None:
            with suppress(ConnectionError, TimeoutError):
                super().handle()

        def end_headers(self) -> None:
            for nombre, valor in _SIEMPRE.items():
                self.send_header(nombre, valor)
            super().end_headers()

        def send_error(self, code, message=None, explain=None) -> None:
            self._json({"error": "pedido no válido"}, code)

        def _enviar(self, estado: int, tipo: str, cuerpo: bytes, csp: str = _CSP_DATOS, **encabezados: str) -> None:
            self.send_response(estado)
            self.send_header("Content-Type", tipo)
            self.send_header("Content-Length", str(len(cuerpo)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", csp)
            for nombre, valor in encabezados.items():
                self.send_header(nombre, valor)
            self.end_headers()
            self.wfile.write(cuerpo)

        def _json(self, datos, estado: int = 200, **encabezados: str) -> None:
            self._enviar(estado, "application/json; charset=utf-8",
                         json.dumps(datos, ensure_ascii=False, default=str).encode("utf-8"), **encabezados)

        def _inicio(self) -> None:
            html = (ESTATICOS / "index.html").read_text(encoding="utf-8").replace(_MARCA_SESION, sesion)
            self._enviar(200, "text/html; charset=utf-8", html.encode("utf-8"), _CSP_PAGINA)

        def _archivo(self, ruta: Path | None) -> None:
            if ruta is None or not ruta.is_file():
                self._json({"error": "no encontrado"}, 404)
                return
            tipo = _TIPOS.get(ruta.suffix) or mimetypes.guess_type(ruta.name)[0] or "application/octet-stream"
            self._enviar(200, tipo + ("; charset=utf-8" if tipo.startswith("text/") or tipo.endswith("javascript")
                                      else ""), ruta.read_bytes())

        def _imagen(self, ruta: Path | None) -> None:
            if ruta is None or ruta.suffix != ".png" or not ruta.is_file():
                self._json({"error": "no encontrado"}, 404)
            else:
                self._enviar(200, "image/png", ruta.read_bytes())

        def _corrida(self, corrida_id: str):
            return motor.corrida(corrida_id) if _ID_CORRIDA.match(corrida_id) else None

        def _de_este_equipo(self) -> bool:
            """Otra página abierta en el navegador no puede leer la bandeja ni pedir nada."""
            if self._propia():
                return True
            self._json({"error": "no permitido"}, 403)
            return False

        def _propia(self) -> bool:
            anfitriones = self.headers.get_all("Host") or []
            if len(anfitriones) != 1 or anfitriones[0].rsplit(":", 1)[0] not in ANFITRIONES:
                return False
            origen, sitio = self.headers.get("Origin"), self.headers.get("Sec-Fetch-Site")
            if origen is not None and origen != f"http://{anfitriones[0]}":
                return False
            if self.command == "POST":
                return sitio in (None, "same-origin") and hmac.compare_digest(
                    (self.headers.get(ENCABEZADO_SESION) or "").encode(), sesion.encode())
            if [p for p in urlsplit(self.path).path.split("/") if p][:1] == ["api"]:
                return sitio is None or sitio in _PROPIO
            return sitio is None or sitio in _PROPIO or (self.headers.get("Sec-Fetch-Mode") == "navigate"
                                                         and self.headers.get("Sec-Fetch-Dest") == "document")

        def _no_permitido(self) -> None:
            self._json({"error": "método no permitido"}, 405, Allow="GET, POST")

        do_HEAD = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_TRACE = do_CONNECT = _no_permitido  # noqa: N815

        def do_GET(self) -> None:  # noqa: N802
            if not self._de_este_equipo():
                return
            url = urlsplit(self.path)
            partes = [p for p in url.path.split("/") if p]
            try:
                if not partes:
                    self._inicio()
                elif partes == ["favicon.ico"]:
                    self._archivo(ESTATICOS / "marca" / "favicon.ico")
                elif partes[0] == "static" and len(partes) in (2, 3):
                    self._archivo(_estatico(partes[1:]))
                elif partes == ["api", "estado"]:
                    consulta = parse_qs(url.query)
                    items = bandeja(motor, _ve_buzon(motor, consulta))
                    visibles, grupos = _pagina(motor, items, consulta)
                    self._json({"ia": {"real": ia_real, "rotulo": "IA activa" if ia_real
                                       else "IA apagada (prueba)"},
                                "ajustes": _ajustes(motor), "origen": "externo" if motor.externos else "ficticio",
                                "aviso": aviso, "bandeja": visibles, "grupos": grupos,
                                "coinciden": sum(grupos.values()),
                                "buzon": motor.buzon.estado() if motor.buzon else None, "llaves": motor.llaves.estado(),
                                "automatico": motor.automatico.estado(), "reclasificaciones": pendientes_pqrd(motor),
                                "formulario_web": formulario_web(motor),
                                "resumen": presentacion.resumen_bandeja(items)})
                elif partes == ["api", "llaves"]:
                    self._json(motor.llaves.estado())
                elif len(partes) == 3 and partes[:2] == ["api", "corridas"]:
                    corrida = self._corrida(partes[2])
                    self._json(self._corrida_completa(corrida) if corrida else {"error": "no encontrado"},
                               200 if corrida else 404)
                elif len(partes) == 4 and partes[:2] == ["api", "corridas"] and partes[3] == "eventos":
                    corrida = self._corrida(partes[2])
                    if corrida is None:
                        self._json({"error": "no encontrado"}, 404)
                    else:
                        self._en_vivo(corrida, _entero(self.headers.get("Last-Event-ID"), 0))
                elif len(partes) == 4 and partes[:2] == ["api", "corridas"] and partes[3] == "pagina":
                    q = parse_qs(url.query)
                    documento, numero = q.get("documento", [""])[0], q.get("numero", ["1"])[0]
                    corrida = self._corrida(partes[2])
                    ruta = motor.pagina(corrida.id, documento, int(numero)) if corrida and _ID_DOCUMENTO.match(
                        documento) and _NUMERO.match(numero) else None
                    self._imagen(ruta)
                elif len(partes) == 5 and partes[:2] == ["api", "corridas"] and partes[3] == "imagen":
                    corrida = self._corrida(partes[2])
                    if corrida is None or not _NOMBRE_SEGURO.match(partes[4]) or not partes[4].endswith(".png"):
                        self._json({"error": "no encontrado"}, 404)
                    else:
                        self._imagen(motor.imagen(corrida.id, partes[4]))
                elif len(partes) == 4 and partes[:2] == ["api", "corridas"] and partes[3] == "opciones":
                    corrida = self._corrida(partes[2])
                    campo = parse_qs(url.query).get("campo", [""])[0]
                    self._json({"opciones": edicion.opciones(campo, motor.actuales(corrida.id))} if corrida
                               else {"error": "no encontrado"}, 200 if corrida else 404)
                elif len(partes) == 4 and partes[:2] == ["api", "corridas"] and partes[3] == "cita":
                    q = parse_qs(url.query)
                    uno = lambda k: (q.get(k, [""])[0] or None)  # noqa: E731
                    self._json(motor.ubicar(partes[2], uno("documento") or "", _entero(uno("pagina"), 1),
                                            (uno("cita") or "")[:2000] or None, (uno("valor") or "")[:300] or None,
                                            (uno("mostrado") or "")[:300] or None)
                               if self._corrida(partes[2]) else {"estado": "no_ubicada", "motivo": "caso no disponible"})
                else:
                    self._json({"error": "no encontrado"}, 404)
            except PedidoNoValido:
                self._json({"error": "pedido no válido"}, 400)
            except Exception as error:
                log.error("error en la solicitud ruta=%s error=%s", url.path, type(error).__name__)
                self._json({"error": type(error).__name__}, 500)

        def do_POST(self) -> None:  # noqa: N802
            if not self._de_este_equipo():
                return
            url = urlsplit(self.path)
            partes = [p for p in url.path.split("/") if p]
            try:
                if len(partes) == 3 and partes[:2] == ["api", "buzon"] and motor.buzon and partes[2] in ACCIONES_BUZON:
                    ACCIONES_BUZON[partes[2]](motor.buzon, parse_qs(url.query).get("id", [""])[0])
                    self._json(motor.buzon.estado())
                elif len(partes) == 3 and partes[:2] == ["api", "reintentar"] and _consulta(motor, partes[2]):
                    _consulta(motor, partes[2]).reintentar()
                    self._json(pendientes_pqrd(motor) if partes[2] == "reclasificaciones" else formulario_web(motor))
                elif len(partes) == 3 and partes[:2] == ["api", "reintentar"] and partes[2] in CONSULTAS:
                    self._json({"error": "flujo no activo"}, 404)
                elif partes == ["api", "ajustes"]:
                    consulta = parse_qs(url.query)
                    for nombre in AJUSTES:
                        if nombre in consulta:
                            motor.ajustes.cambiar(AJUSTES[nombre], int(consulta[nombre][0]) / 100, "demo", "pantalla")
                    self._json(_ajustes(motor))
                elif len(partes) == 3 and partes[:2] == ["api", "llaves"]:
                    consulta = parse_qs(url.query)
                    encender = consulta.get("activa", [""])[0] == "si"
                    if partes[2] != AUTOMATICO:
                        motor.llaves.poner(partes[2], encender)
                    elif encender:
                        motor.automatico.encender()
                    else:
                        motor.automatico.apagar()
                    self._json(motor.llaves.estado())
                elif len(partes) == 4 and partes[:2] == ["api", "corridas"] and partes[3] in ACCIONES_CASO and motor.buzon \
                        and (corrida := self._corrida(partes[2])):
                    eleccion = parse_qs(url.query).get("tipo_solicitud" if partes[3] == "radicar" else "categoria", [""])
                    ACCIONES_CASO[partes[3]](motor, corrida, eleccion[0][:60])
                    self._json(radicacion(motor, corrida.caso_id))
                elif len(partes) == 4 and partes[:2] == ["api", "corridas"] and partes[3] == "campo" \
                        and (corrida := self._corrida(partes[2])):
                    pedido = self._cuerpo_json()
                    valor = (pedido or {}).get("valor")
                    if pedido is None:
                        self._json({"error": "pedido demasiado grande"}, 413)
                    elif not isinstance(pedido.get("campo"), str) or not (valor is None or isinstance(valor, str)):
                        self._json({"error": "pedido no válido"}, 400)
                    elif cierre.cerrado(motor, corrida.caso_id):
                        raise NoSeRadica("Este correo se cerró sin radicar: sus datos no se cambian.")
                    else:
                        motor.editar(corrida.id, pedido["campo"], valor)
                        self._json({"ediciones": ediciones(motor, corrida.caso_id)})
                elif len(partes) == 3 and partes[:2] == ["api", "procesar"] and _ID_CORRIDA.match(partes[2]):
                    visto = parse_qs(url.query).get("despues_de", [None])[0]
                    corrida = motor.procesar(partes[2], despues_de=visto)
                    self._json({"corrida": corrida.id})
                elif len(partes) == 4 and partes[:2] == ["api", "corridas"] and partes[3] == "despues":
                    if self._corrida(partes[2]) is None:
                        self._json({"error": "no encontrado"}, 404)
                    else:
                        self._json(motor.despues(partes[2]))
                else:
                    self._json({"error": "no encontrado"}, 404)
            except edicion.ValorNoValido as error:
                self._json({"error": str(error)}, 422)
            except (BuzonNoDisponible, LlaveApagada, LlaveNoDisponible, NoSeRadica) as error:
                self._json({"error": str(error)}, 409)
            except KeyError:
                self._json({"error": "no encontrado"}, 404)
            except Exception as error:
                log.error("error en la solicitud error=%s", type(error).__name__)
                self._json({"error": type(error).__name__}, 500)

        def _cuerpo_json(self) -> dict | None:
            declarado = self.headers.get("Content-Length") or "0"
            if not (declarado.isascii() and declarado.isdigit()):
                return {}
            if len(declarado) > 6 or int(declarado) > _MAX_CUERPO:
                return None
            if self.headers.get_content_type() != "application/json" or not int(declarado):
                return {}
            try:
                datos = json.loads(self.rfile.read(int(declarado)))
            except (ValueError, RecursionError):
                return {}
            return datos if isinstance(datos, dict) else {}

        def _estado(self, corrida) -> dict:
            return {"id": corrida.id, "caso": corrida.caso_id, "estado": corrida.estado, "etapa": corrida.etapa,
                    "antes": motor.antes(corrida), "error": corrida.error}

        def _corrida_completa(self, corrida) -> dict:
            terminada = corrida.estado == "terminada"
            return presentacion.corrida({
                **self._estado(corrida), "duracion_s": corrida.duracion_s, "procesado_en": corrida.terminada_en,
                "pasos": motor.pasos(corrida) if corrida.estado != "en_curso" else [],
                "resultado": corrida.resultado if terminada else None, "despues": corrida.contexto.get("despues"),
                "radicacion": radicacion(motor, corrida.caso_id), "mensaje": mensaje(motor, corrida.caso_id),
                "ediciones": ediciones(motor, corrida.caso_id), "editables": sorted(edicion.editables())})

        def _en_vivo(self, corrida, desde: int) -> None:
            """Cada evento en cuanto ocurre. Si la conexión se cae, el navegador la retoma desde el último que recibió."""
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", _CSP_DATOS)
            self.end_headers()

            def enviar(datos, tipo: str = "message", n: int | None = None) -> None:
                marca = f"id: {n}\n" if n is not None else ""
                self.wfile.write(f"{marca}event: {tipo}\ndata: {json.dumps(datos, ensure_ascii=False, default=str)}\n\n"
                                 .encode())
                self.wfile.flush()

            try:
                for novedad in motor.gestor.seguir(corrida.trabajo_id, desde) if corrida.trabajo_id else ():
                    if isinstance(novedad, list):
                        visibles = [v for v in map(presentacion.evento, novedad) if v]
                        enviar(visibles, n=novedad[-1].n)
                    else:
                        enviar(self._estado(corrida), "estado")
                enviar(self._estado(corrida), "fin")
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                self.close_connection = True

    return Manejador


def solo_este_equipo(host: str) -> str:
    try:
        direccion = ipaddress.ip_address("127.0.0.1" if host == "localhost" else host)
    except ValueError:
        direccion = None
    if direccion is None or direccion.version != 4 or not direccion.is_loopback:
        raise SoloEsteEquipo("la demostración solo escucha en este equipo (127.0.0.1)")
    return str(direccion)


def crear_servidor(motor: Motor, host: str = "127.0.0.1", puerto: int = 8080, *,
                   aviso: str | None = None) -> ThreadingHTTPServer:
    """Servidor listo para `serve_forever`. Exige el ambiente local (lo hace también el motor)."""
    cfg = entorno.exigir_local()
    sesion = secrets.token_urlsafe(32)
    servidor = ThreadingHTTPServer((solo_este_equipo(host), puerto), crear_manejador(
        motor, entorno.ia_real(cfg, casos_externos=motor.externos), aviso, sesion))
    servidor.daemon_threads = True
    servidor.sesion = sesion
    return servidor
