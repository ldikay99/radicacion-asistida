# Demostración de recepción y radicación

Pantallas que muestran el flujo real sobre una bandeja de solicitudes ficticias. El flujo cubre recepción, validación de seguridad, lectura con OCR, análisis con IA, validación de citas, nivel de confianza y decisión. Se detiene justo antes de radicar: **nunca envía nada a SGDEA**.

## Arranque

Requiere el entorno del proyecto (Python 3.12 con las dependencias de `requirements/ci.txt`), Tesseract con español y las fuentes DejaVu (`fonts-dejavu-core`), que usa el generador de páginas escaneadas.

```bash
RAD_AMBIENTE=local python -m demo            # http://localhost:8080 y abre el navegador
RAD_AMBIENTE=local python -m demo --sin-navegador --puerto 8090
```

El puerto también se puede fijar con la variable `RAD_DEMO_PUERTO` (por defecto, 8080); `--puerto` tiene prioridad. La demostración se niega a arrancar si `RAD_AMBIENTE` no es `local`. Los datos de trabajo (bandeja generada, bases y páginas) quedan en `/tmp/radicacion-demo` o en la carpeta que indique `RAD_DEMO_DIR`, y se regeneran en cada arranque.

## Pantallas

1. **Bandeja de entrada:** los correos y formularios recibidos, con remitente, asunto, adjuntos, estado (sin procesar, en proceso o procesado), lo que falta o queda por confirmar, y cuándo se procesó. Cada solicitud se abre, se procesa o se vuelve a procesar desde aquí.
2. **Lectura y análisis:** mientras se procesa, la lectura y el análisis en vivo (ver abajo). Al final, el correo, cada anexo con el texto leído de cada página, y la revisión de seguridad.
3. **Datos:** arriba, una franja con el trámite, quién envía, la persona afectada, cuántos datos están listos y los pendientes (al pulsar uno se va al dato). Debajo, dos columnas: el visor de documentos (correo, anexos y radicados anteriores en pestañas, con buscador) y los datos, cada uno con su origen y, si algo no cuadra, el motivo. Al pulsar un dato se abre su origen (`presentacion.respaldo`): el archivo y la página con el valor resaltado, la pestaña del registro de donde se trajo, o la frase de la que se entiende o se deduce.
4. **Recomendación:** si va a revisión de una persona o se puede radicar sin revisión, con el formulario prellenado. En la radicación automática se muestra la solicitud exacta que recibiría el gestor documental.
5. **Comparación:** con casos reales, lo propuesto frente a lo que se radicó: lo igual, lo distinto y lo que agregó la persona. Con casos ficticios, se simula que una persona confirma casi todo y corrige un dato (`casos.CORRECCIONES`), y la conciliación real del sistema mide el acierto por campo.

Los conteos de datos que faltan o están por confirmar salen de un solo lugar (`presentacion.py`) y son los mismos en todas las pantallas. Ese módulo se aplica al servir y no cambia la huella de los resultados guardados.

## Procesar y reprocesar

Nada se procesa hasta que se pide, salvo con el interruptor **Proceso automático** encendido. El resultado se guarda y se reutiliza al volver a abrir la solicitud, también después de reiniciar, mientras no cambien el código ni el correo. **Reprocesar** lee y analiza todo otra vez, incluida la IA; el resultado anterior se conserva hasta que el nuevo termina bien. `--precalcular` procesa toda la bandeja en segundo plano al arrancar.

**En vivo.** Mientras se procesa, la pantalla muestra lo que ocurre en ese momento, con su porcentaje: el mensaje, qué anexo se abre, la página que se está leyendo y su texto, qué busca y qué abre la IA, sus respuestas y los datos propuestos. No hay nada grabado ni simulado: son los mismos eventos del servicio (`radicacion/servicio`). Se puede salir y volver sin perder nada, y abrir otra página sin que la lectura la cambie.

**Cómo se analizó.** En un caso ya procesado, ese botón repasa lo que se guardó: cada página, lo que consultó la IA y los datos. No vuelve a leer ni llama a la IA.

**Porcentajes.** Se ven al terminar, al abrir un caso y en la bandeja (`presentacion.porcentajes`):

