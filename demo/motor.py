"""Ejecución real de P1 y P2 para un caso de la bandeja, con los adaptadores locales."""
from __future__ import annotations

import copy
import gc
import hashlib
import json
import logging
import os
import re
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from itertools import chain
from pathlib import Path

from demo import bandeja, casos, correo, edicion, entorno, paginas
from demo.automatico import Automatico
from demo.buzon import ORIGEN, Buzones
from demo.llaves import AUTOMATICO, MOVER, RADICAR, LlaveNoDisponible, Llaves
from demo.radicacion_demo import RadicacionDemostracion
from demo.edicion import Ediciones
from demo.radicacion_real import ENVIANDO, POR_VERIFICAR, RADICADO, NoSeRadica, RadicacionReal, Registro
from radicacion.adaptadores.buzon_lectura import BuzonNoDisponible
from radicacion.adaptadores.registro_sqlite import TrabajosSQLite
from radicacion.dominio.modelos import Canal, Solicitud
from radicacion.puertos import OriginalNoDisponible
from radicacion.p1_recepcion.registro import (
    Original,
    crear_solicitud,
    documentos,
    mismo_contenido,
    mismo_original,
    original_de,
)
from radicacion.parametros import Parametros, ParametrosArchivo, ParametrosFijos
from radicacion.servicio.gestor import Gestor
from radicacion.servicio.trabajos import Prioridad, Trabajo
from radicacion.transversal import avance
from radicacion.transversal.cupos import Cupos, Turno

log = logging.getLogger(__name__)

_RAIZ = Path(__file__).resolve().parent.parent
_CODIGO = (("radicacion", ("*.py", "*.yaml", "*.yml", "*.json")), ("demo", ("*.py",)))
_SOLO_AL_SERVIR = frozenset({"presentacion.py", "servidor.py", "__main__.py", "buzon.py", "llaves.py",
                              "radicacion_real.py", "automatico.py"})


@lru_cache(maxsize=1)
def _huella_codigo() -> str:
    h = hashlib.sha256()
    for carpeta, patrones in _CODIGO:
        archivos = sorted(a for patron in patrones for a in (_RAIZ / carpeta).rglob(patron)
                          if not {"evaluacion", "pruebas", "__pycache__"} & set(a.relative_to(_RAIZ).parts)
                          and not (a.parent.name in ("demo", "pantalla") and a.name in _SOLO_AL_SERVIR))
        for archivo in archivos:
            h.update(archivo.relative_to(_RAIZ).as_posix().encode())
            h.update(archivo.read_bytes())
    return h.hexdigest()[:16]


def _momento(corrida_id: str) -> str | None:
    """Cuándo se inició una corrida, por la marca de su identificador (las guardadas antes no traen la hora)."""
    try:
        marca = datetime.strptime("-".join(corrida_id.split("-")[-2:]), "%Y%m%d-%H%M%S%f")
    except ValueError:
        return None
    return marca.replace(tzinfo=UTC).isoformat(timespec="seconds")


_ENVIADOS = (RADICADO, ENVIANDO, POR_VERIFICAR)
INSTITUCIONAL = Path(__file__).with_name("datos") / "institucional.yaml"


@dataclass
class Corrida:
    id: str
    caso_id: str
    carpeta: Path
    trabajo_id: str | None = None
    estado: str = "en_curso"
    etapa: str = "espera"
    error: str | None = None
    inicio: float = field(default_factory=time.monotonic)
    duracion_s: float | None = None
    terminada_en: str | None = None
    resultado: dict | None = None
    contexto: dict = field(default_factory=dict, repr=False)
    automatica: bool = False
    detenida: bool = False
    asociados: tuple[str, ...] = ()
    complementa: Corrida | None = field(default=None, repr=False)

    @property
    def ruta_auditoria(self) -> Path:
        return self.carpeta / "datos" / "auditoria.jsonl"

    @property
    def ruta_tiempos_verificacion(self) -> Path:
        return self.carpeta / "datos" / "verificacion_tiempos.txt"


@dataclass
class Ensamblado:
    cfg: object
    kb: object
    originales: object
    auditoria: object
    p2: object
    conciliador: object
    formulario: object
    radicacion: RadicacionDemostracion
    conciliacion: object
    catalogo: object
    fuente: object
    parametros: object


