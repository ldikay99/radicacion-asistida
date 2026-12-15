"""Banco de pruebas del OCR: documentos sintéticos con verdad de terreno."""
from __future__ import annotations

import gc
import hashlib
import json
import logging
import multiprocessing
import os
import subprocess  # nosec B404
import tempfile
import time
import zlib
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from radicacion.config import Config
from radicacion.evaluacion.banco_degradaciones import ESCENARIOS, codificar
from radicacion.evaluacion.banco_metricas import (
    CONFIANZA_ALTA,
    TOLERANCIAS_GLOBALES,
    LecturaPagina,
    Tolerancias,
    calibracion,
    comparar,
    evaluar_pagina,
    resumir,
)
from radicacion.evaluacion.banco_paginas import PLANTILLAS, Campo, carpeta_fuentes, generar

RUTA_LINEA_BASE = Path(__file__).with_name("linea_base_ocr.json")
PERFILES = ("rapido", "completo")
_CODIGOS_REVISION = frozenset({"baja_calidad", "error_lectura", "vacio", "danado", "excedido", "no_soportado",
                               "bloqueado", "protegido"})


@dataclass(frozen=True)
class Tarea:
    """Un documento del banco: plantillas (una por página) degradadas con un escenario."""
    plantillas: tuple[str, ...]
    escenario: str

    @property
    def id(self) -> str:
        return f"{self.escenario}__{'+'.join(self.plantillas)}"

    @property
    def semilla(self) -> int:
        return zlib.crc32(self.id.encode())


_RAPIDO = (
    Tarea(("solicitud",), "limpio"),
    Tarea(("dictamen",), "resolucion_150"),
    Tarea(("formulario_manuscrito",), "limpio"),
    Tarea(("cedula",), "foto_celular_2"),
    Tarea(("oficio",), "jpeg_2"),
    Tarea(("remision_fax",), "fax_2"),
    Tarea(("historia_clinica",), "fotocopia_2"),
    Tarea(("solicitud",), "rotacion_90"),
    Tarea(("informe_puesto",), "luz_desigual_2"),
    Tarea(("casi_blanca",), "limpio"),
)


def tareas(perfil: str) -> list[Tarea]:
    if perfil == "rapido":
        return list(_RAPIDO)
    if perfil != "completo":
        raise ValueError(f"perfil desconocido: {perfil}")
    rotativas = [p for p in PLANTILLAS if p not in ("solicitud", "blanca", "casi_blanca")]
    lista = [Tarea((p,), "limpio") for p in PLANTILLAS]
    for i, escenario in enumerate(e for e in ESCENARIOS if e != "limpio"):
        lista += [Tarea(("solicitud",), escenario), Tarea((rotativas[i % len(rotativas)],), escenario)]
    lista += [Tarea(("remision_fax", "historia_clinica"), "fax_3"), Tarea(("dictamen", "casi_blanca"), "fotocopia_1"),
              Tarea(("blanca",), "fotocopia_3"), Tarea(("blanca",), "bordes_escaner_2"), *_RAPIDO]
    return list(dict.fromkeys(lista))


@dataclass(frozen=True)
class DocumentoBanco:
    contenido: bytes
    nombre: str
    verdades: tuple[tuple[str, tuple[Campo, ...]], ...]


def generar_documento(tarea: Tarea) -> DocumentoBanco:
    escenario = ESCENARIOS[tarea.escenario]
    laminas, verdades = [], []
    for k, plantilla in enumerate(tarea.plantillas):
        pagina = generar(plantilla, tarea.semilla + k)
        laminas.append(escenario.aplicar(pagina.imagen, tarea.semilla + 1000 + k))
        verdades.append((pagina.texto, pagina.campos))
    contenido, extension = codificar(laminas, escenario.formato)
    return DocumentoBanco(contenido, f"{tarea.id}.{extension}", tuple(verdades))


