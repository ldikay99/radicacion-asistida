from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator


def ahora() -> datetime:
    return datetime.now(timezone.utc)


def nuevo_id(prefijo: str) -> str:
    return f"{prefijo}_{uuid4().hex[:16]}"


FORMATO_REFERENCIA = "[RAD-IA:{solicitud_id}]"


def referencia_solicitud(solicitud_id: str, formato: str = FORMATO_REFERENCIA) -> str:
    """Marca de la solicitud en los textos del radicado (descripción, trazabilidad): correlaciona sin campos nuevos."""
    return formato.format(solicitud_id=solicitud_id)


class Modelo(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=False)


class Canal(str, Enum):
    CORREO = "correo"
    FORMULARIO_WEB = "formulario_web"
    VENTANILLA = "ventanilla"
    RECLASIFICACION_PQRD = "reclasificacion_pqrd"
    HILO_CERRADO_SIN_RADICAR = "hilo_cerrado_sin_radicar"   # llega en el hilo de un caso cerrado sin radicar
    OTRO = "otro"


class TipoGestion(str, Enum):
    PQRD = "pqrd"
    MEDICINA_LABORAL = "medicina_laboral"
    TUTELA = "tutela"
    ENTE_CONTROL = "ente_control"
    NOTIFICACION_JUDICIAL = "notificacion_judicial"
    DENUNCIA = "denuncia"
    NO_CORRESPONDE = "no_corresponde"     # llegó al buzón de ML y no es de ninguna de sus gestiones
    NO_DETERMINADO = "no_determinado"


class AutenticacionRemitente(str, Enum):
    PASA = "pasa"
    INTERNA = "interna"            # lo envió un buzón de la propia organización
    FALLA = "falla"
    DUDOSA = "dudosa"              # con resultados, pero ninguno prueba el dominio del remitente


class TipoDocumento(str, Enum):
    CUERPO = "cuerpo"
    CAMPOS_FORMULARIO = "campos_formulario"
    ANEXO = "anexo"


class TipoFragmento(str, Enum):
    TITULO = "titulo"
    PARRAFO = "parrafo"
    TABLA = "tabla"
    CAMPO = "campo"


class EstadoSolicitud(str, Enum):
    RECIBIDA = "recibida"
    EN_ANALISIS = "en_analisis"
    ENVIADA_FORMULARIO = "enviada_formulario"      # en el formulario de SGDEA: la radicación la decide una persona
    ESPERANDO_DOCUMENTO = "esperando_documento"    # en el formulario, con un obligatorio faltante por un documento
    ASIGNADA = "asignada"
    RADICADA = "radicada"
    APLAZADA = "aplazada"          # radicación pendiente de una nueva corrida (falla nuestra o del sistema externo)
    PROPUESTA = "propuesta"        # reclasificación de PQRD: la aprueba o la rechaza el radicador en SGDEA; no se radica
    CERRADA_SIN_RADICAR = "cerrada_sin_radicar"    # el radicador confirmó que no es de ML: final, nada va al gestor
    ERROR = "error"


class OrigenDecision(str, Enum):
    AUTOMATICA = "automatica"
    RADICADOR = "radicador"


class EstadoLecturaAnexo(str, Enum):
    """Resultado de la lectura de un anexo. El valor es el código estable."""
    LEIDO = "leido"
    PROTEGIDO = "protegido"
    DANADO = "danado"
    ILEGIBLE = "ilegible"
    NO_SOPORTADO = "no_soportado"
    INCOMPLETO = "incompleto"
    ERROR = "error_lectura"
    BLOQUEADO = "bloqueado"