class Motor:
    """Bandeja, corridas y su resultado. Exige el ambiente local al crearse."""

    def __init__(self, dir_trabajo: Path | None = None, *, casos_externos: Path | None = None,
                 regenerar: bool = True, buzon: Buzones | None = None, llaves: Llaves | None = None,
                 radicacion_real: RadicacionReal | None = None) -> None:
        base = entorno.exigir_local()
        self._ventana_traslado = timedelta(hours=base.traslado_ventana_horas)
        self._tolerancia_traslado = timedelta(minutes=base.traslado_tolerancia_min)
        self._escritos: dict[str, _Escrito] = {}
        self.externos = casos_externos is not None
        if self.externos:
            origen = Path(casos_externos).expanduser()
            self.dir = Path(dir_trabajo or origen / "_demo_trabajo")
            self.dir.mkdir(parents=True, exist_ok=True)
            self.raiz_firma = None
            self.casos = bandeja.externa(origen)
        else:
            self.dir = Path(dir_trabajo or entorno.dir_trabajo())
            self.dir.mkdir(parents=True, exist_ok=True)
            raiz = self.dir / casos.RAIZ_CONFIANZA
            if regenerar or not raiz.is_file() or not (self.dir / "bandeja").is_dir():
                raiz = casos.generar(self.dir)
            self.raiz_firma = raiz
            self.casos = bandeja.ficticia(self.dir)
        self.buzon = buzon
        self.reclasificaciones = None
        self.llaves = llaves or Llaves()
        self.ajustes = Parametros(ParametrosArchivo(self.dir / "ajustes.json"), ttl_s=0)
        self.real = radicacion_real
        self.radicaciones = radicacion_real.registro if radicacion_real else Registro(self.dir / "radicaciones.json")
        self.ediciones = Ediciones(self.dir / "ediciones.json")
        if radicacion_real is None:
            self.llaves.impedimentos[RADICAR] = "Falta conectar el gestor documental."
        if buzon is None:
            self.llaves.impedimentos[MOVER] = self.llaves.impedimentos[AUTOMATICO] = "Falta conectar el buzón."
        self.automatico = Automatico(self)
        self.ultimas: dict[str, Corrida] = {}
        self.corridas: dict[str, Corrida] = {}
        self.trayendo: dict[str, bool] = {}
        self._vigentes: dict[str, Corrida] = {}
        self._por_trabajo: dict[str, Corrida] = {}
        self._ultimo_trabajo: dict[str, str] = {}
        self._huellas: dict[str, str] = {}
        self._candado = threading.RLock()
        self.ubicador = paginas.Ubicador()
        self._abiertos: dict[tuple[str, str, str], tuple[bytes, str | None]] = {}
        self._candado_documentos = threading.Lock()
        self.precalentado: threading.Thread | None = None
        self.fuentes_verificacion = entorno.fuentes_verificacion(casos_externos=self.externos)
        self._verificacion = None
        if self.externos:
            for caso in buzon.guardados() if buzon else ():
                self._sumar(caso)
            self._cargar_cache(list(self.casos))
        self._dibujos = ThreadPoolExecutor(1, thread_name_prefix="paginas", initializer=_bajar_prioridad)
        for archivo in self.dir.glob("trabajos.db*"):
            archivo.unlink()
        self.cupos = Cupos(entorno.exigir_local().casos_a_la_vez)
        self.gestor = Gestor(TrabajosSQLite(self.dir / "trabajos.db"), self._atender, personas=self.cupos.maximo,
                             fondo=self.cupos.maximo, publicar=self._publicar)

    @property
    def dir_cache(self) -> Path:
        return self.dir / "cache"

    def _llave(self, caso_id: str) -> str:
        """Huella del correo del caso, del código y del modo de la IA (un cambio en cualquiera recalcula)."""
        caso = self.casos[caso_id]
        h = hashlib.sha256(_huella_codigo().encode())
        for archivo in [*sorted(caso.archivos_de_entrada()), *(self.casos[a].ruta_mensaje for a in self.asociados(caso_id))]:
            if archivo.is_file():
                h.update(archivo.read_bytes())
        modo = "ia_real" if entorno.ia_real(casos_externos=True) else "ia_simulada"
        return f"{h.hexdigest()[:32]}-{modo}{'-verificacion' if self.fuentes_verificacion else ''}"

    def _cargar_cache(self, casos_id: list[str]) -> None:
        """Corridas guardadas de una sesión anterior, para los casos cuyo correo no cambió."""
        for caso_id in casos_id:
            try:
                ruta = self.dir_cache / f"{self._llave(caso_id)}.json"
                if not ruta.is_file():
                    continue
                guardada = json.loads(ruta.read_text(encoding="utf-8"))
                carpeta = Path(guardada["carpeta"])
                if not (carpeta / "datos" / "conocimiento.db").is_file():
                    continue
                corrida = Corrida(guardada["id"], caso_id, carpeta, None, estado="terminada", etapa="listo",
                                  duracion_s=guardada.get("duracion_s"), resultado=guardada["resultado"],
                                  asociados=tuple(self.asociados(caso_id)))
                corrida.terminada_en = guardada.get("terminada_en") or _momento(corrida.id)
                corrida.contexto = {"solicitud_id": guardada["solicitud_id"], "perezoso": True}
            except (OSError, ValueError, KeyError):
                continue
            self.corridas[corrida.id] = corrida
            self.ultimas[caso_id] = corrida
            self._vigentes[caso_id] = corrida

    def _guardar_cache(self, corrida: Corrida) -> None:
        try:
            self.dir_cache.mkdir(parents=True, exist_ok=True)
            datos = {"id": corrida.id, "carpeta": str(corrida.carpeta), "duracion_s": corrida.duracion_s,
                     "solicitud_id": corrida.contexto.get("solicitud_id"), "terminada_en": corrida.terminada_en,
                     "resultado": corrida.resultado}
            ruta = self.dir_cache / f"{self._llave(corrida.caso_id)}.json"
            temporal = ruta.with_suffix(".tmp")
            temporal.write_text(json.dumps(datos, ensure_ascii=False, default=str), encoding="utf-8")
            temporal.replace(ruta)
        except (OSError, TypeError, ValueError) as error:
            log.warning("no se guardó la caché de la corrida caso=%s error=%s", corrida.caso_id, type(error).__name__)

    def precalentar(self, memoria_minima_mb: int | None = None) -> threading.Thread:
        """Procesa de a uno, en el turno de fondo, los casos externos que no tienen un resultado guardado."""
        def todos() -> None:
            propios = [c.id for c in self.casos.values() if c.origen == "externo"]
            for caso_id in chain(propios, propios):
                previa = self._vigentes.get(caso_id)
                if previa is not None and previa.estado == "terminada" and not self.sin_ia(previa):
                    continue
                _esperar_memoria(memoria_minima_mb or MEMORIA_MINIMA_PRECALCULO_MB)
                try:
                    corrida = self.procesar(caso_id, despues_de=previa.id if previa else None, esperar=True,
                                            prioridad=Prioridad.FONDO)
                    if corrida.estado == "terminada" and corrida.contexto.get("solicitud_id"):
                        corrida.contexto = {"solicitud_id": corrida.contexto["solicitud_id"], "perezoso": True}
                except Exception as error:
                    log.warning("precálculo fallido caso=%s error=%s", caso_id, type(error).__name__)
                gc.collect()
        self.precalentado = threading.Thread(target=todos, name="demo-precalculo", daemon=True)
        self.precalentado.start()
        return self.precalentado

    def _contexto(self, corrida: Corrida) -> dict:
        """Contexto vivo de la corrida; el de una corrida de la caché se reconstruye al primer uso."""
        if corrida.contexto.get("perezoso"):
            cfg = entorno.configuracion(corrida.carpeta, self.raiz_firma, casos_externos=self.externos)
            corrida.contexto = {"ensamblado": ensamblar_p2(cfg, origen=self._radicado(corrida.caso_id),
                                                           parametros=self.ajustes),
                                "solicitud_id": corrida.contexto["solicitud_id"]}
        return corrida.contexto

    def _radicado(self, caso_id: str) -> str | None:
        """Radicado que ya tiene un caso guardado, para no consultarlo a él mismo. Un correo del buzón no tiene."""
        caso = self.casos[caso_id]
        return caso.carpeta.name if caso.origen == "externo" else None

    def procesar(self, caso_id: str, *, despues_de: str | None = None, esperar: bool = False,
                 prioridad: Prioridad = Prioridad.PERSONA) -> Corrida:
        """Otra corrida solo si no hay ninguna o `despues_de` es la última; las copias de un correo la comparten."""
        if self.buzon is not None:
            self.trayendo[caso_id] = True
            try:
                self.buzon.traer(caso_id, self.casos.__contains__, self._sumar)
            finally:
                self.trayendo.pop(caso_id, None)
        if caso_id not in self.casos:
            raise KeyError(caso_id)
        with self._candado:
            caso_id = self.primero(self.original(caso_id))
            vigente = self._vigentes.get(caso_id)
            asociados = tuple(self.asociados(caso_id))
            base = self._por_complementar(caso_id, asociados)
            al_dia = vigente is None or vigente.asociados == asociados or self.radicaciones.de(caso_id)
            if vigente is not None and vigente.estado != "en_curso" and vigente.id != despues_de and al_dia \
                    and vigente is not base:
                return vigente
            trabajo, nuevo = self.gestor.solicitar(caso_id, self._llave(caso_id), prioridad,
                                                   despues_de=self._ultimo_trabajo.get(caso_id))
            if nuevo:
                marca = datetime.now(UTC).strftime("%Y%m%d-%H%M%S%f")
                carpeta = base.carpeta if base is not None else self.dir / "corridas" / f"{caso_id}-{marca}"
                corrida = Corrida(f"{caso_id}-{marca}", caso_id, carpeta, trabajo_id=trabajo.id,
                                  automatica=base is None and prioridad == Prioridad.FONDO and
                                  self.casos[caso_id].origen == ORIGEN, asociados=asociados, complementa=base)
                self._ultimo_trabajo[caso_id] = trabajo.id
                self.corridas[corrida.id] = self._vigentes[caso_id] = self._por_trabajo[trabajo.id] = corrida
            else:
                corrida = self._por_trabajo[trabajo.id]
                corrida.automatica = corrida.automatica and prioridad == Prioridad.FONDO
        if esperar and corrida.trabajo_id:
            self.gestor.esperar(corrida.trabajo_id)
        return corrida

    def _por_complementar(self, caso_id: str, asociados: tuple[str, ...]) -> Corrida | None:
        base = self.ultimas.get(caso_id)
        if base is None or not base.resultado or set(asociados) <= set(base.asociados):
            return None
        return base if (self.radicaciones.de(caso_id) or {}).get("estado") == RADICADO else None

    def _sumar(self, caso: bandeja.CasoBandeja) -> None:
        huella = correo.huella(caso.ruta_mensaje)
        escrito = _escrito(caso)
        with self._candado:
            self._huellas[caso.id] = huella
            self.casos[caso.id] = caso
            if escrito is not None:
                self._escritos[caso.id] = escrito

    def sumar(self, caso: bandeja.CasoBandeja) -> None:
        self._sumar(caso)

    def escritos(self) -> dict[str, _Escrito]:
        with self._candado:
            return dict(self._escritos)

    def primero(self, caso_id: str) -> str:
        grupo = self._mismo_original(caso_id)
        enviados = [c for c in grupo if (self.radicaciones.de(c) or {}).get("estado") in _ENVIADOS]
        return min(enviados or grupo, key=lambda c: (self._escritos[c].llegada, c)) if grupo else caso_id

    def asociados(self, caso_id: str) -> list[str]:
        grupo = self._mismo_original(caso_id)
        if not grupo or self.primero(caso_id) != caso_id:
            return []
        return sorted((c for c in grupo if c != caso_id), key=lambda c: (self._escritos[c].llegada, c))

    def _mismo_original(self, caso_id: str) -> list[str]:
        with self._candado:
            propio = self._escritos.get(caso_id)
            if propio is None:
                return []
            grupo = [c for c, e in self._escritos.items()
                     if c == caso_id or self._huellas.get(c) != self._huellas.get(caso_id)
                     and mismo_original(e.original, propio.original, self._tolerancia_traslado)
                     and abs(e.llegada - propio.llegada) <= self._ventana_traslado
                     and mismo_contenido(e.solicitud, e.documentos, propio.solicitud, propio.documentos)]
            return grupo if len(grupo) > 1 else []

    def original(self, caso_id: str) -> str:
        """El caso con el que se trabaja un correo del que hay varias copias: el ya radicado, el ya procesado o el primero."""
        with self._candado:
            huella = self._huellas.get(caso_id)
            copias = [c for c, h in self._huellas.items() if h == huella] if huella else [caso_id]
            return next((c for c in copias if self.radicaciones.de(c)), None) or \
                next((c for c in copias if c in self._vigentes), copias[0])

    def soltar_automatica(self, corrida_id: str) -> None:
        """Detiene una corrida automática que aún no llega a la IA y que nadie ha pedido."""
        with self._candado:
            corrida = self.corridas.get(corrida_id)
            if corrida and corrida.automatica and corrida.estado == "en_curso" and corrida.etapa != "analisis":
                self._retirar(corrida)
                self.gestor.cancelar(corrida.trabajo_id)

    def _retirar(self, corrida: Corrida) -> None:
        corrida.detenida, corrida.estado, corrida.etapa, corrida.error = True, "error", "listo", "detenido"
        if self._vigentes.get(corrida.caso_id) is corrida:
            del self._vigentes[corrida.caso_id]
            if anterior := self.ultimas.get(corrida.caso_id):
                self._vigentes[corrida.caso_id] = anterior

    def _pasar_a_la_ia(self, corrida: Corrida) -> None:
        """Última puerta antes de gastar: lo automático solo sigue con el interruptor encendido."""
        with self._candado:
            if corrida.automatica and not self.llaves.activa(AUTOMATICO):
                self._retirar(corrida)
            if corrida.detenida:
                raise avance.Interrumpido(corrida.trabajo_id)
            corrida.etapa = "analisis"

    def radicar(self, corrida_id: str, tipo_solicitud: str | None = None) -> dict:
        corrida = self.corridas[corrida_id]
        if self.casos[corrida.caso_id].origen != ORIGEN:
            raise NoSeRadica("Este caso es del histórico: ya está radicado.")
        if self.primero(corrida.caso_id) != corrida.caso_id:
            raise NoSeRadica("Este correo ya llegó por otra vía: se radica una sola vez, desde el primero.")
        if self.real is None:
            raise LlaveNoDisponible(self.llaves.impedimentos[RADICAR])
        if corrida.estado != "terminada" or self.ultimas.get(corrida.caso_id) is not corrida:
            raise NoSeRadica("Hay un análisis más reciente de este correo: ábralo y radique desde ahí.")
        from radicacion.reglas.motor import MotorReglas

        contexto = self._contexto(corrida)
        e = contexto["ensamblado"]
        hecho = self.real.radicar(corrida.caso_id, e, contexto["solicitud_id"], MotorReglas(e.cfg.dir_catalogos).asignar,
                                  self._huellas.get(corrida.caso_id), self.ediciones.de(corrida.caso_id), tipo_solicitud)
        if hecho["estado"] != RADICADO or not self.llaves.activa(MOVER):
            return hecho
        for caso_id in self._copias(corrida.caso_id):
            donde = self.buzon.movimiento(caso_id)
            if not donde["se_puede"] or donde["movido_a"]:
                continue
            try:
                self.buzon.mover(caso_id)
            except (BuzonNoDisponible, RuntimeError) as error:
                hecho = self.radicaciones.anotar(corrida.caso_id, {**hecho, "sin_mover": str(error)})
        return hecho

    def _copias(self, caso_id: str) -> list[str]:
        grupo = [caso_id, *self.asociados(caso_id)]
        with self._candado:
            huellas = {self._huellas[c] for c in grupo if c in self._huellas}
            return [*grupo, *(c for c, h in self._huellas.items() if h in huellas and c not in grupo)]

    def sugeridos(self, corrida_id: str) -> dict[str, str]:
        from radicacion.p2_analisis.radicador import valores_sugeridos
        contexto = self._contexto(self.corridas[corrida_id])
        caso = contexto["ensamblado"].kb.obtener_caso(contexto["solicitud_id"])
        return valores_sugeridos(caso) if caso else {}

    def actuales(self, corrida_id: str) -> dict[str, str | None]:
        corrida = self.corridas[corrida_id]
        return {**self.sugeridos(corrida_id), **{k: v or None for k, v in self.ediciones.de(corrida.caso_id).items()}}

    def editar(self, corrida_id: str, campo: str, valor: str | None) -> dict:
        """Corrige un dato del caso. Un valor None vuelve a lo sugerido; "" lo deja vacío."""
        corrida = self.corridas[corrida_id]
        if self.casos[corrida.caso_id].origen != ORIGEN:
            raise NoSeRadica("Este caso ya está radicado.")
        if (self.radicaciones.de(corrida.caso_id) or {}).get("estado") in (RADICADO, ENVIANDO, POR_VERIFICAR):
            raise NoSeRadica("Este correo ya se envió al gestor documental: sus datos no se cambian aquí.")
        aviso = None
        if valor is None or valor.strip() == "":
            guardado = None if valor is None else ""
        else:
            guardado, aviso = edicion.validar(campo, valor, self.actuales(corrida_id))
        if campo not in edicion.editables():
            raise edicion.ValorNoValido("Este dato no se puede editar")
        if guardado is not None and guardado == self.sugeridos(corrida_id).get(campo):
            guardado = None
        self.ediciones.poner(corrida.caso_id, campo, guardado)
        return {"campo": campo, "aviso": aviso, "ediciones": self.ediciones.de(corrida.caso_id)}

    def vigente(self, caso_id: str) -> str | None:
        """La última corrida del caso, haya terminado bien o no."""
        corrida = self._vigentes.get(caso_id)
        return corrida.id if corrida else None

    def fallo(self, caso_id: str) -> bool:
        corrida = self._vigentes.get(caso_id)
        return corrida is not None and corrida.estado == "error"

    def corrida(self, corrida_id: str) -> Corrida | None:
        return self.corridas.get(corrida_id)

    def pasos(self, corrida: Corrida) -> list[dict]:
        """Pasos de la línea de tiempo de la corrida, con el tiempo de cada verificación en registros públicos."""
        from demo import vista
        solicitud = self._solicitud(corrida)
        return vista.linea_de_tiempo(self.eventos(corrida), verificacion=self.fuentes_verificacion,
                                     tiempos=self.tiempos_verificacion(corrida),
                                     nombres={a.id: a.nombre for a in solicitud.anexos} if solicitud else None)

    @staticmethod
    def tiempos_verificacion(corrida: Corrida) -> list[float]:
        try:
            return [float(x) for x in corrida.ruta_tiempos_verificacion.read_text(encoding="utf-8").split()]
        except (OSError, ValueError):
            return []

    def verificacion(self):
        """Verificación en registros públicos del motor (None si está apagada), creada al primer uso."""
        if not self.fuentes_verificacion:
            return None
        from radicacion.adaptadores.embeddings_local import EmbeddingsLocal
        from radicacion.app.contenedor import construir_verificacion
        from radicacion.base_conocimiento.sqlite_local import BaseConocimientoSQLite

        with self._candado:
            if self._verificacion is None:
                cfg = entorno.configuracion(self.dir, None, casos_externos=self.externos)
                cache = BaseConocimientoSQLite(self.dir / "verificaciones.db", EmbeddingsLocal())
                self._verificacion = construir_verificacion(cfg, cache)
            return self._verificacion

    def eventos(self, corrida: Corrida) -> list[dict]:
        """Historial de la corrida (solo lectura del archivo, sin la base)."""
        if not corrida.ruta_auditoria.is_file():
            return []
        eventos = []
        for linea in corrida.ruta_auditoria.read_text(encoding="utf-8").splitlines():
            try:
                eventos.append(json.loads(linea)["evento"])
            except (ValueError, KeyError):
                continue
        return eventos

    def _atender(self, trabajo: Trabajo) -> None:
        with self.cupos.ocupar(Turno.PERSONA if trabajo.prioridad == Prioridad.PERSONA else Turno.LECTURA,
                               avance.seguir):
            self._correr(trabajo)

    def _correr(self, trabajo: Trabajo) -> None:
        """Una corrida completa en su propia carpeta. El resultado solo se publica si la toma del caso sigue vigente."""
        with self._candado:
            corrida = self._por_trabajo[trabajo.id]
        if trabajo.prioridad == Prioridad.FONDO:
            _bajar_prioridad()
        if trabajo.intentos > 1 and corrida.complementa is None:
            corrida.carpeta = corrida.carpeta.with_name(f"{corrida.id}-{trabajo.intentos}")
        corrida.inicio = time.monotonic()
        try:
            with self._candado:
                if corrida.detenida:
                    raise avance.Interrumpido(trabajo.id)
                corrida.etapa = "recepcion"
            if corrida.complementa is not None:
                self._complementar(corrida)
            else:
                self._preparar_entrada(corrida)
                self._recibir_y_analizar(corrida, de_fondo=trabajo.prioridad == Prioridad.FONDO)
        except Exception as error:
            log.error("corrida de demostración fallida caso=%s error=%s", corrida.caso_id, type(error).__name__)
            corrida.duracion_s = round(time.monotonic() - corrida.inicio, 1)
            corrida.error, corrida.etapa, corrida.estado = type(error).__name__, "listo", "error"
            raise
        corrida.duracion_s = round(time.monotonic() - corrida.inicio, 1)

    def _preparar_entrada(self, corrida: Corrida) -> None:
        entrada = corrida.carpeta / "entrada"
        entrada.mkdir(parents=True)
        for archivo in self.casos[corrida.caso_id].archivos_de_entrada():
            if archivo.is_dir():
                shutil.copytree(archivo, entrada / archivo.name)
            else:
                shutil.copy(archivo, entrada / archivo.name)
                if self.externos:
                    _llegada_del_correo(entrada / archivo.name)
        for i, asociado in enumerate(corrida.asociados, 1):
            destino = entrada / f"traslado_{i:02d}.eml"
            shutil.copy(self.casos[asociado].ruta_mensaje, destino)
            if self.externos:
                _llegada_del_correo(destino)

    def _complementar(self, corrida: Corrida) -> None:
        from radicacion.dominio.modelos import ResultadoRadicacion

        base = corrida.complementa
        e, sid = (contexto := self._contexto(base))["ensamblado"], contexto["solicitud_id"]
        corrida.contexto = {"ensamblado": e, "solicitud_id": sid}
        entrada = corrida.carpeta / "entrada"
        numero = len(list(entrada.glob("traslado_*.eml")))
        for asociado in corrida.asociados:
            if asociado in base.asociados:
                continue
            numero += 1
            destino = entrada / f"traslado_{numero:02d}.eml"
            shutil.copy(self.casos[asociado].ruta_mensaje, destino)
            if self.externos:
                _llegada_del_correo(destino)
        antes = [a.id for a in e.kb.obtener_solicitud(sid).anexos]
        self._recepcion(e.cfg)
        hecho = self.radicaciones.de(corrida.caso_id)
        r = ResultadoRadicacion.model_validate(hecho["resultado"])
        # Un radicado sin anexos anotados de esta lectura cubre lo que el caso tenía antes de estas copias.
        previos = set(r.anexos_incluidos or ()) & set(antes)
        incluidos = [a for a in antes if a in previos] if previos else antes
        caso = e.kb.obtener_caso(sid)
        caso.radicacion = r.model_copy(update={"anexos_incluidos": incluidos})
        caso = e.p2._registrar_complemento(caso)
        with self._candado:
            if (self.radicaciones.de(corrida.caso_id) or {}).get("estado") == RADICADO:
                resultado = caso.radicacion.model_dump(mode="json")
                self.radicaciones.anotar(corrida.caso_id, {**hecho, "resultado": resultado})
        corrida.resultado = self._armar(corrida, e, sid)

    def _armar(self, corrida: Corrida, e: Ensamblado, solicitud_id: str | None) -> dict:
        from demo import vista
        caso = self.casos[corrida.caso_id]
        return vista.armar(e, solicitud_id, self.eventos(corrida), vista.datos_caso(caso),
                           entorno.ia_real(e.cfg, casos_externos=self.externos),
                           correo.leer(corrida.carpeta / "entrada" / caso.archivo),
                           verificacion=self.fuentes_verificacion, tiempos=self.tiempos_verificacion(corrida))

    def _recibir_y_analizar(self, corrida: Corrida, *, de_fondo: bool) -> None:
        from radicacion.app.job_p2 import CorridaP2

        caso = self.casos[corrida.caso_id]
        cfg = entorno.configuracion(corrida.carpeta, self.raiz_firma, casos_externos=self.externos, de_fondo=de_fondo)
        verificacion = self.verificacion()
        ensamblado = ensamblar_p2(cfg, origen=self._radicado(caso.id), parametros=self.ajustes,
                                  verificacion=VerificacionCronometrada(
                                      verificacion, corrida.ruta_tiempos_verificacion) if verificacion else None)
        corrida.contexto = {"ensamblado": ensamblado, "solicitud_id": None}
        solicitud_id = self._recepcion(cfg)
        corrida.contexto = {"ensamblado": ensamblado, "solicitud_id": solicitud_id}
        self._pasar_a_la_ia(corrida)
        CorridaP2(ensamblado.p2, ensamblado.kb, ensamblado.conciliador, cfg).analizar()
        corrida.resultado = self._armar(corrida, ensamblado, solicitud_id)

    def _publicar(self, trabajo: Trabajo) -> None:
        corrida = self._por_trabajo[trabajo.id]
        corrida.terminada_en = datetime.now(UTC).isoformat(timespec="seconds")
        self.ultimas[corrida.caso_id] = corrida
        corrida.etapa, corrida.estado = "listo", "terminada"
        if self.externos and not self.sin_ia(corrida):
            self._guardar_cache(corrida)
        self._dibujos.submit(self._adelantar_paginas, corrida)

    def _adelantar_paginas(self, corrida: Corrida) -> None:
        """Dibuja las primeras páginas de cada documento cuando el caso ya está a la vista; las demás, al abrirlas."""
        for documento in ((corrida.resultado or {}).get("documentos") or {}).values():
            for pagina in documento["paginas"][:paginas.PAGINAS_DE_ENTRADA]:
                if pagina["imagen"]:
                    self.pagina(corrida.id, documento["id"], pagina["numero"])

    def sin_ia(self, corrida: Corrida) -> bool:
        """La IA no respondió en esta corrida: el resultado se ve, pero no se guarda como definitivo."""
        return any(e.get("accion") == "falla_ia" for e in self.eventos(corrida))

    def antes(self, corrida: Corrida) -> int:
        """Cuántas solicitudes van antes en el turno de `corrida`."""
        return self.gestor.registro.antes(corrida.trabajo_id) if corrida.trabajo_id else 0

    def _solicitud(self, corrida: Corrida):
        """La solicitud de la corrida, también mientras se lee."""
        contexto = self._contexto(corrida)
        if contexto["solicitud_id"] is None:
            contexto["solicitud_id"] = next((e.datos["solicitud_id"] for e in self.gestor.registro.eventos(
                corrida.trabajo_id, limite=20) if e.tipo == "paso"), None)
        return contexto["ensamblado"].kb.obtener_solicitud(contexto["solicitud_id"]) if contexto["solicitud_id"] else None

    def _por_mostrar(self, corrida: Corrida, documento: str) -> tuple[bytes, str | None]:
        """Contenido de un documento del caso (o del que viene dentro de un anexo), abierto si tenía contraseña."""
        from demo import vista
        llave = (corrida.id, documento, corrida.estado)
        with self._candado_documentos:
            if llave not in self._abiertos:
                solicitud = self._solicitud(corrida)
                contexto = self._contexto(corrida)
                e, sid = contexto["ensamblado"], contexto["solicitud_id"]
                anexo = next((a for a in solicitud.anexos if a.id == documento.split(":")[0]), None) if solicitud else None
                if anexo is None or anexo.bloqueado:
                    return b"", None
                try:
                    original = e.originales.obtener(sid, anexo)
                except OriginalNoDisponible:
                    return b"", None
                self._abiertos[llave] = paginas.por_mostrar(
                    original, anexo.tipo_mime_real or anexo.tipo_mime_declarado,
                    documento.partition(":")[2], vista.claves_de(solicitud, e.kb.fragmentos(sid), e.cfg),
                    vista.MAXIMO_INTERNO)
                while len(self._abiertos) > 4:
                    self._abiertos.pop(next(iter(self._abiertos)))
            return self._abiertos[llave]

    def imagen(self, corrida_id: str, archivo: str) -> Path | None:
        """Imagen de una página. Las primeras de cada documento ya están dibujadas; las demás se dibujan al abrirlas."""
        corrida = self.corridas.get(corrida_id)
        if corrida is None:
            return None
        ruta = corrida.carpeta / "vista" / archivo
        partes = re.fullmatch(r"(.+)-(\d+)(?:-mini)?\.png", archivo)
        documentos = (corrida.resultado or {}).get("documentos") or {}
        documento = next((d for d in documentos if partes and d.replace(":", "_") == partes[1]), None)
        if not ruta.is_file() and documento is not None and corrida.contexto:
            self._dibujar(corrida, documento, int(partes[2]), ruta.parent)
        return ruta

    def pagina(self, corrida_id: str, documento: str, numero: int) -> Path | None:
        """La página que se está leyendo: se dibuja al pedirla, sin esperar a que termine la lectura."""
        corrida = self.corridas.get(corrida_id)
        if corrida is None or not corrida.contexto:
            return None
        ruta = corrida.carpeta / "vista" / f"{documento.replace(':', '_')}-{numero}.png"
        if not ruta.is_file():
            self._dibujar(corrida, documento, numero, ruta.parent)
        return ruta

    def _dibujar(self, corrida: Corrida, documento: str, numero: int, carpeta: Path) -> None:
        from demo import vista
        contenido, mime = self._por_mostrar(corrida, documento)
        if contenido:
            vista.dibujar_pagina(contenido, mime, carpeta, documento.replace(":", "_"), numero)

    def ubicar(self, corrida_id: str, documento: str, pagina: int, cita: str | None, valor: str | None,
               mostrado: str | None = None) -> dict:
        from demo import ubicacion
        corrida = self.corridas.get(corrida_id)
        if corrida is None or not corrida.contexto or not corrida.resultado:
            return {"estado": ubicacion.NO_UBICADA, "motivo": "caso no disponible"}
        r = corrida.resultado
        salida: dict = {"estado": ubicacion.NO_UBICADA, "motivo": "cita no ubicada", "valor": [], "cita": [],
                        "textos": {}}
        doc = (r.get("documentos") or {}).get(documento) or {}
        pag = next((p for p in doc.get("paginas", []) if p.get("numero") == pagina), None)
        for f in (pag or {}).get("fragmentos", []):
            en_texto = ubicacion.ubicar_en_texto(f["texto"], cita, valor, mostrado)
            if en_texto["estado"] != ubicacion.NO_UBICADA:
                salida["textos"][f["id"]] = en_texto
        if documento == "cuerpo" and r.get("correo"):
            for nombre, texto in (("cuerpo", r["correo"].get("cuerpo") or ""), ("asunto", r["correo"].get("asunto") or "")):
                en_texto = ubicacion.ubicar_en_texto(texto, cita, valor, mostrado)
                if en_texto["estado"] != ubicacion.NO_UBICADA:
                    salida["textos"][nombre] = en_texto
        if documento in ("cuerpo", "campos"):
            mejores = [t["estado"] for t in salida["textos"].values()]
            for estado in (ubicacion.EXACTO, ubicacion.SOLO_CITA, ubicacion.VALOR):
                if estado in mejores:
                    salida.update(estado=estado, motivo="")
                    break
            return salida
        contenido, mime = self._por_mostrar(corrida, documento)
        if not contenido:
            salida["motivo"] = "documento sin vista"
            return salida
        imagen = None if paginas.es_pdf(mime, contenido) else paginas.pagina(contenido, mime, pagina)
        salida.update(self.ubicador.localizar(f"{corrida_id}:{documento}", pagina, cita, valor, mostrado, contenido,
                                              mime, imagen))
        return salida

    def despues(self, corrida_id: str) -> dict:
        corrida = self.corridas.get(corrida_id)
        if corrida is None or not corrida.contexto:
            raise KeyError(corrida_id)
        with self._candado:
            if "despues" in corrida.contexto:
                return corrida.contexto["despues"]
            from datetime import timedelta

            from demo import vista
            from radicacion.dominio.modelos import ahora

            contexto = self._contexto(corrida)
            e, sid = contexto["ensamblado"], contexto["solicitud_id"]
            caso_bandeja = self.casos[corrida.caso_id]
            if caso_bandeja.verdad is not None:
                salida = vista.contra_verdad(e, sid, bandeja.leer_verdad(caso_bandeja.verdad))
                corrida.contexto["despues"] = salida
                return salida
            resumen = e.formulario.resumen(sid)
            if not resumen:
                return {"aplica": False}
            final = copy.deepcopy(resumen["resumen"])
            corregidos = []
            por_campo = {c["campo"]: c for c in final.get("campos", [])}
            for nombre, nuevo in (casos.CORRECCIONES.get(corrida.caso_id, ()) if not self.externos else ()):
                campo = por_campo.get(nombre)
                if campo is not None and campo.get("valor") is not None and campo["valor"] != nuevo:
                    campo["valor"] = nuevo
                    corregidos.append(vista.etiqueta(nombre))
                    break
            radicado = e.conciliacion.radicar_desde_formulario(final, usuario="radicador.demostracion")
            momento = ahora() + timedelta(seconds=e.cfg.conciliacion_espera_inicial_s + 1)
            e.conciliador.ejecutar(e.cfg.lote_conciliacion, momento=momento)
            caso = e.kb.obtener_caso(sid)
            c = caso.conciliacion if caso else None
            sugeridos = {x["campo"]: x["valor"] for x in resumen["resumen"].get("campos", []) if x.get("valor")}
            campos = [{"etiqueta": vista.etiqueta(k), "sugerido": vista._valor(k, sugeridos.get(k), e.catalogo),
                       "final": vista._valor(k, (c.valores_finales or {}).get(k), e.catalogo) if c else None,
                       "coincide": ok} for k, ok in ((c.comparacion or {}).items() if c else [])]
            aciertos = sum(1 for x in campos if x["coincide"])
            salida = {"aplica": True, "modo": "simulado", "conciliada": bool(c and c.estado.value == "conciliada"),
                      "numero": c.numero_radicado if c else radicado.numero_radicado,
                      "metodo": {"referencia": "Por la referencia de la solicitud en la descripción",
                                 "numero": "Por el número de radicado",
                                 "claves_naturales": "Por documento del afectado y fechas"}.get(
                                     c.metodo if c and c.metodo else "", "Pendiente"),
                      "estado": caso.estado.value if caso else None, "campos": campos,
                      "acierto": round(100 * aciertos / len(campos)) if campos else None,
                      "corregidos": corregidos}
            corrida.contexto["despues"] = salida
            return salida

    @staticmethod
    def _recepcion(cfg) -> str | None:
        from radicacion.app import job_p1
        from radicacion.app.contenedor import construir_p1

        contenedor = construir_p1(cfg)
        procesador = job_p1.ProcesadorRecepcion(contenedor.p1, contenedor.fuente,
                                                max_fallas_seguidas=cfg.fallas_para_abrir_circuito)
        procesador.ejecutar(cfg.lote_recepcion)
        return procesador.solicitudes[0] if procesador.solicitudes else None


