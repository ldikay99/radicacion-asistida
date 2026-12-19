"""Evaluación con casos reales."""
from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import os
import re
import shutil
import time
from collections.abc import Iterable
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from radicacion.campos import cargar_esquema
from radicacion.campos.sgdea import cargar_catalogo_sgdea, decodificar
from radicacion.config import Config
from radicacion.dominio.modelos import TipoGestion
from radicacion.parametros import DEFINICIONES
from radicacion.texto import plegar

log = logging.getLogger(__name__)

MENSAJE = "mensaje.eml"
VERDAD = "verdad.json"
META = "meta.json"
UMBRAL_PRODUCCION = DEFINICIONES["umbral_confianza"].defecto
_GRUPOS = ("remitente", "afectado", "tramite", "solicitud")
_FORMATOS_FECHA = ("%d/%m/%Y", "%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S")


@dataclass(frozen=True)
class CasoReal:
    id: str
    carpeta: Path
    verdad: dict[str, str]
    categoria: str | None = None

    @property
    def mensaje(self) -> Path:
        return self.carpeta / MENSAJE


def cargar_casos(carpeta: Path, solo: Iterable[str] | None = None) -> list[CasoReal]:
    """Casos de la carpeta con `mensaje.eml` y `verdad.json`."""
    carpeta = Path(carpeta).expanduser()
    if not carpeta.is_dir():
        raise FileNotFoundError("la carpeta de casos no existe")
    elegidos = set(solo) if solo is not None else None
    casos = []
    for sub in sorted(p for p in carpeta.iterdir() if p.is_dir() and not p.name.startswith(("_", "."))):
        if elegidos is not None and sub.name not in elegidos:
            continue
        if not (sub / MENSAJE).is_file() or not (sub / VERDAD).is_file():
            continue
        meta = _json(sub / META) if (sub / META).is_file() else {}
        casos.append(CasoReal(sub.name, sub, leer_verdad(sub / VERDAD),
                              meta.get("categoria_remitente") if isinstance(meta, dict) else None))
    return casos


def leer_lista(ruta: Path) -> list[str]:
    """Identificadores de casos, uno por línea (se ignoran las líneas vacías y las que empiezan por #)."""
    lineas = Path(ruta).expanduser().read_text(encoding="utf-8").splitlines()
    return [x.strip() for x in lineas if x.strip() and not x.strip().startswith("#")]


def leer_verdad(ruta: Path) -> dict[str, str]:
    """Campo → valor final en SGDEA como valor interno."""
    datos = _json(ruta)
    if not isinstance(datos, dict):
        return {}
    if isinstance(datos.get("campos"), dict):
        datos = datos["campos"]
    if not any(isinstance(datos.get(g), dict) for g in _GRUPOS):
        return {str(k): str(v) for k, v in datos.items() if v not in (None, "") and not isinstance(v, (dict, list))}
    esquema = cargar_esquema()
    si_falta = cargar_catalogo_sgdea().si_falta
    crudos = {campo: d for g in _GRUPOS for campo, d in (datos.get(g) or {}).items()
              if campo in esquema.campos and isinstance(d, dict)}
    verdad: dict[str, str] = {}
    tramite = _tramite(crudos)
    for campo, d in crudos.items():
        valor = d.get("valor")
        if valor is None or str(valor).strip() == "":
            continue
        crudo = ("true" if valor else "false") if isinstance(valor, bool) else str(valor).strip()
        if campo in si_falta and _por_omision(si_falta[campo], crudo):
            continue
        if campo == "tipo_tramite":
            interno = tramite.value if tramite else None
        elif campo == "tipo_solicitud":
            interno = d.get("subtipo") or _subtipo(tramite, crudo)
        else:
            interno = decodificar(esquema.campos[campo], crudo, _FORMATOS_FECHA, tramite=tramite).valor
        if interno:
            verdad[campo] = interno
    if tramite and "tipo_tramite" not in verdad and "tipo_solicitud" in verdad:
        verdad["tipo_tramite"] = tramite.value
    return verdad


def _tramite(crudos: dict[str, dict]) -> TipoGestion | None:
    """Trámite del radicado: el que nombra el campo."""
    nombre = (crudos.get("tipo_tramite") or {}).get("valor")
    for tipo, tramite in cargar_catalogo_sgdea().tramites.items():
        if nombre and plegar(tramite.tipo_tramite) == plegar(str(nombre)):
            return TipoGestion(tipo)
    if (crudos.get("tipo_solicitud") or {}).get("subtipo"):
        return TipoGestion.MEDICINA_LABORAL
    return None