| Porcentaje | Qué mide |
|---|---|
| Datos listos | Datos con valor y respaldo, sobre los que aplican al caso. Es el de la bandeja |
| Confianza en el trámite | La de la IA al clasificar |
| Calidad de la lectura | Promedio de las páginas con texto; el texto digital cuenta completo |
| Confianza del caso | La que se compara con el mínimo para radicar sin revisión. Se calcula cuando no falta ningún dato |

Cada dato lleva además el suyo. El avance del proceso reparte 70 % a la lectura, 25 % a la IA y 5 % a la comprobación, y nunca retrocede.

**Un proceso por correo.** Pulsar varias veces, o desde varias pestañas, lleva siempre al mismo proceso, también si lo empezó el automático. El mismo correo en dos buzones, o entregado dos veces, se reconoce por su huella (identificador, remitente y fecha): comparte el proceso y se radica una sola vez. Dos servidores no pueden abrir la misma carpeta de trabajo. Se atienden hasta tres casos a la vez, y reprocesar uno no afecta a los demás.

## Buzones reales

Con un buzón de Microsoft 365 configurado, la bandeja muestra sus correos en lugar de los casos guardados, que siguen a un clic. Puede haber varios a la vez; **Buzones** dice cuáles están conectados y cuál se está viendo.

- **El de la operación** entra con la clave de la aplicación: no pide código ni vence por falta de uso.
- **Agregar buzón** da un código; la persona entra con esa cuenta en la página de Microsoft, y la demostración nunca ve la contraseña. Solo se pide leer (`Mail.Read`). **Renovar permiso** y **Conectar** piden un código nuevo para la misma cuenta; **Desconectar** borra el permiso y conserva el buzón en la lista; **Quitar** borra todo.
- **Completo:** se trae toda la carpeta elegida, sin tope, y cada 10 segundos lo nuevo, lo que cambió y lo que salió. La pantalla muestra de a 50, con el total a la vista, y la búsqueda es sobre todos.
- El correo se descarga al procesarlo y queda en la carpeta de trabajo.

## Interruptores

Arriba, en todas las pantallas. Los tres arrancan apagados cada vez que se inicia la demostración, y cada cambio queda anotado en `interruptores.jsonl`.

| Interruptor | Apagado | Encendido |
|---|---|---|
| **Proceso automático** | Cada correo espera a que una persona pulse **Procesar** | Cada correo que llega a la bandeja de entrada del buzón de la operación se lee y pasa a la IA, de a uno y sin importar qué carpeta se esté viendo. Al encenderlo se elige si empieza desde ese momento o incluye los de hoy sin procesar |
| **Radicar** | Se arma la radicación y no sale nada | El botón **Radicar** de cada correo crea un radicado real, previa confirmación |
| **Mover correos** | El buzón no se toca | Al radicar, el correo pasa a la carpeta elegida; también se puede mover desde cada caso y devolver a su carpeta |

- El bloqueo está en la salida, no en el botón: se consulta en el instante de cada envío. Apagarlo frena lo que no haya salido; un radicado ya creado sí termina de recibir sus anexos, para no quedar a medias.
- **Proceso automático** deja el caso listo para revisar; no radica ni mueve. La lectura no gasta IA: al apagarlo, el correo que se esté leyendo se detiene antes de llegar a ella. El que una persona haya pedido sigue. Si la IA no responde, hace una pausa y reintenta; después de tres intentos el correo queda señalado para que una persona lo reintente.
- Cada caso lo radica una persona. Encender el interruptor no radica nada por sí solo.
- Un correo se radica una sola vez, aunque se pulse varias veces, se reprocese o se reinicie. Si el envío queda sin respuesta, el caso pasa a **por verificar** y no se repite hasta que la persona confirme que no quedó radicado.
- Los casos guardados son del histórico: nunca se radican. Solo se mueven correos del buzón de la operación.

