# Configuración

El sistema se configura en tres niveles:

| Nivel | Dónde | Cambia con |
|---|---|---|
| [Variables de entorno](#variables-de-entorno) | Variables `RAD_*` de cada Cloud Run Job (o archivo `.env` en local) | Actualización de la definición del job |
| [Parámetros de negocio](#parámetros-de-negocio) | Tabla `parametros_negocio` (o `.datos/parametros.json` en local) | Una fila nueva, sin despliegue |
| [Catálogos](#catálogos) | Archivos YAML y CSV dentro del paquete `radicacion/` | Una versión nueva de la imagen |

## Variables de entorno

Fuente: `radicacion/config.py` (clase `Config`), `radicacion/app/ejecutar.py` (`RAD_JOB`) y `radicacion/servicio/__main__.py` (`PORT`).

- Todas llevan el prefijo `RAD_`. También se leen de un archivo `.env` en el directorio de trabajo, si existe; `.env` está excluido del control de versiones y de la imagen.
- Booleanos: `true` o `false`. Listas y diccionarios: JSON, por ejemplo `RAD_DOMINIOS_URL_PERMITIDOS='["dominio.gov.co"]'`.
- Los secretos (marcados con **Secreto**) se entregan desde Secret Manager como variables de entorno; nunca van en el repositorio ni en la imagen.
- Columna **Job**: `P1`, `P2`, `Ambos` o `Local` (solo ejecución local y evaluación).

### Obligatorias en Google Cloud

Con `RAD_AMBIENTE` distinto de `local`, cada job termina al arrancar con `ConfiguracionIncompleta` (alerta `RAD-P1-CORRIDA-FALLIDA` o `RAD-P2-CORRIDA-FALLIDA`) si falta alguna de sus variables obligatorias. Cada job exige solo las suyas: P1 no requiere SGDEA y P2 no requiere Microsoft Graph.

| Variable | P1 | P2 |
|---|---|---|
| `RAD_JOB` | `p1` | `p2` |
| `RAD_AMBIENTE` | `dev`, `uat` o `prd` | `dev`, `uat` o `prd` |
| `RAD_PROYECTO_GCP`, `RAD_DATASET_BIGQUERY`, `RAD_BUCKET_DOCUMENTOS` | Sí | Sí |
| `RAD_LLAVE_AUDITORIA` (secreto) | Sí | Sí |
| `RAD_GRAPH_TENANT_ID`, `RAD_GRAPH_CLIENT_ID`, `RAD_GRAPH_CLIENT_SECRET` (secreto), `RAD_BUZON` | Sí | — |
| `RAD_LLAVE_SEUDONIMO` (secreto) | — | Sí |
| `RAD_SGDEA_URL`, `RAD_SGDEA_TOKEN_URL`, `RAD_SGDEA_CLIENT_ID`, `RAD_SGDEA_USUARIO_CREADOR` | — | Sí |
| `RAD_SGDEA_CLIENT_SECRET` (secreto), o `RAD_SGDEA_USUARIO` y `RAD_SGDEA_CONTRASENA` (secreto) | — | Según `RAD_SGDEA_GRANT` |
| `RAD_PROVEEDOR_IA` con un proveedor real | — | Sí (con `simulado`, el valor por defecto, P2 no arranca fuera de local) |
| `RAD_VERIFICACION_FUENTES_PERSONAS`, `RAD_VERIFICACION_FUENTES_EMPRESAS` y, si un registro configurado exige captcha, `TWOCAPTCHA_API_KEY` (secreto) | — | Solo con `RAD_VERIFICACION_EXTERNA=true` |

**Servicio** (`RAD_JOB=servicio`) fuera de `local`: `RAD_SERVICIO_CLAVES`, `RAD_PROVEEDOR_IA` con un proveedor real y las variables de SGDEA de P2, que usa solo para consultar personas y empresas. Con destinos, `RAD_SERVICIO_LLAVE_FIRMA`; con `RAD_SERVICIO_REGISTRO=firestore`, `RAD_PROYECTO_GCP` y `RAD_SERVICIO_BUCKET`. No usa BigQuery ni el bucket de documentos. La falta de las de IA o SGDEA aparece al atender el primer trabajo, que queda `fallido`.

Las URL de SGDEA y Keycloak deben ser `https` y sin credenciales; si no lo son, P2 no arranca.

### General y ejecución

| Variable | Job | Descripción | Por defecto |
|---|---|---|---|
| `RAD_JOB` | Ambos | Job que corre la imagen (`python -m radicacion.app.ejecutar`): `p1`, `p2` o `servicio`. Otro valor o vacío termina con código 2 | — |
| `RAD_AMBIENTE` | Ambos | `local` (SQLite, disco y servicios simulados) o `dev`, `uat`, `prd` (Google Cloud). La aplicación trata cualquier valor distinto de `local` como Google Cloud; Terraform solo admite `dev`, `uat` y `prd` | `local` |
| `RAD_DIR_DATOS` | Ambos | Directorio de datos locales y de trabajo. En la imagen: `/tmp/datos` | `.datos/` en la raíz del repositorio |
| `RAD_DIR_ENTRADA` | Local | Carpeta de solicitudes que lee P1 con `RAD_AMBIENTE=local` (y `procesar` sin carpeta); P1 escribe en ella el registro de procesadas | `muestras/` en la raíz del repositorio; en la imagen, `/entrada` |
| `RAD_DIR_CATALOGOS` | P2 | Directorio de los catálogos de tipos de gestión, áreas y reglas de asignación | `radicacion/reglas/catalogos` |

### Google Cloud

| Variable | Job | Descripción | Por defecto |
|---|---|---|---|
| `RAD_PROYECTO_GCP` | Ambos | Proyecto de Google Cloud. Obligatorio también con `vertex` en `RAD_PROVEEDOR_IA`, y con `gemini` o `RAD_VISION_REGIONES=true` si no se define `GEMINI_API_KEY` | — |
| `RAD_REGION_GCP` | Ambos | Región de Vertex AI (IA, vectores y visión) | `us-east1` |
| `RAD_DATASET_BIGQUERY` | Ambos | Dataset de la base de conocimiento | — |
| `RAD_BUCKET_DOCUMENTOS` | Ambos | Bucket de los documentos originales | — |
| `RAD_BIGQUERY_MAX_BYTES` | Ambos | Tope de bytes facturables de cada consulta de BigQuery; una consulta que lo supere falla en lugar de cobrarse | `1073741824` (1 GiB) |
| `RAD_LLAVE_AUDITORIA` | Ambos | **Secreto.** Llave aleatoria de 32 bytes o más para el sello HMAC-SHA256 de cada evento de auditoría | — |
| `RAD_LLAVE_SEUDONIMO` | P2 | **Secreto.** Llave aleatoria de 32 bytes o más para la huella HMAC-SHA256 del documento del afectado (`casos.huella_documento`). Si cambia, se ejecuta `recalcular-huellas` ([`modelo_datos.md`](modelo_datos.md#ambiente-existente)) | — |

### Servicio

Solo con `RAD_JOB=servicio` ([`servicio.md`](servicio.md)). La lectura, la IA y las fuentes usan las mismas variables de P1 y P2.

| Variable | Descripción | Por defecto |
|---|---|---|
| `RAD_SERVICIO_CLAVES` | Diccionario JSON: nombre del sistema que llama → sha256 de su clave, 64 caracteres hexadecimales en minúscula. Obligatoria fuera de `local` | `{}` |
| `RAD_SERVICIO_DESTINOS` | Diccionario JSON: nombre del destino → dirección `https`, sin credenciales, que recibe los resultados | `{}` |
| `RAD_SERVICIO_LLAVE_FIRMA` | **Secreto.** Llave con que se firman los envíos, de 32 bytes o más. Obligatoria con destinos | — |
| `RAD_SERVICIO_REGISTRO` | `sqlite` (una instancia) o `firestore` (varias) | `sqlite` |
| `RAD_SERVICIO_BASE_FIRESTORE` | Base de Firestore, en modo nativo | `(default)` |
| `RAD_SERVICIO_BUCKET` | Bucket del contenido y los resultados. Obligatorio con `firestore` fuera de `local`, junto con `RAD_PROYECTO_GCP` | — |
| `RAD_SERVICIO_TRABAJOS_A_LA_VEZ` | Solicitudes de personas que se procesan a la vez, de 1 a 32; las de fondo usan un turno aparte | `3` |
| `RAD_SERVICIO_RETENCION_DIAS` | Días que se conservan la solicitud, su avance y su resultado, mínimo 1 | `7` |
| `PORT` | Puerto en el que escucha | `8080` |

### Corrida, exclusión y resiliencia

| Variable | Job | Descripción | Por defecto |
|---|---|---|---|
| `RAD_TIMEOUT_CORRIDA_S` | Ambos | Igual al tiempo máximo de la tarea del Cloud Run Job | `3600` |
| `RAD_MARGEN_CORRIDA_S` | Ambos | Margen antes del tiempo máximo: dentro de él la corrida no reclama mensajes ni casos nuevos | `180` |
| `RAD_CANDADO_CORRIDA_S` | Ambos | Vigencia del candado de exclusión de cada job; mayor que el tiempo máximo de un mensaje o de un caso | `1200` |
| `RAD_FALLAS_PARA_ABRIR_CIRCUITO` | Ambos | Fallas seguidas que detienen la recepción de P1 y el análisis de P2 (fallas transitorias) y la conciliación (cualquier error), y que abren el corte de circuito de la IA y de SGDEA | `5` |
| `RAD_SEGUNDOS_REAPERTURA_CIRCUITO` | P2 | Tiempo con el circuito abierto antes de volver a intentar | `60` |

### P1 · Recepción por correo (Microsoft Graph)

| Variable | Descripción | Por defecto |
|---|---|---|
| `RAD_GRAPH_TENANT_ID` | Inquilino de Microsoft 365 | — |
| `RAD_GRAPH_CLIENT_ID` | Aplicación registrada con permisos de aplicación sobre el correo | — |
| `RAD_GRAPH_CLIENT_SECRET` | **Secreto.** Secreto de la aplicación | — |
| `RAD_BUZON` | Buzón del proceso | — |
| `RAD_CARPETA_ENTRADA` | Carpeta que se lee | `inbox` |
| `RAD_CARPETA_PROCESADAS` | Carpeta a la que se mueven los mensajes con desenlace (no los de revisión). Sin valor, no se mueven | — |
| `RAD_CORREO_PREFIJO_CATEGORIAS` | Prefijo de las categorías de estado del mensaje ([`arquitectura.md`](arquitectura.md#recepción-por-correo)) | `RAD` |
| `RAD_CAMPOS_VOLATILES_FORMULARIO` | JSON con los nombres de los campos del formulario web que cambian en cada envío (id de envío, fecha u hora de envío, token, captcha) y no entran en la clave de deduplicación. Se comparan sin tildes, mayúsculas ni conectores (`Fecha de envío` = `fecha_envio`) | `["id_envio", "fecha_envio", "hora_envio", "token", "captcha", ...]` (ver `radicacion/config.py`) |
| `RAD_CORREO_NOMBRES_CATEGORIAS` | JSON que reemplaza etiquetas de las categorías. Claves: `en_proceso`, `reintento`, `nueva`, `complemento`, `duplicado`, `complemento_de_radicado`, `revision`, `solicitud`, `asociada`, `radicado`. Ejemplo: `{"revision": "REVISION-MANUAL"}` | `{}` |
| `RAD_CORREO_MAX_REINTENTOS` | Aplazamientos por fallas transitorias antes de pasar a revisión | `12` |
| `RAD_CORREO_MAX_RECLAMOS` | Reclamos vencidos sin cierre antes de pasar a revisión | `5` |
| `RAD_CORREO_RECLAMO_VENCE_S` | Tiempo tras el cual otra corrida puede retomar un reclamo sin cierre | `1800` |
| `RAD_CORREO_VENTANA_DIAS` | Solo mensajes recibidos en los últimos N días (`0`: todos) | `0` |
| `RAD_LOTE_RECEPCION` | Mensajes como máximo por corrida | `20` |
| `RAD_LOTE_RELECTURA` | Solicitudes de corridas anteriores con partes sin leer por tiempo que se releen como máximo por corrida, después de los mensajes y con el tiempo que quede (`RAD_PRESUPUESTO_SOLICITUD_S` por solicitud). `0`: no se relee | `20` |
| `RAD_CONCURRENCIA_RECEPCION` | Mensajes atendidos a la vez; los de un mismo hilo nunca a la vez | `1` |
| `RAD_PRESUPUESTO_SOLICITUD_S` | Tiempo reservado por mensaje; si no alcanza, el mensaje queda sin reclamar para la siguiente corrida | `600` |

### P1 · Validación de seguridad de anexos

Contexto de cada límite en [`seguridad.md`](seguridad.md#6-aislamiento-y-límites).

| Variable | Descripción | Por defecto |
|---|---|---|
| `RAD_TAMANO_MAXIMO_ANEXO_MB` | Tamaño máximo por anexo | `200` |
| `RAD_TAMANO_MAXIMO_TOTAL_MB` | Tamaño máximo total por solicitud (y descomprimido declarado) | `1024` |
| `RAD_MAX_ANEXOS` | Anexos por solicitud (tope de seguridad amplio; lo gobiernan el tamaño total y el tiempo de lectura) | `200` |
| `RAD_MAX_PROFUNDIDAD_ZIP` | Niveles de comprimido; `1` no permite un comprimido dentro de otro | `5` |
| `RAD_MAX_PAGINAS_PDF` | Páginas por PDF, imagen o presentación que se leen (contra bombas de páginas; el límite real es el tiempo de lectura); por encima, advertencia y lectura incompleta | `3000` |
| `RAD_MAX_INSPECCIONES_ANEXO` | Inspecciones aisladas (PDF, 7z, RAR, TAR, GZ/BZ2/XZ, cabeceras de imagen) por anexo raíz | `100` |
| `RAD_TIPOS_PERMITIDOS` | Lista JSON de tipos MIME permitidos ([`seguridad.md`](seguridad.md#4-formatos)) | Los de [formatos](seguridad.md#4-formatos) |
| `RAD_DOMINIOS_URL_PERMITIDOS` | Lista JSON de dominios cuyos enlaces no generan advertencia | `["positiva.gov.co", "sealmail.juntanacional.co"]` |

### P1 · Lectura

| Variable | Descripción | Por defecto |
|---|---|---|
| `RAD_PAGINAS_PRIORITARIAS` | Páginas (u hojas) de cada anexo que se leen en la fase prioritaria | `2` |
| `RAD_MAX_CARACTERES_FRAGMENTO` | Caracteres máximos por fragmento | `1200` |
| `RAD_MAX_PROFUNDIDAD_CONTENEDORES` | Niveles de EML, MSG, ZIP y PDF con embebidos dentro de otros contenedores | `5` |
| `RAD_PPP_OCR` | Resolución de las páginas que van a OCR (puntos por pulgada) | `300` |
| `RAD_PAGINAS_POR_BLOQUE` | Páginas extraídas por tarea aislada | `15` |
| `RAD_AISLAR_LECTURA` | Cada documento se analiza en un proceso aparte | `true` |
| `RAD_PROCESOS_LECTURA` | Procesos trabajadores de lectura aislada: uno por hilo de OCR (preparación de imágenes y recortes) más uno para la extracción del siguiente tramo | `3` |
| `RAD_TIEMPO_MAXIMO_DOCUMENTO_S` | Tiempo máximo de análisis por documento | `240` |
| `RAD_TIEMPO_MAXIMO_SOLICITUD_S` | Tiempo máximo de lectura por solicitud, OCR incluido; la verificación de firmas de los anexos tiene su propio tope (`RAD_FIRMA_TIEMPO_MAXIMO_S`) y no se descuenta de este | `420` |
| `RAD_MAX_PAGINAS_OCR_ANEXO` | Páginas o regiones que van a OCR por anexo; pasado el tope solo se usa el texto nativo y el anexo queda incompleto, a la vista del radicador | `3000` |
| `RAD_MEMORIA_MAXIMA_LECTURA_MB` | Memoria por proceso de lectura (solo Linux) | `1536` |
| `RAD_HILOS_OCR` | Páginas leídas a la vez en todo el equipo, entre todos los anexos de todas las solicitudes; igual a los vCPU del job P1 | `2` |
| `RAD_LECTURA_DE_FONDO` | La lectura usa hasta la mitad de los lectores y cede el turno a las solicitudes que una persona está esperando | `false` |
| `RAD_MAX_INTENTOS_LECTURA` | Lecturas en total, contando la primera, de una página o un tramo que no se leyó por tiempo; las siguientes ocurren en corridas posteriores ([`arquitectura.md`](arquitectura.md#lectura)). Con `documentai` cada relectura de una página se cobra. `1`: no se relee. Mínimo 1 | `3` |
| `RAD_MAX_CLAVES_CANDIDATAS` | PDF, comprimido o documento de Office con contraseña: cuántos documentos, NIT y números del caso se prueban como clave (nunca se registran) | `300` |

### P1 · Firmas digitales

Verificación de firmas de P7M, P7S y PDF firmados ([`seguridad.md`](seguridad.md#firmas-digitales)). Un archivo configurado que no existe impide iniciar.

| Variable | Descripción | Por defecto |
|---|---|---|
| `RAD_FIRMA_RAICES` | Lista JSON de rutas a certificados raíz de confianza (PEM, uno o varios por archivo, o DER). Vacía: la confianza no se evalúa y una firma íntegra queda `firma_integra_sin_confianza` | `[]` |
| `RAD_FIRMA_REVOCACION` | `desactivada`, `local` (listas de `RAD_FIRMA_CRLS`) o `en_linea` (además OCSP y CRL publicadas en los certificados; requiere salida a internet desde el job P1) | `desactivada` |
| `RAD_FIRMA_CRLS` | Lista JSON de rutas a listas de revocación (PEM o DER) | `[]` |
| `RAD_FIRMA_TIMEOUT_REVOCACION_S` | Tiempo máximo de cada consulta OCSP o descarga de CRL (`en_linea`), sin pasar del tiempo que le quede a la verificación | `10` |
| `RAD_FIRMA_TIEMPO_MAXIMO_S` | Tiempo para verificar las firmas de todos los anexos de una solicitud; no se descuenta del tiempo de lectura del documento ni de la solicitud. Dentro de un contenedor (ZIP, 7z, correo, PDF con archivos embebidos), el mismo tope para sus documentos, dentro del tiempo de lectura del contenedor. Lo que no alcanza queda `firma_no_verificable` (`tiempo_agotado`) | `60` |
| `RAD_FIRMA_ANTIGUEDAD_MAXIMA_OCSP_S` | Respuesta OCSP sin `nextUpdate`: antigüedad máxima de su `thisUpdate` para aceptarla | `3600` |

### P1 · OCR y visión

| Variable | Descripción | Por defecto |
|---|---|---|
| `RAD_PROVEEDOR_OCR` | `tesseract` (en el propio job, sin costo), `documentai` (opcional, con costo por página) o `simulado` (solo con `RAD_AMBIENTE=local`) | `tesseract` |
| `RAD_RUTA_TESSERACT` | Ejecutable de Tesseract si no está en el PATH | — |
| `RAD_IDIOMA_TESSERACT` | Modelo de idioma de Tesseract | `spa` |
| `RAD_TIMEOUT_OCR_S` | Tiempo máximo de cada llamada al OCR o de cada tarea de preparación de la imagen | `40` |
| `RAD_MAX_REINTENTOS_OCR` | Reintentos dirigidos por página (con `documentai`, como máximo 1: cada uno se cobra) | `2` |
| `RAD_PRESUPUESTO_OCR_PAGINA_S` | Plazo de lectura de una página (preparación, reintentos y relectura de campos); lo que quede limita cada tarea aislada y cada llamada al motor, con un mínimo de 20 s para la primera lectura. Mínimo 10: con menos no inicia | `90` |
| `RAD_RELEER_CAMPOS_OCR` | Segunda lectura por recortes de cédula, NIT, siniestro, radicado y fechas, con votación entre variantes (solo con `tesseract`) | `true` |
| `RAD_DOCUMENTAI_PROCESADOR` | Id del procesador Enterprise Document OCR (con `documentai`) | — |
| `RAD_DOCUMENTAI_REGION` | `us` o `eu` | `us` |
| `RAD_DOCUMENTAI_VERSION` | Versión del procesador | `pretrained-ocr-v2.1-2024-08-07` |
| `RAD_VISION_REGIONES` | Visión de IA sobre recortes de baja confianza; su lectura siempre queda para revisión humana. Requiere `RAD_PROYECTO_GCP` | `false` |
| `RAD_MAX_REGIONES_VISION` | Recortes enviados a visión por página | `50` |
| `RAD_MAX_IMAGENES_VISION_SOLICITUD` | Recortes enviados a visión por solicitud | `500` |

La visión usa `RAD_MODELO_IA`, `RAD_REGION_GCP` y `RAD_TIMEOUT_IA_S`.

### P2 · IA

| Variable | Descripción | Por defecto |
|---|---|---|
| `RAD_PROVEEDOR_IA` | `simulado` (solo con `RAD_AMBIENTE=local`), o uno o varios de `vertex`, `gemini`, `openai` y `anthropic`, separados por coma y en orden ([cadena de proveedores](#cadena-de-proveedores)). El comando `evaluar` no la usa: la IA real se pide con `--ia` | `simulado` |
| `RAD_MODELO_IA` | Modelo de Gemini, en Vertex AI o en su API | `gemini-2.5-flash` |
| `OPENAI_API_KEY` (o `RAD_OPENAI_API_KEY`) | Clave de OpenAI. Obligatoria si `openai` está en la lista | — |
| `RAD_MODELO_OPENAI` | Modelo de OpenAI | `gpt-6.1-terra` |
| `ANTHROPIC_API_KEY` (o `RAD_ANTHROPIC_API_KEY`) | Clave de Anthropic. Obligatoria si `anthropic` está en la lista | — |
| `RAD_MODELO_ANTHROPIC` | Modelo de Anthropic | `claude-opus-5-5` |
| `RAD_TIMEOUT_IA_RESPALDO_S` | Tiempo máximo por llamada a OpenAI y a Anthropic | `180` |
| `GEMINI_API_KEY` (o `RAD_GEMINI_API_KEY`) | Clave de la API de Gemini. Si está definida, la IA, la visión y los vectores usan la API de Gemini en vez de Vertex AI y no hace falta `RAD_PROYECTO_GCP`. Con clave, usar `RAD_MODELO_IA=gemini-3.5-flash` | — |
| `RAD_TIMEOUT_IA_S` | Tiempo máximo por llamada a Gemini | `30` |
| `RAD_INTENTOS_IA` | Intentos de cada llamada a la IA ante una falla pasajera (conexión cortada, tiempo agotado, cuota) | `4` |
| `RAD_VOTOS_IA` | Respuestas independientes de la IA por solicitud (semillas distintas, en paralelo): cada campo toma el valor de la mayoría; sin mayoría queda sin valor y en revisión (`ia_sin_mayoria`). Con temperatura 0 las respuestas salen idénticas aunque cambie la semilla: votar solo multiplica el costo | `1` |
| `RAD_VOTOS_IA_DESEMPATE` | Respuestas más que se piden solo si las primeras no son unánimes en la clasificación o en un campo de identidad (documentos, NIT, nombres); se vota con todas | `0` |

#### Cadena de proveedores

Con `RAD_PROVEEDOR_IA=vertex,gemini,openai,anthropic`, cada consulta se le hace al primero. Si falla después de sus reintentos, la rechaza o no devuelve un JSON utilizable, la responde el siguiente.

- El contenido de la solicitud solo se envía a los proveedores de la lista.
- `gemini` usa la API de Gemini si hay `GEMINI_API_KEY` y, si no, Vertex AI. `vertex` siempre usa Vertex AI.
- Un nombre desconocido, o un proveedor sin su clave o sin su biblioteca, detiene el arranque con un mensaje que dice qué falta.
- La visión y los vectores usan Gemini o Vertex AI, sin cadena.
- OpenAI y Anthropic requieren el extra `ia` (`uv pip install -e ".[ia]"`); Gemini y Vertex AI, el extra `gcp`. La imagen trae los dos.

`python -m radicacion.app.cli probar-ia` le hace a cada proveedor de la lista una consulta ficticia y muestra si funciona o la causa de la falla.

### P2 · Ejemplos de clasificación

| Variable | Descripción | Por defecto |
|---|---|---|
| `RAD_EJEMPLOS_CLASIFICACION` | Agrega a la clasificación los radicados históricos parecidos del índice ([`arquitectura.md`](arquitectura.md#base-de-conocimiento)). Sin índice cargado no tiene efecto | `false` |
| `RAD_EJEMPLOS_CLASIFICACION_K` | Casos históricos por solicitud | `5` |
| `RAD_RUTA_EJEMPLOS` | Local: archivo SQLite del índice. Fuera de local el índice es la tabla `ejemplos_clasificacion` del dataset | — |
| `RAD_REPLICA_SGDEA_PROYECTO` | Proyecto de la réplica de SGDEA en BigQuery; solo lo usa la carga del índice (`cli cargar-ejemplos`), en lectura | — |
| `RAD_REPLICA_SGDEA_DATASET` | Dataset de la réplica de SGDEA | `bronce_gcpprolinktic` |

### P2 · Corrida

| Variable | Descripción | Por defecto |
|---|---|---|
| `RAD_LOTE_ANALISIS` | Solicitudes como máximo por corrida en el análisis | `50` |
| `RAD_LOTE_PENDIENTES` | Casos como máximo por grupo de pendientes | `100` |
| `RAD_LOTE_CONCILIACION` | Casos como máximo en la conciliación | `100` |
| `RAD_PRESUPUESTO_CASO_S` | Tiempo reservado por caso; si no alcanza, el caso queda para la siguiente corrida | `180` |
| `RAD_RECLAMO_CASO_S` | Vigencia del reclamo de un caso por una corrida | `900` |

### P2 · SGDEA

Contrato de cada servicio en [`integracion_sgdea.md`](integracion_sgdea.md).

| Variable | Descripción | Por defecto |
|---|---|---|
| `RAD_SGDEA_URL` | URL `https` de la API (radicación, trazabilidad, documentos y formulario) | — |
| `RAD_SGDEA_URL_PERSONAS` | URL `https` del servicio de personas, si es distinto | `RAD_SGDEA_URL` |
| `RAD_SGDEA_URL_EMPRESAS` | URL `https` del servicio de empresas, si es distinto | `RAD_SGDEA_URL` |
| `RAD_SGDEA_TOKEN_URL` | Endpoint de token del realm de Keycloak | — |
| `RAD_SGDEA_CLIENT_ID` | Cliente de Keycloak | — |
| `RAD_SGDEA_CLIENT_SECRET` | **Secreto.** Obligatorio con `client_credentials` | — |
| `RAD_SGDEA_GRANT` | `client_credentials` o `password` | `client_credentials` |
| `RAD_SGDEA_USUARIO` | Usuario de integración (solo con `password`) | — |
| `RAD_SGDEA_CONTRASENA` | **Secreto.** Contraseña del usuario (solo con `password`) | — |
| `RAD_SGDEA_SCOPE` | Alcance del token, si el realm lo exige | — |
| `RAD_SGDEA_USUARIO_CREADOR` | Código del usuario creador dedicado a la integración (entero); distingue lo radicado por el sistema | — |
| `RAD_SGDEA_TIMEOUT_S` | Tiempo máximo por consulta | `15` |
| `RAD_SGDEA_TIMEOUT_RADICACION_S` | Tiempo máximo de la radicación, los adjuntos y el envío al formulario | `60` |
| `RAD_SGDEA_MAX_VERIFICACIONES` | Corridas que verifican una radicación sin respuesta clara antes de enviarla al formulario | `3` |
| `RAD_SGDEA_MAX_INTENTOS_ADJUNTOS` | Corridas que reintentan los adjuntos no confirmados de un radicado | `3` |

### P2 · Verificación externa

Contraste de la identidad con registros públicos de personas y empresas ([`arquitectura.md`](arquitectura.md#resolución-de-campos)). Apagada, P2 no consulta registros ni usa la tabla `verificaciones_externas`. Los registros se consultan por Internet: con `red_p2`, la salida del job debe llegar a ellos.

| Variable | Descripción | Por defecto |
|---|---|---|
| `RAD_VERIFICACION_EXTERNA` | Activa la verificación externa | `false` |
| `RAD_VERIFICACION_CUANDO` | Situaciones en que se consulta: `no_encontrada` (no está en la fuente institucional), `no_identificada` (está, pero nada confirma la identidad), `fuente_no_disponible` (la fuente no respondió) y `tipo_inferido` (el tipo de documento no está escrito) | Las cuatro |
| `RAD_VERIFICACION_FUENTES_PERSONAS` | Registros de personas en orden de consulta: si uno no responde, se pasa al siguiente. `adres` (tipo de documento, nombres y apellidos) y `registraduria` (solo existencia y vigencia de la cédula), por ejemplo `["adres","registraduria"]`. Obligatoria fuera de local con la verificación activa; `simulado` (datos sintéticos) solo se permite en local, y es el valor en local si se deja vacía | — |
| `RAD_VERIFICACION_FUENTES_EMPRESAS` | Registros de empresas, con las mismas reglas: `datos_abiertos` | — |
| `RAD_VERIFICACION_TIPOS_ALTERNATIVOS` | Tipos de documento que se prueban, en este orden, si el número no está registrado con el tipo pedido; solo los que admite la forma del número | `["CC","TI","CE","PT","PE","PA"]` |
| `RAD_VERIFICACION_CONCURRENCIA` | Consultas simultáneas del proceso, mínimo 1. Es el ritmo, no un tope: todos los documentos que lo necesitan se consultan, sin límite de consultas por caso ni por corrida. Cada registro tiene además su propio límite de consultas a la vez (ADRES: 2) | `4` |
| `RAD_VERIFICACION_TIMEOUT_S` | Tiempo máximo por solicitud HTTP a un registro, y por solicitud al servicio de captcha | `15` |
| `RAD_VERIFICACION_VIGENCIA_DIAS` | Vigencia de una respuesta en caché, mínimo 1 | `30` |
| `RAD_CAPTCHA_VARIABLE_CLAVE` | Nombre de la variable de entorno que trae la clave del servicio de captcha (nunca el valor) | `TWOCAPTCHA_API_KEY` |
| `TWOCAPTCHA_API_KEY` | **Secreto.** Clave del servicio de captcha. Obligatoria fuera de local solo si un registro configurado exige captcha; ninguno de los disponibles lo exige | — |
| `RAD_CAPTCHA_ESPERA_MAXIMA_S` | Tiempo máximo para resolver un reto | `50` |
| `RAD_VERIFICACION_IP_SALIDA` | IP pública fija de salida del job (por ejemplo, la de Cloud NAT), que pide el registro `registraduria`. Vacía: se obtiene de `api.ipify.org` una vez por proceso, como lo hace la consulta oficial | — |
| `RAD_DATOS_ABIERTOS_VARIABLE_TOKEN` | Nombre de la variable de entorno con el token de aplicación de datos.gov.co (nunca el valor) | `DATOS_GOV_CO_APP_TOKEN` |
| `DATOS_GOV_CO_APP_TOKEN` | Token de aplicación de datos.gov.co, opcional: sin él, el servicio limita las consultas por IP. Se entrega como secreto | — |

### P2 · Formulario de validación

| Variable | Descripción | Por defecto |
|---|---|---|
| `RAD_FORMULARIO_MAX_INTENTOS` | Envíos fallidos antes de dejar de reintentar (hasta que llegue lectura nueva) | `10` |
| `RAD_FORMULARIO_ESPERA_INICIAL_S` | Espera tras el primer envío fallido; se duplica con cada intento | `120` |
| `RAD_FORMULARIO_ESPERA_MAXIMA_S` | Espera máxima entre envíos | `21600` |

### P2 · Conciliación

| Variable | Descripción | Por defecto |
|---|---|---|
| `RAD_FORMATO_REFERENCIA` | Marca de la solicitud en los textos del radicado; debe contener `{solicitud_id}` y un texto fijo de al menos 3 caracteres | `[RAD-IA:{solicitud_id}]` |
| `RAD_CONCILIAR_AUTOMATICAS` | Leer también el radicado final de las radicaciones por API | `false` |
| `RAD_CONCILIACION_ESPERA_INICIAL_S` | Espera antes de la primera consulta; se duplica con cada intento | `3600` |
| `RAD_CONCILIACION_ESPERA_MAXIMA_S` | Espera máxima entre consultas | `86400` |
| `RAD_CONCILIACION_VENTANA_DIAS` | Días entre la fecha de recepción y la del radicado para la correlación por claves naturales | `3` |

## Parámetros de negocio

Fuente: `radicacion/parametros.py`. Se ajustan sin desplegar: P2 los relee cada 5 minutos (cada 5 segundos en local) y descarta los valores de tipo inválido o fuera de rango, conservando el último válido.

| Parámetro | Tipo y rango | Descripción | Por defecto |
|---|---|---|---|
| `umbral_confianza` | Número de 0,5 a 1,0 | Confianza ajustada mínima para la radicación automática | `0.90` |
| `asignacion_automatica_activa` | `true` o `false` | `false` envía todas las solicitudes al formulario de validación | `true` |
| `dias_maximos_conciliacion` | Número de 1 a 180 | Días para encontrar el radicado final; vencido el plazo, el caso queda `sin_conciliar` con alerta `RAD-SIN-CONCILIAR` | `15` |

| Ambiente | Fuente |
|---|---|
| Google Cloud | Tabla `parametros_negocio`: cada cambio es una fila nueva con usuario y motivo; rige la fila más reciente con `vigente_desde` menor o igual al momento actual. Procedimiento en [`operacion.md`](operacion.md#parámetros-de-negocio) |
| Local | `parametros.json` en `RAD_DIR_DATOS`, por ejemplo `{"umbral_confianza": 0.85}` |

## Catálogos

Van dentro de la imagen: un cambio requiere una versión nueva y su despliegue.

| Archivo | Contenido |
|---|---|
| `radicacion/reglas/catalogos/tipos_gestion.yaml` | Tipos de gestión y subtipos, con descripción, palabras guía y código de SGDEA del subtipo |
| `radicacion/reglas/catalogos/areas.yaml` | Área responsable por tipo de gestión |
| `radicacion/reglas/catalogos/reglas_medicina_laboral.yaml` | Oficinas y reglas de asignación de Medicina Laboral, evaluadas en orden (la primera que aplica decide) |
| `radicacion/reglas/catalogos/empresas_proveedores.csv` | NIT de empresas proveedoras usados por las reglas de asignación |
| `radicacion/campos/esquemas/campos.yaml` | Campos de cada tipo de gestión: fuentes en orden de prioridad, obligatoriedad, validador y nombre en el DTO de SGDEA |
| `radicacion/campos/catalogos/sgdea.yaml` | Rutas de los servicios de SGDEA, código del canal "Mail - AI" por trámite (`canal_radicacion`), valores fijos de la radicación, campos que se omiten sin dato, carga previa de soportes (`almacenamiento`: módulo, límites y extensiones), regla de constancia y oficina automática, códigos que no se radican por API, clasificación de errores, textos de la trazabilidad, claves de respuesta, paginación y llave de idempotencia ([`integracion_sgdea.md`](integracion_sgdea.md#convenciones-comunes)) |
| `radicacion/campos/catalogos/valores.yaml` | Valores internos de los campos con catálogo cerrado (género, tipo de remitente, tipo de evento), sus formas de escritura y su código de SGDEA: común (`codigo_sgdea`) o propio de cada trámite (`codigo_sgdea_por_tramite`, p. ej. el tipo de remitente) |
| `radicacion/campos/catalogos/tipos_documento.yaml` | Tipos de documento, formato (longitud válida y de revisión), sigla de la consulta de personas, código de SGDEA común y por trámite, y longitud máxima del número en SGDEA (`longitud_maxima_sgdea`) |
| `radicacion/campos/catalogos/divipola.csv` · `divipola_centros_poblados.csv` · `divipola_alias.yaml` | Departamentos y municipios (DIVIPOLA), sus centros poblados (corregimientos, inspecciones, caseríos), las localidades de Bogotá y sus formas de escritura. Un corregimiento o una localidad resuelve al municipio; un nombre que comparten varios lugares exige el departamento y un nombre oficial de municipio prevalece sobre cualquier otro lugar |
| `radicacion/campos/catalogos/sgdea_ubicacion.csv` | Equivalencia de códigos DIVIPOLA con los ids internos de SGDEA |
| `radicacion/campos/catalogos/palabras.yaml` | Palabras que distinguen empresas, rótulos de formulario y otros textos que no son nombres de personas; partes de correo de relleno (`correo_relleno_local`, `correo_relleno_dominio`); formas societarias que no distinguen una empresa de otra al contrastar la razón social con la fuente (`formas_societarias`); proveedores de correo de uso público, incluidos los colombianos, cuyo dominio no identifica a una empresa (`correo_dominios_publicos`) |
| `radicacion/campos/catalogos/propios.yaml` | NIT, teléfonos y dominios de correo (`dominios_correo`, con sus subdominios) de la propia entidad. El NIT y el teléfono nunca se toman como datos de un remitente; un correo de esos dominios no vale como correo del afectado |
| `radicacion/p1_recepcion/juntas_regionales.yaml` | Juntas Regionales de Calificación de Invalidez con su NIT y alias. Lo usan las reglas de P1 (NIT de la junta mencionada) y P2, que lo lee para contrastar el NIT de quien envía con la junta que remite |

En `radicacion/campos/catalogos/sgdea.yaml`, una ruta en `null` deshabilita el servicio correspondiente sin cambiar el código:

| Clave | En `null` |
|---|---|
| `rutas.presign` | Los soportes viajan como archivos dentro de la radicación (`files`) y se verifican después por las rutas de documentos y adjuntos |
| `rutas.formulario_validacion` | Los casos para el formulario quedan con el envío pendiente (alerta `RAD-FORMULARIO-NO-CONFIGURADO`) y se envían al configurarla |
| `rutas.consultar_radicado` y `rutas.buscar_radicados` | Conciliación deshabilitada (alerta `RAD-CONCILIACION-DESHABILITADA`) |
| `rutas.trazabilidad_radicado` | La referencia de la solicitud se busca solo en los textos del radicado |
| `rutas.consultar_por_referencia` | Una radicación con respuesta incierta va al formulario con advertencia de posible duplicado en la primera verificación |
| `sistema.cabecera_idempotencia` | La radicación no lleva llave de idempotencia |
