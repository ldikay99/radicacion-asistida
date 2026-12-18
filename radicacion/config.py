"""Configuración por ambiente. Los secretos nunca van aquí: se leen de variables de entorno / Secret Manager."""
from __future__ import annotations

from importlib.util import find_spec
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from radicacion.dominio.modelos import FORMATO_REFERENCIA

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


PROVEEDORES_IA = ("simulado", "gemini", "vertex", "openai", "anthropic")
VERIFICAR_CUANDO = ("no_encontrada", "no_identificada", "fuente_no_disponible", "tipo_inferido")


class Config(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="RAD_", env_file=".env", extra="ignore")

    @property
    def clave_gemini(self) -> str | None:
        return self.gemini_api_key.get_secret_value().strip() or None if self.gemini_api_key else None

    @property
    def clave_openai(self) -> str | None:
        return self.openai_api_key.get_secret_value().strip() or None if self.openai_api_key else None

    @property
    def clave_anthropic(self) -> str | None:
        return self.anthropic_api_key.get_secret_value().strip() or None if self.anthropic_api_key else None

    @property
    def genai_configurado(self) -> bool:
        """Hay clave de la API de Gemini o proyecto de GCP (visión y vectores)."""
        return bool(self.clave_gemini or self.proyecto_gcp)

    @property
    def cadena_ia(self) -> tuple[str, ...]:
        """Los proveedores de `RAD_PROVEEDOR_IA`, en el orden en que se intentan."""
        return tuple(self.proveedor_ia.split(","))

    @property
    def ia_configurada(self) -> bool:
        """La IA es real y cada proveedor de la cadena tiene su credencial."""
        return self.cadena_ia != ("simulado",) and not self.credenciales_ia_faltantes

    @property
    def credenciales_ia_faltantes(self) -> list[str]:
        exigidas = {"gemini": (self.genai_configurado, "GEMINI_API_KEY o RAD_PROYECTO_GCP"),
                    "vertex": (self.proyecto_gcp, "RAD_PROYECTO_GCP"),
                    "openai": (self.clave_openai, "OPENAI_API_KEY"),
                    "anthropic": (self.clave_anthropic, "ANTHROPIC_API_KEY")}
        return [f"RAD_PROVEEDOR_IA={nombre} exige {exigidas[nombre][1]}" for nombre in self.cadena_ia
                if nombre in exigidas and not exigidas[nombre][0]]

    def exigir_ia(self) -> None:
        bibliotecas = {"gemini": ("google.genai", "gcp"), "vertex": ("google.genai", "gcp"), "openai": ("openai", "ia"),
                       "anthropic": ("anthropic", "ia")}
        faltan = self.credenciales_ia_faltantes + [
            f'RAD_PROVEEDOR_IA={nombre} exige instalar el extra {bibliotecas[nombre][1]}: pip install -e ".[{bibliotecas[nombre][1]}]"'
            for nombre in self.cadena_ia if nombre in bibliotecas and not _instalada(bibliotecas[nombre][0])]
        if faltan:
            raise ValueError("; ".join(faltan))

    ambiente: str = "local"

    tamano_maximo_anexo_mb: int = 200
    tamano_maximo_total_mb: int = 1024
    max_anexos: int = 200
    max_profundidad_zip: int = 5
    max_paginas_pdf: int = 3000
    max_inspecciones_anexo: int = 100
    tipos_permitidos: tuple[str, ...] = (
        "application/pdf", "image/png", "image/jpeg", "image/tiff",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "application/vnd.ms-word.document.macroEnabled.12", "application/vnd.ms-excel.sheet.macroEnabled.12",
        "application/vnd.ms-powerpoint.presentation.macroEnabled.12",
        "application/vnd.ms-excel.sheet.binary.macroEnabled.12",
        "application/msword", "application/vnd.ms-excel", "application/vnd.ms-powerpoint",
        "application/vnd.oasis.opendocument.text", "application/vnd.oasis.opendocument.spreadsheet",
        "application/vnd.oasis.opendocument.presentation", "application/rtf", "text/html", "image/svg+xml",
        "application/x-iwork",
        "text/plain", "message/rfc822", "application/zip", "application/x-7z-compressed", "application/vnd.rar",
        "application/x-tar", "application/gzip", "application/x-bzip2", "application/x-xz",
        "image/gif", "image/bmp", "image/webp", "image/heic", "image/avif", "image/jp2", "image/vnd.adobe.photoshop",
        "application/pkcs7-mime", "application/vnd.ms-outlook", "application/x-office-cifrado",
    )
    dominios_url_permitidos: tuple[str, ...] = ("positiva.gov.co", "sealmail.juntanacional.co")

    paginas_prioritarias: int = 2
    max_caracteres_fragmento: int = 1200
    max_profundidad_contenedores: int = 5
    ppp_ocr: int = 300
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
    firma_timeout_revocacion_s: float = 10.0
    firma_tiempo_maximo_s: float = 60.0
    firma_antiguedad_maxima_ocsp_s: float = 3600.0

    proveedor_ocr: str = "tesseract"
    ruta_tesseract: str | None = None
    idioma_tesseract: str = "spa"
    timeout_ocr_s: float = 40.0
    max_reintentos_ocr: int = 2
    presupuesto_ocr_pagina_s: float = 90.0
    releer_campos_ocr: bool = True
    documentai_procesador: str | None = None
    documentai_region: str = "us"
    documentai_version: str = "pretrained-ocr-v2.1-2024-08-07"
    vision_regiones: bool = False
    max_regiones_vision: int = 50
    max_imagenes_vision_solicitud: int = 500
    max_claves_candidatas: int = 300

    proveedor_ia: str = "simulado"
    modelo_ia: str = "gemini-2.5-flash"
    proyecto_gcp: str | None = None
    region_gcp: str = "us-east1"
    gemini_api_key: SecretStr | None = Field(default=None, validation_alias=AliasChoices("RAD_GEMINI_API_KEY", "GEMINI_API_KEY"))
    openai_api_key: SecretStr | None = Field(default=None, validation_alias=AliasChoices("RAD_OPENAI_API_KEY", "OPENAI_API_KEY"))
    modelo_openai: str = "gpt-6.1-terra"
    anthropic_api_key: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("RAD_ANTHROPIC_API_KEY", "ANTHROPIC_API_KEY"))
    modelo_anthropic: str = "claude-opus-5-5"
    timeout_ia_s: float = 30.0
    timeout_ia_respaldo_s: float = 180.0
    intentos_ia: int = 4
    votos_ia: int = 1
    votos_ia_desempate: int = 0
    ejemplos_clasificacion: bool = False
    ejemplos_clasificacion_k: int = 5
    ruta_ejemplos: Path | None = None
    replica_sgdea_proyecto: str | None = None
    replica_sgdea_dataset: str = "bronce_gcpprolinktic"

    fallas_para_abrir_circuito: int = 5
    segundos_reapertura_circuito: float = 60.0

    lote_recepcion: int = 20
    lote_relectura: int = 20
    graph_tenant_id: str | None = None
    graph_client_id: str | None = None
    graph_client_secret: str | None = None
    buzon: str | None = None
    carpeta_entrada: str = "inbox"
    carpeta_procesadas: str | None = None
    correo_prefijo_categorias: str = "RAD"
    correo_nombres_categorias: dict[str, str] = {}
    campos_volatiles_formulario: list[str] = list(CAMPOS_VOLATILES_FORMULARIO)
    correo_max_reclamos: int = 5
    correo_max_reintentos: int = 12
    correo_reclamo_vence_s: float = 1800.0
    correo_ventana_dias: int = 0
    timeout_corrida_s: float = 3600.0
    margen_corrida_s: float = 180.0
    presupuesto_solicitud_s: float = 600.0
    concurrencia_recepcion: int = 1
    candado_corrida_s: float = 1200.0

    lote_analisis: int = 50
    lote_pendientes: int = 100
    lote_conciliacion: int = 100
    presupuesto_caso_s: float = 180.0
    reclamo_caso_s: float = 900.0
    formato_referencia: str = FORMATO_REFERENCIA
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
    verificacion_tipos_alternativos: tuple[str, ...] = ("CC", "TI", "CE", "PT", "PE", "PA")
    verificacion_concurrencia: int = 4
    verificacion_timeout_s: float = 15.0
    verificacion_vigencia_dias: int = 30
    captcha_variable_clave: str = "TWOCAPTCHA_API_KEY"
    captcha_espera_maxima_s: float = 50.0
    verificacion_ip_salida: str | None = None
    datos_abiertos_variable_token: str = "DATOS_GOV_CO_APP_TOKEN"

    bucket_documentos: str | None = None
    dataset_bigquery: str | None = None
    llave_auditoria: str | None = None
    llave_seudonimo: str | None = None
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

    servicio_claves: dict[str, str] = {}
    servicio_destinos: dict[str, str] = {}
    servicio_llave_firma: SecretStr | None = None
    servicio_registro: Literal["sqlite", "firestore"] = "sqlite"
    servicio_base_firestore: str = "(default)"
    servicio_bucket: str | None = None
    servicio_trabajos_a_la_vez: int = Field(default=3, ge=1, le=32)
    servicio_retencion_dias: int = Field(default=7, ge=1)

    dir_datos: Path = RAIZ / ".datos"
    dir_entrada: Path = RAIZ / "muestras"
    dir_catalogos: Path = RAIZ / "radicacion" / "reglas" / "catalogos"

    @field_validator("formato_referencia")
    @classmethod
    def _formato_referencia(cls, valor: str) -> str:
        prueba = valor.replace("{solicitud_id}", "")
        if "{solicitud_id}" not in valor or "{" in prueba or "}" in prueba or len(prueba.strip()) < 3:
            raise ValueError("formato_referencia debe contener {solicitud_id} y un texto fijo")
        return valor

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
    def _proveedores_conocidos(cls, valor: str) -> str:
        nombres = list(dict.fromkeys(n.strip().casefold() for n in valor.split(",") if n.strip()))
        ajenos = [n for n in nombres if n not in PROVEEDORES_IA]
        if ajenos or not nombres:
            raise ValueError(f"RAD_PROVEEDOR_IA={valor!r} no es válido: use uno o varios de {', '.join(PROVEEDORES_IA)}")
        if "simulado" in nombres and len(nombres) > 1:
            raise ValueError("RAD_PROVEEDOR_IA: simulado no se combina con otros proveedores")
        return ",".join(nombres)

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


def cargar() -> Config:
    return Config()