| Variable | Qué es |
|---|---|
| `RAD_BUZON_ORGANIZACION` | Identificador de la organización en Microsoft |
| `RAD_BUZON_PRINCIPAL` | Dirección del buzón de la operación |
| `RAD_BUZON_APLICACION_CLAVE` | Aplicación que entra a ese buzón con su clave (permisos de aplicación `Mail.Read` y, para mover, `Mail.ReadWrite`) |
| `RAD_BUZON_CLAVE_ARCHIVO` | Archivo con esa clave, legible solo por el usuario del equipo |
| `RAD_BUZON_APLICACIONES` | Aplicaciones para entrar con código, separadas por comas; `aplicacion@organizacion` si es de otra. **Probar otra forma de ingreso** pasa a la siguiente |
| `RAD_SGDEA_*` | Conexión al gestor documental ([configuración](../docs/configuracion.md)); sin ella, **Radicar** no se puede encender |

Requiere `--casos`. Los permisos quedan en `~/.config/radicacion/buzones/`, legibles solo por el usuario del equipo.

## Qué es real y qué no

| Pieza | En la demostración |
|---|---|
| Recepción, seguridad, lectura, OCR, fragmentación, extracción, validación, confianza, reglas de asignación y armado del formulario | Código del producto (`job_p1`, `CorridaP2.analizar`) con los adaptadores locales |
| Radicación | `RadicacionDemostracion`: el adaptador real de SGDEA arma la solicitud y un transporte local la registra y la detiene; nunca abre una conexión. Con **Radicar** encendido, los correos del buzón salen por el mismo adaptador (`radicacion_real.py`) |
| Fuente institucional | Adaptador local del producto con los datos ficticios de `datos/institucional.yaml` |
| Firma digital | Verificación real de P1; la firma y su autoridad certificadora son de demostración y se configuran como raíz de confianza |
| Formulario del radicador | Bandeja local del producto; la pantalla es una propuesta, no SGDEA |
| Radicado final y conciliación | El radicador se simula; la conciliación es la del producto |

## IA

Por defecto usa la IA simulada del producto, y la pantalla lo indica ("IA apagada: respuestas de prueba"). La IA real se activa con `RAD_PROVEEDOR_IA=gemini` y `GEMINI_API_KEY` (con `RAD_MODELO_IA=gemini-3.5-flash`) o `RAD_PROYECTO_GCP` (Vertex AI), descritas en `docs/configuracion.md`; la pantalla indica entonces "IA activa".

## Guion para presentar (unos 15 minutos)

| Paso | Caso | Qué mostrar | Mensaje |
|---|---|---|---|
| 1 | Bandeja | Los seis mensajes, con canal, remitente y anexos | Llegan tal como se envían: correos, formularios, escaneos y fotos |
| 2 | Remisión con firma digital | **Lectura y análisis:** seguridad del anexo y firma válida. **Datos:** cada dato con su cita. **Recomendación:** confianza contra el umbral y la solicitud exacta para SGDEA | Cuando la evidencia alcanza, se radica sola en el área que dicen las reglas. Aquí se detiene antes de enviar |
| 3 | Dictamen escaneado | La página inclinada y de baja calidad, cómo se leyó y la cita resaltada sobre la imagen | El sistema lee escaneos malos y muestra de dónde sacó cada dato |
| 4 | Foto de celular | La hoja enderezada a pesar de la perspectiva y la sombra | Una foto también sirve |
| 5 | Consulta poco clara | **Recomendación:** "Faltan N datos obligatorios" y el formulario del radicador prellenado | Lo que no está claro no se adivina: llega a una persona con lo que falta señalado |
| 6 | PDF con instrucción oculta | **Lectura y análisis:** el texto oculto detectado. **Recomendación:** revisión humana por riesgo | Si alguien intenta engañar al sistema, se detecta y no se radica solo |
| 7 | Formulario web | **Comparación:** el radicador corrige un dato y la conciliación mide el acierto por campo | Cada corrección humana queda medida por campo |

