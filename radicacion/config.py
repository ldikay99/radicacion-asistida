"""Configuración por ambiente. Los secretos nunca van aquí: se leen de variables de entorno / Secret Manager."""
from __future__ import annotations

import os
import re
from collections.abc import Mapping
from importlib.util import find_spec
from pathlib import Path
from typing import Literal

import yaml
from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from radicacion.dominio.modelos import Canal, TipoGestion

RAIZ = Path(__file__).resolve().parent.parent
MIN_PRESUPUESTO_OCR_PAGINA_S = 10.0


CAMPOS_VOLATILES_FORMULARIO = (
    "id_envio", "id_formulario_envio", "numero_envio", "fecha_envio", "hora_envio", "fecha_hora_envio",
    "marca_tiempo", "timestamp", "enviado_en", "token", "csrf", "csrf_token", "nonce",
    "captcha", "recaptcha", "g_recaptcha_response",
)




def _instalada(modulo: str) -> bool:
    try:
        return find_spec(modulo) is not None
    except ModuleNotFoundError:
        return False


PREFIJO = "RAD_"
VARIABLES_FUERA_DE_CONFIG = frozenset({"RAD_JOB", "RAD_FUENTES_BANCO"})
# Ya no se leen; si siguen en el ambiente, el servicio arranca igual.
VARIABLES_RETIRADAS = frozenset({"RAD_SERVICIO_CLAVES", "RAD_SERVICIO_PERMISOS", "RAD_SERVICIO_PERSONAS"})
AMBIENTES = ("local", "dev", "uat", "prd")
IA_SIMULADA = "simulado"
IA_VERTEX = "gemini"
# `vertex` es el nombre anterior del mismo proveedor: Gemini en Vertex AI.
PROVEEDORES_IA = (IA_SIMULADA, IA_VERTEX, "vertex")
VERIFICAR_CUANDO = ("no_encontrada", "no_identificada", "fuente_no_disponible", "tipo_inferido")
FLUJOS_POR_DEFECTO = TipoGestion.MEDICINA_LABORAL.value
# Canales que traen otro flujo: entran solo con ese flujo activo. El correo del buzón siempre entra.
FLUJO_DEL_CANAL = {Canal.RECLASIFICACION_PQRD: TipoGestion.PQRD}