class MotivoRevision(str, Enum):
    """Por qué un caso necesita a una persona o espera un documento. El valor es el código estable para métricas."""
    ASIGNACION_AUTOMATICA_DESACTIVADA = "asignacion_automatica_desactivada"
    NO_CORRESPONDE_AL_AREA = "no_corresponde_al_area"   # otro tipo de gestión: nunca se radica solo
    SUBTIPO_SIN_USO = "subtipo_sin_uso"   # Medicina Laboral sin tipo de solicitud útil: nunca se radica solo, sí espera documentos
    HALLAZGO_SEGURIDAD = "hallazgo_seguridad"
    DUPLICADO = "duplicado"
    IA_NO_DISPONIBLE = "ia_no_disponible"
    SIN_SUGERENCIA = "sin_sugerencia"
    TIPO_NO_DETERMINADO = "tipo_no_determinado"
    CONFIANZA_BAJO_UMBRAL = "confianza_bajo_umbral"
    HALLAZGOS_POR_REVISAR = "hallazgos_por_revisar"
    DATO_BAJO_EL_MINIMO = "dato_bajo_el_minimo"
    DATOS_PENDIENTES = "datos_pendientes"
    OBLIGATORIO_SIN_EVIDENCIA = "obligatorio_sin_evidencia"
    CITA_SOSPECHOSA = "cita_fragmento_sospechoso"
    FUENTE_NO_DISPONIBLE = "fuente_no_disponible"
    DOCUMENTO_PROTEGIDO = "documento_protegido"
    DOCUMENTO_DANADO = "documento_danado"
    DOCUMENTO_ILEGIBLE = "documento_ilegible"
    DOCUMENTO_FALTANTE = "documento_faltante"
    DOCUMENTOS_SOLO_POR_ENLACE = "documentos_solo_por_enlace"   # sin anexos legibles: los documentos están tras un enlace
    ANEXO_SIN_LECTURA_COMPLETA = "anexo_sin_lectura_completa"   # leído en parte, protegido, dañado o no soportado
    RECHAZO_DATO_SGDEA = "rechazo_dato_sgdea"
    RADICACION_AMBIGUA = "radicacion_ambigua"
    ERROR_ANALISIS = "error_analisis"
    IDENTIDAD_NO_CONFIRMADA = "identidad_no_confirmada"
    IDENTIDAD_EN_CONFLICTO = "identidad_en_conflicto"
    DISCREPANCIA_DOCUMENTO = "discrepancia_documento"
    DISCREPANCIA_NIT = "discrepancia_nit"
    LECTURA_SIN_CONFIRMAR = "lectura_ocr_sin_confirmar"
    CITA_RECHAZADA = "cita_rechazada"
    AFECTADO_SIN_DOCUMENTO = "afectado_sin_documento"
    POSIBLE_ACUSE = "posible_acuse_automatico"   # sin anexos y con texto de acuse, sin el encabezado que lo prueba
    REGISTRO_NOMBRE_NO_COINCIDE = "registro_publico_nombre_no_coincide"
    REGISTRO_NO_REGISTRADO = "registro_publico_no_registrado"
    REGISTRO_CANCELADA_POR_MUERTE = "registro_publico_cancelada_por_muerte"
    RECLASIFICACION_PQRD = "reclasificacion_pqrd"
    HILO_CERRADO_SIN_RADICAR = "hilo_cerrado_sin_radicar"   # llega en el hilo de un caso cerrado sin radicar
    HILO_DE_OTRO_REMITENTE = "hilo_de_otro_remitente"       # responde al hilo de un caso quien no lo envió: no lo cambia
    REMITENTE_NO_AUTENTICADO = "remitente_no_autenticado"   # el servidor de correo no pudo probar quién lo envió
    IDENTIDAD_CAMBIADA = "identidad_cambiada"   # una evaluación posterior del caso trae otro documento
    ANEXO_ORIGINAL_NO_DISPONIBLE = "anexo_original_no_disponible"   # el original ya no está en el buzón o cambió


MOTIVOS_DOCUMENTO = frozenset({MotivoRevision.DOCUMENTO_PROTEGIDO, MotivoRevision.DOCUMENTO_DANADO,
                               MotivoRevision.DOCUMENTO_ILEGIBLE, MotivoRevision.DOCUMENTO_FALTANTE})


class ParteSinLeer(Modelo):
    """Parte de un anexo que no se leyó porque se agotó un tiempo (OCR de una página, documento o solicitud)."""
    documento_id: str                      # anexo, o documento interno ("anx_…:1")
    pagina: int | None = None              # página (desde 1); None en un documento sin páginas
    corte: bool = False                    # se cortó la lectura: no se leyó desde `pagina` hasta `hasta`
    hasta: int | None = None               # fin del corte (índice de página, exclusivo); None: hasta el final
    intentos: int = 1                      # lecturas en las que esta parte quedó sin leer (0: no se llegó a ella)


class RelecturaAnexo(Modelo):
    partes: list[ParteSinLeer] = Field(default_factory=list)
    lectura_sin_tiempo: EstadoLecturaAnexo | None = None
    pendiente: bool = False                # alguna parte con intentos disponibles: la siguiente corrida de P1 la relee


