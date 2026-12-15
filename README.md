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

## El problema y la solución

Cada día llegan cientos de solicitudes con anexos de toda calidad: PDF, escaneos, fotos de celular, formularios y correos reenviados. Radicarlas a mano obliga a leerlo todo, buscar los datos, validarlos contra las fuentes y diligenciar el radicado.

**Radicación asistida** hace ese trabajo de punta a punta y deja trazabilidad de cada decisión:

| | |
|---|---|
| **Recibe** | Toma cada solicitud de su canal y **valida la seguridad de cada anexo antes de abrirlo**. |
| **Lee** | Lee el cuerpo y los anexos página por página. Usa reconocimiento de imagen (OCR) solo donde no hay texto nativo de buena calidad, con un filtro adecuado para cada tipo de página. |
| **Entiende** | Clasifica el tipo de gestión y extrae cada dato **con la cita literal y la página de donde sale**. |
| **Valida** | Revisa formato, dígito de verificación y coherencia con las fuentes institucionales de SGDEA, y calcula un **nivel de confianza**. |
| **Decide** | Si el caso alcanza el umbral y no tiene motivos de revisión, lo **radica por la API de SGDEA**. Si no, lo **envía prellenado** al formulario del radicador. |
| **Aprende** | Concilia cada caso con su radicación final y mide qué datos se confirmaron y cuáles se corrigieron. |

> **Principio:** la IA sugiere; el nivel de confianza o la persona confirma; las reglas asignan. Ningún dato entra sin evidencia.

## Así se ve

