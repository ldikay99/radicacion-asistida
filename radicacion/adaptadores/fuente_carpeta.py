from __future__ import annotations

import json
import logging
import mimetypes
import threading
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime, timezone
from email import policy
from email.parser import BytesParser
from pathlib import Path

from radicacion.campos.reenvios import fecha_de_encabezado
from radicacion.dominio.modelos import Canal, OrigenReclasificacion, Solicitud, ahora
from radicacion.p1_recepcion.correo import parsear_correo
from radicacion.p1_recepcion.registro import crear_solicitud
from radicacion.puertos import Cierre, MensajeEntrada, MensajeNoDisponible

log = logging.getLogger(__name__)
REGISTRO_PROCESADAS = ".procesadas"
REGISTRO_DESENLACES = ".desenlaces.jsonl"
REGISTRO_REINTENTOS = ".reintentos.json"


class FuenteCarpeta:

    def __init__(self, directorio: Path | str, *, max_reintentos: int = 12) -> None:
        self.dir = Path(directorio).resolve()
        self.max_reintentos = max_reintentos
        self._registro = self.dir / REGISTRO_PROCESADAS
        self._desenlaces = self.dir / REGISTRO_DESENLACES
        self._reintentos = self.dir / REGISTRO_REINTENTOS
        self._lock = threading.Lock()
        self._reclamados: set[str] = set()
        self._ubicaciones: dict[str, Path] = {}

    def pendientes(self, limite: int = 20) -> Iterator[MensajeEntrada]:
        entregados = 0
        for archivo in self._archivos():
            if entregados >= limite:
                return
            mensaje = self._mensaje(archivo)
            with self._lock:
                if mensaje.id_externo in self._procesadas() or mensaje.id_externo in self._reclamados:
                    continue
                self._ubicaciones[mensaje.id_externo] = archivo
                reintentos = self._leer_reintentos().get(mensaje.id_externo, 0)
            yield replace(mensaje, reintentos=reintentos)
            entregados += 1

    def obtener(self, id_externo: str) -> MensajeEntrada | None:
        for archivo in self._archivos():
            mensaje = self._mensaje(archivo)
            if mensaje.id_externo != id_externo:
                continue
            with self._lock:
                if id_externo in self._procesadas() or id_externo in self._reclamados:
                    return None
                self._ubicaciones[id_externo] = archivo
            return mensaje
        return None

    def comprobar(self) -> None:
        if not self.dir.is_dir():
            raise FileNotFoundError("carpeta de entrada")

    def reclamar(self, mensaje: MensajeEntrada) -> MensajeEntrada | None:
        with self._lock:
            if mensaje.id_externo in self._procesadas() or mensaje.id_externo in self._reclamados:
                return None
            self._reclamados.add(mensaje.id_externo)
        return replace(mensaje, reclamos=mensaje.reclamos + 1)

    def descargar(self, mensaje: MensajeEntrada) -> tuple[Solicitud, dict[str, bytes]]:
        archivo = self._ubicaciones.get(mensaje.id_externo)
        if archivo is None or not archivo.is_file():
            raise MensajeNoDisponible(mensaje.id_externo)
        return self._leer(archivo)

    def releer_mensaje(self, id_externo: str) -> tuple[Solicitud, dict[str, bytes]] | None:
        archivo = next((a for a in self._archivos() if self._mensaje(a).id_externo == id_externo), None)
        return self._leer(archivo) if archivo is not None else None

    def aplazar(self, mensaje: MensajeEntrada, motivo: str) -> bool:
        with self._lock:
            if mensaje.id_externo not in self._reclamados:
                return True
            self._reclamados.discard(mensaje.id_externo)
            reintentos = self._leer_reintentos()
            n = reintentos.get(mensaje.id_externo, 0) + 1
            if n > self.max_reintentos:
                self._escribir_cierre(mensaje.id_externo, Cierre.revision("reintentos_agotados"))
                return False
            reintentos[mensaje.id_externo] = n
            self._reintentos.write_text(json.dumps(reintentos, ensure_ascii=False), encoding="utf-8")
        log.info("mensaje aplazado id_externo=%s reintentos=%d motivo=%s", mensaje.id_externo, n, motivo)
        return True

    def cerrar(self, mensaje: MensajeEntrada, cierre: Cierre) -> str | None:
        with self._lock:
            propio = mensaje.id_externo in self._reclamados or mensaje.reclamos == 0
            self._reclamados.discard(mensaje.id_externo)
            if not propio or mensaje.id_externo in self._procesadas():
                return None
            self._escribir_cierre(mensaje.id_externo, cierre)
        return mensaje.id_externo

    def desenlaces(self) -> dict[str, dict]:
        """Último desenlace registrado por id externo."""
        if not self._desenlaces.exists():
            return {}
        registros = (json.loads(linea) for linea in self._desenlaces.read_text(encoding="utf-8").splitlines() if linea)
        return {r["id_externo"]: r for r in registros}

    def _escribir_cierre(self, id_externo: str, cierre: Cierre) -> None:
        registro = {"id_externo": id_externo, "ingreso": cierre.ingreso.value if cierre.ingreso else None,
                    "revision": cierre.motivo if cierre.ingreso is None else None,
                    "solicitud_id": cierre.solicitud_id, "asociada_a": cierre.asociada_a,
                    "numero_radicado": cierre.numero_radicado, "momento": ahora().isoformat()}
        with self._desenlaces.open("a", encoding="utf-8") as f:
            f.write(json.dumps(registro, ensure_ascii=False) + "\n")
        with self._registro.open("a", encoding="utf-8") as f:
            f.write(id_externo.replace("\n", " ") + "\n")

    def _leer_reintentos(self) -> dict[str, int]:
        if not self._reintentos.exists():
            return {}
        return json.loads(self._reintentos.read_text(encoding="utf-8"))

    def _archivos(self) -> list[Path]:
        if not self.dir.is_dir():
            return []
        return sorted(p for p in self.dir.iterdir()
                      if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in (".json", ".eml"))

    def _procesadas(self) -> set[str]:
        if not self._registro.exists():
            return set()
        return {linea.strip() for linea in self._registro.read_text(encoding="utf-8").splitlines() if linea.strip()}

    def _mensaje(self, archivo: Path) -> MensajeEntrada:
        """Identidad e hilo sin leer anexos. Un archivo ilegible conserva su id para quedar con desenlace."""
        id_archivo = f"archivo:{archivo.name}"
        try:
            if archivo.suffix.lower() == ".eml":
                with archivo.open("rb") as f:
                    cabeceras = BytesParser(policy=policy.default).parse(f, headersonly=True)
                referencias = str(cabeceras.get("References", "") or "").split()
                hilo = (referencias[0] if referencias else None) or cabeceras.get("In-Reply-To") \
                    or cabeceras.get("Message-ID")
                return MensajeEntrada(id_archivo, hilo=str(hilo).strip() if hilo else None)
            datos = json.loads(archivo.read_text(encoding="utf-8"))
            return MensajeEntrada(str(datos.get("id_externo") or id_archivo), hilo=datos.get("hilo") or None)
        except (OSError, ValueError, AttributeError, TypeError):
            return MensajeEntrada(id_archivo)

    def _leer(self, archivo: Path) -> tuple[Solicitud, dict[str, bytes]]:
        if archivo.suffix.lower() == ".eml":
            return self._leer_eml(archivo)
        return self._leer_json(archivo)

    def _leer_json(self, archivo: Path) -> tuple[Solicitud, dict[str, bytes]]:
        datos = json.loads(archivo.read_text(encoding="utf-8"))
        anexos = [(ruta.name, ruta.read_bytes(), mimetypes.guess_type(ruta.name)[0])
                  for ruta in (self._ruta_segura(r) for r in datos.get("anexos", [])) if ruta is not None]
        recibido = _utc(datetime.fromisoformat(datos["recibido_en"])) if datos.get("recibido_en") else _llegada(archivo)
        enviado = _utc(datetime.fromisoformat(datos["enviado_en"])) if datos.get("enviado_en") else None
        solicitud, contenidos = crear_solicitud(
            datos.get("canal", "otro"), remitente=datos.get("remitente"), remitente_nombre=datos.get("remitente_nombre"),
            asunto=datos.get("asunto"), cuerpo=datos.get("cuerpo", ""), campos=datos.get("campos") or {},
            anexos=anexos, id_externo=datos.get("id_externo") or f"archivo:{archivo.name}", recibido_en=recibido,
            enviado_en=enviado,
        )
        if datos.get("reclasificacion"):
            solicitud.reclasificacion = OrigenReclasificacion.model_validate(datos["reclasificacion"])
        return solicitud, contenidos

    def _leer_eml(self, archivo: Path) -> tuple[Solicitud, dict[str, bytes]]:
        correo = parsear_correo(archivo.read_bytes())
        anexos = [(a.nombre, a.contenido, a.tipo_mime_declarado) for a in correo.adjuntos]
        return crear_solicitud(Canal.CORREO, remitente=correo.remitente, remitente_nombre=correo.remitente_nombre,
                               asunto=correo.asunto,
                               cuerpo=correo.cuerpo, cuerpo_html=correo.cuerpo_html, anexos=anexos,
                               cuerpo_texto_plano=correo.texto_plano_omitido,
                               respuesta_automatica=correo.respuesta_automatica,
                               id_externo=f"archivo:{archivo.name}", recibido_en=_llegada(archivo),
                               enviado_en=fecha_de_encabezado(correo.fecha),
                               autenticacion_remitente=correo.autenticacion)

    def _ruta_segura(self, relativa: str) -> Path | None:
        """Solo anexos dentro de la carpeta de la fuente."""
        ruta = (self.dir / relativa).resolve()
        if not ruta.is_relative_to(self.dir) or not ruta.is_file():
            log.warning("Anexo de ejemplo omitido (ruta inválida o inexistente)")
            return None
        return ruta


def como_json(solicitud: Solicitud) -> dict:
    datos = {"canal": solicitud.canal.value, "remitente": solicitud.remitente,
             "remitente_nombre": solicitud.remitente_nombre, "asunto": solicitud.asunto, "cuerpo": solicitud.cuerpo,
             "campos": dict(solicitud.campos), "id_externo": solicitud.id_externo,
             "recibido_en": solicitud.recibido_en.isoformat(),
             "enviado_en": solicitud.enviado_en.isoformat() if solicitud.enviado_en else None}
    if solicitud.reclasificacion is not None:
        datos["reclasificacion"] = solicitud.reclasificacion.model_dump(mode="json")
    return datos


def _llegada(archivo: Path) -> datetime:
    """Llegada del archivo a la carpeta (última modificación), en UTC."""
    return datetime.fromtimestamp(archivo.stat().st_mtime, tz=timezone.utc)


def _utc(momento: datetime) -> datetime:
    """Un momento sin zona horaria se toma como UTC."""
    return momento.replace(tzinfo=timezone.utc) if momento.tzinfo is None else momento.astimezone(timezone.utc)
