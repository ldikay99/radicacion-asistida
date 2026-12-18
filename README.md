<p align="center">
  <img src="docs/imagenes/imagotipo.svg" alt="Radicación asistida" width="520">
</p>

<p align="center">
  <b>Recibe, lee, clasifica y radica en SGDEA las solicitudes que llegan por correo y otros canales.</b><br>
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

Cada día llegan solicitudes con anexos de toda calidad: PDF, escaneos, fotos de celular, formularios y correos reenviados. **Radicación asistida** hace el trabajo de punta a punta y deja trazabilidad de cada decisión:

| | |
|---|---|
| **Recibe** | Toma cada solicitud de su canal y **valida la seguridad de cada anexo antes de abrirlo**. |
| **Lee** | Lee el cuerpo y los anexos página por página: texto nativo y, donde no lo hay o es malo, OCR local con el filtro que cada página necesita. |
| **Entiende** | Clasifica el tipo de gestión y extrae cada dato **con la cita literal y la página de donde sale**. |
| **Valida** | Revisa formato, dígito de verificación y coherencia con las fuentes institucionales de SGDEA, y calcula un **nivel de confianza**. |
| **Decide** | Si el caso alcanza el umbral y no tiene motivos de revisión, lo **radica por la API de SGDEA**. Si no, lo **envía prellenado** al formulario del radicador. |
| **Aprende** | Concilia cada caso con su radicación final y mide qué datos se confirmaron y cuáles se corrigieron. |

> **Principio:** la IA sugiere; el nivel de confianza o la persona confirma; las reglas asignan. Ningún dato entra sin evidencia.