@dataclass(frozen=True)
class _Escrito:
    original: Original
    llegada: datetime
    solicitud: Solicitud
    documentos: frozenset[str]


def _escrito(caso: bandeja.CasoBandeja) -> _Escrito | None:
    try:
        datos = correo.leer(caso.ruta_mensaje)
        llegada = datetime.fromisoformat(datos["fecha"]) if datos.get("fecha") else None
        anexos = correo.adjuntos(caso.ruta_mensaje) if datos.get("formato") == "correo" else []
    except (OSError, ValueError, TypeError):
        return None
    if llegada is None or datos.get("formato") != "correo" or not (datos.get("de") or {}).get("correo"):
        return None
    llegada = llegada if llegada.tzinfo else llegada.replace(tzinfo=UTC)
    solicitud, contenidos = crear_solicitud(Canal.CORREO, remitente=datos["de"]["correo"], asunto=datos["asunto"],
                                            cuerpo=datos["cuerpo"], anexos=anexos, recibido_en=llegada,
                                            enviado_en=llegada)
    original = original_de(solicitud)
    if original is None:
        return None
    return _Escrito(original, llegada, solicitud, documentos(solicitud, contenidos))


def _llegada_del_correo(ruta: Path) -> None:
    """La fuente de carpeta toma como recepción la llegada del archivo (su fecha de modificación)."""
    if ruta.suffix.lower() != ".eml":
        return
    try:
        fecha = correo.leer(ruta).get("fecha")
        momento = datetime.fromisoformat(fecha).timestamp() if fecha else None
    except (OSError, ValueError, TypeError):
        momento = None
    if momento is not None:
        os.utime(ruta, (momento, momento))