def leer_documento(contenido: bytes, nombre: str, cfg: Config):
    """Lectura de un anexo con el lector de P1 (validación, extracción y cascada de OCR) sobre un almacén temporal."""
    from radicacion.adaptadores.almacen_local import AlmacenDocumentosLocal
    from radicacion.adaptadores.ocr_fabrica import construir_ocr
    from radicacion.dominio.modelos import Anexo, Canal, Solicitud
    from radicacion.p1_recepcion.lectura import Lector, decidir_lectura
    from radicacion.seguridad import detectar_mime

    with tempfile.TemporaryDirectory(prefix="banco_ocr_") as carpeta:
        almacen = AlmacenDocumentosLocal(carpeta)
        solicitud = Solicitud(canal=Canal.CORREO)
        anexo = Anexo(nombre=nombre, tipo_mime_real=detectar_mime(contenido, nombre), tamano_bytes=len(contenido),
                      sha256=hashlib.sha256(contenido).hexdigest())
        anexo.ruta_almacen = almacen.guardar(solicitud.id, anexo.id, contenido)
        solicitud.anexos.append(anexo)
        lector = Lector(cfg, almacen, construir_ocr(cfg))
        lector.iniciar(solicitud.id)
        try:
            return lector.ejecutar(solicitud, decidir_lectura(solicitud, cfg))
        finally:
            lector.finalizar(solicitud.id)


def lectura_de_pagina(resultado, numero: int, total: int) -> LecturaPagina:
    textos = [t for t in resultado.textos if t.pagina == numero or (t.pagina is None and total == 1)]
    errores = [e for e in resultado.errores if e.pagina in (numero, None) and e.codigo in _CODIGOS_REVISION]
    confianzas = [t.confianza for t in textos if t.confianza is not None]
    return LecturaPagina(
        texto="\n".join(t.texto for t in textos),
        confianza=min(confianzas) if confianzas else None,
        revision=bool(errores) or any(t.requiere_revision or t.estado == "baja_calidad" for t in textos),
        origenes=tuple(sorted({t.origen for t in textos})),
        motivos=tuple(sorted({f"{e.codigo}:{e.detalle}" if e.detalle else e.codigo for e in errores})))


def _estado_proceso(clave: str) -> int | None:
    try:
        for linea in Path("/proc/self/status").read_text().splitlines():
            if linea.startswith(clave + ":"):
                return int(linea.split()[1])
    except OSError:
        return None
    return None


def _reiniciar_pico() -> int | None:
    """Reinicia la memoria pico del proceso (VmHWM) y devuelve la memoria residente actual en kB."""
    try:
        Path("/proc/self/clear_refs").write_text("5")
    except OSError:
        return None
    return _estado_proceso("VmRSS")


def _pico_mb(inicio_kb: int | None) -> float | None:
    pico = _estado_proceso("VmHWM")
    return None if inicio_kb is None or pico is None else round(max(pico - inicio_kb, 0) / 1024, 1)


def _memoria_hijos_mb() -> float | None:
    try:
        import resource
    except ImportError:
        return None
    return round(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / 1024, 1)


def _trabajadores_aislados() -> list[int]:
    """Procesos hijos que son trabajadores aislados de la lectura (`spawn` de multiprocessing)."""
    propios = []
    for entrada in Path("/proc").glob("[0-9]*"):
        try:
            estado = (entrada / "stat").read_text()
            linea = (entrada / "cmdline").read_bytes()
        except OSError:
            continue
        if int(estado.rsplit(")", 1)[1].split()[1]) == os.getpid() and b"spawn_main" in linea:
            propios.append(int(entrada.name))
    return propios


def memoria_trabajadores_mb() -> tuple[float | None, float | None]:
    virtual, residente = [], []
    for pid in _trabajadores_aislados():
        try:
            lineas = Path(f"/proc/{pid}/status").read_text().splitlines()
        except OSError:
            continue
        valores = {linea.split(":")[0]: int(linea.split()[1]) for linea in lineas
                   if linea.startswith(("VmPeak:", "VmHWM:"))}
        virtual.append(valores.get("VmPeak", 0))
        residente.append(valores.get("VmHWM", 0))
    if not virtual:
        return None, None
    return round(max(virtual) / 1024, 1), round(max(residente) / 1024, 1)


