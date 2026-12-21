from __future__ import annotations

import logging
import threading
from collections import Counter
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

EVENTO_RESUMEN_P1 = "RAD-P1-RESUMEN"
EVENTO_RESUMEN_P2 = "RAD-P2-RESUMEN"
ALERTA_P1_CORRIDA = "RAD-P1-CORRIDA-FALLIDA"
ALERTA_P1_FUENTE = "RAD-P1-FUENTE"
ALERTA_P1_CIERRE = "RAD-P1-CIERRE"
ALERTA_P1_PRESUPUESTO = "RAD-P1-PRESUPUESTO-EXCEDIDO"
ALERTA_P1_DETENIDA = "RAD-P1-DETENIDA"
ALERTA_P1_SIN_TIEMPO = "RAD-P1-SIN-TIEMPO"
ALERTA_P1_REVISION = "RAD-P1-REVISION"
ALERTA_P1_ORIGINAL_ALTERADO = "RAD-P1-ORIGINAL-ALTERADO"
ALERTA_SERVICIO_ENTREGA = "RAD-SERVICIO-ENTREGA-AGOTADA"
ALERTA_SERVICIO_CICLO = "RAD-SERVICIO-CICLO"
ALERTA_P2_CORRIDA = "RAD-P2-CORRIDA-FALLIDA"
ALERTA_P2_FASE = "RAD-P2-FASE-INTERRUMPIDA"
ALERTA_P2_DETENIDA = "RAD-P2-DETENIDA"
ALERTA_P2_SIN_TIEMPO = "RAD-P2-SIN-TIEMPO"
ALERTA_IA_MODELO = "RAD-IA-MODELO-NO-DISPONIBLE"
ALERTA_CONCILIACION_DESHABILITADA = "RAD-CONCILIACION-DESHABILITADA"
ALERTA_FORMULARIO_NO_CONFIGURADO = "RAD-FORMULARIO-NO-CONFIGURADO"
EVENTO_P1_OMITIDA = "RAD-P1-OMITIDA"
EVENTO_P2_OMITIDA = "RAD-P2-OMITIDA"
ALERTA_P1_CANDADO = "RAD-P1-CANDADO-PERDIDO"
ALERTA_P2_CANDADO = "RAD-P2-CANDADO-PERDIDO"
CORRIDA_OMITIDA = {"p1": EVENTO_P1_OMITIDA, "p2": EVENTO_P2_OMITIDA}
CANDADO_PERDIDO = {"p1": ALERTA_P1_CANDADO, "p2": ALERTA_P2_CANDADO}
LLAMADAS_IA = "llamadas_ia"


@dataclass(frozen=True)
class CodigoEvento:
    codigo: str
    job: str
    severidad: str
    alerta: bool
    descripcion: str
    accion: str