Pantallas de la [demostración](#demostración), con datos ficticios:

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

## Cómo funciona

![Flujo general](docs/diagramas/flujo_general.svg)

Una sola imagen ejecuta tres procesos, elegidos con `RAD_JOB`:

| `RAD_JOB` | Proceso |
|---|---|
| `p1` | **Recepción y lectura** (Cloud Run Job): reclama los mensajes, valida la seguridad de los anexos, lee, fragmenta y extrae datos por reglas con su cita. No consulta a la IA ni radica. |
| `p2` | **Análisis y radicación** (Cloud Run Job): pide a la IA la clasificación y los datos, valida, calcula la confianza, asigna por reglas y radica por API o envía al formulario de validación. También atiende pendientes y concilia. |
| `servicio` | **Servicio HTTP** opcional: la misma lectura y el mismo análisis para otros sistemas, con avance en vivo. Entrega la propuesta y no radica ([`docs/servicio.md`](docs/servicio.md)). |

P1 y P2 son independientes y se coordinan por los estados de la base de conocimiento. Cada job corre en exclusión y cada caso se reclama con vencimiento y versión, así que dos corridas no trabajan el mismo caso. Una radicación cuya respuesta no llegó no se reenvía: se verifica por la referencia de la solicitud y, si no se puede confirmar, el caso va al radicador con la advertencia de posible duplicado ([`docs/arquitectura.md`](docs/arquitectura.md#radicación-sin-duplicados)).

Capacidades, formatos de lectura y motivos de revisión en [`docs/arquitectura.md`](docs/arquitectura.md); amenazas y controles en [`docs/seguridad.md`](docs/seguridad.md).

## Arranque rápido

**Requisitos:** Python 3.12, [uv](https://docs.astral.sh/uv/) y, para el OCR local, Tesseract con el idioma español (o `RAD_PROVEEDOR_OCR=simulado`).

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv -e ".[dev,gcp,ia]"
source .venv/bin/activate          # Windows (PowerShell): .venv\Scripts\Activate.ps1
```

La ejecución local (`RAD_AMBIENTE=local`, por defecto) usa SQLite, disco y servicios de SGDEA e IA simulados.

```bash
python muestras/generar_muestras.py                 # solicitudes sintéticas en muestras/
python -m radicacion.app.cli procesar [carpeta]     # job P1 y luego job P2 (por defecto, sobre muestras/)
python -m radicacion.app.cli bandeja                # casos enviados al formulario de validación
python -m radicacion.app.cli conciliar              # simula la radicación en SGDEA y concilia
python -m radicacion.app.cli estado <solicitud_id>  # caso completo
python -m radicacion.app.job_p1                     # una corrida del job P1
python -m radicacion.app.job_p2                     # una corrida del job P2
RAD_JOB=servicio python -m radicacion.app.ejecutar  # servicio HTTP en el puerto de PORT (8080)
```

Los demás comandos de `python -m radicacion.app.cli` (`auditoria`, `evaluar`, `evaluar-ocr`, `evaluar-campos`, `evaluar-reales`, `cargar-ejemplos`, `probar-ia`, `recalcular-huellas`) se describen en [`docs/operacion.md`](docs/operacion.md#evaluación-de-calidad) y [`docs/configuracion.md`](docs/configuracion.md). Las versiones exactas de las dependencias, verificadas por hash, están en `requirements/imagen.txt` (imagen) y `requirements/ci.txt` (pipeline).

La IA real es Gemini en Vertex AI, con la identidad de la máquina y sin claves de API. Se configura por variables de entorno (o un archivo `.env`, que no se sube al repositorio): `RAD_PROVEEDOR_IA=gemini`, `RAD_PROYECTO_GCP`, `RAD_REGION_GCP` y `RAD_MODELO_IA`. Detalle en [`docs/configuracion.md`](docs/configuracion.md#ia-en-vertex-ai); `cli probar-ia` la comprueba con una consulta ficticia.

### Pruebas

Se ejecuta lo que se tocó y lo que influye, no la colección completa (la corre el pipeline):

```bash
python -m pytest tests/unit/test_p2_confianza.py -q           # un archivo
python -m pytest tests/unit/test_p2_confianza.py -q -k umbral # un caso por nombre
python -m pytest tests/unit/test_servicio_api.py tests/unit/test_servicio_trabajos.py -q  # un módulo
python -m pytest -m seguridad -q                              # pruebas de seguridad
python -m pytest tests/seguridad/ataques -q                   # banco de ataques
python -m pytest demo/pruebas -q                              # demostración
```

El banco de ataques escribe un informe con una línea por ataque si `BANCO_ATAQUES_INFORME` apunta a un archivo `.jsonl`. Carpetas de pruebas en [`docs/estructura.md`](docs/estructura.md#pruebas).

## Demostración

Una demostración local recorre el flujo real (recepción, lectura, análisis y decisión) sobre una bandeja de solicitudes ficticias y **se detiene justo antes de radicar**.

```bash
RAD_AMBIENTE=local python -m demo        # abre http://localhost:8080
```

Requiere Tesseract en español y las fuentes DejaVu. Más detalle en [`demo/README.md`](demo/README.md). No forma parte de la imagen ni del paquete.

## Documentación

Índice, orden de lectura y diagramas en [`docs/README.md`](docs/README.md).

| Documento | Contenido |
|---|---|
| [Estructura](docs/estructura.md) | Carpetas, capas, módulos y dónde va un cambio |
| [Arquitectura](docs/arquitectura.md) | Componentes, flujo, estados del caso, resolución de campos y conciliación |
| [Servicio](docs/servicio.md) | Endpoints HTTP del servicio y de la herramienta de pantalla |
| [Modelo de datos](docs/modelo_datos.md) | Motores, tablas, datos personales, volumen, costo, retención y creación del esquema |
| [Integración con SGDEA](docs/integracion_sgdea.md) | Servicios que se consumen, contratos y restricciones |
| [Seguridad](docs/seguridad.md) | Amenazas, validación de anexos, firmas, defensa de la IA y auditoría |
| [Configuración](docs/configuracion.md) | Variables de entorno, parámetros de negocio y catálogos |
| [Despliegue](docs/despliegue.md) | Integración continua, recursos de Google Cloud, permisos, secretos y red |
| [Operación](docs/operacion.md) | Registros, alertas, métricas, consultas y evaluación de calidad |
| [Interfaz web](demo/README.md) | Arranque, pantallas, buzones e interruptores |

## Estructura del repositorio

```text
radicacion/        código del producto: jobs P1 y P2, servicio y CLI
demo/              interfaz web local (fuera de la imagen)
docs/              documentación, diagramas e imágenes
infra/             esquema y retención de BigQuery, Terraform y emuladores
muestras/          generador de solicitudes sintéticas
requirements/      dependencias exactas por hash (imagen y pipeline)
tests/             pruebas unitarias, de integración y de seguridad
```

Módulos y capas en [`docs/estructura.md`](docs/estructura.md).

## Datos de terceros

`radicacion/campos/catalogos/divipola.csv` y `divipola_centros_poblados.csv`: División Político-Administrativa de Colombia (DIVIPOLA), DANE, publicada en datos.gov.co bajo licencia CC BY-SA 4.0. Las localidades de Bogotá de `divipola_alias.yaml` provienen de la IDE de Bogotá (datosabiertos.bogota.gov.co, CC BY 4.0).