def _arrancar_trabajadores(cfg: Config) -> None:
    """Arranca los trabajadores aislados antes de medir: en producción ya están vivos entre solicitudes."""
    from radicacion.p1_recepcion.formatos import aislamiento

    grupo = aislamiento.compartido(cfg.procesos_lectura, cfg.memoria_maxima_lectura_mb)
    with ThreadPoolExecutor(cfg.procesos_lectura) as hilos:
        list(hilos.map(lambda _: grupo.ejecutar(os.getpid, tiempo_maximo=cfg.timeout_ocr_s),
                       range(cfg.procesos_lectura)))


def evaluar_tarea(tarea: Tarea, cfg: Config, carpeta_documentos: str | None = None) -> list[dict]:
    """Genera el documento, lo lee y mide cada página. Corre en un proceso propio por documento."""
    os.environ.setdefault("OMP_THREAD_LIMIT", "1")
    logging.disable(logging.WARNING)
    documento = generar_documento(tarea)
    _arrancar_trabajadores(cfg)
    gc.collect()
    inicio_kb = _reiniciar_pico()
    inicio = time.perf_counter()
    resultado = leer_documento(documento.contenido, documento.nombre, cfg)
    segundos = time.perf_counter() - inicio
    memoria, memoria_hijos = _pico_mb(inicio_kb), _memoria_hijos_mb()
    virtual, residente = memoria_trabajadores_mb()
    limite = cfg.memoria_maxima_lectura_mb or None
    memorias = {"memoria_mb": memoria, "memoria_tesseract_mb": memoria_hijos, "memoria_trabajador_mb": virtual,
                "memoria_trabajador_residente_mb": residente, "limite_trabajador_mb": limite,
                "pico_sobre_limite": round(virtual / limite, 3) if virtual and limite else None}
    escenario = ESCENARIOS[tarea.escenario]
    total = len(documento.verdades)
    paginas, lecturas = [], []
    for numero, ((texto, campos), plantilla) in enumerate(zip(documento.verdades, tarea.plantillas), start=1):
        identidad = {"id": f"{tarea.id}#{numero}", "documento": tarea.id, "pagina": numero, "plantilla": plantilla,
                     "escenario": escenario.nombre, "familia": escenario.familia, "nivel": escenario.nivel,
                     "formato": escenario.formato}
        lectura = lectura_de_pagina(resultado, numero, total)
        pagina = evaluar_pagina(identidad, texto, campos, lectura, escenario.ilegible)
        paginas.append({**pagina, "segundos": round(segundos / total, 3), **memorias})
        lecturas.append({"referencia": texto, "campos": [vars(c) for c in campos], "lectura": lectura.texto,
                         "confianza": lectura.confianza, "motivos": list(lectura.motivos)})
    if carpeta_documentos:
        destino = Path(carpeta_documentos)
        (destino / documento.nombre).write_bytes(documento.contenido)
        (destino / f"{tarea.id}.json").write_text(json.dumps(lecturas, ensure_ascii=False, indent=2) + "\n",
                                                 encoding="utf-8")
    return paginas


def configuracion_banco(cfg: Config) -> Config:
    """Tesseract sin visión y con el análisis aislado de producción."""
    return cfg.model_copy(update={"proveedor_ocr": "tesseract", "vision_regiones": False, "aislar_lectura": True})