def _subtipo(tramite: TipoGestion | None, codigo: str) -> str | None:
    from radicacion.config import Config as _Config
    from radicacion.reglas.catalogo import cargar_catalogo

    if tramite is None:
        return None
    definicion = cargar_catalogo(_Config().dir_catalogos).tipo(tramite)
    return next((n for n, s in definicion.subtipos.items() if str(s.codigo_sgdea) == codigo), None) \
        if definicion else None


def _por_omision(defecto: str | bool, crudo: str) -> bool:
    texto = ("true" if defecto else "false") if isinstance(defecto, bool) else str(defecto)
    return plegar(texto) == plegar(crudo)


def _json(ruta: Path) -> object:
    return json.loads(Path(ruta).read_text(encoding="utf-8"))


_BLOQUE_ID = re.compile(r"FRAGMENTO id=(?P<id>[^\s|]+) \| documento=(?P<doc>[^|]*)\| pagina=(?P<pag>[^|]*)\|[^\n]*\n"
                        r"<<<DATOS [^>]*>>>\n(?P<texto>.*?)\n<<<FIN DATOS", re.DOTALL)


class IAConCache:
    """`ProveedorIA` que guarda cada respuesta por el contenido que recibió."""

    def __init__(self, ia, carpeta: Path) -> None:
        self._ia = ia
        self._carpeta = Path(carpeta)
        self._carpeta.mkdir(parents=True, exist_ok=True)
        self.nombre = getattr(ia, "nombre", "ia")
        self.reintenta = getattr(ia, "reintenta", False)
        self.aciertos = 0
        self.llamadas = 0
        if hasattr(ia, "con_semilla"):
            self.con_semilla = lambda indice: IAConCache(ia.con_semilla(indice), self._carpeta)

    def generar(self, instrucciones_sistema: str, contenido_usuario: str) -> str:
        reales = _ids_canonicos(contenido_usuario)
        canonico = _reemplazar(contenido_usuario, reales)
        modelo = getattr(self._ia, "huella", None) or getattr(self._ia, "modelo", self.nombre)
        llave = hashlib.sha256("\0".join([str(modelo), instrucciones_sistema, canonico]).encode("utf-8")).hexdigest()
        ruta = self._carpeta / f"{llave}.json"
        if ruta.is_file():
            self.aciertos += 1
            guardada = json.loads(ruta.read_text(encoding="utf-8"))["respuesta"]
            return _reemplazar(guardada, {c: r for r, c in reales.items()})
        self.llamadas += 1
        respuesta = self._ia.generar(instrucciones_sistema, contenido_usuario)
        temporal = ruta.with_suffix(".tmp")
        temporal.write_text(json.dumps({"respuesta": _reemplazar(respuesta, reales)}, ensure_ascii=False),
                            encoding="utf-8")
        temporal.replace(ruta)
        return respuesta

    def generar_con_herramientas(self, instrucciones_sistema: str, contenido_usuario: str, herramientas) -> str:
        from radicacion.p2_analisis import herramientas as declaradas
        reales = _ids_de_fragmentos(herramientas.fragmentos)
        canonico = _reemplazar(contenido_usuario, reales)
        modelo = getattr(self._ia, "huella", None) or getattr(self._ia, "modelo", self.nombre)
        # Otra descripción de las herramientas cambia lo que la IA consulta: no reutiliza la respuesta guardada.
        llave = hashlib.sha256("\0".join([str(modelo), "herramientas", instrucciones_sistema, canonico,
                                           herramientas.huella(), json.dumps(declaradas.DECLARACIONES, sort_keys=True),
                                           *([f"respuestas={declaradas.VERSION_RESPUESTAS}"]
                                             if declaradas.VERSION_RESPUESTAS > 1 else []),
                                           *([f"razonamiento={herramientas.razonamiento}"]
                                             if getattr(herramientas, "razonamiento", (None, None)) != (None, None)
                                             else [])]
                                          ).encode("utf-8")).hexdigest()
        ruta = self._carpeta / f"{llave}.json"
        from radicacion.adaptadores.consumo_ia import consumo_del_hilo, sumar_al_proceso
        if ruta.is_file():
            self.aciertos += 1
            guardado = json.loads(ruta.read_text(encoding="utf-8"))
            sumar_al_proceso(guardado.get("consumo") or {}, herramientas=guardado.get("llamadas_herramientas", 0),
                             vacias=guardado.get("busquedas_vacias", 0), pedidos=1,
                             segundos_ia=guardado.get("segundos", 0.0))
            return _reemplazar(guardado["respuesta"], {c: r for r, c in reales.items()})
        self.llamadas += 1
        consumo_del_hilo(reiniciar=True)
        inicio = time.perf_counter()
        respuesta = self._ia.generar_con_herramientas(instrucciones_sistema, contenido_usuario, herramientas)
        segundos = round(time.perf_counter() - inicio, 2)
        consumo = dict(consumo_del_hilo())
        sumar_al_proceso(consumo, herramientas=herramientas.llamadas, vacias=getattr(herramientas, "vacias", 0),
                         pedidos=1, segundos_ia=segundos)
        from radicacion.p2_analisis.sugerencia import extraer_respuesta
        if extraer_respuesta(respuesta) is None:
            return respuesta
        temporal = ruta.with_suffix(".tmp")
        temporal.write_text(json.dumps({"respuesta": _reemplazar(respuesta, reales),
                                        "llamadas_herramientas": herramientas.llamadas,
                                        "busquedas_vacias": getattr(herramientas, "vacias", 0),
                                        "consumo": consumo, "segundos": segundos},
                                       ensure_ascii=False),
                            encoding="utf-8")
        temporal.replace(ruta)
        return respuesta


