# Despliegue

Una sola imagen de contenedor (`Dockerfile` de la raíz) desplegada como **un Cloud Run Service**: el microservicio de radicación asistida. Al arrancar lee el buzón, lee los anexos con OCR, analiza con la IA, radica o envía al formulario y atiende los pendientes, sin ninguna llamada externa; además atiende la API y la pantalla de operación ([`servicio.md`](servicio.md)). Los interruptores arrancan apagados: hasta que una persona autorizada los enciende, el servicio no crea radicados ni mueve correos ([interruptores](servicio.md#interruptores)).

![Componentes en Google Cloud](diagramas/componentes_gcp.svg)

## Integración continua y despliegue

| Proceso | Dónde se define | Cuándo corre | Qué hace |
|---|---|---|---|
| Integración continua | `azure-pipelines.yml` de este repositorio | Cada push a `dev`, `uat` o `prod` y cada pull request hacia esas ramas | Calidad y seguridad del código y de la imagen. No publica la imagen ni despliega |
| Despliegue | Mecanismo de la plataforma, fuera de este repositorio | Por cada rama de ambiente | Construye la imagen con el `Dockerfile` de la raíz y la despliega en el Cloud Run Service del ambiente |

### Integración continua

Etapa `Calidad`, con tres trabajos en paralelo:

| Trabajo | Pasos |
|---|---|
| `Pruebas` | Instalación de Tesseract y de las dependencias exactas por hash (`requirements/ci.txt`), verificación de que los archivos bloqueados cubren `pyproject.toml`, `ruff check --select F`, `pip-audit` (imagen y CI), `bandit`, `pytest` (incluido el banco de ataques) con los emuladores de Firestore y Cloud Storage, e inventario de componentes (SBOM CycloneDX, publicado como artefacto `sbom`) |
| `Seguridad` | `gitleaks` sobre todo el historial, Trivy `config` sobre el repositorio (`Dockerfile` e `infra/terraform/`) y Trivy `image` sobre una imagen construida localmente en el agente (`radicacion:ci`), que no se publica |
| `Infraestructura` | OpenTofu fijado por versión y sha256: `tofu fmt -check`, `tofu init -backend=false -lockfile=readonly` (el proveedor debe coincidir con los hashes de `infra/terraform/.terraform.lock.hcl`) y `tofu validate` sobre `infra/terraform/`. No ejecuta `plan` ni usa credenciales de Google Cloud |

Herramientas, versiones y criterio de falla de cada control en [`seguridad.md`](seguridad.md#10-cadena-de-suministro-y-pipeline).

En Azure Repos, la validación de pull requests no la activa la sección `pr` del YAML: se configura como política de validación de compilación en las ramas `dev`, `uat` y `prod`, apuntando a este pipeline. Esa política impide fusionar un cambio que no pase la integración continua, y así ningún cambio sin validar llega a la rama que se despliega.

### Requisitos del despliegue

1. Cada rama de ambiente (`dev`, `uat`, `prod`; `RAD_AMBIENTE` = `dev`, `uat` o `prd`) despliega la imagen en un Cloud Run Service ya creado, con la configuración de [Cloud Run Service](#cloud-run-service).
2. El despliegue solo cambia la imagen: las variables, los secretos, los recursos, la cuenta de servicio, las sondas y el ingreso los define la infraestructura y se conservan.
3. Antes del primer despliegue de un ambiente, su dataset de BigQuery debe existir con las tablas y las filas del candado ([Esquema de BigQuery](#esquema-de-bigquery)), y los secretos con su valor.

## Imagen

`Dockerfile` de la raíz:

- Imagen base `python:3.12-slim` fijada por digest sha256.
- Paquetes del sistema actualizados al construir, sin recomendaciones adicionales: Tesseract y libarchive (lectura de RAR).
- Modelos de Tesseract `spa` (`tessdata_fast` 4.1.0) y `osd` (3.04) descargados por versión y verificados con sha256 al construir (`/opt/tessdata`). `infra/tessdata.sh` instala los mismos en un equipo local o de integración continua (con `TESSDATA_PREFIX` apuntando a esa carpeta), para que lo probado sea lo que opera.
- Dependencias de Python instaladas desde `requirements/imagen.txt` con `--require-hashes` y solo ruedas precompiladas; el paquete propio se instala sin resolver dependencias y `pip check` confirma que no falta ninguna. La construcción falla si no cargan los lectores con bibliotecas nativas (libarchive, JPEG 2000, AVIF y HEIF).
- Catálogos, esquemas y reglas (YAML, CSV y JSON) van como datos del paquete.
- Ejecución con un usuario sin privilegios (`app`, UID 10001); datos de trabajo en `/tmp/datos` (`RAD_DIR_DATOS`), carpeta de entrada local en `/entrada` (`RAD_DIR_ENTRADA`) y `OMP_THREAD_LIMIT=1`.
- `RAD_JOB=servicio` y `RAD_FLUJO=true` por defecto, en el puerto 8080.
- Sin pruebas, muestras, documentación, infraestructura, demostración ni `.env` (`.dockerignore`).
- Comando `python -m radicacion.app.ejecutar`; sin `RAD_AMBIENTE` no arranca. Con `RAD_JOB=p1` o `p2` corre una sola etapa y termina, para operación manual con el servicio detenido.

## Cloud Run Service

| | Valor |
|---|---|
| Nombre | `nombre_servicio` (por defecto `<prefijo>-<ambiente>-servicio`) |
| vCPU y memoria | 4 vCPU y 16 GiB |
| CPU | Siempre asignada (`cpu_idle = false`): el flujo trabaja entre peticiones. Arranque con CPU adicional |
| Instancias | Mínimo 1 y máximo 1: siempre encendida (el buzón se lee sin peticiones) y una sola, porque el registro de trabajos de la API es local (`sqlite`). Para escalar, `registro_trabajos = "firestore"` y más instancias |
| Concurrencia | 80 peticiones por instancia |
| Tiempo máximo de la petición | 3.600 s, para seguir el avance en vivo |
| Entorno de ejecución | Segunda generación |
| Ingreso | Interno (`INGRESS_TRAFFIC_INTERNAL_ONLY`), o interno y balanceador interno. Nunca público |
| Invocación | Con identidad de Google: `roles/run.invoker` solo para las cuentas de `invocadores`; nunca `allUsers` ni `allAuthenticatedUsers` |
| Sonda de arranque | `GET /listo` cada 10 s, hasta 30 intentos: la revisión no recibe tráfico mientras el buzón, la base de conocimiento o la IA no respondan |
| Sonda de vida | `GET /salud` cada 30 s; tras 3 fallas Cloud Run reinicia la instancia |
| Cuenta de servicio | `<prefijo>-<ambiente>-servicio` ([permisos](#cuenta-de-servicio-permisos-mínimos)) |
| Registro de trabajos de la API | `sqlite` en el disco en memoria de la instancia (`RAD_SERVICIO_REGISTRO=sqlite`, retención de 1 día). Son trabajos pasajeros: si la instancia se reinicia, se pierden y se vuelven a pedir; los casos no, están en BigQuery. Opción para escalar: Firestore (`registro_trabajos = "firestore"`), con su base y un bucket para los trabajos de la API (`bucket_servicio`), que comparten las instancias |
| Variables y secretos | [Variables](#variables) y [Secretos](#secretos) |

### Por qué una instancia mínima con CPU siempre asignada

- Con CPU asignada solo durante las peticiones, Cloud Run restringe la CPU entre una y otra: las tareas del buzón y del análisis se detendrían.
- Sin instancia mínima, sin peticiones no habría ninguna instancia y nadie leería el buzón. Con una siempre encendida, el servicio trabaja sin ninguna llamada externa.
- Con Firestore, las instancias adicionales atienden la API. La recepción y el análisis los hace una sola instancia a la vez (candados `p1` y `p2` en `candados_corrida`); si se apaga, otra toma el turno enseguida, y si muere sin avisar, al vencer el candado (`RAD_CANDADO_CORRIDA_S=600`).

### Dimensionamiento

Con 4 vCPU y 16 GiB:

| Valor | Por qué |
|---|---|
| `RAD_HILOS_OCR=4` | Un lector por vCPU; más se pasan del plazo por página |
| `RAD_PROCESOS_LECTURA=5` | Un proceso aislado por lector más uno. Lectores y procesos son del proceso entero: los comparten la recepción del buzón y los trabajos de la API |
| `RAD_CASOS_A_LA_VEZ=5` | Hasta cinco casos a la vez entre el buzón y lo que piden las personas. La mayor parte del tiempo de un caso es espera de la IA, que casi no usa CPU |

Memoria en el peor caso: 1 GiB base + 4 lectores × 512 MB + 5 procesos aislados × 1.536 MB (`RAD_MEMORIA_MAXIMA_LECTURA_MB`) = 10,5 GiB; quedan 5,5 GiB para los casos en curso. Antes de tomar otro caso, el servicio revisa la memoria libre del contenedor y, si no alcanza, espera. El registro de trabajos de la API (`sqlite`) vive en el disco en memoria de la instancia: sus solicitudes y resultados cuentan dentro de los 16 GiB y se borran al día (`RAD_SERVICIO_RETENCION_DIAS=1`). Con menos memoria, la lectura reduce sola sus procesos aislados para caber. Tesseract corre con un hilo por proceso (`OMP_THREAD_LIMIT=1`, fijado en la imagen).

### Acceso

- **Desde la red interna.** Con ingreso interno, el servicio solo acepta tráfico de las redes VPC del proyecto (y de la VPC compartida o del perímetro de VPC Service Controls que lo incluyan): por ejemplo, un sistema en Compute Engine, GKE u otro Cloud Run con salida por la VPC. La dirección es la de la salida `servicio.direccion` de Terraform (`https://<nombre>-<hash>.<región>.run.app`), que la subred alcanza con el acceso privado a Google.
- **Con identidad de Google.** Quien llama presenta un token de identidad de una cuenta de `invocadores`, con la dirección del servicio como audiencia. El token va en `X-Serverless-Authorization` y la clave del sistema en `Authorization`: Cloud Run valida el token y entrega `Authorization` al servicio. Alternativa: un balanceador de aplicaciones interno con un NEG sin servidor (`ingreso = INGRESS_TRAFFIC_INTERNAL_LOAD_BALANCER`) delante del servicio.
- **Con la sesión del SGDEA.** Las personas entran con el token de su sesión y ms-auth dice qué pueden hacer ([sesión](servicio.md#sesión-del-sgdea)). El servicio debe alcanzar la dirección de `RAD_MS_AUTH_URL` por la red interna, y el rol con los permisos `radicacionasistida.*` debe existir en ms-auth. Las versiones que no conocen `RAD_MS_AUTH_URL` no arrancan con ella: se agrega junto con la versión que la usa y se quita antes de volver a una anterior.
- **Con clave y permiso.** Cada sistema lleva su clave de `RAD_SERVICIO_CLAVES` y solo hace lo que permite `RAD_SERVICIO_PERMISOS` ([claves y permisos](servicio.md#claves-y-permisos)). Si una persona usa una clave, se emite una para ella y se liga en `RAD_SERVICIO_PERSONAS`. Cuando todas las personas entran con su sesión, se retiran sus claves. Con un balanceador delante del servicio, `RAD_SERVICIO_SALTOS_PROXY=2`.
- Las sondas de Cloud Run llegan sin credencial a `/salud` y `/listo`, que no devuelven datos de casos.

### Ejecución en exclusión

Cada tarea del flujo toma su candado (`p1` recepción, `p2` análisis) en `candados_corrida` y lo renueva mientras la instancia vive. Debajo siguen el reclamo de cada correo en el buzón y la toma de cada caso con versión: ningún correo ni caso se toma dos veces aunque haya varias instancias ([`servicio.md`](servicio.md#flujo-del-buzón)).

**Requisito:** las filas `p1` y `p2` deben existir en `candados_corrida`. Las crea la carga inicial de `infra/bigquery/esquema.sql`. Sin ellas, la tarea registra `RAD-SERVICIO-CICLO` y `/listo` responde `503`.

## Recursos de Google Cloud

| Recurso | Detalle |
|---|---|
| Registro de contenedores | Repositorio de la imagen que publica el despliegue |
| Cloud Run Service | El servicio de la tabla anterior |
| Firestore | Opcional, solo para escalar a varias instancias: el registro de trabajos de la API (no guarda casos: la base de conocimiento es BigQuery) |
| BigQuery | La base de conocimiento: un dataset en la región del ambiente con las quince tablas de `infra/bigquery/esquema.sql`, incluida `candados_corrida` con una fila por etapa ([`modelo_datos.md`](modelo_datos.md#ambiente-nuevo)), y un dataset de resguardo con las instantáneas diarias de `eventos_auditoria` ([Protección de la auditoría](#protección-de-la-auditoría)). No hay otra base de datos |
| BigQuery Data Transfer Service | La consulta programada que crea la instantánea diaria de `eventos_auditoria` |
| Cloud Storage | El bucket de registros, existente, que recibe los registros del servicio por un sumidero de Cloud Logging ([Registros del servicio](#registros-del-servicio)); con Firestore, otro bucket para las solicitudes y resultados de la API. Los anexos originales no se guardan |
| Secret Manager | Los secretos de la tabla [Secretos](#secretos) |
| Vertex AI | Modelo de IA y vectores de búsqueda por significado, en `RAD_REGION_GCP`; la IA, en `RAD_UBICACION_IA` si se fija |
| Cloud Monitoring | Métrica basada en registros y alerta `RAD-AUDITORIA-MODIFICADA` |

## Cuenta de servicio (permisos mínimos)

Una cuenta para el servicio y una para el resguardo de auditoría. La del servicio tiene los permisos de la recepción, el análisis y la API, incluida la escritura en `parametros_negocio` (los interruptores). Ninguna crea tablas en el dataset de la aplicación, cambia su estructura u opciones ni las borra: eso lo hacen los scripts de `infra/bigquery/` con la cuenta de quien administra el dataset. La del resguardo solo crea instantáneas en el dataset de resguardo.

En BigQuery los permisos se conceden por tabla con roles personalizados; `roles/bigquery.jobUser` en el proyecto es necesario para ejecutar consultas. Los roles predefinidos `bigquery.dataEditor` y `bigquery.dataViewer` no se conceden por tabla: `dataEditor` incluye `bigquery.tables.update` y `bigquery.tables.delete` (cambiar el esquema, el vencimiento o las opciones de la tabla, o borrarla).

| Rol de tabla | Permisos | Permite |
|---|---|---|
| Lectura | `bigquery.tables.get`, `bigquery.tables.getData` | Consultar |
| Escritura | `bigquery.tables.get`, `bigquery.tables.getData`, `bigquery.tables.updateData` | Consultar e insertar, modificar o borrar filas |

| Tabla | Servicio |
|---|---|
| `solicitudes`, `cola_analisis` | Escritura (`MERGE`) |
| `fragmentos`, `datos_extraidos`, `lecturas_completas`, `paginas_leidas`, `referencias_recepcion` | Escritura (la aplicación solo agrega, por streaming) |
| `casos` | Escritura (`MERGE`; `UPDATE` de `recalcular-huellas`) |
| `candados_corrida` | Escritura (`UPDATE` de las filas `p1` y `p2`) |
| `eventos_auditoria` | Escritura (la aplicación inserta, por streaming, y lee el historial de un caso y los motivos de los anexos en cuarentena) |
| `parametros_negocio` | Escritura (la aplicación lee y agrega filas: los cambios de interruptores, con usuario y motivo) |
| `verificaciones_externas` | Escritura (la aplicación solo agrega, por streaming, y lee la caché) |
| `ejemplos_clasificacion`, `ejemplos_lexico` | Lectura (con `RAD_EJEMPLOS_CLASIFICACION=true`). La carga usa la cuenta de quien la ejecuta |
| `ejemplos_reclasificacion` | Lectura (con `RAD_REPLICA_SGDEA_PROYECTO`). La carga (`cli cargar-reclasificaciones`) usa la cuenta de quien la ejecuta |

**Alcance de la escritura.** IAM de BigQuery no distingue la inserción de la modificación. `bigquery.tables.updateData` es el mismo permiso para la inserción por streaming, la Storage Write API, las cargas, las consultas con tabla de destino y el DML (`INSERT`, `UPDATE`, `DELETE`, `MERGE`, `TRUNCATE TABLE`); `bigquery.jobs.create` solo se concede por proyecto y el servicio lo necesita para sus consultas. Con los dos, una cuenta puede modificar, borrar o reemplazar filas de cualquier tabla en la que escribe, incluida `eventos_auditoria`. "Solo agregar" y "solo inserción" describen lo que hace la aplicación, no una restricción de IAM. La auditoría lleva controles adicionales ([Protección de la auditoría](#protección-de-la-auditoría)).

| Permiso | Servicio |
|---|---|
| Bucket del servicio (con Firestore) | `roles/storage.objectUser` |
| Firestore (opcional) | `roles/datastore.user` en el proyecto |
| `roles/bigquery.jobUser` en el proyecto y permisos de tabla | Sí |
| Vertex AI: rol personalizado con `aiplatform.endpoints.predict` (o `roles/aiplatform.user`) | IA, vectores, conteo de tokens de `/listo` y, si está activa, visión sobre regiones dudosas |
| Document AI (`roles/documentai.apiUser`) | Solo con `RAD_PROVEEDOR_OCR=documentai` |
| Secret Manager (`roles/secretmanager.secretAccessor` por secreto) | Solo sus secretos |
| Réplica de SGDEA (solo con `RAD_REPLICA_SGDEA_PROYECTO`) | Rol de tabla de lectura (`bigquery.tables.get`, `bigquery.tables.getData`) sobre `public_solicitud_reclasificacion`, `public_datos_reclasificacion`, `public_datos_reclasificacion_medicina_laboral`, `public_pqrd`, `public_pqrd_solicitud`, `public_iapqrd_radicados_pqrd`, `public_documento_pqrd`, `public_medicina_laboral`, `public_medicina_laboral_afectado`, `public_medicina_laboral_solicitud`, `public_medicina_laboral_remitente`, `public_medicina_laboral_tipo_solicitud`, `public_departamento` y `public_municipio`: reclasificaciones de PQRD, historial de las entidades, verificación de radicados y formulario web. Las consultas corren en el proyecto del servicio, con su `roles/bigquery.jobUser` |

Otras identidades:

| Identidad | Permisos |
|---|---|
| Sistemas que llaman a la API | `roles/run.invoker` sobre el servicio (`invocadores`) y una clave con sus permisos en `RAD_SERVICIO_CLAVES` y `RAD_SERVICIO_PERMISOS` |
| Cuenta del resguardo de auditoría | Sobre `eventos_auditoria`: `bigquery.tables.get`, `bigquery.tables.getData` y `bigquery.tables.createSnapshot`. Sobre el dataset de la aplicación: `bigquery.datasets.get`. Sobre el dataset de resguardo: `bigquery.datasets.get`, `bigquery.tables.create`, `bigquery.tables.get` y `bigquery.tables.updateData`, y además `bigquery.tables.deleteSnapshot` solo si `dias_vigencia_instantaneas` es mayor que 0. En el proyecto: `roles/bigquery.jobUser` |
| Identidad del despliegue | `roles/iam.serviceAccountUser` sobre la cuenta del servicio, para desplegar revisiones que corren con ella |
| Usuarios del negocio | Escritura sobre `parametros_negocio` y `bigquery.jobs.create` en un proyecto: los cambios los hace el negocio con su propio usuario ([`operacion.md`](operacion.md#parámetros-de-negocio)), o con la API ([interruptores](servicio.md#interruptores)) |
| Quien verifica la auditoría | Lectura de `eventos_auditoria` y, para comparar con el resguardo (`cli auditoria --resguardo`), lectura del dataset de resguardo, más `bigquery.jobs.create` en un proyecto. Es una persona o una cuenta distinta de la del servicio, que no tiene acceso al resguardo |

Ninguna cuenta recibe roles básicos (Propietario, Editor, Lector), `roles/bigquery.admin` ni `roles/bigquery.dataEditor` en el proyecto, `roles/secretmanager.secretAccessor` en el proyecto, `roles/iam.serviceAccountTokenCreator` ni llaves de cuenta de servicio. Los datasets se crean con el acceso predeterminado de BigQuery, que da a los roles básicos del proyecto acceso a todas sus tablas: quien administra el proyecto limita esos roles a las personas que deben ver los datos.

### Protección de la auditoría

| Control | Qué cubre |
|---|---|
| Inserción por streaming (`tabledata.insertAll`) | Es la única escritura de la aplicación en `eventos_auditoria`: no ejecuta DML sobre esa tabla |
| Sello HMAC-SHA256 por evento | La alteración de un evento se detecta al recalcular el sello (`cli auditoria`), que también señala la copia de un evento válido y el evento guardado en una fecha distinta de la suya |
| Comparación con el resguardo (`cli auditoria --resguardo`) | El borrado de un evento: lista los eventos de una instantánea que ya no están, con el mismo sello, en la tabla |
| Instantánea diaria en el dataset de resguardo (`<dataset>_resguardo`) | Una consulta programada, con su propia cuenta de servicio, crea cada día una instantánea de solo lectura de `eventos_auditoria`. La cuenta del servicio no tiene acceso a ese dataset. La instantánea solo factura el almacenamiento que deja de compartir con la tabla; su vigencia la fija `dias_vigencia_instantaneas` |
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

El servicio recibe su configuración como variables de entorno de su definición en Cloud Run (con Terraform, `variables_servicio` más las que fija el módulo). En una máquina, `docker run --env-file .env` a partir de [`.env.ejemplo`](../.env.ejemplo). Valores por defecto y ejemplos de cada una en [`configuracion.md`](configuracion.md#variables-de-entorno). Obligatorias fuera de `local`:

| Grupo | Variables |
|---|---|
| Proceso | `RAD_AMBIENTE` (`RAD_JOB=servicio` y `RAD_FLUJO=true` vienen en la imagen y Terraform los fija) |
| Google Cloud | `RAD_PROYECTO_GCP`, `RAD_REGION_GCP`, `RAD_DATASET_BIGQUERY` (la base de conocimiento) |
| Buzón | `RAD_GRAPH_TENANT_ID`, `RAD_GRAPH_CLIENT_ID`, `RAD_BUZON` |
| IA | `RAD_PROVEEDOR_IA=gemini` |
| SGDEA | `RAD_SGDEA_URL`, `RAD_SGDEA_TOKEN_URL`, `RAD_SGDEA_CLIENT_ID`, `RAD_SGDEA_USUARIO_CREADOR` (y `RAD_SGDEA_USUARIO` con `RAD_SGDEA_GRANT=password`) |
| API | `RAD_MS_AUTH_URL` (personas), `RAD_SERVICIO_CLAVES` (sistemas) o las dos; `RAD_SERVICIO_PERMISOS` para las operaciones sobre casos. Solo si se escala con Firestore: `RAD_SERVICIO_REGISTRO=firestore`, `RAD_SERVICIO_BASE_FIRESTORE` y `RAD_SERVICIO_BUCKET` |
| Verificación externa | Con `RAD_VERIFICACION_EXTERNA=true`, `RAD_VERIFICACION_FUENTES_PERSONAS` y `RAD_VERIFICACION_FUENTES_EMPRESAS` |

Si falta una, el servicio termina al arrancar con un mensaje que la nombra; también si recibe una variable `RAD_*` que no reconoce o un valor inválido.

## Secretos

| Variable | Contenido |
|---|---|
| `RAD_GRAPH_CLIENT_SECRET` | Secreto de la aplicación de Microsoft Graph |
| `RAD_SGDEA_CLIENT_SECRET` o `RAD_SGDEA_CONTRASENA` | Credencial de integración con SGDEA, según `RAD_SGDEA_GRANT` |
| `RAD_LLAVE_AUDITORIA` | Llave del sello de la auditoría |
| `RAD_LLAVE_SEUDONIMO` | Llave de la huella del documento del afectado y de la caché de la verificación externa |
| `RAD_LLAVES_AUDITORIA_ANTERIORES` | Opcional: lista JSON con las llaves de auditoría retiradas, para seguir verificando lo sellado antes de una rotación. Terraform lo crea con `llaves_auditoria_anteriores = true` |
| `RAD_SERVICIO_LLAVE_FIRMA` | Con destinos de entrega: llave de la firma de los envíos. Terraform lo crea con `firma_entregas = true` |
| `DATOS_GOV_CO_APP_TOKEN` | Opcional: token de aplicación de datos.gov.co. Terraform no lo crea |

La IA no tiene secreto: entra a Vertex AI con la cuenta de servicio. Cada secreto llega por referencia a Secret Manager (`secret_key_ref`, versión `latest`), nunca por valor. Una llave de menos de 32 bytes impide arrancar. `RAD_SERVICIO_CLAVES` lleva solo el sha256 de cada clave: la clave en claro la guarda cada sistema que llama.

## Red

- **Entrada:** solo desde la red interna ([Acceso](#acceso)). Sin ingreso público.
- **Salida por la VPC** hacia los servicios internos de SGDEA y Keycloak, y hacia el host de las URLs firmadas que devuelve la reserva de soportes (`putUrl`), donde se cargan los anexos antes de radicar. Si esos servicios tienen ingreso interno, la salida debe enrutar **todo el tráfico** por la VPC (`red`: conector o Direct VPC egress).
- **Salida a internet** hacia Microsoft Graph (`graph.microsoft.com`, `login.microsoftonline.com`) y hacia las APIs de Google. Si la salida enruta todo el tráfico por la VPC, la VPC necesita salida a internet (Cloud NAT) y acceso privado a Google.
- Con la verificación externa activa, salida a internet hacia los registros públicos configurados (`aplicaciones2.adres.gov.co`; `defunciones.registraduria.gov.co:8443` y `api.ipify.org`; `www.datos.gov.co`); con una IP fija de salida, se declara en `RAD_VERIFICACION_IP_SALIDA`. La ADRES no responde desde todas las regiones: se verifica el acceso desde la región del servicio antes de activarla.

## Microsoft 365

- Una aplicación registrada con permiso de aplicación `Mail.ReadWrite` de Microsoft Graph.
- Limitada por Application Access Policy (o RBAC de Exchange) a los buzones del proceso.
- Por ambiente se configuran el buzón y sus carpetas (`RAD_BUZON`, `RAD_CARPETA_ENTRADA` y `RAD_CARPETA_PROCESADAS`).
- **Requisito de operación:** el buzón tiene activos el filtro de adjuntos y de enlaces de Microsoft Defender for Office 365 (Safe Attachments, Safe Links y purga automática posterior a la entrega). El sistema no incluye antivirus por firmas ([alcance](seguridad.md#archivos-con-código-malicioso-alcance-de-la-protección)).

## Esquema de BigQuery

- **Ambiente nuevo:** se ejecuta `infra/bigquery/esquema.sql` antes del primer despliegue ([`modelo_datos.md`](modelo_datos.md#ambiente-nuevo)), a mano o con [Infraestructura como código](#infraestructura-como-código-de-referencia).
- **Nombres:** el proyecto y el dataset de la base de conocimiento son los de `RAD_PROYECTO_GCP` y `RAD_DATASET_BIGQUERY`; el servicio no tiene otra base de datos.

## Infraestructura como código (de referencia)

`infra/terraform/` define el servicio y lo que necesita. Es HCL compatible con Terraform 1.6 o superior y con OpenTofu 1.6 o superior, con el proveedor `hashicorp/google` 8.x. Un estado por ambiente, en el backend `gcs`.

**Qué crea:**

| Recurso | Detalle |
|---|---|
| APIs | Cloud Run, BigQuery, BigQuery Data Transfer, Cloud Storage, Secret Manager, Vertex AI, IAM, Logging y Monitoring; Document AI, Firestore y Cloud KMS si se usan. `habilitar_apis = false` no las toca |
| Cuentas de servicio | `<prefijo>-<ambiente>-servicio` y `-resguardo`, con los permisos de [Cuenta de servicio](#cuenta-de-servicio-permisos-mínimos) |
| Roles personalizados | Lectura y escritura de tabla; invocación de modelos de Vertex AI, salvo que `rol_vertex` indique otro rol; los de la instantánea de auditoría |
| BigQuery | Dataset con time travel (`horas_time_travel`), tablas y filas iniciales de `infra/bigquery/esquema.sql` y permisos por tabla. CMEK opcional (`llave_kms_bigquery`) |
| Auditoría | Dataset de resguardo, consulta programada de la instantánea diaria (`programacion_instantaneas`, vigencia `dias_vigencia_instantaneas`), métrica y alerta `RAD-AUDITORIA-MODIFICADA` (`canales_notificacion`) |
| Cloud Storage | Sumidero de Cloud Logging hacia el bucket de registros existente (`bucket_registros`) y su permiso de escritura sobre ese bucket. Opcionales: CMEK del bucket del servicio (`llave_kms_servicio`) y configuración de los registros de auditoría de Cloud Storage del proyecto (`auditoria_storage`, desactivada por defecto; ver la advertencia más abajo). Con Firestore, bucket del servicio (`bucket_servicio`) |
| Firestore | Solo con `registro_trabajos = "firestore"`: base del registro de trabajos (`base_firestore`), con protección contra borrado. `crear_firestore = false` usa una existente |
| Secret Manager | Los secretos de [Secretos](#secretos) (por ejemplo, `<prefijo>-<ambiente>-llave-auditoria` para `RAD_LLAVE_AUDITORIA`), sin versiones, y su acceso para la cuenta del servicio. El de SGDEA depende de `sgdea_grant` |
| Cloud Run Service | El de [Cloud Run Service](#cloud-run-service), con `RAD_JOB=servicio`, `RAD_FLUJO=true`, las variables comunes, las de `variables_servicio`, los secretos, las sondas, el ingreso interno, la salida de red (`red`: sin VPC, conector o Direct VPC egress) y `roles/run.invoker` para `invocadores`. Fija `RAD_PROVEEDOR_IA=gemini`, `RAD_SGDEA_GRANT`, `RAD_VERIFICACION_EXTERNA`, `RAD_HILOS_OCR=4`, `RAD_PROCESOS_LECTURA=5`, `RAD_CASOS_A_LA_VEZ=5`, `RAD_SERVICIO_REGISTRO` (con `sqlite`, `RAD_SERVICIO_RETENCION_DIAS=1`; con `firestore`, `RAD_SERVICIO_BASE_FIRESTORE` y `RAD_SERVICIO_BUCKET`) y `RAD_CANDADO_CORRIDA_S=600`; prevalecen sobre `variables_servicio`. La imagen la actualiza el despliegue y Terraform no la revierte |

Con `llave_kms_bigquery` o `llave_kms_servicio`, Terraform concede `roles/cloudkms.cryptoKeyEncrypterDecrypter` sobre la llave a la cuenta de servicio de BigQuery o de Cloud Storage del proyecto.

**Sumidero de registros.** `bucket_registros` (obligatoria) es el bucket de registros ya existente. Terraform crea el sumidero `<prefijo>-<ambiente>-registros` y concede a su identidad `roles/storage.objectCreator` sobre ese bucket ([Registros del servicio](#registros-del-servicio)).

Otras variables (`infra/terraform/variables.tf`):

| Variable | Uso | Por defecto |
|---|---|---|
| `etiquetas` | Etiquetas adicionales de todos los recursos que las admiten | `{}` |
| `ruta_esquema` | Ruta de `esquema.sql` | Vacío: el de `infra/bigquery/` |
| `horas_time_travel` | Time travel del dataset, de 48 a 168 y múltiplo de 24 | `168` |
| `editores_parametros` | Miembros (`user:`, `group:`) que agregan filas a `parametros_negocio` | `[]` |
| `alerta_auditoria` | Crea la métrica y la alerta `RAD-AUDITORIA-MODIFICADA` | `true` |
| `llaves_auditoria_anteriores` | Crea el secreto de `RAD_LLAVES_AUDITORIA_ANTERIORES`. Se activa al rotar la llave de auditoría, con el valor ya cargado | `false` |
| `auditoria_secretos` | Configuración de los registros de auditoría de Secret Manager del proyecto (por ejemplo `{ DATA_READ = [] }`: quién lee el valor de un secreto). Autoritativa, con las mismas reglas que `auditoria_storage` | `null`: no se toca |
| `ubicacion_bucket` | Ubicación del bucket del servicio | La región del ambiente |
| `region_secretos` | Región de réplica de los secretos | La región del ambiente |
| `region_vertex` | Región de Vertex AI (valor de `RAD_REGION_GCP`) | La región del ambiente |
| `ocr_documentai` | Concede `roles/documentai.apiUser` al servicio (`RAD_PROVEEDOR_OCR=documentai`) | `false` |
| `verificacion_externa` | Fija `RAD_VERIFICACION_EXTERNA=true`. Las fuentes (`RAD_VERIFICACION_FUENTES_*`) van en `variables_servicio` | `false` |
| `nombre_servicio` | Nombre del servicio | `<prefijo>-<ambiente>-servicio` |
| `imagen` | Imagen inicial | Obligatoria |
| `ingreso` | `INGRESS_TRAFFIC_INTERNAL_ONLY` o `INGRESS_TRAFFIC_INTERNAL_LOAD_BALANCER` | Interno |
| `invocadores` | Cuentas o grupos con `roles/run.invoker`; no admite `allUsers` ni `allAuthenticatedUsers` | `[]` |
| `instancias_minimas`, `instancias_maximas` | Escalado; el mínimo no baja de 1 y con `sqlite` el máximo es 1 | `1` y `1` |
| `variables_servicio` | Variables `RAD_*` no secretas | `{}` |
| `firma_entregas` | Crea el secreto de `RAD_SERVICIO_LLAVE_FIRMA` | `false` |
| `registro_trabajos` | `sqlite` (exige `instancias_maximas = 1`) o `firestore` | `sqlite` |
| `crear_firestore`, `base_firestore`, `bucket_servicio` | Con `firestore`: crear la base, su nombre y el bucket | `true`, `<prefijo>-<ambiente>-servicio` y `<proyecto>-<prefijo>-<ambiente>-servicio` |
| `proteccion_borrado_servicio` | Protección contra borrado del servicio | `true` |
| `cuentas_despliegue` | Miembros que despliegan el servicio: reciben `roles/iam.serviceAccountUser` sobre su cuenta | `[]` |

**Qué no crea:** el registro de contenedores y la imagen; la red (VPC, subred, conector, Cloud NAT, acceso privado a Google, firewall, DNS hacia SGDEA y Keycloak, y el balanceador interno si se usa); los valores de los secretos; las llaves de Cloud KMS; los canales de notificación; las policy tags de las columnas; el vencimiento de particiones (`infra/bigquery/retencion.sql`); la aplicación de Microsoft 365; el bucket del estado.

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

3. Cargar el valor de cada secreto (las llaves, aleatorias de 32 bytes o más); mientras falten, la revisión no pasa la sonda de arranque:

   ```bash
   openssl rand -base64 48 | tr -d '\n' | gcloud secrets versions add rad-dev-llave-auditoria --data-file=-
   openssl rand -base64 48 | tr -d '\n' | gcloud secrets versions add rad-dev-llave-seudonimo --data-file=-
   gcloud secrets versions add rad-dev-graph-client-secret --data-file=-        # valor por la entrada estándar
   gcloud secrets versions add rad-dev-sgdea-client-secret --data-file=-
   ```

**Registros de auditoría de Cloud Storage (`auditoria_storage`).** Por defecto (`null`) Terraform no los toca. Con un valor, por ejemplo `{ DATA_WRITE = [] }` (quién crea o borra objetos), administra la configuración de auditoría de `storage.googleapis.com` del proyecto **de forma autoritativa**: el `apply` reemplaza la que ya exista para ese servicio, y los tipos de registro y miembros exentos que no estén en la variable se pierden. Antes de activarla se copia en la variable la configuración actual (`auditConfigs` de `gcloud projects get-iam-policy PROYECTO --format=json`, servicio `storage.googleapis.com`). La configuración de `allServices` no se toca y se suma a esta. El recurso lleva `prevent_destroy`, así que ni `destroy` ni volver a `null` la borran (el `plan` falla); para dejar de administrarla sin borrarla: `tofu state rm 'google_project_iam_audit_config.storage[0]'` y después `auditoria_storage = null`.

**Bloqueo del proveedor.** `infra/terraform/.terraform.lock.hcl` fija la versión del proveedor `hashicorp/google` del registro de OpenTofu y sus hashes para `linux_amd64` (agente del pipeline y estaciones Linux) y `windows_amd64`. Para actualizarlo o agregar una plataforma: `tofu providers lock -platform=linux_amd64 -platform=windows_amd64 [-platform=...]`, y se versiona el archivo resultante. Terraform usa otro registro: su `terraform init` agrega al mismo archivo las entradas de `registry.terraform.io`, que también se versionan.

El dataset y el dataset de resguardo llevan `prevent_destroy`: `destroy` falla mientras existan. La identidad que ejecuta Terraform necesita administrar APIs, IAM del proyecto, roles personalizados, cuentas de servicio (y `iam.serviceAccountUser` sobre ellas), BigQuery, Data Transfer, Cloud Storage, Firestore, Secret Manager, Cloud Run, Logging y Monitoring.

## Registros del servicio

Los anexos originales no se guardan en ningún bucket: el gestor documental es su único repositorio. El bucket del ambiente es **de registros**: allí queda el rastro de lo que pasa en el servicio (recepción, lectura y OCR por anexo, IA, validación, decisión, radicación y errores).

- El servicio escribe sus registros en JSON por la salida estándar, con los datos personales enmascarados ([`operacion.md`](operacion.md#registros)). Cloud Run los entrega a Cloud Logging.
- Un sumidero de Cloud Logging (`google_logging_project_sink`), filtrado por `resource.type="cloud_run_revision"` y el nombre del servicio, los escribe en el bucket de registros, en archivos JSON por hora.
- El bucket existe antes del despliegue (lo administra la plataforma) y se indica en `bucket_registros`, por ejemplo `<bucket de registros>`. Terraform no lo crea: agrega el sumidero y concede a su identidad `roles/storage.objectCreator` solo sobre ese bucket.
- El bucket lleva acceso uniforme y bloqueo del acceso público. Versionado opcional.
- **Retención propuesta:** 400 días en el bucket (igual a la ventana de lectura de la auditoría), con una regla de ciclo de vida que borra los objetos de más edad. La política de retención y su bloqueo los fija la plataforma según la tabla de retención documental de la entidad.
- El servicio no necesita variables `RAD_*` para los registros.

## Verificación después de desplegar

1. `GET /listo` desde la red interna responde `200`, con `buzon`, `base_conocimiento` e `ia` en `ok` y las dos tareas `con_turno`.
2. `GET /v1/interruptores` responde los tres apagados: el servicio analiza y envía al formulario, sin radicar ni mover, hasta que una persona autorizada los encienda.
3. En Cloud Logging, `RAD-P1-RESUMEN` y `RAD-P2-RESUMEN` aparecen en cuanto llega un correo; `RAD-SERVICIO-CICLO` no aparece.
4. En BigQuery hay registros en `eventos_auditoria` para las solicitudes procesadas.
5. Si falta configuración, el servicio termina al arrancar con `ConfiguracionIncompleta`, que indica la variable faltante, y la revisión no recibe tráfico. La ruta del formulario de validación no es obligatoria: sin ella el análisis corre y registra `RAD-FORMULARIO-NO-CONFIGURADO` mientras haya casos esperando el envío.

Consultas de registros y alertas en [`operacion.md`](operacion.md).
