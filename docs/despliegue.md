# Despliegue

Una sola imagen de contenedor (`Dockerfile` de la raíz) y dos Cloud Run Jobs independientes que la ejecutan. El job que corre lo elige la variable `RAD_JOB` (`p1` o `p2`) en la definición de cada job.

![Componentes en Google Cloud](diagramas/componentes_gcp.svg)

## Integración continua y release

| Proceso | Dónde se define | Cuándo corre | Qué hace |
|---|---|---|---|
| Integración continua | `azure-pipelines.yml` de este repositorio | Cada push a `dev`, `uat` o `prod` y cada pull request hacia esas ramas | Calidad y seguridad del código y de la imagen. No publica la imagen ni despliega |
| Release | Proceso de release del ambiente, fuera de este repositorio | Por cada rama de ambiente de este repositorio | Construye la imagen con el `Dockerfile` de la raíz y actualiza un Cloud Run Job existente |

### Integración continua

Etapa `Calidad`, con tres trabajos en paralelo:

| Trabajo | Pasos |
|---|---|
| `Pruebas` | Instalación de Tesseract y de las dependencias exactas por hash (`requirements/ci.txt`), verificación de que los archivos bloqueados cubren `pyproject.toml`, `ruff check --select F`, `pip-audit` (imagen y CI), `bandit`, `pytest` (incluido el banco de ataques) con los emuladores de Firestore y Cloud Storage, e inventario de componentes (SBOM CycloneDX, publicado como artefacto `sbom`) |
| `Seguridad` | `gitleaks` sobre todo el historial, Trivy `config` sobre el repositorio (`Dockerfile` e `infra/terraform/`) y Trivy `image` sobre una imagen construida localmente en el agente (`radicacion:ci`), que no se publica |
| `Infraestructura` | OpenTofu fijado por versión y sha256: `tofu fmt -check`, `tofu init -backend=false -lockfile=readonly` (el proveedor debe coincidir con los hashes de `infra/terraform/.terraform.lock.hcl`) y `tofu validate` sobre `infra/terraform/`. No ejecuta `plan` ni usa credenciales de Google Cloud |

