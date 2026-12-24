# Modelo de datos

Describe dónde vive cada dato del sistema de recepción y radicación, qué tabla escribe cada paso, cómo se escribe sin conflictos, qué datos personales contiene cada tabla y el orden de magnitud de su volumen, del número de consultas y de los bytes que se consultan.

Fuente de verdad: `infra/bigquery/esquema.sql`, `infra/bigquery/retencion.sql`, los módulos de `radicacion/base_conocimiento/`, `radicacion/dominio/modelos.py` y los adaptadores de `radicacion/adaptadores/`.

## Motores

| Motor | Tipo | Dónde | Por qué |
|---|---|---|---|
| **BigQuery** (GoogleSQL) | Relacional analítico, administrado por Google y sin versión que mantener | El servicio en Google Cloud | El servicio trabaja por vueltas cortas; guarda historial y auditoría sin servidor que operar, y sirve para reportes |
| **SQLite 3**, con FTS5; la versión que trae Python | Relacional, en un archivo | Ambiente local, pruebas, herramienta local de pantallas y registro de trabajos del servicio de una sola instancia | No requiere instalación ni nube |
| **Firestore**, modo nativo (opcional) | Documentos, no relacional | Registro de trabajos del servicio con varias instancias | Muchos pedidos a la vez sobre una misma solicitud: cada cambio se escribe solo si el documento sigue como se leyó |

El esquema combina columnas, para filtrar y ordenar, con el modelo completo en una columna JSON (`datos`), y vectores en `fragmentos`, `ejemplos_clasificacion` y `ejemplos_reclasificacion`. Las relaciones son lógicas: ningún motor declara llaves foráneas. La unicidad la garantizan las huellas, los candados y las escrituras condicionadas.

## Visión general