CATALOGO: dict[str, CodigoEvento] = {e.codigo: e for e in (
    CodigoEvento(EVENTO_RESUMEN_P1, "p1", "INFO", False, "Resumen de la corrida de P1 con sus contadores y duración",
                 "Ninguna; base de las métricas de volumen y duración de P1"),
    CodigoEvento(EVENTO_RESUMEN_P2, "p2", "INFO", False, "Resumen de la corrida de P2 con sus contadores y duración",
                 "Ninguna; base de las métricas de volumen, radicación automática y uso de la IA"),
    CodigoEvento(ALERTA_P1_CORRIDA, "p1", "CRITICAL", True,
                 "La corrida de P1 terminó antes de procesar mensajes (configuración incompleta o servicio no "
                 "disponible al arrancar)",
                 "Revisar el campo `exception`; con `ConfiguracionIncompleta`, completar la variable indicada"),
    CodigoEvento(ALERTA_P1_FUENTE, "p1", "ERROR", True, "Se interrumpió el listado de mensajes del buzón",
                 "Revisar credenciales y permisos de Microsoft Graph y la salida a internet; lo no reclamado queda "
                 "para la siguiente corrida"),
    CodigoEvento(ALERTA_P1_CIERRE, "p1", "ERROR", True, "No se pudo escribir el desenlace de un mensaje",
                 "Ninguna inmediata: el reclamo vence a los 30 minutos y otra corrida lo retoma; si se "
                 "repite, revisar permisos de escritura sobre el buzón"),
    CodigoEvento(ALERTA_P1_PRESUPUESTO, "p1", "WARNING", True,
                 "Un mensaje tardó más que el tiempo reservado por mensaje",
                 "Si se repite, aumentar `RAD_PRESUPUESTO_SOLICITUD_S` o revisar el tamaño de los anexos"),
    CodigoEvento(ALERTA_P1_DETENIDA, "p1", "ERROR", True,
                 "Fallas transitorias seguidas detuvieron la corrida de P1",
                 "Revisar la disponibilidad de Microsoft Graph, BigQuery y Cloud Storage"),
    CodigoEvento(ALERTA_P1_SIN_TIEMPO, "p1", "WARNING", True,
                 "Quedaron mensajes sin reclamar por falta de tiempo en la corrida",
                 "Si se repite, aumentar la frecuencia del job o `RAD_CONCURRENCIA_RECEPCION`"),
    CodigoEvento(ALERTA_P1_REVISION, "p1", "WARNING", True, "Mensajes marcados para revisión humana en la corrida",
                 "Atender los mensajes con la categoría de revisión en el buzón"),
    CodigoEvento(ALERTA_P1_ORIGINAL_ALTERADO, "p1", "ERROR", True,
                 "El original de un anexo en el almacén no coincide con el sha256 registrado al recibirlo: no se lee",
                 "Incidente de seguridad: revisar quién escribió en el bucket (registros de auditoría de Cloud "
                 "Storage); el original recibido sigue en el buzón"),
    CodigoEvento(ALERTA_P2_CORRIDA, "p2", "CRITICAL", True,
                 "La corrida de P2 terminó antes de procesar casos (configuración incompleta o servicio no "
                 "disponible al arrancar)",
                 "Revisar el campo `exception`; con `ConfiguracionIncompleta`, completar la variable indicada"),
    CodigoEvento(ALERTA_P2_FASE, "p2", "ERROR", True,
                 "Una fase de P2 (análisis, pendientes o conciliación) no pudo listar o recorrer sus casos; las "
                 "demás fases siguen",
                 "Revisar la disponibilidad de BigQuery (campo `fase`); los casos quedan para la siguiente corrida"),
    CodigoEvento("RAD-P2-ERROR", "p2", "ERROR", True,
                 "Un caso no se pudo atender en el análisis o en los pendientes",
                 "Ninguna inmediata: queda para la siguiente corrida; si se repite para el mismo caso, revisarlo"),
    CodigoEvento("RAD-P2-ERROR-CASO", "p2", "ERROR", True,
                 "Error propio del caso durante el análisis: el caso queda en estado `error`",
                 "Revisar el caso con `solicitud_id`; se reevalúa cuando llegue lectura nueva"),
    CodigoEvento("RAD-FORMULARIO-NO-ENVIADO", "p2", "WARNING", True,
                 "El envío al formulario de validación de SGDEA falló",
                 "Ninguna inmediata: se reintenta en los pendientes; si se repite, revisar el servicio del formulario"),
    CodigoEvento("RAD-FORMULARIO-AGOTADO", "p2", "ERROR", True,
                 "El envío al formulario de validación falló `RAD_FORMULARIO_MAX_INTENTOS` veces: no se reintenta",
                 "Revisar el servicio del formulario; el caso se vuelve a enviar si llega lectura nueva"),
    CodigoEvento(ALERTA_FORMULARIO_NO_CONFIGURADO, "p2", "WARNING", True,
                 "No hay ruta del formulario de validación: los casos para el formulario quedan con el envío "
                 "pendiente (una alerta por corrida)",
                 "Configurar `formulario_validacion` en `catalogos/sgdea.yaml`; los pendientes se envían solos"),
    CodigoEvento("RAD-SGDEA-CONFIGURACION", "p2", "ERROR", True,
                 "SGDEA rechaza la configuración: credenciales del token, rutas o permisos de los adjuntos, o "
                 "canal, usuario creador o códigos de la radicación",
                 "Corregir las credenciales (`RAD_SGDEA_*`), `RAD_SGDEA_USUARIO_CREADOR` o `catalogos/sgdea.yaml` "
                 "(rutas, canal por trámite, códigos)"),
    CodigoEvento("RAD-RADICACION-AMBIGUA", "p2", "WARNING", True,
                 "No se confirmó si un radicado se creó; el caso va al formulario con advertencia de posible "
                 "duplicado",
                 "El radicador verifica en SGDEA antes de radicar"),
    CodigoEvento("RAD-ADJUNTOS-INCOMPLETOS", "p2", "ERROR", True,
                 "Adjuntos de un radicado sin confirmar tras el máximo de intentos",
                 "Cargar en SGDEA los anexos faltantes del radicado"),
    CodigoEvento("RAD-CONCILIACION-CONSULTA", "p2", "WARNING", True,
                 "La consulta de radicados de SGDEA no respondió o el caso no se pudo conciliar",
                 "Ninguna inmediata: se reintenta con espera; si se repite, revisar las consultas de SGDEA"),
    CodigoEvento("RAD-SIN-CONCILIAR", "p2", "ERROR", True,
                 "Venció el plazo de conciliación sin encontrar el radicado final",
                 "Buscar el radicado en SGDEA y revisar `dias_maximos_conciliacion`"),
    CodigoEvento(ALERTA_P2_DETENIDA, "p2", "ERROR", True,
                 "Fallas transitorias seguidas detuvieron una fase de la corrida de P2",
                 "Revisar la disponibilidad de la IA, SGDEA y BigQuery"),
    CodigoEvento(ALERTA_P2_SIN_TIEMPO, "p2", "WARNING", True,
                 "Quedaron casos sin atender por falta de tiempo en la corrida",
                 "Si se repite, aumentar la frecuencia del job o revisar los lotes de P2"),
    CodigoEvento(ALERTA_IA_MODELO, "p2", "CRITICAL", True,
                 "Vertex AI responde que el modelo de IA configurado no existe en la región (retirado o mal escrito); "
                 "sin IA los casos van al formulario. También lo emite la segunda lectura de P1",
                 "Cambiar `RAD_MODELO_IA` a un modelo vigente en la ubicación de la IA (`RAD_UBICACION_IA` o "
                 "`RAD_REGION_GCP`) y volver a desplegar"),
    CodigoEvento(ALERTA_CONCILIACION_DESHABILITADA, "p2", "WARNING", True,
                 "La conciliación está deshabilitada: no hay consultas de radicados configuradas",
                 "Configurar `consultar_radicado` y `buscar_radicados` en `catalogos/sgdea.yaml`"),
    CodigoEvento(ALERTA_SERVICIO_CICLO, "servicio", "ERROR", True,
                 "Una tarea del flujo (recepción o análisis) falló en una vuelta o al consultar su candado; sigue sola "
                 "en la vuelta siguiente y queda en la auditoría (`servicio.flujo`, `tarea_interrumpida`)",
                 "Revisar el campo `exception`; si se repite, la disponibilidad de BigQuery, Microsoft Graph y SGDEA"),
    CodigoEvento(ALERTA_SERVICIO_ENTREGA, "servicio", "ERROR", True,
                 "La entrega de un resultado falló 12 veces y no se reintenta",
                 "Revisar el destino; el resultado sigue disponible para consulta"),
    *(CodigoEvento(CORRIDA_OMITIDA[j], j, "INFO", False,
                   f"La ejecución de {j.upper()} encontró el candado tomado por otra ejecución y terminó sin trabajar",
                   "Ninguna; si es frecuente, la programación es más corta que la duración de las corridas")
      for j in ("p1", "p2")),
    *(CodigoEvento(CANDADO_PERDIDO[j], j, "WARNING", True,
                   f"La corrida de {j.upper()} perdió el candado (venció sin renovarse) y dejó de tomar trabajo",
                   "Si se repite, aumentar `RAD_CANDADO_CORRIDA_S` por encima del tiempo máximo de un mensaje o caso")
      for j in ("p1", "p2")),
)}