_FUENTES: dict[str, object] = {}
_CARGA_FUENTE = threading.Lock()


def fuente_institucional(origen: str | None = None):
    """Fuente local de la demostración (ficticia o la de `RAD_DEMO_FUENTE`), cargada una vez por archivo."""
    from radicacion.adaptadores.fuente_institucional_local import FuenteInstitucionalLocal

    ruta = entorno.ruta_fuente() or INSTITUCIONAL
    with _CARGA_FUENTE:
        if str(ruta) not in _FUENTES:
            fuente = FuenteInstitucionalLocal(ruta)
            _FUENTES[str(ruta)] = fuente.por_fecha() if fuente.tiene_fechas else fuente
        fuente = _FUENTES[str(ruta)]
    return fuente.sin_origen(origen) if origen else fuente


class VerificacionCronometrada:
    """La verificación en registros públicos del motor, que anota en `ruta` cuántos segundos tardó cada llamada."""

    def __init__(self, base, ruta: Path) -> None:
        self._base = base
        self._ruta = ruta

    @property
    def cuando(self):
        return self._base.cuando

    def verificar(self, pedidos):
        inicio = time.monotonic()
        try:
            return self._base.verificar(pedidos)
        finally:
            self._ruta.parent.mkdir(parents=True, exist_ok=True)
            with self._ruta.open("a", encoding="utf-8") as archivo:
                archivo.write(f"{time.monotonic() - inicio:.3f}\n")


