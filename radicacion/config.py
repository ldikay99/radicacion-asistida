"""Configuración por ambiente. Los secretos nunca van aquí: se leen de variables de entorno / Secret Manager."""
from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from radicacion.dominio.modelos import FORMATO_REFERENCIA

RAIZ = Path(__file__).resolve().parent.parent
MIN_PRESUPUESTO_OCR_PAGINA_S = 10.0               # menos no alcanza para una lectura y su orientación


CAMPOS_VOLATILES_FORMULARIO = (
    "id_envio", "id_formulario_envio", "numero_envio", "fecha_envio", "hora_envio", "fecha_hora_envio",
    "marca_tiempo", "timestamp", "enviado_en", "token", "csrf", "csrf_token", "nonce",
    "captcha", "recaptcha", "g_recaptcha_response",
)


VERIFICAR_CUANDO = ("no_encontrada", "no_identificada", "fuente_no_disponible", "tipo_inferido")


class Config(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="RAD_", env_file=".env", extra="ignore")

    @property
    def clave_gemini(self) -> str | None:
        return self.gemini_api_key.get_secret_value().strip() or None if self.gemini_api_key else None

    @property
    def ia_configurada(self) -> bool:
        """Hay cómo llamar a la IA real: clave de la API de Gemini o proyecto de GCP (Vertex AI)."""
        return bool(self.clave_gemini or self.proyecto_gcp)

    ambiente: str = "local"                          # local | dev | uat | prd

    tamano_maximo_anexo_mb: int = 200                # protección de memoria por anexo (y por entrada de un comprimido)
    tamano_maximo_total_mb: int = 1024               # protección de memoria por solicitud
    max_anexos: int = 200                            # límite de seguridad muy amplio: lo gobiernan el tamaño y el tiempo
    max_profundidad_zip: int = 5                     # comprimidos dentro de comprimidos
    max_paginas_pdf: int = 3000                      # contra bombas de páginas; el tiempo de lectura es el límite real
    max_inspecciones_anexo: int = 100                # inspecciones aisladas (PDF, 7z, imágenes) por anexo raíz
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

    paginas_prioritarias: int = 2                    # "decisión de lectura": primero lo que define el caso
    max_caracteres_fragmento: int = 1200
    max_profundidad_contenedores: int = 5            # EML, MSG y ZIP dentro de otros contenedores
    ppp_ocr: int = 300
    paginas_por_bloque: int = 15                     # páginas extraídas por tarea aislada
    aislar_lectura: bool = True                      # cada documento se analiza en un proceso aparte
    procesos_lectura: int = 3                      # hilos_ocr + 1: la extracción no espera a las páginas
    tiempo_maximo_documento_s: float = 240.0
    tiempo_maximo_solicitud_s: float = 420.0
    max_paginas_ocr_anexo: int = 3000              # páginas (y regiones) a OCR por anexo; lo gobierna el tiempo
    memoria_maxima_lectura_mb: int = 1536            # solo POSIX (RLIMIT_AS)
    hilos_ocr: int = 2                               # páginas a la vez en todo el equipo; igual a los vCPU
    lectura_de_fondo: bool = False                   # cede el turno a lo que una persona está esperando
    max_intentos_lectura: int = 3                    # lecturas de una parte que no se leyó por tiempo (OCR de la

    firma_raices: tuple[Path, ...] = ()              # certificados raíz de confianza (PEM o DER); vacío: sin confianza
    firma_revocacion: str = "desactivada"            # desactivada | local | en_linea
    firma_crls: tuple[Path, ...] = ()                # listas de revocación locales (PEM o DER)
    firma_timeout_revocacion_s: float = 10.0         # por consulta OCSP o descarga de CRL (en_linea)
    firma_tiempo_maximo_s: float = 60.0              # verificación de firmas por solicitud (y por contenedor)
    firma_antiguedad_maxima_ocsp_s: float = 3600.0   # respuesta OCSP sin nextUpdate: antigüedad máxima

    proveedor_ocr: str = "tesseract"                 # tesseract | documentai | simulado
    ruta_tesseract: str | None = None
    idioma_tesseract: str = "spa"
    timeout_ocr_s: float = 40.0                      # por llamada al OCR o tarea de preparación de la imagen
    max_reintentos_ocr: int = 2                      # por página, dirigidos por el diagnóstico
    presupuesto_ocr_pagina_s: float = 90.0           # lectura completa de una página (reintentos y campos)
    releer_campos_ocr: bool = True                   # segunda lectura de cédula, NIT, siniestro, radicado y fechas
    documentai_procesador: str | None = None         # id del procesador Enterprise Document OCR
    documentai_region: str = "us"                    # us | eu
    documentai_version: str = "pretrained-ocr-v2.1-2024-08-07"
    vision_regiones: bool = False                    # Gemini sobre recortes de baja confianza
    max_regiones_vision: int = 50                    # por página: solo regiones dudosas, el costo lo da la relevancia
    max_imagenes_vision_solicitud: int = 500         # tope de seguridad del gasto, no de cobertura
    max_claves_candidatas: int = 300                 # PDF con clave: documentos y NIT que se prueban

    proveedor_ia: str = "simulado"                   # simulado | gemini
    modelo_ia: str = "gemini-2.5-flash"
    proyecto_gcp: str | None = None
    region_gcp: str = "us-east1"
    gemini_api_key: SecretStr | None = Field(default=None, validation_alias=AliasChoices("RAD_GEMINI_API_KEY", "GEMINI_API_KEY"))
    timeout_ia_s: float = 30.0
    intentos_ia: int = 4                             # por llamada, ante fallas pasajeras
    votos_ia: int = 3                                # respuestas independientes (semillas distintas), en paralelo:
    votos_ia_desempate: int = 2                      # votos más si no son unánimes en clasificación o identidad
    ejemplos_clasificacion: bool = False
    ejemplos_clasificacion_k: int = 5
    ruta_ejemplos: Path | None = None
    replica_sgdea_proyecto: str | None = None        # réplica de SGDEA en BigQuery (solo lectura): fuente de la carga
    replica_sgdea_dataset: str = "bronce_gcpprolinktic"

    fallas_para_abrir_circuito: int = 5
    segundos_reapertura_circuito: float = 60.0

    lote_recepcion: int = 20
    lote_relectura: int = 20                             # solicitudes con partes sin leer por tiempo, por corrida
    graph_tenant_id: str | None = None
    graph_client_id: str | None = None
    graph_client_secret: str | None = None              # desde Secret Manager
    buzon: str | None = None
    carpeta_entrada: str = "inbox"
    carpeta_procesadas: str | None = None
    correo_prefijo_categorias: str = "RAD"
    correo_nombres_categorias: dict[str, str] = {}      # reemplaza etiquetas: {"revision": "REVISION-MANUAL"}
    campos_volatiles_formulario: list[str] = list(CAMPOS_VOLATILES_FORMULARIO)
    correo_max_reclamos: int = 5                         # reclamos vencidos antes de pasar a revisión
    correo_max_reintentos: int = 12                      # aplazamientos por fallas transitorias
    correo_reclamo_vence_s: float = 1800.0               # un reclamo sin cierre se puede retomar pasado este tiempo
    correo_ventana_dias: int = 0                         # solo mensajes recibidos en los últimos N días (0 = todos)
    timeout_corrida_s: float = 3600.0                    # igual al timeout de la tarea del Cloud Run Job
    margen_corrida_s: float = 180.0
    presupuesto_solicitud_s: float = 600.0               # tiempo reservado por mensaje antes de reclamarlo
    concurrencia_recepcion: int = 1
    candado_corrida_s: float = 1200.0                    # vigencia del candado de exclusión de cada job

    lote_analisis: int = 50                              # solicitudes como máximo por corrida
    lote_pendientes: int = 100                           # casos como máximo por grupo de pendientes
    lote_conciliacion: int = 100
    presupuesto_caso_s: float = 180.0                    # tiempo reservado por caso antes de reclamarlo
    reclamo_caso_s: float = 900.0                        # un caso reclamado se puede retomar pasado este tiempo
    formato_referencia: str = FORMATO_REFERENCIA         # marca de la solicitud en los textos del radicado
    conciliar_automaticas: bool = False                  # leer el radicado final también de las radicaciones por API
    conciliacion_espera_inicial_s: float = 3600.0
    conciliacion_espera_maxima_s: float = 86400.0
    conciliacion_ventana_dias: int = 3                   # fecha del radicado frente a la de recepción (claves naturales)
    formulario_max_intentos: int = 10                    # envíos fallidos al formulario antes de dejar de reintentar
    formulario_espera_inicial_s: float = 120.0           # espera tras el primer envío fallido; se duplica
    formulario_espera_maxima_s: float = 21600.0

    verificacion_externa: bool = False
    verificacion_cuando: tuple[str, ...] = VERIFICAR_CUANDO      # situaciones en que se consulta
    verificacion_fuentes_personas: tuple[str, ...] = ()          # orden de la cadena; en local, vacío es `simulado`
    verificacion_fuentes_empresas: tuple[str, ...] = ()
    verificacion_tipos_alternativos: tuple[str, ...] = ("CC", "TI", "CE", "PT", "PE", "PA")
    verificacion_concurrencia: int = 4                           # consultas a la vez (ritmo, no tope)
    verificacion_timeout_s: float = 15.0                         # por solicitud HTTP a un registro
    verificacion_vigencia_dias: int = 30                         # caché por huella del tipo y el número
    captcha_variable_clave: str = "TWOCAPTCHA_API_KEY"           # nombre de la variable con la clave, nunca el valor
    captcha_espera_maxima_s: float = 50.0                        # resolución de un reto
    verificacion_ip_salida: str | None = None                    # IP pública fija de salida; vacía: se consulta
    datos_abiertos_variable_token: str = "DATOS_GOV_CO_APP_TOKEN"  # nombre de la variable del token, nunca el valor

    bucket_documentos: str | None = None
    dataset_bigquery: str | None = None
    llave_auditoria: str | None = None                  # desde Secret Manager, mínimo 32 bytes
    llave_seudonimo: str | None = None                  # desde Secret Manager, mínimo 32 bytes; huella del documento (P2)
    bigquery_max_bytes: int = 1024**3                   # tope de bytes facturables de cada consulta

    sgdea_url: str | None = None                        # API de radicación, trazabilidad y documentos
    sgdea_url_personas: str | None = None               # si es otro servicio; por defecto sgdea_url
    sgdea_url_empresas: str | None = None               # si es otro servicio; por defecto sgdea_url
    sgdea_token_url: str | None = None                  # endpoint de token del realm de Keycloak
    sgdea_client_id: str | None = None
    sgdea_client_secret: SecretStr | None = None
    sgdea_grant: str = "client_credentials"             # client_credentials | password
    sgdea_usuario: str | None = None                    # solo con grant password
    sgdea_contrasena: SecretStr | None = None           # solo con grant password
    sgdea_scope: str | None = None
    sgdea_usuario_creador: int | None = None
    sgdea_timeout_s: float = 15.0
    sgdea_timeout_radicacion_s: float = 60.0
    sgdea_max_verificaciones: int = 3                   # corridas que verifican una radicación ambigua
    sgdea_max_intentos_adjuntos: int = 3                # corridas que reintentan adjuntos no confirmados

    servicio_claves: dict[str, str] = {}                # sistema que llama → sha256 de su clave
    servicio_destinos: dict[str, str] = {}              # nombre del destino → dirección https que recibe los resultados
    servicio_llave_firma: SecretStr | None = None       # firma de los envíos, mínimo 32 caracteres
    servicio_registro: Literal["sqlite", "firestore"] = "sqlite"
    servicio_base_firestore: str = "(default)"
    servicio_bucket: str | None = None                  # contenido y resultados cuando el registro es firestore
    servicio_trabajos_a_la_vez: int = Field(default=3, ge=1, le=32)
    servicio_retencion_dias: int = Field(default=7, ge=1)

    dir_datos: Path = RAIZ / ".datos"
    dir_entrada: Path = RAIZ / "muestras"              # carpeta de la fuente de P1 en local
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