class Config(BaseSettings):
    model_config = SettingsConfigDict(env_prefix=PREFIJO, env_file=".env", extra="ignore")

    @property
    def ubicacion_de_ia(self) -> str:
        return self.ubicacion_ia or self.region_gcp

    @property
    def ia_configurada(self) -> bool:
        return self.proveedor_ia != IA_SIMULADA and not self.credenciales_ia_faltantes

    @property
    def credenciales_ia_faltantes(self) -> list[str]:
        if self.proveedor_ia != IA_SIMULADA and not self.proyecto_gcp:
            return [f"RAD_PROVEEDOR_IA={self.proveedor_ia} exige RAD_PROYECTO_GCP"]
        return []

    def exigir_ia(self) -> None:
        faltan = list(self.credenciales_ia_faltantes)
        if self.proveedor_ia != IA_SIMULADA and not _instalada("google.genai"):
            faltan.append(f'RAD_PROVEEDOR_IA={self.proveedor_ia} exige instalar el extra gcp: pip install -e ".[gcp]"')
        if faltan:
            raise ValueError("; ".join(faltan))

    @property
    def tipos_activos(self) -> frozenset[TipoGestion]:
        return frozenset(TipoGestion(t) for t in self.flujos_activos.split(","))

    def canal_activo(self, canal: Canal | str) -> bool:
        canal = Canal(canal)
        if canal in (Canal.CORREO, Canal.HILO_CERRADO_SIN_RADICAR):
            return True
        if canal in FLUJO_DEL_CANAL:
            return FLUJO_DEL_CANAL[canal] in self.tipos_activos
        # Formulario, ventanilla u otro sistema no son de un solo flujo: entran cuando no queda ninguno apagado.
        return self.tipos_activos >= tipos_del_catalogo(self.dir_catalogos)

    def revision_activa(self, consulta: str) -> bool:
        # La revisión del formulario web lee radicados de Medicina Laboral que ya creó la web: no recibe solicitudes.
        if consulta == "formulario_web":
            return TipoGestion.MEDICINA_LABORAL in self.tipos_activos
        return self.canal_activo(Canal.RECLASIFICACION_PQRD)

    ambiente: str = "local"
    flujos_activos: str = FLUJOS_POR_DEFECTO

    tamano_maximo_anexo_mb: int = 200
    tamano_maximo_total_mb: int = 1024
    max_anexos: int = 200
    max_profundidad_zip: int = 5
    max_paginas_pdf: int = 3000
    max_inspecciones_anexo: int = 100

    paginas_prioritarias: int = 2
    max_caracteres_fragmento: int = 1200
    max_profundidad_contenedores: int = 5
    paginas_por_bloque: int = 15
    aislar_lectura: bool = True
    procesos_lectura: int = 3
    tiempo_maximo_documento_s: float = 240.0
    tiempo_maximo_solicitud_s: float = 420.0
    max_paginas_ocr_anexo: int = 3000
    memoria_maxima_lectura_mb: int = 1536
    hilos_ocr: int = 2
    lectura_de_fondo: bool = False
    max_intentos_lectura: int = 3

    firma_raices: tuple[Path, ...] = ()
    firma_revocacion: str = "desactivada"
    firma_crls: tuple[Path, ...] = ()
    firma_tiempo_maximo_s: float = 60.0

    proveedor_ocr: str = "tesseract"
    ruta_tesseract: str | None = None
    idioma_tesseract: str = "spa"
    timeout_ocr_s: float = 40.0
    presupuesto_ocr_pagina_s: float = 90.0
    documentai_procesador: str | None = None
    documentai_region: str = "us"
    vision_regiones: bool = False

    proveedor_ia: str = "simulado"
    modelo_ia: str = "gemini-2.5-flash"
    proyecto_gcp: str | None = None
    region_gcp: str = "us-east1"
    ubicacion_ia: str | None = None         # sin valor: la de region_gcp
    timeout_ia_s: float = 30.0
    ejemplos_clasificacion: bool = False
    ejemplos_clasificacion_k: int = 5
    ruta_ejemplos: Path | None = None
    ruta_ejemplos_reclasificacion: Path | None = None
    replica_sgdea_proyecto: str | None = None
    replica_sgdea_dataset: str = "bronce_gcpprolinktic"
    formulario_web_dias: int = 3
    formulario_web_usuario: int | None = None

    fallas_para_abrir_circuito: int = 5
    segundos_reapertura_circuito: float = 60.0

    lote_recepcion: int = 20
    lote_relectura: int = 20
    graph_tenant_id: str | None = None
    graph_client_id: str | None = None
    graph_client_secret: SecretStr | None = None
    buzon: str | None = None
    carpeta_entrada: str = "inbox"
    carpeta_procesadas: str | None = None
    correo_prefijo_categorias: str = "RAD"
    correo_max_reintentos: int = 12
    correo_ventana_dias: int = 0
    traslado_ventana_horas: float = 168.0
    traslado_tolerancia_min: float = 10.0
    timeout_corrida_s: float = 3600.0
    margen_corrida_s: float = 180.0
    presupuesto_solicitud_s: float = 600.0
    casos_a_la_vez: int = Field(default=5, ge=1, le=32)
    candado_corrida_s: float = 1200.0

    lote_analisis: int = 50
    lote_pendientes: int = 100
    lote_conciliacion: int = 100
    presupuesto_caso_s: float = 180.0
    conciliar_automaticas: bool = False
    conciliacion_espera_inicial_s: float = 3600.0
    conciliacion_espera_maxima_s: float = 86400.0
    conciliacion_ventana_dias: int = 3
    formulario_max_intentos: int = 10
    formulario_espera_inicial_s: float = 120.0
    formulario_espera_maxima_s: float = 21600.0

    verificacion_externa: bool = False
    verificacion_cuando: tuple[str, ...] = VERIFICAR_CUANDO
    verificacion_fuentes_personas: tuple[str, ...] = ()
    verificacion_fuentes_empresas: tuple[str, ...] = ()
    verificacion_concurrencia: int = 4
    verificacion_timeout_s: float = 15.0
    verificacion_vigencia_dias: int = 30
    verificacion_ip_salida: str | None = None
    token_datos_abiertos: SecretStr | None = Field(default=None, validation_alias="DATOS_GOV_CO_APP_TOKEN")

    dataset_bigquery: str | None = None
    llave_auditoria: SecretStr | None = None
    llaves_auditoria_anteriores: tuple[SecretStr, ...] = ()
    llave_seudonimo: SecretStr | None = None
    bigquery_max_bytes: int = 1024**3

    sgdea_url: str | None = None
    sgdea_url_personas: str | None = None
    sgdea_url_empresas: str | None = None
    sgdea_token_url: str | None = None
    sgdea_client_id: str | None = None
    sgdea_client_secret: SecretStr | None = None
    sgdea_grant: str = "client_credentials"
    sgdea_usuario: str | None = None
    sgdea_contrasena: SecretStr | None = None
    sgdea_scope: str | None = None
    sgdea_usuario_creador: int | None = None
    sgdea_timeout_s: float = 15.0
    sgdea_timeout_radicacion_s: float = 60.0
    sgdea_max_verificaciones: int = 3
    sgdea_max_intentos_adjuntos: int = 3

    ms_auth_url: str | None = Field(default=None, pattern=r"^https?://[A-Za-z0-9.-]+(:\d{1,5})?$")
    servicio_destinos: dict[str, str] = {}
    servicio_llave_firma: SecretStr | None = None
    servicio_registro: Literal["sqlite", "firestore"] = "sqlite"
    servicio_base_firestore: str = "(default)"
    servicio_bucket: str | None = None
    servicio_retencion_dias: int = Field(default=7, ge=1)
    servicio_saltos_proxy: int = Field(default=1, ge=0, le=5)
    servicio_atasco_s: float = Field(default=1800.0, ge=60.0, le=86400.0)
    servicio_aperturas_por_minuto: int = Field(default=120, ge=1, le=600)
    servicio_aperturas_en_total: int = Field(default=300, ge=1, le=600)
    originales_memoria_mb: int = Field(default=512, ge=16, le=4096)
    originales_memoria_s: float = Field(default=300.0, ge=10.0, le=3600.0)
    flujo: bool = False
    recepcion_intervalo_s: float = Field(default=15.0, ge=1.0, le=3600.0)
    pendientes_intervalo_s: float = Field(default=300.0, ge=10.0, le=86400.0)

    dir_datos: Path = RAIZ / ".datos"
    dir_entrada: Path = RAIZ / "muestras"
    dir_catalogos: Path = RAIZ / "radicacion" / "reglas" / "catalogos"

    @field_validator("ambiente")
    @classmethod
    def _ambiente(cls, valor: str) -> str:
        if valor not in AMBIENTES:
            raise ValueError(f"RAD_AMBIENTE debe ser {', '.join(AMBIENTES)} (recibido: {valor!r})")
        return valor

    @model_validator(mode="after")
    def _flujos(self) -> "Config":
        pedidos = [t.strip().casefold() for t in self.flujos_activos.split(",") if t.strip()]
        catalogo = {t.value for t in tipos_del_catalogo(self.dir_catalogos)}
        desconocidos = [t for t in pedidos if t not in catalogo]
        if not pedidos or desconocidos:
            raise ValueError(f"RAD_FLUJOS_ACTIVOS admite tipos de gestión del catálogo ({', '.join(sorted(catalogo))}) "
                             f"separados por coma; no {desconocidos or self.flujos_activos!r}")
        self.flujos_activos = ",".join(dict.fromkeys(pedidos))
        return self

    @field_validator("presupuesto_ocr_pagina_s")
    @classmethod
    def _presupuesto_ocr(cls, valor: float) -> float:
        if valor < MIN_PRESUPUESTO_OCR_PAGINA_S:
            raise ValueError(f"presupuesto_ocr_pagina_s debe ser al menos {MIN_PRESUPUESTO_OCR_PAGINA_S:g} s")
        return valor

    @field_validator("max_intentos_lectura")
    @classmethod
    def _intentos_lectura(cls, valor: int) -> int:
        if valor < 1:
            raise ValueError("max_intentos_lectura debe ser al menos 1 (la primera lectura)")
        return valor

    @field_validator("region_gcp", "ubicacion_ia", "documentai_region", "graph_tenant_id")
    @classmethod
    def _parte_de_direccion(cls, valor: str | None) -> str | None:
        # Estos valores forman el host o la ruta de una llamada saliente.
        if valor is not None and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}", valor):
            raise ValueError("solo admite letras, dígitos, puntos y guiones")
        return valor

    @field_validator("firma_revocacion")
    @classmethod
    def _firma_revocacion(cls, valor: str) -> str:
        if valor not in ("desactivada", "local", "en_linea"):
            raise ValueError("firma_revocacion debe ser desactivada, local o en_linea")
        return valor

    @field_validator("verificacion_cuando")
    @classmethod
    def _verificacion_cuando(cls, valor: tuple[str, ...]) -> tuple[str, ...]:
        desconocidas = [v for v in valor if v not in VERIFICAR_CUANDO]
        if desconocidas:
            raise ValueError(f"verificacion_cuando admite {', '.join(VERIFICAR_CUANDO)}; no {desconocidas}")
        return valor

    @field_validator("proveedor_ia")
    @classmethod
    def _proveedor_conocido(cls, valor: str) -> str:
        nombre = valor.strip().casefold()
        if nombre not in PROVEEDORES_IA:
            raise ValueError(f"RAD_PROVEEDOR_IA={valor!r} no es válido: use {IA_VERTEX} (Vertex AI) o {IA_SIMULADA}")
        return IA_SIMULADA if nombre == IA_SIMULADA else IA_VERTEX

    @field_validator("verificacion_concurrencia", "verificacion_vigencia_dias")
    @classmethod
    def _positivo(cls, valor: int) -> int:
        if valor < 1:
            raise ValueError("debe ser al menos 1")
        return valor

    @field_validator("firma_raices", "firma_crls")
    @classmethod
    def _archivos_de_firma(cls, rutas: tuple[Path, ...]) -> tuple[Path, ...]:
        faltantes = [str(r) for r in rutas if not r.is_file()]
        if faltantes:
            raise ValueError(f"archivos de firma inexistentes: {faltantes}")
        return rutas