| Almacén | Qué guarda | Escribe | Lee |
|---|---|---|---|
| **BigQuery** (un dataset por ambiente) | Base de conocimiento: `solicitudes`, `fragmentos`, `datos_extraidos`, `lecturas_completas` | P1 | P1 y P2 |
| | Lectura de cada página: `paginas_leidas` | P1 | Pantalla de lectura y operación |
| | Referencias para deduplicar: `referencias_recepcion` | P1 | P1 |
| | Cola de análisis: `cola_analisis` | P1 | P2 |
| | Casos: `casos` | P2 | P2 y P1 (número de radicado de un hilo) |
| | Auditoría: `eventos_auditoria` | P1 y P2 | P2 (motivos de los anexos en cuarentena) |
| | Exclusión de corridas: `candados_corrida` | P1 y P2 (su fila) | P1 y P2 |
| | Parámetros de negocio: `parametros_negocio` | El negocio (inserción manual) y el servicio (cambio de un interruptor) | El servicio |
| | Caché de la verificación externa: `verificaciones_externas` | P2 | P2 |
| | Ejemplos de clasificación: `ejemplos_clasificacion` y `ejemplos_lexico` (opcionales) | La carga (`cli cargar-ejemplos`) | P2 |
| | Reclasificaciones decididas: `ejemplos_reclasificacion` (opcional; mismo esquema más `respuesta`, la de Medicina Laboral seudonimizada) | La carga (`cli cargar-reclasificaciones`) | P2 |
| **BigQuery** (dataset de resguardo) | Instantáneas diarias de `eventos_auditoria` | La consulta programada del resguardo | Operación |
| **SQLite** (servicio; Firestore, opcional, para varias instancias) | Trabajos de la API, avance, solicitudes y entregas ([`servicio.md`](servicio.md#datos-y-retención)) | El servicio | El servicio |
| **Buzón de correo** (Microsoft Graph, solo lectura) | Originales de los anexos: no se copian; se vuelven a pedir por el id inmutable del mensaje | — | P1 (lectura y relectura) y P2 (radicación, adjuntos y formulario) |
| **Fuente institucional** (SGDEA, solo lectura) | Personas (con sus siniestros) y empresas por NIT; radicados existentes para la conciliación | — | P2 |
| **Réplica de SGDEA en BigQuery** (solo lectura, opcional) | Reclasificaciones de PQRD pendientes, radicados del formulario web y radicados anteriores de cada entidad ([`integracion_sgdea.md`](integracion_sgdea.md#6-réplica-de-sgdea-en-bigquery)) | — | P1 (reclasificaciones, con el flujo PQRD activo), P2 (cruce con el formulario web e historial de la entidad), el servicio (revisión del formulario web), la carga de los índices y la herramienta local de pantallas |
| **Registros públicos** (solo lectura, opcional) | Nombres y tipo de documento de personas; razón social y estado de empresas | — | P2 |

### Originales de los anexos

Los originales no se guardan. El gestor documental es su único repositorio: la radicación los adjunta.

- Al recibir, cada original se valida y se lee en memoria o en un temporal efímero de la instancia, y se descarta al terminar la lectura. Queda su constancia en `solicitudes.datos.anexos[]`: `sha256`, `nombre`, `tipo_mime_real`, `tamano_bytes` y `procedencia`.
- `procedencia` ubica el original en su canal: `id_externo` (en el correo, el id inmutable del mensaje en Microsoft Graph, que no cambia al moverlo de carpeta) y `posicion` (orden del adjunto en el mensaje; vacío para el texto propio de un mensaje complemento, `mensaje_<n>.txt`).
- Cuando hace falta otra vez (radicar cuando una persona confirma, subir adjuntos pendientes, releer o mostrar el original), se vuelve a pedir el mensaje al buzón, en solo lectura, y se toma la misma parte. Se usa solo si su `sha256` es el registrado.
- Los documentos internos de un comprimido, un correo adjunto o un PDF portafolio se extraen del contenedor raíz recuperado, igual que en la lectura.
- Un mensaje se baja una vez por operación, aunque traiga varios anexos. Una falla pasajera del buzón aplaza la radicación.
- Si el mensaje ya no está en el buzón o su contenido cambió, el caso no se radica sin los anexos que debe llevar: va a una persona con el motivo `anexo_original_no_disponible`.
- Los anexos bloqueados o en cuarentena no se suben ni se muestran; su constancia es la huella y la auditoría.
- Canales sin buzón: la API de solicitudes de otros sistemas trabaja sobre lo que el sistema que llama envía en cada solicitud; para reprocesar, ese sistema vuelve a enviar los anexos.

### Fuente institucional

Adaptadores: `radicacion/adaptadores/fuente_institucional_sgdea.py` (personas, siniestros y empresas) y `radicacion/adaptadores/sgdea_conciliacion.py` (radicados existentes). Son consultas HTTPS de solo lectura desde P2. El sistema no guarda copias de estas fuentes: lo que usa queda solo dentro del caso (`casos.datos.validacion.campos` con fuente `institucional`, y `casos.datos.conciliacion` con el radicado final).

### Ambiente local

Con `RAD_AMBIENTE=local` el modelo lógico es el mismo, sobre archivos en `.datos/`:

| Componente | Local |
|---|---|
| Base de conocimiento, cola, casos, referencias y candados | SQLite en `.datos/conocimiento.db` (FTS5 para palabras y vectores `float32` en BLOB) |
| Originales de los anexos | Temporal efímero del proceso mientras se procesan; después se vuelven a leer de la carpeta de entrada |
| Auditoría | `.datos/auditoria.jsonl`, solo agregar, con hash encadenado |
| Parámetros de negocio | `.datos/parametros.json` |

SQLite usa los mismos nombres de tabla y la misma semántica que BigQuery. Las diferencias son físicas:

| Tabla | SQLite |
|---|---|
| `solicitudes` | `id`, `datos`. Sin `relectura_pendiente`: se busca en el JSON (`json_each`) |
| `fragmentos` | Columnas de búsqueda (`id`, `solicitud_id`, `orden`, `padre_id`, `texto_compacto`) y el fragmento completo en `datos` (JSON). Palabras en la tabla virtual `fragmentos_fts` (puntaje bm25); vectores en `vectores`. Se actualiza en el lugar (upsert) |
| `datos_extraidos` | Único por `solicitud_id, campo, valor, fragmento_id`; el dato completo en `datos` (JSON) |
| `casos` | `solicitud_id`, `datos`, `actualizado_en`; los filtros leen el JSON (`json_extract`) |
| `lecturas_completas`, `cola_analisis` | Sin `fecha_recepcion` |
| `ejemplos_clasificacion` | Archivo aparte (`RAD_RUTA_EJEMPLOS`), con tablas `ejemplos`, `ejemplos_fts`, `vectores` y `meta` |
| `ejemplos_lexico` | Tabla `lexico` del mismo archivo |
| `ejemplos_reclasificacion` | Archivo aparte (`RAD_RUTA_EJEMPLOS_RECLASIFICACION`), con las mismas tablas y su propio léxico |
| `referencias_recepcion` | Sin `fecha_registro`; único por `huella, solicitud_id`; orden por `secuencia` |
| `verificaciones_externas` | Sin `fecha_consulta`; `datos` como texto JSON; orden por `secuencia`. Sin `RAD_LLAVE_SEUDONIMO`, la huella usa una llave fija de desarrollo |
| `paginas_leidas` | Sin `fecha_recepcion` ni `insertado_en`: una fila por `solicitud_id, documento_id, pagina`, que la lectura nueva reemplaza |
| `candados_corrida` | Igual que en BigQuery: filas `p1` y `p2` creadas con el esquema, `vence_en` y `actualizado_en` como momento UTC (texto ISO 8601 de formato fijo), toma y renovación por actualización condicionada, liberar es vencer (la fila queda) y sin la fila del job la toma falla con `CandadoNoInicializado` |
| `eventos_auditoria`, `parametros_negocio` | No existen: archivos JSONL y JSON |

La base local lleva su versión de esquema en `PRAGMA user_version`; con otra versión se rechaza al abrir (`BaseLocalDesactualizada`): se borra `.datos/conocimiento.db` y se vuelve a crear. Una tabla nueva se agrega sola a una base existente.

## Diagramas

### Entidad-relación

Las relaciones son lógicas: BigQuery no exige llaves. Todas las tablas de contenido se unen por `solicitud_id` y su partición `fecha_recepcion`.

![Modelo de datos](diagramas/modelo_datos.svg)

Fuente: [`diagramas/modelo_datos.mmd`](diagramas/modelo_datos.mmd).

### Ciclo de vida de los datos

![Ciclo de vida de los datos](diagramas/ciclo_de_datos.svg)

Fuente: [`diagramas/ciclo_de_datos.mmd`](diagramas/ciclo_de_datos.mmd).

| Paso | Etapa | Tabla u objeto | Operación |
|---|---|---|---|
| 1. Llegada y reanudación | P1 | `referencias_recepcion` | Consulta la huella del id externo; si existe, continúa la solicitud registrada (lee `solicitudes`) |
| 2. Registro | P1 | `solicitudes` | Huella y procedencia de cada anexo, sin el original · `MERGE` de la solicitud |
| 3. Deduplicación | P1 | `referencias_recepcion` · `solicitudes` | Inserta las huellas (id externo, contenido, hilo) y consulta las anteriores · `MERGE` con `duplicado_de` |
| 3b. Complemento del mismo hilo | P1 | `solicitudes` · `referencias_recepcion` | `MERGE` con los anexos nuevos · inserta las huellas del mensaje en la solicitud original |
| 4. Lectura prioritaria y completa | P1 | `fragmentos` · `paginas_leidas` · `datos_extraidos` · `solicitudes` | Lee el contenido ya registrado (una consulta) y los originales retenidos en memoria · inserta fragmentos, la lectura de cada página y datos · `MERGE` con el estado de lectura y los avisos de cada anexo |
| 5. Lectura completa | P1 | `lecturas_completas` | Inserta la marca |
| 6. Cola de análisis | P1 | `cola_analisis` | `MERGE`: inserta la solicitud o sube `lectura_version` (lectura nueva de un complemento) |
| 6b. Reclasificación recibida | P1 | `referencias_recepcion` | Inserta la huella `recibida` del id externo; al listar las pendientes, una consulta por página con las huellas de los ids listados |
| 6b. Relectura | P1 | `solicitudes` · buzón (solo lectura) · `fragmentos` · `paginas_leidas` · `datos_extraidos` · `cola_analisis` | Lista las que tienen `relectura_pendiente`, lee solo lo que quedó sin leer por tiempo y marca la cola si hay lectura nueva |
| 7. Solicitudes por analizar | P2 | `cola_analisis` · `casos` | Sin caso o con `lectura_version` mayor que `casos.lectura_evaluada` |
| 8. Reclamo del caso | P2 | `casos` | `MERGE` condicionado por versión (`reclamado_por`, `reclamado_hasta`) |
| 9. Análisis | P2 | `solicitudes` · `fragmentos` · `datos_extraidos` · `lecturas_completas` · `parametros_negocio` · `ejemplos_clasificacion` y `ejemplos_lexico` (opcionales) · SGDEA | Una consulta trae la solicitud y su contenido; búsqueda, citas y validación en memoria |
| 9b. Verificación externa (opcional) | P2 | `verificaciones_externas` · registros públicos | Una consulta por caso con las huellas que necesita; consulta los registros de lo que no está vigente; inserta las respuestas definitivas |
| 10. Radicación o formulario | P2 | buzón (solo lectura) · `casos` · SGDEA | Vuelve a pedir los originales y verifica su `sha256` · `MERGE` condicionado por versión. Igual cuando una persona radica lo confirmado o cierra sin radicar desde la API |
| 11. Pendientes | P2 | `casos` | Lista por estado y escribe con `MERGE` condicionado por versión |
| 12. Conciliación | P2 | `casos` · SGDEA | Lista los vencidos; consulta SGDEA; `MERGE` condicionado por versión |
| Transversal | P1 y P2 | `eventos_auditoria` | Inserta un evento por decisión |
| Transversal | P1 y P2 | `candados_corrida` | `UPDATE` de la fila de la etapa al tomar el turno, cada tercio de la vigencia y al soltarlo |
| Transversal | Negocio · servicio | `parametros_negocio` | El negocio inserta, y el servicio cuando una persona cambia un interruptor; el servicio lee los valores vigentes y los conserva 30 s |

## Convenciones comunes

- **Fecha de recepción y partición.** `Solicitud.recibido_en` es el momento en que el mensaje llegó al buzón (`receivedDateTime` de Microsoft Graph, en UTC); en canales sin ese dato, el de llegada al canal (en la fuente local, la modificación del archivo o `recibido_en` del JSON). No es el momento en que P1 lo descarga. De ella corren los plazos y la ventana de la conciliación, y su fecha UTC es la partición `fecha_recepcion` (un momento sin zona horaria se toma tal cual, como UTC). El momento del registro por P1 queda en el evento `p1.registro` de la auditoría (`momento`); no hay una columna aparte.
- **`require_partition_filter = TRUE`** en todas las tablas particionadas: una consulta sin filtro de partición falla.
- **Lectura del contenido de una solicitud.** Una sola consulta acotada a `fecha_recepcion = @fecha_recepcion AND solicitud_id = @solicitud_id` trae, en una fila, la solicitud (si no está en memoria), sus fragmentos con texto compactado, palabras y vector (última versión de cada uno), sus datos extraídos y la marca de lectura completa. Queda en una vista en memoria del proceso (`vista.py`, hasta 8 solicitudes; las menos usadas se descartan) sobre la que se resuelven las lecturas, los fragmentos citados, los padres y la búsqueda híbrida (canal exacto por subcadena del texto compactado, canal de palabras por prefijo de raíz y canal de significado por similitud coseno). Las escrituras del proceso actualizan la vista; una escritura sobre una solicitud cuya vista no estaba cargada obliga a leerla de nuevo. La fecha de cada solicitud se busca una vez (en `solicitudes`, dentro de la ventana de 730 días) o se toma de la lista de cola, y queda en memoria.
- **Casos escritos.** Un caso que el proceso escribió con éxito queda en memoria (hasta 256) y se relee de ahí: P2 es el único que escribe casos y corre en exclusión. Una escritura rechazada por versión o fallida lo descarta y la siguiente lectura va a la tabla. P1 nunca guarda casos en memoria.
- **Vector de cada consulta.** Las consultas de búsqueda del catálogo se repiten en cada caso: su vector se calcula una vez por proceso (`RecuperadorHibrido`, hasta 512 consultas).
- **Consultas de cola y listados.** Recorren la ventana `fecha_recepcion >= hoy − 730 días` leyendo solo columnas de estado: solicitudes por analizar y por releer, casos por estado y por conciliar, y radicados asociados.
- **Escritura de contenido.** `insert_rows_json` (streaming), solo agregar, en envíos de hasta 5 MB y 500 filas (BigQuery rechaza más de 10 MB); cada fila lleva un `row_id` (sha256) para la deduplicación de BigQuery, que es de mejor esfuerzo. La lectura toma la última versión con `QUALIFY ROW_NUMBER()`. No hay `UPDATE` ni `DELETE` sobre esas tablas en la operación normal. El streaming se cobra: con más volumen, la alternativa es la Storage Write API o las cargas por lotes.
- **Escritura de estado.** `MERGE` parametrizado sobre una partición (`solicitudes`, `cola_analisis`, `casos`), con el filtro en `WHEN NOT MATCHED BY SOURCE`: con la partición solo en el `ON`, BigQuery rechaza el `MERGE` que inserta. Un rechazo queda en el registro con la consulta, la tabla y el motivo; `UPDATE` condicionado en `candados_corrida`.
- **Seguridad del SQL.** Solo consultas parametrizadas; los nombres de proyecto, dataset y tabla se validan antes de llegar al SQL (`identificadores.py`).
- **Nombres y coherencia.** El dataset es `RAD_DATASET_BIGQUERY`; los nombres de tabla salen solo de `radicacion/base_conocimiento/tablas.py`. La prueba `tests/unit/test_esquema_coherente.py` ejecuta los adaptadores contra un cliente falso y comprueba que cada columna que escriben o consultan existe en `esquema.sql` con su tipo, que cada columna del esquema se usa y que la base local lleva los mismos nombres. `parametros_negocio.usuario` y `parametros_negocio.motivo` solo los escribe el cambio de un interruptor desde la API; la aplicación no los lee.
- **Tope y etiquetas de costo.** Toda consulta del servicio (base de conocimiento, auditoría y parámetros) pasa por `EjecutorBigQuery` (`consultas_bigquery.py`): lleva `maximum_bytes_billed` (`RAD_BIGQUERY_MAX_BYTES`, 1 GiB por omisión) y las etiquetas `job` (`p1`, `p2` o `carga`), `fase` (`recepcion`, `relectura`, `analisis`, `pendientes`, `conciliacion`, `candado` o `general`) y `consulta` (operación del adaptador: `contenido`, `caso`, `guardar_caso`, `cola`, `referencias`, …). La consulta de costo por etiqueta está en [`operacion.md`](operacion.md#costo-por-job-fase-y-consulta).
- **Exclusión.** Cada etapa corre con un candado ([`candados_corrida`](#candados_corrida)), así cada tabla recibe las escrituras de una sola instancia por etapa. Dentro de cada etapa el paralelismo es interno (`RAD_CASOS_A_LA_VEZ`, 5 por omisión) y los mensajes de un mismo hilo nunca se atienden a la vez. Un conflicto de escritura concurrente de BigQuery (`could not serialize access`, `concurrent update`) se trata como falla transitoria: el mensaje o el caso queda para la vuelta siguiente.

## Tablas

Las columnas con datos personales llevan policy tags (column-level security) con tres niveles; la taxonomía y el acceso los define la entidad, y se aplican como se indica en [Ambiente nuevo](#ambiente-nuevo):

| Nivel | Columnas |
|---|---|
| `dato_personal_sensible`: contenido de la solicitud, incluida la salud | `solicitudes.datos`; `fragmentos.texto`, `fragmentos.texto_compacto`, `fragmentos.palabras`, `fragmentos.vector`; `datos_extraidos.valor`, `datos_extraidos.cita`; `casos.datos`; `ejemplos_clasificacion.texto`, `ejemplos_clasificacion.vector`, `ejemplos_reclasificacion.texto`, `ejemplos_reclasificacion.respuesta`, `ejemplos_reclasificacion.vector` (seudonimizados, pero con contenido de salud) |
| `dato_personal`: nombres de documentos, de funcionarios o de un registro público | `fragmentos.documento_nombre`, `paginas_leidas.documento_nombre`, `datos_extraidos.documento_nombre`, `eventos_auditoria.actor`, `parametros_negocio.usuario`, `verificaciones_externas.datos` |
| `seudonimo`: huellas sin el valor en claro | `casos.huella_documento` (HMAC con llave), `referencias_recepcion.huella`, `verificaciones_externas.huella` (HMAC con llave) |

### `solicitudes`

**Propósito.** Una fila por solicitud: lo recibido por cualquier canal, normalizado, con la huella y la procedencia de sus originales. Es la unidad de trabajo.

**Escribe:** P1. **Lee:** P1 (reanudación, hilo, lectura, complementos) y P2 (análisis, validación, radicación, formulario y conciliación).

| Columna | Tipo | Obligatoria | Descripción |
|---|---|---|---|
| `solicitud_id` | STRING | Sí | Identificador (`sol_…`) |
| `fecha_recepcion` | DATE | Sí | Partición: fecha (UTC) de llegada al buzón o al canal |
| `datos` | JSON | Sí | Modelo `Solicitud` completo |
| `relectura_pendiente` | BOOL | No | Columna de cola: algún anexo tiene partes sin leer por tiempo que P1 vuelve a leer (`anexos[].relectura.pendiente`). La escribe cada `MERGE` de la solicitud |

Estructura de `datos` (`Solicitud`):

| Campo | Contenido |
|---|---|
| `id`, `canal`, `recibido_en`, `estado` | Identidad, canal (`correo`, `formulario_web`, `ventanilla`, `reclasificacion_pqrd`, `hilo_cerrado_sin_radicar` u `otro`), llegada al buzón o al canal y estado (`recibida`; el avance se lleva en la cola de análisis y en el caso) |
| `enviado_en` | Fecha del encabezado `Date` del correo |
| `remitente`, `remitente_nombre`, `asunto`, `cuerpo` | Correo o identificador del remitente, su nombre visible en el canal, asunto y texto normalizados, completos |
| `campos` | Campos estructurados del formulario web (nombre → valor) |
| `anexos[]` | `id`, `nombre`, `tipo_mime_declarado`, `tipo_mime_real`, `tamano_bytes`, `procedencia` (`id_externo`, `posicion`), `sha256`, `bloqueado`, `hallazgo_firma` (firma alterada, con algoritmo débil o revocada: el anexo se lee y se sube, y el caso va a revisión humana), `texto_oculto` (texto invisible con datos u órdenes: no se usa y el caso va a revisión humana), `id_sgdea`, `lectura` (`leido`, `protegido`, `danado`, `ilegible`, `no_soportado`, `incompleto`, `error_lectura`, `bloqueado`), `relectura` (solo con partes sin leer por tiempo: `partes[]` con `documento_id`, `pagina`, `corte`, `hasta` e `intentos`; `lectura_sin_tiempo`, el estado del anexo sin contar esas partes; `pendiente`, si a alguna le quedan intentos), `avisos` (códigos que dejó la lectura del anexo y de los documentos que trae dentro, sin repetir y en el orden en que aparecieron: `pagina_en_blanco`, `baja_calidad`, `texto_omitido`, `campo_ocr_dudoso`, `documento_desbloqueado`, `firma_valida`, `texto_oculto_omitido`, `excedido`, `error_lectura`, …) |
| `id_externo` | Id del mensaje en el canal |
| `clave_deduplicacion` | Huella del contenido (sha256) |
| `duplicado_de` | Solicitud original si es un duplicado |
| `instruccion_oculta` | La validación de seguridad halló instrucciones dirigidas a la IA: nunca se obedecen y el caso va a revisión |
| `reclasificacion` | Solo en una reclasificación de PQRD: id y estado en SGDEA, número y fecha del radicado de PQRD, motivo, valores prellenados, asunto y correo originales, documentos del radicado (nombre, formato y tamaño), radicados de Medicina Laboral relacionados y correos ya recibidos del mismo original |
| `hilo_cerrado` | Caso del mismo hilo de correo cerrado sin radicar: esta solicitud no lo reabre, entra como nueva y va al radicador con el motivo `hilo_cerrado_sin_radicar` |
| `reclasificaciones` | Reclasificaciones de PQRD del mismo original que este correo: cuando el correo se radica, su número pasa a la propuesta de cada una |
| `hilo_ajeno` | Caso del mismo hilo de correo que envió otra dirección: esta solicitud no lo modifica, entra como nueva y va al radicador con el motivo `hilo_de_otro_remitente` |
| `autenticacion_remitente` | Lo que el servidor que recibió el correo verificó del remitente: `pasa`, `interna` (buzón de la propia organización), `falla` o `dudosa` (hay resultados y ninguno prueba el dominio). Vacío si el canal no lo informa |
| `respuesta_automatica` | Encabezado del correo que lo marca como respuesta automática, rebote o acuse (`auto_submitted`, `x_auto_response_suppress`, `precedence`, `x_autoreply`, `informe_de_entrega`, `remitente_de_sistema`): se analiza igual, queda como «no corresponde: respuesta automática» y nunca se radica solo. Vacío si no lo trae |

El HTML original del cuerpo (`cuerpo_html`) solo sirve a la validación de seguridad de P1 y no se guarda: después de validar se descarta. `cuerpo` es la parte de texto del correo, salvo que sea pobre frente al HTML (menos de la mitad de sus palabras, o un relleno conocido como «use un visor HTML»): entonces es el texto visible del HTML, y la parte de texto apartada (`cuerpo_texto_plano`) sigue en la validación de seguridad y tampoco se guarda. Ningún paso posterior lo usa (la lectura, P2, la radicación y el formulario trabajan con `cuerpo`), y una solicitud retomada no se vuelve a validar.

**Llave lógica:** `solicitud_id` (con `fecha_recepcion`). Es el padre de todas las tablas de contenido y del caso.

**Partición y clúster:** `PARTITION BY fecha_recepcion`, `CLUSTER BY solicitud_id`. La lectura por solicitud lee una partición y solo los bloques de esa solicitud. La búsqueda de la fecha de una solicitud recorre la ventana leyendo solo `fecha_recepcion` y `solicitud_id`; el listado de solicitudes por releer, solo esas dos columnas y `relectura_pendiente`.

**Escritura:** `MERGE` sin condición de versión (gana la última escritura). Una solicitud la escribe solo P1, que corre en exclusión; las escrituras de complementos y del estado de lectura de los anexos se serializan dentro del proceso.

**Datos personales:** sí, en `datos` (remitente y su nombre visible, asunto, cuerpo, campos del formulario y nombres de los anexos). Protección: policy tag `dato_personal_sensible`, acceso solo a la cuenta del servicio, lectura siempre acotada a una solicitud; la IA no consulta BigQuery.

### `fragmentos`

**Propósito.** Texto leído de cada documento, dividido por estructura (título, párrafo, tabla, campo), con su origen, su calidad de lectura y lo que usa la búsqueda.

**Escribe:** P1. **Lee:** P1 (fragmentación incremental, conteos de auditoría) y P2 (búsqueda híbrida, contexto de la IA, verificación de citas, texto para las reglas de asignación), siempre en la consulta de contenido de la solicitud.

| Columna | Tipo | Obligatoria | Descripción |
|---|---|---|---|
| `fragmento_id` | STRING | Sí | Identificador (`frg_…`) |
| `solicitud_id` | STRING | Sí | Solicitud |
| `fecha_recepcion` | DATE | Sí | Partición |
| `documento_id` | STRING | Sí | `cuerpo`, `campos` o el id del anexo |
| `documento_nombre` | STRING | Sí | Nombre del documento |
| `tipo_documento` | STRING | Sí | `cuerpo`, `campos_formulario` o `anexo` |
| `pagina` | INT64 | No | Página de origen |
| `orden` | INT64 | Sí | Orden dentro de la solicitud |
| `tipo` | STRING | Sí | `titulo`, `parrafo`, `tabla` o `campo` |
| `texto` | STRING | Sí | Texto literal |
| `padre_id` | STRING | No | Fragmento título del que depende (recuperación padre-hijo) |
| `sospechoso` | BOOL | Sí | Contiene patrones de instrucción oculta: se cita, nunca se obedece |
| `origen_texto` | STRING | No | `nativo`, `ocr`, `ocr_reintento` o `vision` |
| `confianza_lectura` | FLOAT64 | No | Confianza del OCR de la página (0 a 1) |
| `requiere_revision` | BOOL | No | Lectura dudosa: un dato citado de aquí no es definitivo |
| `texto_compacto` | STRING | Sí | Texto normalizado para el canal exacto de la búsqueda |
| `palabras` | ARRAY<STRING> | No | Palabras normalizadas (hasta 400) para el canal de palabras |
| `vector` | ARRAY<FLOAT64> | No | Vector del fragmento para el canal de significado (768 dimensiones con Vertex AI) |
| `modelo_vector` | STRING | No | Modelo y versión que produjo el vector (`text-multilingual-embedding-002` en GCP). Un vector de otro modelo no se usa: tras un cambio de modelo el fragmento sigue en los canales exacto y de palabras |
| `insertado_en` | TIMESTAMP | Sí | Versión: la lectura toma la más reciente por `fragmento_id` |

**Llave lógica:** `fragmento_id` (última versión por `insertado_en`). Relación: `solicitud_id` → `solicitudes`; `padre_id` → `fragmentos`; referenciado por `datos_extraidos.fragmento_id` y por las evidencias dentro de `casos.datos`.

**Partición y clúster:** `PARTITION BY fecha_recepcion`, `CLUSTER BY solicitud_id, documento_id`. Toda lectura filtra partición y solicitud (la de un fragmento sin solicitud, que la operación no usa, recorre la ventana).

**Sin índice vectorial.** La búsqueda siempre se limita a una solicitud (decenas o pocos cientos de fragmentos) y se resuelve en memoria; el sistema no busca en todo el corpus (la IA nunca ve otros casos).

**Escritura:** solo inserción por lotes; los fragmentos nuevos de una fase se agregan y los existentes no se reescriben. El `row_id` es la huella de solicitud, id y texto.

**Datos personales:** sí. `texto`, `texto_compacto` y `palabras` contienen el contenido de los documentos (identificación, salud, contacto); `vector` se deriva de ese texto (policy tag `dato_personal_sensible`); `documento_nombre` puede contener nombres de personas (`dato_personal`). Lectura acotada a una solicitud; la IA solo recibe fragmentos de su solicitud delimitados como datos.

### `paginas_leidas`

**Propósito.** Cómo se leyó cada página de cada anexo y de cada documento que trae dentro, también las que no dieron texto o quedaron sin leer: lo que muestra la pantalla «Lectura y análisis» por página (escaneada o con texto nativo, giro, porcentaje de lectura, borrosa, método) se reconstruye de aquí; los avisos de cada anexo están en `solicitudes.datos.anexos[]` (`lectura`, `texto_oculto`, `relectura`, `avisos`).

**Escribe:** P1, en cada fase de lectura y en la relectura. **Lee:** la consulta de la lectura de una solicitud (`paginas_leidas`) y la operación. P2 no la lee.

| Columna | Tipo | Obligatoria | Descripción |
|---|---|---|---|
| `solicitud_id` | STRING | Sí | Solicitud |
| `fecha_recepcion` | DATE | Sí | Partición |
| `documento_id` | STRING | Sí | Id del anexo, o del documento dentro de él (`anx_…:1`), como en `fragmentos` |
| `documento_nombre` | STRING | Sí | Nombre del documento (`anexo.zip > carta.pdf` para uno interno) |
| `pagina` | INT64 | No | Página, desde 1; vacía en un documento sin páginas |
| `total_paginas` | INT64 | No | Páginas del documento |
| `origen_texto` | STRING | Sí | `nativo` (texto del archivo), `ocr`, `ocr_reintento` o `vision`; una página escaneada que no se pudo leer queda en `ocr` |
| `estado` | STRING | Sí | `aceptada`, `baja_calidad`, `vacia` o `sin_leer` |
| `motivo` | STRING | No | Causa de la baja calidad o de la página vacía (`en_blanco`, `texto_omitido`, `confianza_baja`, …) o de que quedara sin leer (`tiempo_ocr`, `limite_tiempo_solicitud`, `max_paginas_ocr_anexo`, `error_lectura`) |
| `confianza_lectura` | FLOAT64 | No | Confianza media del OCR de la página (0 a 1); vacía con texto nativo |
| `requiere_revision` | BOOL | Sí | Lectura dudosa |
| `giro` | INT64 | Sí | Grados que se giró la página para leerla |
| `insertado_en` | TIMESTAMP | Sí | Versión: la lectura toma la más reciente por `documento_id, pagina` |

**Llave lógica:** `solicitud_id, documento_id, pagina` (última versión por `insertado_en`). Una página que quedó sin leer por tiempo y se lee en la relectura tiene una fila nueva que reemplaza la anterior.

**Partición y clúster:** `PARTITION BY fecha_recepcion`, `CLUSTER BY solicitud_id, documento_id`. La lectura es de una solicitud.

**Escritura:** solo inserción por streaming, al final de cada fase; no entra en la consulta de contenido de la solicitud.

**Datos personales:** `documento_nombre` puede contener nombres de personas (`dato_personal`). No guarda texto.

### `datos_extraidos`

**Propósito.** Datos clave encontrados por las reglas de P1, cada uno con su evidencia (fragmento y cita literal). Son candidatos: P2 decide el rol y valida.

**Escribe:** P1. **Lee:** P1 (para no repetir datos ya extraídos) y P2 (contexto de la IA, validación y huella de entrada del caso).

| Columna | Tipo | Obligatoria | Descripción |
|---|---|---|---|
| `solicitud_id` | STRING | Sí | Solicitud |
| `fecha_recepcion` | DATE | Sí | Partición |
| `campo` | STRING | Sí | Nombre estable del dato (`documento_identidad`, `nit`, `numero_siniestro`, `fecha`, `fecha_dictamen`, `correo`, …) |
| `valor` | STRING | Sí | Valor normalizado |
| `fragmento_id` | STRING | Sí | Fragmento citado |
| `documento_nombre` | STRING | Sí | Documento de la evidencia |
| `pagina` | INT64 | No | Página de la evidencia |
| `cita` | STRING | Sí | Texto literal del fragmento que soporta el dato |
| `insertado_en` | TIMESTAMP | Sí | Versión |

Todo lo de esta tabla lo extraen las reglas de P1 con la cita comprobada contra el fragmento: al leer, el dato vuelve con método `regla` y verificado. Por eso no se guardan columnas de método ni de verificación.

**Llave lógica:** `solicitud_id, campo, valor, fragmento_id`. La lectura deduplica por esa llave, conserva la versión más reciente y ordena por la primera inserción.

**Partición y clúster:** `PARTITION BY fecha_recepcion`, `CLUSTER BY solicitud_id, campo`. Toda lectura es de una solicitud, dentro de la consulta de contenido.

**Escritura:** solo inserción; P1 solo agrega pares `campo`-`valor` que la solicitud no tenía.

**Datos personales:** sí. `valor` y `cita` (documentos, NIT, correos, fechas, siniestros; `dato_personal_sensible`) y `documento_nombre` (`dato_personal`).

### `lecturas_completas`

**Propósito.** Marca de que P1 terminó la lectura completa de la solicitud. Evita repetir la lectura al retomar una corrida y le indica a P2 si el contexto está completo.

**Escribe:** P1. **Lee:** P1 y P2 (cuentan filas de la solicitud en la consulta de contenido).

| Columna | Tipo | Obligatoria | Descripción |
|---|---|---|---|
| `solicitud_id` | STRING | Sí | Solicitud |
| `fecha_recepcion` | DATE | Sí | Partición |

**Llave lógica:** `solicitud_id` (puede haber más de una fila; basta con que exista una). El momento de la marca queda en el evento `p1.lectura` · `lectura_completa` de la auditoría.

**Partición y clúster:** `PARTITION BY fecha_recepcion`, `CLUSTER BY solicitud_id`.

**Escritura:** solo inserción.

**Datos personales:** no.

### `cola_analisis`

**Propósito.** Cola entre P1 y P2: una fila por solicitud lista para análisis. Cada marca de P1 (lectura completa o lectura nueva de un complemento) sube `lectura_version`; P2 atiende las solicitudes sin caso o con `lectura_version` mayor que `casos.lectura_evaluada`.

**Escribe:** P1. **Lee:** P2.

| Columna | Tipo | Obligatoria | Descripción |
|---|---|---|---|
| `solicitud_id` | STRING | Sí | Solicitud |
| `fecha_recepcion` | DATE | Sí | Partición |
| `lectura_version` | INT64 | Sí | 1 al entrar; +1 en cada marca |
| `actualizado_en` | TIMESTAMP | Sí | Orden de atención (las más antiguas primero) |

**Llave lógica:** `solicitud_id` (con `fecha_recepcion`). Relación 1 a 0..1 con `solicitudes`; se compara con `casos.lectura_evaluada`.

**Partición y clúster:** `PARTITION BY fecha_recepcion`, `CLUSTER BY solicitud_id`. La consulta de P2 recorre la ventana leyendo `solicitud_id`, `fecha_recepcion`, `lectura_version` y `actualizado_en`, unida con `casos` por partición y solicitud.

**Escritura:** `MERGE` que inserta con versión 1 o incrementa la versión en la misma sentencia.

**Datos personales:** no.

### `casos`

**Propósito.** Estado completo del trabajo de P2 sobre una solicitud: sugerencia, validación, decisión, asignación, radicación, envío al formulario y conciliación. Las columnas de cola se materializan en cada escritura para que los listados no lean el JSON.

**Escribe:** P2. **Lee:** P2; P1 (número de radicado de una solicitud y si está cerrada sin radicar, para decidir duplicados y complementos de un hilo); la evaluación de calidad con `--conciliacion` (casos radicados).

| Columna | Tipo | Obligatoria | Descripción |
|---|---|---|---|
| `solicitud_id` | STRING | Sí | Solicitud |
| `fecha_recepcion` | DATE | Sí | Partición |
| `estado` | STRING | Sí | `en_analisis`, `asignada`, `aplazada`, `radicada`, `enviada_formulario`, `esperando_documento`, `propuesta` (reclasificación de PQRD: no se radica), `cerrada_sin_radicar` o `error` |
| `datos` | JSON | Sí | Modelo `Caso` completo |
| `lectura_evaluada` | INT64 | No | Versión de lectura de P1 ya atendida |
| `conciliacion` | STRING | No | `pendiente`, `conciliada` o `sin_conciliar` |
| `proxima_conciliacion` | TIMESTAMP | No | Próxima consulta del radicado final |
| `adjuntos_pendientes` | INT64 | No | Adjuntos del radicado sin confirmar |
| `formulario_enviado` | BOOL | No | Envío al formulario confirmado |
| `numero_radicado` | STRING | No | Radicado asociado (conciliado o de una radicación exitosa por API) |
| `actualizado_en` | TIMESTAMP | Sí | Última escritura; orden de los listados |
| `proximo_envio_formulario` | TIMESTAMP | No | Próximo envío al formulario; NULL si ya se envió o se agotaron los intentos |
| `huella_documento` | STRING | No | HMAC-SHA256, con la llave `RAD_LLAVE_SEUDONIMO`, del documento del afectado normalizado |

Estructura de `datos` (`Caso`):

| Campo | Contenido |
|---|---|
| `solicitud_id`, `estado`, `estado_desde` | Identidad y estado actual |
| `version` | Contador de escrituras (bloqueo optimista) |
| `reclamado_por`, `reclamado_hasta` | Corrida de P2 que trabaja el caso y vencimiento del reclamo |
| `sugerencia` | Respuesta de la IA: `tipo_gestion`, `subtipo`, `datos[]` (dato con evidencia), `confianza`, `justificacion`, `evidencias_clasificacion[]`, `discrepancias[]` (campos en que el cuerpo y un anexo dicen cosas distintas) |
| `validacion` | `valido`, `datos_verificados[]`, `datos_pendientes[]`, `observaciones[]`, `confianza_ajustada`, `campos[]` (por campo: `campo`, `obligatorio`, valor, fuente, método, evidencia, validación, confianza, advertencias) |
| `origen_decision`, `motivos_revision[]` | `automatica` o `radicador` y códigos de `MotivoRevision` |
| `huella_entrada`, `lectura_evaluada` | Información evaluada (sin cambios no se reevalúa) y versión de lectura atendida |
| `asignacion` | `area`, `codigo_oficina`, `regla_aplicada`, `detalle` |
| `radicacion` | `exitoso`, `numero_radicado`, `desenlace`, `motivo`, `error`, `rechazos[]`, `id_sgdea`, `adjuntos_pendientes[]`, `intentos_adjuntos`, `intentos_verificacion`, `enviado_en`, `observaciones[]`, `anexos_incluidos[]` |
| `formulario_enviado_en`, `intentos_formulario`, `proximo_envio_formulario`, `anexos_formulario[]` | Envío al formulario de SGDEA |
| `conciliacion` | `estado`, `desde`, `proxima_consulta`, `intentos`, `motivo`, `metodo`, `origen`, `numero_radicado`, `expediente`, `estado_final`, `usuario`, `radicado_en`, `valores_finales`, `comparacion`, `conciliada_en` |
| `propuesta` | Solo en `propuesta` (reclasificación de PQRD): `decision` (`aprobar` o `rechazar_no_ml`), `numero_pqrd`, `pertinencia` (si corresponde, confianza, motivo y reclasificaciones parecidas y rechazadas), `tipo_gestion`, `confianza_tipo`, `tipo_solicitud`, radicados relacionados (`duplicados`), correos del mismo original (`correos`) y sus radicados (`radicados_por_correo`), y lo confirmado, corregido, distinto, completado y faltante frente al prellenado (`confirmados`, `cambios`, `diferencias`, `completados`, `faltantes`) |
| `cierre` | Solo en `cerrada_sin_radicar`: `causa` (código de `MotivoRevision`: `no_corresponde_al_area`), `tipo_gestion` y `subtipo` (trámite y categoría, si se saben), `actor` (el radicador que lo confirmó), `cerrado_en` y `estado_previo`. Al cerrar, `conciliacion` y `proximo_envio_formulario` quedan vacíos: el caso sale de los pendientes y de la conciliación |

**Llave lógica:** `solicitud_id` (con `fecha_recepcion`). Relación 1 a 0..1 con `solicitudes`.

**Partición y clúster:** `PARTITION BY fecha_recepcion`, `CLUSTER BY estado, conciliacion, solicitud_id`. Los listados de P2 filtran por estado (pendientes) o por conciliación (casos por conciliar); el agrupamiento por esas columnas reduce los bloques leídos dentro de la ventana. El caso completo se lee después solo para los casos listados, por sus particiones exactas.

**Escritura y concurrencia:** condicionada por versión: actualiza solo si `datos.version` guardada es la esperada. Con versión 0 es un `MERGE` que también inserta; con las demás, un `UPDATE`. Cada escritura sube la versión; si no se aplica, la operación se considera un conflicto y no se escribe. Antes de trabajar un caso, P2 lo reclama (`reclamado_por`, `reclamado_hasta`) con la misma condición: dos corridas traslapadas nunca trabajan el mismo caso, y un reclamo vencido se puede retomar.

**Huella del documento.** Permite encontrar otros casos con conciliación pendiente del mismo afectado (`conciliaciones_pendientes_por_documento`) sin guardar ni consultar el documento en claro. Es un HMAC-SHA256 con la llave `RAD_LLAVE_SEUDONIMO` (Secret Manager, 32 bytes o más, solo para P2): sin la llave no se puede recalcular a partir de un número de documento. La calcula solo la aplicación (`BaseConocimientoBigQuery.huella_documento`), en cada escritura del caso. Si cambia la llave, las huellas de los casos con conciliación pendiente se recalculan con el servicio detenido y la llave nueva configurada: `python -m radicacion.app.cli recalcular-huellas` con la imagen, la cuenta y la configuración del servicio (imprime los casos actualizados; se puede repetir).

**Datos personales:** sí. En `datos`: valores y citas de la sugerencia y de la validación (documentos, nombres, contacto, ubicación, género, fecha de nacimiento cuando vienen de la fuente institucional), valores finales y usuario de la conciliación (`dato_personal_sensible`). `huella_documento` es un seudónimo (`seudonimo`). Lectura por caso; los listados no leen el JSON.

### `candados_corrida`

**Propósito.** Exclusión entre instancias por etapa: una fila por etapa (columna `job`). La tarea del servicio con el candado vigente trabaja y las de otras instancias esperan su turno; una etapa ejecutada por separado que lo encuentra tomado termina sin trabajar.

**Escribe y lee:** P1 (fila `p1`) y P2 (fila `p2`).

| Columna | Tipo | Obligatoria | Descripción |
|---|---|---|---|
| `job` | STRING | Sí | `p1` o `p2` |
| `corrida_id` | STRING | Sí | Ejecución que tiene el candado |
| `vence_en` | TIMESTAMP | Sí | Vencido: cualquier ejecución puede tomarlo |
| `actualizado_en` | TIMESTAMP | Sí | Última toma, renovación o liberación. La corrida que encuentra el candado ocupado registra en el log la corrida que lo tiene, desde cuándo y hasta cuándo; también la usa la consulta de estado del candado de [`operacion.md`](operacion.md#estado-del-candado) |

**Llave lógica:** `job`. Las dos filas las crea la carga inicial del esquema; el adaptador nunca las inserta y, si falta la fila, la corrida termina con `CandadoNoInicializado`.

**Partición y clúster:** ninguno (dos filas).

**Escritura y concurrencia:** `UPDATE` condicionado: tomar solo si venció o ya es de la corrida; renovar y liberar solo si es de la corrida; liberar es vencer (la fila queda). Una escritura concurrente perdida equivale a no tomar el candado. La vigencia es `RAD_CANDADO_CORRIDA_S` (1.200 s por omisión) y se renueva cada tercio.

**Datos personales:** no.

### `referencias_recepcion`

**Propósito.** Huellas de recepción para deduplicar entre corridas e instancias: id externo del mensaje, contenido (clave de deduplicación), hilo y original citado (traslado; una reclasificación de PQRD registra una por cada tramo de las 24 horas anteriores al PQRD). Una reclasificación que terminó la recepción registra además la huella `recibida` de su id externo: la fuente la salta en las corridas siguientes.

**Escribe y lee:** P1.

| Columna | Tipo | Obligatoria | Descripción |
|---|---|---|---|
| `huella` | STRING | Sí | sha256 de la capa y el valor (sin el valor en claro); la capa va dentro de la huella |
| `solicitud_id` | STRING | Sí | Solicitud que registró la huella |
| `fecha_registro` | DATE | Sí | Partición: fecha (UTC) del registro |
| `registrado_en` | TIMESTAMP | Sí | Orden: la más antigua es la original |

**Llave lógica:** `huella, solicitud_id`. La consulta devuelve, por huella, las solicitudes en orden de registro (hasta 5).

**Partición y clúster:** `PARTITION BY fecha_registro`, `CLUSTER BY huella`. La consulta es por huella dentro de la ventana de 730 días: recorre las particiones de la ventana y el agrupamiento por huella limita los bloques leídos.

**Escritura:** solo inserción; la consulta deduplica por `huella, solicitud_id`. La solicitud se guarda antes de registrar sus huellas: una referencia siempre apunta a una solicitud existente.

**Datos personales:** no en claro (`seudonimo`). Las huellas son de identificadores del canal y del contenido completo.

### `verificaciones_externas`

**Propósito.** Caché de la verificación externa de identidad: respuesta de un registro público para un tipo y un número de documento, o para un NIT ([`arquitectura.md`](arquitectura.md#resolución-de-campos)). Evita pagar dos veces la misma consulta dentro de la vigencia.

**Escribe y lee:** P2, solo con `RAD_VERIFICACION_EXTERNA=true`.

| Columna | Tipo | Obligatoria | Descripción |
|---|---|---|---|
| `huella` | STRING | Sí | HMAC-SHA256 con `RAD_LLAVE_SEUDONIMO` de la clase (persona o empresa), el tipo y el número normalizados; sin el número en claro |
| `fecha_consulta` | DATE | Sí | Partición: fecha (UTC) de la consulta |
| `consultado_en` | TIMESTAMP | Sí | Orden: la más reciente es la vigente |
| `datos` | JSON | Sí | `resultado` (`registrada` o `no_registrada`), `fuente` y, si está registrada, `tipo`, `nombres` y `apellidos`, o `razon_social` y `estado` |

**Llave lógica:** `huella`. La lectura toma, en una consulta por caso, la fila más reciente de cada huella del caso con `consultado_en` dentro de la vigencia (`RAD_VERIFICACION_VIGENCIA_DIAS`), con `QUALIFY ROW_NUMBER()`.

**Partición y clúster:** `PARTITION BY fecha_consulta`, `CLUSTER BY huella`. La consulta filtra las particiones de la vigencia.

**Escritura:** solo inserción, por streaming, con `row_id`. Solo respuestas definitivas: una consulta sin respuesta no se guarda y se vuelve a intentar en el caso siguiente. Si cambia `RAD_LLAVE_SEUDONIMO`, las huellas cambian: las filas anteriores dejan de encontrarse y vencen con su retención.

**Datos personales:** `datos` lleva nombres o razón social de un registro público (`dato_personal`); `huella` es un seudónimo (`seudonimo`). No hay datos de contacto.

### `eventos_auditoria`

**Propósito.** Historial de decisiones de P1 y P2 (registro, seguridad, lectura, sugerencia, validación, confianza, asignación, radicación, formulario, conciliación), solo inserción.

**Escribe:** P1 y P2. **Lee:** P2 (motivo bloqueante de cada anexo en cuarentena, desde los eventos `p1.seguridad`, al radicar o enviar al formulario) y la verificación de integridad (`cli auditoria`: los eventos de una solicitud, o todos los de un rango de `fecha_evento`, que lee solo esas particiones).

| Columna | Tipo | Obligatoria | Descripción |
|---|---|---|---|
| `evento_id` | STRING | Sí | Identificador (`evt_…`) |
| `solicitud_id` | STRING | Sí | Solicitud |
| `fecha_evento` | DATE | Sí | Partición: fecha del evento |
| `etapa` | STRING | Sí | `p1.registro`, `p1.seguridad`, `p1.lectura`, `p2.sugerencia`, `p2.validacion`, `p2.radicacion`, `p2.conciliacion`, … |
| `accion` | STRING | Sí | Acción registrada (enmascarada) |
| `actor` | STRING | Sí | `sistema` o `ia` (el modelo admite también el usuario de una persona) |
| `momento` | TIMESTAMP | Sí | Momento del evento |
| `detalle` | JSON | No | Datos de la decisión: conteos, códigos, campos, confianzas, motivos; enmascarado |
| `sello` | STRING | Sí | HMAC-SHA256 del evento canónico con la llave `RAD_LLAVE_AUDITORIA` |

**Llave lógica:** `evento_id` (también `row_id` de la inserción). Relación: `solicitud_id` → `solicitudes`.

**Partición y clúster:** `PARTITION BY fecha_evento`, `CLUSTER BY solicitud_id, etapa`. La lectura es por solicitud dentro de una ventana de 400 días.

**Escritura e integridad:** solo inserción. Con varias instancias no hay una cadena única: la alteración se detecta recalculando el sello. IAM no impide modificar ni borrar filas (ver [Protección de la auditoría](despliegue.md#protección-de-la-auditoría)): cualquier cambio distinto de la inserción dispara la alerta `RAD-AUDITORIA-MODIFICADA`, y lo borrado o modificado se recupera de la instantánea diaria del dataset de resguardo o con el time travel.

**Datos personales:** no en claro. `detalle` y `accion` se enmascaran antes de escribir (correos, documentos, NIT, teléfonos, direcciones, nombres con disparadores y claves sensibles del diccionario). `actor` puede contener el usuario de una persona (`dato_personal`).

### `parametros_negocio`

**Propósito.** Parámetros de negocio ajustables sin despliegue, con historial: cada cambio es una fila con autor y motivo.

**Escribe:** el negocio, con su usuario (inserción manual), y el servicio cuando una persona cambia un interruptor con la API ([`servicio.md`](servicio.md#interruptores)). **Lee:** el servicio, con una vigencia de 30 s en el proceso.

| Columna | Tipo | Obligatoria | Descripción |
|---|---|---|---|
| `nombre` | STRING | Sí | `umbral_confianza`, `asignacion_automatica_activa`, `dias_maximos_conciliacion`, `proceso_automatico`, `radicar_activo` o `mover_correos` (rangos y valores por defecto en [`configuracion.md`](configuracion.md#parámetros-de-negocio)) |
| `valor` | JSON | Sí | Número o booleano |
| `vigente_desde` | TIMESTAMP | Sí | Desde cuándo rige |
| `usuario` | STRING | Sí | Quién hizo el cambio; desde la API, `<sistema>/<persona>` (la aplicación no lo lee) |
| `motivo` | STRING | Sí | Por qué, con los datos personales enmascarados si viene de la API (la aplicación no lo lee) |

**Llave lógica:** `nombre, vigente_desde`. El valor vigente de cada parámetro es la fila más reciente con `vigente_desde <= ahora`. Un valor de tipo inválido o fuera de rango se descarta y se conserva el último válido.

**Partición y clúster:** ninguno (pocas filas).

**Escritura:** solo inserción.

**Datos personales:** `usuario` identifica a un funcionario (`dato_personal`).

### `ejemplos_clasificacion`

**Propósito.** Radicados históricos de SGDEA, seudonimizados, con el tipo de solicitud y el tipo de remitente con que se registraron. P2 los lee una vez por corrida y busca en memoria los parecidos a cada solicitud para orientar la clasificación ([`arquitectura.md`](arquitectura.md#base-de-conocimiento)). La escribe solo la carga (`cli cargar-ejemplos`, [`operacion.md`](operacion.md#índice-de-ejemplos-de-clasificación)); solo agregar, la lectura toma la última versión de cada `ejemplo_id`. Sin partición: se lee completa (decenas de miles de filas).

| Columna | Tipo | Obligatoria | Descripción |
|---|---|---|---|
| `ejemplo_id` | STRING | Sí | Seudónimo estable del radicado (sha256); el número de radicado no se guarda |
| `texto` | STRING | Sí | Descripción del radicado seudonimizada: sin nombres, documentos, correos, teléfonos, direcciones, enlaces ni números largos |
| `tipo_gestion` | STRING | Sí | Valor interno (`medicina_laboral`) |
| `subtipo` | STRING | No | Valor interno del tipo de solicitud (`tipos_gestion.yaml`) |
| `tipo_remitente` | STRING | No | Valor interno del tipo de remitente (`valores.yaml`) |
| `fecha_radicacion` | DATE | No | Día de radicación del original |
| `vector` | ARRAY<FLOAT64> | No | Vector del texto |
| `modelo_vector` | STRING | Sí | Modelo del vector; la búsqueda se apaga si no es el configurado |
| `cargado_en` | TIMESTAMP | Sí | Momento de la carga |

**Datos personales:** seudonimizados; el texto conserva contenido de salud (`dato_personal_sensible`).

### `ejemplos_lexico`

**Propósito.** Palabras sueltas de los nombres de las personas registradas en SGDEA con que la carga seudonimizó el índice. P2 las lee una vez por corrida y seudonimiza igual el texto con que busca los casos parecidos, para que la consulta y el índice queden en la misma forma. La escribe solo la carga; solo agregar.

| Columna | Tipo | Obligatoria | Descripción |
|---|---|---|---|
| `palabra` | STRING | Sí | Palabra en minúsculas, sin vínculo con ninguna persona ni radicado |
| `cargado_en` | TIMESTAMP | Sí | Momento de la carga |

**Datos personales:** palabras sueltas sin vínculo con una persona (`interno`).

### `ejemplos_reclasificacion`

**Propósito.** Reclasificaciones de PQRD a Medicina Laboral ya decididas, seudonimizadas, con lo que respondió Medicina Laboral. P2 busca entre ellas las más parecidas a cada reclasificación pendiente para proponer aprobarla o rechazarla ([`arquitectura.md`](arquitectura.md#reclasificaciones-de-pqrd)). La escribe solo la carga (`cli cargar-reclasificaciones`, [`operacion.md`](operacion.md#reclasificaciones-decididas)); solo agregar, con la misma lectura que `ejemplos_clasificacion` y la seudonimización de `ejemplos_lexico`. Sin partición.

| Columna | Tipo | Obligatoria | Descripción |
|---|---|---|---|
| `ejemplo_id` | STRING | Sí | Seudónimo estable de la reclasificación (sha256); su número no se guarda |
| `texto` | STRING | Sí | Asunto, texto y motivo de la reclasificación, seudonimizados |
| `tipo_gestion` | STRING | Sí | `medicina_laboral` (aceptada) o `no_medicina_laboral` (rechazada) |
| `subtipo` | STRING | No | Tipo de solicitud |
| `tipo_remitente` | STRING | No | Tipo de remitente |
| `fecha_radicacion` | DATE | No | Día de la respuesta de Medicina Laboral |
| `respuesta` | STRING | No | Motivo del rechazo, seudonimizado |
| `vector` | ARRAY<FLOAT64> | No | Vector del texto |
| `modelo_vector` | STRING | Sí | Modelo del vector |
| `cargado_en` | TIMESTAMP | Sí | Momento de la carga |

**Datos personales:** seudonimizados; el texto y la respuesta pueden conservar contenido de salud (`dato_personal_sensible`).

## Volumen y costo estimado

### Supuestos

| Supuesto | Valor |
|---|---|
| Solicitudes | 360 por día hábil; 21 días hábiles por mes → 7.560 por mes |
| Anexos | 3,8 por solicitud |
| Originales | 2,5 MB por solicitud (p95: 11,3 MB) |
| Páginas | 3 por anexo → unas 11 por solicitud (supuesto); una fila de `paginas_leidas` por página |
| Fragmentos | 6 por página más 4 del cuerpo → unos 70 por solicitud (supuesto) |
| Texto por fragmento | 400 caracteres (máximo 1.200) |
| Datos extraídos | 15 por solicitud (supuesto) |
| Referencias de recepción | 3 por solicitud (contenido, id externo e hilo) |
| Eventos de auditoría | 15 por solicitud: 5 de P1, unos 7 del análisis y 3 de conciliación (supuesto) |
| JSON de `solicitudes.datos` y de `casos.datos` | 20 KB cada uno (supuesto; depende del cuerpo y del número de campos) |
| Vueltas del servicio | Recepción y análisis cada 15 s (`RAD_RECEPCION_INTERVALO_S`: 5.760 vueltas por día cada una), pendientes y conciliación cada 300 s (288), parámetros cada 30 s (2.880) y renovación de cada candado cada 200 s (432), todos los días |
| Tamaño de fila | Bytes lógicos de BigQuery: STRING = 2 + bytes UTF-8; INT64, FLOAT64, DATE y TIMESTAMP = 8; BOOL = 1 |

### Filas y tamaño por tabla

| Tabla u objeto | Filas por día hábil | Tamaño por fila | Por día | Por mes |
|---|---|---|---|---|
| `fragmentos` | 25.200 | 7,7 KB (6,1 KB son el vector de 768 × 8 bytes) | 194 MB | 4,1 GB |
| `solicitudes` | 360 (una por solicitud) | 20 KB | 7,2 MB | 151 MB |
| `casos` | hasta 360 (una por caso) | 20 KB | 7,2 MB | 151 MB |
| `eventos_auditoria` | 5.400 | 0,6 KB | 3,1 MB | 64 MB |
| `datos_extraidos` | 5.400 | 0,2 KB | 1,1 MB | 23 MB |
| `referencias_recepcion` | 1.080 | 100 B | 0,11 MB | 2,3 MB |
| `cola_analisis` | 360 | 50 B | 18 KB | 0,4 MB |
| `lecturas_completas` | 360 | 30 B | 11 KB | 0,2 MB |
| `paginas_leidas` | 3.960 | 0,15 KB | 0,6 MB | 12 MB |
| `verificaciones_externas` (solo activa) | hasta unas 720 (dos consultas por caso que la necesita, sin contar la caché) | 0,2 KB | 0,14 MB | 3 MB |
| `candados_corrida` · `parametros_negocio` | fijas · una por cambio | — | — | — |
| `ejemplos_clasificacion` (opcional) | fija: unos 24.000 radicados de seis meses; crece solo con una carga nueva | 7,5 KB (6,1 KB son el vector) | — | ≈ 180 MB en total |
| `ejemplos_lexico` · `ejemplos_reclasificacion` (opcionales) | fijas: crecen solo con una carga nueva | — | — | pequeñas frente a `ejemplos_clasificacion` |
| **Total BigQuery** | | | **≈ 214 MB** | **≈ 4,5 GB** (≈ 107 GB en 24 meses) |

`solicitudes`, `cola_analisis` y `casos` no crecen con las actualizaciones (`MERGE`): una fila por solicitud. El volumen de BigQuery lo domina el vector de `fragmentos`.

### Consultas por vuelta

BigQuery factura en demanda un mínimo de 10 MB por tabla referenciada en cada consulta. Con particiones pequeñas y lecturas acotadas a una solicitud, casi todas las consultas del sistema quedan en ese mínimo: el costo lo define el **número de consultas por tabla**, no el tamaño de los datos. Se usa como unidad **U = 10 MB por tabla referenciada**; para las sentencias DML se supone el mismo mínimo. Además, cada consulta tarda del orden de 1 a 2 s, así que el número de consultas también define la duración de un caso.

**Costo fijo de las vueltas (aunque no haya trabajo):**

| Etapa | Sentencias | Tablas y columnas | Particiones | Unidades |
|---|---|---|---|---|
| P1, cada vuelta | Solicitudes por releer (partes sin leer por tiempo) | `solicitudes` (`solicitud_id`, `fecha_recepcion`, `relectura_pendiente`) | Ventana de 730 días | 1 U |
| P2, cada vuelta | Solicitudes por analizar | `cola_analisis` (`solicitud_id`, `fecha_recepcion`, `lectura_version`, `actualizado_en`) unida con `casos` (`solicitud_id`, `fecha_recepcion`, `lectura_evaluada`) | Ventana de 730 días | 2 U |
| P2, cada vuelta de pendientes | Pendientes: aplazados, radicados con adjuntos pendientes y formularios sin envío | `casos` (columnas de estado) | Ventana de 730 días, agrupada por estado | 3 U (+1 U por grupo con resultados, que lee `datos` de los casos listados) |
| P2, cada vuelta de pendientes | Casos por conciliar | `casos` (`solicitud_id`, `fecha_recepcion`, `conciliacion`, `proxima_conciliacion`) | Ventana de 730 días | 1 U |
| P1 y P2 | `UPDATE` de renovación del candado | `candados_corrida` | Sin partición | 1 U cada una |
| Servicio | Parámetros de negocio | `parametros_negocio` | Sin partición | 1 U |

Fijo por día: vueltas 5.760 × 3 U ≈ 173 GB; pendientes 288 × 4 U ≈ 11,5 GB; candados 2 × 432 U ≈ 8,6 GB; parámetros 2.880 U ≈ 28,8 GB. En total ≈ 222 GB. La palanca es `RAD_RECEPCION_INTERVALO_S`: con 60 s, las vueltas bajan a ≈ 43 GB por día.

**Por caso en el análisis de P2:**

| Operación | Tabla | Consultas |
|---|---|---|
| Reclamo, escrituras del caso y liberación | `casos` | 1 lectura y 4 o 5 `MERGE` (el caso escrito se relee de memoria) |
| Solicitud, fragmentos con su vector, datos extraídos y lectura completa | `solicitudes`, `fragmentos`, `datos_extraidos`, `lecturas_completas` | 1 consulta |
| Fragmentos citados por los datos de P1 y por la IA, padres y verificación de citas | `fragmentos` | En memoria |
| Fragmento citado por la IA con un id que no es de la solicitud: se ubica su solicitud | `fragmentos` (`fragmento_id`, `solicitud_id`; ventana de 730 días, unos 50 bytes por fragmento: ≈ 0,7 GB con la ventana llena) | 0 o 1 |
| Búsqueda híbrida (una consulta por campo y por trámite, con expansión y respaldo) | `fragmentos` | En memoria |
| Motivos de anexos en cuarentena (solo con anexos bloqueados) | `eventos_auditoria` (ventana de 400 días) | 0 o 1 |
| Ejemplos de clasificación, con `RAD_EJEMPLOS_CLASIFICACION=true`: lectura completa del índice la primera vez que la corrida clasifica; las búsquedas siguientes, en memoria | `ejemplos_clasificacion` | 1 por corrida (≈ 180 MB) |
| Caché de la verificación externa (solo activa y si la fuente institucional no confirmó la identidad) | `verificaciones_externas` (particiones de la vigencia) | 0 o 1, más una inserción por streaming |
| **Total por caso** | | **7** (radicado por API) · **6** (formulario), +1 con anexos en cuarentena |

En unidades: unas 10 U por caso (casos 6 U, contenido 4 U) → 360 × 100 MB ≈ 36 GB por día hábil. El vector de cada consulta de búsqueda se calcula una vez por proceso, no por caso.

**Por solicitud en P1** (solicitud nueva, sin complementos):

| Operación | Tabla | Consultas |
|---|---|---|
| Reanudación y deduplicación | `referencias_recepcion` (`huella`, `solicitud_id`, `registrado_en`; ventana de 730 días) | 3 consultas |
| Solicitud, estado de lectura de los anexos y cola | `solicitudes`, `cola_analisis` | 2 a 5 `MERGE` |
| Solicitud, fragmentos existentes, datos ya extraídos y marca de lectura, por fase y para la auditoría | `solicitudes`, `fragmentos`, `datos_extraidos`, `lecturas_completas` | 1 consulta (la solicitud recién guardada y lo que P1 escribe quedan en la vista) |
| Inserciones por streaming | `referencias_recepcion`, `fragmentos`, `paginas_leidas`, `datos_extraidos`, `lecturas_completas`, `eventos_auditoria` | Unas 13 llamadas (no son consultas); más si el correo trae mucho texto |

≈ 6 a 9 consultas y ≈ 10 U por solicitud → 360 × 100 MB ≈ 36 GB por día hábil. Una relectura de lo que no se leyó por tiempo (solo bajo carga) cuesta como una fase de lectura: la consulta de contenido de la solicitud, si no está en la vista, y 1 o 2 `MERGE` (solicitud y cola).

**Por intento de conciliación:** lectura del caso, reclamo, lectura de la solicitud (solo `solicitudes`), verificación de otros casos pendientes con el mismo documento y de radicados ya asociados (`casos`, columnas `huella_documento`, `conciliacion`, `numero_radicado`), escritura y liberación (el caso escrito se relee de memoria) ≈ 7 U. La espera entre intentos empieza en 1 hora y se duplica hasta 24 horas, durante `dias_maximos_conciliacion` (15 días): hasta unas 19 consultas por caso (la última, al vencer el plazo). Con 5 intentos por caso y todos los casos al formulario: 360 × 5 × 70 MB ≈ 126 GB por día hábil.

**Por corrida de P2:** 6 a 8 consultas fijas más unas 7 por caso analizado, unas 4 por caso pendiente y unas 7 por intento de conciliación. Una corrida con 50 casos nuevos hace del orden de 360 consultas.

**Orden de magnitud diario:**

| Componente | Bytes facturados por día |
|---|---|
| Fijo (vueltas del servicio, también en días no hábiles) | ≈ 222 GB |
| P1 por solicitud | ≈ 36 GB |
| P2 análisis | ≈ 36 GB |
| P2 conciliación | ≈ 126 GB |
| Ejemplos de clasificación (opcional) | hasta ≈ 65 GB (una lectura por vuelta con casos; 360 vueltas en el peor caso) |
| **Total por día hábil** | **≈ 0,42 TB** |

El total lo dominan el costo fijo de las vueltas y la conciliación. Las palancas principales, en ese orden, son el intervalo de las vueltas (`RAD_RECEPCION_INTERVALO_S`: con 60 s en lugar de 15 el fijo baja de ≈ 222 GB a ≈ 92 GB por día, a cambio de hasta un minuto de espera por correo) y el número de intentos de conciliación. Cuando la ventana de 730 días se llena, los listados de cola leen del orden de 10 a 20 MB cada uno (unos 181.000 casos × 70 a 85 bytes de columnas de estado); siguen cerca de la unidad.

Las filas recién insertadas por streaming pasan un tiempo en el búfer de streaming antes de quedar en almacenamiento agrupado. P2 lee el contenido pocos minutos después de que P1 lo escribe; si la poda por agrupamiento no aplica a esas filas, la consulta de contenido de un caso puede leer los bloques de toda la partición del día (hasta unos 194 MB en lugar de 10 MB por tabla); es una sola consulta por caso. La consulta de costo por etiqueta de [`operacion.md`](operacion.md#costo-por-job-fase-y-consulta) muestra los bytes facturados por `consulta`.

### Fórmula de costo

```text
Bytes facturados por día  = Σ consultas y DML  max(bytes leídos, 10 MB × tablas referenciadas)
                          ≈ 10 MB × [ V × 3 + N_P × 4 + K + R + S × 10 + S × 10 + S_f × I × 7 ]

  V           vueltas de recepción y análisis por día (86.400 / RAD_RECEPCION_INTERVALO_S: 5.760 con 15 s)
  N_P         vueltas de pendientes por día (86.400 / RAD_PENDIENTES_INTERVALO_S: 288 con 300 s)
  K           renovaciones de candados por día (864 con RAD_CANDADO_CORRIDA_S=600)
  R           lecturas de parámetros por día (2.880)
  S           solicitudes del día (P1 por solicitud y P2 por caso)
  S_f         casos con conciliación (enviados al formulario o radicados con lectura del radicado final)
  I           intentos de conciliación por caso

Costo de consultas        = Bytes facturados (TiB) × precio en demanda por TiB de la región
Costo de almacenamiento   = Σ tablas  bytes almacenados (GiB) × precio por GiB-mes (activo o de largo plazo)
Costo de inserción        = bytes insertados por streaming (GiB) × precio de inserción por streaming
```

Con capacidad reservada (slots) el costo de consultas no depende de los bytes sino de la capacidad contratada. El costo de Vertex AI (vectores, IA y visión) se calcula aparte. El tope por consulta está en [Convenciones comunes](#convenciones-comunes): una consulta que fuera a facturar más falla en lugar de cobrarse.

## Retención

**Lo que define el código:**

| Ventana | Valor | Efecto |
|---|---|---|
| Ventana de consulta de la base de conocimiento (`BaseConocimientoBigQuery.ventana_dias`) | 730 días | Las consultas de cola, los listados de casos, la búsqueda de la fecha de una solicitud y la deduplicación por huella solo ven los últimos 730 días. No borra datos: una solicitud más antigua deja de encontrarse (no se deduplica contra ella ni se lista para pendientes o conciliación) |
| Ventana de lectura de la auditoría (`AuditoriaBigQuery`, argumento `ventana_dias`) | 400 días | La lectura de eventos de una solicitud solo ve los últimos 400 días. No borra datos |
| Plazo de conciliación (`dias_maximos_conciliacion`) | 15 días (1 a 180) | Vencido, el caso queda `sin_conciliar`. No borra datos |

**Vencimiento de particiones (configurable, sin plazos fijados).** Los plazos los define la entidad (tabla de retención documental y concepto jurídico); hasta entonces ninguna tabla vence. El vencimiento se configura por tabla con `infra/bigquery/retencion.sql`: una variable por tabla particionada (`RETENCION_SOLICITUDES`, `RETENCION_FRAGMENTOS`, `RETENCION_PAGINAS_LEIDAS`, `RETENCION_DATOS_EXTRAIDOS`, `RETENCION_LECTURAS_COMPLETAS`, `RETENCION_COLA_ANALISIS`, `RETENCION_CASOS`, `RETENCION_REFERENCIAS_RECEPCION`, `RETENCION_EVENTOS_AUDITORIA`, `RETENCION_VERIFICACIONES_EXTERNAS`), con un número de días o `NULL` (sin vencimiento):

```bash
export PROYECTO=mi-proyecto DATASET=radicacion REGION=us-east1
export RETENCION_SOLICITUDES=NULL RETENCION_FRAGMENTOS=NULL RETENCION_PAGINAS_LEIDAS=NULL \
       RETENCION_DATOS_EXTRAIDOS=NULL \
       RETENCION_LECTURAS_COMPLETAS=NULL RETENCION_COLA_ANALISIS=NULL RETENCION_CASOS=NULL \
       RETENCION_REFERENCIAS_RECEPCION=NULL RETENCION_EVENTOS_AUDITORIA=NULL \
       RETENCION_VERIFICACIONES_EXTERNAS=NULL
envsubst < infra/bigquery/retencion.sql > retencion_ambiente.sql
bq query --use_legacy_sql=false --location="$REGION" "$(cat retencion_ambiente.sql)"
bq show --format=prettyjson "$PROYECTO:$DATASET.casos" | grep -i expiration      # verificación
```

Reglas de coherencia al fijar los plazos:

- Las siete tablas de una solicitud (`solicitudes`, `fragmentos`, `paginas_leidas`, `datos_extraidos`, `lecturas_completas`, `cola_analisis`, `casos`) comparten la partición `fecha_recepcion`: deben llevar el mismo plazo, o un caso queda sin su contenido.
- Un plazo menor que 730 días acorta la deduplicación y los listados; uno menor que 400 días en `eventos_auditoria` acorta la lectura de los motivos de cuarentena.
- `referencias_recepcion` (por fecha de registro) y `eventos_auditoria` (por fecha del evento) se particionan por otra fecha: su plazo se cuenta desde esa fecha.
- `verificaciones_externas` se particiona por fecha de consulta: un plazo menor que `RAD_VERIFICACION_VIGENCIA_DIAS` acorta la caché.
- Los originales de los anexos no se guardan: su retención es la del gestor documental, que los recibe al radicar.
- La ventana de time travel del dataset (2 a 7 días) y el período a prueba de fallos (7 días) conservan lo borrado o vencido durante ese tiempo; para la auditoría, además, la instantánea diaria del dataset de resguardo conserva el historial más allá de esa ventana.

**Supresión de los datos de una persona.** Procedimiento con consultas preparadas por documento o por solicitud en [`operacion.md`](operacion.md#supresión-de-los-datos-de-una-persona).

## Esquema

`infra/bigquery/esquema.sql` es la versión 1 del esquema y la única definición de las tablas.

### Ambiente nuevo

1. Definir el proyecto, el dataset y la región, y reemplazar las variables del script:

   ```bash
   export PROYECTO=mi-proyecto DATASET=radicacion REGION=us-east1
   envsubst '${PROYECTO} ${DATASET} ${REGION}' < infra/bigquery/esquema.sql > esquema_ambiente.sql
   ```

2. Ejecutar el script completo con la región explícita (el dataset queda en `${REGION}`; `--location` debe coincidir):

   ```bash
   bq query --use_legacy_sql=false --location="$REGION" "$(cat esquema_ambiente.sql)"
   ```

   El script crea el dataset, las quince tablas y las filas iniciales de `candados_corrida` (`p1` y `p2`). Se puede repetir: todas las sentencias son `IF NOT EXISTS` y las filas fijas se insertan solo si no existen.

3. Aplicar fuera del script: policy tags sobre las columnas de la tabla de niveles de [Tablas](#tablas) (por cada tabla: `bq show --schema --format=prettyjson PROYECTO:DATASET.tabla > tabla.json`, agregar `"policyTags": {"names": ["<id del policy tag>"]}` a cada columna y `bq update PROYECTO:DATASET.tabla tabla.json`), permisos por cuenta de servicio ([`despliegue.md`](despliegue.md#cuenta-de-servicio-permisos-mínimos)), time travel del dataset y, cuando la entidad lo defina, la retención (`infra/bigquery/retencion.sql`).

4. Cargar los índices opcionales con la cuenta de quien administra el dataset, antes de activarlos en P2: `cli cargar-ejemplos` si se usará `RAD_EJEMPLOS_CLASIFICACION=true` y `cli cargar-reclasificaciones` si se configura `RAD_REPLICA_SGDEA_PROYECTO` ([`operacion.md`](operacion.md#índice-de-ejemplos-de-clasificación)). `parametros_negocio` puede quedar vacía: rigen los valores por defecto.
