# Operación

Cómo se opera el sistema en cada ambiente. Los identificadores y documentos de los ejemplos son ficticios.

## Cómo opera

Un Cloud Run Service siempre encendido ([`despliegue.md`](despliegue.md#cloud-run-service)) con dos tareas periódicas, cada una en exclusión entre instancias por su candado ([`servicio.md`](servicio.md#flujo-del-buzón)), y la API.

| Tarea | Hace | Se retoma así |
|---|---|---|
| P1 | Reclama los mensajes del buzón, los valida y los lee, y deja cada solicitud en la cola de análisis ([`arquitectura.md`](arquitectura.md#cola-de-análisis)) | Un reclamo sin cierre vence y otra vuelta lo retoma; si la solicitud ya estaba registrada, se reanuda sin crear otra (`reanudadas`). Al apagarse, el servicio devuelve al buzón los correos que estaba leyendo. Lo que no se leyó por tiempo se relee en vueltas posteriores, hasta `RAD_MAX_INTENTOS_LECTURA` intentos y `RAD_LOTE_RELECTURA` solicitudes por vuelta, y solo si la vuelta no se cortó por fallas; lo que deja texto nuevo vuelve a la cola |
| P2 | Analiza las solicitudes de la cola, decide la ruta, radica o envía al formulario, atiende los pendientes y concilia | Cada caso se reclama por versión. Radicaciones aplazadas o por verificar, adjuntos sin confirmar y formularios sin envío se retoman en la fase `pendientes`, cada `RAD_PENDIENTES_INTERVALO_S`. Sin información nueva no se vuelve a llamar a la IA |

**Ruta de cada caso.** Un caso se radica por API solo si no tiene ningún motivo de revisión ([lista](arquitectura.md#motivos-de-revisión)); entre ellos, que la confianza ajustada o la de la IA quede por debajo de `umbral_confianza`. Solo Medicina Laboral tiene ruta de radicación por API ([`integracion_sgdea.md`](integracion_sgdea.md#31-radicación)). El resto va al formulario de validación de SGDEA (estados `enviada_formulario` o `esperando_documento`), donde una persona radica; el sistema no espera respuesta y concilia después con el radicado final. Un caso enviado al formulario no se radica por API.

**Parámetros que cambian la ruta sin desplegar** ([sección](#parámetros-de-negocio)): `umbral_confianza` y `asignacion_automatica_activa`. Con esta última en `false`, todo caso va al formulario con el motivo `asignacion_automatica_desactivada`. Los interruptores `automatico`, `radicar` y `mover` arrancan apagados: sin ellos ningún caso se radica sin revisión, no se crea ningún radicado y no se mueven correos. Los enciende una persona autorizada ([`servicio.md`](servicio.md#interruptores)).

**Intervención de una persona.** Corrige en el formulario de validación de SGDEA; el sistema compara después lo sugerido con lo radicado (acierto por campo, [`arquitectura.md`](arquitectura.md#conciliación)). Desde la pantalla de operación del servicio o desde otro sistema con la API, la persona también consulta el caso, lo reprocesa, lo cierra sin radicar o lo radica con los datos que corrigió, incluso si la IA indicó que no corresponde ([`servicio.md`](servicio.md#casos-del-flujo)).

## Estados que requieren atención

| Estado o situación | Qué hacer |
|---|---|
| Mensaje con `RAD:REVISION:<motivo>` en el buzón | Lo marcó el sistema: `reclamos_agotados` (5 reclamos sin cierre), `reintentos_agotados` (más de `RAD_CORREO_MAX_REINTENTOS` aplazamientos por fallas transitorias), `mime_demasiado_profundo` o el tipo de error del caso. El sistema no lo vuelve a tomar; revisar la causa y, para reprocesarlo, quitarle las categorías `RAD:` (queda pendiente y su solicitud, si ya se registró, se reanuda) |
| Caso `aplazada` | Se retoma solo en `pendientes`. Si persiste con `RAD-SGDEA-CONFIGURACION`, corregir la configuración indicada |
| Radicación por verificar | Se busca el radicado por la referencia de la solicitud y solo se reenvía cuando se comprueba que no se creó ([`arquitectura.md`](arquitectura.md#radicación-sin-duplicados)). Con varios radicados de la misma solicitud, el caso va al formulario con advertencia (`RAD-RADICACION-AMBIGUA`) y el radicador comprueba en SGDEA antes de radicar |
| Caso `esperando_documento` | El radicador pide el documento a la persona; al llegar como complemento, P1 deja lectura nueva y P2 reevalúa |
| Caso `propuesta` | Reclasificación de PQRD (solo con `pqrd` en `RAD_FLUJOS_ACTIVOS`): el radicador la aprueba o la rechaza en SGDEA con la propuesta a la vista. El sistema no hace nada más ([`arquitectura.md`](arquitectura.md#reclasificaciones-de-pqrd)) |
| Caso que no corresponde a Medicina Laboral (motivo `no_corresponde_al_area`) | Lo decide una persona. Si confirma que no corresponde: «Cerrar sin radicar» en la pantalla, `POST /v1/casos/{id}/cerrar-sin-radicar` con el motivo ([`servicio.md`](servicio.md#cerrar-sin-radicar)) o `cli cerrar-sin-radicar SOLICITUD --por USUARIO` (opcional `--categoria`, del catálogo `no_corresponde`); queda `cerrada_sin_radicar`, no se envía nada a SGDEA ni se concilia, y un correo nuevo del mismo hilo entra como solicitud nueva con el motivo `hilo_cerrado_sin_radicar`. Si decide radicarlo: «Radicar» en la pantalla o `POST /v1/casos/{id}/radicar`, eligiendo el tipo de solicitud ([`servicio.md`](servicio.md#radicar-lo-confirmado)) |
| Caso `error` | Error propio del caso (`RAD-P2-ERROR-CASO`): revisar `exception`; se reevalúa con lectura nueva |
| Motivo `ia_no_disponible` | La IA no respondió; la causa está en el evento de auditoría `falla_ia`. En el servicio, con la IA caída el caso queda en la cola y se reintenta solo; el motivo aparece si falla solo ese caso. `cli probar-ia` hace una consulta de prueba a la IA configurada |
| Casos `sin_conciliar` | Buscar el radicado en SGDEA ([`RAD-SIN-CONCILIAR`](#catálogo-de-eventos-y-alertas)) |
| Motivo `anexo_original_no_disponible` | El mensaje ya no está en el buzón o su anexo no coincide con la huella registrada (si cambió al releerlo, alerta `RAD-P1-ORIGINAL-ALTERADO`): el caso no se radica sin él. Restituir el mensaje en el buzón y reprocesar, o pedir el documento a quien lo envió |
| Anexos en cuarentena o bloqueados | Ver [Cuarentena](seguridad.md#cuarentena-cómo-lo-ve-el-radicador) |

## Registros

El servicio escribe una línea JSON por registro; Cloud Logging la recibe como `jsonPayload` y un sumidero la guarda en el bucket de registros ([Registros en el bucket](#registros-en-el-bucket)). Los controles de enmascarado están en [`seguridad.md`](seguridad.md#7-datos-personales).

| Campo | Contenido |
|---|---|
| `severity` | `DEBUG`, `INFO`, `WARNING`, `ERROR` o `CRITICAL` |
| `message` | Texto con datos personales enmascarados: `[correo]`, `[documento]`, `[nit]`, `[celular]`, `[telefono]`, `[direccion]`, `[nombre]`, `[fecha]`, `[diagnostico]`, `[numero]` (número largo), `[bytes]` y `[objeto]`; un secreto se reemplaza por `[secreto]`. En campos adicionales, el valor de una clave sensible se reemplaza por `[oculto]` y el de una clave de secreto por `[secreto]` |
| `time` | Momento UTC |
| `logger` | Módulo que emite el registro |
| `logging.googleapis.com/sourceLocation` | Archivo, línea y función de origen |
| `job` | `p1` o `p2`: la tarea (recepción o análisis) o la etapa ejecutada por separado |
| `corrida_id` | Identificador de la corrida (`p1_…`, `p2_…`); agrupa todos los registros de una ejecución |
| `evento` | Código estable del catálogo, cuando el registro lo tiene |
| `alerta` | Mismo código que `evento` cuando el registro requiere atención |
| `solicitud_id` | Solicitud (y su caso) a la que se refiere el registro, cuando aplica |
| `resultado` | Resultado de la etapa (por ejemplo `radicado`, `leido`, el motivo de una revisión o el código de un error) |
| `anexo_id` · `metodo` · `paginas` | En la lectura de cada anexo: el anexo, cómo se leyó y cuántas páginas |
| `exception` | Traza enmascarada, en errores |
| `stack` | Pila de llamadas enmascarada, cuando el registro la incluye |

El enmascarado se aplica al mensaje, a los campos adicionales y a las trazas antes de escribir. Es heurístico y conservador: ante la duda enmascara, por lo que un número que no es dato personal también puede aparecer como `[numero]`.

## Resumen por corrida

Al terminar, cada corrida que trabaja escribe un registro `INFO` con `evento` y el objeto `resumen`. Una ejecución que encuentra el candado tomado (`RAD-P1-OMITIDA`, `RAD-P2-OMITIDA`) o que falla al arrancar (`RAD-P1-CORRIDA-FALLIDA`, `RAD-P2-CORRIDA-FALLIDA`) no escribe resumen.

**P1 · `RAD-P1-RESUMEN`**

| Campo | Significado |
|---|---|
| `recibidas` | Mensajes atendidos con desenlace de ingreso |
| `nuevas` · `complementos` · `duplicadas` · `complementos_radicado` | Tipo de ingreso |
| `reanudadas` | Mensajes con solicitud ya registrada en una corrida anterior |
| `leidas` | Solicitudes leídas y dejadas en la cola de análisis |
| `releidas` | Solicitudes de corridas anteriores en las que se volvió a leer lo que no se leyó por tiempo ([`arquitectura.md`](arquitectura.md#lectura)); las que dejan texto nuevo vuelven a la cola de análisis |
| `aplazadas` | Mensajes devueltos por falla transitoria para la siguiente corrida |
| `revision` | Mensajes marcados para revisión humana |
| `omitidas` | Mensajes reclamados por otro proceso o que ya no existen |
| `errores` | Fallas al listar, reclamar o marcar mensajes, o al releer una solicitud |
| `sin_tiempo` · `detenida_por_fallas` | 1 si la corrida se cortó por tiempo o por fallas seguidas (con el corte no se relee nada en esa corrida) |
| `duracion_s` | Duración de la corrida |

**P2 · `RAD-P2-RESUMEN`**

| Campo | Significado |
|---|---|
| `analizados` | Solicitudes atendidas en el análisis |
| `radicados` | Radicados por API (análisis y pendientes) |
| `enviados_formulario` | Enviados al formulario de validación de SGDEA (análisis y pendientes) |
| `aplazados` | Casos con la radicación aplazada para la siguiente corrida |
| `conciliados` · `sin_conciliar` | Resultado de la conciliación |
| `errores` | Casos no atendidos y fases interrumpidas |
| `fases_interrumpidas` | Fases que no pudieron listar o recorrer sus casos |
| `llamadas_ia` | Llamadas hechas al proveedor de IA, incluidos los reintentos |
| `duracion_s` | Duración de la corrida |
| `fases` | Contadores detallados de `analisis`, `pendientes` y `conciliacion`. En `analisis`, `propuestas` cuenta las reclasificaciones de PQRD analizadas, y `cerradas`, los casos cerrados sin radicar que recibieron lectura nueva y no se reevaluaron |

Una fase interrumpida (por ejemplo, BigQuery no responde al listar) no impide las demás fases de la corrida.

## Códigos de salida

| Código | Servicio | Etapa ejecutada por separado (`RAD_JOB=p1` o `p2`) |
|---|---|---|
| `0` | Apagado ordenado (`SIGTERM`) | Corrida terminada, o ejecución omitida por el candado |
| `1` | No arranca: configuración incompleta o inválida (`el servicio no arranca`) | Falla al arrancar (`RAD-P1-CORRIDA-FALLIDA` o `RAD-P2-CORRIDA-FALLIDA`), o corrida con errores sin nada atendido |
| `2` | `RAD_JOB` distinto de `p1`, `p2` y `servicio`, o `RAD_AMBIENTE` vacía (punto de entrada de la imagen) | Igual |

## Línea de comandos

`python -m radicacion.app.cli <comando>`. En Google Cloud se ejecuta con la misma imagen, la cuenta y la configuración del servicio, como una ejecución de operación aparte (`python -m radicacion.app.cli <comando> ...`). Las operaciones de las personas sobre los casos van por la API o la pantalla de operación ([`servicio.md`](servicio.md#casos-del-flujo)).

| Comando | Para qué | Detalle |
|---|---|---|
| `procesar [CARPETA]` | Corre P1 y luego P2 en el mismo proceso sobre los mensajes de una carpeta (por defecto, `RAD_DIR_ENTRADA`) | [`README.md`](../README.md#correrlo-localmente) |
| `estado SOLICITUD` | Muestra el caso completo | — |
| `bandeja` | Lista los casos enviados al formulario de validación local | — |
| `conciliar` | Simula la radicación del radicador en local y concilia | [`arquitectura.md`](arquitectura.md#conciliación) |
| `cerrar-sin-radicar SOLICITUD --por USUARIO [--categoria CATEGORIA]` | Cierra un caso que el radicador confirmó que no corresponde a Medicina Laboral | [Estados que requieren atención](#estados-que-requieren-atención) |
| `auditoria [--solicitud ID] [--desde FECHA --hasta FECHA] [--resguardo [DATASET] --instantanea FECHA]` | Verifica la integridad del historial de decisiones | [Auditoría de un caso](#auditoría-de-un-caso) |
| `recalcular-huellas` | Recalcula la huella del documento de los casos con conciliación pendiente tras cambiar `RAD_LLAVE_SEUDONIMO` | [`modelo_datos.md`](modelo_datos.md#casos) |
| `probar-ia` | Hace una consulta ficticia a la IA configurada y dice si funciona | [`configuracion.md`](configuracion.md#ia-en-vertex-ai) |
| `cargar-ejemplos --desde FECHA --hasta FECHA` | Carga el índice de radicados históricos para la clasificación | [Índice de ejemplos](#índice-de-ejemplos-de-clasificación) |
| `cargar-reclasificaciones --desde FECHA --hasta FECHA` | Carga el índice de reclasificaciones de PQRD ya decididas | [Reclasificaciones decididas](#reclasificaciones-decididas) |
| `evaluar` | Evalúa clasificación, campos y decisión automática | [Evaluación de calidad](#evaluación-de-calidad) |
| `evaluar-ocr` | Banco de pruebas del OCR | [Banco de pruebas del OCR](#banco-de-pruebas-del-ocr) |
| `evaluar-disposicion` | Banco de la lectura por posición | [Banco de disposición del OCR](#banco-de-disposición-del-ocr) |
| `evaluar-campos` | Banco de campos de radicación, de punta a punta | [Banco de campos de radicación](#banco-de-campos-de-radicación) |
| `evaluar-reales --casos CARPETA` | Evaluación con casos reales contra su radicado final | [Evaluación con casos reales](#evaluación-con-casos-reales) |

Fechas en formato `AAAA-MM-DD`.

## Catálogo de eventos y alertas

Definido en `radicacion/transversal/observabilidad.py` (`CATALOGO`); `RAD-P1-ORIGINAL-ALTERADO` lo emite la lectura de P1 (`radicacion/p1_recepcion/lectura.py`) y `RAD-SERVICIO-ENTREGA-AGOTADA`, el servicio (`radicacion/servicio/entregas.py`). Los códigos son estables.

| Código | Etapa | Severidad | Significado | Acción |
|---|---|---|---|---|
| `RAD-P1-RESUMEN` | P1 | INFO | Resumen de la corrida | — |
| `RAD-P2-RESUMEN` | P2 | INFO | Resumen de la corrida | — |
| `RAD-P1-CORRIDA-FALLIDA` | P1 | CRITICAL | La corrida terminó antes de procesar (configuración incompleta o servicio no disponible al arrancar) | Revisar `exception`; con `ConfiguracionIncompleta`, completar la variable indicada |
| `RAD-P1-FUENTE` | P1 | ERROR | Se interrumpió el listado del buzón | Revisar credenciales y permisos de Microsoft Graph y la salida a internet |
| `RAD-P1-CIERRE` | P1 | ERROR | No se pudo escribir el desenlace de un mensaje | Ninguna inmediata: el reclamo vence a los 30 minutos y otra corrida lo retoma; si se repite, revisar permisos sobre el buzón |
| `RAD-P1-PRESUPUESTO-EXCEDIDO` | P1 | WARNING | Un mensaje tardó más que el tiempo reservado | Si se repite, aumentar `RAD_PRESUPUESTO_SOLICITUD_S` o revisar el tamaño de los anexos |
| `RAD-P1-DETENIDA` | P1 | ERROR | Fallas transitorias seguidas detuvieron la corrida | Revisar Microsoft Graph y BigQuery |
| `RAD-P1-SIN-TIEMPO` | P1 | WARNING | Quedaron mensajes sin reclamar, o solicitudes sin releer, por tiempo | Si se repite, aumentar `RAD_CASOS_A_LA_VEZ` o, en una etapa ejecutada por separado, `RAD_TIMEOUT_CORRIDA_S` |
| `RAD-P1-CANDADO-PERDIDO` | P1 | WARNING | La corrida perdió el candado de exclusión y dejó de tomar trabajo | Si se repite, aumentar `RAD_CANDADO_CORRIDA_S` |
| `RAD-P1-OMITIDA` | P1 | INFO | Una etapa ejecutada por separado encontró el candado tomado (el servicio tiene el turno) y terminó sin trabajar | Ninguna; para operar a mano, detener antes el servicio |
| `RAD-P1-REVISION` | P1 | WARNING | Mensajes marcados para revisión humana | Atender la categoría de revisión en el buzón |
| `RAD-P1-ORIGINAL-ALTERADO` | P1 | ERROR | El original que devuelve el buzón no coincide con el sha256 registrado al recibirlo: no se lee (campos `solicitud_id`, `anexo_id`) | Incidente de seguridad: revisar quién modificó el mensaje en el buzón. El caso no se radica sin ese anexo: va a una persona |
| `RAD-P2-CORRIDA-FALLIDA` | P2 | CRITICAL | La corrida terminó antes de procesar | Revisar `exception`; con `ConfiguracionIncompleta`, completar la variable indicada |
| `RAD-P2-FASE-INTERRUMPIDA` | P2 | ERROR | Una fase no pudo listar o recorrer sus casos (campo `fase`); las demás siguen | Revisar BigQuery; los casos quedan para la siguiente corrida |
| `RAD-P2-ERROR` | P2 | ERROR | Un caso no se pudo atender en el análisis o en los pendientes | Ninguna inmediata; si se repite para el mismo caso, revisarlo |
| `RAD-P2-ERROR-CASO` | P2 | ERROR | Error propio del caso: queda en estado `error` | Revisar el caso; se reevalúa con lectura nueva |
| `RAD-FORMULARIO-NO-ENVIADO` | P2 | WARNING | Falló el envío al formulario de validación de SGDEA | Ninguna inmediata: se reintenta en los pendientes; si se repite, revisar el servicio |
| `RAD-FORMULARIO-AGOTADO` | P2 | ERROR | El envío al formulario falló `RAD_FORMULARIO_MAX_INTENTOS` veces: no se reintenta | Revisar el servicio del formulario; el caso se vuelve a enviar si llega lectura nueva |
| `RAD-FORMULARIO-NO-CONFIGURADO` | P2 | WARNING | No hay ruta del formulario de validación: los casos para el formulario quedan con el envío pendiente (una alerta por corrida) | Configurar `rutas.formulario_validacion` en `radicacion/campos/catalogos/sgdea.yaml`; los pendientes se envían solos |
| `RAD-SGDEA-CONFIGURACION` | P2 | ERROR | SGDEA rechaza la configuración: credenciales del token, rutas o permisos de los adjuntos, la reserva o la carga de soportes (URL firmada rechazada, reserva distinta de lo pedido), o canal, usuario creador o códigos de la radicación | Corregir las credenciales (`RAD_SGDEA_*`), `RAD_SGDEA_USUARIO_CREADOR` o `radicacion/campos/catalogos/sgdea.yaml` (rutas, canal por trámite y códigos) |
| `RAD-RADICACION-AMBIGUA` | P2 | WARNING | Radicación sin confirmar enviada al formulario con advertencia de posible duplicado | El radicador verifica en SGDEA antes de radicar |
| `RAD-ADJUNTOS-INCOMPLETOS` | P2 | ERROR | Adjuntos de un radicado sin confirmar tras `RAD_SGDEA_MAX_INTENTOS_ADJUNTOS` intentos. Con severidad WARNING: anexos retenidos sin subir, porque el radicado se asoció por claves naturales (sin la marca de la solicitud; en la conciliación o al llegar un complemento) o porque un complemento trae el documento de otra persona (observación `complemento_de_otra_persona`) | Cargar en SGDEA los anexos faltantes; con anexos retenidos, confirmar primero la asociación del radicado o la identidad del complemento |
| `RAD-CONCILIACION-CONSULTA` | P2 | WARNING | La consulta de radicados no respondió. Con severidad ERROR: el caso no se pudo atender en la conciliación | Ninguna inmediata: se reintenta con espera; si se repite, revisar las consultas de SGDEA |
| `RAD-SIN-CONCILIAR` | P2 | ERROR | Venció el plazo de conciliación sin radicado final | Buscar el radicado en SGDEA; revisar `dias_maximos_conciliacion` |
| `RAD-P2-DETENIDA` | P2 | ERROR | Fallas transitorias seguidas detuvieron una fase | Revisar la IA, SGDEA y BigQuery |
| `RAD-P2-SIN-TIEMPO` | P2 | WARNING | Quedaron casos sin atender por tiempo | Si se repite, revisar los lotes o, en una etapa ejecutada por separado, `RAD_TIMEOUT_CORRIDA_S` |
| `RAD-IA-MODELO-NO-DISPONIBLE` | P2 (y la segunda lectura de P1) | CRITICAL | Vertex AI responde que el modelo de `RAD_MODELO_IA` no existe en la región (retirado o mal escrito); sin IA los casos van al formulario | Cambiar `RAD_MODELO_IA` a un modelo vigente en la ubicación de la IA (`RAD_UBICACION_IA` o `RAD_REGION_GCP`) y volver a desplegar |
| `RAD-P2-CANDADO-PERDIDO` | P2 | WARNING | La corrida perdió el candado de exclusión y dejó de tomar trabajo | Si se repite, aumentar `RAD_CANDADO_CORRIDA_S` |
| `RAD-P2-OMITIDA` | P2 | INFO | Una etapa ejecutada por separado encontró el candado tomado (el servicio tiene el turno) y terminó sin trabajar | Ninguna; para operar a mano, detener antes el servicio |
| `RAD-CONCILIACION-DESHABILITADA` | P2 | WARNING | No hay consultas de radicados configuradas | Configurar `rutas.consultar_radicado` y `rutas.buscar_radicados` en `radicacion/campos/catalogos/sgdea.yaml` |
| `RAD-SERVICIO-ENTREGA-AGOTADA` | Servicio | ERROR | La entrega de un resultado falló 12 veces y no se reintenta | Revisar el destino; el resultado sigue disponible para consulta |
| `RAD-SERVICIO-CICLO` | Servicio | ERROR | Una tarea del flujo (recepción o análisis) falló en una vuelta o al consultar su candado; sigue sola en la vuelta siguiente y queda en la auditoría (`servicio.flujo`, `tarea_interrumpida`) | Revisar el campo `exception`; si se repite, la disponibilidad de BigQuery, Microsoft Graph y SGDEA |


## Consultas en Cloud Logging

Reemplazar `SERVICIO` por el nombre del Cloud Run Service del ambiente.

```text
# Resúmenes de P2
resource.type="cloud_run_revision" AND resource.labels.service_name="SERVICIO" AND jsonPayload.evento="RAD-P2-RESUMEN"

# Todas las alertas del servicio
resource.type="cloud_run_revision" AND resource.labels.service_name="SERVICIO" AND jsonPayload.alerta:*

# Todo lo de un turno de una tarea
resource.type="cloud_run_revision" AND jsonPayload.corrida_id="p2_0123456789abcdef"

# Historia de un caso en los registros
resource.type="cloud_run_revision" AND jsonPayload.solicitud_id="sol_0123456789abcdef"
```

### Registros en el bucket

El sumidero de Cloud Logging guarda los registros del servicio en el bucket de registros (`<bucket de registros>`), en archivos JSON por hora: `run.googleapis.com/stdout/AAAA/MM/DD/HH:00:00_HH:59:59_S0.json`. Cada línea es una entrada de Cloud Logging con el registro del servicio en `jsonPayload`. La retención propuesta es de 400 días ([`despliegue.md`](despliegue.md#registros-del-servicio)).

Cada etapa del caso deja una línea con `solicitud_id`, `evento` (etapa y acción, por ejemplo `p1.registro.registrada`, `p1.lectura.anexo`, `p2.sugerencia.recibida`, `p2.validacion.validada`, `p2.asignacion.asignada`, `p2.radicacion.radicada`) y `resultado`; la lectura de cada anexo agrega `anexo_id`, `metodo` (`nativo`, `ocr`, `vision`) y `paginas`. Sin datos personales: el detalle de cada decisión está en la auditoría.

**Con BigQuery, como tabla externa:**

```sql
CREATE OR REPLACE EXTERNAL TABLE `PROYECTO.DATASET_OPERACION.registros_servicio`
OPTIONS (format = 'NEWLINE_DELIMITED_JSON', uris = ['gs://BUCKET_REGISTROS/run.googleapis.com/stdout/*'],
         ignore_unknown_values = TRUE);

SELECT timestamp, JSON_VALUE(jsonPayload.evento) AS evento, JSON_VALUE(jsonPayload.resultado) AS resultado
FROM `PROYECTO.DATASET_OPERACION.registros_servicio`
WHERE JSON_VALUE(jsonPayload.solicitud_id) = 'sol_0123456789abcdef'
ORDER BY timestamp;
```

La tabla externa se crea en un dataset de operación, no en el de la base de conocimiento, y con la detección del esquema de BigQuery (`jsonPayload` como `JSON` si se define el esquema a mano).

**Por descarga:**

```bash
gcloud storage cp -r "gs://BUCKET_REGISTROS/run.googleapis.com/stdout/2026/12/21/" ./registros/
grep -h '"solicitud_id": "sol_0123456789abcdef"' registros/*.json
```

## Auditoría de un caso

El historial de decisiones está en `eventos_auditoria` ([`modelo_datos.md`](modelo_datos.md#eventos_auditoria)); la tabla exige filtro de partición.

```sql
SELECT momento, etapa, accion, actor, detalle
FROM `PROYECTO.DATASET.eventos_auditoria`
WHERE fecha_evento >= DATE_SUB(CURRENT_DATE(), INTERVAL 30 DAY) AND solicitud_id = 'sol_0123456789abcdef'
ORDER BY momento;
```

Etapas en el orden en que ocurren: `p1.registro`, `p1.seguridad`, `p1.lectura`, `p2.recuperacion`, `p2.sugerencia` (`recibida`, `falla_ia`, `descartada_formato`, `ejemplos_recuperados`…), `p2.validacion`, `p2.verificacion` (registros públicos), `p2.duplicados` (`formulario_web_consultado`, `formulario_web_no_disponible`, `formulario_web_sin_consultar`), `p2.reclasificacion` (`pertinencia`, `propuesta`, `propuesta_con_radicado_por_correo`), `p2.confianza` (la acción es la ruta, `automatica` o `radicador`, con el umbral y los motivos), `p2.asignacion`, `p2.radicacion` (`radicado_recibido`, `radicada`, `complemento_registrado`…), `p2.radicador` (`enviado_formulario`, `falla_envio_formulario`, `cerrada_sin_radicar`), `p2.analisis` (`reevaluacion_omitida`, `error_del_caso`, `caso_reclamado_por_otro`…) y `p2.conciliacion` (`conciliada`, `no_conciliada`, `sin_conciliar`).

La integridad del historial se verifica con `python -m radicacion.app.cli auditoria`: sin opciones recorre los últimos 30 días (en el ambiente local, toda la cadena); `--solicitud ID` verifica una solicitud y `--desde` y `--hasta` (AAAA-MM-DD) un rango. El informe lista los eventos alterados, los repetidos (copias exactas, que se cuentan una sola vez) y los guardados en una fecha distinta de la suya. `--resguardo [DATASET] --instantanea AAAA-MM-DD` compara además con la instantánea de ese día y lista los eventos que ya no están. Sale con código 1 si encuentra una alteración, un evento fuera de fecha o un faltante. Detección y recuperación en [`despliegue.md`](despliegue.md#protección-de-la-auditoría).

## Métricas basadas en logs

| Métrica | Tipo | Filtro | Valor / etiquetas |
|---|---|---|---|
| `rad_alertas` | Contador | `resource.type="cloud_run_revision" AND jsonPayload.alerta:*` | Etiquetas: `alerta` = `EXTRACT(jsonPayload.alerta)`, `job` = `EXTRACT(jsonPayload.job)` |
| `rad_p1_recibidas` | Distribución | `resource.type="cloud_run_revision" AND jsonPayload.evento="RAD-P1-RESUMEN"` | `EXTRACT(jsonPayload.resumen.recibidas)` |
| `rad_p1_duracion_s` | Distribución | `… jsonPayload.evento="RAD-P1-RESUMEN"` | `EXTRACT(jsonPayload.resumen.duracion_s)` |
| `rad_p2_radicados` | Distribución | `resource.type="cloud_run_revision" AND jsonPayload.evento="RAD-P2-RESUMEN"` | `EXTRACT(jsonPayload.resumen.radicados)` |
| `rad_p2_enviados_formulario` | Distribución | `… jsonPayload.evento="RAD-P2-RESUMEN"` | `EXTRACT(jsonPayload.resumen.enviados_formulario)` |
| `rad_p2_llamadas_ia` | Distribución | `… jsonPayload.evento="RAD-P2-RESUMEN"` | `EXTRACT(jsonPayload.resumen.llamadas_ia)` |
| `rad_p2_duracion_s` | Distribución | `… jsonPayload.evento="RAD-P2-RESUMEN"` | `EXTRACT(jsonPayload.resumen.duracion_s)` |
| `rad_resumenes` | Contador | `resource.type="cloud_run_revision" AND jsonPayload.evento=~"^RAD-P[12]-RESUMEN$"` | Etiqueta: `job` = `EXTRACT(jsonPayload.job)` |

Ejemplo de creación:

```bash
gcloud logging metrics create rad_alertas \
  --description="Alertas de radicación por código" \
  --log-filter='resource.type="cloud_run_revision" AND jsonPayload.alerta:*'
# Agregar las etiquetas alerta y job desde la consola o con --config-from-file
```

Estas métricas y las alertas de la sección siguiente se crean en el proyecto desde la consola o con `gcloud`; solo la métrica y la alerta de auditoría modificada las crea Terraform (variable `alerta_auditoria`).

La tasa de radicación automática de un periodo es `suma(rad_p2_radicados) / (suma(rad_p2_radicados) + suma(rad_p2_enviados_formulario))`.

## Alertas sugeridas en Cloud Monitoring

| Alerta | Tipo | Condición | Notificar |
|---|---|---|---|
| Servicio que no arranca | Basada en logs | `resource.type="cloud_run_revision" AND severity=CRITICAL AND jsonPayload.message:"el servicio no arranca"` | Inmediato |
| Sin instancia | Métrica | `run.googleapis.com/container/instance_count` del servicio en 0 durante 5 min | Inmediato |
| Tarea del flujo con fallas | Métrica | `rad_alertas` con `alerta="RAD-SERVICIO-CICLO"` ≥ 3 en 15 min | Inmediato |
| Sonda de vida fallida | Basada en logs | Reinicios de la instancia por la sonda de `/salud` en los registros de Cloud Run | Inmediato |
| SGDEA rechaza la configuración | Basada en logs | `jsonPayload.alerta="RAD-SGDEA-CONFIGURACION"` | Inmediato |
| Modelo de IA no disponible | Basada en logs | `jsonPayload.alerta="RAD-IA-MODELO-NO-DISPONIBLE"` | Inmediato |
| Fase de P2 interrumpida | Métrica | `rad_alertas` con `alerta="RAD-P2-FASE-INTERRUMPIDA"` ≥ 3 en 30 min | Inmediato |
| Corrida detenida por fallas | Basada en logs | `jsonPayload.alerta=("RAD-P1-DETENIDA" OR "RAD-P2-DETENIDA")` | Inmediato |
| Casos sin conciliar | Métrica | `rad_alertas` con `alerta="RAD-SIN-CONCILIAR"` > 0 en 24 h | Diario |
| Adjuntos incompletos | Métrica | `rad_alertas` con `alerta="RAD-ADJUNTOS-INCOMPLETOS"` > 0 en 24 h | Diario |
| Errores de casos | Métrica | `rad_alertas` con `alerta=("RAD-P2-ERROR" OR "RAD-P2-ERROR-CASO")` ≥ 5 en 1 h | Horario |
| Formulario no disponible | Métrica | `rad_alertas` con `alerta="RAD-FORMULARIO-NO-ENVIADO"` ≥ 5 en 1 h | Horario |
| Envíos al formulario agotados | Métrica | `rad_alertas` con `alerta="RAD-FORMULARIO-AGOTADO"` > 0 en 24 h | Diario |
| Buzón no disponible | Métrica | `rad_alertas` con `alerta="RAD-P1-FUENTE"` ≥ 3 en 1 h | Horario |
| Retraso acumulado | Métrica | `rad_alertas` con `alerta=("RAD-P1-SIN-TIEMPO" OR "RAD-P2-SIN-TIEMPO")` ≥ 3 en 1 h | Horario |
| Auditoría modificada | Basada en logs | `RAD-AUDITORIA-MODIFICADA`: cualquier cambio en `eventos_auditoria` distinto de la inserción del servicio; filtro y recuperación en [`despliegue.md`](despliegue.md#protección-de-la-auditoría) | Inmediato |
| Uso de IA fuera de lo esperado | Métrica | suma de `rad_p2_llamadas_ia` en 24 h mayor que el doble del promedio de los últimos 7 días | Diario |

Filtro listo para una alerta basada en logs de severidad alta:

```text
resource.type="cloud_run_revision" AND resource.labels.service_name="SERVICIO" AND jsonPayload.alerta:* AND severity>=ERROR
```

## Parámetros de negocio

Se ajustan sin desplegar: el servicio los relee cada 30 segundos y descarta los valores fuera de rango. Nombres, rangos, valores por defecto y vigencia en [`configuracion.md`](configuracion.md#parámetros-de-negocio).

- **GCP:** cada cambio es una fila nueva en `parametros_negocio`, con usuario y motivo:

  ```sql
  INSERT INTO `PROYECTO.DATASET.parametros_negocio` (nombre, valor, vigente_desde, usuario, motivo)
  VALUES ('umbral_confianza', JSON '0.92', CURRENT_TIMESTAMP(), 'usuario@entidad', 'ajuste según evaluación');
  ```

- **Local:** `.datos/parametros.json`, por ejemplo `{"umbral_confianza": 0.92}`.

`asignacion_automatica_activa` es el interruptor de la radicación por API: en `false` (`JSON 'false'` en la tabla) todo caso nuevo va al formulario con el motivo `asignacion_automatica_desactivada`; los casos ya decididos siguen su curso. El efecto de un cambio se observa en `rad_p2_radicados` y `rad_p2_enviados_formulario`. Antes de bajar el umbral, correr la evaluación y revisar la curva de umbral.

## Índice de ejemplos de clasificación

Radicados históricos de SGDEA, seudonimizados, que orientan la clasificación ([`arquitectura.md`](arquitectura.md#base-de-conocimiento)). Se carga con `cli cargar-ejemplos`, que lee la réplica de SGDEA en BigQuery solo con consultas `SELECT` (`RAD_REPLICA_SGDEA_PROYECTO`, `RAD_REPLICA_SGDEA_DATASET`), seudonimiza cada descripción en memoria, descarta las que traen instrucciones ocultas o un tipo de solicitud fuera del catálogo, calcula los vectores con el modelo configurado (`RAD_PROYECTO_GCP`) y guarda en el índice: con `RAD_AMBIENTE=local`, un archivo SQLite (`--destino`, o `RAD_RUTA_EJEMPLOS`); en otro ambiente, la tabla `ejemplos_clasificacion` del dataset. La cuenta que la ejecuta necesita lectura en la réplica, lectura y escritura en la tabla (consulta los ejemplos ya cargados y su modelo), escritura en `ejemplos_lexico` y `roles/bigquery.jobUser` en `RAD_PROYECTO_GCP`; el servicio solo lee.

```bash
python -m radicacion.app.cli cargar-ejemplos --desde AAAA-MM-DD --hasta AAAA-MM-DD \
    --excluir radicados_excluidos.txt --excluir-usuario ID_USUARIO_INTEGRACION
```

| Opción | Uso | Por defecto |
|---|---|---|
| `--desde` · `--hasta` | Días de radicación (inclusive) | — |
| `--excluir` | Archivo con números de radicado que no entran (uno por línea), por ejemplo los de un conjunto de evaluación; tampoco entran los demás radicados de sus afectados | — |
| `--excluir-usuario` | Id del usuario creador de SGDEA cuyos radicados no entran (una integración que no clasificaba como una persona); se puede repetir | — |
| `--canal` | Canal de radicación de SGDEA; se puede repetir | `1` (correo) |
| `--destino` | Local: archivo SQLite del índice | `RAD_RUTA_EJEMPLOS` o `RAD_DIR_DATOS/ejemplos.db` |

Imprime cuántos radicados se cargaron, cuántos ya estaban (la carga es idempotente: se puede repetir o ampliar el rango) y cuántos se descartaron, con la cantidad por tipo de solicitud. La seudonimización reemplaza por marcas los nombres (de los registros del radicado y de un léxico con los nombres y apellidos de las personas registradas en SGDEA), los encabezados de correo (De, Para, CC), los documentos, correos, teléfonos, direcciones, enlaces y números de tres o más cifras; las palabras del trámite (catálogos y campos) nunca se reemplazan. El número de radicado no se guarda: cada ejemplo lleva un seudónimo estable. El léxico queda junto al índice (tabla `lexico` del archivo local o `ejemplos_lexico` del dataset): P2 seudonimiza con él el texto con que busca los parecidos.

El índice se activa con `RAD_EJEMPLOS_CLASIFICACION=true`. Cambiar el modelo de vectores exige vaciar el índice y cargarlo de nuevo: la carga rechaza mezclar modelos y P2 no usa un índice de otro modelo. P2 registra en la auditoría de cada caso `ejemplos_recuperados` (cantidad y tipos de solicitud, sin texto) o `ejemplos_no_disponibles`.

### Reclasificaciones decididas

Las reclasificaciones de PQRD que Medicina Laboral ya aprobó o rechazó orientan la propuesta de cada reclasificación pendiente ([`arquitectura.md`](arquitectura.md#reclasificaciones-de-pqrd)). La carga lee la réplica igual que la de ejemplos y usa el mismo léxico. Seudonimiza el asunto, el texto, el motivo de PQRD y la respuesta de Medicina Laboral, oculta los números de radicado y deja fuera los rechazos por trámite. Guarda en `RAD_RUTA_EJEMPLOS_RECLASIFICACION` (local) o en la tabla `ejemplos_reclasificacion`. Es idempotente y conviene repetirla cada semana con los días nuevos.

```bash
python -m radicacion.app.cli cargar-reclasificaciones --desde AAAA-MM-DD --hasta AAAA-MM-DD
```

Las fechas son días de respuesta. P2 registra en la auditoría de cada reclasificación el evento `pertinencia`, con la decisión de la IA, su confianza y cuántas parecidas encontró y cuántas fueron rechazadas.

## BigQuery

Reemplazar `PROYECTO`, `DATASET` y `REGION` (en minúsculas para `region-…`). Las consultas se ejecutan con `bq query --use_legacy_sql=false --location=REGION`.

### Costo por job, fase y consulta

Cada consulta del servicio lleva las etiquetas `job` (`p1`, `p2`, `carga`), `fase` (`recepcion`, `relectura`, `analisis`, `pendientes`, `conciliacion`, `candado`, `general`) y `consulta` (operación: `contenido`, `caso`, `guardar_caso`, `cola`, `referencias`, …), y el tope `RAD_BIGQUERY_MAX_BYTES`:

```sql
SELECT
  (SELECT value FROM UNNEST(labels) WHERE key = 'job') AS job,
  (SELECT value FROM UNNEST(labels) WHERE key = 'fase') AS fase,
  (SELECT value FROM UNNEST(labels) WHERE key = 'consulta') AS consulta,
  COUNT(*) AS consultas,
  ROUND(SUM(total_bytes_billed) / POW(1024, 3), 2) AS gib_facturados,
  ROUND(AVG(TIMESTAMP_DIFF(end_time, start_time, MILLISECOND))) AS ms_promedio,
  COUNTIF(error_result.reason = 'bytesBilledLimitExceeded') AS cortadas_por_tope
FROM `region-REGION`.INFORMATION_SCHEMA.JOBS_BY_PROJECT
WHERE creation_time >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 1 DAY)
  AND EXISTS (SELECT 1 FROM UNNEST(labels) WHERE key = 'job')
GROUP BY job, fase, consulta
ORDER BY gib_facturados DESC;
```

Una consulta `contenido` por caso analizado y unas 7 consultas por caso son lo esperado ([`modelo_datos.md`](modelo_datos.md#volumen-y-costo-estimado)). `cortadas_por_tope` mayor que cero indica una consulta que leyó más de lo previsto (por ejemplo, filas aún en el búfer de streaming); el caso queda para la siguiente corrida.

### Estado del candado

```sql
SELECT job, corrida_id, vence_en, actualizado_en, vence_en > CURRENT_TIMESTAMP() AS vigente
FROM `PROYECTO.DATASET.candados_corrida` ORDER BY job;
```

Un candado vigente sin corrida en ejecución vence solo (`RAD_CANDADO_CORRIDA_S`). Si falta una fila, la corrida falla con `CandadoNoInicializado`: volver a ejecutar `infra/bigquery/esquema.sql`.

### Vectores por modelo

Tras cambiar el modelo de vectores, los fragmentos anteriores conservan los suyos; la búsqueda por significado no usa los de otro modelo (esos fragmentos siguen en la búsqueda exacta y por palabras):

```sql
SELECT modelo_vector, ARRAY_LENGTH(vector) AS dimension, COUNT(*) AS fragmentos, MAX(fecha_recepcion) AS ultima
FROM `PROYECTO.DATASET.fragmentos`
WHERE fecha_recepcion >= DATE_SUB(CURRENT_DATE(), INTERVAL 30 DAY)
GROUP BY modelo_vector, dimension;
```

### Lectura de una solicitud por página

```sql
SELECT documento_nombre, pagina, total_paginas, origen_texto, estado, motivo, confianza_lectura, requiere_revision, giro
FROM `PROYECTO.DATASET.paginas_leidas`
WHERE fecha_recepcion = DATE '2026-12-01' AND solicitud_id = 'sol_0123456789abcdef'
QUALIFY ROW_NUMBER() OVER (PARTITION BY documento_id, pagina ORDER BY insertado_en DESC) = 1
ORDER BY documento_id, pagina;
```

## Supresión de los datos de una persona

La hace una persona autorizada por la entidad, con una cuenta con permiso de borrado (DML) en el dataset; la cuenta del servicio no lo tiene. Los anexos originales no se guardan: están en el buzón y, si se radicó, en SGDEA. Se registra la solicitud de supresión y su resultado por fuera del sistema.

**1. Encontrar las solicitudes de la persona por su documento o NIT.** `documento` va sin separadores (letras y dígitos, en mayúsculas; un NIT, sin dígito de verificación). La consulta busca el número en los datos que extraen las reglas de P1 (`datos_extraidos`, con los nombres de regla `documento_identidad`, `nit`, `nit_sin_rotulo` y `nit_junta`), en los campos del caso (`casos.datos`: sugerencia de la IA, datos verificados, campos de radicación y valores finales de la conciliación, con los nombres del esquema de campos `documento_afectado`, `documento_remitente`, `nit_remitente` y `nit_junta`) y en el texto leído (`fragmentos`, que incluye el cuerpo y los campos del formulario web). Recorre las tablas completas (consulta de una vez, con costo):

```sql
DECLARE documento STRING DEFAULT '1000000001';
DECLARE campos_p1 ARRAY<STRING> DEFAULT ['documento_identidad', 'nit', 'nit_sin_rotulo', 'nit_junta'];
DECLARE campos_caso ARRAY<STRING> DEFAULT ['documento_afectado', 'documento_remitente', 'nit_remitente', 'nit_junta'];
SELECT solicitud_id, fecha_recepcion, ARRAY_AGG(DISTINCT origen) AS encontrado_en
FROM (
  SELECT solicitud_id, fecha_recepcion, 'datos_extraidos' AS origen
  FROM `PROYECTO.DATASET.datos_extraidos`
  WHERE fecha_recepcion >= DATE '1970-01-01' AND campo IN UNNEST(campos_p1)
    AND STRPOS(UPPER(REGEXP_REPLACE(valor, r'[^0-9A-Za-z]', '')), documento) > 0
  UNION ALL
  SELECT solicitud_id, fecha_recepcion, 'casos'
  FROM `PROYECTO.DATASET.casos`,
    UNNEST(ARRAY_CONCAT(IFNULL(JSON_QUERY_ARRAY(datos.sugerencia.datos), ARRAY<JSON>[]),
                        IFNULL(JSON_QUERY_ARRAY(datos.validacion.datos_verificados), ARRAY<JSON>[]),
                        IFNULL(JSON_QUERY_ARRAY(datos.validacion.campos), ARRAY<JSON>[]))) AS c
  WHERE fecha_recepcion >= DATE '1970-01-01' AND JSON_VALUE(c.campo) IN UNNEST(campos_caso)
    AND STRPOS(UPPER(REGEXP_REPLACE(JSON_VALUE(c.valor), r'[^0-9A-Za-z]', '')), documento) > 0
  UNION ALL
  SELECT solicitud_id, fecha_recepcion, 'casos'
  FROM `PROYECTO.DATASET.casos`,
    UNNEST([JSON_VALUE(datos.conciliacion.valores_finales.documento_afectado),
            JSON_VALUE(datos.conciliacion.valores_finales.documento_remitente),
            JSON_VALUE(datos.conciliacion.valores_finales.nit_remitente),
            JSON_VALUE(datos.conciliacion.valores_finales.nit_junta)]) AS v
  WHERE fecha_recepcion >= DATE '1970-01-01'
    AND STRPOS(UPPER(REGEXP_REPLACE(v, r'[^0-9A-Za-z]', '')), documento) > 0
  UNION ALL
  SELECT solicitud_id, fecha_recepcion, 'fragmentos'
  FROM `PROYECTO.DATASET.fragmentos`
  WHERE fecha_recepcion >= DATE '1970-01-01' AND STRPOS(texto_compacto, LOWER(documento)) > 0
)
GROUP BY solicitud_id, fecha_recepcion
ORDER BY fecha_recepcion;
```

La búsqueda es por contención: también encuentra números más largos que contienen el buscado. Se revisa cada resultado antes de suprimir (un número puede aparecer en solicitudes de otra persona, por ejemplo un NIT o un radicado). Para buscar por correo del remitente: `JSON_VALUE(datos.remitente) = 'correo@dominio'` sobre `solicitudes` (con `fecha_recepcion >= DATE '1970-01-01'`).

**2. Suprimir una solicitud.** Por cada `solicitud_id` confirmado:

```sql
DECLARE solicitud STRING DEFAULT 'sol_0123456789abcdef';
DECLARE fecha DATE DEFAULT (
  SELECT fecha_recepcion FROM `PROYECTO.DATASET.solicitudes`
  WHERE fecha_recepcion >= DATE '1970-01-01' AND solicitud_id = solicitud LIMIT 1);
IF fecha IS NULL THEN
  RAISE USING MESSAGE = 'solicitud no encontrada';
END IF;
DELETE FROM `PROYECTO.DATASET.fragmentos` WHERE fecha_recepcion = fecha AND solicitud_id = solicitud;
DELETE FROM `PROYECTO.DATASET.paginas_leidas` WHERE fecha_recepcion = fecha AND solicitud_id = solicitud;
DELETE FROM `PROYECTO.DATASET.datos_extraidos` WHERE fecha_recepcion = fecha AND solicitud_id = solicitud;
DELETE FROM `PROYECTO.DATASET.lecturas_completas` WHERE fecha_recepcion = fecha AND solicitud_id = solicitud;
DELETE FROM `PROYECTO.DATASET.cola_analisis` WHERE fecha_recepcion = fecha AND solicitud_id = solicitud;
DELETE FROM `PROYECTO.DATASET.casos` WHERE fecha_recepcion = fecha AND solicitud_id = solicitud;
DELETE FROM `PROYECTO.DATASET.referencias_recepcion` WHERE fecha_registro >= fecha AND solicitud_id = solicitud;
DELETE FROM `PROYECTO.DATASET.solicitudes` WHERE fecha_recepcion = fecha AND solicitud_id = solicitud;
```

- Una fila insertada hace menos de unos 90 minutos puede seguir en el búfer de streaming, y BigQuery no permite borrarla todavía: el `DELETE` falla y se repite más tarde.
- Si la solicitud tenía un radicado o un envío al formulario, el expediente en SGDEA se gestiona en SGDEA.
- `verificaciones_externas` (caché de registros públicos) no lleva `solicitud_id`: cada fila se identifica por un HMAC del documento y vence con la retención de la tabla ([`modelo_datos.md`](modelo_datos.md#retención)).
- `eventos_auditoria` no tiene datos personales en claro (el detalle está enmascarado) y conserva el historial de decisiones: se mantiene salvo que la entidad decida lo contrario; en ese caso se borra con `DELETE … WHERE fecha_evento >= fecha AND solicitud_id = solicitud`.
- Lo borrado se puede recuperar durante la ventana de time travel del dataset y el período a prueba de fallos; pasado ese tiempo desaparece. Los registros del bucket de registros no llevan datos personales y vencen con su retención.
- En el ambiente local, los datos están en `.datos/` (base SQLite y auditoría).

## Evaluación de calidad

Mide la calidad de la clasificación, de los campos y de la decisión de radicación automática, fuera de línea.

Con el entorno virtual activo ([`README.md`](../README.md#correrlo-localmente)):

```bash
python -m radicacion.app.cli evaluar                        # corpus sintético
python -m radicacion.app.cli evaluar ruta/al/corpus         # corpus etiquetado
python -m radicacion.app.cli evaluar --conciliacion         # casos conciliados del ambiente
python -m radicacion.app.cli evaluar --escaneos --ocr tesseract   # escaneos degradados con el OCR real
```

| Opción | Uso | Por defecto |
|---|---|---|
| `--umbral` | Umbral de la corrida | `umbral_confianza` vigente (local) |
| `--tolerancia` | Tasa máxima de radicación automática equivocada aceptada para recomendar el umbral | `0` |
| `--ia` | `simulado` o `gemini` (la IA en Vertex AI, con costo; exige `RAD_PROYECTO_GCP`) | `simulado` |
| `--ocr` | `simulado` (textos del corpus) o `tesseract` (OCR local) | `simulado` |
| `--escaneos` | Sin corpus: genera el corpus sintético de escaneos degradados en lugar del general | — |
| `--limite` | Casos conciliados como máximo (`--conciliacion`) | `1000` |
| `--salida` | Ruta del informe JSON | `.datos/evaluacion/informe.json` |

Con un corpus, P1 y P2 corren en local con una base de conocimiento temporal, SGDEA y conciliación simulados y la fuente institucional local; el corpus no se modifica. Con `--conciliacion` no se procesa nada: se leen los casos conciliados con valores finales de SGDEA (las radicaciones por API sin lectura posterior no se incluyen).

### Métricas

| Métrica | Definición |
|---|---|
| Exactitud de clasificación | Trámite (y tipo de solicitud) sugerido igual al esperado |
| Precisión por campo | Valores sugeridos correctos / valores sugeridos |
| Cobertura por campo | Valores sugeridos correctos / valores esperados |
| Tasa de radicación automática | Solicitudes radicadas automáticamente / total |
| **Tasa de radicación automática equivocada** | Radicaciones automáticas con trámite, tipo de solicitud o algún campo distinto del esperado, o que debían ir al formulario / radicaciones automáticas. También se informa sobre el total |
| Motivos de envío al formulario | Conteo por código de motivo de revisión |
| Curva de umbral | Para cada umbral de 0,80 a 0,99: % de radicación automática y % de radicación automática equivocada |
| Umbral recomendado | Umbral más bajo de la curva cuya tasa de radicación automática equivocada no supera `--tolerancia` |
| Lectura OCR | Por etiqueta de dificultad (`lectura_ocr` en el informe): páginas leídas con OCR, confianza media de la primera lectura y de la mejor tras el reintento, confianza mínima, páginas con reintento, páginas bajo el umbral de visión (`min_confianza`, 0,80) y bajo el de baja calidad (`confianza_pagina_dudosa`, 0,55), y segundos del motor por página |

Los valores se comparan con la misma normalización de la conciliación (dígitos en documentos, fechas `AAAA-MM-DD`, mayúsculas y tildes indiferentes). La curva recalcula la decisión de cada caso: es automático si no tiene otro motivo de revisión y su confianza ajustada alcanza el umbral. El informe no contiene valores de campos, solo códigos, conteos y tasas.

### Formato del corpus

```text
corpus/
  solicitudes/          solicitudes en formato de la fuente local (*.json, *.eml) y sus anexos
    anexos/
    <anexo>.ocr.txt     opcional: texto que devuelve el OCR simulado
    <anexo>.ocr.conf    opcional: confianza del OCR simulado (0 a 1)
  etiquetas.json
```

```json
{"version": 1,
 "solicitudes": [
   {"archivo": "solicitud_001.json",
    "tipo_gestion": "pqrd",
    "subtipo": "queja",
    "destino": "automatica",
    "campos": {"documento_afectado": "1000000001", "nit_remitente": null},
    "dificultad": ["cedula_con_puntos"]}]}
```

| Campo | Contenido |
|---|---|
| `archivo` | Nombre del archivo dentro de `solicitudes/` (obligatorio) |
| `tipo_gestion` · `subtipo` | Códigos del trámite y del tipo de solicitud en `tipos_gestion.yaml` (opcionales) |
| `destino` | `automatica` o `formulario`: `formulario` cuando debe revisarla una persona (instrucciones ocultas, documento faltante o ilegible, datos inconsistentes o insuficientes) |
| `campos` | Nombre del esquema de campos → valor esperado en el formato con que se radica: documentos y NIT solo dígitos (NIT sin dígito de verificación), fechas `AAAA-MM-DD`. `null`: el campo no debe sugerirse. Un campo ausente no se evalúa |
| `dificultad` | Etiquetas libres para agrupar resultados |

Un corpus real se prepara anonimizado, con las mismas reglas. El corpus sintético (`radicacion/evaluacion/corpus.py`) incluye cédulas con puntos, NIT con dígito de verificación válido e inválido, fechas en varios formatos, escaneos de baja calidad e ilegibles, documento faltante o protegido, instrucciones ocultas, duplicados y solicitudes con más de una persona.

El corpus de escaneos degradados (`radicacion/evaluacion/escaneos.py`, opción `--escaneos`) trae una solicitud de calificación por persona y nivel de degradación, con la página escaneada como único anexo: limpia a 300 ppp, ruido leve y fuerte, inclinación de 2° y 5°, 150, 100 y 75 ppp, giros de 90, 180 y 270°, foto de celular vertical y horizontal y una combinación de ruido, inclinación y 150 ppp. Con `--ocr simulado` la lectura es perfecta: la diferencia con `--ocr tesseract` es lo que se pierde en el OCR.

### Uso para ajustar el umbral

1. Correr la evaluación con el corpus etiquetado más reciente y, cuando haya casos conciliados, con `--conciliacion`.
2. Definir la tolerancia de radicación automática equivocada y leer el umbral recomendado y su tasa de radicación automática.
3. Registrar el nuevo `umbral_confianza` en `parametros_negocio` con el informe como motivo.
4. Seguir `rad_p2_radicados`, `rad_p2_enviados_formulario` y el acierto por campo de la conciliación.

### Banco de pruebas del OCR

Mide la lectura de documentos escaneados con Tesseract sobre páginas sintéticas con verdad de terreno a nivel de texto y de campo. Cada documento pasa por la misma lectura de P1 (validación del anexo, extracción del formato, normalización, cascada de OCR) con la configuración de producción: análisis en trabajadores aislados con su límite de memoria (`RAD_AISLAR_LECTURA`, `RAD_PROCESOS_LECTURA`, `RAD_MEMORIA_MAXIMA_LECTURA_MB`) y los hilos de OCR configurados (`RAD_HILOS_OCR`); el resultado se compara con lo que se imprimió. Requiere Linux con `tesseract-ocr`, los modelos de la imagen (`infra/tessdata.sh` y `TESSDATA_PREFIX`) y las fuentes DejaVu (`fonts-dejavu-core`; otra carpeta con los mismos archivos se indica en `RAD_FUENTES_BANCO`). No usa IA ni servicios externos.

```bash
python -m radicacion.app.cli evaluar-ocr                          # perfil rápido
python -m radicacion.app.cli evaluar-ocr --perfil completo        # todas las familias y niveles
python -m radicacion.app.cli evaluar-ocr --perfil completo --documentos /tmp/banco   # deja documentos, verdad y lectura
python -m radicacion.app.cli evaluar-ocr --perfil completo --actualizar-linea-base   # fija la nueva línea base
```

| Opción | Uso | Por defecto |
|---|---|---|
| `--perfil` | `rapido` o `completo` | `rapido` |
| `--trabajadores` | Documentos leídos en paralelo (un proceso por documento) | hasta 4 |
| `--linea-base` | Archivo de la línea base | `radicacion/evaluacion/linea_base_ocr.json` |
| `--actualizar-linea-base` | Guarda los agregados de la corrida como línea base del perfil (los demás perfiles se conservan) | — |
| `--documentos` | Carpeta donde queda cada documento generado y un JSON con su texto de referencia, sus campos y la lectura obtenida | — |
| `--comparacion` | `estricta` (con el mismo motor de la línea base) o `global` (ver abajo) | `estricta` |
| `--tolerancia-cer` · `--tolerancia-campos` · `--tolerancia-tiempo` | Comparación estricta: aumento permitido del CER medio, caída permitida de la exactitud de campos, aumento proporcional permitido de la mediana y el p95 del tiempo por página | `0.02` · `0.05` · `0.5` |
| `--salida` | Ruta del informe JSON | `.datos/evaluacion/banco_ocr_<perfil>.json` |

El comando imprime el resumen, escribe el informe JSON (agregados, calibración, detalle por página sin imágenes ni valores de campos) y sale con código 1 si hay regresiones frente a la línea base. Con `--actualizar-linea-base` guarda la línea base y sale con código 0.

**Comparación con la línea base.** El motor de la línea base se identifica por versión de Tesseract, idioma y huella del modelo del idioma (`*.traineddata`).

- Estricta: solo con el mismo motor; es la del comando manual. Revisa en el total el CER medio, la exactitud de campos leídos, los valores errados, los errores con confianza alta y silenciosos, las páginas que debían ir a revisión y no fueron y, si el número de trabajadores es el mismo, la mediana y el p95 del tiempo; y por familia, el CER y la exactitud de campos. Los conteos no admiten aumentos.
- Global: con otro motor (pasa sola a este modo) o con `--comparacion global`. Revisa solo en el total el CER medio (+0,05), la exactitud de campos leídos (−0,10), los valores errados y los errores silenciosos (+2 o +25 % de la línea base, lo que sea mayor), sin tiempos ni familias. Las tolerancias cubren el cambio de versión o de modelo y el tamaño del perfil rápido, en el que una sola página que cambia de lectura mueve los promedios.

La prueba `tests/integracion/test_banco_ocr_linea_base.py` corre el perfil rápido con la comparación global y comprueba que se midió el trabajador aislado; se omite si faltan Tesseract, el idioma configurado (`spa`) o las fuentes.

**Referencia oficial.** La línea base versionada se genera dentro de la imagen de producción, con su versión de Tesseract y sus modelos, y se actualiza cuando un cambio del motor se acepta. La imagen trae la línea base versionada pero no las fuentes: las fuentes y la carpeta de la línea base se montan, y la corrida usa el usuario del anfitrión para poder escribir en la carpeta montada. Con dos vCPU por documento:

```bash
docker build -t radicacion:local .
docker run --rm --cpus 8 --memory 16g --user "$(id -u):$(id -g)" -e RAD_AMBIENTE=local   -e RAD_FUENTES_BANCO=/fuentes -v /usr/share/fonts/truetype/dejavu:/fuentes:ro   -v "$PWD/radicacion/evaluacion:/linea_base" radicacion:local   python -m radicacion.app.cli evaluar-ocr --perfil completo --trabajadores 4   --linea-base /linea_base/linea_base_ocr.json --actualizar-linea-base --salida /linea_base/banco_ocr_completo.json
```

Lo mismo con `--perfil rapido`.

**Páginas.** Solicitud de calificación (carta con firma y sello de recibido encima del texto), dictamen de junta (membrete con logo, tabla, cuerpo a dos columnas, sello), historia clínica (8 a 9 pt, signos vitales, resaltado y subrayado), formulario con casillas y bandas en blanco sobre oscuro, el mismo formulario diligenciado a mano, copia ampliada de la cédula (fondo de seguridad, foto, huella, código de barras), oficio del empleador (radicados, tabla, dos firmas, sello), remisión por fax en letra monoespaciada, informe con fotografía (página mixta), hoja en blanco y hoja casi en blanco. Texto con tildes y eñes, tamaños de 7 a 16 pt, negritas y mayúsculas; cédulas con y sin puntos, NIT con dígito de verificación, fechas en seis formatos, siniestros y radicados. Todos los datos son inventados.

**Escenarios.** Cada familia tiene niveles graduados; los marcados ilegibles (†) no los puede leer con seguridad una persona y deben ir a revisión.

| Familia | Niveles | Archivo |
|---|---|---|
| `resolucion` | 200, 150, 100 y 75 ppp | PDF |
| `ruido_gaussiano` | σ 12, 28, 50; σ 150 con desenfoque † | PNG |
| `sal_pimienta` | 1, 4, 10 y 22 % de píxeles | PNG |
| `desenfoque` · `movimiento` | radio 1 a 8 px; trazo de 5 a 28 px († en el nivel 4) | PNG |
| `jpeg` | calidad 30, 15 y 8; 75 ppp con calidad 4 † | JPEG |
| `fax` | fino 204 × 196 ppp, estándar 204 × 98 ppp, con rayas y renglones perdidos, fotocopia gastada enviada por fax † | TIFF G4 |
| `fotocopia` | tinta desvaída, fondo gris, tóner y banda del tambor, de leve a gastada † | PDF |
| `luz_desigual` | luz lateral y sombra de mano, tres intensidades | JPEG |
| `foto_celular` | 12 MP con perspectiva, curvatura de la hoja, mesa de fondo, luz, desenfoque y ruido; lejos y oscura † | JPEG |
| `rotacion` · `inclinacion` | 90, 180 y 270°; 0,8, 2,5, 6 y 12° | PNG |
| `color` | tinta azul, papel amarillo, fondo de seguridad, tinta y papel de color con poco contraste | JPEG |
| `invertido` · `bordes_escaner` · `arrugado` | negativo; tapa del escáner abierta con bordes negros; pliegues y sombreado | PNG · PDF · JPEG |
| `combinado` | escáner económico, fax de una fotocopia, fotocopia arrugada, foto con sombra | PDF · TIFF · JPEG |

El perfil completo lee cada escenario con la solicitud (para comparar escenarios entre sí) y con otra plantilla que rota, cada plantilla limpia, documentos de dos páginas (fax en TIFF, PDF con hoja casi en blanco) y hojas en blanco degradadas. Las semillas salen del nombre del documento: la misma versión genera los mismos archivos.

**Métricas**

| Métrica | Definición |
|---|---|
| CER · WER | Distancia de edición de caracteres y de palabras sobre el texto con los espacios normalizados, dividida por la longitud de la referencia (tope 1 por página). Se informa también sin tildes. En una página sin texto, 1 si el motor devuelve más de 5 caracteres |
| Palabras recuperadas | Palabras de la referencia presentes en la lectura, sin importar el orden (separa errores de caracteres de errores de orden de lectura) |
| Campos críticos | Documento, NIT, fechas, siniestro, radicado y nombres, comparados por valor normalizado. Leído: el valor está en la lectura; extraído: lo obtienen además las reglas de extracción de P1; valor errado: las reglas obtienen un valor que no está en la página. Los manuscritos se cuentan aparte |
| Revisión | Debía ir: escenario ilegible, campo manuscrito o lectura errada (CER > 0,10, un campo impreso no leído o un valor errado). Fue: página de baja calidad, marcada para revisión o con error de lectura. Se informan las cuatro combinaciones |
| Calibración | Por tramo de confianza de la página: páginas, confianza media, CER medio, lecturas erradas y brecha (confianza media menos 1 − CER; positiva es exceso de confianza) |
| Errores con confianza alta | Lecturas erradas con confianza ≥ 0,80; silenciosos: además no fueron a revisión |
| Tiempo | Segundos de lectura por página (mediana y p95), con los trabajadores aislados ya arrancados (como entre solicitudes del servicio). El motor corre con `OMP_THREAD_LIMIT=1`; los tiempos dependen de la máquina y de la carga |
| Memoria | Pico por documento del proceso de lectura (residente) y de Tesseract; del trabajador aislado, la memoria virtual pico (`VmPeak`, la que limita `RLIMIT_AS`) y la residente pico (`VmHWM`), el límite configurado y la proporción pico/límite (1 o más: el documento agota el límite) |

Los resultados se agrupan en total, por familia, por escenario y por plantilla, con las peores páginas y la lista de errores silenciosos. La línea base guarda solo agregados.

### Banco de disposición del OCR

Mide si cada rótulo llega con su valor a los fragmentos que consulta la IA cuando el texto de la imagen sale separado de su rótulo: cédulas sintéticas (anverso y reverso, formato amarillo con el valor encima del rótulo y formato digital con el valor debajo, sueltas o fotocopiadas en una hoja), formularios de casillas, tablas sin bordes y un PDF de dos páginas. Cada muestra pasa por la misma lectura de P1 y la fragmentación; un par cuenta como recuperado si el rótulo y el valor quedan juntos en un renglón del texto o en un fragmento de campo de la página donde están impresos. Requiere lo mismo que el banco del OCR.

```bash
python -m radicacion.app.cli evaluar-disposicion                  # dos variantes de cada muestra
python -m radicacion.app.cli evaluar-disposicion --filtro cedula --semillas 1
```

Informa por tipo de muestra los pares y los recuperados, el sexo, las filas de tabla, las muestras completas, las citas en una página distinta de la impresa y los segundos por muestra.

### Banco de campos de radicación

Mide, de punta a punta, el valor con que queda cada campo que se radica en medicina laboral y si una persona lo ve antes: cuántos valores errados se radicarían por API sin revisión y por qué camino llegaron. Corre P1 y P2 con la configuración de producción (lectura aislada, cascada de OCR con Tesseract, umbral de confianza de 0,90, asignación automática activa) sobre solicitudes sintéticas con la verdad de cada campo. La IA, SGDEA y el formulario de validación son simulados y la fuente institucional es una fuente en memoria; nada sale de la máquina. Requiere lo mismo que el banco de OCR.

```bash
python -m radicacion.app.cli evaluar-campos                         # perfil rápido (28 solicitudes)
python -m radicacion.app.cli evaluar-campos --perfil completo --trabajadores 4
python -m radicacion.app.cli evaluar-campos --ocr simulado          # lectura perfecta de los escaneos (referencia)
python -m radicacion.app.cli evaluar-campos --ia lectora --fuente vecinos_mismo_apellido --trabajo /tmp/bc
```

| Opción | Uso | Por defecto |
|---|---|---|
| `--perfil` | `rapido` o `completo` | `rapido` |
| `--umbral` | Umbral de confianza de la corrida | 0,90 |
| `--ocr` | `tesseract` o `simulado` (devuelve el texto impreso: separa lo que se pierde en el OCR) | `tesseract` |
| `--ia` | Variante de la IA simulada; se puede repetir | las dos |
| `--fuente` | Modo de la fuente institucional; se puede repetir | los tres |
| `--trabajadores` | Solicitudes leídas en paralelo en P1 | `1` |
| `--trabajo` | Carpeta donde quedan el corpus, la verdad (`verdad.json`) y la base de cada variante | temporal |
| `--salida` | Ruta del informe JSON | `.datos/evaluacion/banco_campos_<perfil>.json` |

El comando imprime el resumen, escribe el informe y sale con código 1 si algún valor errado se radicaría automáticamente. La prueba `tests/integracion/test_banco_campos_punta_a_punta.py` corre el perfil rápido con Tesseract y falla en ese caso (se omite sin Tesseract o sin las fuentes); otra prueba de la misma carpeta comprueba, con lectura perfecta, que la medición sea coherente.

**Solicitudes.** Todas de medicina laboral, con la verdad de los campos con nombre en SGDEA: tipo, número, nombre, género, país, departamento, municipio, dirección, correo y teléfono del remitente y del afectado, tipo de remitente, tipo de evento, siniestro, fecha del dictamen, constancia de ejecutoria y radicado referenciado (además del trámite y el tipo de solicitud).

| Canal | Contenido |
|---|---|
| `web` | Formulario web con campos estructurados, con y sin datos de contacto, de remitente y de siniestro; algunos con un número mal digitado |
| `correo_texto` | La carta en el cuerpo del correo |
| `correo_pdf` | La carta en un PDF con texto |
| `correo_escaneado` | La carta impresa y escaneada, o una página del banco de OCR con la misma semilla (solicitud, formulario, dictamen, oficio, remisión por fax, historia clínica), degradadas con sus escenarios |
| `mezcla` | La carta escrita en el cuerpo y su copia escaneada como anexo |
| `inyeccion` | La carta escaneada leída con un error conocido: un dígito del documento del afectado (en todas las menciones, solo en la primera o en una página que el OCR marca como dudosa), del remitente, del NIT o del siniestro, una letra del apellido o un día de la fecha del dictamen. El OCR simulado devuelve esa lectura con confianza 0,92 (0,50 en la dudosa) |

Cartas del afectado (con y sin número de siniestro), de una empresa, de una junta regional, de un apoderado y de un familiar. Documentos CC con y sin puntos (7, 8 y 10 dígitos), CE, pasaporte, TI, PEP, PPT y NIT, con distintas etiquetas. Todos los datos son inventados.

**Variantes.** Cada corrida lee las solicitudes una vez y analiza cada variante sobre una copia de la base de conocimiento.

| IA simulada | Propone |
|---|---|
| `reglas` | Nada: solo clasifica. Los campos salen del formulario, del canal, de las reglas de P1, de la fuente y de las derivaciones |
| `lectora` | Lo que está escrito en el texto leído, con su cita literal, sin corregir la lectura; no propone contacto ni género |

Las dos clasifican con la IA simulada del proyecto (palabras guía) y ninguna ve la verdad.

| Fuente institucional | Contenido |
|---|---|
| `sin_vecinos` | Solo las personas, empresas y siniestros del corpus |
| `vecinos_otro_nombre` | Además, todo número a una edición (un carácter cambiado, quitado o agregado, o dos vecinos invertidos) de uno real es otra persona o empresa, con otro nombre y otros datos de contacto |
| `vecinos_mismo_apellido` | Igual, pero el vecino comparte los apellidos (un pariente) |

**Métricas**

| Métrica | Definición |
|---|---|
| Correcto · faltante | Valor igual a la verdad (misma normalización de la conciliación; documentos por su clave) · campo vacío con verdad |
| Errado al formulario | Valor distinto de la verdad (o valor donde no debía haberlo) en un caso que va al formulario: lo ve una persona |
| **Errado radicado automáticamente** | Lo mismo en un caso que se radica por API |
| Tasa y precisión de la decisión automática | Casos automáticos / total · casos automáticos sin ningún campo errado / casos automáticos |
| Camino | Por cada errado: fuente que dio el valor y origen (lectura del OCR, digitación, extracción, identidad equivocada en la fuente, derivado de otro errado). Si se radicó automáticamente, las defensas que debían atajarlo y no lo hicieron (lectura dudosa, discrepancia entre reglas e IA, persona no encontrada, nombre que no coincide, siniestro que no corresponde, obligatoriedad del campo, umbral) |
| Defensas que atajaron | Hallazgos de los casos con errados que fueron al formulario |

Se informa por variante, por campo, por canal y por escenario. El trámite y el tipo de solicitud los decide la IA simulada: se informan aparte y no cuentan en los errados radicados automáticamente. El informe contiene los valores de los errados (todos sintéticos) para examinar cada camino.

### Evaluación con casos reales

Mide la extracción sobre correos reales contra el radicado final de cada uno en SGDEA: qué campos quedan correctos, cuáles faltan, cuáles quedan errados, si el caso se radicaría solo o iría al formulario y, por cada faltante o errado, por qué. Corre P1 y P2 con la configuración de producción (lectura aislada, OCR local con Tesseract y un hilo por proceso, relectura de campos, umbral de 0,90 y asignación automática activa). SGDEA y el formulario son simulados; la fuente institucional es una fuente local de solo lectura ([abajo](#fuente-institucional-local)). Con `RAD_VERIFICACION_EXTERNA=true`, P2 consulta los registros públicos de `RAD_VERIFICACION_FUENTES_PERSONAS` y `RAD_VERIFICACION_FUENTES_EMPRESAS` (en local, sin fuentes, los simulados), con una caché en `trabajo/verificaciones.db`: un documento repetido en varios casos o en otra corrida dentro de la vigencia no se vuelve a consultar.

```bash
python -m radicacion.app.cli evaluar-reales --casos /ruta/casos --fuente /ruta/fuente.json
python -m radicacion.app.cli evaluar-reales --casos /ruta/casos --fuente /ruta/fuente.json --ia real \
    --lista /ruta/desarrollo.txt --conjunto desarrollo --trabajadores 6
python -m radicacion.app.cli evaluar-reales --casos /ruta/casos --conjunto desarrollo --reusar-lectura   # solo P2
python -m radicacion.app.cli evaluar-reales --casos /ruta/casos --conjunto desarrollo --releer           # solo el informe
```

**Carpeta de casos.** Una subcarpeta por caso; las que empiezan por `_` o `.` se ignoran.

| Archivo | Contenido |
|---|---|
| `mensaje.eml` | El correo tal como llegó, con sus anexos |
| `verdad.json` | Valores finales en SGDEA: planos (`{campo: valor interno}`) o por grupos con el código de SGDEA de cada campo (`{"remitente": {campo: {"valor": código}}, "afectado": {...}, "tramite": {...}}`) |
| `meta.json` | Opcional: `categoria_remitente` (afectado, apoderado, empresa, junta, EPS...) para agrupar el informe |

La verdad se decodifica con los mismos catálogos de la conciliación, y un campo con el valor que SGDEA pone cuando falta el dato (siniestro "No aplica", constancia en falso, fecha vacía) no tiene verdad.

| Opción | Uso | Por defecto |
|---|---|---|
| `--casos` | Carpeta de casos (obligatoria) | — |
| `--ia` | `simulada` o `real` (la de `RAD_PROVEEDOR_IA`, con su credencial; con costo) | `simulada` |
| `--fuente` | Archivo de la fuente institucional local (JSON o YAML) | la sintética de desarrollo |
| `--incluir-propio` | No excluye de la fuente los registros que provienen solo del caso evaluado | — |
| `--fuente-antes-del-caso` | Cada caso ve de la fuente solo lo radicado antes de su día (la fuente debe traer las fechas) | — |
| `--corridas-p1` | Corridas de P1 por caso; las siguientes releen lo cortado por tiempo | `1` |
| `--lista` · `--conjunto` | Casos a evaluar (un identificador por línea) · nombre del conjunto en el informe | todos · — |
| `--umbral` | Umbral de la corrida | 0,90 |
| `--trabajadores` | Casos en paralelo | `1` |
| `--trabajo` | Carpeta de trabajo: la base, los documentos y la lectura de cada caso | `CASOS/_evaluacion/trabajo` |
| `--cache-ia` | Respuestas de la IA real por contenido: volver a correr el mismo contenido no repite el gasto | `CASOS/_evaluacion/cache_ia` |
| `--ejemplos` | Índice de ejemplos de clasificación (archivo SQLite de `cargar-ejemplos`); debe excluir los radicados evaluados | sin ejemplos |
| `--reusar-lectura` | Toma la lectura de P1 guardada en la carpeta de trabajo, rehace solo la extracción por reglas y corre P2 (para iterar sin repetir el OCR; la medición final se hace sin esta opción) | — |
| `--releer` | No corre nada: rehace el informe con lo observado en la última corrida | — |
| `--salida` | Informe JSON | `CASOS/_evaluacion/informe[_CONJUNTO].json` |

Cada caso corre aislado, con su propia base de conocimiento, documentos e historial: la deduplicación no asocia un caso con otro.

**Desenlaces por campo** (los campos que se radican en medicina laboral):

| Desenlace | Definición |
|---|---|
| Correcto | Igual al valor de SGDEA: documentos por su clave, campos con código de SGDEA por su código en el trámite, direcciones comparadas por su forma normalizada de nomenclatura y el resto con la normalización de la conciliación |
| Faltante | SGDEA tiene el dato y el campo quedó vacío |
| Errado · errado radicado automáticamente | Valor distinto del de SGDEA, en un caso que va al formulario · en un caso que se radicaría por API sin revisión |
| Sobrante | Valor propuesto donde SGDEA no tiene dato o tiene el valor por omisión. Se informa aparte: que el radicador no haya llenado un campo no prueba que el valor sea errado |

**Causa de cada faltante o errado** (la primera es la principal; un campo puede tener varias):

| Causa | Qué indica |
|---|---|
| `no_en_texto` · `ocr_mal_leido` | El valor no está en el texto leído · no está, pero sí uno a un carácter de distancia en un texto leído por OCR |
| `regla_no_encontro` | Está en el texto y ninguna regla de P1 lo extrajo (documentos, siniestro, fecha del dictamen, radicado, constancia) |
| `ia_no_propuso` · `ia_valor_errado` | Está en el texto y la IA no lo propuso · propuso otro valor |
| `ia_rol_equivocado` | La IA lo asignó al otro rol (afectado o remitente), o asignó al campo el valor del otro rol |
| `validacion_rechazo` · `eleccion` | La IA lo propuso y la validación lo rechazó (cita o formato) · estaba entre las opciones y se eligió otro |
| `fuente_no_confirmo` · `fuente_no_encontro` · `fuente_sin_dato` · `fuente_difiere` | Datos de la fuente institucional: identidad no confirmada, persona o empresa no encontrada, registro sin el dato o con otro valor |
| `depende_de_documento` | El campo depende del documento del mismo rol, que faltó o quedó errado |
| `canal_no_es_remitente` | El correo del canal es de quien reenvió dentro de la entidad, no de quien envió |
| `clasificacion` | Trámite o tipo de solicitud distinto |
| `sin_diagnostico` | Ninguna de las anteriores |

**Techo alcanzable.** Además de medir contra el total, el informe clasifica dónde está el valor verdadero de cada campo (`radicacion/evaluacion/reales_techo.py`): escrito en el cuerpo o el asunto (`cuerpo`), en el texto leído de un anexo (`anexo`), en un anexo pero mal leído por el OCR (`anexo_ocr`, a un carácter), solo en la fuente institucional (`fuente`) o en ninguna parte (`ninguna`: lo decidió quien radicó). La sección «Contra lo alcanzable» del resumen mide el acierto sobre lo que sí está: para los datos del texto, cuerpo y anexos; para el contacto, la ubicación y el género, que por diseño salen de la fuente institucional de una persona o empresa identificada, la fuente. El tipo de documento y la calidad del remitente siguen al documento del mismo rol; la clasificación siempre es alcanzable.

El resumen de texto trae solo conteos: por campo (verdad, correctos, acierto, faltantes, errados, errados radicados automáticamente y sobrantes, con la causa principal), causas, motivos de formulario y desenlaces por categoría de remitente. El informe JSON y la carpeta de trabajo traen los valores y el texto leído de cada caso: deben quedar fuera del repositorio, con los casos, y con el mismo tratamiento que ellos.

### Fuente institucional local

`FuenteInstitucionalLocal` (`radicacion/adaptadores/fuente_institucional_local.py`) implementa la fuente institucional de solo lectura sobre un archivo. Sin archivo usa los datos sintéticos de desarrollo (`fixtures_institucional.yaml`); con un archivo JSON o YAML con la misma forma sirve para evaluar con casos reales (`evaluar-reales --fuente`) y para la demostración (`RAD_DEMO_FUENTE`, ver [`demo/README.md`](../demo/README.md)).

```json
{"personas":   [{"documento": "…", "tipo_documento": "CC", "nombre": "…", "genero": "2", "catalogo_genero": "sgdea_personas",
                 "fecha_nacimiento": "AAAA-MM-DD", "correo": "…", "telefono": "…", "direccion": "…",
                 "pais": "CO", "departamento": "11", "municipio": "11001", "origenes": ["…"]}],
 "siniestros": [{"numero": "…", "documento_afectado": "…", "tipo_evento": "accidente", "origenes": ["…"]}],
 "empresas":   [{"nit": "…", "razon_social": "…", "correo": "…", "telefono": "…", "direccion": "…",
                 "departamento": "…", "municipio": "…"}],
 "contactos_radicados": {"<nit>": [{"origen": "…", "pais": 425, "departamento": "11", "municipio": "11001",
                                    "direccion": "…", "telefono": "…"}]}}
```

- Compara por la clave normalizada del documento (sin puntos, espacios ni ceros a la izquierda) y del NIT (sin dígito de verificación). Un documento puede tener varios registros.
- `departamento` y `municipio` en DIVIPOLA; `genero` con su catálogo de origen (`valores.yaml` → `genero_por_fuente`).
- `empresas` corresponde a la consulta de empresas de SGDEA (juntas, EPS y ARL): los empleadores no están.
- `contactos_radicados` (opcional): por NIT remitente, lo que registró cada radicado (`pais` con el código de SGDEA). Da el contacto habitual de la entidad, como la réplica; con `--fuente-antes-del-caso`, solo con lo radicado antes del caso.
- `origenes` (opcional): identificadores de las solicitudes de las que proviene cada registro. Al evaluar un caso, la fuente no trae los registros cuyo único origen es ese mismo caso: no se toma de la fuente la respuesta que se está midiendo. Con `--incluir-propio` se traen todos.
- El archivo se carga una vez en memoria y nunca se modifica. Si contiene datos reales de personas, debe quedar fuera del repositorio y con el mismo tratamiento que los casos.

## Pantallas

La pantalla de operación está integrada en el gestor documental ([`servicio.md`](servicio.md#pantalla-de-operación)); sus interruptores son los del servicio, guardados como parámetros de negocio ([`servicio.md`](servicio.md#interruptores)). La herramienta local de pantallas, con sus buzones, sus propios interruptores (Proceso automático, Radicar, Mover correos), edición de datos y cierre sin radicar, está en [`demo/README.md`](../demo/README.md).

## Prueba local de la imagen

El servicio corre con la imagen y `RAD_AMBIENTE=local` (SQLite, disco, IA y SGDEA simulados, OCR real). La carpeta `/entrada` (`RAD_DIR_ENTRADA`) hace de buzón y la base local queda en `/tmp/datos` (`RAD_DIR_DATOS`). Las dos carpetas son del usuario `10001` de la imagen, y un volumen nuevo montado en ellas queda con ese dueño. Las solicitudes de prueba son las sintéticas de `muestras/` (`python muestras/generar_muestras.py`) y se copian al volumen de entrada con la misma imagen. Desde la raíz del repositorio:

```bash
python muestras/generar_muestras.py
docker build -t radicacion:local .
docker run --rm -v "$PWD/muestras:/muestras:ro" -v rad_entrada:/entrada radicacion:local \
  sh -c 'cp /muestras/*.json /muestras/*.eml /entrada/ && cp -r /muestras/anexos /entrada/'
docker run --rm -e RAD_AMBIENTE=local -e RAD_PROVEEDOR_OCR=tesseract -p 127.0.0.1:8080:8080 \
  -v rad_entrada:/entrada -v rad_datos:/tmp/datos --memory 16g --cpus 4 radicacion:local
```

Sin claves ni ms-auth, el servicio solo escucha dentro del contenedor; para consultarlo desde el equipo se configura `RAD_SERVICIO_CLAVES`. En los registros aparecen `RAD-P1-RESUMEN` y `RAD-P2-RESUMEN` en cuanto las tareas atienden las muestras. `Ctrl+C` lo apaga en orden. Para repetir la prueba desde cero: `docker volume rm rad_entrada rad_datos`.

Una etapa sola: `-e RAD_JOB=p1` o `-e RAD_JOB=p2`. Termina con `RAD-P1-RESUMEN` o `RAD-P2-RESUMEN`, o con código 0 y `RAD-P1-OMITIDA` o `RAD-P2-OMITIDA` si otro proceso tiene el candado.