class ProcedenciaAnexo(Modelo):
    id_externo: str                        # mensaje del canal que lo trajo (en el correo, el id inmutable)
    posicion: int | None = None            # orden del adjunto en el mensaje; None: el texto propio del mensaje


class Anexo(Modelo):
    id: str = Field(default_factory=lambda: nuevo_id("anx"))
    nombre: str
    tipo_mime_declarado: str | None = None
    tipo_mime_real: str | None = None      # detectado por bytes mágicos
    tamano_bytes: int = 0
    procedencia: ProcedenciaAnexo | None = None   # de dónde se vuelve a pedir el original (no se guarda)
    sha256: str | None = None
    bloqueado: bool = False                # en cuarentena por seguridad: el original no se sube y el radicador lo ve;
    id_sgdea: str | None = None            # documento que ya existe en SGDEA: se referencia, no se vuelve a subir
    lectura: EstadoLecturaAnexo | None = None  # None: aún no leído
    hallazgo_firma: bool = False           # hallazgo de firma (firmas.HALLAZGOS): se lee; revisión humana
    texto_oculto: bool = False             # texto invisible con datos o instrucciones: no se lee; revisión humana
    relectura: RelecturaAnexo | None = None  # partes sin leer por tiempo; None: ninguna
    avisos: list[str] = Field(default_factory=list)   # códigos que informó la lectura del anexo y de lo que trae dentro

    @model_validator(mode="before")
    @classmethod
    def _sin_ruta_almacen(cls, datos: Any) -> Any:
        # Registros anteriores traen la ruta del bucket que ya no existe.
        if isinstance(datos, dict) and "ruta_almacen" in datos:
            datos = {k: v for k, v in datos.items() if k != "ruta_almacen"}
        return datos


class RadicadoRelacionado(Modelo):
    numero: str
    fecha: str | None = None
    tipo_solicitud: int | None = None
    horas: int | None = None               # distancia a la radicación del PQRD
    mismo_correo: bool = False             # su remitente es quien escribió al PQRD


class DocumentoOrigen(Modelo):
    nombre: str
    formato: str | None = None
    tamano_bytes: int | None = None


class OrigenReclasificacion(Modelo):
    id: int
    estado: str
    numero_pqrd: str
    fecha_pqrd: datetime | None = None
    fecha_solicitud: datetime | None = None
    motivo: str | None = None
    descripcion_prellenada: str | None = None
    tipo_solicitud_prellenado: int | None = None
    tipo_tramite_prellenado: str | None = None
    correo_original: str | None = None
    asunto_original: str | None = None
    documentos: list[DocumentoOrigen] = Field(default_factory=list)
    radicados_ml: list[RadicadoRelacionado] = Field(default_factory=list)
    correos: list[str] = Field(default_factory=list)     # solicitudes de correo ya recibidas con el mismo original


class Solicitud(Modelo):
    id: str = Field(default_factory=lambda: nuevo_id("sol"))
    canal: Canal
    recibido_en: datetime = Field(default_factory=ahora)
    enviado_en: datetime | None = None      # encabezado Date del correo
    remitente: str | None = None
    remitente_nombre: str | None = None    # nombre visible del remitente en el canal (p. ej. "Nombre" <correo>)
    autenticacion_remitente: AutenticacionRemitente | None = None   # None: el canal no la informa
    asunto: str | None = None
    cuerpo: str = ""
    cuerpo_html: str | None = None         # original HTML del canal: solo para la validación de seguridad; no se guarda
    cuerpo_texto_plano: str | None = None  # parte de texto apartada por pobre frente al HTML: solo para la validación; no se guarda
    respuesta_automatica: str | None = None   # encabezado de respuesta automática, rebote o acuse: nunca se radica solo
    campos: dict[str, str] = Field(default_factory=dict)
    anexos: list[Anexo] = Field(default_factory=list)
    id_externo: str | None = None          # id del mensaje en el canal (para deduplicar)
    clave_deduplicacion: str | None = None # huella del contenido (P1); igual clave = posible duplicado
    duplicado_de: str | None = None        # solicitud original si es duplicado (el radicador confirma la asociación)
    instruccion_oculta: bool = False       # la validación halló órdenes para la IA: nunca se obedecen; revisión humana
    estado: EstadoSolicitud = EstadoSolicitud.RECIBIDA
    reclasificacion: OrigenReclasificacion | None = None
    reclasificaciones: list[str] = Field(default_factory=list)   # de PQRD, del mismo original: al radicar se avisa
    hilo_cerrado: str | None = None        # caso del mismo hilo cerrado sin radicar: no se reabre, el radicador lo ve
    hilo_ajeno: str | None = None          # caso del mismo hilo que envió otro remitente: no se toca, el radicador lo ve