class Contadores:
    """Contadores acumulados del proceso, seguros entre hilos. Cada corrida reporta la diferencia."""

    def __init__(self) -> None:
        self._valores: Counter[str] = Counter()
        self._candado = threading.Lock()

    def incrementar(self, nombre: str, cantidad: int = 1) -> None:
        with self._candado:
            self._valores[nombre] += cantidad

    def valor(self, nombre: str) -> int:
        with self._candado:
            return self._valores[nombre]


CONTADORES = Contadores()
_FASE: ContextVar[str] = ContextVar("fase", default="general")


@contextmanager
def en_fase(nombre: str) -> Iterator[None]:
    marca = _FASE.set(nombre)
    try:
        yield
    finally:
        _FASE.reset(marca)


def fase_actual() -> str:
    return _FASE.get()


def resumen_p1(conteos: Mapping[str, int], duracion_s: float) -> dict:
    return {**conteos, "duracion_s": round(duracion_s, 3)}


def resumen_p2(fases: Mapping[str, Mapping[str, int]], duracion_s: float, llamadas_ia: int) -> dict:
    a, p, c = fases["analisis"], fases["pendientes"], fases["conciliacion"]
    return {
        "analizados": a.get("atendidas", 0),
        "radicados": a.get("radicadas", 0) + p.get("radicadas", 0),
        "enviados_formulario": a.get("al_formulario", 0) + p.get("al_formulario", 0),
        "aplazados": a.get("aplazadas", 0) + p.get("siguen_aplazadas", 0),
        "conciliados": c.get("conciliadas", 0),
        "sin_conciliar": c.get("sin_conciliar", 0),
        "errores": sum(f.get("errores", 0) for f in fases.values()),
        "fases_interrumpidas": sum(f.get("fase_interrumpida", 0) for f in fases.values()),
        "llamadas_ia": llamadas_ia,
        "duracion_s": round(duracion_s, 3),
        "fases": {nombre: dict(f) for nombre, f in fases.items()},
    }