def _ids_de_fragmentos(fragmentos) -> dict[str, str]:
    salida: dict[str, str] = {}
    usados: dict[str, int] = {}
    for f in fragmentos:
        base = "F" + hashlib.sha256(f"{f.documento_nombre}|{f.pagina}|{f.texto}".encode()).hexdigest()[:12]
        usados[base] = usados.get(base, 0) + 1
        salida[f.id] = base if usados[base] == 1 else f"{base}_{usados[base]}"
    return salida


def _ids_canonicos(contenido: str) -> dict[str, str]:
    """Id real de cada fragmento → id estable (huella de documento, página y texto; repetidos numerados)."""
    salida: dict[str, str] = {}
    usados: dict[str, int] = {}
    for m in _BLOQUE_ID.finditer(contenido):
        base = "F" + hashlib.sha256(f"{m['doc']}|{m['pag']}|{m['texto']}".encode()).hexdigest()[:12]
        usados[base] = usados.get(base, 0) + 1
        salida[m["id"]] = base if usados[base] == 1 else f"{base}_{usados[base]}"
    return salida


def _reemplazar(texto: str, mapa: dict[str, str]) -> str:
    if not mapa:
        return texto
    patron = re.compile("|".join(re.escape(k) for k in sorted(mapa, key=len, reverse=True)))
    return patron.sub(lambda m: mapa[m.group(0)], texto)


@dataclass
class Opciones:
    ia: str = "simulada"
    fuente: Path | None = None
    incluir_propio: bool = False
    antes_del_caso: bool = False
    umbral: float = UMBRAL_PRODUCCION
    cache_ia: Path | None = None
    trabajadores: int = 1
    reusar_lectura: bool = False
    ejemplos: Path | None = None
    corridas_p1: int = 1
    replica: tuple[str, str, str] | None = None


@dataclass
class ResultadoCaso:
    caso: str
    categoria: str | None
    verdad: dict[str, str]
    decision: str
    confianza: float = 0.0
    motivos: list[str] = field(default_factory=list)
    observaciones: list[str] = field(default_factory=list)
    campos: dict[str, dict] = field(default_factory=dict)
    datos_p1: list[dict] = field(default_factory=list)
    datos_ia: list[dict] = field(default_factory=list)
    fragmentos: list[dict] = field(default_factory=list)
    remitente_canal: str | None = None
    tipo_gestion: str | None = None
    error: str | None = None
    segundos: float = 0.0
    consumo: dict = field(default_factory=dict)