class HallazgoSeguridad(Modelo):
    codigo: str                            # p. ej. "tipo_no_permitido", "instruccion_oculta", "enlace_externo"
    severidad: str                         # "bloqueante" | "cuarentena" | "advertencia" | "informativo"
    detalle: str
    anexo_id: str | None = None


class ResultadoSeguridad(Modelo):
    hallazgos: list[HallazgoSeguridad] = Field(default_factory=list)
    anexos_bloqueados: list[str] = Field(default_factory=list)       # no se leen
    anexos_en_cuarentena: list[str] = Field(default_factory=list)    # se leen sin lo activo; el original no se sube


class Fragmento(Modelo):
    id: str = Field(default_factory=lambda: nuevo_id("frg"))
    solicitud_id: str
    documento_id: str                      # "cuerpo", "campos" o el id del anexo
    documento_nombre: str
    tipo_documento: TipoDocumento
    pagina: int | None = None
    orden: int = 0
    tipo: TipoFragmento = TipoFragmento.PARRAFO
    texto: str
    padre_id: str | None = None            # fragmento padre (sección) para recuperación padre-hijo
    sospechoso: bool = False               # contiene patrones de instrucción oculta: se cita, nunca se obedece
    origen_texto: str | None = None        # "nativo" | "ocr" | "ocr_reintento" | "vision"
    confianza_lectura: float | None = None # confianza del OCR (0 a 1); None en texto digital
    requiere_revision: bool = False        # lectura de baja calidad o propuesta por visión: un dato de aquí no es definitivo


LECTURAS_DE_IMAGEN = ("ocr", "ocr_reintento", "vision")


class LecturaPagina(Modelo):
    """Cómo se leyó una página de un anexo o de un documento dentro de él."""
    documento_id: str                      # anexo, o documento interno ("anx_…:1")
    documento_nombre: str
    origen_texto: str                      # "nativo" | "ocr" | "ocr_reintento" | "vision"
    estado: str                            # "aceptada" | "baja_calidad" | "vacia" | "sin_leer"
    pagina: int | None = None              # desde 1; None en un documento sin páginas
    total_paginas: int | None = None       # páginas del documento; None si no se sabe
    motivo: str | None = None              # en_blanco, texto_omitido, tiempo_ocr, error_lectura, ...
    confianza_lectura: float | None = None
    requiere_revision: bool = False
    giro: int = 0                          # grados que se giró la página para leerla


class Evidencia(Modelo):
    fragmento_id: str
    documento_nombre: str
    pagina: int | None = None
    cita: str                              # texto literal que soporta el dato (debe existir en el fragmento)


class DatoExtraido(Modelo):
    campo: str                             # P1: nombre de su regla ("documento_identidad", "nit", "fecha_dictamen");
    valor: str
    evidencia: Evidencia
    metodo: str = "regla"                  # "regla" | "ia" | "formulario" | "canal" | "institucional" | "derivado" | "clasificacion"
    verificado: bool = False


class SugerenciaIA(Modelo):
    """Respuesta de la IA en formato fijo. Si no valida contra este esquema, se descarta."""
    tipo_gestion: TipoGestion
    subtipo: str | None = None
    datos: list[DatoExtraido] = Field(default_factory=list)
    confianza: float = Field(ge=0.0, le=1.0)
    justificacion: str = Field(max_length=1200)
    evidencias_clasificacion: list[Evidencia] = Field(default_factory=list)
    discrepancias: list[str] = Field(default_factory=list)   # campos en que el cuerpo y un anexo dicen cosas distintas
    alternativas: list[str] = Field(default_factory=list)    # otros tipos de solicitud que la evidencia no descarta


class ValidacionCampo(Modelo):
    valido: bool
    motivo: str | None = None
    severidad: str | None = None           # "rechazo" | "revision"


class EstadoCampo(Modelo):
    campo: str
    obligatorio: bool = False
    valor: str | None = None               # None = pendiente
    fuente: str | None = None              # "formulario" | "canal" | "institucional" | "documento" | "clasificacion" | "derivado"
    metodo: str | None = None
    evidencia: Evidencia | None = None
    validacion: ValidacionCampo | None = None
    confianza: float = 0.0
    advertencias: list[str] = Field(default_factory=list)
    derivado_de: list[str] = Field(default_factory=list)   # campos de los que se deduce (fuente "derivado")
    regla: str | None = None
    opciones: list[str] = Field(default_factory=list)       # valores para elegir, el sugerido primero
    documentos: list[str] = Field(default_factory=list)     # documentos distintos de la solicitud que traen el mismo valor