def registrar_resumen_p1(log: logging.Logger, conteos: Mapping[str, int], duracion_s: float) -> dict:
    resumen = resumen_p1(conteos, duracion_s)
    _registrar(log, EVENTO_RESUMEN_P1, "resumen de la corrida P1", resumen)
    _alerta_si(log, conteos.get("detenida_por_fallas", 0), ALERTA_P1_DETENIDA, "corrida P1 detenida por fallas")
    _alerta_si(log, conteos.get("sin_tiempo", 0), ALERTA_P1_SIN_TIEMPO, "corrida P1 sin tiempo para más mensajes")
    _alerta_si(log, conteos.get("revision", 0), ALERTA_P1_REVISION, "mensajes a revisión humana cantidad=%d",
               conteos.get("revision", 0))
    return resumen


def registrar_resumen_p2(log: logging.Logger, fases: Mapping[str, Mapping[str, int]], duracion_s: float,
                         llamadas_ia: int) -> dict:
    resumen = resumen_p2(fases, duracion_s, llamadas_ia)
    _registrar(log, EVENTO_RESUMEN_P2, "resumen de la corrida P2", resumen)
    detenidas = [n for n, f in fases.items() if f.get("detenida_por_fallas")]
    sin_tiempo = [n for n, f in fases.items() if f.get("sin_tiempo")]
    _alerta_si(log, detenidas, ALERTA_P2_DETENIDA, "corrida P2 detenida por fallas fases=%s", ",".join(detenidas))
    _alerta_si(log, sin_tiempo, ALERTA_P2_SIN_TIEMPO, "corrida P2 sin tiempo para más casos fases=%s",
               ",".join(sin_tiempo))
    _alerta_si(log, fases["conciliacion"].get("deshabilitada", 0), ALERTA_CONCILIACION_DESHABILITADA,
               "conciliación deshabilitada")
    return resumen


def nivel(codigo: str) -> int:
    return logging.getLevelName(CATALOGO[codigo].severidad)


def _registrar(log: logging.Logger, evento: str, mensaje: str, resumen: dict) -> None:
    log.log(nivel(evento), mensaje, extra={"evento": evento, "resumen": resumen})


def _alerta_si(log: logging.Logger, condicion: object, codigo: str, mensaje: str, *args: object) -> None:
    if condicion:
        log.log(nivel(codigo), mensaje, *args, extra={"alerta": codigo})