Pantallas de la [demostración](#demostración), con datos ficticios.

<table>
  <tr>
    <td width="50%"><img src="docs/imagenes/pantalla_bandeja.png" alt="Bandeja de entrada"><br><sub><b>Bandeja de entrada:</b> solicitudes por correo y formulario web, con sus anexos.</sub></td>
    <td width="50%"><img src="docs/imagenes/pantalla_analisis_cita.png" alt="Análisis con la cita resaltada"><br><sub><b>Análisis:</b> cada dato con su origen y su confianza; la cita se resalta sobre la página, aun en un escaneo inclinado.</sub></td>
  </tr>
  <tr>
    <td><img src="docs/imagenes/pantalla_decision_automatica.png" alt="Radicación automática"><br><sub><b>Radicación automática:</b> confianza contra el umbral, área asignada por reglas y la solicitud exacta que recibe SGDEA.</sub></td>
    <td><img src="docs/imagenes/pantalla_formulario_radicador.png" alt="Formulario del radicador"><br><sub><b>Revisión humana:</b> el caso llega prellenado al radicador con los motivos de revisión y lo que falta.</sub></td>
  </tr>
</table>

## Cómo funciona

![Flujo general](docs/diagramas/flujo_general.svg)

El trabajo se reparte en **dos Cloud Run Jobs** con la misma imagen. Son independientes y se coordinan por los estados de la base de conocimiento:

- **P1 · Recepción y lectura:** reclama los mensajes, registra la solicitud, valida la seguridad, lee, fragmenta, extrae datos con evidencia e indexa. No pide la sugerencia de la IA ni radica; solo con `RAD_VISION_REGIONES=true` (desactivado por defecto) envía a la IA recortes de lectura dudosa.
- **P2 · Análisis y radicación:** pide la sugerencia de la IA, valida, calcula la confianza, asigna por reglas y radica por API o envía al formulario de validación. También atiende pendientes y concilia.

Cada job corre en exclusión (una sola corrida a la vez) y cada caso se reclama con vencimiento y versión, así que dos corridas no trabajan el mismo caso. Una radicación cuya respuesta no llegó no se reenvía: se verifica por la referencia de la solicitud, si SGDEA ofrece esa consulta, y si no se puede confirmar el caso va al radicador con la advertencia de posible duplicado ([radicación sin duplicados](docs/arquitectura.md#radicación-sin-duplicados)).

## Capacidades

- **Recepción** del buzón de Microsoft 365 con deduplicación por contenido, por mensaje y por hilo. Los complementos de una solicitud abierta o ya radicada se agregan a la original.
- **Lectura** de PDF, imágenes, Office (también Office 97-2003 y XLSB), hojas de cálculo, OpenDocument, iWork, RTF, texto, HTML, correos adjuntos y comprimidos ([formatos](docs/arquitectura.md#formatos-que-se-leen)). Office 97-2003 y XLSB se leen como datos y su original queda en cuarentena. El OCR es local: diagnostica cada página, la endereza, corrige perspectiva y sombras, reintenta con un presupuesto y vuelve a leer los campos críticos dudosos.
- **Firmas digitales** (P7M, P7S y PDF firmados): integridad, algoritmo, vigencia y cobertura. Una firma alterada lleva el caso a revisión.
- **Clasificación** por tipo de gestión (Medicina Laboral, PQRD, tutela, ente de control, notificación judicial y denuncia) y **extracción** de datos, cada uno con su cita literal.
- **Validación** por campo con los catálogos y las longitudes de SGDEA, y contraste de personas y empresas con la fuente institucional.
- **Radicación automática** por API para Medicina Laboral, sin reenvíos ([cómo funciona](#cómo-funciona)).
- **Formulario de validación** prellenado para todo lo demás, con los motivos de revisión codificados.
- **Conciliación** con el radicado final y acierto por campo.
- **Parámetros de negocio** ajustables sin desplegar.
- **Servicio HTTP** para otros sistemas: reciben, siguen el avance en vivo y obtienen la propuesta, sin procesar dos veces lo mismo ([servicio](docs/servicio.md)).

## Seguridad

- **Validación de anexos como primer paso:** ningún anexo se abre antes de validar su tipo real, nombre, tamaño y contenido activo. Un programa o una bomba se bloquea y no se lee; un documento con contenido activo se lee sin él y su original queda en cuarentena. En los dos casos la solicitud pasa a revisión humana.
- **Defensa contra la manipulación de la IA:**
  - la IA no tiene herramientas de acción: solo dos de lectura (buscar y leer) sobre la propia solicitud;
  - recibe el contenido delimitado como datos;
  - responde con un esquema fijo;
  - cada dato debe citar literalmente la misma solicitud.
  Una instrucción oculta lleva el caso a revisión.
- **Contenido íntegro:** el texto y los anexos aptos llegan completos a SGDEA (los bloqueados y los que quedan en cuarentena no se suben), y los originales se conservan sin modificar.
- **Auditoría sellada:** historial de solo inserción con sello HMAC-SHA256 por evento y datos personales enmascarados.
- **Controles del pipeline:**
  - pruebas, incluido un banco de más de 300 ataques;
  - análisis estático;
  - dependencias vulnerables;
  - secretos en el historial;
  - inventario de componentes;
  - escaneo de la imagen.

Detalle en [`docs/seguridad.md`](docs/seguridad.md).

## Calidad medida, no supuesta

| Banco | Qué mide | Comando |
|---|---|---|
| Lectura (OCR) | Páginas sintéticas con su texto de referencia en decenas de escenarios (fax, fotocopia, foto de celular, sombras, inclinación…): error por carácter, campos críticos leídos, errores con confianza alta, tiempo y memoria | `evaluar-ocr` |
| Campos de punta a punta | Solicitudes completas con la verdad de cada campo que llega a SGDEA, por canal. Incluye errores de lectura inyectados para medir si alguno se radicaría sin revisión | `evaluar-campos` |
| Clasificación y umbral | Corpus etiquetado, acierto por campo y curva de umbral | `evaluar` |
| Ataques | Anexos maliciosos, evasiones y manipulación de la IA | `pytest tests/seguridad/ataques` |

Cómo leer cada informe: [`docs/operacion.md`](docs/operacion.md#evaluación-de-calidad).

## Demostración

Una demostración local recorre el flujo real (recepción, lectura, análisis y decisión) sobre una bandeja de solicitudes ficticias y **se detiene justo antes de radicar**: nunca envía nada a SGDEA.

```bash
RAD_AMBIENTE=local python -m demo        # abre http://localhost:8080
```

Requiere Linux o WSL, con Tesseract en español y las fuentes DejaVu. Más detalle en [`demo/README.md`](demo/README.md). La demostración no forma parte de la imagen ni del paquete.

## Arranque rápido

**Requisitos:** Python 3.12, [uv](https://docs.astral.sh/uv/) y, para el OCR local, Tesseract con el idioma español (o `RAD_PROVEEDOR_OCR=simulado`).

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv -e ".[dev]"
```

Las versiones exactas, verificadas por hash, están en `requirements/imagen.txt` (imagen) y `requirements/ci.txt` (pipeline). Se regeneran desde `pyproject.toml` con los comandos del encabezado de `infra/verificar_dependencias.py`.

Activar el entorno:

| Sistema | Comando |
|---|---|
| Linux / macOS | `source .venv/bin/activate` |
| Windows (PowerShell) | `.venv\Scripts\Activate.ps1` |

La ejecución local usa SQLite, disco y servicios de SGDEA e IA simulados (`RAD_AMBIENTE=local`, por defecto).

```bash
python muestras/generar_muestras.py                 # solicitudes sintéticas en muestras/
python -m radicacion.app.cli procesar               # job P1 y luego job P2 sobre muestras/
python -m radicacion.app.cli bandeja                # casos enviados al formulario de validación
python -m radicacion.app.cli conciliar              # simula la radicación en SGDEA y concilia
python -m radicacion.app.cli estado <solicitud_id>  # caso completo
python -m radicacion.app.cli auditoria              # integridad del historial (en BigQuery: --solicitud o --desde/--hasta)
python -m radicacion.app.cli evaluar                # clasificación, acierto por campo y curva de umbral
python -m radicacion.app.cli evaluar-ocr            # banco de lectura (perfil rápido; --perfil completo)
python -m radicacion.app.cli evaluar-campos         # banco de campos de punta a punta
python -m radicacion.app.job_p1                     # una corrida del job P1
python -m radicacion.app.job_p2                     # una corrida del job P2
```

`recalcular-huellas` recalcula la huella del documento de los casos con conciliación pendiente y solo aplica en Google Cloud ([`docs/modelo_datos.md`](docs/modelo_datos.md#ambiente-existente)).

### Pruebas

```bash
python -m pytest -q                                 # pruebas de tests/ (unitarias, de integración y de seguridad)
python -m pytest -m seguridad -q                    # pruebas de seguridad
python -m pytest tests/seguridad/ataques -q         # banco de ataques
python -m pytest demo/pruebas -q                    # demostración
```

El banco de ataques escribe un informe con una línea por ataque si `BANCO_ATAQUES_INFORME` apunta a un archivo `.jsonl`.

## Documentación

| Documento | Contenido |
|---|---|
| [`docs/arquitectura.md`](docs/arquitectura.md) | Componentes, flujo, cola de análisis, estados del caso, radicación sin duplicados, conciliación y formatos de anexos |
| [`docs/seguridad.md`](docs/seguridad.md) | Modelo de amenazas, validación de anexos, firmas digitales, defensa contra la manipulación de la IA, datos personales, auditoría y cadena de suministro |
| [`docs/integracion_sgdea.md`](docs/integracion_sgdea.md) | Servicios de SGDEA que consume el sistema, contrato del formulario de validación, códigos por trámite y validación antes de radicar |
| [`docs/modelo_datos.md`](docs/modelo_datos.md) | Tablas de BigQuery, objetos de Cloud Storage, datos personales, volumen, costo, retención y migraciones |
| [`docs/despliegue.md`](docs/despliegue.md) | Integración continua, release, Cloud Run Jobs, recursos de Google Cloud, permisos, secretos, red e infraestructura como código |
| [`docs/operacion.md`](docs/operacion.md) | Registros, catálogo de alertas, métricas, consultas de BigQuery, supresión de datos y bancos de calidad |
| [`docs/configuracion.md`](docs/configuracion.md) | Variables de entorno, parámetros de negocio y catálogos |
| [`demo/README.md`](demo/README.md) | Demostración: arranque, pantallas y qué es real y qué simulado |

## Estructura del repositorio

```text
radicacion/
  dominio/            modelos del dominio
  puertos.py          contratos de integración
  config.py           configuración por ambiente
  parametros.py       parámetros de negocio
  p1_recepcion/       recepción, lectura, OCR, firmas y fragmentación
  p2_analisis/        sugerencia, validación, confianza, radicación y conciliación
  base_conocimiento/  SQLite (local) y BigQuery
  campos/             esquema de campos, validadores y catálogos de SGDEA
  reglas/             motor de reglas y catálogos de asignación
  seguridad/          validación de anexos, instrucciones ocultas, URL y datos personales
  transversal/        auditoría, registros, observabilidad y resiliencia
  evaluacion/         corpus etiquetado, bancos de lectura y de campos, métricas y curva de umbral
  adaptadores/        implementaciones locales y de Google Cloud, SGDEA y Microsoft Graph
  servicio/           servicio HTTP: recepción, trabajos, avance en vivo y entregas
  app/                jobs P1 y P2, punto de entrada único y CLI
demo/                 demostración local (fuera de la imagen y del paquete)
docs/                 documentación, diagramas e imágenes
infra/bigquery/       esquema, migraciones y retención
infra/terraform/      infraestructura como código opcional (OpenTofu o Terraform)
muestras/             generador de solicitudes sintéticas
tests/                pruebas unitarias, de integración y de seguridad
```

## Datos de terceros

`radicacion/campos/catalogos/divipola.csv`: División Político-Administrativa de Colombia (DIVIPOLA), DANE, publicada en datos.gov.co bajo licencia CC BY-SA 4.0.

## IA con clave de la API de Gemini

Para usar la IA real sin proyecto de Google Cloud, definir en el entorno (o en un archivo `.env`, que no se sube al repositorio):

```bash
GEMINI_API_KEY=<clave>
RAD_PROVEEDOR_IA=gemini
RAD_MODELO_IA=gemini-3.5-flash
```

Con la clave, el análisis, la visión y los vectores usan la API de Gemini (vectores con `gemini-embedding-001`, 768 dimensiones). Sin clave, se usa Vertex AI con `RAD_PROYECTO_GCP`.

La presentación de volumetría y costos está en `docs/presentacion/analisis_rag_costos.html`; la demostración, en `demo/`.