def ejecutar(casos: list[CasoReal], trabajo: Path, base: Config, opciones: Opciones) -> list[ResultadoCaso]:
    """Corre cada caso aislado; con varios trabajadores, en procesos aparte."""
    os.environ.setdefault("OMP_THREAD_LIMIT", "1")
    trabajo = Path(trabajo)
    trabajo.mkdir(parents=True, exist_ok=True)
    if opciones.ia == "real" and not base.ia_configurada:
        raise ValueError("; ".join(base.credenciales_ia_faltantes) or "la IA real exige RAD_PROVEEDOR_IA con un proveedor")
    argumentos = [(c, trabajo, base, opciones) for c in casos]
    if opciones.trabajadores <= 1 or len(casos) <= 1:
        return [_caso_protegido(*a) for a in argumentos]
    with ProcessPoolExecutor(max_workers=opciones.trabajadores) as pool:
        return list(pool.map(_caso_protegido, *zip(*argumentos)))


def _caso_protegido(caso: CasoReal, trabajo: Path, base: Config, opciones: Opciones) -> ResultadoCaso:
    inicio = time.perf_counter()
    try:
        resultado = correr_caso(caso, trabajo / caso.id, base, opciones)
    except Exception as error:  # noqa: BLE001 - un caso que falla no detiene la evaluación
        log.error("evaluacion: caso con error caso=%s error=%s", caso.id, type(error).__name__, exc_info=True)
        resultado = ResultadoCaso(caso.id, caso.categoria, caso.verdad, "error", error=type(error).__name__)
    resultado.segundos = round(time.perf_counter() - inicio, 1)
    guardar_resultado(resultado, trabajo / caso.id)
    return resultado


RESULTADO = "resultado.json"


def guardar_resultado(resultado: ResultadoCaso, carpeta: Path) -> None:
    """Lo observado en el caso (con el texto leído): permite rehacer el diagnóstico sin volver a correr el caso."""
    carpeta.mkdir(parents=True, exist_ok=True)
    (carpeta / RESULTADO).write_text(json.dumps(dataclasses.asdict(resultado), ensure_ascii=False, default=str),
                                     encoding="utf-8")


def releer(casos: list[CasoReal], trabajo: Path) -> list[ResultadoCaso]:
    """Resultados guardados de una corrida anterior, con la verdad vigente de cada caso."""
    salida = []
    for caso in casos:
        ruta = Path(trabajo) / caso.id / RESULTADO
        if not ruta.is_file():
            salida.append(ResultadoCaso(caso.id, caso.categoria, caso.verdad, "error", error="sin_resultado"))
            continue
        datos = json.loads(ruta.read_text(encoding="utf-8"))
        datos.update(verdad=caso.verdad, categoria=caso.categoria)
        salida.append(ResultadoCaso(**datos))
    return salida


_FUENTES: dict[str, object] = {}
_VERIFICACIONES: dict[str, object] = {}


def _verificacion(cfg: Config, trabajo: Path):
    """Verificación externa de la corrida (None si está apagada): una por proceso."""
    if not cfg.verificacion_externa:
        return None
    clave = str(trabajo)
    if clave not in _VERIFICACIONES:
        from radicacion.adaptadores.embeddings_local import EmbeddingsLocal
        from radicacion.app.contenedor import construir_verificacion
        from radicacion.base_conocimiento.sqlite_local import BaseConocimientoSQLite

        cache = BaseConocimientoSQLite(Path(trabajo) / "verificaciones.db", EmbeddingsLocal())
        _VERIFICACIONES[clave] = construir_verificacion(cfg, cache)
    return _VERIFICACIONES[clave]


def _fuente(opciones: Opciones, caso: CasoReal):
    fuente = fuente_cargada(opciones)
    return fuente if opciones.incluir_propio and not opciones.antes_del_caso else fuente.sin_origen(caso.id)


def fuente_cargada(opciones: Opciones):
    from radicacion.adaptadores.fuente_institucional_local import FIXTURES, FuenteInstitucionalLocal

    ruta = str(opciones.fuente or FIXTURES)
    clave = f"{ruta}|{'|'.join(opciones.replica or ())}"
    if clave not in _FUENTES:
        historial = None
        if opciones.replica:
            from radicacion.adaptadores.historial_correos_sgdea import HistorialCorreosSGDEA
            historial = HistorialCorreosSGDEA(*opciones.replica)
        _FUENTES[clave] = FuenteInstitucionalLocal(Path(ruta), historial=historial)
    return _FUENTES[clave].por_fecha() if opciones.antes_del_caso else _FUENTES[clave]