Preguntas frecuentes en la presentación:
- **¿La IA inventa datos?** No puede: cada dato debe citar el texto literal de la propia solicitud, y la cita se verifica. Sin cita, el dato no entra.
- **¿Qué pasa si se equivoca?** Si el caso no alcanza el umbral, o un dato no cuadra con SGDEA, va al radicador. El umbral lo define el negocio.
- **¿Se puede radicar dos veces?** No: una radicación cuya respuesta no llegó no se reenvía. Si no se puede confirmar, el caso pasa al radicador con la advertencia de posible duplicado ([radicación sin duplicados](../docs/arquitectura.md#radicación-sin-duplicados)).

## Casos de una carpeta externa

- `--casos CARPETA` (o `RAD_DEMO_CASOS`) reemplaza la bandeja ficticia por los casos de esa carpeta: cada subcarpeta con un `mensaje.eml` es un caso; las que empiezan por `_` se ignoran. Con `--casos-si-existen`, si la carpeta no existe se usan los casos ficticios y la pantalla lo avisa.
- Si el caso trae `verdad.json` (`{campo: valor}` con los nombres de campo del producto), la pantalla de comparación compara lo sugerido contra ese valor.
- Los resultados se guardan en `CARPETA/_demo_trabajo` (u otra carpeta con `--trabajo`), junto a los casos y fuera del repositorio; al volver a arrancar no se reprocesa lo que no cambió. Para recalcular una solicitud, se usa "Reprocesar"; para todas, se borra esa carpeta. Dos demostraciones con la misma carpeta de casos y distinta configuración (por ejemplo, con y sin verificación en registros públicos) usan cada una su `--trabajo`.
- Con casos externos, la IA real exige además `RAD_DEMO_IA_DATOS_REALES=si`; sin esa variable se usa la simulada.
- `RAD_DEMO_FUENTE` indica el archivo de una fuente institucional local (JSON o YAML, con la forma de [`docs/operacion.md`](../docs/operacion.md#fuente-institucional-local)), fuera del repositorio. La fuente no trae los registros cuyo único origen es el mismo caso.

## Verificación en registros públicos

Con `RAD_VERIFICACION_EXTERNA=si` (o `true`), el análisis consulta los registros públicos cuando la fuente institucional no confirmó a la persona o la empresa, como en el producto ([configuración de la verificación externa](../docs/configuracion.md#p2--verificación-externa)). Con los casos ficticios se consultan los registros simulados del producto; con casos de una carpeta externa, los reales: ADRES y, de respaldo, la Registraduría para personas, y los datos abiertos de cámaras de comercio para empresas (`RAD_VERIFICACION_FUENTES_PERSONAS` y `RAD_VERIFICACION_FUENTES_EMPRESAS` los cambian). Los registros que presentan captcha necesitan su clave en `TWOCAPTCHA_API_KEY`. Las respuestas se guardan en la carpeta de trabajo (`verificaciones.db`) y se reutilizan mientras estén vigentes.

En pantalla:
- **Lectura y análisis:** el paso "Verificación en registros públicos", con cada consulta (de quién, persona o empresa, y en qué registro), su resultado (confirmada, el nombre no coincide, no registrada, cédula cancelada por fallecimiento, la fuente no respondió) y cuánto tardó. Si no hizo falta consultar, una línea discreta dice por qué.
- **Datos y recomendación:** junto al nombre o la razón social, la marca "Confirmado en registro público (fuente)"; los datos tomados del registro llevan el origen "Registro público", y las validaciones y motivos de revisión lo explican.

La pantalla solo muestra códigos traducidos: nunca el documento consultado ni la respuesta del registro.

## Pruebas

```bash
python -m pytest demo/pruebas -q
```

Corren en Linux con Tesseract y siempre con la IA simulada y los registros públicos simulados. Verifican el candado de ambiente, que la radicación no abre conexiones de red, que cada caso de la bandeja termina sin errores, que las citas mostradas existen en el texto leído, cómo se muestra la verificación en registros públicos (sin documentos ni nombres) y que el servidor responde.

## Datos y licencias

Todos los nombres, documentos, correos y números son ficticios. Los colores, la tipografía y el logo corresponden a la identidad visual pública de la entidad. La marca está en `static/marca/`: isotipo, logotipo e imagotipo en naranja y en blanco, los iconos de la pestaña y de la aplicación, y el banner; todos salen del mismo logo vectorial. La fuente Poppins (`static/fuentes/`) se distribuye bajo la SIL Open Font License 1.1.
