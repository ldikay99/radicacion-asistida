<p align="center">
  <img src="docs/imagenes/imagotipo.svg" alt="Radicación asistida" width="520">
</p>

<p align="center">
  <b>Recibe, lee, clasifica y radica en SGDEA las solicitudes de Medicina Laboral.</b><br>
  Automática cuando hay confianza suficiente; prellenada para que una persona la confirme cuando no.
</p>

<p align="center">
  <img alt="Python 3.12" src="https://img.shields.io/badge/Python-3.12-173748">
  <img alt="Google Cloud Run Jobs" src="https://img.shields.io/badge/Google%20Cloud-Run%20Jobs-173748">
  <img alt="BigQuery" src="https://img.shields.io/badge/BigQuery-base%20de%20conocimiento-173748">
  <img alt="OCR local" src="https://img.shields.io/badge/OCR-Tesseract%20local-FF7500">
  <img alt="Licencias permisivas" src="https://img.shields.io/badge/dependencias-licencias%20permisivas-FF7500">
</p>

---

## Qué es

**Radicación asistida** atiende las solicitudes que llegan a Medicina Laboral con anexos de toda calidad: PDF, escaneos, fotos de celular, formularios y correos reenviados. Hace el trabajo de punta a punta y deja trazabilidad de cada decisión.

| | |
|---|---|
| **Recibe** | Toma cada solicitud de su canal y **valida la seguridad de cada anexo antes de abrirlo**. |
| **Lee** | Lee el cuerpo y los anexos página por página: texto nativo y, donde no lo hay o es malo, OCR local con el filtro que cada página necesita. |
| **Entiende** | Clasifica el trámite y el tipo de solicitud, y extrae cada dato **con la cita literal y la página de donde sale**. |
| **Valida** | Revisa formato, dígito de verificación y coherencia con las fuentes institucionales de SGDEA, y calcula un **nivel de confianza**. |
| **Decide** | Si el caso alcanza el umbral y no tiene motivos de revisión, lo **radica por la API de SGDEA**. Si no, lo **envía prellenado** al formulario del radicador. |
| **Concilia** | Asocia cada caso con su radicado final y mide qué datos se confirmaron y cuáles se corrigieron. |

## Canales de entrada

| Canal | Qué hace el sistema |
|---|---|
| **Correo** del buzón de Medicina Laboral | Lo lee, lo analiza y lo radica por API o lo envía al formulario de validación. |
| **Reclasificaciones de PQRD** pendientes | Las toma de la réplica de SGDEA, en solo lectura, las analiza como cualquier solicitud y **propone aprobarlas o rechazarlas**. La decisión la toma el radicador en SGDEA. |
| **Formulario web** | Llega ya radicado. El sistema lo consulta en la réplica para que un correo con el mismo pedido no se radique otra vez, y la interfaz muestra lo que les falta o no cuadra. |

Otros sistemas pueden usar la misma lectura y el mismo análisis por un servicio HTTP opcional, que entrega la propuesta y no radica ([`docs/servicio.md`](docs/servicio.md)).

## Cómo funciona

![Flujo general](docs/diagramas/flujo_general.svg)

Una sola imagen ejecuta tres procesos, elegidos con `RAD_JOB`:

| `RAD_JOB` | Proceso |
|---|---|
| `p1` | **Recepción y lectura** (Cloud Run Job): reclama los mensajes y las reclasificaciones, deduplica, valida la seguridad de los anexos, lee y extrae datos por reglas con su cita. No consulta a la IA ni radica. |
| `p2` | **Análisis y radicación** (Cloud Run Job): pide a la IA la clasificación y los datos, valida, calcula la confianza, asigna el área por reglas y radica por API, envía al formulario de validación o deja la propuesta de la reclasificación. También atiende pendientes y concilia. |
| `servicio` | **Servicio HTTP** opcional: lectura y análisis para otros sistemas, con avance en vivo. |

P1 y P2 son independientes y se coordinan por los estados de la base de conocimiento. Detalle en [`docs/arquitectura.md`](docs/arquitectura.md).

## Garantías