def idiomas_tesseract(cfg: Config) -> tuple[Path | None, tuple[str, ...]]:
    """Carpeta de modelos e idiomas instalados según `tesseract --list-langs`; sin binario, (None, ())."""
    try:
        salida = subprocess.run([cfg.ruta_tesseract or "tesseract", "--list-langs"], capture_output=True,  # nosec B603
                                text=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        return None, ()
    lineas = (salida.stdout + salida.stderr).splitlines()
    encabezado = next((linea for linea in lineas if linea.startswith("List of available languages")), "")
    carpeta = Path(encabezado.split('"')[1]) if encabezado.count('"') >= 2 else None
    inicio = lineas.index(encabezado) + 1 if encabezado else len(lineas)
    return carpeta, tuple(linea.strip() for linea in lineas[inicio:] if linea.strip())


def motor(cfg: Config) -> dict:
    """Motor, versión, idioma y huella (sha256, 12 caracteres) del modelo del idioma: identifican la referencia."""
    from radicacion.adaptadores.ocr_fabrica import construir_ocr

    ocr = construir_ocr(cfg)
    carpeta, _ = idiomas_tesseract(cfg)
    modelo = carpeta / f"{cfg.idioma_tesseract}.traineddata" if carpeta else None
    huella = hashlib.sha256(modelo.read_bytes()).hexdigest()[:12] if modelo and modelo.is_file() else ""
    return {"ocr": getattr(ocr, "motor", cfg.proveedor_ocr), "version": getattr(ocr, "version", ""),
            "idioma": cfg.idioma_tesseract, "modelo": huella}


def ejecutar(perfil: str, cfg: Config, *, trabajadores: int | None = None,
             carpeta_documentos: Path | None = None) -> dict:
    """Corre el perfil y devuelve el informe completo (agregados, calibración y detalle por página)."""
    cfg = configuracion_banco(cfg)
    lista = tareas(perfil)
    carpeta_fuentes()
    datos_motor = motor(cfg)
    if not datos_motor["version"] or cfg.idioma_tesseract not in idiomas_tesseract(cfg)[1]:
        raise RuntimeError(f"Tesseract o su idioma {cfg.idioma_tesseract} no están disponibles")
    trabajadores = trabajadores or min(4, os.cpu_count() or 1)
    if carpeta_documentos:
        carpeta_documentos.mkdir(parents=True, exist_ok=True)
    metodo = "forkserver" if "forkserver" in multiprocessing.get_all_start_methods() else "spawn"
    contexto = multiprocessing.get_context(metodo)
    if metodo == "forkserver":
        contexto.set_forkserver_preload([__name__])
    inicio = time.perf_counter()
    with ProcessPoolExecutor(trabajadores, mp_context=contexto, max_tasks_per_child=1) as grupo:
        futuros = [grupo.submit(evaluar_tarea, t, cfg, str(carpeta_documentos) if carpeta_documentos else None)
                   for t in lista]
        paginas = [p for f in futuros for p in f.result()]
    return informe(perfil, paginas, datos_motor, trabajadores, len(lista), time.perf_counter() - inicio)


def _agrupar(paginas: list[dict], clave: str) -> dict[str, dict]:
    grupos: dict[str, list[dict]] = {}
    for p in paginas:
        grupos.setdefault(p[clave], []).append(p)
    return {nombre: resumir(grupo) for nombre, grupo in grupos.items()}


def informe(perfil: str, paginas: list[dict], datos_motor: dict, trabajadores: int, documentos: int,
            segundos: float) -> dict:
    peligrosas = [p for p in paginas if p["lectura_errada"] and p["confianza"] is not None
                  and p["confianza"] >= CONFIANZA_ALTA and not p["fue_a_revision"]]
    return {
        "perfil": perfil, "motor": datos_motor, "trabajadores": trabajadores, "documentos": documentos,
        "paginas": len(paginas), "segundos_total": round(segundos, 1),
        "global": resumir(paginas), "calibracion": calibracion(paginas),
        "por_familia": _agrupar(paginas, "familia"), "por_escenario": _agrupar(paginas, "escenario"),
        "por_plantilla": _agrupar(paginas, "plantilla"),
        "peores": [_breve(p) for p in sorted(paginas, key=lambda p: -p["cer"])[:15]],
        "errores_silenciosos": [_breve(p) for p in sorted(peligrosas, key=lambda p: -p["cer"])],
        "paginas_detalle": paginas,
    }


def _breve(p: dict) -> dict:
    return {k: p[k] for k in ("id", "cer", "confianza", "fue_a_revision", "campos_fallidos", "motivos")}


_CLAVES_LINEA_BASE = ("motor", "trabajadores", "documentos", "paginas", "global", "calibracion", "por_familia",
                      "por_escenario")


def cargar_linea_base(ruta: Path = RUTA_LINEA_BASE) -> dict:
    return json.loads(ruta.read_text(encoding="utf-8")) if ruta.is_file() else {"version": 1, "perfiles": {}}


def guardar_linea_base(informe_perfil: dict, ruta: Path = RUTA_LINEA_BASE) -> Path:
    """Actualiza en el archivo solo el perfil del informe; los demás perfiles se conservan."""
    datos = cargar_linea_base(ruta)
    datos.setdefault("perfiles", {})[informe_perfil["perfil"]] = {k: informe_perfil[k] for k in _CLAVES_LINEA_BASE}
    ruta.write_text(json.dumps(datos, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return ruta


def comparar_con_linea_base(informe_perfil: dict, ruta: Path = RUTA_LINEA_BASE,
                            tolerancias: Tolerancias = Tolerancias(), estricta: bool = True) -> dict | None:
    base = cargar_linea_base(ruta).get("perfiles", {}).get(informe_perfil["perfil"])
    if base is None:
        return None
    motor_distinto = base["motor"] != informe_perfil["motor"]
    trabajadores_distintos = base["trabajadores"] != informe_perfil["trabajadores"]
    modo = "estricta" if estricta and not motor_distinto else "global"
    resultado = comparar(informe_perfil, base, tolerancias if modo == "estricta" else TOLERANCIAS_GLOBALES,
                         estricta=modo == "estricta", tiempos=not trabajadores_distintos)
    return {**resultado, "modo": modo, "motor_distinto": motor_distinto,
            "trabajadores_distintos": trabajadores_distintos}


def texto(inf: dict, comparacion: dict | None = None) -> str:
    g, m = inf["global"], inf["motor"]
    r = g["revision"]
    lineas = [
        f"Banco de OCR, perfil {inf['perfil']}: {inf['documentos']} documentos, {inf['paginas']} páginas; motor "
        f"{m['ocr']} {m['version']} ({m['idioma']}); {inf['trabajadores']} trabajadores; {inf['segundos_total']} s",
        "",
        f"CER {_n(g['cer_medio'])} (sin tildes {_n(g['cer_sin_tildes_medio'])}) · WER {_n(g['wer_medio'])} · "
        f"palabras recuperadas {_pct(g['palabras_recuperadas_media'])} · confianza media {_n(g['confianza_media'])}",
        f"Campos críticos impresos: {_pct(g['exactitud_campos'])} leídos, {_pct(g['exactitud_extraccion'])} "
        f"extraídos por las reglas, {g['valores_errados']} valores errados · manuscritos leídos: "
        f"{g['manuscritos']['correctos']}/{g['manuscritos']['esperados']}",
        f"Revisión: debía y fue {r['debe_y_fue']} · debía y no fue {r['debe_y_no_fue']} · no debía y fue "
        f"{r['no_debe_y_fue']} · no debía y no fue {r['no_debe_y_no_fue']}",
        f"Lecturas erradas {g['lecturas_erradas']} · con confianza ≥ {CONFIANZA_ALTA:.2f}: "
        f"{g['errores_confianza_alta']} · silenciosas (sin revisión): {g['errores_silenciosos']}",
        f"Tiempo por página: mediana {_n(g['segundos_mediana'], 2)} s, p95 {_n(g['segundos_p95'], 2)} s",
        f"Memoria pico por documento: lectura {_n(g['memoria_pico_mb'], 0)} MB, Tesseract "
        f"{_n(g['memoria_tesseract_pico_mb'], 0)} MB; trabajador aislado {_n(g['memoria_trabajador_pico_mb'], 0)} MB "
        f"virtuales ({_n(g['memoria_trabajador_residente_pico_mb'], 0)} MB residentes) de un límite de "
        f"{_n(g['limite_trabajador_mb'], 0)} MB: pico/límite {_n(g['pico_sobre_limite'], 2)}",
        "",
        "Campos      esperados  leídos  extraídos  errados  exactitud",
    ]
    lineas += [f"  {c:<10}{v['esperados']:>10}{v['correctos']:>8}{v['extraidos']:>11}{v['errados']:>9}"
               f"{_pct(v['exactitud']):>11}" for c, v in g["campos"].items()]
    lineas += ["", "Calibración: tramo de confianza  páginas  confianza  CER medio  erradas  brecha"]
    lineas += [f"  {f['tramo']:<29}{f['paginas']:>8}{_n(f['confianza_media']):>11}{_n(f['cer_medio']):>11}"
               f"{f['lecturas_erradas']:>9}{_n(f['brecha']):>8}" for f in inf["calibracion"]]
    for titulo, grupos in (("Familia", inf["por_familia"]), ("Escenario", inf["por_escenario"]),
                           ("Plantilla", inf["por_plantilla"])):
        lineas += ["", f"{titulo:<30} pág    CER  s/tilde   WER  campos  manusc.  debía-no  conf.alta  silenc.  s/pág"]
        lineas += [_fila(nombre, v) for nombre, v in sorted(grupos.items(), key=lambda x: -(x[1]["cer_medio"] or 0))]
    lineas += ["", "Peores páginas (CER):"]
    lineas += [f"  {p['id']}: CER {p['cer']}, confianza {_n(p['confianza'])}, revisión "
               f"{'sí' if p['fue_a_revision'] else 'no'}, campos fallidos {', '.join(p['campos_fallidos']) or '—'}"
               for p in inf["peores"]]
    lineas += ["", f"Lecturas erradas con confianza ≥ {CONFIANZA_ALTA:.2f} que no fueron a revisión:"]
    lineas += [f"  {p['id']}: CER {p['cer']}, confianza {_n(p['confianza'])}, campos fallidos "
               f"{', '.join(p['campos_fallidos']) or '—'}" for p in inf["errores_silenciosos"]] or ["  (ninguna)"]
    if comparacion is not None:
        lineas += ["", f"Comparación {comparacion['modo']} con la línea base"
                   + (" (motor distinto)" if comparacion["motor_distinto"] else "")
                   + (" (otro número de trabajadores)" if comparacion["trabajadores_distintos"] else "") + ":"]
        lineas += [f"  REGRESIÓN {x}" for x in comparacion["regresiones"]] or ["  sin regresiones"]
        lineas += [f"  mejora {x}" for x in comparacion["mejoras"]]
    return "\n".join(lineas) + "\n"


def _fila(nombre: str, v: dict) -> str:
    m = v["manuscritos"]
    manuscritos = f"{m['correctos']}/{m['esperados']}" if m["esperados"] else "—"
    return (f"  {nombre:<28}{v['paginas']:>5}{_n(v['cer_medio']):>7}{_n(v['cer_sin_tildes_medio']):>9}"
            f"{_n(v['wer_medio']):>6}{_pct(v['exactitud_campos']):>8}{manuscritos:>9}"
            f"{v['revision']['debe_y_no_fue']:>10}{v['errores_confianza_alta']:>11}{v['errores_silenciosos']:>9}"
            f"{_n(v['segundos_mediana'], 1):>7}")


def _n(valor: float | None, decimales: int = 3) -> str:
    return "—" if valor is None else f"{valor:.{decimales}f}"


def _pct(valor: float | None) -> str:
    return "—" if valor is None else f"{100 * valor:.0f} %"
