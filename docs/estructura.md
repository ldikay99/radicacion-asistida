# Estructura

## Repositorio

| Ruta | Contenido |
|---|---|
| `radicacion/` | Paquete de producción: el servicio (API, pantalla de operación y flujo del buzón), las etapas P1 y P2, la línea de comandos y toda la lógica |
| `demo/` | Herramienta local de pantallas sobre la misma lógica. No va en la imagen ni en el paquete |
| `docs/` | Documentación, diagramas (`diagramas/`) e imágenes |
| `infra/bigquery/` | Esquema y retención |
| `infra/terraform/` | Infraestructura como código, opcional |
| `infra/emuladores.sh` | Firestore y Cloud Storage emulados para las pruebas del registro de trabajos opcional |
| `infra/verificar_dependencias.py` | Comprueba que `requirements/*.txt` cubra lo declarado en `pyproject.toml` |
| `muestras/` | Generador de solicitudes sintéticas |
| `requirements/` | Versiones exactas con hash de la imagen y del pipeline |
| `tests/` | Pruebas unitarias, de integración y de seguridad |
| `Dockerfile` · `azure-pipelines.yml` | Imagen única y pipeline |

## Capas

La lógica no conoce la infraestructura: depende de los contratos de `puertos.py`, y `app/contenedor.py` elige la implementación según el ambiente.

```text
app/ · servicio/ · demo/           puntos de entrada
        │
p1_recepcion/ ── base_conocimiento/ ── p2_analisis/
        │                                   │
campos/ · reglas/ · seguridad/ · transversal/
        │
dominio/ · puertos.py
        ▲
adaptadores/                       implementan los puertos
```

Dos excepciones al sentido de las flechas, ambas importaciones directas: `seguridad/archivos.py` usa lectores de `p1_recepcion/formatos/` (inspección y proceso aislado) y `p2_analisis/capas.py` usa el catálogo de juntas de `p1_recepcion/extraccion.py`.

## Paquete `radicacion`

| Módulo | Responsabilidad |
|---|---|
| `dominio/modelos.py` | Modelos: solicitud, anexo, fragmento, dato, caso, decisión, motivos de revisión y evento |
| `puertos.py` | Contratos de fuente, almacén, OCR, IA, base de conocimiento, SGDEA, verificación y auditoría |
| `config.py` · `parametros.py` | Configuración por ambiente (`RAD_*`) y parámetros de negocio ajustables sin desplegar |
| `texto.py` | Plegado, espacios, dígitos, fechas y reparación de tildes mal codificadas |

### `p1_recepcion` · Recepción y lectura

| Módulo | Responsabilidad |
|---|---|
| `pipeline.py` | Orden de los pasos de P1 |
| `registro.py` · `correo.py` | Normalizan lo recibido, registran la huella y la procedencia de cada anexo (sin guardar el original) y deduplican por id, contenido y original citado |
| `hilos.py` · `autenticacion.py` | Quién puede sumar mensajes al hilo de un caso, y resultado de la autenticación del correo |
| `lectura.py` · `relectura.py` | Qué se lee primero y cómo, y relectura de lo que quedó sin leer por tiempo |
| `lectores.py` | Un solo grupo de lectores de páginas para todos los anexos |
| `formatos/` | Un extractor por familia de archivo (PDF, imágenes, Office, hojas, OpenDocument, iWork, RTF, texto, HTML, correos, comprimidos, firmados), en proceso aislado (`aislamiento.py`), más despacho por tipo real y apertura con clave |
| `ocr/` | Preparación y diagnóstico de la imagen (`preprocesamiento.py`, `diagnostico.py`), cascada de lectura con reintentos y lectura de tarjetas (`cascada.py`), campos críticos (`campos.py`), lectura por posición de rótulos y tablas (`disposicion.py`) y calidad del texto (`metricas.py`) |
| `extraccion.py` · `fragmentacion.py` | Datos por reglas con su cita, y división del texto en fragmentos |
| `juntas_regionales.yaml` | Catálogo de juntas de calificación y su NIT |

### `p2_analisis` · Análisis y radicación

| Módulo | Responsabilidad |
|---|---|
| `pipeline.py` · `casos.py` | Orden de los pasos de P2 y reclamo de casos con vencimiento y versión |
| `recuperacion.py` · `herramientas.py` | Mapa de la solicitud que ve la IA y sus dos herramientas de lectura (buscar y leer) |
| `clasificacion.py` · `sugerencia.py` · `respuesta_ia.py` | Pedidos a la IA (trámite y tipo de solicitud; datos) y lectura tolerante de su respuesta |
| `reclasificacion.py` · `pertinencia.py` | Propuesta de una reclasificación de PQRD y consulta de si corresponde a Medicina Laboral |
| `capas.py` · `validacion.py` · `confianza.py` | Valor final de cada campo por fuentes, control de citas y nivel de confianza |
| `repeticiones.py` · `lugares.py` | En cuántos documentos aparece un dato, y municipio escrito junto a una dirección |
| `fuentes.py` · `verificacion.py` | Datos maestros institucionales y registros públicos |
| `radicacion.py` · `radicador.py` · `conciliacion.py` | Radicación, formulario de validación y radicado final |
| `correcciones.py` | Datos que corrige una persona antes de radicar: validación con el validador del campo y origen `persona` |

### Apoyo