def _ia(cfg: Config, opciones: Opciones):
    from radicacion.adaptadores.ia_fabrica import construir_ia

    if opciones.ia == "real" and opciones.cache_ia:
        return construir_ia(cfg, lambda ia: IAConCache(ia, opciones.cache_ia))
    return construir_ia(cfg)


_INDICES: dict[str, object] = {}


def _ejemplos(cfg: Config, opciones: Opciones):
    """Índice de casos históricos de la corrida (uno por proceso), con los vectores del mismo modelo que lo creó."""
    if opciones.ejemplos is None:
        return None
    ruta = str(opciones.ejemplos)
    if ruta not in _INDICES:
        from radicacion.adaptadores.ejemplos_sqlite import EjemplosSQLite
        from radicacion.app.contenedor import embeddings_consulta
        from radicacion.base_conocimiento.ejemplos import IndiceEjemplos

        if not Path(ruta).is_file():
            raise FileNotFoundError("el índice de ejemplos no existe")
        _INDICES[ruta] = IndiceEjemplos(EjemplosSQLite(ruta), embeddings_consulta(cfg))
    return _INDICES[ruta]


LECTURA = "lectura"
SOLICITUD = "solicitud.txt"


def _lectura_guardada(carpeta: Path) -> str | None:
    ruta = carpeta / SOLICITUD
    return ruta.read_text(encoding="utf-8").strip() or None if ruta.is_file() else None


def _extraer_de_nuevo(base_datos: Path, sid: str) -> None:
    """Rehace la extracción por reglas de P1 sobre los fragmentos ya leídos (sin volver a leer ni a hacer OCR)."""
    import sqlite3

    from radicacion.adaptadores.embeddings_local import EmbeddingsLocal
    from radicacion.base_conocimiento.sqlite_local import BaseConocimientoSQLite
    from radicacion.p1_recepcion.extraccion import extraer_datos

    kb = BaseConocimientoSQLite(base_datos, EmbeddingsLocal())
    try:
        previos = kb.datos(sid)
        nuevos = extraer_datos(kb.fragmentos(sid))
    finally:
        kb.cerrar()
    with sqlite3.connect(base_datos) as con:
        con.execute("DELETE FROM datos_extraidos WHERE solicitud_id = ?", (sid,))
    kb = BaseConocimientoSQLite(base_datos, EmbeddingsLocal())
    try:
        kb.guardar_datos(sid, conservar_extraccion(previos, nuevos))
    finally:
        kb.cerrar()


def conservar_extraccion(previos: list, nuevos: list) -> list:
    claves = {(d.campo, d.valor) for d in nuevos}
    conservados = [d for d in previos if (d.campo, d.valor) in claves]
    vistos = {(d.campo, d.valor) for d in conservados}
    return conservados + [d for d in nuevos if (d.campo, d.valor) not in vistos]


