"""Servidor HTTP de la demostración (solo biblioteca estándar)."""
from __future__ import annotations

import json
import logging
import mimetypes
import re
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
from radicacion.texto import plegar

log = logging.getLogger(__name__)
ESTATICOS = Path(__file__).with_name("static")
_TIPOS = {".woff2": "font/woff2", ".svg": "image/svg+xml", ".ico": "image/x-icon", ".webmanifest": "application/manifest+json"}
_NOMBRE_SEGURO = re.compile(r"^[A-Za-z0-9_.-]{1,120}$")
_ID_CORRIDA = re.compile(r"^[a-z0-9-]{1,80}$")
_ID_DOCUMENTO = re.compile(r"^[A-Za-z0-9_-]{1,64}(:\d{1,4}){0,6}$")

ANFITRIONES = {"localhost", "127.0.0.1"}
ACCIONES_BUZON = {"agregar": lambda b, _: b.agregar(), "otra": lambda b, _: b.otra_forma(),
                  "cancelar": lambda b, _: b.cancelar(), "ver": lambda b, i: b.ver(i),
                  "reconectar": lambda b, i: b.reconectar(i), "desconectar": lambda b, i: b.desconectar(i),
                  "quitar": lambda b, i: b.quitar(i), "carpeta": lambda b, i: b.elegir(i),
                  "destino": lambda b, i: b.destino(i)}