class ResultadoValidacion(Modelo):
    valido: bool
    datos_verificados: list[DatoExtraido] = Field(default_factory=list)
    datos_pendientes: list[str] = Field(default_factory=list)      # campos sin evidencia o con cita inexistente
    observaciones: list[str] = Field(default_factory=list)
    confianza_ajustada: float = 0.0                              # promedio de la confianza de los datos que se radican
    frenos: list[str] = Field(default_factory=list)               # hallazgos que impiden radicar sin una persona
    minima: float | None = None                                   # la del dato más débil que se radica
    campos: list[EstadoCampo] = Field(default_factory=list)


class Asignacion(Modelo):
    area: str
    codigo_oficina: str | None = None
    regla_aplicada: str
    detalle: dict[str, Any] = Field(default_factory=dict)


class Desenlace(str, Enum):
    """Desenlace de una radicación. El valor es el código estable para métricas."""
    RADICADO = "radicado"
    DUPLICADO_ASOCIADO = "duplicado_asociado"      # ya existía en SGDEA: se asoció, no se duplicó
    APLAZADO = "aplazado"                          # no se envió (conexión, circuito abierto): siguiente corrida
    ERROR_CONFIGURACION = "error_configuracion"    # URL, permisos o credenciales: siguiente corrida, con alerta
    POR_VERIFICAR = "por_verificar"                # respuesta ambigua: se verifica en las siguientes corridas
    RADICACION_AMBIGUA = "radicacion_ambigua"      # sigue ambigua tras el máximo de verificaciones: radicador
    RECHAZO_DATO = "rechazo_dato"                  # un dato impide radicar: radicador


ADJUNTO_SOPORTE = "soporte"                        # clave del soporte de la solicitud en adjuntos_pendientes
DESENLACES_RADICADOS = frozenset({Desenlace.RADICADO, Desenlace.DUPLICADO_ASOCIADO})
DESENLACES_RADICADOR = frozenset({Desenlace.RECHAZO_DATO, Desenlace.RADICACION_AMBIGUA})


class CampoRechazado(Modelo):
    campo: str                             # nombre del esquema de campos (o "sin_identificar")
    motivo: str                            # código estable, p. ej. "sin_codigo_sgdea", "obligatorio_sin_valor"


class ResultadoRadicacion(Modelo):
    exitoso: bool
    numero_radicado: str | None = None
    error: str | None = None
    desenlace: Desenlace | None = None     # sin valor (registros anteriores): se deduce de exitoso/numero
    motivo: str | None = None
    rechazos: list[CampoRechazado] = Field(default_factory=list)
    id_sgdea: str | None = None
    adjuntos_pendientes: list[str] = Field(default_factory=list)   # ids de anexo (o "soporte") sin confirmar
    intentos_adjuntos: int = 0
    intentos_verificacion: int = 0
    enviado_en: datetime | None = None     # envío cuya respuesta no se confirmó: inicio de la verificación
    observaciones: list[str] = Field(default_factory=list)         # códigos: valores por defecto, correcciones
    anexos_incluidos: list[str] | None = None                      # anexos que cubre el radicado (enviados o referenciados)

    @model_validator(mode="after")
    def _desenlace(self) -> "ResultadoRadicacion":
        if self.desenlace is None:
            self.desenlace = Desenlace.RADICADO if self.exitoso and self.numero_radicado else Desenlace.APLAZADO
        return self


class EstadoConciliacion(str, Enum):
    """Alineación del caso con la radicación final en SGDEA. El valor es el código estable."""
    PENDIENTE = "pendiente"
    CONCILIADA = "conciliada"
    SIN_CONCILIAR = "sin_conciliar"                # plazo vencido sin una coincidencia única


