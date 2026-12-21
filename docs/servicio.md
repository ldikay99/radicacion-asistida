# Servicio

El mismo proceso de lectura y análisis, disponible para otros sistemas: reciben una solicitud por HTTP, la siguen en vivo y obtienen la propuesta de radicación. **El servicio no radica**: entrega la propuesta, y quien la recibe decide.

```bash
RAD_AMBIENTE=local RAD_JOB=servicio python -m radicacion.app.ejecutar     # o python -m radicacion.servicio
```

Escucha en el puerto de `PORT` (por defecto, 8080). Sin claves configuradas solo atiende al propio equipo (`127.0.0.1`); fuera de `RAD_AMBIENTE=local` no arranca sin ellas. Con `RAD_AMBIENTE=local`, la descripción interactiva de la API queda en `/docs`. Configuración (claves, destinos, registro, retención) en [`configuracion.md`](configuracion.md).

## Operaciones

Todas llevan `Authorization: Bearer <clave>` (la clave se compara por su sha256 con `RAD_SERVICIO_CLAVES`), y cada sistema solo ve sus propias solicitudes. Una solicitud o trabajo de otro sistema responde `404`.

| Operación | Para qué | Entrada | Salida |
|---|---|---|---|
| `POST /v1/solicitudes` | Recibir una solicitud y ponerla en turno | `multipart/form-data` ([Recibir](#recibir)) y `Idempotency-Key` opcional | `202` con el estado del trabajo y `nuevo` |
| `GET /v1/solicitudes/{id}` | Estado del último trabajo de la solicitud | | Estado del trabajo |
| `GET /v1/solicitudes/{id}/resultado` | Última propuesta terminada, aunque haya un reproceso en curso | | `trabajo`, `solicitud`, `estado`, `error` y `resultado` |
| `POST /v1/solicitudes/{id}/reprocesar` | Volver a leer y analizar | JSON `{"despues_de": "<último trabajo conocido>"}` (obligatorio) | `202` o `200` con el estado y `nuevo` |
| `GET /v1/trabajos/{id}` | Estado de un trabajo | | Estado del trabajo |
| `GET /v1/trabajos/{id}/eventos` | Avance en vivo | `Last-Event-ID` opcional | Server-Sent Events |
| `POST /v1/trabajos/{id}/cancelar` | Detener un trabajo | | `200` con el estado |
| `GET /salud` | Disponibilidad (sin clave; consulta el registro de trabajos) | | `{"estado": "disponible"}` |

### Recibir

`POST /v1/solicitudes` acepta `multipart/form-data`:

| Parte | Contenido |
|---|---|
| `mensaje` | El correo completo (`.eml`), con sus anexos |
| `datos` y `anexos` | Cuando no es un correo: JSON con `canal`, `remitente`, `asunto`, `cuerpo`, `campos` y `recibido_en`, y los archivos |
| `destino` | Opcional. Nombre del destino al que se envía el resultado |
| `prioridad` | `persona` (por defecto) o `fondo`, para cargas masivas que no deben demorar a quien está esperando |

El encabezado `Idempotency-Key` lleva el identificador de la solicitud en el sistema que la envía. Sin él, la solicitud se identifica por su contenido.

```bash
curl -H "Authorization: Bearer $CLAVE" -H "Idempotency-Key: correo-8841" \
     -F "mensaje=@solicitud.eml" -F destino=gestor https://servicio.example/v1/solicitudes
```

Límites: `remitente` 320 caracteres, `asunto` 1.000, `cuerpo` 2.000.000, `campos` 200 entradas e `Idempotency-Key` 255. `canal` es `correo`, `formulario_web`, `ventanilla` u `otro` (por defecto), y `recibido_en` lleva zona horaria. Los anexos de un correo van dentro de `mensaje`.

### Respuestas

Las operaciones sobre un trabajo devuelven su estado:

| Campo | Contenido |
|---|---|
| `trabajo`, `solicitud` | Identificadores (`tra_…`, `sol_…`) |
| `estado` | Ver la tabla de estados |
| `antes` | Trabajos que van antes en el turno |
| `intentos` | Veces que se ha tomado |
| `creado_en`, `iniciado_en`, `terminado_en` | Segundos desde 1970 |
| `error` | Motivo, si falló |
| `entrega` | `pendiente`, `entregada` o `agotada`, si se pidió un destino |
| `nuevo` | Solo al recibir o reprocesar: `false` si ya existía un trabajo para ese contenido |

| Estado | Significado |
|---|---|
| `en_turno` | Espera ser tomado |
| `en_proceso` | Se está leyendo y analizando |
| `terminado` | Hay propuesta |
| `fallido` | No se pudo procesar |
| `cancelado` | Se detuvo con `cancelar` |
| `reemplazado` | Llegó el mismo identificador con otro contenido |

| Código | Cuándo |
|---|---|
| `202` | El trabajo está en turno o en proceso. `Location` lleva `/v1/trabajos/{id}` |
| `200` | Consultas, `cancelar`, y recibir o reprocesar algo que ya había cerrado |
| `401` | Clave ausente o inválida |
| `404` | No existe, es de otro sistema o, en `/resultado`, todavía no hay propuesta |
| `413` | La petición supera `RAD_TAMANO_MAXIMO_TOTAL_MB` (con el tamaño declarado o al leerla) |
| `408` | El cuerpo de la petición llegó demasiado despacio (más de 30 s sin datos o más de 300 s en total) |
| `429` | El sistema superó su cupo por minuto (300 envíos, 3.000 consultas) o sus 20 seguimientos abiertos; `Retry-After` dice cuándo reintentar |
| `422` | Entrada inválida: sin `mensaje` ni `datos`, con ambos, anexos sueltos junto a `mensaje`, campos desconocidos, `prioridad` distinta de `persona` o `fondo`, `Idempotency-Key` de más de 255 caracteres, reproceso sin `despues_de`, destino sin configurar o más de `RAD_MAX_ANEXOS` anexos. La respuesta dice el campo y el motivo, nunca el valor enviado |
| `500` | Falla inesperada: `{"detail": "error interno"}`, sin más datos |

`/resultado` devuelve `trabajo`, `solicitud`, `estado`, `error` y `resultado`, con esta propuesta:

| Campos | Contenido |
|---|---|
| `solicitud_id`, `referencia`, `canal`, `recibido_en`, `asunto` | La solicitud |
| `tipo_gestion`, `subtipo` | Clasificación: valor y nombre |
| `campos` | Cada dato con su valor, confianza y evidencia |
| `confianza_ia`, `confianza_ajustada`, `sugerencia_ia` | Confianza del caso y si la IA respondió |
| `decision`, `motivos_revision` | `automatica` o `revision`, y por qué |
| `datos_pendientes`, `observaciones` | Lo que falta o se ajustó |
| `anexos`, `documentos_en_espera` | Anexos con su estado de lectura, y los que impiden completar el caso |

## Un proceso por solicitud

Pedir lo mismo varias veces nunca lanza el proceso más de una vez:

| Situación | Respuesta |
|---|---|
| Ya está en turno o en proceso | El mismo trabajo, con `nuevo: false` |
| Ya cerró: terminado, fallido o cancelado | Ese trabajo, con `nuevo: false`. Para repetirlo se usa `reprocesar` |
| Mismo `Idempotency-Key` con otro contenido | El trabajo activo queda `reemplazado` y se crea uno con el contenido nuevo |
| Reprocesar | El trabajo activo, si lo hay. Si no, uno nuevo, solo cuando `despues_de` es el último trabajo; si ya hay uno posterior, ese |

Cada trabajo se toma con una marca única que se renueva mientras se procesa. Si el proceso se cae, la marca vence y otro lo retoma; el que la perdió no puede escribir avance ni publicar resultado. Al apagar el servicio, lo que estaba en curso vuelve al turno y se retoma al encender. Cada corrida trabaja en su propia carpeta, así que un reproceso no toca los demás casos ni el resultado anterior, que sigue disponible hasta que el nuevo termina bien.

## Avance en vivo

`GET /v1/trabajos/{id}/eventos` responde con Server-Sent Events, uno por cada cosa que ocurre y en el momento en que ocurre. Cada evento lleva `momento` y un `id`, que se envía como `Last-Event-ID` para retomar después de un corte. Sin novedades, cada 15 segundos llega una señal de vida.

| Evento | Cuándo |
|---|---|
| `inicio` | Empieza el proceso |
| `anexo` | Se abre un anexo: nombre y páginas |
| `leyendo` | Empieza una página que se lee como imagen |
| `pagina` | Se leyó el mensaje (`documento: "cuerpo"`, sin página) o una página: texto, calidad y si fue como imagen |
| `ia_pregunta`, `ia_respuesta` | Consulta a la IA y su respuesta |
| `ia_reintento` | La llamada a la IA falló y se repite |
| `ia_busca`, `ia_lee` | La IA busca un texto o abre una página |
| `consulta` | Consulta a un registro público |
| `datos` | Datos propuestos, con su confianza y la página de donde salen |
| `paso` | Decisión registrada en la auditoría |
| `fin` | Terminó; lleva el estado del trabajo |

## Enviar

Con `destino`, el resultado se envía por `POST` a la dirección configurada con ese nombre en `RAD_SERVICIO_DESTINOS`. Quien llama solo indica el nombre, nunca una dirección. El cuerpo es el mismo de `GET /v1/solicitudes/{id}/resultado`.

| Encabezado | Contenido |
|---|---|
| `X-Radicacion-Entrega` | Identificador del trabajo. Se repite en los reintentos: sirve para descartar duplicados |
| `X-Radicacion-Momento` | Segundos desde 1970 al enviar |
| `X-Radicacion-Firma` | `sha256=` y el HMAC-SHA256 de `<momento>.<cuerpo>` con la llave compartida |

Se entrega cuando el trabajo termina o falla, no cuando se cancela. Cada envío espera 20 segundos. Si la respuesta no es 2xx se repite a los 15 segundos, y la espera se duplica hasta una hora. Tras 12 intentos la entrega queda `agotada`, con la alerta `RAD-SERVICIO-ENTREGA-AGOTADA`, y el resultado sigue disponible para consulta.

## Datos y retención

Las solicitudes, el avance y los resultados contienen datos personales. Cada hora se borran los trabajos que cerraron hace más de `RAD_SERVICIO_RETENCION_DIAS` días, con su avance y su resultado, y las solicitudes de esa antigüedad que ya no tienen trabajos. Nunca se borra un trabajo activo.

Dónde quedan depende de `RAD_SERVICIO_REGISTRO`:

| | `sqlite` | `firestore` |
|---|---|---|
| Turnos, tomas, avance, solicitudes y entregas | `RAD_DIR_DATOS/servicio/trabajos.db` | Firestore, colecciones `servicio_*` |
| Contenido y resultados | `RAD_DIR_DATOS/servicio/archivos` | `RAD_SERVICIO_BUCKET` en Cloud Storage |
| Instancias | Una; varios procesos del mismo equipo pueden compartirlo | Las que se necesiten |
| Si la instancia se pierde | Se pierde lo guardado | Otra instancia retoma lo que estaba en curso |

Con Firestore, cada cambio se escribe solo si el documento sigue como se leyó: ante pedidos simultáneos gana uno y los demás devuelven ese mismo trabajo. Cualquier instancia muestra el avance y el resultado de las demás.

Al apagar una instancia, lo que tenía en curso vuelve al turno y no se publica nada incompleto. Si se cae sin avisar, otra lo retoma cuando vence la marca, a los 60 segundos. Tras 3 tomas sin cerrar, el trabajo queda `fallido` con `intentos_agotados`.

### Archivos

En disco, dentro de `RAD_DIR_DATOS/servicio/archivos/`; en Cloud Storage, con la misma ruta como nombre del objeto.

| Ruta | Contenido |
|---|---|
| `entradas/{solicitud}/{huella}.tar` | Lo recibido: `mensaje.eml`, o `solicitud.json` y `anexos/` |
| `resultados/{trabajo}-{intento}.json` | La propuesta |

### Tablas en SQLite

Los instantes son segundos desde 1970.

| Tabla | Columnas | Llave e índices |
|---|---|---|
| `trabajos` | `id`, `clave` (solicitud), `huella`, `prioridad` (0 persona, 1 fondo), `estado`, `intentos`, `testigo`, `vence_en`, `creado_en`, `iniciado_en`, `terminado_en`, `error` | `id`. Único por `clave` entre los activos: impide dos trabajos a la vez de una solicitud. Índices por turno y por `clave` |
| `eventos` | `trabajo_id`, `n`, `tipo`, `momento`, `datos` (JSON) | `trabajo_id`, `n` |
| `solicitudes` | `id`, `cliente`, `huella`, `destino`, `recibida_en` | `id` |
| `entregas` | `trabajo_id`, `destino`, `estado`, `intentos`, `proximo_en`, `error` | `trabajo_id` |

### Colecciones en Firestore

| Colección | Documento | Campos |
|---|---|---|
| `servicio_trabajos` | Identificador del trabajo | Los de `trabajos`, sin los vacíos. `turno` ordena la espera y solo existe en turno; `testigo` y `vence_en`, solo en proceso. `entrega` (destino, estado, intentos y error) y `entrega_en`, si hay destino |
| `servicio_trabajos/{trabajo}/avance` | `{desde}-{parte}` | `desde`, `hasta` y `partes` del lote, y `datos`: los eventos en JSON comprimido, en partes de hasta 900.000 bytes |
| `servicio_claves` | Huella de la solicitud | `clave` y `ultimo`, su último trabajo. El activo, si lo hay, siempre es ese |
| `servicio_solicitudes` | Huella de la solicitud | `id`, `cliente`, `huella`, `destino` y `recibida_en` |

No hay índices compuestos.

## Herramienta de pantalla (`demo/servidor.py`)

Es la API local de la [interfaz web](../demo/README.md); no es el servicio y no va en la imagen. Solo biblioteca estándar, sin claves: atiende únicamente al propio equipo (el encabezado `Host` debe ser `localhost` o `127.0.0.1`, y las rutas `/api/` rechazan las peticiones que vienen de otro sitio web). Todo `POST` debe venir de la propia página: mismo origen y el encabezado `X-Sesion` con la sesión que se genera en cada arranque. Solo admite `GET` y `POST`. Un caso es un correo de la bandeja y una corrida es un proceso de ese caso (lee, analiza y decide, sin radicar salvo `radicar`).

| Método y ruta | Para qué | Entrada | Salida |
|---|---|---|---|
| `GET /`, `/favicon.ico`, `/static/...` | Pantallas y recursos | | Archivos |
| `GET /api/estado` | Bandeja y estado general | Consulta: `buscar`, `cantidad` (50), `guardados` | IA activa, umbral, origen, buzón, interruptores, proceso automático, resumen, mensajes y las pestañas de reclasificaciones de PQRD y de formulario web |
| `GET /api/llaves` | Interruptores y por qué alguno no se puede encender | | Estado de `automatico`, `radicar` y `mover` |
| `GET /api/corridas/{id}` | Resultado completo de la corrida | | Pasos, resultado, radicación, mensaje y ediciones |
| `GET /api/corridas/{id}/eventos` | Avance en vivo | `Last-Event-ID` opcional | Server-Sent Events: lotes de eventos, `estado` y `fin` |
| `GET /api/corridas/{id}/pagina` | Imagen de una página de un anexo | Consulta: `documento`, `numero` | Imagen |
| `GET /api/corridas/{id}/imagen/{nombre}.png` | Imagen guardada de la corrida | | PNG |
| `GET /api/corridas/{id}/opciones` | Opciones válidas de un dato | Consulta: `campo` | `{"opciones": [...]}` |
| `GET /api/corridas/{id}/cita` | Ubica un dato dentro de su cita y su página | Consulta: `documento`, `pagina`, `cita`, `valor`, `mostrado` | Estado y ubicación |
| `POST /api/procesar/{caso}` | Procesar un caso (o retomar el vigente) | Consulta: `despues_de` | `{"corrida": id}` |
| `POST /api/corridas/{id}/campo` | Corregir un dato del caso | JSON `{"campo", "valor"}` (`null` vuelve a lo sugerido) | `{"ediciones": ...}` |
| `POST /api/corridas/{id}/despues` | Simular que el radicador confirma el caso y concilia, y comparar lo sugerido con lo final | | Número, método de conciliación y acierto por campo (`{"aplica": false}` si no hay formulario) |
| `POST /api/corridas/{id}/{radicar,cerrar,mover,devolver,liberar}` | Radicar en el gestor documental, cerrar sin radicar, mover el correo, devolverlo o liberar uno por verificar | Solo con un buzón configurado; `radicar` y `mover` exigen su interruptor encendido. `cerrar` acepta la consulta `categoria` (del catálogo `no_corresponde`) | Estado de la radicación |
| `POST /api/reintentar/{reclasificaciones,formulario_web}` | Volver a consultar la réplica para una pestaña | | Estado de la pestaña |
| `POST /api/llaves/{llave}` | Encender o apagar un interruptor | Consulta: `activa=si` y, para `automatico`, `desde=hoy` | Estado de los interruptores |
| `POST /api/buzon/{acción}` | Gestionar los buzones: `agregar`, `otra`, `cancelar`, `ver`, `reconectar`, `desconectar`, `quitar`, `carpeta`, `destino` | Consulta: `id` | Estado del buzón |

| Código | Cuándo |
|---|---|
| `400` | Corrección de un dato con cuerpo inválido |
| `403` | Petición de otro sitio web, con un `Host` que no es el equipo o, en un `POST`, sin la sesión de la página |
| `405` | Método distinto de `GET` y `POST` |
| `413` | Corrección de un dato con un cuerpo demasiado grande |
| `404` | Corrida, caso, archivo o ruta inexistente |
| `409` | Buzón no disponible, interruptor apagado o que no se puede encender, o caso que no se radica |
| `422` | Valor corregido que no pasa su validador |
| `500` | Falla inesperada: solo el nombre del error |