Herramientas, versiones y criterio de falla de cada control en [`seguridad.md`](seguridad.md#10-cadena-de-suministro-y-pipeline).

En Azure Repos, la validación de pull requests no la activa la sección `pr` del YAML: se configura como política de validación de compilación en las ramas `dev`, `uat` y `prod`, apuntando a este pipeline. Esa política impide fusionar un cambio que no pase la integración continua, y así ningún cambio sin validar llega a la rama que toma el release.

### Release

- Toma las ramas del repositorio del servicio: `dev` para el ambiente DEV, `uat` para UAT y `prod` para PRD (`RAD_AMBIENTE` = `dev`, `uat` o `prd`).
- Construye la imagen con el `Dockerfile` de la raíz y actualiza la imagen de un Cloud Run Job ya creado.
- Se autentica en Google Cloud con Workload Identity Federation, sin llaves de cuenta de servicio.

### Requisitos del release para este producto

Este producto necesita **dos** Cloud Run Jobs con la misma imagen, uno por cada valor de `RAD_JOB`:

1. Cada versión de la imagen llega a los dos jobs del ambiente.
2. Los dos jobs se crean antes del primer release, con los recursos de la tabla [Cloud Run Jobs](#cloud-run-jobs), sus variables, sus secretos y su programación (a mano o con [Infraestructura como código](#infraestructura-como-código-opcional)).
3. Las variables, los secretos y los recursos de cada job deben conservarse cuando el release actualiza la imagen.
4. Antes del primer release de un ambiente, su dataset de BigQuery debe existir con las tablas y las filas del candado ([Esquema de BigQuery](#esquema-de-bigquery)).

## Imagen

`Dockerfile` de la raíz:

- Imagen base `python:3.12-slim` fijada por digest sha256.
- Paquetes del sistema actualizados al construir, sin recomendaciones adicionales: Tesseract y libarchive (lectura de RAR).
- Modelos de Tesseract `spa` (`tessdata_fast` 4.1.0) y `osd` (3.04) descargados por versión y verificados con sha256 al construir (`/opt/tessdata`). `infra/tessdata.sh` instala los mismos en un equipo local o de integración continua (con `TESSDATA_PREFIX` apuntando a esa carpeta), para que lo probado sea lo que opera.
- Dependencias de Python instaladas desde `requirements/imagen.txt` con `--require-hashes` y solo ruedas precompiladas; el paquete propio se instala sin resolver dependencias y `pip check` confirma que no falta ninguna. La construcción falla si no cargan los lectores con bibliotecas nativas (libarchive, JPEG 2000, AVIF y HEIF).
- Catálogos, esquemas y reglas (YAML, CSV y JSON) van como datos del paquete.
- Ejecución con un usuario sin privilegios (`app`, UID 10001); datos de trabajo en `/tmp/datos` (`RAD_DIR_DATOS`), carpeta de entrada local en `/entrada` (`RAD_DIR_ENTRADA`) y `OMP_THREAD_LIMIT=1`.
- Sin pruebas, muestras, documentación, infraestructura, demostración ni `.env` (`.dockerignore`).
- Comando `python -m radicacion.app.ejecutar`: el proceso lo decide `RAD_JOB`; sin `RAD_JOB` o sin `RAD_AMBIENTE` no arranca.

## Cloud Run Jobs

| | Job P1 · Recepción y lectura | Job P2 · Análisis y radicación |
|---|---|---|
| Función | Reclama los mensajes del buzón, valida la seguridad, lee los anexos y deja las solicitudes listas para análisis | Analiza las solicitudes listas, radica por API o envía al formulario de validación de SGDEA, atiende los pendientes y concilia |
| `RAD_JOB` | `p1` | `p2` |
| Memoria | 32Gi | 2Gi |
| vCPU | 8 (igual a `RAD_HILOS_OCR`) | 2 |
| Tareas | 1 (obligatorio: el paralelismo es interno) | 1 |
| Tiempo máximo de la tarea | 3.600 s (igual a `RAD_TIMEOUT_CORRIDA_S`) | 3.600 s (igual a `RAD_TIMEOUT_CORRIDA_S`) |
| Reintentos de la tarea | 0: la siguiente ejecución programada retoma lo pendiente | 0 |
| Programación (Cloud Scheduler) | Cada 5 minutos | Cada 2 minutos |
| Variables | Las de P1 en [Variables](#variables) | Las de P2 en [Variables](#variables) |
| Secretos | Los de P1 en [Secretos](#secretos) | Los de P2 en [Secretos](#secretos) |

Dimensionamiento:

- P1 hace OCR. Cada documento se lee en un proceso aislado (hasta `RAD_MEMORIA_MAXIMA_LECTURA_MB` cada uno) y Tesseract corre con un hilo por proceso (`OMP_THREAD_LIMIT=1`, fijado en la imagen). Con 8 vCPU: 8 lectores (`RAD_HILOS_OCR=8`), 9 procesos aislados (`RAD_PROCESOS_LECTURA=9`) y 4 correos a la vez (`RAD_CONCURRENCIA_RECEPCION=4`); en el peor caso, 1 GiB base + 8 × 512 MB + 9 × 1.536 MB ≈ 18,5 GiB de los 32Gi.
- P2 no hace OCR (IA, BigQuery y SGDEA): 2Gi alcanza.
- Los dos jobs procesan en flujo y no cargan el lote completo en memoria.
- `RAD_TIMEOUT_CORRIDA_S` debe coincidir con el tiempo máximo de la tarea: la corrida deja de tomar trabajo `RAD_MARGEN_CORRIDA_S` antes y lo pendiente queda para la siguiente.

### Ejecución en exclusión

Con esta programación y un tiempo máximo de 3.600 s pueden coincidir varias ejecuciones del mismo job. Cada job corre en exclusión con un candado por job en la tabla `candados_corrida`: la ejecución que lo encuentra tomado termina de inmediato con código 0 y el evento `RAD-P1-OMITIDA` o `RAD-P2-OMITIDA`. Funcionamiento en [`arquitectura.md`](arquitectura.md#exclusión-de-corridas).

**Requisito:** la fila de cada job (`p1` y `p2`) debe existir en `candados_corrida`. La crea la carga inicial de `infra/bigquery/esquema.sql`. Sin ella, la corrida termina al arrancar con `CandadoNoInicializado`, que indica el job faltante.

### Código de salida

Significado de cada código en [`operacion.md`](operacion.md#códigos-de-salida-de-los-jobs): 0 es una corrida terminada u omitida por el candado; 1, una falla al arrancar o una corrida con errores; 2, una imagen sin `RAD_JOB` o sin `RAD_AMBIENTE` válidas.

## Servicio (opcional)

La misma imagen con `RAD_JOB=servicio`, como Cloud Run Service ([`servicio.md`](servicio.md)):

| | Valor |
|---|---|
| Instancias | Con `RAD_SERVICIO_REGISTRO=sqlite`, mínimo 1 y máximo 1. Con `firestore`, mínimo 1 y el máximo que pida la carga |
| CPU | Siempre asignada: el proceso sigue después de responder la petición |
| Memoria y vCPU | 8Gi y 4 |
| Tiempo máximo de la petición | 3.600 s, para seguir el avance en vivo |
| Datos | Con `sqlite`, el disco del contenedor, que se pierde si la instancia se reemplaza. Con `firestore`, la base y el bucket ([`servicio.md`](servicio.md#datos-y-retención)) |
| Permisos con `firestore` | `roles/datastore.user` en la base y `roles/storage.objectUser` en el bucket |
| Índices de Firestore | Ninguno compuesto. Conviene eximir del índice el campo `datos` de `avance` |
| Acceso | Interno o detrás del balanceador, con las claves de `RAD_SERVICIO_CLAVES` |
| Variables y secretos | Los del servicio en [Variables](#variables) |

## Recursos de Google Cloud

| Recurso | Detalle |
|---|---|
| Registro de contenedores | Repositorio de la imagen que publica el release |
| Cloud Run Jobs | Los dos jobs de la tabla anterior, con la misma imagen |
| Cloud Scheduler | Un disparador por job |
| BigQuery | Un dataset en la región del ambiente con las quince tablas de `infra/bigquery/esquema.sql`, incluida `candados_corrida` con una fila por job ([`modelo_datos.md`](modelo_datos.md#ambiente-nuevo)), y un dataset de resguardo con las instantáneas diarias de `eventos_auditoria` ([Protección de la auditoría](#protección-de-la-auditoría)) |
| BigQuery Data Transfer Service | La consulta programada que crea la instantánea diaria de `eventos_auditoria` |
| Cloud Storage | Un bucket para los documentos originales, con cifrado, versionado y retención configurables ([Infraestructura como código](#infraestructura-como-código-opcional)) |
| Secret Manager | Los secretos de la tabla [Secretos](#secretos) |
| Vertex AI | Modelo de IA y vectores de búsqueda por significado, en `RAD_REGION_GCP`; la IA, en `RAD_UBICACION_IA` si se fija |
| Cloud Monitoring | Métrica basada en registros y alerta `RAD-AUDITORIA-MODIFICADA` |
| Cloud Run Service y Firestore | Opcionales: el [servicio](#servicio-opcional), con su base y su bucket |

## Cuentas de servicio (permisos mínimos)

Una cuenta de servicio por job, una para Cloud Scheduler y una para el resguardo de auditoría. Ninguna crea tablas en el dataset de la aplicación, cambia su estructura u opciones ni las borra: eso lo hacen los scripts de `infra/bigquery/` con la cuenta de quien administra el dataset. La del resguardo solo crea instantáneas en el dataset de resguardo.

En BigQuery los permisos se conceden por tabla con roles personalizados; `roles/bigquery.jobUser` en el proyecto es necesario para ejecutar consultas. Los roles predefinidos `bigquery.dataEditor` y `bigquery.dataViewer` no se conceden por tabla: `dataEditor` incluye `bigquery.tables.update` y `bigquery.tables.delete` (cambiar el esquema, el vencimiento o las opciones de la tabla, o borrarla).

| Rol de tabla | Permisos | Permite |
|---|---|---|
| Lectura | `bigquery.tables.get`, `bigquery.tables.getData` | Consultar |
| Escritura | `bigquery.tables.get`, `bigquery.tables.getData`, `bigquery.tables.updateData` | Consultar e insertar, modificar o borrar filas |
| Escritura sin lectura | `bigquery.tables.get`, `bigquery.tables.updateData` | Insertar, modificar o borrar filas sin consultar la tabla |

| Tabla | P1 | P2 |
|---|---|---|
| `solicitudes` | Escritura (`MERGE`) | Lectura |
| `fragmentos`, `datos_extraidos`, `lecturas_completas` | Escritura (la aplicación solo agrega, por streaming) | Lectura |
| `paginas_leidas` | Escritura (la aplicación solo agrega, por streaming) | — |
| `referencias_recepcion` | Escritura (la aplicación solo agrega, por streaming) | — |
| `cola_analisis` | Escritura (`MERGE`) | Lectura |
| `casos` | Lectura (número de radicado de un hilo) | Escritura (`MERGE`; `UPDATE` de `recalcular-huellas`) |
| `candados_corrida` | Escritura (`UPDATE` de su fila) | Escritura (`UPDATE` de su fila) |
| `eventos_auditoria` | Escritura sin lectura (la aplicación solo inserta, por streaming) | Escritura (la aplicación inserta, por streaming, y lee los motivos de los anexos en cuarentena) |
| `parametros_negocio` | — | Lectura |
| `verificaciones_externas` | — | Escritura (la aplicación solo agrega, por streaming, y lee la caché) |
| `ejemplos_clasificacion`, `ejemplos_lexico` | — | Lectura (con `RAD_EJEMPLOS_CLASIFICACION=true`). La carga usa la cuenta de quien la ejecuta |
| `ejemplos_reclasificacion` | — | Lectura (con `RAD_REPLICA_SGDEA_PROYECTO`). La carga (`cli cargar-reclasificaciones`) usa la cuenta de quien la ejecuta |

**Alcance de la escritura.** IAM de BigQuery no distingue la inserción de la modificación. `bigquery.tables.updateData` es el mismo permiso para la inserción por streaming, la Storage Write API, las cargas, las consultas con tabla de destino y el DML (`INSERT`, `UPDATE`, `DELETE`, `MERGE`, `TRUNCATE TABLE`); `bigquery.jobs.create` solo se concede por proyecto y los dos jobs lo necesitan para sus consultas. Con los dos, una cuenta puede modificar, borrar o reemplazar filas de cualquier tabla en la que escribe, incluida `eventos_auditoria`, aunque no tenga `bigquery.tables.getData`. "Solo agregar" y "solo inserción" describen lo que hace la aplicación, no una restricción de IAM. La auditoría lleva controles adicionales ([Protección de la auditoría](#protección-de-la-auditoría)).

| Permiso | P1 | P2 |
|---|---|---|
| Bucket de documentos | Creación y lectura de objetos (`roles/storage.objectCreator` y `roles/storage.objectViewer`): no borra ni sobrescribe | Lectura de objetos (`roles/storage.objectViewer`) |
| `roles/bigquery.jobUser` en el proyecto y permisos de tabla | Sí | Sí |
| Vertex AI: rol personalizado con `aiplatform.endpoints.predict` (o `roles/aiplatform.user`) | Vectores de los fragmentos y, si está activa, visión sobre regiones dudosas | IA y vectores de las consultas |
| Document AI (`roles/documentai.apiUser`) | Solo con `RAD_PROVEEDOR_OCR=documentai` | — |
| Secret Manager (`roles/secretmanager.secretAccessor` por secreto) | Solo sus secretos | Solo sus secretos |
| Réplica de SGDEA (solo con `RAD_REPLICA_SGDEA_PROYECTO`) | Rol de tabla de lectura (`bigquery.tables.get`, `bigquery.tables.getData`) sobre `public_solicitud_reclasificacion`, `public_datos_reclasificacion`, `public_datos_reclasificacion_medicina_laboral`, `public_pqrd`, `public_pqrd_solicitud`, `public_iapqrd_radicados_pqrd`, `public_documento_pqrd`, `public_medicina_laboral`, `public_medicina_laboral_afectado`, `public_medicina_laboral_solicitud` y `public_medicina_laboral_remitente`, para las reclasificaciones de PQRD. Las consultas corren en el proyecto de P1, con su `roles/bigquery.jobUser` | Rol de tabla de lectura (`bigquery.tables.get`, `bigquery.tables.getData`) sobre `public_medicina_laboral`, `public_medicina_laboral_remitente`, `public_medicina_laboral_afectado`, `public_medicina_laboral_solicitud`, `public_departamento` y `public_municipio` del dataset de la réplica, para el historial de las entidades y el cruce con el formulario web. Las consultas corren en el proyecto de P2, con su `roles/bigquery.jobUser`. El servicio, si atiende con la fuente de SGDEA, necesita lo mismo en su cuenta |

Otras identidades:

| Identidad | Permisos |
|---|---|
| Cuenta de Cloud Scheduler | `roles/run.invoker` sobre cada job (incluye `run.jobs.run`); ningún otro |
| Cuenta del resguardo de auditoría | Sobre `eventos_auditoria`: `bigquery.tables.get`, `bigquery.tables.getData` y `bigquery.tables.createSnapshot`. Sobre el dataset de la aplicación: `bigquery.datasets.get`. Sobre el dataset de resguardo: `bigquery.datasets.get`, `bigquery.tables.create`, `bigquery.tables.get` y `bigquery.tables.updateData`, y además `bigquery.tables.deleteSnapshot` solo si `dias_vigencia_instantaneas` es mayor que 0. En el proyecto: `roles/bigquery.jobUser` |
| Identidad del release | `roles/iam.serviceAccountUser` sobre las cuentas de P1 y P2, para actualizar los jobs que corren con ellas |
| Usuarios del negocio | Escritura sobre `parametros_negocio` y `bigquery.jobs.create` en un proyecto: los cambios los hace el negocio con su propio usuario ([`operacion.md`](operacion.md#parámetros-de-negocio)) |
| Quien verifica la auditoría | Lectura de `eventos_auditoria` y, para comparar con el resguardo (`cli auditoria --resguardo`), lectura del dataset de resguardo, más `bigquery.jobs.create` en un proyecto. Es una persona o una cuenta distinta de las de los jobs, que no tienen acceso al resguardo |

Ninguna cuenta recibe roles básicos (Propietario, Editor, Lector), `roles/bigquery.admin` ni `roles/bigquery.dataEditor` en el proyecto, `roles/secretmanager.secretAccessor` en el proyecto, `roles/iam.serviceAccountTokenCreator` ni llaves de cuenta de servicio. Los datasets se crean con el acceso predeterminado de BigQuery, que da a los roles básicos del proyecto acceso a todas sus tablas: quien administra el proyecto limita esos roles a las personas que deben ver los datos.

### Protección de la auditoría

| Control | Qué cubre |
|---|---|
| Inserción por streaming (`tabledata.insertAll`) | Es la única escritura de la aplicación en `eventos_auditoria`: no ejecuta DML sobre esa tabla |
| Sello HMAC-SHA256 por evento | La alteración de un evento se detecta al recalcular el sello (`cli auditoria`), que también señala la copia de un evento válido y el evento guardado en una fecha distinta de la suya |
| Comparación con el resguardo (`cli auditoria --resguardo`) | El borrado de un evento: lista los eventos de una instantánea que ya no están, con el mismo sello, en la tabla |
| Instantánea diaria en el dataset de resguardo (`<dataset>_resguardo`) | Una consulta programada, con su propia cuenta de servicio, crea cada día una instantánea de solo lectura de `eventos_auditoria`. Las cuentas de los jobs no tienen acceso a ese dataset. La instantánea solo factura el almacenamiento que deja de compartir con la tabla; su vigencia la fija `dias_vigencia_instantaneas` |
| Alerta `RAD-AUDITORIA-MODIFICADA` | Métrica sobre los registros de auditoría de BigQuery. En el de acceso a datos (activo por defecto): cualquier cambio de datos en `eventos_auditoria` hecho por un trabajo (DML, consulta con tabla de destino, carga o copia) o que borre o trunque filas. En el de actividad de administración (siempre activo) y en el de eventos del sistema: creación o reemplazo de la tabla (`CREATE OR REPLACE TABLE`), cambio de esquema, vencimiento u opciones (`ALTER TABLE`, `tables.update` o `tables.patch`) y borrado, incluido el vencimiento; cambio de opciones o permisos y borrado del dataset de la aplicación y del de resguardo; borrado de una instantánea del resguardo que no sea por vencimiento |
| Time travel del dataset (hasta 7 días) | Recupera el estado anterior a un cambio detectado dentro de la ventana |

Una cuenta con permisos de administración sobre el proyecto o sobre el dataset de resguardo puede borrar las instantáneas; el borrado genera la alerta. Si la entidad exige un historial inalterable también frente a esas cuentas, se agrega una exportación periódica de `eventos_auditoria` a un bucket con política de retención bloqueada.

Filtro de la métrica (`infra/terraform/auditoria.tf`), con `PROYECTO`, `DATASET` y `RESGUARDO` (`<dataset>_resguardo` o `dataset_resguardo`); sin dataset de resguardo (`resguardo_auditoria = false`) se quitan su nombre en la tercera condición y la cuarta condición completa:

```text
protoPayload.metadata."@type"="type.googleapis.com/google.cloud.audit.BigQueryAuditMetadata" AND (
  (logName="projects/PROYECTO/logs/cloudaudit.googleapis.com%2Fdata_access"
    AND protoPayload.resourceName:"projects/PROYECTO/datasets/DATASET/tables/eventos_auditoria"
    AND protoPayload.metadata.tableDataChange:*
    AND (protoPayload.metadata.tableDataChange.reason=("JOB" OR "QUERY")
      OR protoPayload.metadata.tableDataChange.truncated=true
      OR (protoPayload.metadata.tableDataChange.deletedRowsCount:* AND NOT protoPayload.metadata.tableDataChange.deletedRowsCount="0")))
  OR (logName=("projects/PROYECTO/logs/cloudaudit.googleapis.com%2Factivity" OR "projects/PROYECTO/logs/cloudaudit.googleapis.com%2Fsystem_event")
    AND protoPayload.resourceName:"projects/PROYECTO/datasets/DATASET/tables/eventos_auditoria"
    AND (protoPayload.metadata.tableCreation:* OR protoPayload.metadata.tableChange:* OR protoPayload.metadata.tableDeletion:*))
  OR (logName="projects/PROYECTO/logs/cloudaudit.googleapis.com%2Factivity"
    AND protoPayload.resourceName=("projects/PROYECTO/datasets/DATASET" OR "projects/PROYECTO/datasets/RESGUARDO")
    AND (protoPayload.metadata.datasetChange:* OR protoPayload.metadata.datasetDeletion:*))
  OR (logName="projects/PROYECTO/logs/cloudaudit.googleapis.com%2Factivity"
    AND protoPayload.resourceName:"projects/PROYECTO/datasets/RESGUARDO/tables/"
    AND protoPayload.metadata.tableDeletion:* AND NOT protoPayload.metadata.tableDeletion.reason="EXPIRED")
)
```

También generan la alerta los cambios legítimos: el esquema inicial o un cambio que toque `eventos_auditoria`, `infra/bigquery/retencion.sql` (vencimiento de particiones) y un `apply` que cambie el dataset, el de resguardo o sus permisos. Se confirman con quien hizo el cambio (`protoPayload.authenticationInfo.principalEmail`).

Lo que la alerta no detecta:

- La inserción de filas nuevas por streaming o por la Storage Write API: es la misma vía de escritura de la aplicación (la inserción por streaming no genera registro de auditoría). Una fila insertada sin la llave de auditoría no tiene un sello válido y la señala `cli auditoria`.
- El borrado de particiones por su vencimiento: no está entre los eventos de auditoría que documenta BigQuery. Sí se detecta el cambio que configura ese vencimiento en la tabla o en el dataset.
- Los cambios hechos antes de crear la métrica, y la desactivación de la propia alerta: borrar o cambiar la métrica, la política de alertas o los canales de notificación queda en los registros de auditoría de Cloud Logging y Cloud Monitoring, fuera de esta alerta.
- El vencimiento normal de las instantáneas del resguardo (`dias_vigencia_instantaneas`).

**Vencimiento de las instantáneas.** BigQuery exige `bigquery.tables.deleteSnapshot` para crear una instantánea con vencimiento, y una instantánea sin vencimiento propio toma el vencimiento predeterminado del dataset de resguardo. Por eso, con `dias_vigencia_instantaneas` mayor que 0, la cuenta del resguardo recibe `deleteSnapshot` sobre ese dataset y podría borrar instantáneas antes de su vencimiento; ese borrado genera la alerta. Con 0 (por defecto), las instantáneas no vencen y la cuenta no puede borrarlas. `bigquery.tables.updateData` sobre el dataset de resguardo es un requisito de BigQuery para crear instantáneas; la instantánea en sí es de solo lectura.

## Variables

Cada proceso recibe su configuración como variables de entorno: en Cloud Run, en la definición del job o del servicio (con Terraform, `variables_p1` y `variables_p2` más las que fija el módulo); en una máquina, con `docker run --env-file .env` a partir de [`.env.ejemplo`](../.env.ejemplo). Valores por defecto y ejemplos de cada una en [`configuracion.md`](configuracion.md#variables-de-entorno). Obligatorias fuera de `local`:

| Proceso | Variables | Secretos |
|---|---|---|
| P1 | `RAD_JOB=p1`, `RAD_AMBIENTE`, `RAD_PROYECTO_GCP`, `RAD_DATASET_BIGQUERY`, `RAD_BUCKET_DOCUMENTOS`, `RAD_GRAPH_TENANT_ID`, `RAD_GRAPH_CLIENT_ID`, `RAD_BUZON` | `RAD_LLAVE_AUDITORIA`, `RAD_GRAPH_CLIENT_SECRET` |
| P2 | `RAD_JOB=p2`, `RAD_AMBIENTE`, `RAD_PROYECTO_GCP`, `RAD_DATASET_BIGQUERY`, `RAD_BUCKET_DOCUMENTOS`, `RAD_PROVEEDOR_IA`, `RAD_SGDEA_URL`, `RAD_SGDEA_TOKEN_URL`, `RAD_SGDEA_CLIENT_ID`, `RAD_SGDEA_USUARIO_CREADOR` (y `RAD_SGDEA_USUARIO` con `RAD_SGDEA_GRANT=password`); con la verificación externa, `RAD_VERIFICACION_FUENTES_PERSONAS` y `RAD_VERIFICACION_FUENTES_EMPRESAS` | `RAD_LLAVE_AUDITORIA`, `RAD_LLAVE_SEUDONIMO`, `RAD_SGDEA_CLIENT_SECRET` o `RAD_SGDEA_CONTRASENA` |
| Servicio | `RAD_JOB=servicio`, `RAD_AMBIENTE`, `RAD_SERVICIO_CLAVES`, `RAD_PROVEEDOR_IA` (con `RAD_PROYECTO_GCP` para Vertex AI) y las de SGDEA de P2; con `RAD_SERVICIO_REGISTRO=firestore`, `RAD_PROYECTO_GCP` y `RAD_SERVICIO_BUCKET` | `RAD_SGDEA_CLIENT_SECRET` o `RAD_SGDEA_CONTRASENA`; con destinos, `RAD_SERVICIO_LLAVE_FIRMA` |

Si falta una, el proceso termina al arrancar con un mensaje que la nombra; también si recibe una variable `RAD_*` que no reconoce o un valor inválido.

## Secretos

| Variable | Proceso | Contenido |
|---|---|---|
| `RAD_GRAPH_CLIENT_SECRET` | P1 | Secreto de la aplicación de Microsoft Graph |
| `RAD_SGDEA_CLIENT_SECRET` o `RAD_SGDEA_CONTRASENA` | P2 y servicio | Credencial de integración con SGDEA, según `RAD_SGDEA_GRANT` |
| `RAD_LLAVE_AUDITORIA` | P1 y P2 | Llave del sello de la auditoría |
| `RAD_LLAVES_AUDITORIA_ANTERIORES` | P2 y quien verifica la auditoría | Opcional: lista JSON con las llaves de auditoría retiradas, para seguir verificando lo sellado antes de una rotación. Terraform lo crea con `llaves_auditoria_anteriores = true` |
| `RAD_LLAVE_SEUDONIMO` | P2 | Llave de la huella del documento del afectado y de la caché de la verificación externa |
| `RAD_SERVICIO_LLAVE_FIRMA` | Servicio, con destinos | Llave de la firma de los envíos. Terraform no la crea |
| `DATOS_GOV_CO_APP_TOKEN` | P2 | Opcional: token de aplicación de datos.gov.co. Terraform no lo crea |

La IA no tiene secreto: entra a Vertex AI con la cuenta de servicio de cada proceso. Cada secreto llega por referencia a Secret Manager (`secret_key_ref`, versión `latest`), nunca por valor. Una llave de menos de 32 bytes impide arrancar el job. Detalle de cada variable y del resto de la configuración, que no es secreta: [`configuracion.md`](configuracion.md).

## Red

- Salida por la VPC del proyecto hacia los servicios internos de SGDEA y Keycloak (solo P2), y hacia el host de las URLs firmadas que devuelve la reserva de soportes (`putUrl`), donde P2 carga los anexos antes de radicar. Si esos servicios tienen ingreso interno, la salida debe enrutar **todo el tráfico** por la VPC.
- Salida a internet hacia Microsoft Graph (`graph.microsoft.com`, `login.microsoftonline.com`; solo P1) y hacia las APIs de Google (los dos jobs).
- Con la verificación externa activa, salida a internet de P2 hacia los registros públicos configurados (`aplicaciones2.adres.gov.co`; `defunciones.registraduria.gov.co:8443` y `api.ipify.org`; `www.datos.gov.co`). Si la salida de P2 enruta todo el tráfico por la VPC, la VPC necesita salida a internet (Cloud NAT); con una IP fija de salida, se declara en `RAD_VERIFICACION_IP_SALIDA`. La ADRES no responde desde todas las regiones: se verifica el acceso desde la región del job antes de activarla.
- Los jobs no reciben tráfico entrante.

## Microsoft 365

- Una aplicación registrada con permiso de aplicación `Mail.ReadWrite` de Microsoft Graph.
- Limitada por Application Access Policy (o RBAC de Exchange) a los buzones del proceso.
- Por ambiente se configuran el buzón y sus carpetas (`RAD_BUZON`, `RAD_CARPETA_ENTRADA` y `RAD_CARPETA_PROCESADAS`).

## Esquema de BigQuery

- **Ambiente nuevo:** se ejecuta `infra/bigquery/esquema.sql` antes del primer release ([`modelo_datos.md`](modelo_datos.md#ambiente-nuevo)), a mano o con [Infraestructura como código](#infraestructura-como-código-opcional).

## Infraestructura como código (opcional)

`infra/terraform/` define lo que la plantilla del release no crea. Es HCL compatible con Terraform 1.6 o superior y con OpenTofu 1.6 o superior, con el proveedor `hashicorp/google` 8.x. Un estado por ambiente, en el backend `gcs`.

**Qué crea:**

| Recurso | Detalle |
|---|---|
| APIs | Cloud Run, Cloud Scheduler, BigQuery, BigQuery Data Transfer, Cloud Storage, Secret Manager, Vertex AI, IAM, Logging y Monitoring; Document AI y Cloud KMS si se usan. `habilitar_apis = false` no las toca |
| Cuentas de servicio | `<prefijo>-<ambiente>-p1`, `-p2`, `-disparador` y `-resguardo`, con los permisos de [Cuentas de servicio](#cuentas-de-servicio-permisos-mínimos) |
| Roles personalizados | Lectura, escritura y escritura sin lectura de tabla; invocación de modelos de Vertex AI, que reciben los dos jobs salvo que `rol_vertex` indique otro rol; los de la instantánea de auditoría |
| BigQuery | Dataset con time travel (`horas_time_travel`), tablas y filas iniciales de `infra/bigquery/esquema.sql` y permisos por tabla. CMEK opcional (`llave_kms_bigquery`) |
| Auditoría | Dataset de resguardo, consulta programada de la instantánea diaria (`programacion_instantaneas`, vigencia `dias_vigencia_instantaneas`), métrica y alerta `RAD-AUDITORIA-MODIFICADA` (`canales_notificacion`) |
| Cloud Storage | Bucket de documentos con acceso uniforme, prevención de acceso público y versionado. Opcionales: política de retención (`dias_retencion_documentos`; `bloquear_retencion_documentos` la bloquea de forma irreversible), borrado de versiones anteriores (`dias_versiones_anteriores`), CMEK (`llave_kms_documentos`) y configuración de los registros de auditoría de Cloud Storage del proyecto (`auditoria_storage`, desactivada por defecto; ver la advertencia más abajo) |
| Secret Manager | Los secretos de [Secretos](#secretos) (por ejemplo, `<prefijo>-<ambiente>-llave-auditoria` para `RAD_LLAVE_AUDITORIA`), sin versiones, y el acceso de cada job solo a los suyos. El de SGDEA depende de `sgdea_grant` |
| Cloud Scheduler | Un disparador por job (`<job>-disparador`, `programacion_p1` y `programacion_p2`), sin reintentos, y el permiso de su cuenta para ejecutar el job |
| Cloud Run Jobs | Solo con `crear_jobs = true`: los dos jobs con los recursos de [Cloud Run Jobs](#cloud-run-jobs), `RAD_JOB`, las variables comunes, las de `variables_p1` y `variables_p2`, los secretos y la salida de red (`red_p1`, `red_p2`: sin VPC, conector o Direct VPC egress). Fija en P1 `RAD_HILOS_OCR=8`, `RAD_PROCESOS_LECTURA=9` y `RAD_CONCURRENCIA_RECEPCION=4`, y en P2 `RAD_PROVEEDOR_IA=gemini`, `RAD_SGDEA_GRANT` y `RAD_VERIFICACION_EXTERNA`; prevalecen sobre `variables_p1` y `variables_p2`. La imagen la actualiza el release y Terraform no la revierte |

Con `llave_kms_bigquery` o `llave_kms_documentos`, Terraform concede `roles/cloudkms.cryptoKeyEncrypterDecrypter` sobre la llave a la cuenta de servicio de BigQuery o de Cloud Storage del proyecto.

Otras variables (`infra/terraform/variables.tf`):

| Variable | Uso | Por defecto |
|---|---|---|
| `etiquetas` | Etiquetas adicionales de todos los recursos que las admiten | `{}` |
| `ruta_esquema` | Ruta de `esquema.sql` | Vacío: el de `infra/bigquery/` |
| `horas_time_travel` | Time travel del dataset, de 48 a 168 y múltiplo de 24 | `168` |
| `crear_jobs` | Crea los dos Cloud Run Jobs | `false` |
| `crear_disparadores` | Crea los disparadores | `true` |
| `disparadores_pausados` | Deja los disparadores en pausa | `false` |
| `programacion_p1`, `programacion_p2` | Cron de los disparadores | `*/5 * * * *` y `*/2 * * * *` |
| `editores_parametros` | Miembros (`user:`, `group:`) que agregan filas a `parametros_negocio` | `[]` |
| `alerta_auditoria` | Crea la métrica y la alerta `RAD-AUDITORIA-MODIFICADA` | `true` |
| `llaves_auditoria_anteriores` | Crea el secreto de `RAD_LLAVES_AUDITORIA_ANTERIORES` y lo entrega a P2. Se activa al rotar la llave de auditoría, con el valor ya cargado | `false` |
| `auditoria_secretos` | Configuración de los registros de auditoría de Secret Manager del proyecto (por ejemplo `{ DATA_READ = [] }`: quién lee el valor de un secreto). Autoritativa, con las mismas reglas que `auditoria_storage` | `null`: no se toca |
| `ubicacion_bucket` | Ubicación del bucket de documentos | La región del ambiente |
| `region_secretos` | Región de réplica de los secretos | La región del ambiente |
| `region_vertex` | Región de Vertex AI (valor de `RAD_REGION_GCP`) | La región del ambiente |
| `ocr_documentai` | Concede `roles/documentai.apiUser` a P1 (`RAD_PROVEEDOR_OCR=documentai`) | `false` |
| `verificacion_externa` | Fija `RAD_VERIFICACION_EXTERNA=true` en P2. Las fuentes (`RAD_VERIFICACION_FUENTES_*`) van en `variables_p2` | `false` |
| `nombre_job_p1`, `nombre_job_p2` | Nombres de los jobs | `<prefijo>-<ambiente>-p1` y `-p2` |
| `tiempo_maximo_s` | Tiempo máximo de la tarea; también fija `RAD_TIMEOUT_CORRIDA_S` en los jobs que crea el módulo | `3600` |
| `proteccion_borrado_jobs` | Protección contra borrado de los jobs que crea el módulo | `true` |
| `cuentas_despliegue` | Miembros que despliegan los jobs (la identidad del release): reciben `roles/iam.serviceAccountUser` sobre las cuentas de P1 y P2 | `[]` |
| `zona_horaria` | Zona horaria de los disparadores | `Etc/UTC` |

**Qué no crea:** el registro de contenedores y la imagen; la red (VPC, subred, conector, Cloud NAT, acceso privado a Google, firewall y DNS hacia SGDEA y Keycloak); los valores de los secretos; las llaves de Cloud KMS; los canales de notificación; las policy tags de las columnas; el vencimiento de particiones (`infra/bigquery/retencion.sql`); la aplicación de Microsoft 365; el bucket del estado; el servicio, su base de Firestore, su bucket y sus secretos.

**Esquema de BigQuery.** La definición de las tablas está solo en `infra/bigquery/esquema.sql`. Con `aplicar_esquema = true`, Terraform lo ejecuta como un trabajo de BigQuery una sola vez, al crear el ambiente, y no lo vuelve a ejecutar aunque el archivo cambie. Con `aplicar_esquema = false`, `esquema.sql` se ejecuta a mano antes del `apply` ([`modelo_datos.md`](modelo_datos.md#ambiente-nuevo)), porque los permisos por tabla requieren que las tablas existan.

**Uso:**

1. Copiar `ejemplo.tfvars` como `<ambiente>.tfvars` y reemplazar los valores (`*.tfvars` está excluido del control de versiones, salvo el ejemplo).
2. Inicializar con el bucket del estado y aplicar:

   ```bash
   cd infra/terraform
   terraform init -backend-config="bucket=BUCKET_DEL_ESTADO" -backend-config="prefix=radicacion/dev"
   terraform plan -var-file=dev.tfvars -out=dev.tfplan
   terraform apply dev.tfplan
   ```

3. Cargar el valor de cada secreto (las llaves, aleatorias de 32 bytes o más):

   ```bash
   openssl rand -base64 48 | tr -d '\n' | gcloud secrets versions add rad-dev-llave-auditoria --data-file=-
   openssl rand -base64 48 | tr -d '\n' | gcloud secrets versions add rad-dev-llave-seudonimo --data-file=-
   gcloud secrets versions add rad-dev-graph-client-secret --data-file=-        # valor por la entrada estándar
   gcloud secrets versions add rad-dev-sgdea-client-secret --data-file=-
   ```

| Situación | Orden |
|---|---|
| `crear_jobs = true` | Un solo `apply` crea los jobs con `imagen` y sus disparadores. Después, el release actualiza la imagen |
| `crear_jobs = false` | Los disparadores dan permiso sobre jobs existentes: primer `apply` con `crear_disparadores = false`, creación de los jobs con la plantilla del release (con las cuentas `-p1` y `-p2` y los secretos ya creados) y segundo `apply` con `crear_disparadores = true` |
| Migraciones | `disparadores_pausados = true` y `apply` para detenerlos; al terminar, `false` y `apply` |

**Registros de auditoría de Cloud Storage (`auditoria_storage`).** Por defecto (`null`) Terraform no los toca. Con un valor, por ejemplo `{ DATA_WRITE = [] }` (quién crea o borra objetos), administra la configuración de auditoría de `storage.googleapis.com` del proyecto **de forma autoritativa**: el `apply` reemplaza la que ya exista para ese servicio, y los tipos de registro y miembros exentos que no estén en la variable se pierden. Antes de activarla se copia en la variable la configuración actual (`auditConfigs` de `gcloud projects get-iam-policy PROYECTO --format=json`, servicio `storage.googleapis.com`). La configuración de `allServices` no se toca y se suma a esta. El recurso lleva `prevent_destroy`, así que ni `destroy` ni volver a `null` la borran (el `plan` falla); para dejar de administrarla sin borrarla: `tofu state rm 'google_project_iam_audit_config.storage[0]'` y después `auditoria_storage = null`.

**Bloqueo del proveedor.** `infra/terraform/.terraform.lock.hcl` fija la versión del proveedor `hashicorp/google` del registro de OpenTofu y sus hashes para `linux_amd64` (agente del pipeline y estaciones Linux) y `windows_amd64`. Para actualizarlo o agregar una plataforma: `tofu providers lock -platform=linux_amd64 -platform=windows_amd64 [-platform=...]`, y se versiona el archivo resultante. Terraform usa otro registro: su `terraform init` agrega al mismo archivo las entradas de `registry.terraform.io`, que también se versionan.

El dataset, el dataset de resguardo y el bucket llevan `prevent_destroy`: `destroy` falla mientras existan. La identidad que ejecuta Terraform necesita administrar APIs, IAM del proyecto, roles personalizados, cuentas de servicio (y `iam.serviceAccountUser` sobre ellas), BigQuery, Data Transfer, Cloud Storage, Secret Manager, Cloud Scheduler, Cloud Run, Logging y Monitoring.

## Verificación después de desplegar

1. Ejecutar el job P1 manualmente y revisar en Cloud Logging el resumen `RAD-P1-RESUMEN` (recibidas, nuevas, duplicadas, aplazadas, revisión y errores).
2. Ejecutar el job P2 manualmente y revisar el resumen `RAD-P2-RESUMEN` (analizados, radicados, enviados al formulario y aplazados).
3. Confirmar en BigQuery que hay registros en `eventos_auditoria` para las solicitudes procesadas.
4. Si falta configuración, el job termina al arrancar con `ConfiguracionIncompleta`, que indica la variable faltante. La ruta del formulario de validación no es obligatoria: sin ella P2 corre y registra `RAD-FORMULARIO-NO-CONFIGURADO` una vez por corrida mientras haya casos esperando el envío.

Consultas de registros y alertas en [`operacion.md`](operacion.md).
