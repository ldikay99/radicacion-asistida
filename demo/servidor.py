"""Servidor HTTP de la demostración (solo biblioteca estándar)."""
from __future__ import annotations

import json
import logging
import mimetypes
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from demo import entorno, presentacion, vista
from demo.motor import Motor

log = logging.getLogger(__name__)
ESTATICOS = Path(__file__).with_name("static")
_NOMBRE_SEGURO = re.compile(r"^[A-Za-z0-9_.-]{1,120}$")
_ID_CORRIDA = re.compile(r"^[a-z0-9-]{1,80}$")
_ID_DOCUMENTO = re.compile(r"^[A-Za-z0-9_-]{1,64}(:\d{1,4}){0,6}$")


def bandeja(motor: Motor) -> list[dict]:
    """Mensajes de la bandeja como en un cliente de correo: remitente, asunto, extracto, fecha y adjuntos."""
    salida = []
    en_curso = {c.caso_id for c in list(motor.corridas.values()) if c.estado == "en_curso"}
    for caso in motor.casos.values():
        r = caso.resumen
        ultima = motor.ultimas.get(caso.id)
        escaneados = None
        if ultima is not None and ultima.resultado and ultima.resultado.get("correo"):
            escaneados = any(a["escaneado"] for a in ultima.resultado["correo"]["adjuntos"])
        salida.append({"id": caso.id, "origen": caso.origen, "titulo": caso.titulo, "que_muestra": caso.que_muestra,
                       "canal": vista.CANALES.get(caso.canal, caso.canal), "canal_codigo": caso.canal,
                       "de": r.get("de"), "asunto": r.get("asunto"), "extracto": r.get("extracto"),
                       "recibido": r.get("fecha"), "adjuntos": r.get("adjuntos", []), "escaneados": escaneados,
                       "con_verdad": caso.verdad is not None, "en_curso": caso.id in en_curso,
                       "corrida": ultima.id if ultima is not None else None, "vista": motor.vigente(caso.id),
                       "fallo": motor.fallo(caso.id),
                       "procesado_en": ultima.terminada_en if ultima is not None else None,
                       "duracion_s": ultima.duracion_s if ultima is not None else None,
                       "resultado": presentacion.resumen_caso(ultima.resultado if ultima is not None else None)})
    return salida


def crear_manejador(motor: Motor, umbral: float, ia_real: bool, aviso: str | None = None):
    class Manejador(BaseHTTPRequestHandler):
        server_version = "Demostracion/1.0"

        def log_message(self, formato, *args):
            return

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
            tipo = mimetypes.guess_type(ruta.name)[0] or "application/octet-stream"
            if ruta.suffix == ".woff2":
                tipo = "font/woff2"
            self.send_response(200)
            self.send_header("Content-Type", tipo + ("; charset=utf-8" if tipo.startswith("text/") or
                                                     tipo.endswith("javascript") else ""))
            self.send_header("Content-Length", str(len(contenido)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(contenido)

        def _corrida(self, corrida_id: str):
            return motor.corrida(corrida_id) if _ID_CORRIDA.match(corrida_id) else None

        def do_GET(self) -> None:  # noqa: N802
            url = urlsplit(self.path)
            partes = [p for p in url.path.split("/") if p]
            try:
                if not partes:
                    self._archivo(ESTATICOS / "index.html")
                elif partes[0] == "static" and len(partes) in (2, 3) and all(_NOMBRE_SEGURO.match(p) for p in partes[1:]):
                    self._archivo(ESTATICOS.joinpath(*partes[1:]))
                elif partes == ["api", "estado"]:
                    self._json({"ia": {"real": ia_real, "rotulo": "IA activa" if ia_real
                                       else "IA apagada: respuestas de prueba"},
                                "umbral": umbral, "origen": "externo" if motor.externos else "ficticio",
                                "aviso": aviso, "bandeja": (items := bandeja(motor)),
                                "resumen": presentacion.resumen_bandeja(items)})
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
            url = urlsplit(self.path)
            partes = [p for p in url.path.split("/") if p]
            try:
                if len(partes) == 3 and partes[:2] == ["api", "procesar"] and partes[2] in motor.casos:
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
            except Exception as error:
                log.error("error en la solicitud error=%s", type(error).__name__)
                self._json({"error": type(error).__name__}, 500)

        def _estado(self, corrida) -> dict:
            return {"id": corrida.id, "caso": corrida.caso_id, "estado": corrida.estado, "etapa": corrida.etapa,
                    "antes": motor.antes(corrida), "error": corrida.error}

        def _corrida_completa(self, corrida) -> dict:
            terminada = corrida.estado == "terminada"
            return presentacion.corrida({
                **self._estado(corrida), "duracion_s": corrida.duracion_s, "procesado_en": corrida.terminada_en,
                "pasos": motor.pasos(corrida) if corrida.estado != "en_curso" else [],
                "resultado": corrida.resultado if terminada else None, "despues": corrida.contexto.get("despues")})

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