- **Nunca radica dos veces.** Un mismo pedido no queda con dos radicados aunque llegue repetido, reenviado desde otro buzón, como reclasificación de PQRD o por el formulario web, en cualquier orden. Una radicación cuya respuesta no llegó no se reenvía: se verifica por la referencia de la solicitud ([Un pedido, un radicado](docs/arquitectura.md#un-pedido-un-radicado)).
- **Lo que no es del área no se radica solo.** Lo que la IA clasifica en otro trámite va siempre al radicador. Si el radicador confirma que no corresponde a Medicina Laboral, el caso se cierra sin radicar y no se envía nada a SGDEA ([Estados del caso](docs/arquitectura.md#estados-del-caso)).
- **La IA solo sugiere.** Cada dato debe citar el texto de donde sale; el nivel de confianza o una persona confirma, y las reglas asignan. Ningún dato entra sin evidencia ([Responsabilidad por tipo de decisión](docs/arquitectura.md#responsabilidad-por-tipo-de-decisión)).
- **Seguridad.** Cada anexo se valida antes de abrirlo y se lee en un proceso aislado y sin credenciales. Las instrucciones ocultas para la IA se marcan y nunca se obedecen. Un correo no cambia la identidad de un caso ya radicado ni basta para suplantar a una entidad, y los datos personales se enmascaran en registros y auditoría ([`docs/seguridad.md`](docs/seguridad.md)).

## Interfaz web

Una herramienta de pantalla local recorre el flujo real sobre una bandeja de solicitudes y **se detiene antes de radicar**, salvo que una persona encienda el interruptor **Radicar** con un buzón conectado ([`demo/README.md`](demo/README.md)). Pantallas con datos ficticios:

<table>
  <tr>
    <td width="50%"><img src="docs/imagenes/pantalla_bandeja.png" alt="Bandeja de entrada"><br><sub><b>Bandeja de entrada:</b> cada solicitud con sus anexos, su estado y lo que le falta.</sub></td>
    <td width="50%"><img src="docs/imagenes/pantalla_lectura.png" alt="Lectura y análisis"><br><sub><b>Lectura y análisis:</b> el correo, cada página con el texto leído, la revisión de seguridad y los porcentajes.</sub></td>
  </tr>
  <tr>
    <td><img src="docs/imagenes/pantalla_datos.png" alt="Datos con su origen"><br><sub><b>Datos:</b> cada dato con su origen y su confianza; al pulsarlo se resalta en el documento.</sub></td>
    <td><img src="docs/imagenes/pantalla_recomendacion.png" alt="Recomendación"><br><sub><b>Recomendación:</b> si se puede radicar sin revisión o va a una persona, y exactamente lo que se enviaría.</sub></td>
  </tr>
</table>

## Correrlo localmente

**Requisitos:** Python 3.12, [uv](https://docs.astral.sh/uv/) y, para el OCR local, Tesseract con el idioma español (o `RAD_PROVEEDOR_OCR=simulado`). La interfaz web pide además las fuentes DejaVu.

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv -e ".[dev,gcp]"
source .venv/bin/activate          # Windows (PowerShell): .venv\Scripts\Activate.ps1
```

Con `RAD_AMBIENTE=local` (por defecto) se usan SQLite, disco y servicios de SGDEA e IA simulados.

```bash
python muestras/generar_muestras.py                 # solicitudes sintéticas en muestras/
python -m radicacion.app.cli procesar               # job P1 y luego job P2 sobre muestras/
python -m radicacion.app.cli bandeja                # casos enviados al formulario de validación
python -m radicacion.app.cli estado <solicitud_id>  # caso completo
RAD_AMBIENTE=local python -m demo                   # interfaz web en http://localhost:8080
```

Todos los comandos de `python -m radicacion.app.cli` están en [`docs/operacion.md`](docs/operacion.md#línea-de-comandos). La IA real corre en Vertex AI con la identidad de la máquina y sin claves de API; se configura con `RAD_PROVEEDOR_IA`, `RAD_PROYECTO_GCP`, `RAD_REGION_GCP` y `RAD_MODELO_IA` ([`docs/configuracion.md`](docs/configuracion.md#ia-en-vertex-ai)).

**Pruebas.** Se ejecuta lo que se tocó y lo que influye; la colección completa la corre el pipeline.

```bash
python -m pytest tests/unit/test_p2_confianza.py -q    # un archivo
python -m pytest -m seguridad -q                       # pruebas de seguridad
python -m pytest demo/pruebas -q                       # interfaz web
```

Carpetas de pruebas en [`docs/estructura.md`](docs/estructura.md#pruebas) y banco de ataques en [`docs/seguridad.md`](docs/seguridad.md#11-pruebas-de-seguridad).

## Documentación

Índice completo, orden de lectura y diagramas en [`docs/README.md`](docs/README.md).

| Documento | Contenido |
|---|---|
| [Arquitectura](docs/arquitectura.md) | Canales, lectura, estados del caso, deduplicación, resolución de campos y conciliación |
| [Estructura](docs/estructura.md) | Carpetas, capas, módulos y dónde va un cambio |
| [Servicio](docs/servicio.md) | Endpoints HTTP del servicio y de la interfaz web |
| [Modelo de datos](docs/modelo_datos.md) | Tablas, datos personales, volumen, costo, retención y esquema |
| [Integración con SGDEA](docs/integracion_sgdea.md) | Servicios de SGDEA, contratos, restricciones y réplica en BigQuery |
| [Seguridad](docs/seguridad.md) | Amenazas, validación de anexos, firmas, defensa de la IA y auditoría |
| [Configuración](docs/configuracion.md) | Variables de entorno, parámetros de negocio y catálogos |
| [Despliegue](docs/despliegue.md) | Integración continua, recursos de Google Cloud, permisos, secretos y red |
| [Operación](docs/operacion.md) | Línea de comandos, registros, alertas, consultas y evaluación de calidad |
| [Interfaz web](demo/README.md) | Arranque, pantallas, pestañas, buzones e interruptores |

## Datos de terceros

`radicacion/campos/catalogos/divipola.csv` y `divipola_centros_poblados.csv`: División Político-Administrativa de Colombia (DIVIPOLA), DANE, publicada en datos.gov.co bajo licencia CC BY-SA 4.0. Las localidades de Bogotá de `divipola_alias.yaml` provienen de la IDE de Bogotá (datosabiertos.bogota.gov.co, CC BY 4.0).
