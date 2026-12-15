# Servicio

El mismo proceso de lectura y análisis, disponible para otros sistemas: reciben una solicitud por HTTP, la siguen en vivo y obtienen la propuesta de radicación. **El servicio no radica**: entrega la propuesta, y quien la recibe decide.

```bash
RAD_JOB=servicio python -m radicacion.app.ejecutar     # o python -m radicacion.servicio
```

Escucha en el puerto de `PORT` (por defecto, 8080). Sin claves configuradas solo atiende al propio equipo; fuera de `RAD_AMBIENTE=local` no arranca sin ellas. Con `RAD_AMBIENTE=local`, la descripción interactiva de la API queda en `/docs`.

## Operaciones

Todas llevan `Authorization: Bearer <clave>`, y cada sistema solo ve sus propias solicitudes.

| Operación | Qué hace |
|---|---|
| `POST /v1/solicitudes` | Recibe una solicitud y la pone en turno |
| `GET /v1/solicitudes/{id}` | Estado del último trabajo de la solicitud |
| `GET /v1/solicitudes/{id}/resultado` | Última propuesta terminada, aunque haya un reproceso en curso |
| `POST /v1/solicitudes/{id}/reprocesar` | Vuelve a leer y analizar |
| `GET /v1/trabajos/{id}` | Estado de un trabajo |
| `GET /v1/trabajos/{id}/eventos` | Avance en vivo |
| `POST /v1/trabajos/{id}/cancelar` | Detiene un trabajo |
| `GET /salud` | Disponibilidad, sin clave |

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

## Un proceso por solicitud

Pedir lo mismo varias veces nunca lanza el proceso más de una vez:

| Situación | Respuesta |
|---|---|
| Ya está en turno o en proceso | El mismo trabajo, con `nuevo: false` |
| Ya terminó | El trabajo terminado, con `nuevo: false` |
| Mismo `Idempotency-Key` con otro contenido | El trabajo en curso se reemplaza por uno con el contenido nuevo |
| Reprocesar | Uno nuevo, solo si `despues_de` es el último trabajo. Al repetir el pedido se devuelve el que ya se creó |

Cada trabajo se toma con una marca única que se renueva mientras se procesa. Si el proceso se cae, la marca vence y otro lo retoma; el que la perdió no puede escribir avance ni publicar resultado. Al apagar el servicio, lo que estaba en curso vuelve al turno y se retoma al encender. Cada corrida trabaja en su propia carpeta, así que un reproceso no toca los demás casos ni el resultado anterior, que sigue disponible hasta que el nuevo termina bien.

## Avance en vivo

`GET /v1/trabajos/{id}/eventos` responde con Server-Sent Events, uno por cada cosa que ocurre y en el momento en que ocurre. Para retomar después de un corte se envía `Last-Event-ID`.

| Evento | Cuándo |
|---|---|
| `inicio` | Empieza el proceso |
| `anexo` | Se abre un anexo: nombre y páginas |
| `leyendo` | Empieza una página que se lee como imagen |
| `pagina` | Se leyó el mensaje (`documento: "cuerpo"`, sin página) o una página: texto, calidad y si fue como imagen |
| `ia_pregunta`, `ia_respuesta` | Consulta a la IA y su respuesta |
| `ia_busca`, `ia_lee` | La IA busca un texto o abre una página |
| `consulta` | Consulta a un registro público |
| `datos` | Datos propuestos, con su confianza y la página de donde salen |
| `paso` | Decisión registrada en la auditoría |
| `fin` | Terminó; lleva el estado final |

## Enviar

Con `destino`, el resultado se envía por `POST` a la dirección configurada con ese nombre en `RAD_SERVICIO_DESTINOS`. Quien llama solo indica el nombre, nunca una dirección. El cuerpo es el mismo de `GET /v1/solicitudes/{id}/resultado`.

| Encabezado | Contenido |
|---|---|
| `X-Radicacion-Entrega` | Identificador del trabajo. Se repite en los reintentos: sirve para descartar duplicados |
| `X-Radicacion-Momento` | Segundos desde 1970 al enviar |
| `X-Radicacion-Firma` | `sha256=` y el HMAC-SHA256 de `<momento>.<cuerpo>` con la llave compartida |

Una respuesta que no sea 2xx se reintenta hasta 12 veces, con esperas crecientes de hasta una hora. Si se agotan, queda la alerta `RAD-SERVICIO-ENTREGA-AGOTADA` y el resultado sigue disponible para consulta.

## Datos y retención

Las solicitudes, el avance y los resultados contienen datos personales. Se borran a los `RAD_SERVICIO_RETENCION_DIAS` días de terminado el trabajo.

Dónde quedan depende de `RAD_SERVICIO_REGISTRO`:

| | `sqlite` | `firestore` |
|---|---|---|
| Turnos, tomas, avance y entregas | `RAD_DIR_DATOS/servicio/trabajos.db` | Firestore, colecciones `servicio_*` |
| Contenido y resultados | `RAD_DIR_DATOS/servicio/archivos` | `RAD_SERVICIO_BUCKET` en Cloud Storage |
| Instancias | Una; varios procesos del mismo equipo pueden compartirlo | Las que se necesiten |
| Si la instancia se pierde | Se pierde lo guardado | Otra instancia retoma lo que estaba en curso |

Con Firestore, cada cambio se escribe solo si el documento sigue como se leyó: ante pedidos simultáneos gana uno y los demás devuelven ese mismo trabajo. Cualquier instancia muestra el avance y el resultado de las demás.

Al apagar una instancia, lo que tenía en curso vuelve al turno y no se publica nada incompleto. Si se cae sin avisar, otra lo retoma alrededor de un minuto después.

## Pruebas

`infra/emuladores.sh` descarga los emuladores de Firestore y Cloud Storage, verifica su huella y corre el comando que reciba. Requiere Java 21.

```bash
infra/emuladores.sh python -m pytest -q tests/unit/test_servicio_trabajos.py tests/unit/test_servicio_api.py
```

Sin los emuladores, las pruebas de Firestore se omiten y las mismas pruebas corren con SQLite.