| Módulo | Responsabilidad |
|---|---|
| `base_conocimiento/` | Solicitudes, fragmentos y casos en SQLite (`sqlite_local.py`) o BigQuery (`bigquery.py`, `consultas_bigquery.py`, `vista.py`), búsqueda híbrida (`recuperacion.py`) e índice de ejemplos de clasificación y de reclasificaciones (`ejemplos.py`) |
| `campos/` | Esquema de los campos (`esquemas/campos.yaml`), validadores, personas, contacto, documentos, ubicación (DIVIPOLA), reenvíos y catálogos de SGDEA |
| `reglas/` | Trámites, tipos de solicitud, áreas y asignación determinista |
| `seguridad/` | Validación de anexos, contenido activo, instrucciones y texto ocultos, URL y enmascarado de datos personales |
| `transversal/` | Auditoría, registros, alertas, avance en vivo y resiliencia |
| `pantalla/` | Pantallas compartidas por el servicio y la herramienta local: el caso en lenguaje de negocio (`vista.py`, `presentacion.py`), imágenes de página (`paginas.py`), ubicación de cada cita (`ubicacion.py`) y la página web (`static/`: `operacion.html` del servicio e `index.html` de la herramienta local) |
| `adaptadores/` | Implementaciones de los puertos: locales, Google Cloud, SGDEA y su réplica en BigQuery (reclasificaciones, formulario web e historial de las entidades), Microsoft Graph, IA, OCR y registros públicos (`registros/`) |
| `evaluacion/` | Corpus, bancos de prueba (lectura, disposición, campos, casos reales) y métricas |
| `servicio/` | API HTTP (`api.py`) y operaciones sobre los casos (`rutas_casos.py`, `casos.py`), sesión del SGDEA (`identidad_sgdea.py`), pantalla de operación (`pantalla.py`), flujo del buzón con sus tareas y su apagado (`flujo.py`), salud (`salud.py`), trabajos por turnos (`gestor.py`), propuestas para otros sistemas (`procesador.py`), registro de trabajos (`almacenamiento.py`), solicitudes recibidas y entregas |
| `app/` | `ejecutar` (entrada de la imagen), `job_p1` y `job_p2` (cada etapa, que el servicio usa como tarea y que también corre sola para operación manual), `contenedor` (ensamblado), `exclusion`, `carga_ejemplos`, `carga_reclasificaciones` y `cli` ([comandos](operacion.md#línea-de-comandos)) |

## Herramienta local de pantallas `demo`

| Módulo | Responsabilidad |
|---|---|
| `servidor.py` | API local ([`servicio.md`](servicio.md#herramienta-de-pantalla-demoservidorpy)); las pantallas son las de `radicacion/pantalla/` |
| `motor.py` | Corridas de P1 y P2 sobre el gestor de trabajos del servicio, resultados guardados y turnos |
| `bandeja.py` · `casos.py` · `buzon.py` · `correo.py` | Casos ficticios o de una carpeta, buzones conectados y lectura de correos |
| `reclasificaciones.py` · `formulario_web.py` · `consulta_periodica.py` | Pestañas de reclasificaciones de PQRD y de formulario web, que se consultan cada cierto tiempo en la réplica |
| `automatico.py` · `llaves.py` | Proceso automático e interruptores |
| `radicacion_real.py` · `radicacion_demo.py` | Radicación pedida por una persona, y la simulada que se detiene antes de salir |
| `edicion.py` · `cierre.py` | Corrección de datos por la persona, con su validador, y cierre sin radicar |
| `vista.py` · `presentacion.py` · `paginas.py` · `ubicacion.py` | Nombres que apuntan a los módulos de `radicacion/pantalla/` |
| `entorno.py` · `firma_demo.py` · `datos/` | Candado de ambiente local, firma de demostración y datos institucionales ficticios |
| `pruebas/` | Pruebas de la interfaz |

## Dónde va un cambio

| Cambio | Lugar |
|---|---|
| Campo de radicación | `campos/esquemas/campos.yaml`, su validador en `campos/` y su código en `campos/catalogos/` |
| Regla de asignación | `reglas/catalogos/` |
| Formato de archivo | Extractor en `p1_recepcion/formatos/` y validación en `seguridad/archivos.py` |
| Sistema externo o almacén | Puerto en `puertos.py`, adaptador en `adaptadores/` y ensamblado en `app/contenedor.py` |
| Variable de entorno | `config.py` y [`configuracion.md`](configuracion.md) |
| Tabla o columna | `infra/bigquery/esquema.sql`, `radicacion/base_conocimiento/tablas.py` (tabla nueva), los adaptadores de BigQuery y SQLite y [`modelo_datos.md`](modelo_datos.md); `tests/unit/test_esquema_coherente.py` falla si no coinciden |
| Alerta o evento | `transversal/observabilidad.py` y [`operacion.md`](operacion.md) |
| Endpoint del servicio | `servicio/api.py` (solicitudes, trabajos, salud), `servicio/rutas_casos.py` (casos del flujo) o `servicio/pantalla.py` (pantalla de operación), y [`servicio.md`](servicio.md) |

## Pruebas

| Carpeta | Alcance |
|---|---|
| `tests/unit/` | Cada módulo, sin red |
| `tests/integracion/` | Flujos completos con servicios simulados |
| `tests/seguridad/` | Anexos hostiles, inyección de instrucciones y banco de ataques (`ataques/`) |
| `tests/datos/` | Documentos de ejemplo por formato |
| `demo/pruebas/` | Herramienta local de pantallas |

Las pruebas del servicio corren con SQLite y, si están los emuladores, también con Firestore y Cloud Storage. `infra/emuladores.sh` los descarga, verifica su huella y corre el comando que reciba; requiere Java 21.

```bash
infra/emuladores.sh python -m pytest -q tests/unit/test_servicio_trabajos.py tests/unit/test_servicio_api.py
```