_HISTORICOS: dict[tuple, object] = {}
_CANDADO_HISTORICOS = threading.Lock()


def _historicos(cfg):
    """El índice de radicados parecidos, uno por proceso; sin configurarlo o sin la IA real, ninguno."""
    from radicacion.app.contenedor import construir_ejemplos

    if cfg.proveedor_ia == "simulado":
        return None
    clave = (cfg.ejemplos_clasificacion, str(cfg.ruta_ejemplos), cfg.proyecto_gcp)
    with _CANDADO_HISTORICOS:
        if clave not in _HISTORICOS:
            _HISTORICOS[clave] = construir_ejemplos(cfg)
        return _HISTORICOS[clave]


def ensamblar_p2(cfg, *, radicacion: RadicacionDemostracion | None = None, origen: str | None = None,
                 verificacion=None, parametros: Parametros | None = None) -> Ensamblado:
    """P2 local como en `radicacion.app.contenedor`."""
    from radicacion.app.contenedor import originales_locales
    from radicacion.adaptadores.conciliacion_local import ConciliacionSimulada
    from radicacion.adaptadores.embeddings_local import EmbeddingsLocal
    from radicacion.adaptadores.formulario_local import FormularioLocal
    from radicacion.adaptadores.ia_fabrica import construir_ia
    from radicacion.adaptadores.protegidos import RadicacionProtegida
    from radicacion.base_conocimiento.sqlite_local import BaseConocimientoSQLite
    from radicacion.p2_analisis.conciliacion import Conciliador
    from radicacion.p2_analisis.pipeline import ProyectoAnalisis
    from radicacion.reglas.catalogo import cargar_catalogo
    from radicacion.reglas.motor import MotorReglas
    from radicacion.transversal.auditoria import AuditoriaJSONL
    from radicacion.transversal.resiliencia import CortaCircuitos

    entorno.exigir_local(cfg)
    cfg.dir_datos.mkdir(parents=True, exist_ok=True)
    kb = BaseConocimientoSQLite(cfg.dir_datos / "conocimiento.db", EmbeddingsLocal())
    originales = originales_locales(cfg)
    auditoria = AuditoriaJSONL(cfg.dir_datos / "auditoria.jsonl")
    catalogo = cargar_catalogo(cfg.dir_catalogos)
    parametros = parametros or Parametros(ParametrosFijos())

    def circuito(nombre: str) -> CortaCircuitos:
        return CortaCircuitos(cfg.fallas_para_abrir_circuito, cfg.segundos_reapertura_circuito, nombre=nombre)

    ia = construir_ia(cfg)
    radicacion = radicacion or RadicacionDemostracion(originales, catalogo, auditoria)
    formulario = FormularioLocal(cfg.dir_datos)
    fuente = fuente_institucional(origen)
    conciliacion = ConciliacionSimulada(cfg.dir_datos / "sgdea_radicados.json")
    p2 = ProyectoAnalisis(cfg, kb, ia, formulario, RadicacionProtegida(radicacion, circuito("sgdea")), fuente,
                          auditoria, MotorReglas(cfg.dir_catalogos), catalogo, parametros=parametros,
                          verificacion=verificacion, ejemplos=_historicos(cfg))
    conciliador = Conciliador(kb, conciliacion, p2.casos, auditoria, parametros, cfg)
    return Ensamblado(cfg, kb, originales, auditoria, p2, conciliador, formulario, radicacion, conciliacion, catalogo,
                      fuente, parametros)


MEMORIA_MINIMA_PRECALCULO_MB = 3072
_PAUSA_MEMORIA_S = 5.0


def _memoria_disponible_mb() -> int | None:
    """`MemAvailable` de /proc/meminfo (Linux); None donde no existe."""
    try:
        with open("/proc/meminfo", encoding="ascii") as archivo:
            for linea in archivo:
                if linea.startswith("MemAvailable:"):
                    return int(linea.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


def _esperar_memoria(minima_mb: int, pausa_s: float = _PAUSA_MEMORIA_S) -> None:
    """Espera mientras la memoria disponible esté por debajo de `minima_mb` (sin dato, no espera)."""
    avisado = False
    while (disponible := _memoria_disponible_mb()) is not None and disponible < minima_mb:
        if not avisado:
            log.info("precálculo en pausa: memoria disponible %d MB < %d MB", disponible, minima_mb)
            avisado = True
        time.sleep(pausa_s)


def _bajar_prioridad() -> None:
    """Prioridad baja para el hilo actual (Linux: por hilo; los procesos que lance la heredan)."""
    try:
        os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 19)
    except (AttributeError, OSError):
        pass