_MAX_CUERPO = 4096
ACCIONES_CASO = {"radicar": lambda m, c, _: m.radicar(c.id), "cerrar": lambda m, c, q: cierre.cerrar(m, c.id, q or None),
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
    return {c.caso_id for c in list(motor.corridas.values()) if c.estado == "en_curso"}


def _del_buzon(motor: Motor, m: dict, en_curso: set[str]) -> dict:
    if m["id"] in motor.casos:
        return {**_item(motor, motor.casos[motor.original(m["id"])], en_curso), "recibido": m["fecha"]}
    return {"id": m["id"], "origen": "buzon", "titulo": "", "que_muestra": "", "canal": vista.CANALES["correo"],
            "canal_codigo": "correo", "de": m["de"], "asunto": m["asunto"], "extracto": m["extracto"],
            "recibido": m["fecha"], "adjuntos": m.get("adjuntos", []), "con_adjuntos": m["con_adjuntos"],
            "escaneados": None, "con_verdad": False, "en_curso": False, "corrida": None, "vista": None, "fallo": False,
            "procesado_en": None, "duracion_s": None, "resultado": presentacion.resumen_caso(None)}


def _pagina(motor: Motor, items: list[dict], consulta: dict) -> tuple[list[dict], int]:
    """Los mensajes que se ven: con el buzón conectado, los que coinciden con la búsqueda y hasta donde se ha bajado."""
    if not _ve_buzon(motor, consulta):
        return items, len(items)
    palabras = plegar(consulta.get("buscar", [""])[0]).split()
    if palabras:
        items = [i for i in items if all(p in plegar(" ".join(str(x or "") for x in (
            i["de"]["nombre"], i["de"]["correo"], i["asunto"], i["extracto"], *(a["nombre"] for a in i["adjuntos"]))))
            for p in palabras)]
    visibles = items[:max(int(consulta.get("cantidad", ["50"])[0]), 1)]
    motor.buzon.detallar([i["id"] for i in visibles if i["id"] not in motor.casos])
    return visibles, len(items)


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


def crear_manejador(motor: Motor, umbral: float, ia_real: bool, aviso: str | None = None):
    class Manejador(BaseHTTPRequestHandler):
        server_version = "Demostracion/1.0"

        def log_message(self, formato, *args):
            return

        def handle(self) -> None:
            with suppress(ConnectionError):
                super().handle()

        def _json(self, datos, estado: int = 200) -> None:
            cuerpo = json.dumps(datos, ensure_ascii=False, default=str).encode("utf-8")
            self.send_response(estado)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(cuerpo)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(cuerpo)

        def _archivo(self, ruta: Path) -> None:
            if not ruta.is_file():
                self._json({"error": "no encontrado"}, 404)
                return
            contenido = ruta.read_bytes()
            tipo = _TIPOS.get(ruta.suffix) or mimetypes.guess_type(ruta.name)[0] or "application/octet-stream"
            self.send_response(200)
            self.send_header("Content-Type", tipo + ("; charset=utf-8" if tipo.startswith("text/") or
                                                     tipo.endswith("javascript") else ""))
            self.send_header("Content-Length", str(len(contenido)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(contenido)

        def _corrida(self, corrida_id: str):
            return motor.corrida(corrida_id) if _ID_CORRIDA.match(corrida_id) else None

        def _de_este_equipo(self) -> bool:
            """Otra página abierta en el navegador no puede leer la bandeja ni pedir nada."""
            anfitrion = (self.headers.get("Host") or "").rsplit(":", 1)[0]
            propia = self.headers.get("Sec-Fetch-Site", "none") in ("same-origin", "none")
            if anfitrion in ANFITRIONES and (propia or self.command == "GET" and not self.path.startswith("/api/")):
                return True
            self._json({"error": "no permitido"}, 403)
            return False

        def do_GET(self) -> None:  # noqa: N802
            if not self._de_este_equipo():
                return
            url = urlsplit(self.path)
            partes = [p for p in url.path.split("/") if p]
            try:
                if not partes:
                    self._archivo(ESTATICOS / "index.html")
                elif partes == ["favicon.ico"]:
                    self._archivo(ESTATICOS / "marca" / "favicon.ico")
                elif partes[0] == "static" and len(partes) in (2, 3) and all(_NOMBRE_SEGURO.match(p) for p in partes[1:]):
                    self._archivo(ESTATICOS.joinpath(*partes[1:]))
                elif partes == ["api", "estado"]:
                    consulta = parse_qs(url.query)
                    items = bandeja(motor, _ve_buzon(motor, consulta))
                    visibles, coinciden = _pagina(motor, items, consulta)
                    self._json({"ia": {"real": ia_real, "rotulo": "IA activa" if ia_real
                                       else "IA apagada (prueba)"},
                                "umbral": umbral, "origen": "externo" if motor.externos else "ficticio",
                                "aviso": aviso, "bandeja": visibles, "coinciden": coinciden,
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
                        self._en_vivo(corrida, int(self.headers.get("Last-Event-ID") or 0))
                elif len(partes) == 4 and partes[:2] == ["api", "corridas"] and partes[3] == "pagina":
                    q = parse_qs(url.query)
                    documento, numero = q.get("documento", [""])[0], q.get("numero", ["1"])[0]
                    corrida = self._corrida(partes[2])
                    ruta = motor.pagina(corrida.id, documento, int(numero)) if corrida and _ID_DOCUMENTO.match(
                        documento) and numero.isdigit() else None
                    self._archivo(ruta) if ruta else self._json({"error": "no encontrado"}, 404)
                elif len(partes) == 5 and partes[:2] == ["api", "corridas"] and partes[3] == "imagen":
                    corrida = self._corrida(partes[2])
                    if corrida is None or not _NOMBRE_SEGURO.match(partes[4]) or not partes[4].endswith(".png"):
                        self._json({"error": "no encontrado"}, 404)
                    else:
                        self._archivo(motor.imagen(corrida.id, partes[4]))
                elif len(partes) == 4 and partes[:2] == ["api", "corridas"] and partes[3] == "opciones":
                    corrida = self._corrida(partes[2])
                    campo = parse_qs(url.query).get("campo", [""])[0]
                    self._json({"opciones": edicion.opciones(campo, motor.actuales(corrida.id))} if corrida
                               else {"error": "no encontrado"}, 200 if corrida else 404)
                elif len(partes) == 4 and partes[:2] == ["api", "corridas"] and partes[3] == "cita":
                    q = parse_qs(url.query)
                    uno = lambda k: (q.get(k, [""])[0] or None)  # noqa: E731
                    self._json(motor.ubicar(partes[2], uno("documento") or "", int(uno("pagina") or 1),
                                            (uno("cita") or "")[:2000] or None, (uno("valor") or "")[:300] or None,
                                            (uno("mostrado") or "")[:300] or None)
                               if self._corrida(partes[2]) else {"estado": "no_ubicada", "motivo": "caso no disponible"})
                else:
                    self._json({"error": "no encontrado"}, 404)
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
                elif len(partes) == 3 and partes[:2] == ["api", "llaves"]:
                    consulta = parse_qs(url.query)
                    encender = consulta.get("activa", [""])[0] == "si"
                    if partes[2] != AUTOMATICO:
                        motor.llaves.poner(partes[2], encender)
                    elif encender:
                        motor.automatico.encender(desde_hoy=consulta.get("desde", [""])[0] == "hoy")
                    else:
                        motor.automatico.apagar()
                    self._json(motor.llaves.estado())
                elif len(partes) == 4 and partes[:2] == ["api", "corridas"] and partes[3] in ACCIONES_CASO and motor.buzon \
                        and (corrida := self._corrida(partes[2])):
                    categoria = parse_qs(url.query).get("categoria", [""])[0][:60]
                    ACCIONES_CASO[partes[3]](motor, corrida, categoria)
                    self._json(radicacion(motor, corrida.caso_id))
                elif len(partes) == 4 and partes[:2] == ["api", "corridas"] and partes[3] == "campo" \
                        and (corrida := self._corrida(partes[2])):
                    pedido = self._cuerpo_json()
                    valor = pedido.get("valor")
                    if not isinstance(pedido.get("campo"), str) or not (valor is None or isinstance(valor, str)):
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

        def _cuerpo_json(self) -> dict:
            largo = int(self.headers.get("Content-Length") or 0)
            if not 0 < largo <= _MAX_CUERPO:
                return {}
            try:
                datos = json.loads(self.rfile.read(largo))
            except ValueError:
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
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True

    return Manejador


def crear_servidor(motor: Motor, host: str = "127.0.0.1", puerto: int = 8080, *,
                   aviso: str | None = None) -> ThreadingHTTPServer:
    """Servidor listo para `serve_forever`. Exige el ambiente local (lo hace también el motor)."""
    cfg = entorno.exigir_local()
    from radicacion.parametros import Parametros, ParametrosFijos
    umbral = Parametros(ParametrosFijos()).umbral_confianza
    servidor = ThreadingHTTPServer((host, puerto), crear_manejador(
        motor, umbral, entorno.ia_real(cfg, casos_externos=motor.externos), aviso))
    servidor.daemon_threads = True
    return servidor
