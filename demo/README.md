# Demostración de recepción y radicación

Herramienta local de pantallas para recorrer el flujo real sobre una bandeja de solicitudes: recepción, validación de seguridad, lectura con OCR, análisis con IA, validación de citas, nivel de confianza y decisión. No es un sandbox: con un buzón conectado trabaja sobre correos reales, y solo crea radicados reales cuando una persona enciende el interruptor [**Radicar**](#interruptores) y confirma cada caso. Sin buzón conectado se detiene antes de radicar. Las pantallas son las mismas de la pantalla de operación del servicio (`/operacion`, [`docs/servicio.md`](../docs/servicio.md#pantalla-de-operación)); esta herramienta corre en el equipo, sin claves y con sus propios interruptores.

## Arranque

Requiere el entorno del proyecto (Python 3.12 con las dependencias de `requirements/ci.txt`), Tesseract con los modelos de la imagen (`infra/tessdata.sh` y `TESSDATA_PREFIX`) y las fuentes DejaVu (`fonts-dejavu-core`), que usa el generador de páginas escaneadas.

```bash
RAD_AMBIENTE=local python -m demo            # http://localhost:8080 y abre el navegador
RAD_AMBIENTE=local python -m demo --sin-navegador --puerto 8090
```

| Opción | Variable | Por defecto |
|---|---|---|
| `--puerto` | `RAD_DEMO_PUERTO` | `8080` |
| `--host` | `RAD_DEMO_HOST` | `127.0.0.1`; solo admite el propio equipo (`127.0.0.1` o `localhost`): con otra dirección no arranca |
| `--sin-navegador` | — | Abre el navegador |
| `--casos CARPETA` | `RAD_DEMO_CASOS` | Casos ficticios |
| `--casos-si-existen` | — | Sin la carpeta no arranca; con esta opción usa los ficticios y lo avisa |
| `--trabajo CARPETA` | `RAD_DEMO_DIR`, solo con casos ficticios | `/tmp/radicacion-demo`, o `CARPETA/_demo_trabajo` con `--casos` |
| `--precalcular` | — | Apagado. Con `--casos`, procesa en segundo plano los que no tienen resultado |

La opción tiene prioridad sobre la variable. No arranca si `RAD_AMBIENTE` no es `local`, si otra demostración usa la misma carpeta de trabajo ni si la IA configurada está incompleta (el mensaje dice qué falta). Los datos de los casos ficticios se regeneran en cada arranque; los de una carpeta externa se conservan.

## Pantallas

El recorrido de un caso tiene los pasos **Lectura y análisis**, **Datos**, **Radicar** y **Comparación**. Los correos del buzón no tienen Comparación: no hay radicado con el cual comparar. Una reclasificación de PQRD tiene **Lectura y análisis**, **Datos** y **Propuesta** ([pestañas](#pestañas-de-la-bandeja)).

1. **Bandeja de entrada:** los correos y formularios recibidos, con remitente, asunto, adjuntos, estado (sin procesar, en proceso o procesado), lo que falta o queda por confirmar, y cuándo se procesó. Cada solicitud se abre, se procesa o se vuelve a procesar desde aquí.
2. **Lectura y análisis:** mientras se procesa, la lectura y el análisis en vivo (ver abajo). Al final, el correo, cada anexo con el texto leído de cada página, y la revisión de seguridad.
3. **Datos:** arriba, una franja con el trámite, quién envía, la persona afectada, cuántos datos están listos y los pendientes (al pulsar uno se va al dato). Debajo, dos columnas: el visor de documentos (correo, anexos y radicados anteriores en pestañas, con buscador) y los datos, cada uno con su origen y, si algo no cuadra, el motivo. Al pulsar un dato se abre su origen: el archivo y la página con el valor resaltado, la pestaña del registro de donde se trajo, o la frase de la que se entiende o se deduce.
4. **Radicar:** si el caso va a revisión de una persona o se puede radicar sin revisión, el estado de la radicación y el formulario «Datos para radicar», que la persona puede editar (ver abajo). En la ruta automática se puede abrir la solicitud exacta que recibiría el gestor documental, mientras no haya datos corregidos.
5. **Comparación:** con casos con `verdad.json`, lo propuesto frente a lo que se radicó: lo igual, lo distinto y lo que agregó la persona. Con casos ficticios, se simula que una persona confirma casi todo y corrige un dato, y la conciliación real del sistema mide el acierto por campo.

Los conteos de datos que faltan o están por confirmar son los mismos en todas las pantallas.

### Pestañas de la bandeja

Con casos de una carpeta externa (`--casos`) y la réplica de SGDEA configurada (`RAD_REPLICA_SGDEA_PROYECTO`), la bandeja suma a **Correos** las pestañas de la réplica de los flujos activos (`RAD_FLUJOS_ACTIVOS`): **Formulario web** con Medicina Laboral y **Reclasificaciones de PQRD pendientes** solo con `pqrd`. Cada una se carga por su cuenta: mientras consulta lo dice, y si el gestor documental tarda o no responde, muestra el aviso con **Reintentar** sin afectar a las demás.

| Pestaña | Qué muestra |
|---|---|
| **Correos** | Los correos del buzón o los casos guardados |
| **Reclasificaciones de PQRD pendientes** | Los radicados que PQRD pidió pasar a Medicina Laboral, con el número de PQRD y si están por aprobar en PQRD o por decidir en Medicina Laboral. Se consultan cada 5 minutos. Cada una se procesa como cualquier solicitud y su recorrido termina en **Propuesta**: aprobar o rechazar, con el motivo, lo que el análisis confirmó o corrigió del prellenado de PQRD, los radicados relacionados y el aviso «ya radicado por correo» si aplica. La decisión se toma en el gestor documental ([`docs/arquitectura.md`](../docs/arquitectura.md#reclasificaciones-de-pqrd)) |
| **Formulario web** | Los radicados del formulario web de los últimos `RAD_FORMULARIO_WEB_DIAS` días, con lo que les falta, los datos que no cuadran, los posibles repetidos del mismo afectado y los correos del buzón del mismo remitente o afectado (72 horas). Se consultan cada 5 minutos. Solo lectura: ya están radicados ([`docs/arquitectura.md`](../docs/arquitectura.md#formulario-web)) |

### Editar antes de radicar

En **Radicar**, cada dato del formulario se puede corregir: los campos que tienen código en el gestor documental, salvo el trámite y el tipo de solicitud. Los de lista cerrada (tipo de documento, género, tipo de remitente, evento, país, departamento, municipio) se eligen de una lista; el municipio se limita al departamento, y un tipo de documento que el gestor documental no acepta por este medio no se ofrece.

- El valor se valida al escribir con el mismo validador del campo (longitud, formato, dígito de verificación, fecha no futura, municipio del departamento, correo que sea de una persona): si no sirve, se muestra el motivo y no se guarda; si sirve pero queda por confirmar, se guarda con un aviso. Máximo 300 caracteres.
- Lo corregido queda marcado «Corregido» y prevalece sobre lo sugerido. Un valor vacío deja el dato vacío; **Volver a lo sugerido** lo deshace (escribir el mismo valor sugerido hace lo mismo).
- Las correcciones se guardan por correo en la carpeta de trabajo. Al radicar reemplazan lo sugerido (origen «persona», confianza 1,0) y, si hubo alguna, el área se asigna de nuevo con los datos corregidos.
- No se edita un correo ya radicado, en envío o por verificar, ni un caso del histórico.
- En la ruta de revisión, mientras falte un dato obligatorio el botón **Radicar** no aparece.

### Cerrar sin radicar

En la ruta de revisión, la persona decide sobre un correo que la IA propone como «no corresponde»: lo cierra sin radicar o, si decide radicarlo, elige el tipo de solicitud en **Radicar**. Cerrar es el botón principal en ese caso. Elige qué es (las categorías del catálogo `no_corresponde`, con la de la IA ya marcada) y confirma; el caso se cierra con la misma operación del producto ([`docs/arquitectura.md`](../docs/arquitectura.md#estados-del-caso)).

- No se envía nada al gestor documental, el caso no se puede radicar ni editar, y la bandeja lo muestra como «Cerrado sin radicar» con la categoría. Los datos, los porcentajes y el análisis siguen a la vista.
- No depende de ningún interruptor: no se enciende **Radicar** y el correo no se mueve solo; con **Mover correos** encendido, sigue el botón para moverlo a mano.
- Un correo que va solo, sin motivos de revisión, no se cierra desde aquí.

## Procesar y reprocesar

Nada se procesa hasta que se pide, salvo con **Proceso automático** o `--precalcular`.

- El resultado se guarda y se reutiliza al volver a abrir la solicitud, también después de reiniciar, mientras no cambien el código, el correo, el modo de la IA ni la verificación en registros públicos. Si la IA no respondió, se muestra pero no se guarda.
- **Reprocesar** lee y analiza todo otra vez, incluida la IA; el resultado anterior se conserva hasta que el nuevo termina bien.
- `--precalcular` procesa los casos de uno en uno y espera si hay menos de 3 GB de memoria libre.

**En vivo.** Mientras se procesa, la pantalla muestra lo que ocurre en ese momento, con su porcentaje: el mensaje, qué anexo se abre, la página que se está leyendo y su texto, qué busca y qué abre la IA, sus respuestas y los datos propuestos. No hay nada grabado ni simulado: son los mismos eventos del servicio (`radicacion/servicio`). Se puede salir y volver sin perder nada, y abrir otra página sin que la lectura la cambie.

**Ver cómo se analizó.** En un caso ya procesado, ese botón repasa lo que se guardó: cada página, lo que consultó la IA y los datos. No vuelve a leer ni llama a la IA.

**Porcentajes.** Se ven al terminar, al abrir un caso y en la bandeja:

| Porcentaje | Qué mide |
|---|---|
| Datos listos | Datos con valor y respaldo, sobre los que aplican al caso. Es el de la bandeja |
| Trámite y tipo de solicitud | La de la IA al clasificar, comparada con quién califica y con casos parecidos |
| Lectura | Promedio de las páginas de los anexos; el texto digital cuenta completo y lo que no se pudo leer, 0 |
| Seguridad del caso | La que se compara con el mínimo para radicar sin revisión. El contacto y la ubicación pesan una cuarta parte. Se calcula cuando no falta ningún dato |

Cada dato lleva además el suyo. El avance del proceso reparte 70 % a la lectura, 25 % a la IA y 5 % a la comprobación, y nunca retrocede.

**Un proceso por correo.** Pulsar varias veces, o desde varias pestañas, lleva siempre al mismo proceso, también si lo empezó el automático. El mismo correo en dos buzones, o entregado dos veces, se reconoce por su huella (identificador, remitente y fecha; sin identificador, su contenido): comparte el proceso y se radica una sola vez. Dos servidores no pueden abrir la misma carpeta de trabajo. Se atienden hasta tres casos a la vez y uno más en segundo plano, y reprocesar uno no afecta a los demás.

## Buzones reales

Requiere `--casos`. Con un buzón de Microsoft 365 configurado, la bandeja muestra sus correos en lugar de los casos guardados, que siguen a un clic. Puede haber varios a la vez; **Buzones** dice cuáles están conectados y cuál se está viendo.

- **El de la operación** entra con la clave de la aplicación: no pide código ni vence por falta de uso. **Desconectar** y **Conectar** lo pausan y lo reanudan, y no se puede quitar.
- **Agregar buzón** da un código; la persona entra con esa cuenta en la página de Microsoft, y la demostración nunca ve la contraseña. Solo se pide leer (`Mail.Read`). **Renovar permiso** y **Conectar** piden un código nuevo para la misma cuenta; **Desconectar** borra el permiso y conserva el buzón en la lista; **Quitar** lo saca de la lista. Los correos ya procesados se conservan. Los permisos quedan en `~/.config/radicacion/buzones/`, legibles solo por el usuario del equipo.
- **Completo:** se trae toda la carpeta elegida, sin tope, y cada 10 segundos lo nuevo, lo que cambió y lo que salió. La pantalla muestra de a 50, con el total a la vista, y la búsqueda es sobre todos.
- El correo se descarga al procesarlo y queda en la carpeta de trabajo.

| Variable | Qué es |
|---|---|
| `RAD_BUZON_ORGANIZACION` | Identificador de la organización en Microsoft |
| `RAD_BUZON_PRINCIPAL` | Dirección del buzón de la operación |
| `RAD_BUZON_APLICACION_CLAVE` | Aplicación que entra a ese buzón con su clave (permisos de aplicación `Mail.Read` y, para mover, `Mail.ReadWrite`) |
| `RAD_BUZON_CLAVE_ARCHIVO` | Archivo con esa clave, legible solo por el usuario del equipo |
| `RAD_BUZON_APLICACIONES` | Aplicaciones para entrar con código, separadas por comas; `aplicacion@organizacion` si es de otra. **Probar otra forma de ingreso** pasa a la siguiente |
| `RAD_SGDEA_*` | Conexión al gestor documental ([configuración](../docs/configuracion.md)); sin ella, **Radicar** no se puede encender |

## Interruptores

Arriba, en todas las pantallas. Los tres arrancan apagados cada vez que se inicia la demostración, y cada cambio queda anotado en `interruptores.jsonl`. **Proceso automático** y **Mover correos** exigen un buzón conectado; **Radicar**, la conexión al gestor documental; **Mover correos**, además, haber elegido la carpeta de destino.

| Interruptor | Apagado | Encendido |
|---|---|---|
| **Proceso automático** | Cada correo espera a que una persona pulse **Procesar** | Cada correo que llega a la bandeja de entrada del buzón de la operación se lee y pasa a la IA, de a uno y sin importar qué carpeta se esté viendo. Al encenderlo se elige si empieza desde ese momento o incluye los de hoy sin procesar |
| **Radicar** | No sale nada hacia el gestor documental | El botón **Radicar** de cada correo carga sus anexos en el gestor documental y crea un radicado real, previa confirmación. Mientras se cargan los anexos solo salen esa carga y su confirmación |
| **Mover correos** | El buzón no se toca | Al radicar, el correo pasa a la carpeta elegida; también se puede mover desde cada caso y devolver a su carpeta |

- El bloqueo está en la salida, no en el botón: se consulta en el instante de cada envío. Apagarlo frena lo que no haya salido; un radicado ya creado sí termina de recibir sus anexos, para no quedar a medias.
- **Proceso automático** deja el caso listo para revisar; no radica ni mueve. La lectura no gasta IA: al apagarlo, el correo que se esté leyendo se detiene antes de llegar a ella. El que una persona haya pedido sigue. Si la IA no responde, hace una pausa y reintenta; después de tres intentos el correo queda señalado para que una persona lo reintente.
- Cada caso lo radica una persona. Encender el interruptor no radica nada por sí solo.
- Un correo se radica una sola vez, aunque se pulse varias veces, se reprocese o se reinicie. Si el envío queda sin respuesta, el caso pasa a **por verificar** y no se repite hasta que la persona busque el radicado en el gestor documental y confirme con **Ya lo busqué y no está**.
- Si un radicado queda con anexos por subir (sin confirmar, o que llegaron después en otra copia del correo), **Subir anexos** los carga al mismo radicado; con «Radicar» apagado, no sale nada.
- Los casos guardados son del histórico: nunca se radican. Solo se mueven correos del buzón de la operación.

## Qué es real y qué no

| Pieza | En la demostración |
|---|---|
| Recepción, seguridad, lectura, OCR, fragmentación, extracción, validación, confianza, reglas de asignación y armado del formulario | Código del producto (`ProcesadorRecepcion`, `CorridaP2.analizar`) con los adaptadores locales |
| Radicación | Casos ficticios: `RadicacionDemostracion`, donde el adaptador real de SGDEA arma la solicitud y un transporte local la registra y la detiene; nunca abre una conexión. Correos del buzón con **Radicar** encendido: el mismo adaptador sale al gestor documental (`radicacion_real.py`) |
| Fuente institucional | Adaptador local del producto con los datos ficticios de `datos/institucional.yaml` |
| Firma digital | Verificación real de P1; la firma y su autoridad certificadora son de demostración y se configuran como raíz de confianza |
| Formulario del radicador | Bandeja local del producto; la pantalla es una propuesta, no SGDEA |
| Radicado final y conciliación | El radicador se simula; la conciliación es la del producto |

## IA

Por defecto usa la IA simulada del producto, y la pantalla lo indica («IA apagada (prueba)»). La IA real corre en Vertex AI con la identidad de la máquina (las credenciales por defecto de la aplicación, sin claves de API): se activa con `RAD_PROVEEDOR_IA=gemini`, `RAD_PROYECTO_GCP` y `RAD_REGION_GCP`, con el extra `gcp` instalado ([`docs/configuracion.md`](../docs/configuracion.md#ia-en-vertex-ai)); la pantalla indica entonces «IA activa». Con un proveedor desconocido, sin proyecto o sin biblioteca, la demostración no arranca y dice qué falta. Si la IA falla al analizar una solicitud, el paso de la IA muestra la causa.

## Casos de una carpeta externa

- `--casos CARPETA` (o `RAD_DEMO_CASOS`) reemplaza la bandeja ficticia por los casos de esa carpeta: cada subcarpeta con un `mensaje.eml` es un caso; las que empiezan por `_` o `.` se ignoran. Con `--casos-si-existen`, si la carpeta no existe se usan los casos ficticios y la pantalla lo avisa.
- Si el caso trae `verdad.json` (`{campo: valor}` con los nombres de campo del producto), la pantalla de comparación compara lo sugerido contra ese valor.
- Los resultados se guardan en `CARPETA/_demo_trabajo` (u otra carpeta con `--trabajo`), junto a los casos y fuera del repositorio; al volver a arrancar no se reprocesa lo que no cambió. Para recalcular una solicitud, se usa «Reprocesar»; para todas, se borra esa carpeta. Dos demostraciones con la misma carpeta de casos y distinta configuración (por ejemplo, con y sin verificación en registros públicos) usan cada una su `--trabajo`.
- Con casos externos, la IA real exige además `RAD_DEMO_IA_DATOS_REALES=si`; sin esa variable se usa la simulada y un aviso en la pantalla dice que los resultados son de prueba.
- `RAD_DEMO_FUENTE` indica el archivo de una fuente institucional local (JSON o YAML, con la forma de [`docs/operacion.md`](../docs/operacion.md#fuente-institucional-local)), fuera del repositorio. La fuente no trae los registros cuyo único origen es el mismo caso.

## Verificación en registros públicos

Con `RAD_VERIFICACION_EXTERNA=si` (o `true`), el análisis consulta los registros públicos cuando la fuente institucional no confirmó a la persona o la empresa, como en el producto ([configuración de la verificación externa](../docs/configuracion.md#variables-de-entorno)). Con los casos ficticios se consultan los registros simulados del producto; con casos de una carpeta externa, los reales: ADRES y, de respaldo, la Registraduría para personas, y los datos abiertos de cámaras de comercio para empresas (`RAD_VERIFICACION_FUENTES_PERSONAS` y `RAD_VERIFICACION_FUENTES_EMPRESAS` los cambian). Las respuestas se guardan en la carpeta de trabajo (`verificaciones.db`) y se reutilizan mientras estén vigentes.

En pantalla:
- **Lectura y análisis:** el paso «Verificación en registros públicos», con cada consulta (de quién, persona o empresa, y en qué registro), su resultado (confirmada, el nombre no coincide, no registrada, cédula cancelada por fallecimiento, la fuente no respondió) y cuánto tardó. Si no hizo falta consultar, una línea discreta dice por qué.
- **Datos y Radicar:** junto al nombre o la razón social, la marca «Confirmado en registro público (fuente)»; los datos tomados del registro llevan el origen «Registro público», y las validaciones y motivos de revisión lo explican.

La pantalla solo muestra códigos traducidos: nunca el documento consultado ni la respuesta del registro.

## Pruebas

```bash
python -m pytest demo/pruebas -q
```

Corren en Linux con Tesseract, siempre con la IA simulada y los registros públicos simulados, y sin abrir conexiones de red.

## Datos y licencias

Los nombres, documentos, correos y números de los casos ficticios no corresponden a personas reales. La marca está en `radicacion/pantalla/static/marca/`; la fuente Poppins (`radicacion/pantalla/static/fuentes/`) se distribuye bajo la SIL Open Font License 1.1.