def tipos_del_catalogo(dir_catalogos: Path) -> frozenset[TipoGestion]:
    with open(Path(dir_catalogos) / "tipos_gestion.yaml", encoding="utf-8") as f:
        return frozenset(TipoGestion(t) for t in yaml.safe_load(f)["tipos"])


def variables_desconocidas(entorno: Mapping[str, str]) -> list[str]:
    return sorted(n for n in entorno if n.upper().startswith(PREFIJO) and n.upper() not in
                  VARIABLES_FUERA_DE_CONFIG | VARIABLES_RETIRADAS and n[len(PREFIJO):].lower() not in _CAMPOS_POR_PREFIJO)


# Un campo con alias propio (DATOS_GOV_CO_APP_TOKEN) no se lee como RAD_<campo>.
_CAMPOS_POR_PREFIJO = frozenset(n for n, f in Config.model_fields.items() if f.validation_alias is None)


def cargar() -> Config:
    cfg = Config()
    # Fuera de local, una variable RAD_* mal escrita o retirada no se ignora en silencio.
    if cfg.ambiente != "local" and (desconocidas := variables_desconocidas(os.environ)):
        raise ValueError(f"variables de entorno desconocidas: {', '.join(desconocidas)} (ver docs/configuracion.md)")
    return cfg
