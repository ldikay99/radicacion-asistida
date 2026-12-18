"""Configuración de la demostración y su candado de ambiente."""
from __future__ import annotations

import logging
import os
from pathlib import Path

from radicacion.config import Config, cargar

log = logging.getLogger(__name__)

AMBIENTE_PERMITIDO = "local"
DIR_TRABAJO_DEFECTO = Path("/tmp/radicacion-demo")


class AmbienteNoPermitido(RuntimeError):
    pass


VARIABLE_VERIFICACION = "RAD_VERIFICACION_EXTERNA"
_SI_NO = {"si": True, "sí": True, "no": False}


def _cargar() -> Config:
    """Configuración del ambiente; `RAD_VERIFICACION_EXTERNA` admite además `si` y `no`."""
    valor = os.environ.get(VARIABLE_VERIFICACION, "").strip().lower()
    return Config(verificacion_externa=_SI_NO[valor]) if valor in _SI_NO else cargar()


def exigir_local(cfg: Config | None = None) -> Config:
    """Configuración vigente, solo si el ambiente es local (la variable y la configuración cargada)."""
    variable = os.environ.get("RAD_AMBIENTE", AMBIENTE_PERMITIDO).strip().lower()
    cfg = cfg or _cargar()
    if variable != AMBIENTE_PERMITIDO or cfg.ambiente.strip().lower() != AMBIENTE_PERMITIDO:
        raise AmbienteNoPermitido(
            f"la demostración solo corre con RAD_AMBIENTE={AMBIENTE_PERMITIDO} (ambiente actual: {cfg.ambiente})")
    return cfg


VARIABLE_DATOS_REALES = "RAD_DEMO_IA_DATOS_REALES"


def ia_real(cfg: Config | None = None, *, casos_externos: bool = False) -> bool:
    """Con un proveedor configurado. Con casos externos exige además el permiso de enviarlos."""
    cfg = cfg or _cargar()
    if casos_externos and os.environ.get(VARIABLE_DATOS_REALES, "").strip().lower() != "si":
        return False
    return cfg.ia_configurada


def aviso_ia(cfg: Config, *, casos_externos: bool) -> str | None:
    """Con correos reales, la IA de prueba no analiza: hay que decirlo. La causa va al registro."""
    if not casos_externos or ia_real(cfg, casos_externos=True):
        return None
    falta = f"falta {VARIABLE_DATOS_REALES}=si" if cfg.ia_configurada else "falta elegir el proveedor en RAD_PROVEEDOR_IA"
    log.warning("IA apagada con correos reales: %s", falta)
    return "IA apagada: los resultados son de prueba."


VARIABLE_FUENTE = "RAD_DEMO_FUENTE"


def ruta_fuente() -> Path | None:
    """Archivo de la fuente institucional local indicado en `RAD_DEMO_FUENTE`."""
    valor = os.environ.get(VARIABLE_FUENTE, "").strip()
    ruta = Path(valor).expanduser() if valor else None
    return ruta if ruta is not None and ruta.is_file() else None


FUENTES_SIMULADAS = ("simulado",)
FUENTES_REALES_PERSONAS = ("adres", "registraduria")
FUENTES_REALES_EMPRESAS = ("datos_abiertos",)


def fuentes_verificacion(*, casos_externos: bool) -> dict[str, tuple[str, ...]] | None:
    """Fuentes de los registros públicos por clase (`persona`, `empresa`); None si la verificación está apagada."""
    cambios = cambios_verificacion(_cargar(), casos_externos=casos_externos)
    if not cambios:
        return None
    return {"persona": tuple(cambios["verificacion_fuentes_personas"]),
            "empresa": tuple(cambios["verificacion_fuentes_empresas"])}


def cambios_verificacion(cfg: Config, *, casos_externos: bool) -> dict:
    """Fuentes de los registros públicos: las simuladas con los casos ficticios."""
    if not cfg.verificacion_externa:
        return {}
    if not casos_externos:
        return {"verificacion_fuentes_personas": FUENTES_SIMULADAS, "verificacion_fuentes_empresas": FUENTES_SIMULADAS}
    return {"verificacion_fuentes_personas": cfg.verificacion_fuentes_personas or FUENTES_REALES_PERSONAS,
            "verificacion_fuentes_empresas": cfg.verificacion_fuentes_empresas or FUENTES_REALES_EMPRESAS}


def dir_trabajo() -> Path:
    return Path(os.environ.get("RAD_DEMO_DIR") or DIR_TRABAJO_DEFECTO)


def lectura_completa(base: Config, de_fondo: bool = False) -> dict:
    os.environ.setdefault("OMP_THREAD_LIMIT", "1")
    hilos = max(2, (os.cpu_count() or 4) - 2)
    propios = {"hilos_ocr": hilos, "procesos_lectura": hilos + 1, "tiempo_maximo_documento_s": 3600.0,
               "tiempo_maximo_solicitud_s": 3600.0,
               "lectura_de_fondo": de_fondo}
    return {k: v for k, v in propios.items() if k not in base.model_fields_set}


def configuracion(dir_corrida: Path, raiz_firma: Path | None, *, casos_externos: bool = False,
                  de_fondo: bool = False) -> Config:
    """Configuración de una corrida: datos y entrada propios."""
    base = exigir_local()
    cambios = {
        "dir_datos": dir_corrida / "datos",
        "dir_entrada": dir_corrida / "entrada",
        "proveedor_ocr": "tesseract",
        "proveedor_ia": base.proveedor_ia if ia_real(base, casos_externos=casos_externos) else "simulado",
        "vision_regiones": False,
        "firma_raices": (raiz_firma,) if raiz_firma else (),
        "firma_revocacion": "desactivada",
        **lectura_completa(base, de_fondo),
        **cambios_verificacion(base, casos_externos=casos_externos),
    }
    return base.model_copy(update=cambios)
