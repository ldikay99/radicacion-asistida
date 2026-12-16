# Estructura

## Repositorio

| Ruta | Contenido |
|---|---|
| `radicacion/` | Paquete de producción: los dos jobs, el servicio y toda la lógica |
| `demo/` | Interfaz web local sobre la misma lógica. No va en la imagen ni en el paquete |
| `docs/` | Documentación, diagramas e imágenes |
| `infra/bigquery/` | Esquema, migraciones y retención |
| `infra/terraform/` | Infraestructura como código, opcional |
| `infra/emuladores.sh` | Firestore y Cloud Storage emulados para las pruebas |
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

## Paquete `radicacion`

| Módulo | Responsabilidad |
|---|---|
| `dominio/modelos.py` | Modelos: solicitud, anexo, fragmento, dato, caso, decisión y evento |
| `puertos.py` | Contratos de fuente, almacén, OCR, IA, base de conocimiento, SGDEA y auditoría |
| `config.py` · `parametros.py` | Configuración por ambiente y parámetros de negocio |
| `texto.py` | Plegado, espacios, dígitos, fechas y reparación de tildes mal codificadas |

### `p1_recepcion` · Recepción y lectura

| Módulo | Responsabilidad |
|---|---|
| `pipeline.py` | Orden de los pasos de P1 |
| `registro.py` · `correo.py` | Normalizan lo recibido y guardan los originales |
| `lectura.py` · `relectura.py` | Qué se lee primero, y lo que quedó sin leer por tiempo |
| `lectores.py` | Un solo grupo de lectores de páginas para todos los anexos |
| `formatos/` | Un extractor por familia de archivo, en proceso aislado |
| `ocr/` | Diagnóstico de la imagen, filtros, OCR, relecturas y campos críticos |
| `extraccion.py` · `fragmentacion.py` | Datos por reglas con su cita, y división del texto |

### `p2_analisis` · Análisis y radicación

| Módulo | Responsabilidad |
|---|---|
| `pipeline.py` · `casos.py` | Orden de los pasos de P2 y reclamo de casos |
| `recuperacion.py` · `herramientas.py` | Contexto de la IA y búsqueda dentro de una solicitud |
| `clasificacion.py` · `sugerencia.py` | Pedidos a la IA: tipo de gestión y datos |
| `capas.py` · `validacion.py` · `confianza.py` | Valor final de cada campo, control de citas y nivel de confianza |
| `fuentes.py` · `verificacion.py` | Datos maestros y registros públicos |
| `radicacion.py` · `radicador.py` · `conciliacion.py` | Radicación, formulario de validación y radicado final |

### Apoyo

| Módulo | Responsabilidad |
|---|---|
| `base_conocimiento/` | Solicitudes, fragmentos y casos en SQLite o BigQuery, y búsqueda híbrida |
| `campos/` | Esquema de los campos, validadores y catálogos de SGDEA |
| `reglas/` | Tipos de gestión, áreas y asignación |
| `seguridad/` | Anexos, instrucciones ocultas, URL y enmascarado |
| `transversal/` | Auditoría, registros, alertas, avance y resiliencia |
| `adaptadores/` | Implementaciones locales, de Google Cloud, SGDEA, Microsoft Graph y registros públicos |
| `evaluacion/` | Corpus, bancos de prueba y métricas |
| `servicio/` | API HTTP, trabajos por turnos y entregas |
| `app/` | `job_p1`, `job_p2`, `ejecutar` (entrada de la imagen) y `cli` |

## Interfaz web `demo`

| Módulo | Responsabilidad |
|---|---|
| `servidor.py` · `static/` | API local y pantallas |
| `motor.py` | Corridas de P1 y P2, resultados guardados y turnos |
| `bandeja.py` · `buzon.py` · `correo.py` | Casos y buzones conectados |
| `automatico.py` · `llaves.py` | Proceso automático e interruptores |
| `radicacion_real.py` · `radicacion_demo.py` | Radicación pedida por una persona, y la simulada |
| `vista.py` · `presentacion.py` · `paginas.py` · `ubicacion.py` | Resultado en lenguaje de negocio, páginas y ubicación de cada cita |

## Dónde va un cambio

| Cambio | Lugar |
|---|---|
| Campo de radicación | `campos/esquemas/campos.yaml`, su validador en `campos/` y su código en `campos/catalogos/` |
| Regla de asignación | `reglas/catalogos/` |
| Formato de archivo | Extractor en `p1_recepcion/formatos/` y validación en `seguridad/archivos.py` |
| Sistema externo o almacén | Puerto en `puertos.py`, adaptador en `adaptadores/` y ensamblado en `app/contenedor.py` |
| Variable de entorno | `config.py` y [`configuracion.md`](configuracion.md) |
| Tabla o columna | `infra/bigquery/esquema.sql`, una migración nueva, los dos adaptadores y [`modelo_datos.md`](modelo_datos.md) |
| Alerta o evento | `transversal/observabilidad.py` y [`operacion.md`](operacion.md) |

## Pruebas

| Carpeta | Alcance |
|---|---|
| `tests/unit/` | Cada módulo, sin red |
| `tests/integracion/` | Flujos completos con servicios simulados |
| `tests/seguridad/` | Anexos hostiles, inyección de instrucciones y banco de ataques |
| `demo/pruebas/` | Interfaz web |

Las pruebas del servicio corren con SQLite y, si están los emuladores, también con Firestore y Cloud Storage. `infra/emuladores.sh` los descarga, verifica su huella y corre el comando que reciba; requiere Java 21.

```bash
infra/emuladores.sh python -m pytest -q tests/unit/test_servicio_trabajos.py tests/unit/test_servicio_api.py
```