class Conciliacion(Modelo):
    estado: EstadoConciliacion = EstadoConciliacion.PENDIENTE
    desde: datetime                                # inicio del plazo: envío al formulario o radicación
    proxima_consulta: datetime | None = None
    intentos: int = 0
    motivo: str | None = None                      # último resultado: no_encontrada, coincidencia_ambigua, ...
    metodo: str | None = None                      # respuesta_radicacion | numero | referencia | claves_naturales
    origen: OrigenDecision | None = None
    numero_radicado: str | None = None
    expediente: str | None = None
    estado_final: str | None = None
    usuario: str | None = None
    radicado_en: datetime | None = None
    valores_finales: dict[str, str] = Field(default_factory=dict)
    comparacion: dict[str, bool] = Field(default_factory=dict)     # campo → el valor final es el sugerido
    conciliada_en: datetime | None = None


class PertinenciaReclasificacion(Modelo):
    corresponde: bool | None = None
    confianza: float = 0.0
    motivo: str | None = None
    parecidas: int = 0
    parecidas_rechazadas: int = 0


class DecisionReclasificacion(str, Enum):
    APROBAR = "aprobar"
    RECHAZAR_NO_ML = "rechazar_no_ml"


class CambioPrellenado(Modelo):
    campo: str
    prellenado: str | None = None
    sugerido: str | None = None


class PropuestaReclasificacion(Modelo):
    decision: DecisionReclasificacion
    numero_pqrd: str
    duplicados: list[RadicadoRelacionado] = Field(default_factory=list)
    correos: list[str] = Field(default_factory=list)
    radicados_por_correo: list[str] = Field(default_factory=list)   # aviso «ya radicado por correo», con su número
    tipo_gestion: TipoGestion | None = None
    confianza_tipo: float | None = None
    pertinencia: PertinenciaReclasificacion | None = None
    tipo_solicitud: int | None = None
    cambios: list[CambioPrellenado] = Field(default_factory=list)
    diferencias: list[CambioPrellenado] = Field(default_factory=list)   # el documento dice otra cosa: se elige
    completados: list[str] = Field(default_factory=list)
    confirmados: list[str] = Field(default_factory=list)
    faltantes: list[str] = Field(default_factory=list)


class CierreSinRadicar(Modelo):
    causa: str                             # código de MotivoRevision (no_corresponde_al_area)
    tipo_gestion: TipoGestion | None = None    # lo que es, si se sabe (no_corresponde, pqrd...)
    subtipo: str | None = None
    actor: str = "radicador"
    cerrado_en: datetime = Field(default_factory=ahora)
    estado_previo: EstadoSolicitud | None = None


class DecisionPersona(Modelo):
    actor: str
    tipo_gestion: TipoGestion
    subtipo: str | None = None
    ia_tipo_gestion: TipoGestion | None = None
    ia_subtipo: str | None = None
    decidido_en: datetime = Field(default_factory=ahora)


class Caso(Modelo):
    """Estado completo de una solicitud a lo largo de P2. Solo P2 lo escribe."""
    solicitud_id: str
    estado: EstadoSolicitud
    sugerencia: SugerenciaIA | None = None
    validacion: ResultadoValidacion | None = None
    origen_decision: OrigenDecision | None = None
    asignacion: Asignacion | None = None
    radicacion: ResultadoRadicacion | None = None
    version: int = 0                       # aumenta en cada escritura (bloqueo optimista)
    estado_desde: datetime | None = None
    motivos_revision: list[str] = Field(default_factory=list)      # códigos de MotivoRevision
    huella_entrada: str | None = None      # información evaluada (fragmentos, datos, anexos): sin cambios no se reevalúa
    lectura_evaluada: int = 0
    reclamado_por: str | None = None
    reclamado_hasta: datetime | None = None
    formulario_enviado_en: datetime | None = None
    intentos_formulario: int = 0                   # envíos fallidos al formulario desde que el caso entró en él
    proximo_envio_formulario: datetime | None = None   # próximo envío pendiente; None: enviado o intentos agotados
    anexos_formulario: list[str] | None = None     # anexos de la solicitud en el último envío al formulario
    conciliacion: Conciliacion | None = None
    propuesta: PropuestaReclasificacion | None = None
    cierre: CierreSinRadicar | None = None
    decision_persona: DecisionPersona | None = None


class EventoAuditoria(Modelo):
    id: str = Field(default_factory=lambda: nuevo_id("evt"))
    solicitud_id: str
    etapa: str                             # "p1.registro", "p1.seguridad", "p2.sugerencia", "p2.radicador", ...
    accion: str
    actor: str = "sistema"                 # "sistema", "ia" o el usuario radicador
    momento: datetime = Field(default_factory=ahora)
    detalle: dict[str, Any] = Field(default_factory=dict)   # sin datos personales en claro