def correr_caso(caso: CasoReal, carpeta: Path, base: Config, opciones: Opciones) -> ResultadoCaso:
    from radicacion.adaptadores.embeddings_local import EmbeddingsLocal
    from radicacion.adaptadores.formulario_local import FormularioLocal
    from radicacion.adaptadores.sgdea_simulado import SGDEASimulado
    from radicacion.app.contenedor import construir_p1
    from radicacion.app.job_p1 import ProcesadorRecepcion
    from radicacion.base_conocimiento.sqlite_local import BaseConocimientoSQLite
    from radicacion.dominio.modelos import OrigenDecision
    from radicacion.p2_analisis.pipeline import ProyectoAnalisis
    from radicacion.parametros import Parametros, ParametrosFijos
    from radicacion.reglas.motor import MotorReglas
    from radicacion.transversal.auditoria import AuditoriaJSONL

    entrada, lectura = carpeta / "entrada", carpeta / LECTURA
    cfg = base.model_copy(update={"ambiente": "local", "dir_datos": carpeta / "datos", "dir_entrada": entrada,
                                  "proveedor_ia": base.proveedor_ia if opciones.ia == "real" else "simulado"})
    sid = _lectura_guardada(lectura) if opciones.reusar_lectura else None
    if sid is not None:
        shutil.rmtree(cfg.dir_datos, ignore_errors=True)
        shutil.copytree(lectura, cfg.dir_datos)
        _extraer_de_nuevo(cfg.dir_datos / "conocimiento.db", sid)
    else:
        shutil.rmtree(carpeta, ignore_errors=True)
        entrada.mkdir(parents=True)
        shutil.copy(caso.mensaje, entrada / MENSAJE)
        c1 = construir_p1(cfg)
        procesador = ProcesadorRecepcion(c1.p1, c1.fuente, max_fallas_seguidas=cfg.fallas_para_abrir_circuito)
        procesador.ejecutar(cfg.lote_recepcion)
        for _ in range(max(opciones.corridas_p1, 1) - 1):
            if not ProcesadorRecepcion(c1.p1, c1.fuente, max_fallas_seguidas=cfg.fallas_para_abrir_circuito) \
                    .ejecutar(cfg.lote_recepcion).get("releidas"):
                break
        c1.kb.cerrar()
        sid = procesador.solicitudes[0] if procesador.solicitudes else None
        if sid is None:
            return ResultadoCaso(caso.id, caso.categoria, caso.verdad, "sin_caso")
        shutil.copytree(cfg.dir_datos, lectura)
        (lectura / SOLICITUD).write_text(sid, encoding="utf-8")
    kb = BaseConocimientoSQLite(cfg.dir_datos / "conocimiento.db", EmbeddingsLocal())
    try:
        parametros = Parametros(ParametrosFijos({"umbral_confianza": opciones.umbral,
                                                 "asignacion_automatica_activa": True}))
        p2 = ProyectoAnalisis(cfg, kb, _ia(cfg, opciones), FormularioLocal(cfg.dir_datos), SGDEASimulado(),
                              _fuente(opciones, caso), AuditoriaJSONL(cfg.dir_datos / "auditoria.jsonl"),
                              MotorReglas(cfg.dir_catalogos), parametros=parametros,
                              ejemplos=_ejemplos(cfg, opciones),
                              verificacion=_verificacion(cfg, carpeta.parent))
        from radicacion.adaptadores.consumo_ia import consumo_del_proceso
        consumo_del_proceso(reiniciar=True)
        inicio = time.perf_counter()
        for pendiente in kb.solicitudes_por_analizar(10):
            p2.analizar(pendiente.solicitud_id, pendiente.lectura_version)
        resultado = _observar(caso, kb, sid, OrigenDecision.AUTOMATICA)
        resultado.consumo = {**consumo_del_proceso(), "segundos_p2": round(time.perf_counter() - inicio, 2)}
        return resultado
    finally:
        kb.cerrar()


def _observar(caso: CasoReal, kb, sid: str, automatica) -> ResultadoCaso:
    solicitud = kb.obtener_solicitud(sid)
    c = kb.obtener_caso(sid)
    fragmentos = kb.fragmentos(sid)
    resultado = ResultadoCaso(
        caso.id, caso.categoria, caso.verdad, "sin_caso", remitente_canal=solicitud.remitente if solicitud else None,
        datos_p1=[{"campo": d.campo, "valor": d.valor, "fragmento": d.evidencia.fragmento_id, "cita": d.evidencia.cita}
                  for d in kb.datos(sid)],
        fragmentos=[{"id": f.id, "documento": f.documento_nombre, "pagina": f.pagina, "origen": f.origen_texto,
                     "confianza": f.confianza_lectura, "revision": f.requiere_revision, "texto": f.texto}
                    for f in fragmentos])
    if c is None or c.validacion is None:
        return resultado
    resultado.decision = "automatica" if c.origen_decision == automatica else "formulario"
    resultado.confianza = c.validacion.confianza_ajustada
    resultado.motivos = list(c.motivos_revision)
    resultado.observaciones = list(c.validacion.observaciones)
    resultado.tipo_gestion = c.sugerencia.tipo_gestion.value if c.sugerencia else None
    resultado.datos_ia = [{"campo": d.campo, "valor": d.valor, "fragmento": d.evidencia.fragmento_id,
                           "cita": d.evidencia.cita} for d in (c.sugerencia.datos if c.sugerencia else [])]
    resultado.campos = {e.campo: {"valor": e.valor, "fuente": e.fuente, "metodo": e.metodo, "confianza": e.confianza,
                                  "obligatorio": e.obligatorio, "advertencias": list(e.advertencias),
                                  "fragmento": e.evidencia.fragmento_id if e.evidencia else None,
                                  "cita": e.evidencia.cita if e.evidencia else None,
                                  "validacion": e.validacion.motivo if e.validacion else None}
                        for e in c.validacion.campos}
    return resultado
