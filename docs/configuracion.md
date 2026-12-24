# Configuración

El sistema se configura en tres niveles:

| Nivel | Dónde | Cambia con |
|---|---|---|
| [Variables de entorno](#variables-de-entorno) | Entorno del proceso: Cloud Run Service o máquina (o archivo `.env`) | Una revisión nueva del servicio |
| [Parámetros de negocio](#parámetros-de-negocio) | Tabla `parametros_negocio` (o `.datos/parametros.json` en local) | Una fila nueva, sin despliegue |
| [Catálogos](#catálogos) | Archivos YAML y CSV dentro del paquete `radicacion/` | Una versión nueva de la imagen |

## Variables de entorno

Fuente: `radicacion/config.py` (clase `Config`), `radicacion/app/ejecutar.py` (`RAD_JOB` y `RAD_AMBIENTE` en la imagen) y `radicacion/servicio/__main__.py` (`PORT`). Ejemplo para una máquina: [`.env.ejemplo`](../.env.ejemplo).

- Todo lo propio del sistema lleva el prefijo `RAD_`. El token de datos.gov.co usa el nombre estándar del proveedor (`DATOS_GOV_CO_APP_TOKEN`) y `PORT` es la de Cloud Run. La IA no usa claves de API: entra a Vertex AI con la identidad de la máquina ([IA](#ia-en-vertex-ai)).
- Se leen del entorno y, si existe, de un archivo `.env` en el directorio de trabajo. `.env` no se versiona ni entra en la imagen.
- Booleanos: `true` o `false`. Listas y diccionarios: JSON, por ejemplo `RAD_VERIFICACION_FUENTES_PERSONAS=["adres","registraduria"]`.
- **Secreto**: llega desde Secret Manager como variable de entorno; nunca va en el repositorio, en la imagen ni en `variables_servicio` de Terraform.
- Columna **Obligatoria**: proceso que no arranca sin ella fuera de `local`, la condición que la exige o `No`. `Servicio` es el servicio con o sin flujo; `P1` y `P2` son la recepción y el análisis: las exige el servicio con `RAD_FLUJO=true` (que hace las dos) y cada etapa ejecutada por separado (`RAD_JOB=p1` o `p2`).

Validación al arrancar, fuera de `local`:

- Si falta una obligatoria, el proceso termina con `ConfiguracionIncompleta` y el mensaje nombra la variable. El servicio registra `el servicio no arranca` y sale con código 1; una etapa ejecutada por separado deja la alerta `RAD-P1-CORRIDA-FALLIDA` o `RAD-P2-CORRIDA-FALLIDA`. El servicio comprueba al arrancar todo lo que usa al atender (buzón, base de conocimiento, OCR, IA y SGDEA).
- Un valor inválido (tipo, rango, URL de SGDEA sin `https`, `RAD_AMBIENTE` distinto de `local`, `dev`, `uat` y `prd`) también lo detiene.
- Una variable `RAD_*` que el sistema no reconoce (mal escrita o retirada) también lo detiene, con su nombre en el mensaje.
- La imagen trae `RAD_JOB=servicio` y `RAD_FLUJO=true`; no arranca sin `RAD_AMBIENTE` (código 2).

| Variable | Obligatoria | Por defecto | Para qué | Ejemplo |
|---|---|---|---|---|
| `RAD_JOB` | Todos, en la imagen | `servicio` en la imagen | Proceso que corre la imagen: `servicio`, o una sola etapa que termina (`p1` o `p2`) para operación manual | `servicio` |
| `RAD_FLUJO` | No | `false`; `true` en la imagen | El servicio lee el buzón, analiza, radica y atiende los pendientes ([flujo](servicio.md#flujo-del-buzón)). Con `false` solo atiende la API y la pantalla | `true` |
| `RAD_RECEPCION_INTERVALO_S` | No | `15` | Segundos entre vueltas de la recepción y del análisis cuando no hay más trabajo; de 1 a 3.600 | `15` |
| `RAD_PENDIENTES_INTERVALO_S` | No | `300` | Segundos entre vueltas de pendientes, conciliación y consultas a la réplica; de 10 a 86.400 | `300` |
| `RAD_AMBIENTE` | Todos, en la imagen | `local` | `local` (SQLite, disco y servicios simulados) o `dev`, `uat`, `prd` (Google Cloud) | `prd` |
| `RAD_FLUJOS_ACTIVOS` | No | `medicina_laboral` | Tipos de gestión que el sistema atiende, separados por coma; cada uno debe estar en `tipos` de `tipos_gestion.yaml` (si no, no arranca). Un caso de un tipo que no está en la lista se lee y analiza completo, con sus datos, porcentajes y evidencias, pero lo automático nunca lo radica, ni en un reintento: va a una persona con el motivo `no_corresponde_al_area` primero, y el formulario solo ofrece los tipos de la lista y «no corresponde». La persona decide: lo cierra sin radicar o, con `casos.radicar`, lo radica desde `POST /v1/casos/{id}/radicar` o desde la pantalla, eligiendo el tipo de solicitud. También decide los canales: el correo del buzón entra siempre; la revisión del formulario web (pestaña «Formulario web» y `/v1/replica/formulario_web`), con `medicina_laboral`; las reclasificaciones de PQRD, solo con `pqrd`; los datos sin correo de otros sistemas (canal `formulario_web`, `ventanilla` u `otro`), solo con todos los tipos del catálogo. Un canal apagado no aparece en las pantallas: el servicio responde `403` «flujo no activo» a esos datos y `404` «flujo no activo» en `/v1/replica/{consulta}`. El cruce de P2 con los radicados del formulario web y el enlace con reclasificaciones ya recibidas siguen, porque solo leen | `medicina_laboral,pqrd` |
| `RAD_DIR_DATOS` | No | `/tmp/datos` en la imagen | Directorio de trabajo; con `RAD_SERVICIO_REGISTRO=sqlite`, también el registro del servicio | `/tmp/datos` |
| `PORT` | No | `8080` | Puerto del servicio (Cloud Run lo fija) | `8080` |
| `RAD_PROYECTO_GCP` | P1, P2; servicio con `firestore`, con `documentai` o con la IA real | — | Proyecto de Google Cloud | `proyecto-prd` |
| `RAD_REGION_GCP` | No | `us-east1` | Región de Vertex AI: vectores; también IA y visión si no se fija `RAD_UBICACION_IA` | `us-east1` |
| `RAD_UBICACION_IA` | No | La de `RAD_REGION_GCP` | Ubicación de Vertex AI para la IA y la visión (`RAD_MODELO_IA`), aparte de los vectores. Los modelos Gemini 3 en adelante solo responden en `global`: elegirla define dónde se procesa el contenido de las solicitudes | `us-east1` |
| `RAD_DATASET_BIGQUERY` | P1, P2 | — | Dataset de la base de conocimiento | `radicacion_prd` |
| `RAD_REPLICA_SGDEA_PROYECTO` | No | — | Proyecto de la réplica de SGDEA en BigQuery, en solo lectura. Con él, P2 y el servicio saben con qué correos y con qué ubicación, dirección y teléfono se ha radicado a cada entidad ([`arquitectura.md`](arquitectura.md#resolución-de-campos)), P2 cruza cada correo con los radicados del formulario web y el servicio revisa los radicados web recientes ([`arquitectura.md`](arquitectura.md#formulario-web)) y, con `pqrd` en `RAD_FLUJOS_ACTIVOS`, recibe las reclasificaciones de PQRD pendientes ([`arquitectura.md`](arquitectura.md#reclasificaciones-de-pqrd)). Sin él, no se usa esa historia, no se reciben reclasificaciones y el cruce no se hace (queda auditado). También lo usan `cli cargar-ejemplos` y `cli cargar-reclasificaciones`. Permiso: [`despliegue.md`](despliegue.md#cuenta-de-servicio-permisos-mínimos) | `proyecto-replica` |
| `RAD_REPLICA_SGDEA_DATASET` | No | El de `config.py` | Dataset de la réplica; se fija explícito en cada ambiente | `replica_sgdea` |
| `RAD_FORMULARIO_WEB_DIAS` | No | `3` | Días hacia atrás de los radicados del formulario web que muestra la pestaña «Formulario web» ([`arquitectura.md`](arquitectura.md#formulario-web)) | `3` |
| `RAD_FORMULARIO_WEB_USUARIO` | No | — | Código del usuario de sistema con que el formulario web crea los radicados en SGDEA. Con él, el cruce de P2 con el correo solo cuenta los radicados del formulario y la pestaña «Formulario web» distingue lo que cargó una persona en el canal web | `1234` |
| `RAD_BIGQUERY_MAX_BYTES` | No | `1073741824` (1 GiB) | Tope de bytes facturables por consulta; la que lo supera falla en lugar de cobrarse | `1073741824` |
| `RAD_LLAVE_AUDITORIA` | P1, P2 | — | **Secreto.** Llave aleatoria de 32 bytes o más del sello HMAC-SHA256 de cada evento de auditoría | Secret Manager |
| `RAD_LLAVES_AUDITORIA_ANTERIORES` | P2 | `[]` | **Secreto.** Lista JSON con las llaves de auditoría retiradas (32 bytes o más cada una): lo sellado con ellas se sigue verificando | Secret Manager |
| `RAD_LLAVE_SEUDONIMO` | P2 | — | **Secreto.** Llave aleatoria de 32 bytes o más de la huella del documento del afectado y de la caché de la verificación externa. Si cambia, se ejecuta `recalcular-huellas` ([`modelo_datos.md`](modelo_datos.md#casos)) | Secret Manager |
| `RAD_TIMEOUT_CORRIDA_S` | No | `3600` | Solo en una etapa ejecutada por separado: su tiempo máximo | `3600` |
| `RAD_MARGEN_CORRIDA_S` | No | `180` | Solo en una etapa ejecutada por separado: antes del tiempo máximo deja de reclamar mensajes y casos | `180` |
| `RAD_CANDADO_CORRIDA_S` | No | `1200` | Vigencia del candado de cada etapa. El servicio lo renueva cada tercio; si una instancia cae sin soltarlo, otra toma el turno cuando vence | `600` |
| `RAD_FALLAS_PARA_ABRIR_CIRCUITO` | No | `5` | Fallas seguidas que detienen la recepción y el análisis y abren el corte de circuito de la IA, SGDEA y los registros | `5` |
| `RAD_SEGUNDOS_REAPERTURA_CIRCUITO` | No | `60` | Tiempo con el circuito abierto antes de volver a intentar | `60` |
| `RAD_GRAPH_TENANT_ID` | P1, P2 | — | Inquilino de Microsoft 365 | `00000000-0000-0000-0000-000000000000` |
| `RAD_GRAPH_CLIENT_ID` | P1, P2 | — | Aplicación registrada con `Mail.ReadWrite` de aplicación | `00000000-0000-0000-0000-000000000000` |
| `RAD_GRAPH_CLIENT_SECRET` | P1, P2 | — | **Secreto.** Secreto de esa aplicación | Secret Manager |
| `RAD_BUZON` | P1, P2 | — | Buzón del proceso. Los originales de los anexos se vuelven a pedir allí, en solo lectura, por el id inmutable del mensaje | `radicacion@example.com` |
| `RAD_CARPETA_ENTRADA` | No | `inbox` | Carpeta que se lee | `inbox` |
| `RAD_CARPETA_PROCESADAS` | No | Sin valor: no se mueven | Carpeta a la que van los mensajes con desenlace (no los de revisión) | `procesadas` |
| `RAD_CORREO_PREFIJO_CATEGORIAS` | No | `RAD` | Prefijo de las categorías de estado del mensaje ([`arquitectura.md`](arquitectura.md#recepción-por-correo)) | `RAD` |
| `RAD_CORREO_MAX_REINTENTOS` | No | `12` | Aplazamientos por fallas transitorias antes de pasar a revisión | `12` |
| `RAD_CORREO_VENTANA_DIAS` | No | `0` (todos) | Solo mensajes recibidos en los últimos N días | `0` |
| `RAD_LOTE_RECEPCION` | No | `20` | Mensajes como máximo por vuelta | `20` |
| `RAD_LOTE_RELECTURA` | No | `20` | Solicitudes con partes sin leer por tiempo que se releen por vuelta; `0` no relee | `20` |
| `RAD_CASOS_A_LA_VEZ` | No | `5` | Máximo de casos a la vez en todo el servicio: correos que se leen, casos que se analizan y lo que piden las personas. De 1 a 32. Antes de tomar otro se revisa la memoria libre y la fila de páginas por leer: con pocos recursos toma los que caben ([`servicio.md`](servicio.md#casos-a-la-vez)) | `5` |
| `RAD_PRESUPUESTO_SOLICITUD_S` | No | `600` | Tiempo esperado por mensaje; uno que lo supera deja la alerta `RAD-P1-PRESUPUESTO-EXCEDIDO` | `600` |
| `RAD_TAMANO_MAXIMO_ANEXO_MB` | No | `200` | Tamaño máximo por anexo | `200` |
| `RAD_TAMANO_MAXIMO_TOTAL_MB` | No | `1024` | Tamaño máximo por solicitud y de cada petición al servicio | `1024` |
| `RAD_MAX_ANEXOS` | No | `200` | Anexos por solicitud | `200` |
| `RAD_MAX_PROFUNDIDAD_ZIP` | No | `5` | Niveles de comprimido; `1` no admite un comprimido dentro de otro | `5` |
| `RAD_MAX_PAGINAS_PDF` | No | `3000` | Páginas por PDF, imagen o presentación que se leen; por encima, lectura incompleta | `3000` |
| `RAD_MAX_INSPECCIONES_ANEXO` | No | `100` | Inspecciones aisladas por anexo raíz ([`seguridad.md`](seguridad.md#6-aislamiento-y-límites)) | `100` |
| `RAD_PAGINAS_PRIORITARIAS` | No | `2` | Páginas u hojas de cada anexo de la fase prioritaria | `2` |
| `RAD_MAX_CARACTERES_FRAGMENTO` | No | `1200` | Caracteres máximos por fragmento | `1200` |
| `RAD_MAX_PROFUNDIDAD_CONTENEDORES` | No | `5` | Niveles de EML, MSG, ZIP y PDF con embebidos | `5` |
| `RAD_TRASLADO_VENTANA_HORAS` | No | `168` | Ventana para asociar un correo con su reenvío desde otro buzón propio | `168` |
| `RAD_TRASLADO_TOLERANCIA_MIN` | No | `10` | Diferencia máxima entre la hora citada en el reenvío y la del original | `10` |
| `RAD_PAGINAS_POR_BLOQUE` | No | `15` | Páginas extraídas por tarea aislada | `15` |
| `RAD_PROCESOS_LECTURA` | No | `3` | Procesos de lectura aislada, compartidos por todo el servicio: uno por hilo de OCR más uno | `5` |
| `RAD_HILOS_OCR` | No | `2` | Páginas leídas a la vez en todo el equipo; igual a los vCPU | `4` |
| `RAD_MEMORIA_MAXIMA_LECTURA_MB` | No | `1536` | Memoria por proceso de lectura (Linux) | `1536` |
| `RAD_TIEMPO_MAXIMO_DOCUMENTO_S` | No | `240` | Tiempo máximo de análisis por documento | `240` |
| `RAD_TIEMPO_MAXIMO_SOLICITUD_S` | No | `420` | Tiempo máximo de lectura por solicitud, OCR incluido (las firmas tienen el suyo) | `420` |
| `RAD_MAX_PAGINAS_OCR_ANEXO` | No | `3000` | Páginas o regiones a OCR por anexo; pasado el tope, solo texto nativo y anexo incompleto | `3000` |
| `RAD_MAX_INTENTOS_LECTURA` | No | `3` | Lecturas en total, con la primera, de una página o tramo que no se leyó por tiempo; mínimo 1 | `3` |
| `RAD_FIRMA_RAICES` | No | `[]` | Rutas de certificados raíz de confianza (PEM o DER). Vacía: la confianza no se evalúa | `["/certs/raiz.pem"]` |
| `RAD_FIRMA_REVOCACION` | No | `desactivada` | `desactivada`, `local` (listas de `RAD_FIRMA_CRLS`) o `en_linea` (OCSP y CRL publicadas; requiere salida a internet) | `local` |
| `RAD_FIRMA_CRLS` | No | `[]` | Rutas de listas de revocación (PEM o DER) | `["/certs/lista.crl"]` |
| `RAD_FIRMA_TIEMPO_MAXIMO_S` | No | `60` | Tiempo para verificar las firmas de los anexos de una solicitud | `60` |
| `RAD_PROVEEDOR_OCR` | No | `tesseract` | `tesseract` (sin costo), `documentai` (costo por página) o `simulado` (solo local) | `tesseract` |
| `RAD_TIMEOUT_OCR_S` | No | `40` | Tiempo máximo de cada llamada al OCR o tarea de imagen | `40` |
| `RAD_PRESUPUESTO_OCR_PAGINA_S` | No | `90` | Plazo de lectura de una página; mínimo 10 | `90` |
| `RAD_DOCUMENTAI_PROCESADOR` | Con `documentai` | — | Id del procesador Enterprise Document OCR | `0123456789abcdef` |
| `RAD_DOCUMENTAI_REGION` | No | `us` | `us` o `eu` | `us` |
| `RAD_VISION_REGIONES` | No | `false` | Visión de la IA sobre recortes de baja confianza, siempre para revisión humana | `false` |
| `RAD_PROVEEDOR_IA` | P2, Servicio | `simulado` (solo local) | `gemini`: la IA en Vertex AI con la identidad de la máquina ([IA](#ia-en-vertex-ai)); `vertex` es el mismo proveedor | `gemini` |
| `RAD_MODELO_IA` | No | `gemini-2.5-flash` | Modelo de la IA en Vertex AI; también el de la visión. Hasta Gemini 2.5 el razonamiento de cada ronda va como presupuesto en tokens; desde Gemini 3, como nivel (`LOW` hasta 256 tokens, `MEDIUM` hasta 4.096, `HIGH` por encima) | `gemini-2.5-flash` |
| `RAD_TIMEOUT_IA_S` | No | `30` | Tiempo máximo por llamada a la IA y a los vectores de Vertex AI | `30` |
| `RAD_EJEMPLOS_CLASIFICACION` | No | `false` | Agrega a la clasificación los radicados históricos parecidos ([`arquitectura.md`](arquitectura.md#resolución-de-campos), «Casos históricos parecidos») | `false` |
| `RAD_EJEMPLOS_CLASIFICACION_K` | No | `5` | Casos históricos que lee la IA por solicitud. El contraste del tipo de solicitud usa siempre los 15 más parecidos | `5` |
| `RAD_LOTE_ANALISIS` | No | `50` | Solicitudes como máximo por vuelta del análisis | `50` |
| `RAD_LOTE_PENDIENTES` | No | `100` | Casos como máximo por grupo de pendientes | `100` |
| `RAD_LOTE_CONCILIACION` | No | `100` | Casos como máximo en la conciliación | `100` |
| `RAD_PRESUPUESTO_CASO_S` | No | `180` | Tiempo reservado por caso | `180` |
| `RAD_SGDEA_URL` | P2, Servicio | — | URL `https` de la API de SGDEA ([`integracion_sgdea.md`](integracion_sgdea.md)) | `https://sgdea.example.com/api` |
| `RAD_SGDEA_URL_PERSONAS` | No | `RAD_SGDEA_URL` | URL `https` del servicio de personas, si es otro | `https://personas.example.com` |
| `RAD_SGDEA_URL_EMPRESAS` | No | `RAD_SGDEA_URL` | URL `https` del servicio de empresas, si es otro | `https://empresas.example.com` |
| `RAD_SGDEA_TOKEN_URL` | P2, Servicio | — | Endpoint de token del realm de Keycloak | `https://sso.example.com/realms/ejemplo/protocol/openid-connect/token` |
| `RAD_SGDEA_CLIENT_ID` | P2, Servicio | — | Cliente de Keycloak | `radicacion` |
| `RAD_SGDEA_GRANT` | No | `client_credentials` | `client_credentials` o `password` | `client_credentials` |
| `RAD_SGDEA_CLIENT_SECRET` | P2, Servicio, con `client_credentials` | — | **Secreto.** Secreto del cliente | Secret Manager |
| `RAD_SGDEA_USUARIO` | P2, Servicio, con `password` | — | Usuario de integración | `integracion-radicacion` |
| `RAD_SGDEA_CONTRASENA` | P2, Servicio, con `password` | — | **Secreto.** Contraseña de ese usuario | Secret Manager |
| `RAD_SGDEA_SCOPE` | No | — | Alcance del token, si el realm lo exige | `openid` |
| `RAD_SGDEA_USUARIO_CREADOR` | P2, Servicio | — | Código (entero) del usuario creador dedicado a la integración | `0` |
| `RAD_SGDEA_TIMEOUT_S` | No | `15` | Tiempo máximo por consulta | `15` |
| `RAD_SGDEA_TIMEOUT_RADICACION_S` | No | `60` | Tiempo máximo de la radicación, los adjuntos y el envío al formulario | `60` |
| `RAD_SGDEA_MAX_VERIFICACIONES` | No | `3` | Vueltas de pendientes que verifican una radicación sin respuesta clara antes del formulario | `3` |
| `RAD_SGDEA_MAX_INTENTOS_ADJUNTOS` | No | `3` | Vueltas de pendientes que reintentan los adjuntos no confirmados | `3` |
| `RAD_FORMULARIO_MAX_INTENTOS` | No | `10` | Envíos fallidos al formulario antes de dejar de reintentar | `10` |
| `RAD_FORMULARIO_ESPERA_INICIAL_S` | No | `120` | Espera tras el primer envío fallido; se duplica | `120` |
| `RAD_FORMULARIO_ESPERA_MAXIMA_S` | No | `21600` | Espera máxima entre envíos | `21600` |
| `RAD_CONCILIAR_AUTOMATICAS` | No | `false` | Leer también el radicado final de las radicaciones por API | `false` |
| `RAD_CONCILIACION_ESPERA_INICIAL_S` | No | `3600` | Espera antes de la primera consulta; se duplica | `3600` |
| `RAD_CONCILIACION_ESPERA_MAXIMA_S` | No | `86400` | Espera máxima entre consultas | `86400` |
| `RAD_CONCILIACION_VENTANA_DIAS` | No | `3` | Días entre la recepción y el radicado en la correlación por claves naturales | `3` |
| `RAD_VERIFICACION_EXTERNA` | No | `false` | Contraste de la identidad con registros públicos ([`arquitectura.md`](arquitectura.md#resolución-de-campos)) | `true` |
| `RAD_VERIFICACION_CUANDO` | No | Las cuatro | Cuándo se consulta: `no_encontrada`, `no_identificada`, `fuente_no_disponible`, `tipo_inferido` | `["no_encontrada","tipo_inferido"]` |
| `RAD_VERIFICACION_FUENTES_PERSONAS` | Con la verificación activa | — (`simulado` en local) | Registros de personas, en orden: `adres`, `registraduria` | `["adres","registraduria"]` |
| `RAD_VERIFICACION_FUENTES_EMPRESAS` | Con la verificación activa | — (`simulado` en local) | Registros de empresas: `datos_abiertos` | `["datos_abiertos"]` |
| `RAD_VERIFICACION_CONCURRENCIA` | No | `4` | Consultas simultáneas a los registros; mínimo 1 | `4` |
| `RAD_VERIFICACION_TIMEOUT_S` | No | `15` | Tiempo máximo por solicitud HTTP a un registro | `15` |
| `RAD_VERIFICACION_VIGENCIA_DIAS` | No | `30` | Vigencia de una respuesta en caché; mínimo 1 | `30` |
| `RAD_VERIFICACION_IP_SALIDA` | No | Se obtiene de `api.ipify.org` | IP pública fija de salida, que pide `registraduria` | `203.0.113.10` |
| `DATOS_GOV_CO_APP_TOKEN` | No | — | **Secreto.** Token de aplicación de datos.gov.co; sin él, el servicio limita por IP | Secret Manager |
| `RAD_MS_AUTH_URL` | Fuera de local, esta o `RAD_SERVICIO_CLAVES` | — | Dirección de ms-auth, `http(s)://host[:puerto]` sin ruta ni barra final. Con ella, la API acepta el token de sesión del SGDEA ([sesión](servicio.md#sesión-del-sgdea)) | `http://ms-auth-sgdea-svc.sgda.svc.cluster.local:8080` |
| `RAD_SERVICIO_CLAVES` | Fuera de local, esta o `RAD_MS_AUTH_URL` | `{}` | JSON: sistema que llama → sha256 de su clave (64 hexadecimales en minúscula) | `{"gestor":"<sha256>"}` |
| `RAD_SERVICIO_PERMISOS` | No | `{}`: cada sistema solo `solicitudes` | JSON: sistema de `RAD_SERVICIO_CLAVES` → lista de permisos: `solicitudes`, `casos.leer`, `casos.procesar`, `casos.cerrar`, `casos.radicar`, `interruptores` ([permisos](servicio.md#claves-y-permisos)). Un sistema o permiso desconocido impide arrancar | `{"bandeja":["casos.leer","casos.procesar"]}` |
| `RAD_SERVICIO_PERSONAS` | No | `{}`: cada sistema declara la persona | JSON: sistema de `RAD_SERVICIO_CLAVES` → personas que pueden usar esa clave en `X-Persona` (sin distinguir mayúsculas). Con otra persona la operación responde `403`. Una clave por persona la hace personal. Un sistema desconocido o una lista vacía impide arrancar | `{"bandeja":["ana.perez","luis.gomez"]}` |
| `RAD_SERVICIO_SALTOS_PROXY` | No | `1` | Proxies de confianza delante del servicio: el origen de una petición es la dirección que agregó el último de ellos a `X-Forwarded-For`. `1` en Cloud Run; `2` con un balanceador delante; `0` sin proxy. De 0 a 5 | `1` |
| `RAD_SERVICIO_ATASCO_S` | No | `1800` | Segundos sin avance de una tarea con el turno tras los que `/salud` responde `503`. De 60 a 86.400 | `1800` |
| `RAD_SERVICIO_APERTURAS_POR_MINUTO` | No | `120` | Mensajes por minuto que cada sistema puede pedir al buzón al abrir documentos desde la API o la pantalla (vista de un caso, imagen de una página, descarga de un original). Lo que ya está en memoria no cuenta. Al superarlo, `429`. La recepción no usa este cupo. De 1 a 600 | `60` |
| `RAD_SERVICIO_APERTURAS_EN_TOTAL` | No | `300` | Lo mismo, sumando todos los sistemas; además, como máximo dos aperturas van al buzón a la vez. De 1 a 600 | `300` |
| `RAD_ORIGINALES_MEMORIA_MB` | No | `512` | Tope de la memoria del proceso para los originales recuperados del buzón y las páginas ya dibujadas. No va a disco ni a ningún bucket y se pierde al apagar. De 16 a 4.096 | `256` |
| `RAD_ORIGINALES_MEMORIA_S` | No | `300` | Segundos que se conserva en esa memoria cada mensaje o página, desde que se guarda. De 10 a 3.600 | `300` |
| `RAD_SERVICIO_DESTINOS` | No | `{}` | JSON: destino → URL `https` sin credenciales que recibe los resultados | `{"gestor":"https://gestor.example.com/resultados"}` |
| `RAD_SERVICIO_LLAVE_FIRMA` | Con destinos | — | **Secreto.** Llave de 32 bytes o más con que se firman los envíos | Secret Manager |
| `RAD_SERVICIO_REGISTRO` | No | `sqlite` | Registro de trabajos de la API: `sqlite` (una instancia, disco local; si se reinicia, los trabajos se pierden y se vuelven a pedir) o, opcional para varias instancias, `firestore` | `sqlite` |
| `RAD_SERVICIO_BASE_FIRESTORE` | No | `(default)` | Solo con `firestore`: base de Firestore en modo nativo | `(default)` |
| `RAD_SERVICIO_BUCKET` | Con `firestore` | — | Solo con `firestore`: bucket compartido por las instancias para el contenido y los resultados de los trabajos de la API, que se borran a los `RAD_SERVICIO_RETENCION_DIAS` | `proyecto-prd-radicacion-servicio` |
| `RAD_SERVICIO_RETENCION_DIAS` | No | `7` | Días que se conservan la solicitud, su avance y su resultado; mínimo 1 | `1` |

### IA en Vertex AI

La IA corre en Vertex AI (`RAD_PROVEEDOR_IA=gemini`, modelo `RAD_MODELO_IA`). Entra con la identidad de la máquina: la cuenta de servicio del servicio en Google Cloud y, en una estación, las credenciales por defecto de la aplicación. No hay claves de API. Usa el proyecto `RAD_PROYECTO_GCP` y la región `RAD_REGION_GCP`; la visión y los vectores van por la misma vía. `python -m radicacion.app.cli probar-ia` le hace una consulta ficticia y muestra si funciona o la causa de la falla.

### Solo desarrollo, evaluación y pruebas

No se configuran en Google Cloud. Las de la demostración están en [`demo/README.md`](../demo/README.md).

| Variable | Uso | Por defecto |
|---|---|---|
| `RAD_DIR_ENTRADA` | Carpeta de solicitudes que hace de buzón con `RAD_AMBIENTE=local` | `muestras/`; en la imagen, `/entrada` |
| `RAD_DIR_CATALOGOS` | Directorio de los catálogos de reglas; fuera de las pruebas, el del paquete | `radicacion/reglas/catalogos` |
| `RAD_RUTA_TESSERACT` | Ejecutable de Tesseract fuera del PATH (estaciones Windows) | — |
| `RAD_IDIOMA_TESSERACT` | Modelo de idioma de Tesseract; la imagen solo trae `spa` | `spa` |
| `RAD_AISLAR_LECTURA` | `false` lee en el mismo proceso, solo para pruebas rápidas | `true` |
| `RAD_LECTURA_DE_FONDO` | La lectura cede el turno a quien espera (demostración) | `false` |
| `RAD_RUTA_EJEMPLOS` | Índice local de ejemplos de clasificación (SQLite) | — |
| `RAD_RUTA_EJEMPLOS_RECLASIFICACION` | Índice local de reclasificaciones decididas (SQLite, `cli cargar-reclasificaciones`) | — |
| `RAD_FUENTES_BANCO` | Carpeta de fuentes del banco de OCR (`cli evaluar-ocr`) | — |
| `FIRESTORE_EMULATOR_HOST`, `STORAGE_EMULATOR_HOST` | Emuladores de las pruebas (`infra/emuladores.sh`) | — |

## Parámetros de negocio

Fuente: `radicacion/parametros.py`. Se ajustan sin desplegar: el servicio los relee cada 30 segundos (una etapa ejecutada por separado, cada 5 minutos) y descarta los valores de tipo inválido o fuera de rango, conservando el último válido. Los tres interruptores arrancan apagados, rigen solo en el servicio (una etapa ejecutada por separado no los consulta) y también se cambian con la API ([interruptores](servicio.md#interruptores)).

| Parámetro | Tipo y rango | Descripción | Por defecto |
|---|---|---|---|
| `umbral_confianza` | Número de 0,5 a 1,0 | Confianza ajustada mínima para la radicación automática | `0.90` |
| `minimo_dato` | Número de 0,5 a 1,0 | Confianza mínima de cada dato: si alguno queda por debajo, el caso va a revisión aunque su confianza general alcance | `0.90` |
| `asignacion_automatica_activa` | `true` o `false` | `false` envía todas las solicitudes al formulario de validación | `true` |
| `dias_maximos_conciliacion` | Número de 1 a 180 | Días para encontrar el radicado final; vencido el plazo, el caso queda `sin_conciliar` con alerta `RAD-SIN-CONCILIAR` | `15` |
| `proceso_automatico` | `true` o `false` | Interruptor `automatico` del servicio: con `false` ningún caso se radica sin revisión y todos van al formulario | `false` |
| `radicar_activo` | `true` o `false` | Interruptor `radicar` del servicio: con `false` no se crea ningún radicado; los de la ruta automática esperan aplazados | `false` |
| `mover_correos` | `true` o `false` | Interruptor `mover` del servicio: con `false` los correos cerrados no se mueven a `RAD_CARPETA_PROCESADAS` | `false` |

| Ambiente | Fuente |
|---|---|
| Google Cloud | Tabla `parametros_negocio`: cada cambio es una fila nueva con usuario y motivo; rige la fila más reciente con `vigente_desde` menor o igual al momento actual. Procedimiento en [`operacion.md`](operacion.md#parámetros-de-negocio) |
| Local | `parametros.json` en `RAD_DIR_DATOS`, por ejemplo `{"umbral_confianza": 0.85}` |

## Catálogos

Van dentro de la imagen: un cambio requiere una versión nueva y su despliegue.

| Archivo | Contenido |
|---|---|
| `radicacion/reglas/catalogos/tipos_gestion.yaml` | Trámites y tipos de solicitud, con descripción, palabras guía y código de SGDEA del tipo de solicitud; incluye el catálogo `no_corresponde`, con las categorías de lo que no es de Medicina Laboral |
| `radicacion/reglas/catalogos/areas.yaml` | Área responsable por trámite |
| `radicacion/reglas/catalogos/reglas_medicina_laboral.yaml` | Oficinas y reglas de asignación de Medicina Laboral, evaluadas en orden (la primera que aplica decide) |
| `radicacion/reglas/catalogos/empresas_proveedores.csv` | NIT de empresas proveedoras usados por las reglas de asignación |
| `radicacion/campos/esquemas/campos.yaml` | Campos de cada trámite: fuentes en orden de prioridad, obligatoriedad, validador y nombre en el DTO de SGDEA |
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
| `rutas.consultar_por_referencia` | Con `RAD_REPLICA_SGDEA_PROYECTO`, una radicación con respuesta incierta se verifica en la réplica de SGDEA (solo lectura); sin réplica, va al formulario con advertencia de posible duplicado en la primera verificación |
| `sistema.cabecera_idempotencia` | La radicación no lleva llave de idempotencia |
