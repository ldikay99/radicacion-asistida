# Servicio

Un solo proceso, `RAD_JOB=servicio`, que hace todo el trabajo de radicación asistida:

- **Flujo del buzón (`RAD_FLUJO=true`):** lee el buzón cada `RAD_RECEPCION_INTERVALO_S` segundos y, por cada correo, lo recibe, valida su seguridad, lo lee (con OCR aislado cuando hace falta), lo analiza con la IA y, según el umbral de confianza y la radicación automática, lo radica en el gestor documental o lo envía al formulario de validación. Cada `RAD_PENDIENTES_INTERVALO_S` segundos atiende los pendientes: radicaciones aplazadas, verificación en la réplica, anexos por subir, reenvíos al formulario, conciliación y las consultas a la réplica de los flujos activos (radicados del formulario web y, con `pqrd` en `RAD_FLUJOS_ACTIVOS`, reclasificaciones de PQRD).
- **Operaciones sobre los casos del flujo:** consultarlos, procesar ya un correo, reprocesar un caso, cerrarlo sin radicar, radicar lo que una persona confirmó, los interruptores y las consultas a la réplica ([Casos del flujo](#casos-del-flujo)).
- **Pantalla de operación:** la bandeja y cada caso, para trabajar desde el navegador ([Pantalla de operación](#pantalla-de-operación)).
- **Solicitudes de otros sistemas:** reciben una solicitud por HTTP, la siguen en vivo y obtienen la propuesta. **Estas no se radican**: quien la recibe decide ([Solicitudes de otros sistemas](#solicitudes-de-otros-sistemas)).

```bash
RAD_AMBIENTE=local RAD_FLUJO=true python -m radicacion.app.ejecutar     # RAD_JOB=servicio es el valor de la imagen
```

Escucha en el puerto de `PORT` (por defecto, 8080). Con `RAD_AMBIENTE=local`, sin ms-auth solo atiende al propio equipo (`127.0.0.1`). Con `RAD_AMBIENTE=local`, la descripción interactiva de la API queda en `/docs`. Configuración en [`configuracion.md`](configuracion.md#variables-de-entorno) y despliegue en [`despliegue.md`](despliegue.md).

## Acceso y permisos

Toda operación, salvo `/salud` y `/listo`, lleva `Authorization: Bearer` con el token de la [sesión del SGDEA](#sesión-del-sgdea); es la única forma de entrar. Fuera de `RAD_AMBIENTE=local` el servicio no arranca sin `RAD_MS_AUTH_URL`. En local, sin ella, no se pide nada.

| Permiso | Permite |
|---|---|
| `solicitudes` | Enviar solicitudes, consultar las propias y su avance |
| `casos.leer` | Listar y consultar casos, documentos, correos sin procesar, interruptores, consultas a la réplica y el avance de los trabajos del flujo |
| `casos.procesar` | Procesar ya un correo, reprocesar un caso, reintentar una consulta a la réplica y cancelar un trabajo del flujo |
| `casos.cerrar` | Cerrar un caso sin radicar |
| `casos.radicar` | Radicar un caso confirmado por una persona |
| `interruptores` | Encender o apagar los interruptores y cambiar los ajustes |

Las operaciones que cambian algo, la descarga de un original y la cancelación de un trabajo del flujo quedan en la auditoría como `sgdea/<usuario>`, con el usuario que dice ms-auth. Solo en local, sin ms-auth, quien llama declara la persona en `X-Persona` (hasta 120 letras, dígitos o `. @ + - _`) y queda como `local/<persona>`.

En Cloud Run, el servicio no tiene ingreso público ([despliegue](despliegue.md#acceso)): además de la sesión, quien llama necesita el permiso de invocación de Cloud Run y estar en la red interna.

## Sesión del SGDEA

Las personas entran con su sesión del gestor documental. Con `RAD_MS_AUTH_URL`, la API recibe el token de esa sesión y le pregunta a ms-auth quién es la persona y qué puede hacer.

```mermaid
sequenceDiagram
    actor P as Persona
    participant F as Pantalla en el SGDEA
    participant R as Radicación asistida
    participant A as ms-auth
    P->>F: Entra con su usuario del SGDEA
    F->>R: Petición con Authorization: Bearer (token de la sesión)
    alt Token vencido o mal formado
        R-->>F: 401
    else Sesión comprobada hace poco
        R->>R: Usa la respuesta en memoria
    else Sin comprobar
        R->>A: GET /api/v1/autorizacion/me/autoridades con el mismo token
        A-->>R: Usuario y permisos, o 401
    end
    alt Sesión no válida
        R-->>F: 401
    else Sin el permiso de la operación
        R-->>F: 403
    else ms-auth no responde
        R-->>F: 503 con Retry-After: 5
    else Con permiso
        R-->>F: Respuesta, y auditoría como sgdea/usuario
    end
```

### Consumir la API con la sesión

```bash
curl -H "Authorization: Bearer $TOKEN" "$URL/v1/sesion"
# {"permisos": ["casos.leer", "casos.radicar"], "ia": {"real": true, "rotulo": "IA activa"}, "consultas": []}

curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
     -d '{"motivo": "No corresponde al área"}' "$URL/v1/casos/$CASO/cerrar-sin-radicar"
```

`GET /v1/sesion` dice qué puede hacer la persona: con sus permisos, la pantalla decide qué botones muestra. La API comprueba el permiso en cada operación, sin depender de la pantalla. Ninguna operación necesita `X-Persona`: si llega, se ignora.

Qué envía la pantalla en cada petición:

| Qué | Cómo |
|---|---|
| `Authorization: Bearer <token>` | El token de acceso de la sesión abierta en el SGDEA, el mismo que la pantalla usa con los demás servicios. Se toma el vigente en cada petición, no una copia guardada al entrar: se renueva mientras la persona trabaja |
| `Content-Type: application/json` | Solo con cuerpo (`POST` y `PUT`) |
| Dirección | La del mismo sitio de la pantalla, por ruta relativa. Desde otro dominio, el navegador recibe `403` |
| Imágenes y avance en vivo | Con `fetch` y la misma cabecera: `<img src>` y `EventSource` no la envían. La imagen se muestra desde la respuesta (`blob`) y el avance se lee como flujo |

Al entrar se pide `GET /v1/sesion`. Sin `casos.leer` entre los `permisos`, la persona no puede ver los casos. No hay formulario de ingreso propio.

| Respuesta | `detail` | Qué hace quien llama |
|---|---|---|
| `401` | `la sesión del SGDEA no es válida` | Renueva el token y repite una vez; si vuelve a fallar, pide entrar de nuevo |
| `403` | `la persona no tiene permiso para esta operación` | Lo informa; repetir no sirve |
| `429` | `demasiadas sesiones no válidas` | Espera lo que dice `Retry-After` |
| `503` | `no se pudo comprobar la sesión` | Espera lo que dice `Retry-After` y repite |

### Permisos en ms-auth

El rol y sus permisos se asignan en el SGDEA. ms-auth responde `200` con `{"username", "roles", "autoridades", "version"}`; la API usa `username` y, de `autoridades`, solo estas:

| Autoridad en ms-auth | Permiso en la API |
|---|---|
| `radicacionasistida.casos.leer` | `casos.leer` |
| `radicacionasistida.casos.procesar` | `casos.procesar` |
| `radicacionasistida.casos.cerrar` | `casos.cerrar` |
| `radicacionasistida.casos.radicar` | `casos.radicar` |
| `radicacionasistida.interruptores` | `interruptores` |
| `radicacionasistida.solicitudes` | `solicitudes` |

Un usuario con más de 120 caracteres, o con alguno que no sea letra, dígito o `. @ + - _`, puede consultar, pero recibe `422` en lo que deja su nombre en la auditoría.

### Vigencia y límites

- **Cierre de sesión.** La respuesta de ms-auth se guarda en memoria 15 s para consultar y 5 s para las operaciones con cuerpo (radicar, cerrar, interruptores). ms-auth tarda hasta 5 s en notar una sesión cerrada, así que el acceso se corta en 20 s y 10 s como máximo. El avance en vivo se comprueba cada 15 s y se corta si la sesión ya no vale.
- **Si ms-auth no puede leer las sesiones cerradas,** acepta el token hasta que vence.
- **Muchas personas a la vez.** Las peticiones simultáneas de una sesión hacen una sola consulta, y van 10 consultas a la vez como máximo.
- **Si ms-auth falla.** Nunca hay acceso por defecto. Tras 3 fallas seguidas se responde `503` sin consultarlo durante 2 s; las sesiones ya comprobadas se cuentan aparte de las nuevas.
- **Tokens falsos.** Tras 300 rechazados en un minuto desde un mismo origen, se comprueban hasta 60 sesiones nuevas más por minuto de ese origen y el resto recibe `429`; quien ya había entrado sigue igual.
- **El token** no se guarda ni se registra; en memoria queda solo su sha256.

## Pantalla de operación

La pantalla está integrada en el gestor documental y usa esta API; el servicio no publica una propia. Muestra la bandeja, cada caso con sus pasos «Lectura y análisis», «Datos» y «Radicar», los porcentajes, el análisis de la IA, los documentos a la vista, el avance en vivo y los interruptores.

**Entrar.** La persona entra con su [sesión del gestor documental](#sesión-del-sgdea), y su usuario queda en la auditoría de cada acción.

**No corresponde.** Si la IA indica que un caso no corresponde a Medicina Laboral, o su tipo no está en `RAD_FLUJOS_ACTIVOS`, la pantalla lo muestra como aviso, con lo que es. La persona lo cierra sin radicar o, si decide radicarlo, elige el tipo de solicitud en el formulario y radica.

**Corregir datos.** Antes de radicar, quien tiene `casos.radicar` puede escribir otro valor, elegirlo de la lista o tomar el que trae la solicitud. Cada cambio se valida al momento y se puede deshacer. Las correcciones están en la pestaña hasta radicar: si se recarga la página o el caso se vuelve a leer, se pierden. Al radicar quedan en el caso con origen `persona` y en la auditoría.

**Lo que se ve según los permisos.** Sin `casos.procesar` no aparecen Procesar ni Reprocesar. Sin `casos.radicar` o `casos.cerrar`, esos botones se ven deshabilitados con la razón. Sin `interruptores`, los interruptores se ven pero no se pueden mover. La bandeja muestra «Correos» y, con la réplica del gestor documental configurada y Medicina Laboral activa, «Formulario web». «Reclasificaciones de PQRD» solo aparece si `pqrd` está en `RAD_FLUJOS_ACTIVOS`: la pantalla muestra las consultas que `GET /v1/sesion` informa activas.

**Seguridad.** La página solo ejecuta sus propios archivos, sin código en línea. Todo lo que llega en un correo se muestra como texto. Ninguna respuesta se guarda en caché. El navegador solo puede pedir algo a la API desde la propia pantalla: una petición de otro sitio web recibe `403`. Los anexos no se entregan al navegador: cada página se muestra como imagen.

La pantalla usa, además de las rutas de los casos, estas consultas:

| Método y ruta | Permiso | Salida |
|---|---|---|
| `GET /v1/sesion` | Cualquier sesión válida | `permisos` de quien llama, la configuración de la IA que muestra la pantalla (`ia`) y `consultas` a la réplica activas |
| `GET /v1/pantalla/bandeja` | `casos.leer` | Consulta: `buscar`, `pagina` y `cantidad` (1 a 500, 50). Tres grupos, en este orden y con su total en `grupos`: `procesando`, `reprocesando` (lo pidió una persona) y `procesados` (el último primero); cada elemento trae su `grupo`. Lo que sigue en el buzón sin leer no se incluye; sin `pagina` llegan todos; con `pagina` (desde 1), los procesados van de a `cantidad` y `paginas` dice cuántas hay, y lo que se procesa o reprocesa llega siempre completo. Responde de la memoria del servicio ([Bandeja en memoria](#bandeja-en-memoria)); `503` mientras hace la primera lectura al arrancar |
| `GET /v1/casos/{id}/vista` | `casos.leer` | El caso como lo muestra la pantalla: lectura, análisis, datos con su respaldo, porcentajes y radicación |
| `GET /v1/casos/{id}/imagenes/{pagina}` | `casos.leer` | Imagen de una página de un anexo (`<documento>-<número>.png`, o `-mini.png` para la miniatura); `204` si ese formato solo se lee como texto |
| `GET /v1/casos/{id}/avance` | `casos.leer` | Avance en vivo del último proceso del caso (Server-Sent Events) |

### Bandeja en memoria

La bandeja y los casos se muestran desde la memoria del servicio; pedirlos no consulta la base ni el buzón.

- Lo que escribe el servicio se ve enseguida. Lo que cambie por fuera llega en la siguiente vuelta, cada 60 segundos mientras alguien use la pantalla.
- Cada vuelta trae solo los casos que cambiaron; al arrancar, cada hora y al cambiar un porcentaje se leen todos.
- Los 200 casos más recientes quedan listos para abrirse. Uno más antiguo se lee al abrirlo y queda en memoria.
- Si la base falla, se conserva lo último leído.

## Casos del flujo

Un caso es un correo del buzón, una reclasificación de PQRD o, en el servicio, una solicitud registrada en la base de conocimiento; se identifica por su `solicitud_id` (`sol_…`).

| Método y ruta | Permiso | Entrada | Salida |
|---|---|---|---|
| `GET /v1/casos` | `casos.leer` | Consulta: `estado` (repetible, por defecto todos) y `limite` (1 a 500, 100) | Lista de [resúmenes](#resumen-de-un-caso), los que llevan más tiempo sin cambios primero |
| `GET /v1/casos/{id}` | `casos.leer` | | [Detalle](#detalle-de-un-caso) |
| `GET /v1/casos/{id}/documentos/{documento}` | `casos.leer` | `documento`: `cuerpo`, `campos` o el id del anexo | Cada página leída: `documento`, `pagina`, `lectura` (origen del texto, estado, confianza, si requiere revisión, giro), `texto` y `sospechoso` |
| `GET /v1/casos/{id}/documentos/{anexo}/original` | `casos.leer` | — | El archivo tal como llegó, como descarga (`application/octet-stream`): se vuelve a pedir al buzón por el id inmutable del mensaje y se entrega solo si su sha256 es el registrado; si ya no está en el buzón, `404`. Los anexos en cuarentena no se entregan. Cada entrega queda en la auditoría a nombre de quien la pide |
| `POST /v1/casos/{id}/reprocesar` | `casos.procesar` | JSON `{"despues_de": "<último trabajo conocido>"}` (opcional) | `202` o `200` con el [trabajo](#respuestas) y `nuevo` |
| `POST /v1/casos/{id}/cerrar-sin-radicar` | `casos.cerrar` | JSON `{"motivo": "...", "categoria": "..."}` | Resumen del caso |
| `POST /v1/casos/{id}/correcciones/validar` | `casos.radicar` | JSON `{"campo": "...", "valor": "...", "correcciones": {}}`. Solo valida, no guarda | `valor` normalizado, `mostrar`, `aviso` e `igual_al_sugerido`; `422` si no sirve |
| `POST /v1/casos/{id}/correcciones/opciones` | `casos.radicar` | JSON `{"campo": "...", "correcciones": {}}` | `opciones`: valores de un dato con lista cerrada |
| `POST /v1/casos/{id}/radicar` | `casos.radicar` | JSON `{"correcciones": {"campo": "valor" o null}, "tipo_solicitud": "..."}`; `tipo_solicitud` solo si el caso no trae uno radicable | Resumen del caso, con `numero_radicado` |
| `GET /v1/correos` | `casos.leer` | Consulta: `limite` (1 a 500, 50) | Correos del buzón sin procesar: `id`, `recibido_en`, `remitente`, `asunto` y `reintentos` |
| `POST /v1/correos/procesar` | `casos.procesar` | JSON `{"correo": "<id>"}` | `202` o `200` con el trabajo y `nuevo` |
| `GET /v1/interruptores` | `casos.leer` | | `{"automatico": bool, "radicar": bool, "mover": bool}` |
| `GET /v1/ajustes` | `casos.leer` | | `{"automatico": 0.9, "dato": 0.9}` |
| `PUT /v1/ajustes` | `interruptores` | JSON `{"automatico": 0.5 a 1, "dato": 0.5 a 1, "motivo": "..."}`; cada ajuste es opcional | Los ajustes vigentes |
| `PUT /v1/interruptores/{interruptor}` | `interruptores` | JSON `{"activo": bool, "motivo": "..."}` | Estado de los interruptores |
| `GET /v1/replica/{consulta}` | `casos.leer` | `consulta`: `reclasificaciones` o `formulario_web` | `cargando`, `error`, `trabajo` y `resultado` de la última consulta terminada |
| `POST /v1/replica/{consulta}/reintentar` | `casos.procesar` | — | `202` o `200` con el trabajo y `nuevo` |

El avance de procesar, reprocesar y reintentar se sigue con las operaciones de [trabajos](#trabajos): `GET /v1/trabajos/{id}`, `GET /v1/trabajos/{id}/eventos` y `POST /v1/trabajos/{id}/cancelar`.

### Procesar y reprocesar

- **Procesar ya** toma enseguida un correo de `/v1/correos`, sin esperar la vuelta del flujo: lo reclama en el buzón, lo recibe, lo lee y lo analiza; según el caso y los interruptores, lo radica o lo envía al formulario. El mismo correo pedido otra vez devuelve el mismo trabajo, en curso o terminado. Si el flujo lo está procesando en ese momento, el trabajo falla con `correo_en_proceso`; si ya se había procesado, analiza la solicitud existente.
- **Reprocesar** vuelve a analizar con la IA lo leído, aunque no haya información nueva. No aplica a un caso radicado, con asignación automática, por verificar o cerrado (`409`). Sin `despues_de`, si ya hubo un reproceso se devuelve ese; con el último trabajo conocido (`trabajo` del [detalle](#detalle-de-un-caso)) se lanza uno nuevo.
- Cada caso se toma con su marca y su versión: un proceso de otra instancia o de otro hilo no lo mezcla. El avance de un trabajo solo trae los eventos de ese trabajo.

### Cerrar sin radicar

La persona confirma que el caso no corresponde a Medicina Laboral. `motivo` (hasta 500 caracteres) dice por qué y queda en la auditoría con los datos personales enmascarados; `categoria`, opcional, es una del catálogo `no_corresponde` (si no se da, se toma la de la IA cuando la propone). Solo aplica a un caso en el formulario de validación, sin radicar ni conciliar. Repetirlo devuelve el caso cerrado sin otro evento. No depende de ningún interruptor y nada va al gestor documental.

### Radicar lo confirmado

Una persona confirma un caso de revisión (en el formulario de validación) y, si hace falta, corrige datos:

1. Cada corrección se valida con el validador del campo (formato, longitud, dígito de verificación, fecha no futura, municipio del departamento, códigos que el gestor documental acepta). Solo se corrigen los campos con código en el gestor documental, salvo el trámite y el tipo de solicitud. Un valor inválido responde `422` con el campo y el motivo; `null` deja el dato vacío.
2. Antes de enviar, se busca en el gestor documental el radicado final del caso (conciliación): si una persona ya lo radicó allí, responde `409 ya_radicado_en_el_gestor`; si la consulta no responde o es ambigua, `409 gestor_sin_confirmar`.
3. Con el interruptor `radicar` apagado no sale nada: `409 radicacion_apagada`.
4. La persona decide aunque la IA indique que el caso no corresponde a Medicina Laboral o que su tipo no está en `RAD_FLUJOS_ACTIVOS`. Si el caso no trae un tipo de solicitud radicable («no corresponde», otro trámite o «Otro»), la persona lo elige en `tipo_solicitud`, del catálogo de Medicina Laboral; sin él, `409 falta_tipo_solicitud`, y uno que no existe, `409 tipo_solicitud_desconocido`. `tipo_gestion`, opcional, indica otro trámite del catálogo: si el gestor documental no tiene servicio de radicación para él, `409 tramite_sin_radicacion_sgdea`. El evento `radicacion_confirmada` registra la persona, el tipo elegido, lo que había dicho la IA (`ia_tipo_gestion`, `ia_no_corresponde`) y la decisión de radicar.
5. Lo corregido reemplaza lo sugerido (origen `persona`, confianza 1), el área se asigna con los datos finales y el caso se radica con la misma marca de referencia, la marca de envío en curso y la verificación en la réplica que la radicación automática. Si falta un dato obligatorio, `409 faltan_datos:<campos>`.

Repetir el pedido devuelve el mismo número de radicado, sin otro envío. Pedidos simultáneos sobre el mismo caso: uno radica y los demás responden `409 caso_en_proceso` o el mismo número.

### Ajustes

Dos porcentajes deciden si un caso puede radicarse sin revisión: `automatico`, el del caso completo, y `dato`, el mínimo de cada dato. Se cambian en la pantalla o con la API, aplican a los casos que se analicen después y cada cambio queda en la auditoría con la persona, el valor anterior y el nuevo. Lo que no corresponde al área o no tiene un dato obligatorio va a revisión con cualquier porcentaje.

### Interruptores

**Arrancan apagados.** Un servicio recién desplegado, sin filas en `parametros_negocio`, lee y analiza todo y envía cada caso al formulario de validación, pero no crea ningún radicado ni mueve correos. Solo una persona autorizada los enciende, con `PUT /v1/interruptores/{interruptor}` (permiso `interruptores`) o con una fila en `parametros_negocio`.

Se guardan en `parametros_negocio` (la fila lleva `usuario` y `motivo`) y rigen para todas las instancias en menos de 30 segundos. Cada cambio queda en la auditoría. Pedir el valor que ya tiene no registra nada.

| Interruptor | Parámetro | Apagado (valor inicial) | Encendido |
|---|---|---|---|
| `automatico` | `proceso_automatico` | Ningún caso se radica sin revisión: todos van al formulario de validación con el motivo `asignacion_automatica_desactivada` | Un caso sin motivos de revisión que alcanza `umbral_confianza` se radica solo (si además `asignacion_automatica_activa` está en `true` y `radicar` encendido) |
| `radicar` | `radicar_activo` | No se crea ningún radicado, ni de la ruta automática ni confirmado por una persona (`409 radicacion_apagada`). Un caso de la ruta automática queda `aplazada` con el motivo `radicacion_apagada` y se radica al encenderlo. Un radicado ya creado termina de subir sus anexos y lo incierto se sigue verificando | Los casos se radican en el gestor documental |
| `mover` | `mover_correos` | El correo queda en la carpeta de entrada con su categoría de desenlace | Al cerrar un correo, se mueve a `RAD_CARPETA_PROCESADAS` |

La lectura del buzón y el análisis no dependen de los interruptores: los controla `RAD_FLUJO`.

### Consultas a la réplica

| Consulta | Qué hace | Resultado |
|---|---|---|
| `reclasificaciones` | Recibe las reclasificaciones de PQRD pendientes de la réplica del gestor documental y las deja para análisis | `consultado_en`, `recibidas`, `solicitudes` y `propuestas` (las reclasificaciones con propuesta, en resumen) |
| `formulario_web` | Trae los radicados del formulario web de los últimos `RAD_FORMULARIO_WEB_DIAS` días con lo que les falta, lo que no cuadra y los posibles repetidos | `consultado_en`, `dias`, `total` y `lista` |

El flujo las pide cada `RAD_PENDIENTES_INTERVALO_S`; `reintentar` las pide ya. Corren como trabajos del registro: una sola a la vez en todas las instancias. Sin réplica configurada (`RAD_REPLICA_SGDEA_PROYECTO`), responden `404`; una consulta de un flujo que no está en `RAD_FLUJOS_ACTIVOS` (`reclasificaciones` sin `pqrd`, `formulario_web` sin Medicina Laboral) responde `404` «flujo no activo».

### Resumen de un caso

`solicitud`, `referencia` (la marca que va en el radicado), `estado`, `estado_desde`, `tipo_gestion`, `subtipo`, `confianza` (ajustada), `motivos_revision`, `numero_radicado` (si está radicado) y `en_proceso` (si lo tiene tomado un proceso).

### Detalle de un caso

| Campos | Contenido |
|---|---|
| `solicitud_id`, `referencia`, `canal`, `recibido_en`, `asunto`, `estado`, `estado_desde`, `origen_decision` | El caso |
| `tipo_gestion`, `subtipo`, `confianza_ia`, `confianza_ajustada`, `sugerencia_ia` | Clasificación |
| `campos` | Cada dato con su valor, origen (`fuente`, `metodo`), documento, página y cita, validación, advertencias, confianza y opciones |
| `porcentajes` | `datos` (datos listos sobre los que aplican), `tramite` (confianza de la IA al clasificar, comparada con quién califica y con casos parecidos), `lectura` (calidad media de las páginas de los anexos; el texto digital cuenta completo y la página que no se pudo leer, 0), `caso` (confianza del caso; vacía mientras falte un dato) y `umbral` |
| `analisis` | Tipo, subtipo, confianza, justificación, discrepancias y evidencias de la IA |
| `motivos_revision`, `datos_pendientes`, `observaciones`, `campos_senalados`, `advertencias` | Por qué va a revisión y qué falta |
| `radicacion`, `cierre`, `conciliacion`, `propuesta` | Lo que pasó con el gestor documental, el cierre sin radicar, el radicado final y la propuesta de una reclasificación |
| `anexos`, `documentos`, `documentos_en_espera` | Anexos con su estado de lectura, páginas leídas, cuarentena y si el original se puede descargar |
| `historial` | Eventos de la auditoría del caso (etapa, acción, actor, momento y detalle sin datos personales en claro) |
| `trabajo` | Último reproceso pedido, para `despues_de` |

### Errores de los casos

| Código | Cuándo |
|---|---|
| `403` | La persona no tiene el permiso de la operación |
| `404` | El caso, el documento o el interruptor no existe; el original está en cuarentena o ya no está en el buzón; la réplica no está configurada o la consulta es de un flujo no activo |
| `409` | La operación no aplica al estado del caso. `detail` es un código: `estado_<estado>`, `caso_en_proceso`, `por_verificar`, `ya_conciliado`, `ya_radicado_en_el_gestor`, `gestor_sin_confirmar`, `radicacion_apagada`, `faltan_datos:<campos>`, `categoria_desconocida`, `falta_tipo_solicitud`, `tipo_solicitud_desconocido`, `tramite_sin_radicacion_sgdea` |
| `422` | El usuario no se puede dejar en la auditoría, falta `motivo`, una corrección no es válida (`detail` con `campo` y `motivo`) o el cuerpo tiene campos desconocidos |

Las demás respuestas (`401`, `413`, `429`, `500`, `503`) son las de la [tabla general](#respuestas).

## Solicitudes de otros sistemas

| Método y ruta | Permiso | Entrada | Salida |
|---|---|---|---|
| `POST /v1/solicitudes` | `solicitudes` | `multipart/form-data` ([Recibir](#recibir)) e `Idempotency-Key` opcional | `202` con el estado del trabajo y `nuevo` |
| `GET /v1/solicitudes/{id}` | Dueño | | Estado del último trabajo de la solicitud |
| `GET /v1/solicitudes/{id}/resultado` | Dueño | | Última propuesta terminada, aunque haya un reproceso en curso: `trabajo`, `solicitud`, `estado`, `error` y `resultado` |
| `POST /v1/solicitudes/{id}/reprocesar` | `solicitudes` y dueño | JSON `{"despues_de": "<último trabajo conocido>"}` (obligatorio) | `202` o `200` con el estado y `nuevo` |

Cada sistema solo ve sus propias solicitudes: una de otro sistema responde `404`. Se leen y analizan en una carpeta propia del trabajo, con los mismos componentes del flujo, pero sin salida al gestor documental: el resultado es una propuesta.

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
curl -H "Authorization: Bearer $TOKEN" -H "Idempotency-Key: correo-8841" \
     -F "mensaje=@solicitud.eml" -F destino=gestor https://servicio.example/v1/solicitudes
```

Límites: `remitente` 320 caracteres, `asunto` 1.000, `cuerpo` 2.000.000, `campos` 200 entradas e `Idempotency-Key` 255. `canal` es `correo`, `formulario_web`, `ventanilla` u `otro` (por defecto), y `recibido_en` lleva zona horaria. Los anexos de un correo van dentro de `mensaje`. Los datos con un canal distinto de `correo` entran solo con todos los tipos del catálogo en `RAD_FLUJOS_ACTIVOS`; si no, `403` «flujo no activo».

### Propuesta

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

### Enviar

Con `destino`, el resultado se envía por `POST` a la dirección configurada con ese nombre en `RAD_SERVICIO_DESTINOS`. Quien llama solo indica el nombre, nunca una dirección. El cuerpo es el mismo de `GET /v1/solicitudes/{id}/resultado`.

| Encabezado | Contenido |
|---|---|
| `X-Radicacion-Entrega` | Identificador del trabajo. Se repite en los reintentos: sirve para descartar duplicados |
| `X-Radicacion-Momento` | Segundos desde 1970 al enviar |
| `X-Radicacion-Firma` | `sha256=` y el HMAC-SHA256 de `<momento>.<cuerpo>` con la llave compartida |

Se entrega cuando el trabajo termina o falla, no cuando se cancela. Cada envío espera 20 segundos. Si la respuesta no es 2xx se repite a los 15 segundos, y la espera se duplica hasta una hora. Tras 12 intentos la entrega queda `agotada`, con la alerta `RAD-SERVICIO-ENTREGA-AGOTADA`, y el resultado sigue disponible para consulta.

## Trabajos

Procesar un correo, reprocesar un caso, consultar la réplica y atender una solicitud de otro sistema son trabajos del registro.

| Método y ruta | Permiso | Salida |
|---|---|---|
| `GET /v1/trabajos/{id}` | Dueño de la solicitud, o `casos.leer` para los del flujo | Estado del trabajo |
| `GET /v1/trabajos/{id}/eventos` | Igual | Avance en vivo (Server-Sent Events); `Last-Event-ID` opcional |
| `POST /v1/trabajos/{id}/cancelar` | Dueño de la solicitud, o `casos.procesar` para los del flujo (queda en la auditoría) | `200` con el estado |

Un trabajo que quien llama no puede ver responde `404`, igual que uno que no existe.

### Respuestas

| Campo | Contenido |
|---|---|
| `trabajo`, `solicitud` | Identificadores. En un trabajo del flujo, `solicitud` es `correo:<id>`, `caso:<id>` o `replica:<consulta>` |
| `estado` | Ver la tabla de estados |
| `antes` | Trabajos que van antes en el turno |
| `intentos` | Veces que se ha tomado |
| `creado_en`, `iniciado_en`, `terminado_en` | Segundos desde 1970 |
| `error` | Motivo, si falló (por ejemplo `correo_no_disponible`, `correo_en_proceso`, `correo_a_revision`, `replica_no_disponible`, `estado_<estado>`) |
| `entrega` | `pendiente`, `entregada` o `agotada`, si se pidió un destino |
| `nuevo` | Solo al pedir: `false` si ya existía un trabajo para lo mismo |

| Estado | Significado |
|---|---|
| `en_turno` | Espera ser tomado |
| `en_proceso` | Se está procesando |
| `terminado` | Terminó |
| `fallido` | No se pudo procesar |
| `cancelado` | Se detuvo con `cancelar` |
| `reemplazado` | Llegó el mismo identificador con otro contenido |

| Código | Cuándo |
|---|---|
| `202` | El trabajo está en turno o en proceso. `Location` lleva `/v1/trabajos/{id}` |
| `200` | Consultas, `cancelar`, y pedir algo que ya había cerrado |
| `401` | Sesión ausente o inválida |
| `403` | La persona no tiene el permiso de la operación, o el canal de los datos no está activo («flujo no activo») |
| `404` | No existe, es de otro sistema o, en `/resultado`, todavía no hay propuesta |
| `408` | El cuerpo de la petición llegó demasiado despacio (más de 30 s sin datos o más de 300 s en total) |
| `413` | La petición supera su tamaño máximo (con el tamaño declarado o al leerla): `RAD_TAMANO_MAXIMO_TOTAL_MB` al enviar una solicitud, 256 KB en las demás operaciones |
| `422` | Entrada inválida. La respuesta dice el campo y el motivo, nunca el valor enviado |
| `429` | El sistema superó su cupo por minuto (300 envíos y operaciones, 3.000 consultas) o sus 20 seguimientos abiertos (100 entre todos los sistemas), o el origen acumuló [300 sesiones rechazadas](#vigencia-y-límites) en un minuto; `Retry-After` dice cuándo reintentar |
| `500` | Falla inesperada: `{"detail": "error interno"}`, sin más datos |
| `503` | ms-auth no pudo comprobar la sesión; `Retry-After: 5` |

### Un proceso por pedido

| Situación | Respuesta |
|---|---|
| Ya está en turno o en proceso | El mismo trabajo, con `nuevo: false` |
| Ya cerró: terminado, fallido o cancelado | Ese trabajo, con `nuevo: false`. Para repetirlo se usa `reprocesar` o `reintentar` |
| Mismo `Idempotency-Key` con otro contenido | El trabajo activo queda `reemplazado` y se crea uno con el contenido nuevo |
| Reprocesar | El trabajo activo, si lo hay. Si no, uno nuevo, solo cuando `despues_de` es el último trabajo; si ya hay uno posterior, ese |

Cada trabajo se toma con una marca única que se renueva mientras se procesa. Si el proceso se cae, la marca vence y otro lo retoma; el que la perdió no puede escribir avance ni publicar resultado.

### Avance en vivo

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

## Flujo del buzón

Con `RAD_FLUJO=true`, al arrancar el servicio empiezan dos tareas, sin ninguna llamada externa:

| Tarea | Candado | Cada vuelta | Cada `RAD_PENDIENTES_INTERVALO_S` |
|---|---|---|---|
| Recepción | `p1` | Reclama hasta `RAD_LOTE_RECEPCION` correos del buzón (varios a la vez, [según los cupos](#casos-a-la-vez)), los valida, los lee y relee lo que quedó sin leer. Si recibió algo, despierta al análisis | Pide las consultas a la réplica |
| Análisis | `p2` | Analiza las solicitudes listas: radica por API o envía al formulario | Pendientes (aplazadas, por verificar, anexos por subir, formularios sin enviar) y conciliación |

- Cada tarea toma el candado de su etapa en `candados_corrida` (BigQuery; SQLite en local) y lo conserva mientras la instancia vive, renovándolo cada `RAD_CANDADO_CORRIDA_S`/3: en todas las instancias, una sola recibe y una sola analiza. Las demás esperan y la reemplazan si se apaga o si el candado vence sin renovarse.
- Debajo del candado siguen las exclusiones por correo y por caso: el reclamo de cada correo en el buzón (categoría con `If-Match`), la toma de cada caso con versión, la marca de envío en curso antes de radicar y la marca de referencia en el radicado. Ningún correo ni caso se toma dos veces y nada se radica dos veces.
- Si la vuelta llenó el lote, la siguiente empieza enseguida; si no, espera `RAD_RECEPCION_INTERVALO_S`.
- Una vuelta que falla queda en los registros (`RAD-SERVICIO-CICLO`) y en la auditoría (`servicio.flujo`, `tarea_interrumpida`, con la tarea y el tipo de error), y la tarea sigue en la vuelta siguiente.
- Al terminar una vuelta con actividad se registra su resumen (`RAD-P1-RESUMEN` o `RAD-P2-RESUMEN`).

### Casos a la vez

`RAD_CASOS_A_LA_VEZ` (5 por omisión) es el máximo de casos en todo el servicio: correos que se leen, casos que se analizan y lo que piden las personas. Antes de tomar otro, el servicio revisa en ese momento:

- **Memoria:** la libre del contenedor, sin contar la caché de archivos. Si no alcanza para un caso más, espera.
- **Lectura:** si ya hay páginas de dos solicitudes por lector en la fila, no empieza a leer otro correo. Los lectores no pasan de los núcleos.

Siempre queda al menos un caso en curso. Al liberarse un cupo pasa primero lo que pidió una persona, luego lo ya leído que espera su análisis y después los correos nuevos, del más antiguo al más reciente. Mientras uno pesado se lee, los demás siguen entrando.

**Sondeo y no notificaciones de cambio.** Las notificaciones de Microsoft Graph exigen una dirección pública que Microsoft llame sin identidad de Google: abrirían el servicio a internet. El sondeo cada 15 segundos da una espera de segundos, con unas 5.800 consultas al día al buzón, muy por debajo de los límites de Graph.

## Salud y apagado

| Ruta | Para qué | Responde |
|---|---|---|
| `GET /salud` | Vida del proceso (sonda de vida de Cloud Run) | `200 {"estado": "disponible"}` si el registro de trabajos responde y las tareas del flujo siguen vivas; `503 {"estado": "no_disponible"}` al apagarse, si una tarea se detuvo o si una tarea con el turno lleva `RAD_SERVICIO_ATASCO_S` sin avanzar (en `/listo` aparece como `atascada`) |
| `GET /listo` | Si puede trabajar (sonda de arranque) | `200` o `503` con `estado` (`listo` o `no_listo`), `componentes` y `tareas` |

`componentes`, cada uno `ok` o `falla`:

| Componente | Cómo se sabe |
|---|---|
| `registro` | Consulta al registro de trabajos |
| `buzon` | El último listado del buzón respondió; si pasó más de un minuto, consulta la carpeta de entrada |
| `base_conocimiento` | La última consulta del candado y del análisis respondió; si pasó más de un minuto, consulta la base |
| `ia` | El circuito de la IA no está abierto y el modelo responde a un conteo de tokens, sin costo |

`tareas` dice, por tarea, si tiene el turno (`con_turno`), espera a otra instancia (`en_espera`) o se detuvo (`detenida`); si su última vuelta falló (`fallando`) y cuándo fueron su última vuelta y su última falla. Está `listo` si todos los componentes están `ok` y ninguna tarea está detenida ni fallando. No llevan datos de casos ni mensajes de error.

**Apagado ordenado.** Al recibir `SIGTERM`, el servicio deja de tomar correos, casos y trabajos, y `/salud` y `/listo` responden `503`. Espera hasta 4 segundos a que termine lo que está en curso; lo que no alcanza lo devuelve: cada correo en lectura vuelve al buzón (como un aplazamiento, que otra instancia retoma enseguida), cada caso tomado se libera, los trabajos de la API vuelven al turno y se sueltan los candados. Lo que se cortara sin aviso (la instancia muere) lo retoma otra instancia cuando vence su marca: el candado a los `RAD_CANDADO_CORRIDA_S`, el correo a los 30 minutos, el caso a los 15 y el trabajo a los 60 segundos.

## Datos y retención

Las solicitudes, el avance y los resultados contienen datos personales. Cada hora se borran los trabajos que cerraron hace más de `RAD_SERVICIO_RETENCION_DIAS` días, con su avance y su resultado, y las solicitudes de esa antigüedad que ya no tienen trabajos. Nunca se borra un trabajo activo. Los casos del flujo quedan en la base de conocimiento ([`modelo_datos.md`](modelo_datos.md)).

Dónde quedan los trabajos depende de `RAD_SERVICIO_REGISTRO`. Por defecto, `sqlite` con una sola instancia: son trabajos pasajeros y, si la instancia se reinicia, se pierden y se vuelven a pedir; los casos no se pierden, están en la base de conocimiento. `firestore` es opcional, para escalar a varias instancias.

| | `sqlite` | `firestore` |
|---|---|---|
| Turnos, tomas, avance, solicitudes y entregas | `RAD_DIR_DATOS/servicio/trabajos.db` | Firestore, colecciones `servicio_*` |
| Contenido y resultados | `RAD_DIR_DATOS/servicio/archivos` | `RAD_SERVICIO_BUCKET` en Cloud Storage |
| Instancias | Una; varios procesos del mismo equipo pueden compartirlo | Las que se necesiten |
| Si la instancia se pierde | Se pierde lo guardado | Otra instancia retoma lo que estaba en curso |

Con Firestore, cada cambio se escribe solo si el documento sigue como se leyó: ante pedidos simultáneos gana uno y los demás devuelven ese mismo trabajo. Cualquier instancia muestra el avance y el resultado de las demás. Tras 3 tomas sin cerrar, el trabajo queda `fallido` con `intentos_agotados`.

### Archivos

En disco, dentro de `RAD_DIR_DATOS/servicio/archivos/`; en Cloud Storage, con la misma ruta como nombre del objeto.

| Ruta | Contenido |
|---|---|
| `entradas/{solicitud}/{huella}.tar` | Lo recibido: `mensaje.eml`, o `solicitud.json` y `anexos/`. Vive lo que dura el registro del servicio: para reprocesar después, el sistema que llama vuelve a enviar los anexos |
| `resultados/{trabajo}-{intento}.json` | La propuesta o el resultado del trabajo del flujo |

### Tablas en SQLite

Los instantes son segundos desde 1970.

| Tabla | Columnas | Llave e índices |
|---|---|---|
| `trabajos` | `id`, `clave` (solicitud o trabajo del flujo), `huella`, `prioridad` (0 persona, 1 fondo), `estado`, `intentos`, `testigo`, `vence_en`, `creado_en`, `iniciado_en`, `terminado_en`, `error` | `id`. Único por `clave` entre los activos: impide dos trabajos a la vez de lo mismo. Índices por turno y por `clave` |
| `eventos` | `trabajo_id`, `n`, `tipo`, `momento`, `datos` (JSON) | `trabajo_id`, `n` |
| `solicitudes` | `id`, `cliente`, `huella`, `destino`, `recibida_en` | `id` |
| `entregas` | `trabajo_id`, `destino`, `estado`, `intentos`, `proximo_en`, `error` | `trabajo_id` |

### Colecciones en Firestore

| Colección | Documento | Campos |
|---|---|---|
| `servicio_trabajos` | Identificador del trabajo | Los de `trabajos`, sin los vacíos. `turno` ordena la espera y solo existe en turno; `testigo` y `vence_en`, solo en proceso. `entrega` (destino, estado, intentos y error) y `entrega_en`, si hay destino |
| `servicio_trabajos/{trabajo}/avance` | `{desde}-{parte}` | `desde`, `hasta` y `partes` del lote, y `datos`: los eventos en JSON comprimido, en partes de hasta 900.000 bytes |
| `servicio_claves` | Huella de la clave | `clave` y `ultimo`, su último trabajo. El activo, si lo hay, siempre es ese |
| `servicio_solicitudes` | Huella de la solicitud | `id`, `cliente`, `huella`, `destino` y `recibida_en` |

No hay índices compuestos.

## Herramienta de pantalla (`demo/servidor.py`)

Es la API de la [herramienta local de pantallas](../demo/README.md); no es el servicio y no va en la imagen. Solo biblioteca estándar, sin claves: atiende únicamente al propio equipo (el encabezado `Host` debe ser `localhost` o `127.0.0.1`, y las rutas `/api/` rechazan las peticiones que vienen de otro sitio web). Todo `POST` debe venir de la propia página: mismo origen y el encabezado `X-Sesion` con la sesión que se genera en cada arranque. Solo admite `GET` y `POST`. Un caso es un correo de la bandeja y una corrida es un proceso de ese caso (lee, analiza y decide, sin radicar salvo `radicar`).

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
| `POST /api/corridas/{id}/{radicar,cerrar,mover,devolver,liberar}` | Radicar en el gestor documental, cerrar sin radicar, mover el correo, devolverlo o liberar uno por verificar | Solo con un buzón configurado; `radicar` y `mover` exigen su interruptor encendido. `cerrar` acepta la consulta `categoria` (del catálogo `no_corresponde`) y `radicar`, la consulta `tipo_solicitud` (del catálogo de Medicina Laboral) cuando el caso no trae uno radicable | Estado de la radicación |
| `POST /api/reintentar/{reclasificaciones,formulario_web}` | Volver a consultar la réplica para una pestaña | | Estado de la pestaña |
| `POST /api/llaves/{llave}` | Encender o apagar un interruptor | Consulta: `activa=si` | Estado de los interruptores |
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
