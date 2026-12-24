# Arquitectura

Cómo está construido el sistema y cómo decide cada caso. Los nombres, documentos y números de los ejemplos son ficticios.

## Componentes

| Componente | Responsabilidad |
|---|---|
| **Recepción y lectura (P1)** | Reclamo de los mensajes, registro, validación de seguridad, decisión de lectura, fragmentación, extracción de datos con evidencia e indexación. Deja cada solicitud lista para análisis. No pide la sugerencia de la IA ni radica; solo usa vectores de búsqueda y, con `RAD_VISION_REGIONES=true`, la visión sobre recortes dudosos |
| **Base de conocimiento** | Solicitudes, fragmentos indexados, datos extraídos, cola de análisis, casos y coordinación entre instancias. Los originales de los anexos no se guardan: se vuelven a pedir al buzón cuando hacen falta. El historial de decisiones va al registro de auditoría ([Base de conocimiento](#base-de-conocimiento)) |
| **Análisis y radicación (P2)** | Recuperación del contenido de la solicitud, sugerencia de la IA, validación, nivel de confianza, asignación por reglas, radicación por API o envío al formulario de validación de SGDEA, propuesta de las reclasificaciones de PQRD, pendientes y conciliación con la radicación final |
| **API y pantalla de operación** | Operaciones de las personas sobre los casos (consultar, procesar ya, reprocesar, cerrar sin radicar, radicar lo confirmado, interruptores), desde la pantalla integrada en el gestor documental o desde otro sistema, y solicitudes de otros sistemas, que reciben la propuesta sin radicar ([`servicio.md`](servicio.md)) |

Todo corre en un solo microservicio (Cloud Run Service): P1 y P2 son dos tareas periódicas del mismo proceso, cada una con su candado, y la API atiende a la vez ([`servicio.md`](servicio.md#flujo-del-buzón)). Las etapas se coordinan solo por estados en la base de conocimiento: P1 escribe solicitudes, fragmentos, datos extraídos y la cola de análisis; P2 escribe los casos. Las dos escriben en el historial de auditoría. Cuando P1 recibe algo, despierta a P2 sin esperar su intervalo. El comando `procesar` de la línea de comandos ejecuta P1 y luego P2, sobre los mensajes de una carpeta.

![Flujo general](diagramas/flujo_general.svg)

## Canales de entrada

| Canal | De dónde llega | Qué hace el sistema |
|---|---|---|
| Correo | Buzón de Medicina Laboral, por Microsoft Graph | Lee, analiza y radica por API o envía al formulario de validación ([Recepción por correo](#recepción-por-correo)) |
| Reclasificación de PQRD | Réplica de SGDEA en BigQuery, solo lectura | Solo con `pqrd` en `RAD_FLUJOS_ACTIVOS`. Lee y analiza la solicitud como una más y propone aprobar o rechazar; nunca radica ([Reclasificaciones de PQRD](#reclasificaciones-de-pqrd)) |
| Formulario web | Réplica de SGDEA en BigQuery, solo lectura | Llega ya radicado: no se analiza ni se radica. Sirve para que un correo con el mismo pedido no se radique otra vez y para revisar los radicados web recientes de Medicina Laboral ([Formulario web](#formulario-web)) |
| Servicio HTTP | Otros sistemas | Lectura y análisis con avance en vivo; entrega la propuesta y no radica ([`servicio.md`](servicio.md)) |

**Flujos activos.** `RAD_FLUJOS_ACTIVOS` decide qué tipos de gestión atiende el sistema; por defecto, solo Medicina Laboral ([`configuracion.md`](configuracion.md#variables-de-entorno)). Con ese valor entran el correo del buzón y la revisión del formulario web; las reclasificaciones de PQRD quedan fuera. Un caso de un tipo que no está activo se lee y se analiza completo, pero lo automático nunca lo radica: va a una persona con el motivo `no_corresponde_al_area`. La persona decide: lo cierra sin radicar o, con el permiso de radicar, lo radica eligiendo el tipo de solicitud ([Estados del caso](#estados-del-caso)).

Las reglas que impiden radicar dos veces un mismo pedido, dentro de un canal y entre canales, están en [Un pedido, un radicado](#un-pedido-un-radicado).

## Secuencia

```mermaid
sequenceDiagram
    participant C as Canal (buzón o réplica de SGDEA)
    participant P1 as Recepción (P1)
    participant KB as Base de conocimiento
    participant P2 as Análisis (P2)
    participant S as SGDEA
    participant RP as Registros públicos
    participant R as Radicador
    C->>P1: mensaje
    P1->>P1: reclamo · registro · validación de seguridad · lectura
    P1->>KB: solicitud, fragmentos y datos extraídos
    P1->>KB: cola de análisis (versión de lectura 1, o + 1 con lectura nueva)
    Note over P1,P2: tareas del mismo servicio: P1 despierta a P2
    P2->>KB: solicitudes sin caso o con lectura nueva
    P2->>KB: reclamo del caso (vencimiento + versión)
    P2->>P2: sugerencia · validación · nivel de confianza
    opt verificación externa activa y la fuente institucional no confirmó la identidad
        P2->>RP: nombres y tipo por documento · razón social y estado por NIT
        RP-->>P2: registrada · no registrada · sin respuesta
    end
    alt reclasificación de PQRD
        P2->>KB: propuesta: aprobar o rechazar (no se radica)
    else cumple el nivel de confianza
        P2->>S: radicación por API (con la referencia de la solicitud)
        S-->>P2: número de radicado
    else no cumple
        P2->>S: formulario de validación prellenado (con la referencia de la solicitud)
        R->>S: confirma o corrige y radica
    end
    P2->>KB: caso (estado y radicación; conciliado con el número recibido o conciliación pendiente)
    opt conciliación pendiente (formulario, o API con RAD_CONCILIAR_AUTOMATICAS)
        P2->>S: conciliación: consulta de radicados existentes
        S-->>P2: radicado final y valores
        P2->>KB: caso conciliado y comparación por campo
    end
```

## Recepción por correo

Cada mensaje del buzón lleva su estado en categorías con prefijo configurable (`RAD_CORREO_PREFIJO_CATEGORIAS`, `RAD` por defecto). El prefijo y las etiquetas se validan al arrancar: no vacíos, sin `:` y sin repetidos. Las categorías sin el prefijo (las que pone una persona) se conservan; las que lo llevan las administra el sistema.

| Categoría | Significado |
|---|---|
| `RAD:EN-PROCESO:<n>:<proceso>` | Reclamado; `n` cuenta los reclamos desde el último aplazamiento |
| `RAD:REINTENTO:<n>` | Aplazado `n` veces por fallas transitorias |
| `RAD:NUEVA` | Solicitud nueva |
| `RAD:COMPLEMENTO` | Anexos agregados a una solicitud abierta del mismo hilo |
| `RAD:DUPLICADO` | Mismo contenido que otra solicitud, o hilo radicado sin anexos nuevos |
| `RAD:COMPLEMENTO-RADICADO` | Anexos nuevos en un hilo ya radicado |
| `RAD:REVISION:<motivo>` | Revisión humana |
| `RAD:SOLICITUD:<id>` · `RAD:ASOCIADA:<id>` · `RAD:RADICADO:<número>` | Asociaciones |

```mermaid
stateDiagram-v2
    [*] --> Pendiente
    Pendiente --> EnProceso: reclamo (If-Match)
    EnProceso --> Pendiente: falla transitoria (REINTENTO+1)
    EnProceso --> Revision: error del caso · reintentos o reclamos agotados
    EnProceso --> EnProceso: reclamo vencido retomado (n+1)
    EnProceso --> Desenlace: nueva · complemento · duplicado · complemento de radicado
    Desenlace --> [*]: se mueve a la carpeta de procesadas si está configurada
    Revision --> [*]
```

- **Reclamo atómico:** la categoría `EN-PROCESO` se escribe con `If-Match` (ETag); si Microsoft Graph no entrega ETag, la escritura va sin condición. Un 409 o 412 indica que otro proceso cambió el mensaje, y se omite. Un reclamo sin cierre se puede retomar cuando pasan 30 minutos; al llegar a 5 reclamos sin cierre, el mensaje pasa a revisión. Un aplazamiento quita el reclamo, de modo que el contador `n` vuelve a empezar.
- **Fuente de carpeta:** `FuenteCarpeta` lleva los desenlaces y los reintentos en archivos auxiliares de la carpeta (`.procesadas`, `.desenlaces.jsonl`, `.reintentos.json`) en lugar de categorías; sus reclamos viven en la memoria del proceso y no vencen.
- **Cierre:** se relee el mensaje antes de escribir el desenlace; si el reclamo ya no es propio, no se escribe. El desenlace se escribe antes de mover, de modo que viaja con el mensaje (Microsoft Graph cambia el id al mover; se usan ids inmutables y se toma el id devuelto).
- **Deduplicación antes de la IA**, con huellas persistidas en la base de conocimiento (`referencias_recepcion`):
  1. el mensaje ya tiene desenlace: no se lista;
  2. mismo id externo: se reanuda la solicitud registrada, sin crear otra;
  3. mismo contenido (`clave_deduplicacion`): duplicado asociado a la original;
  4. mismo hilo: complemento si la solicitud está abierta; si está radicada, complemento de radicado con anexos nuevos o duplicado sin ellos; si está cerrada sin radicar, no se reabre: el correo entra como solicitud nueva, enlazada al caso cerrado (`hilo_cerrado`), y va al radicador con el motivo `hilo_cerrado_sin_radicar`. Un correo posterior del mismo hilo se suma a esa solicitud nueva mientras siga abierta. Solo suma mensajes y anexos a un caso quien lo envió (la misma dirección, o el remitente original de un reenvío interno) o un buzón de la propia entidad, y nunca un remitente que falla la autenticación del correo: la respuesta de otra dirección entra como solicitud nueva enlazada al caso (`hilo_ajeno`), con el motivo `hilo_de_otro_remitente`, y el caso no cambia;
  5. mismo original por otra vía: el reenvío de un buzón propio (automático de la IA de PQRD o manual de otra área) y el correo que llegó directo se asocian en cualquier orden, dentro de `RAD_TRASLADO_VENTANA_HORAS`. Exigen el mismo remitente original, el mismo asunto normalizado, la hora citada a `RAD_TRASLADO_TOLERANCIA_MIN` y el mismo contenido (un anexo idéntico o el texto del más corto contenido en el otro), para no unir lotes distintos del mismo remitente. Un mensaje cuyo remitente falla la autenticación del correo no se asocia. El segundo queda como duplicado del primero y no se radica; los anexos que solo traía uno se suman al otro. Si el primero ya estaba radicado y el segundo trae anexos nuevos, estos se suben al radicado y el mensaje queda como complemento de radicado (`COMPLEMENTO-RADICADO`);
  6. mismo original que una reclasificación de PQRD ya recibida: el correo queda como duplicado de la reclasificación, con enlace en los dos sentidos, y no se radica solo ([Reclasificaciones de PQRD](#reclasificaciones-de-pqrd)).

  Buscar y registrar las huellas van juntos bajo un candado por remitente y asunto originales, de modo que el original y su reenvío atendidos a la vez no quedan los dos como nuevos. Basta un candado del proceso porque la recepción ya es exclusiva entre instancias (candado `p1` en la base).

  Un duplicado se registra, se marca y va al formulario de validación sin consultar la IA (motivo `duplicado`).
- **Fallas:** las de infraestructura (red, 429, 5xx, credencial, base ocupada) se aplazan hasta `RAD_CORREO_MAX_REINTENTOS`; las del caso pasan a revisión con su motivo. Un correo con más de 50 niveles de partes MIME anidadas no se procesa: pasa a `RAD:REVISION:mime_demasiado_profundo` y la corrida sigue.
- **Presupuestos:** en el servicio no hay tiempo máximo por vuelta: al apagarse deja de reclamar. Una etapa ejecutada por separado solo reclama un mensaje si el tiempo restante alcanza para atenderlo (`RAD_PRESUPUESTO_SOLICITUD_S`); el resto queda sin reclamar. Los mensajes se procesan en flujo; con `RAD_CASOS_A_LA_VEZ` mayor que 1, los de un mismo hilo nunca se atienden a la vez. Mientras uno pesado se lee, los que van llegando se siguen tomando.

## Reclasificaciones de PQRD

Cuando PQRD pide pasar un radicado a Medicina Laboral, la solicitud entra como una más, por el canal `reclasificacion_pqrd`. La fuente es la réplica de SGDEA en BigQuery, en solo lectura (`FuenteReclasificacionesSGDEA`), y se activa con `RAD_REPLICA_SGDEA_PROYECTO` y `pqrd` en `RAD_FLUJOS_ACTIVOS`. El servicio la consulta cada `RAD_PENDIENTES_INTERVALO_S` como trabajo del registro, una sola consulta a la vez en todas las instancias, o cuando una persona pide reintentarla; una etapa P1 ejecutada por separado la recorre después del buzón.

- **Qué se toma:** las solicitudes de `solicitud_reclasificacion` del trámite 8 (PQRD) al 12 (Medicina Laboral) que están en `PENDIENTE` o `EN_PROCESO`. El id externo es `sgdea-reclasificacion:<id>`, sin el estado: pasar de `PENDIENTE` a `EN_PROCESO` no es otra solicitud y no se vuelve a analizar ni a consultar la IA. Siguen pendientes hasta que una persona decide en SGDEA, así que las que ya terminaron la recepción se saltan y el lote (`RAD_LOTE_RECEPCION`) se llena con las que aún no entraron, de la más antigua a la más reciente (páginas de 100, hasta 10). Si ya se decidió entre la lista y la lectura, se omite.
- **Qué entra:** el texto del radicado de PQRD como cuerpo; el asunto y el correo originales, si PQRD lo recibió por correo; y el formulario que PQRD dejó prellenado, como documento propio, «Prellenado por PQRD». Los códigos de SGDEA se traducen a los valores internos. También entran la lista de documentos del radicado de PQRD (nombre, formato y tamaño) y los radicados de Medicina Laboral del mismo afectado, desde 30 días antes del PQRD.
- **Prellenado como evidencia:** sus valores son una fuente propia (`prellenado`, confianza 0,85). Va antes que la lectura del texto y que lo deducido, y después de las fuentes que el campo pone delante de ellas: lo digitó una persona de PQRD sobre los mismos documentos. Si un documento dice lo mismo, el dato queda confirmado con la evidencia del documento. Si dice otra cosa, queda por confirmar, con los dos valores para elegir (`prellenado_distinto_del_documento`). Lo que solo trae el prellenado también queda por confirmar. La propuesta separa lo confirmado, lo corregido, las diferencias, lo completado y lo que falta. El prellenado nunca trae el teléfono ni la dirección del remitente, ni la fecha del dictamen.
- **Ya recibido:** se señala con enlace un radicado de Medicina Laboral del mismo afectado y trámite que llegó del mismo remitente hasta 72 horas antes o después del PQRD. También se enlaza el correo con el mismo remitente original, el mismo asunto normalizado y el mismo contenido, escrito hasta 24 horas antes del PQRD, llegue antes o después de la reclasificación. Se busca con las huellas de traslado de P1: la reclasificación deja la suya en cada tramo de esas 24 horas. La reclasificación no queda como duplicado: se analiza completa y la propuesta no cambia. Si el correo ya estaba radicado, la propuesta lleva el aviso «ya radicado por correo» con su número. Si se radica después, por API o porque la conciliación encuentra el radicado del radicador, P2 agrega en ese momento el número a la propuesta, sin volver a analizarla. Si el correo llega después, queda como duplicado de la reclasificación (motivo `duplicado`) y no se radica solo. Medicina Laboral la aprueba aunque ya haya un radicado; el aviso queda a la vista.
- **¿Corresponde a Medicina Laboral?** Una consulta a la IA, aparte de la clasificación, con el texto, el motivo que dio PQRD, el trámite propuesto, los nombres de los documentos y las 8 reclasificaciones ya decididas más parecidas, cada una con lo que respondió Medicina Laboral. Las instrucciones traen, además, los criterios de lo que no corresponde al área: copias o reenvío de documentos que pide una entidad, recobros y pagos, preguntas por el estado de un caso o reiteraciones, derechos de petición de información, tutelas, solicitudes de otras áreas y comunicaciones solo informativas. Se propone rechazar si la IA dice que no corresponde, con confianza de 0,85 o más, o si Medicina Laboral rechazó al menos 2 de las 8 parecidas.
- **Reclasificaciones parecidas:** las carga `cli cargar-reclasificaciones` desde la réplica, seudonimizadas como los ejemplos de clasificación y sin números de radicado. Se guardan en la tabla `ejemplos_reclasificacion` o en el archivo `RAD_RUTA_EJEMPLOS_RECLASIFICACION`. Quedan fuera los rechazos por trámite, que no dicen nada del contenido: plazo vencido, herramienta que no lo permite o falta de justificación. Un rechazo porque ya estaba radicado cuenta como aceptada. Solo se usan las decididas antes del día de la solicitud. Sin índice, la consulta decide solo con los criterios.
- **Propuesta, nunca radicación:** P2 no asigna, no radica y no publica el formulario. El caso queda en `propuesta` con la decisión sugerida, aprobar o rechazar porque no corresponde a Medicina Laboral, y con su motivo. El radicador aprueba o rechaza en SGDEA.
- **Documentos:** la réplica no trae el contenido de los documentos del radicado de PQRD (están en el almacenamiento de SGDEA) y la tabla `archivos_temporales` no está replicada. La lista se muestra y los documentos se abren en SGDEA.

## Formulario web

El formulario web radica en el momento del envío: el radicado ya existe en SGDEA y no pasa por aprobación. Por eso no entra a P1 ni a P2 como solicitud y el sistema no lo radica ni escribe nada sobre él. La fuente es la réplica de SGDEA en BigQuery, en solo lectura (`FuenteFormularioWebSGDEA`), con el mismo tope de bytes que las demás consultas. Se activa con `RAD_REPLICA_SGDEA_PROYECTO`. Se usa para el cruce con el correo y para revisar los radicados web recientes.

**Cruce con el correo.** Antes de radicar solo un correo, P2 busca en la réplica un radicado web (canal 4 y, si está configurado, creado por `RAD_FORMULARIO_WEB_USUARIO`) del mismo documento del afectado y del mismo tipo de solicitud, hasta 72 horas antes o después de la llegada del correo. Si lo hay, el correo va al radicador con el motivo `duplicado` y el número del radicado web (observación `radicado_web:<número>`). Si la réplica no responde, va al radicador con `fuente_no_disponible`; sin réplica configurada, no se consulta y queda auditado.

**Revisión de los radicados web recientes.** Está activa con Medicina Laboral en `RAD_FLUJOS_ACTIVOS` y la muestra la pestaña «Formulario web» de la pantalla de operación (`GET /v1/replica/formulario_web`, [`servicio.md`](servicio.md#consultas-a-la-réplica)) y de la herramienta local ([`demo/README.md`](../demo/README.md#pestañas-de-la-bandeja)):

- **Qué se toma:** los radicados de Medicina Laboral cuyo remitente tiene canal de radicación «WEB» (id 4), de los últimos `RAD_FORMULARIO_WEB_DIAS` días, con el tipo de solicitud, el remitente, el afectado y la solicitud. Si se da `RAD_FORMULARIO_WEB_USUARIO` (el usuario de sistema del formulario), se marca lo que cargó una persona en ese canal.
- **Datos obligatorios:** tipo de solicitud, tipo de evento, tipo y número de documento del afectado, nombre y municipio del afectado, nombre de quien radica, un correo o teléfono de contacto y la descripción.
- **Datos que no cuadran:** correo sin forma de correo, teléfono fuera de 7 a 12 dígitos, documento con signos o longitud poco usual, nombre con números, descripción de menos de 15 caracteres (salvo en los cargues automáticos de dictámenes, de tipo «Juntas de calificación», que la traen fija) y fecha de dictamen posterior a la radicación.
- **Posibles repetidos:** otro radicado de Medicina Laboral del mismo afectado (mismo tipo y número de documento), por cualquier canal, hasta 72 horas antes o después. Es un aviso: el radicado no cambia.

## Un pedido, un radicado

SGDEA crea un radicado nuevo con cada envío. Estas reglas evitan que un mismo pedido quede radicado dos veces, aunque llegue repetido, por otra vía o por otro canal, en cualquier orden y a la vez:

| Situación | Resultado | Detalle |
|---|---|---|
| El mismo mensaje otra vez (mismo id externo) | Se reanuda la solicitud registrada; no se crea otra | [Recepción por correo](#recepción-por-correo) |
| El mismo contenido por segunda vez | Duplicado asociado a la original: va al radicador sin consultar la IA (`duplicado`) | [Recepción por correo](#recepción-por-correo) |
| Un correo en el hilo de una solicitud abierta, del mismo remitente | Complemento de esa solicitud | [Recepción por correo](#recepción-por-correo) |
| Un correo en el hilo de un caso ya radicado | Con anexos nuevos, se suben al radicado; sin ellos, duplicado | [Recepción por correo](#recepción-por-correo) |
| Un correo en el hilo de un caso cerrado sin radicar, o enviado desde otra dirección | Solicitud nueva enlazada, al radicador (`hilo_cerrado_sin_radicar`, `hilo_de_otro_remitente`); el caso anterior no cambia | [Recepción por correo](#recepción-por-correo) |
| El original y su reenvío desde un buzón propio | Se asocian: el segundo es duplicado del primero y sus anexos se suman | [Recepción por correo](#recepción-por-correo) |
| Un correo y una reclasificación de PQRD del mismo original | La reclasificación se analiza completa y avisa del correo; un correo que llega después es duplicado de la reclasificación | [Reclasificaciones de PQRD](#reclasificaciones-de-pqrd) |
| Una reclasificación y un radicado de Medicina Laboral del mismo afectado, trámite y remitente (72 horas) | Aviso con enlace en la propuesta | [Reclasificaciones de PQRD](#reclasificaciones-de-pqrd) |
| Un correo y un radicado del formulario web del mismo afectado y tipo de solicitud (72 horas) | El correo va al radicador como duplicado, con el número del radicado web | [Formulario web](#formulario-web) |
| Una radicación por API sin respuesta clara | No se reenvía: se verifica por la referencia de la solicitud | [Radicación sin duplicados](#radicación-sin-duplicados) |
| Un caso enviado de nuevo al formulario de validación | El envío reemplaza al anterior | [`integracion_sgdea.md`](integracion_sgdea.md#41-envío-al-formulario-de-validación-pre-radicación) |

## Lectura

Cada anexo pasa primero la validación de seguridad ([`seguridad.md`](seguridad.md#3-validación-de-anexos-paso-1)); solo los bloqueados no se leen (los aptos, con advertencia o en cuarentena sí, estos últimos sin su contenido activo). La lectura tiene dos fases: la prioritaria (cuerpo, campos del formulario y las primeras `RAD_PAGINAS_PRIORITARIAS` páginas de cada anexo) y la completa (el resto). Un anexo sin partes separables (un DOCX, un texto, un CSV o una imagen de un solo cuadro) se lee entero en la fase prioritaria. Los PDF, los libros de hojas de cálculo, las presentaciones y las imágenes de varios cuadros se extraen por bloques de `RAD_PAGINAS_POR_BLOQUE` páginas. Al terminar, la solicitud queda marcada con lectura completa y entra a la cola de análisis.

Cada página se lee con su texto nativo o con OCR, según su calidad:

![Lectura por página](diagramas/lectura_por_pagina.svg)

- Antes del OCR cada imagen de página se endereza si el texto está girado 90, 180 o 270 grados (y, en las imágenes, si está inclinado de 1,5° a 5°); una imagen JPEG o PNG apta se entrega enderezada en su mismo formato.
- Luego se diagnostica sin OCR, en el proceso aislado y en milisegundos: tinta, inversión, altura de la letra, ruido, contraste, luz desigual, tinta de color, reglas de tablas y contorno de la hoja. Una página limpia va tal cual; las demás reciben solo los filtros que su caso necesita:
  - inversión, recorte y corrección de perspectiva de la hoja, y enderezado de hasta 15°;
  - normalización de la iluminación;
  - mediana contra sal y pimienta, y medianas contra ruido fuerte;
  - ajuste de la letra muy pequeña o muy grande, medida en al menos 5 renglones;
  - píxel cuadrado para un fax de 204×98 ppp.
- Quitar la tinta de color (sellos, firmas) o las reglas de tablas, y ampliar, quedan para los reintentos.
- Solo una página sin separación real entre tinta y papel se toma como en blanco. Si trae texto nativo, se acepta con él; si no, no va al OCR y deja el aviso `pagina_en_blanco` en el anexo. La tinta tenue y las fotos oscuras sí van al OCR.
- Tesseract lee con una resolución declarada de 200 ppp; las páginas de PDF que van a OCR se dibujan a 300 ppp, sin pasar del tope de píxeles ni ampliar un escaneo más de 2 veces su resolución. Si la confianza media de una página queda por debajo de 0,60, o Tesseract la lee en columnas, se comparan lecturas reducidas de la página derecha y de cabeza (y girada 90° o 270° si salió en columnas). Un giro que gana por al menos 0,15 de nota se lee completo y se conserva si deja más palabras legibles (confianza ≥ 0,60) que la lectura sin girar. Se busca una sola vez por página.
- Una lectura que trae menos de la mitad de los renglones de texto visibles en la imagen (el mayor entre la original y la filtrada, con al menos 8 renglones) se rechaza como `texto_omitido`, aunque su confianza sea alta.
- Cada página tiene un plazo (`RAD_PRESUPUESTO_OCR_PAGINA_S`) que limita la preparación en el proceso aislado, la espera por un proceso libre y cada llamada al motor; la primera lectura tiene al menos 20 s. Si la preparación agota la memoria del proceso aislado, la página no se envía sin preparar al motor: queda en baja calidad con ese motivo; si agota el tiempo, la página queda sin leer por tiempo (ver abajo). Si lo que se agota es la espera por un proceso libre, la página se lee sin preparar.
- Una lectura se rechaza por confianza media menor que 0,80, más del 10 % de palabras con confianza menor que 0,60, calidad de imagen, forma del texto o texto omitido. Los reintentos son dirigidos: cada uno agrega a la mejor lectura un filtro que el diagnóstico respalda, hasta 2 (uno como máximo con Document AI) y dentro de `RAD_PRESUPUESTO_OCR_PAGINA_S`.
  - Se queda la lectura con más texto útil (palabras del léxico y números bien formados), no la de más confianza. Un filtro que puede borrar contenido (hoja, iluminación, color, reglas) solo gana si iguala ese texto y conserva los campos críticos que ya validaban.
  - No se reintenta lo que otra imagen no arregla: una imagen sin renglones a la vista y casi sin texto (un logo, un sello), un rechazo por vocabulario con confianza alta, una variante que repite el texto de otra o un error del motor que no es de tiempo o memoria.
  - Un tiempo agotado o la memoria del motor pasan a la variante siguiente si queda presupuesto. Si la imagen filtrada falla por otro error, se lee una vez la original.
- **Campos críticos** (con Tesseract): cédula, NIT, siniestro, radicado, fechas y números largos se ubican por sus anclas ("C.C.", "NIT", "siniestro", "radicado") y su forma, y se releen en recortes con tres variantes de imagen y lista blanca de dígitos.
  - Se releen en las páginas rechazadas, con reintentos, con filtros de hoja, ruido o inversión, o con confianza media menor que 0,90; y en cualquier página, si el campo tiene confianza menor que 0,80 o no valida.
  - Una lectura que pasa el validador (DV del NIT, longitudes, fecha válida, radicado propio) se confirma si una variante la repite; si ninguna la repite, queda dudosa.
  - Si no valida y dos variantes repiten un valor válido, solo un NIT cuyo DV cuadra se corrige en el texto. En los demás campos el texto conserva lo leído y el valor queda como propuesta.
  - Un campo propuesto o dudoso manda la página a revisión, con lo leído, la propuesta y el aviso `campo_ocr_propuesto` o `campo_ocr_dudoso`. Un NIT corregido deja el aviso informativo `campo_ocr_corregido`, sin revisión. Si la relectura no ocurre, los campos que no validan o con confianza baja quedan dudosos.
  - La visión, si está activada, lee solo recortes: primero los campos dudosos, luego las líneas dudosas (hasta 50 por página) y las fotos pegadas de baja resolución, con tope de 500 por solicitud. Nunca reemplaza una lectura que valida y, si cambia el texto, la página va a revisión. Nunca se completa un valor que no se leyó.
- **Cédulas fotografiadas o fotocopiadas** (solo con OCR local): el diagnóstico detecta hasta 4 bloques con forma de tarjeta por página; cada uno se lee en 4 variantes (ampliada, ecualizada y dos umbrales locales) y su texto se agrega a la página solo si dos variantes coinciden en un número de documento.
- **Lectura por posición** (imágenes y escaneos con el OCR local): se conserva dónde está cada palabra. Un rótulo y su valor que la imagen separa (al lado, encima o debajo, como en una cédula o un formulario de casillas) quedan juntos en un fragmento de campo, y una tabla sin bordes se arma por filas y columnas en un fragmento de tabla; los dos se pueden citar. Un par que ya está junto en el texto no se repite. Si una cita apunta al documento y no a un fragmento, se toma la línea del texto antes que esos fragmentos.
- Una página idéntica a otra ya leída en el mismo proceso (la misma imagen y el mismo texto) se lee una sola vez; una lectura cortada por tiempo no se reutiliza.
- Una lectura rechazada queda en **baja calidad** (aviso `baja_calidad`, que lleva el anexo a `ilegible`) si tiene un defecto irreparable (imagen borrosa o cortada), si el rechazo no es de confianza o si la confianza es menor que 0,55; si no, se acepta marcada para revisión.
- Una lectura que termina con confianza < 0,80 o con palabras dudosas va a revisión aunque se acepte.
- Un solo grupo de lectores (`RAD_HILOS_OCR`, sin pasar de los núcleos ni de la memoria del contenedor; `radicacion/p1_recepcion/lectores.py`) atiende las páginas de todos los anexos: las solicitudes se turnan página a página, y las páginas restantes entran detrás de las primeras de cada anexo sin esperar a que esas terminen. El texto se entrega en el orden de los documentos, no en el de llegada. Con muchas páginas en turno la extracción espera, para no acumular imágenes en memoria. Con `RAD_LECTURA_DE_FONDO`, la lectura deja un lector libre y cede el turno a lo que una persona está esperando.
- **Texto oculto.** El texto que una persona no ve se quita de lo leído: en PDF, el de letra menor de 2 pt, el invisible fuera de una imagen, las palabras de la capa invisible de un escaneado que no tienen tinta debajo y el blanco sin relleno debajo (`formatos/pdf.py`); en Word, OpenDocument de texto y presentaciones, y RTF, el marcado como oculto, de menos de 2 pt o blanco sin relleno (`formatos/ocultos.py`); en HTML, el que su formato marca como oculto. Si lo oculto de un PDF, Word, OpenDocument o RTF trae datos o instrucciones (aviso `texto_oculto_con_datos`), el anexo queda con `texto_oculto` y el caso va a revisión; si no, solo queda el aviso `texto_oculto_omitido`. Las instrucciones dirigidas a la IA y el Unicode engañoso se buscan con un solo detector (`seguridad/instrucciones.py`) sobre el asunto, el cuerpo, los campos, los anexos y cada fragmento; el fragmento con una instrucción queda sospechoso ([`seguridad.md`](seguridad.md)).
- **Cuerpo del correo.** Se lee la parte de texto, salvo que sea pobre frente al HTML (menos de la mitad de sus palabras, o un relleno como «use un visor HTML»): entonces se lee el texto visible del HTML. El HTML original y la parte de texto apartada pasan la validación de seguridad y no se guardan ([`modelo_datos.md`](modelo_datos.md#solicitudes)). Un correo que sus encabezados marcan como respuesta automática, rebote o acuse se lee y analiza igual, pero nunca se radica solo ([Motivos de revisión](#motivos-de-revisión)).
- El asunto, el cuerpo, el nombre visible de quien envía y los nombres de anexo con letras mal codificadas en el origen (`informaciÃ³n`) se reparan al recibir el correo. Solo se cambian las secuencias que vuelven exactas a su letra; el contenido de los anexos no se toca.
- El OCR cuenta dentro del tiempo de lectura de la solicitud (`RAD_TIEMPO_MAXIMO_SOLICITUD_S`): al vencer se cancelan las páginas pendientes y no se encolan más. Cada anexo envía a OCR como máximo `RAD_MAX_PAGINAS_OCR_ANEXO` páginas o regiones; pasado el tope solo se usa el texto nativo.
- Lo que no se alcanza a leer deja el anexo con lectura `incompleto` y su motivo (`limite_tiempo_solicitud`, `max_paginas_ocr_anexo`); el original se entrega completo a SGDEA y un anexo incompleto no se toma como documento faltante.
- **Lo que no se leyó por tiempo se vuelve a leer** (`radicacion/p1_recepcion/relectura.py`). Una página cuya imagen agota su plazo de OCR o de preparación (aunque tenga texto nativo), o un tramo cortado por el tiempo del documento o de la solicitud, no se leyó por la carga del equipo en ese momento: queda como parte sin leer del anexo, con su contador de intentos, guardada con la solicitud (`anexos[].relectura`). El anexo queda `incompleto` (o `error_lectura` si no tiene nada leído) y el caso sigue a revisión. Las corridas siguientes de P1, después de los mensajes nuevos y con el tiempo que quede, releen hasta `RAD_LOTE_RELECTURA` solicitudes con partes pendientes, las más antiguas primero; nunca en la misma corrida en que se leyeron.
  - Solo se relee lo que falta: las páginas sin leer y el tramo desde el corte (un anexo sin páginas separables, como un DOCX, o con una página sin leer de un documento interno, como un archivo embebido en un PDF, se relee entero). Una página que ya tiene fragmentos no se vuelve a agregar, y lo que se alcanzó a leer de una página sin leer (su texto nativo, o el texto sin una región) no se indexa mientras le queden intentos: se indexa entera cuando se lea.
  - Cada parte tiene `RAD_MAX_INTENTOS_LECTURA` lecturas en total, contando la primera. Una parte releída que vuelve a agotar el tiempo, o cuya relectura no termina por otra causa, suma un intento; un corte que avanza hereda los intentos del anterior. En el último intento se indexa lo que haya y la parte queda agotada: no se vuelve a leer y el anexo sigue `incompleto`.
  - No se relee lo que falló por otra causa (un error del lector, un documento dañado, protegido o no soportado, la memoria del proceso aislado, el tope de OCR del anexo). Tampoco una solicitud ya radicada: sus partes quedan sin pendiente.
  - Si la relectura deja texto o cambia el estado de un anexo, P1 marca lectura nueva y P2 reevalúa el caso: con todo leído el motivo `anexo_sin_lectura_completa` desaparece, y un caso enviado al formulario se reenvía con la información nueva (el reenvío reemplaza el anterior). Si nada cambió (la página volvió a agotar el tiempo), P2 no se entera.
- El texto leído se divide en fragmentos por estructura (título, párrafo, tabla, campo) de hasta `RAD_MAX_CARACTERES_FRAGMENTO` caracteres, con documento, página, origen (`nativo`, `ocr`, `ocr_reintento`, `vision`) y confianza de lectura. Las reglas de P1 extraen los datos clave con su cita literal.

### Formatos que se leen

El tipo se decide por el contenido real del archivo, no por la extensión. Cada documento se lee en un proceso aislado (`RAD_AISLAR_LECTURA`, activo por defecto) con tiempo, memoria, tamaño, páginas y profundidad máximos, con lectores de solo lectura: nada se ejecuta (macros, scripts, campos, objetos OLE, DDE ni JavaScript de PDF), nada se descomprime a disco y no se descarga ningún recurso externo; la única consulta de red es la de revocación de firmas con `RAD_FIRMA_REVOCACION=en_linea`. Un documento con contenido activo se lee igual, sin ese contenido, y su original queda en cuarentena; los de Office 97-2003 (DOC, XLS, PPT) y los libros XLSB quedan siempre en cuarentena. No se leen los programas (ejecutables, instaladores, scripts), los binarios y contenedores OLE no reconocidos, los tipos no permitidos, las bombas de compresión ni lo que excede un límite. Criterios en [`seguridad.md`](seguridad.md#3-validación-de-anexos-paso-1). La lectura reutiliza la validación de cada documento interno en lugar de repetirla. Las imágenes incrustadas de menos de 50.000 píxeles (logos, íconos) en DOCX, ODT, PPTX, ODP y HTML no van a OCR.

| Formato | Se lee | Lector (licencia) |
|---|---|---|
| PDF (incluye PDF/A-3 y portafolios) | Texto por página, OCR de páginas escaneadas o mixtas e imágenes incrustadas como regiones. Los archivos embebidos se validan y se leen como anexos, en el mismo orden de páginas | PDFium vía `pypdfium2` (Apache-2.0/BSD), sin JavaScript; `pikepdf` (MPL-2.0) |
| Imágenes: JPEG/JFIF, PNG/APNG, GIF, BMP, WEBP, AVIF, TIFF y BigTIFF, HEIC/HEIF, JPEG 2000 (JP2, J2K), PSD (imagen compuesta) | OCR por página; en GIF, TIFF, WEBP y PNG animados, un cuadro distinto por página. Al OCR (y a la visión) va la imagen vuelta a dibujar desde sus píxeles: sin metadatos, sin perfil ICC y sin datos agregados al final | Pillow (MIT-CMU), con OpenJPEG, libavif y dav1d (BSD-2) en sus ruedas; `pi-heif` (BSD-3; libheif y libde265 LGPL-3, enlazadas) |
| DOCX, DOCM, ODT | Texto, tablas, encabezados, pies, notas e imágenes pegadas (OCR) en orden | `python-docx` (MIT), `lxml` (BSD-3) |
| DOC y PPT (Office 97-2003) | Texto (en DOC: cuerpo, notas, encabezados, comentarios y cuadros de texto; de cada campo solo su resultado) | Lector propio de la estructura binaria sobre `olefile` (BSD-2) |
| Hojas de cálculo: XLSX, XLSM, XLTX, XLS, XLSB, ODS, CSV, TSV | Una página por hoja, también las ocultas (marcadas "(oculta)"). Cada fila conserva la posición de sus columnas y sale tabulada y con el rótulo de cada celda ("NÚMERO: 1000000001"); el encabezado se busca en las primeras 30 filas con datos (hasta 3 filas de encabezado, que se unen: "DATOS DEL TRABAJADOR / NÚMERO") y las celdas combinadas repiten su valor. Los valores se ven como en la celda: fechas dd/mm/aaaa, formato de número (miles, decimales, porcentaje, ceros a la izquierda) y números largos completos, sin notación científica. Las filas van en grupos del tamaño de un fragmento, cada uno con su encabezado. De las fórmulas se usa el último valor guardado; nunca se calculan | `openpyxl` (MIT) por streaming; XLS con `xlrd` (BSD-3); XLSB con `python-calamine` (MIT) para los valores y un lector propio de los registros binarios del libro para el formato de número y las celdas combinadas; ODS con `lxml` por streaming; CSV/TSV con `csv` (UTF-8, UTF-16 o UTF-32 por marca de orden de bytes, UTF-16 sin marca o, sin ninguna, UTF-8 o Windows-1252; separador detectado) |
| PPTX, PPTM, ODP | Una página por diapositiva, con notas; sus imágenes van a OCR como regiones | `python-pptx` (MIT), `lxml` |
| Pages, Numbers y Keynote (iWork) | La vista previa interna (PDF completo o imagen, leída como anexo) y el texto de los índices IWA (textos y celdas) o del XML de 2009 | Lector propio (Snappy y protobuf) |
| RTF, TXT, XML | Texto visible (en RTF, sin objetos ni instrucciones de campo) | Lectores propios |
| HTML, XHTML (también con extensión .xml, .xht o .shtml), SVG | Texto visible (sin scripts, estilos, marcos, objetos, multimedia ni elementos ocultos; el texto de los formularios se conserva); las imágenes incrustadas en el propio HTML se leen como anexos. SVG: solo el texto | `lxml` |
| EML, MSG, ZIP, 7z, RAR (4 y 5), TAR, GZ, BZ2, XZ (`.tgz`: TAR dentro de GZ), P7M/P7S | Cada documento interno se valida y se lee como un anexo; los enlaces simbólicos y las entradas cifradas no se leen | `email`, `olefile`, `zipfile`, `py7zr` (LGPL-2.1, como biblioteca), `libarchive-c` (CC0) sobre libarchive (BSD-2) restringido a RAR, `tarfile`, `zlib`, `bz2`, `lzma` |

| Estado de lectura del anexo | Significado |
|---|---|
| `leido` | Leído |
| `protegido` | Con contraseña o cifrado (PDF, documento de Office, comprimido o CMS cifrado): se pide la versión sin clave. Antes, cada documento (PDF, ZIP, 7z, Word, Excel o PowerPoint) se intenta abrir con hasta 300 números que suelen usarse como clave: los documentos y NIT del asunto, el cuerpo, el formulario y los nombres de los anexos, el NIT de la propia entidad y, si no abre, los que traen los demás anexos ya leídos. Al abrir se repite la validación de seguridad antes de leerlo; la clave nunca se registra |
| `danado` | No se puede leer por daño de estructura (por ejemplo, RTF con más de 512 grupos anidados: `rtf_anidamiento_excesivo`) |
| `ilegible` | Sin texto utilizable: documento vacío (por ejemplo, una firma P7S desacoplada) o lectura de baja calidad |
| `no_soportado` | Formato sin lector |
| `incompleto` | Lectura cortada por tiempo (de una página, del documento o de la solicitud) o por el tope de OCR, o con una parte que falló después de leer otras. Lo que faltó por tiempo se vuelve a leer en una corrida posterior |
| `error_lectura` | Falla inesperada al leer, original recuperado del buzón que no coincide con el sha256 registrado al recibirlo, o tiempo vencido antes de obtener texto del anexo (se vuelve a leer en una corrida posterior) |
| `bloqueado` | Bloqueado por la validación de seguridad (un programa, un binario no reconocido, un tipo no permitido, una bomba o un límite): no se lee |

Un anexo leído cuyo original quedó en cuarentena (contenido activo neutralizado) tiene estado `leido` y la marca `bloqueado` de la solicitud: su texto se usa y el original no se sube a SGDEA.

**Firmas digitales.** Las firmas de los P7M, P7S y PDF firmados se verifican al leer el anexo, en el proceso aislado y con la fecha de recepción: integridad, algoritmo, vigencia y uso de llave del certificado y, si se configuran, confianza (`RAD_FIRMA_RAICES`) y revocación (`RAD_FIRMA_REVOCACION`). Un P7S se verifica con el anexo de la misma solicitud cuyo contenido coincide con el digest firmado; los anexos con su nombre sin `.p7s` se prueban primero. El resultado es un aviso de lectura por firmante (`firma_valida`, `firma_integra_sin_confianza`, `firma_alterada`, `firma_algoritmo_debil`, `firma_certificado_vencido`, `firma_certificado_no_apto`, `firma_certificado_revocado`, `firma_anomala`, `firma_cobertura_parcial`, `firma_no_verificable`) sin datos del firmante, y no cambia el estado de lectura del anexo: una firma alterada no impide leer el contenido. La verificación usa `asn1crypto` (MIT), `cryptography` (Apache-2.0 o BSD) y `pikepdf` (MPL-2.0). Códigos y criterios en [`seguridad.md`](seguridad.md#firmas-digitales).

**Extensión corregida.** Si la extensión de un anexo no corresponde a su contenido (un `.pdf` que es texto, un ZIP con extensión de documento, un `.docx` renombrado como `.doc` o `.xls`) y el tipo real está permitido y pasa todas sus validaciones, se lee por su tipo real sin revisión humana ni efecto en la confianza, con el hallazgo informativo `extension_corregida`, y se sube a SGDEA (radicación, adjuntos y formulario) con la extensión real y el mismo nombre base (`factura.pdf` que es texto → `factura.txt`). Los casos que se bloquean están en [`seguridad.md`](seguridad.md#4-formatos).

## Cola de análisis

P1 deja cada solicitud en la cola (`cola_analisis`) con una versión de lectura: la primera marca la crea con versión 1 y cada marca siguiente la sube en uno.

| Marca | Cuándo |
|---|---|
| Lista para análisis | Terminó la lectura completa de una solicitud nueva o duplicada |
| Lectura nueva | Un complemento del mismo hilo agregó anexos o texto y P1 los leyó; se marca al terminar la lectura del complemento, sin esperar a que la de la solicitud esté completa. También cuando una corrida posterior relee lo que no se leyó por tiempo y eso deja texto o cambia el estado de un anexo |

P2 atiende las solicitudes sin caso o con una versión de lectura mayor que la que su caso ya evaluó (`casos.lectura_evaluada`), las más antiguas primero. Si la lectura de una solicitud nueva o duplicada se interrumpe por una falla transitoria, la solicitud no entra a la cola hasta que una corrida posterior la complete. Sin información nueva (fragmentos, datos, lectura y anexos) P2 no vuelve a llamar a la IA: registra la versión atendida y sigue.

## Exclusión de corridas

Cada etapa corre en exclusión con un candado por etapa (`p1`, `p2`) en la tabla `candados_corrida`, así cada tabla recibe las escrituras de una sola instancia por etapa:

- La tarea del servicio toma el candado con un vencimiento (`RAD_CANDADO_CORRIDA_S`) y lo conserva mientras la instancia vive: es su turno. Si lo encuentra tomado y vigente, espera `RAD_RECEPCION_INTERVALO_S` y vuelve a intentarlo. Una etapa ejecutada por separado que lo encuentra tomado termina de inmediato con código 0 (evento `RAD-P1-OMITIDA` o `RAD-P2-OMITIDA`).
- Un temporizador propio (hilo en segundo plano) renueva el vencimiento cada tercio de la vigencia, aunque el trabajo principal esté esperando una respuesta (IA, SGDEA, OCR). Una renovación fallida se reintenta antes; si pasa la vigencia menos un sexto sin una renovación exitosa, o si otra instancia tomó el candado tras vencer, la tarea deja de tomar trabajo nuevo (alerta `RAD-P1-CANDADO-PERDIDO` o `RAD-P2-CANDADO-PERDIDO`), suelta el turno y vuelve a intentar tomarlo.
- Al apagarse, el servicio detiene el temporizador y libera el candado; otra instancia lo toma en su siguiente intento. Si la instancia se cae, el candado vence y otra lo toma.
- El candado es la primera barrera. Debajo, cada correo se reclama en el buzón, cada caso con su versión y cada trabajo de la API con su marca: aunque dos instancias trabajaran a la vez, ninguna toma lo que tiene la otra.

## Reclamo de casos

Cada operación sobre un caso (análisis, pendientes, conciliación y las de la API) lo reclama antes: escribe `reclamado_por` (el proceso) y `reclamado_hasta` (15 minutos) exigiendo la versión leída. Toda escritura posterior también exige la versión.

- Dos procesos nunca trabajan el mismo caso: el segundo no logra el reclamo y lo omite (o, en la API, responde `caso_en_proceso`).
- Si un proceso se cae a mitad, su reclamo vence y otro retoma el caso. Al apagarse, el servicio libera los reclamos que tiene.
- Al terminar, el proceso libera el reclamo y registra la versión de lectura atendida.

## Estados del caso

![Estados del caso](diagramas/estados_del_caso.svg)

| Estado (`casos.estado`) | Significado |
|---|---|
| `en_analisis` | P2 reclamó el caso y lo está analizando |
| `asignada` | Cumple el nivel de confianza, o una persona confirmó el caso para radicarlo; área asignada por reglas, a punto de radicar por API |
| `aplazada` | La radicación está en curso o no se completó (SGDEA no disponible, respuesta sin confirmar o error de configuración): se retoma en los pendientes. Cada envío por API se hace desde este estado ([Radicación sin duplicados](#radicación-sin-duplicados)) |
| `radicada` | Radicado por API, asociado al radicado que SGDEA ya tenía para la solicitud, o conciliado con el radicado que creó el radicador |
| `enviada_formulario` | En el formulario de validación de SGDEA: la radicación la decide una persona |
| `esperando_documento` | En el formulario, con un campo obligatorio faltante porque un anexo está protegido, dañado o ilegible, o la solicitud no trae un anexo legible. El formulario muestra el motivo y los anexos afectados. No aplica si el caso tiene `hallazgo_seguridad`, `duplicado` o `no_corresponde_al_area`, y exige la lectura completa |
| `error` | Error propio del caso (no de infraestructura), con alerta `RAD-P2-ERROR-CASO`; se reevalúa con lectura nueva. Una falla transitoria no deja el caso en `error`: queda para la siguiente corrida |
| `propuesta` | Reclasificación de PQRD analizada, con su propuesta de aprobar o rechazar. No se radica: la decisión se toma en SGDEA ([Reclasificaciones de PQRD](#reclasificaciones-de-pqrd)) |
| `cerrada_sin_radicar` | Estado final. Una persona confirmó que no corresponde a Medicina Laboral. No se envía nada a SGDEA, no se concilia, no se reintenta y una lectura nueva no lo reevalúa. La causa queda en `casos.cierre` y en el evento de auditoría `cerrada_sin_radicar` |

- **Formulario de validación:** el caso se envía prellenado y no se espera respuesta: SGDEA radica. Un caso enviado al formulario no se radica por API; si P1 deja lectura nueva, P2 lo reevalúa y el reenvío reemplaza el anterior. Contrato, reintentos y comportamiento sin ruta configurada en [`integracion_sgdea.md`](integracion_sgdea.md#41-envío-al-formulario-de-validación-pre-radicación).
- **Decisión de una persona:** un caso en manos del radicador (`enviada_formulario` o `esperando_documento`, sin radicado ni conciliación) lo decide una persona, también cuando la IA indica que no corresponde a Medicina Laboral o que su tipo no está activo:
  - **Radicar lo confirmado:** con el permiso `casos.radicar`, desde la API o la pantalla de operación, con las correcciones que haga falta y, si el caso no trae un tipo de solicitud radicable, eligiéndolo. El caso pasa a `asignada` y se radica con las mismas garantías que la radicación automática ([`servicio.md`](servicio.md#radicar-lo-confirmado)).
  - **Cerrar sin radicar:** si confirma que no corresponde a Medicina Laboral (el tipo «no corresponde» no tiene código en SGDEA), con el permiso `casos.cerrar`, desde la API, la pantalla de operación o `cli cerrar-sin-radicar SOLICITUD --por USUARIO [--categoria CATEGORIA]`. Repetirlo no cambia nada. Sin categoría, queda la que propuso la IA si no era de Medicina Laboral. No sale nada hacia SGDEA y la conciliación pendiente se cancela.
- **Complemento de radicado:** los anexos que llegan a una solicitud ya radicada (por API o conciliada) se suben como adjuntos del radicado, con el mismo límite de intentos (`RAD_SGDEA_MAX_INTENTOS_ADJUNTOS`). Los bloqueados por seguridad quedan en cuarentena con constancia.
- **Conciliación:** se registra aparte del estado (`casos.conciliacion`): `pendiente`, `conciliada` o `sin_conciliar`.

### Motivos de revisión

Cada caso guarda sus motivos con un código estable (`MotivoRevision`); el formulario de validación y la auditoría los reciben con ese código. Un caso solo se radica por API si no tiene ningún motivo.

| Código | Significado |
|---|---|
| `no_corresponde_al_area` | La clasificación propone otro trámite, «no corresponde» o un tipo de gestión que no está en `RAD_FLUJOS_ACTIVOS`: va primero, el caso nunca se radica solo ni espera documentos. Un correo que sus encabezados marcan como respuesta automática, rebote o acuse (`Auto-Submitted` distinto de `no`, `X-Auto-Response-Suppress`, `Precedence` `bulk`, `auto_reply` o `junk`, `X-Autoreply`, `X-Autorespond`, `multipart/report`, remitente `postmaster` o `mailer-daemon`) se analiza igual y queda como «no corresponde: respuesta automática»; la IA no elige esa categoría. Una persona decide: lo cierra sin radicar (estado `cerrada_sin_radicar`) o lo radica eligiendo el tipo de solicitud |
| `hilo_cerrado_sin_radicar` | El correo llega en el hilo de un caso cerrado sin radicar: no lo reabre y lo revisa el radicador |
| `hilo_de_otro_remitente` | El correo llega en el hilo de un caso que envió otra dirección: no se suma a ese caso (ni su texto ni sus anexos), entra como solicitud nueva enlazada (`hilo_ajeno`) y lo revisa el radicador |
| `remitente_no_autenticado` | El servidor de correo no pudo comprobar el dominio de quien envía (SPF, DKIM y DMARC), o el mensaje dice venir de un buzón propio sin serlo: la dirección no se usa como prueba de nada ([`seguridad.md`](seguridad.md#identidad-de-quien-envía)) |
| `identidad_cambiada` | Una evaluación posterior del caso (un complemento, una relectura) trae otro documento del afectado o de quien envía: el formulario ofrece el nuevo y el anterior |
| `asignacion_automatica_desactivada` | El interruptor `automatico` está apagado o el parámetro `asignacion_automatica_activa` está en `false` |
| `anexo_original_no_disponible` | El original de un anexo ya no está en el buzón o no coincide con la huella registrada al recibirlo: el caso no se radica sin él ([`modelo_datos.md`](modelo_datos.md#originales-de-los-anexos)) |
| `reclasificacion_pqrd` | Reclasificación de PQRD: queda en `propuesta` y la decide el radicador en SGDEA ([Reclasificaciones de PQRD](#reclasificaciones-de-pqrd)) |
| `hallazgo_seguridad` | Anexo bloqueado, instrucción oculta o firma digital alterada, con algoritmo débil, con certificado revocado, anómala o con cobertura parcial ([`seguridad.md`](seguridad.md#firmas-digitales)) |
| `duplicado` | Mismo contenido u original que otra solicitud, incluida una reclasificación de PQRD (`duplicado_de`), o un radicado del formulario web del mismo afectado y tipo de solicitud ([Formulario web](#formulario-web)) |
| `ia_no_disponible` | Ningún proveedor de IA respondió; la causa queda en el evento de auditoría `falla_ia` |
| `sin_sugerencia` | No hay sugerencia válida de la IA: no respondió, su respuesta no traía un JSON utilizable o la solicitud es un duplicado (no se consulta) |
| `tipo_no_determinado` | No se pudo determinar el trámite |
| `subtipo_sin_uso` | Medicina Laboral con el tipo de solicitud «otro» (Genérica en SGDEA): no se radica por API, pero es del área, así que puede quedar en `esperando_documento` |
| `confianza_bajo_umbral` | Confianza del caso o de la clasificación menor que `umbral_confianza` |
| `hallazgos_por_revisar` | Un hallazgo que debe revisar una persona (dato por confirmar, identidad que no coincide, cita rechazada…) |
| `dato_bajo_el_minimo` | Un dato que se radica queda por debajo de `umbral_confianza` aunque la confianza del caso lo alcance |
| `datos_pendientes` | Datos sin evidencia verificable |
| `obligatorio_sin_evidencia` | Falta un campo obligatorio |
| `cita_fragmento_sospechoso` | Una cita apunta a un fragmento con instrucciones ocultas |
| `fuente_no_disponible` | La fuente institucional no respondió |
| `documento_protegido` · `documento_danado` · `documento_ilegible` · `documento_faltante` | Espera de documento (estado `esperando_documento`) |
| `documentos_solo_por_enlace` | La solicitud no trae anexos legibles y el texto remite a documentos detrás de un enlace |
| `anexo_sin_lectura_completa` | Un anexo entregado no se leyó entero: leído en parte (tiempo o páginas agotados), protegido, dañado, de un formato que no se lee o con error. Aunque los obligatorios aparezcan en otros documentos, lo no leído puede cambiar el caso. Los originales se entregan completos a SGDEA |
| `rechazo_dato_sgdea` | SGDEA rechazó un dato; el resumen muestra el campo señalado. Reemplaza los motivos anteriores del caso |
| `radicacion_ambigua` | No se confirmó si el radicado se creó; el resumen advierte posible duplicado. Reemplaza los motivos anteriores del caso |
| `error_analisis` | Error del caso durante el análisis (estado `error`) |
| `identidad_no_confirmada` | El documento existe en la fuente institucional, pero nada confirma que sea la persona o empresa de la solicitud ([Resolución de campos](#resolución-de-campos)) |
| `identidad_en_conflicto` | Otro documento con más respaldo en la solicitud contradice al afectado elegido, o hay otra persona con casos propios escrita en el mismo lugar (el mensaje o los anexos) sin un siniestro que decida; el formulario ofrece ambos como opciones |
| `discrepancia_documento` · `discrepancia_nit` | Dos fuentes dan números de documento distintos; dos NIT distintos, o un NIT que no corresponde a quien envía |
| `lectura_ocr_sin_confirmar` | Documento, siniestro o fecha que se radica leído solo por OCR o visión, sin otra fuente que lo confirme |
| `cita_rechazada` | La IA citó un texto que no soporta su valor y el campo quedó con otro valor |
| `afectado_sin_documento` | Medicina laboral con el afectado de tipo "Ninguno": no hay número que contrastar |
| `posible_acuse_automatico` | Mensaje sin anexos que empieza como un acuse o una respuesta automática, sin el encabezado que lo prueba |
| `registro_publico_nombre_no_coincide` | El nombre de la solicitud no coincide con el del registro público para el documento de una persona ([Resolución de campos](#resolución-de-campos)) |
| `registro_publico_no_registrado` | El documento de una persona no está en el registro público con ningún tipo plausible |
| `registro_publico_cancelada_por_muerte` | La cédula figura cancelada por muerte en el registro de vigencia |

## Resolución de campos

Cada campo de la radicación (`radicacion/campos/esquemas/campos.yaml`) declara sus fuentes en orden de prioridad, y ese orden es propio de cada campo: el documento, por ejemplo, va antes que la fuente institucional en el nombre y después del formulario en el número. Las fuentes posibles son el formulario web, el canal, la fuente institucional, el registro público (con la verificación externa activa), el documento (reglas de P1 e IA, siempre con cita verificada), la clasificación y las derivaciones. Cada campo toma el primer valor utilizable de su lista. Cada valor pasa su validador y recibe una confianza por campo (`radicacion/p2_analisis/capas.py`).

Mientras la IA responde, P2 ya consulta en la fuente institucional lo que no depende de ella: los documentos y NIT que leyeron las reglas de P1 y la entidad del buzón que envía. La validación encuentra esas respuestas en caché.

**Contacto, ubicación y género.** También se leen de la solicitud, con su cita:

| Dato | Va primero | Completa |
|---|---|---|
| Teléfono y correo del afectado | Los registrados | Los escritos |
| Dirección y ubicación | Los registrados | Los escritos |
| Género | El escrito: en la casilla o la historia clínica (también «Edad/Sexo: 60a/M», aunque el borde de la casilla se lea pegado a la letra) y luego el del trato («la señora», «identificada con») | El registrado y, al final, el nombre de pila |

- El género escrito debe estar en una página que nombra al afectado, y el trato debe ir con su nombre. «El trabajador», «el paciente», «identificado con» o «señor(a)» no dicen nada. El nombre de pila solo cuenta si es claro (`radicacion/campos/catalogos/nombres_de_pila.yaml`): queda como deducido, con seguridad de 0,8 como máximo; uno ambiguo o desconocido queda para una persona. Si dos fuentes dicen géneros distintos, el campo queda por confirmar con las dos opciones (`genero_contradictorio`) y el caso no se radica solo.
- Si el teléfono registrado y el escrito difieren, se toma el registrado y el otro queda como opción, sin revisión (`fuente:contacto_distinto:<campo>`); lo mismo con la dirección de una entidad que remite (su membrete o su firma). Si difiere el correo, el campo queda para revisión con ambos como opciones (`contacto_distinto_al_registrado`). Un fijo registrado sin indicativo es el mismo número, y una dirección con las mismas cifras de nomenclatura es la misma.
- Un valor registrado que el validador marca como inválido (un fijo sin indicativo, una dirección sin nomenclatura) se usa como está, con seguridad de 0,85 como máximo, y la pantalla dice por qué.
- Un valor registrado que también está escrito en la solicitud lleva la cita del documento.
- Si la cita de un teléfono o un correo trae otros en la misma línea («a@x.co; b@x.co», «310… - 601…»), los demás quedan como opciones. Un correo del afectado cuyo usuario es el nombre de otra persona de la solicitud (por ejemplo, su apoderado) queda en revisión (`correo_de_otra_persona`).
- Un teléfono, correo, dirección o municipio que solo está en el texto se propone y queda por confirmar (`contacto_solo_en_la_solicitud`), salvo el correo que es el mismo buzón de quien escribe, y el teléfono, correo o dirección que se [repite](#datos-repetidos) en varios documentos.
- Si quien envía es el propio afectado, lo que escribe de sí mismo vale para los dos roles, que quedan con el mismo teléfono, dirección y ubicación, y su buzón personal es su correo (`correo_de_quien_envia`).
- Un municipio que existe en un solo departamento da también el departamento (`departamento_del_municipio`).

### Datos repetidos

Por cada dato se cuentan los documentos distintos de la solicitud que lo traen (`repeticiones.py`), aunque esté escrito de otra forma: un número con puntos o espacios, una fecha en palabras, un nombre sin tildes, una dirección abreviada. Un anexo enviado dos veces cuenta una.

| Documentos | Efecto |
|---|---|
| 1 | Confianza de partida (0,90 la IA y 0,85 las reglas) |
| 2 | 0,95 |
| 3 o más | 0,98 |

- Una lectura de baja calidad deja de ser dudosa si el mismo valor está en otro documento o en una página bien leída.
- Si dos documentos traen valores distintos, gana el que está en al menos dos y en más que el otro; en documento y NIT el caso igual va a revisión (`discrepancia_documento`, `discrepancia_nit`).
- Un contacto repetido queda en firme, salvo que junto a la persona haya otro del mismo tipo igual de repetido.

**Identidad antes que datos.** Encontrar el número de documento en la fuente institucional no basta para tomar sus datos: el número puede estar leído o digitado a un dígito del de otra persona. La persona queda identificada solo con uno de estos contrastes:

| Contraste | Aplica a |
|---|---|
| Nombre completo igual al de la fuente: todos los nombres de pila y todos los apellidos, en cualquier orden, sin tildes ni partículas | Afectado y remitente persona |
| Siniestro de la solicitud que le pertenece en la fuente | Afectado |
| Fecha de nacimiento escrita en la solicitud (formulario o documento) igual a la de la fuente, sin ambigüedad entre día y mes, y además un nombre compatible: las mismas palabras en cualquier orden (la fuente puede poner primero los apellidos), una letra distinta o palabras de menos, con al menos dos palabras en común | Afectado |

El NIP de una tarjeta de identidad no confirma la identidad: trae la fecha de nacimiento del titular del número, sea quien sea, y solo sirve como chequeo de coherencia del número. Una fecha escrita solo con números cuyo día y mes caben en los dos órdenes (05/03) no confirma. La fecha sola, sin un nombre compatible, tampoco: no distingue a dos personas nacidas el mismo día.

Sin ninguno, el caso va al radicador (motivo `identidad_no_confirmada`) y no se copian el contacto, la ubicación ni el género de la fuente. Vale igual para el número del formulario web y para el documento del remitente (apoderado o familiar). Si quien envía es el mismo afectado, su identidad es la del afectado.

**Jerarquía de fuentes y conflicto de identidad.** Cada aparición de un dato pesa según dónde está: formulario web, escrito de quien envía en el cuerpo, texto citado o reenviado y anexo, en ese orden. Si el afectado sale del documento y otro documento de persona aparece en un lugar de más peso (o, en un anexo del mismo nivel, pertenece a alguien con siniestros propios en la fuente y el siniestro no ata el caso a la solicitud), el caso va al radicador (`identidad_en_conflicto`, aviso `otra_persona_con_mas_respaldo`) con los dos números y sus nombres como opciones. No cuentan los números que explica el remitente ni los que están a una edición del elegido, y un afectado que viene del formulario web no se disputa. Se consultan como máximo 4 números ajenos por caso.

**Contraste del nombre.** Se compara palabra por palabra sobre las dos listas, no sobre la más corta:

| Resultado | Ejemplo | Efecto |
|---|---|---|
| Igual | mismas palabras, en cualquier orden | Identifica a la persona y confirma el nombre |
| Una letra distinta | un apellido mal leído o digitado | Revisión (`nombre_difiere_institucional`) |
| Variación de lectura o de escritura | una palabra partida o unida por el OCR o por un salto de línea; la misma palabra con otra grafía del mismo sonido (b/v, s/z, c/s/k, i/y, h muda, letras dobles) o con letras que el OCR confunde (rn/m, cl/d, l/i); la última palabra sin su consonante final; el nombre que sigue en la línea siguiente de la cita | Identifica a la persona y se radica el nombre de la fuente (`fuente:nombre_de_la_fuente:<rol>:palabra_partida`, `otra_escritura`, `final_perdido` o `nombre_en_dos_lineas`). Con otra grafía, el nombre queda en revisión (`nombre_difiere_institucional`). No identifica si la fecha de nacimiento escrita es otra |
| Incompleto, con al menos tres palabras en común y ninguna de más | falta el segundo apellido | Identifica a la persona (afectado: salvo que la fecha de nacimiento escrita sea otra) |
| Incompleto con menos palabras en común, o con palabras de más | nombres de pila sin apellidos; texto del documento pegado al nombre | Revisión (`nombre_incompleto_institucional`) |
| Distinto | otro nombre de pila con los mismos apellidos | Revisión (`nombre_no_coincide_institucional`) |

Una vocal final distinta o de más (Mario/María, Daniel/Daniela) y cualquier otra letra distinta no son variaciones: suelen ser dos personas de la misma familia.

Cuando la identidad está confirmada por el siniestro propio y el nombre de la solicitud falta, está incompleto o tiene una letra distinta, se radica el nombre de la fuente: es el de la persona identificada por el número y el siniestro. Queda la observación `fuente:nombre_de_la_fuente`. Con la fecha de nacimiento como única confirmación, un nombre que no identifica por sí solo no se reemplaza: va a revisión. Un nombre distinto nunca se reemplaza.

**Persona o empresa no encontrada.** Un afectado que no está en la fuente queda como observación (`fuente:persona_no_encontrada`): es la primera vez que radica, no un hallazgo. Un remitente persona que no está queda a la vista del radicador (`fuente:remitente_no_encontrado`) y su contacto, pendiente. Una empresa remitente que no está (los empleadores no están en la consulta de empresas) no limita la confianza de su NIT (`fuente:empresa_no_encontrada`): su contacto sale de otras fuentes o queda pendiente.

**Contacto habitual de la entidad.** Con la réplica de SGDEA (o la fuente local), una entidad remitente que se identifica por NIT, esté o no en la consulta de empresas, trae lo que SGDEA registró en sus últimos 30 radicados: país, departamento, municipio, dirección y teléfono (`contacto_radicado`). El valor más usado de cada dato entra como dato de la fuente, antes que la ficha de la consulta de empresas y que el documento, si está en al menos 5 de esos radicados y en 8 de cada 10 de los que traen el dato (`contacto_habitual_de_la_entidad:<dato>`). Las direcciones y los teléfonos se agrupan ya normalizados. Con menos historia, o sin un valor firme, decide la ficha como siempre. No aplica si la fuente contradice la identidad de la entidad. Si el NIT no está en la consulta de empresas y el registro público no confirma la entidad, el valor se propone igual pero con la advertencia `contacto_de_entidad_no_confirmada`, que lo deja en revisión: el NIT pudo leerse mal.

**Verificación externa.** Con `RAD_VERIFICACION_EXTERNA=true`, lo que la fuente institucional no confirma se contrasta además con registros públicos (`radicacion/p2_analisis/verificacion.py`): personas por tipo y número de documento (nombres registrados y tipo de documento) y empresas por NIT (razón social y estado). Solo se consultan estos datos; nunca el contacto. Se consulta cuando la persona o empresa no está en la fuente, la fuente no confirma su identidad, la fuente no respondió o el tipo de documento es inferido (`RAD_VERIFICACION_CUANDO`). Una persona que la fuente identifica no se consulta.

| Respuesta del registro | Efecto |
|---|---|
| Nombre igual (mismo contraste que con la fuente institucional) | Identidad confirmada (`verificacion:identidad_confirmada:<rol>`): no aplica `identidad_no_confirmada`. El contacto de la fuente institucional sigue sin tomarse |
| Nombre igual, pero la fuente institucional tiene el número con otro nombre (`no_identificada`) | Sigue en revisión (`identidad_no_confirmada`), con la observación `verificacion:registro_difiere_de_la_fuente:<rol>`: SGDEA radica con el nombre de la fuente, y la diferencia la resuelve el radicador |
| Persona: nombre con una letra distinta, incompleto o distinto | Revisión (`registro_publico_nombre_no_coincide`), con la advertencia `nombre_difiere_registro_publico`, `nombre_incompleto_registro_publico` o `nombre_no_coincide_registro_publico` |
| Persona: número no registrado | Revisión (`registro_publico_no_registrado`), con la advertencia `no_registrado_registro_publico` en el documento |
| Empresa: razón social distinta o NIT ausente del registro mercantil | Solo observación (`verificacion:razon_social_distinta:<rol>`, `verificacion:empresa_no_registrada:<rol>`): el registro mercantil no tiene juntas de calificación, entidades públicas ni entidades sin ánimo de lucro, y su razón social legal rara vez es el nombre con que se escribe la entidad |
| Documento que existe, sin nombres (registro de vigencia de la cédula) | Confirma el documento, no la identidad (`verificacion:sin_contraste:<rol>`): el caso sigue como sin verificación. Cédula cancelada por muerte: revisión (`registro_publico_cancelada_por_muerte`); otra cancelación: observación `verificacion:documento_no_vigente:<rol>` |
| Sin respuesta (registro caído, en mantenimiento, tiempo de la solicitud agotado) | El caso sigue como sin verificación (`verificacion:no_disponible`); nunca se bloquea |
| Empresa con estado distinto de activa | Observación `verificacion:empresa_no_activa:<rol>` |

El registro confirma o señala; el nombre se radica como lo escribe la solicitud, que es como lo radica SGDEA: solo se reordenan sus palabras, con su escritura (tildes, eñes), si el registro tiene las mismas en otro orden (fuente `registro_publico`). Nunca se toma la razón social legal ni se agregan o quitan palabras (por ejemplo, un "de" que el registro tiene y la solicitud no). Un tipo de documento inferido se reemplaza por el del registro (`verificacion:tipo_del_registro:<rol>`); uno escrito distinto queda en discrepancia. Si el número no está registrado con el tipo pedido, se prueba con los tipos alternativos (CC, TI, CE, PT, PE, PA) que admite la forma del número, en paralelo, y el primero registrado en ese orden confirma el tipo; si alguno queda sin respuesta y ninguna otra alternativa está registrada, el resultado es sin respuesta, no "no registrado".

| Registro | Clase | Qué responde |
|---|---|---|
| `adres`: Base de Datos Única de Afiliados de la ADRES | Personas (13 tipos de documento) | Tipo de documento, nombres y apellidos, solo si la página trae el mismo número consultado |
| `registraduria`: vigencia de la cédula de la Registraduría | Personas (solo cédula de ciudadanía) | Si la cédula existe y su vigencia; sin nombres |
| `datos_abiertos`: Registro Único Empresarial y Social en datos.gov.co | Empresas | Razón social y estado de la matrícula (la activa, si hay varias); actualización mensual |

La respuesta de la ADRES se interpreta por su formato: la tabla de datos básicos (encontrada) o el panel de no afiliado (no encontrada). Una página que no encaja, o con otro número, es `no_disponible`, nunca una identidad.

Las consultas de un caso van en paralelo, al ritmo de la concurrencia del proceso, que limita cuántas van a la vez y no cuántas se hacen: todos los documentos que lo necesitan se consultan, sin tope de consultas por caso ni por corrida. Cada solicitud HTTP tiene su tiempo máximo, y cada registro tiene su corte de circuito y, si uno no responde, se pasa al siguiente de la cadena (`RAD_VERIFICACION_FUENTES_PERSONAS`, `RAD_VERIFICACION_FUENTES_EMPRESAS`). Las respuestas definitivas (registrada con nombre o razón social, o no registrada) se guardan en caché por huella HMAC del tipo y el número (tabla `verificaciones_externas`), vigentes `RAD_VERIFICACION_VIGENCIA_DIAS`. Nada detiene un caso: sin respuesta, el caso sigue como sin verificación.

**Empresa remitente.** El NIT de quien envía se contrasta con la razón social de la fuente (sin formas societarias), con el catálogo de juntas regionales (`radicacion/p1_recepcion/juntas_regionales.yaml`) y con el dominio del correo del canal.

| | |
|---|---|
| Identifican | La razón social igual a la de la fuente; la junta del catálogo con su NIT; o el NIT escrito en la solicitud junto con un buzón del mismo dominio que el correo de la entidad en la fuente o que uno con que se la ha radicado. El dominio nunca basta solo |
| Contradicen (`discrepancia_nit`, a revisión) | Remite una junta y el NIT es de otra entidad; el NIT es de una junta y remite otra entidad; otra razón social; otro dominio sin razón social que respalde |
| No cuentan | Los proveedores públicos de correo (`palabras.yaml` → `correo_dominios_publicos`), los dominios de la propia entidad y el correo del formulario web, que lo escribe el usuario |

El nombre de una junta sin su departamento no es una contradicción: queda `nombre_junta_incompleto` y el caso va a revisión.

**Quién envía.** El remitente se resuelve en este orden:

| Señal | Efecto |
|---|---|
| NIT del remitente o de la junta que remite, asignado por la IA con su cita | Documento del remitente. Un NIT o una junta que solo leyeron las reglas de P1 no se toman como del remitente cuando hay sugerencia de la IA: una carta menciona otras empresas y juntas (el empleador, la junta que calificó, la propia entidad) y el rol lo decide la IA. La IA puede citar la mención de la junta sin el número: el NIT es el del catálogo de juntas para esa mención |
| Razón social citada, sin NIT escrito | La junta del catálogo que nombra ("Junta de Calificación de Invalidez del X", con o sin "Regional") o la única entidad del registro de la fuente (`empresas_registradas`: juntas, EPS y ARL) con la razón social igual da el NIT, que luego se contrasta como cualquier otro |
| Buzón que envía, sin NIT ni razón social escritos | La entidad a la que se ha radicado casi siempre lo que llegó desde él (la réplica o la fuente local: al menos 5 radicados y 9 de cada 10 al mismo NIT, que esté en el registro de empresas). No aplica si escribe un apoderado o un familiar (`buzon_de_la_entidad`) |
| Nombre visible del buzón que envió | Si es una forma abreviada del nombre del afectado (todas sus palabras están en el nombre del afectado, son al menos dos y empieza por el primer nombre de pila), quien escribe es el afectado. Queda en revisión (`remitente_por_nombre_del_buzon`): ese nombre lo escribe quien envía. Vale aunque escriba desde el buzón de su empleador y la carta traiga el membrete y el NIT de la entidad |
| NIT de una junta mencionada | Es del remitente solo si algo dice que la junta envía: la IA la nombra como remitente, el nombre visible del buzón es el de una junta, o el buzón es el correo que la fuente le conoce, uno con el que ya radicó o uno de esos dominios. Si no, es la junta de la que se habla (la que calificó o a la que se remite el expediente): se descarta y el documento queda pendiente (`nit_junta_no_es_del_remitente`) |
| Nombre citado del encabezado «De:» | No se radica como nombre del remitente (puede ser el de un buzón o un operador), pero sirve para reconocer a la entidad: la junta del catálogo o la entidad registrada con esa razón social da el NIT, y una entidad con ese nombre confirma su NIT. Un nombre distinto en el encabezado no contradice el NIT |
| Razón social escrita justo antes del NIT, sin nombre del remitente | Se toma con su forma societaria, desde el inicio de la línea o el rótulo anterior (":"), sin tope de longitud. Si la fuente institucional no la confirma, queda en revisión (`razon_social_junto_al_nit`) |
| Persona sin documento, que no es apoderada, escribe desde un buzón de un proveedor público | Se registra al afectado como remitente, que es como se radican estas solicitudes, con la calidad de tercero o la relación que diga el texto. Queda en revisión (`remitente_registrado_como_afectado`) |
| Nombre de entidad citado como remitente, sin documento (palabra de entidad en cualquier lugar o forma societaria al final) | Tipo de documento NIT y, si el texto no dice que es apoderado o familiar, remitente tercero; los dos inferidos y en revisión (`tipo_documento_inferido`, `remitente_sin_documento`). El nombre visible del buzón no cuenta: una persona escribe a menudo desde el buzón de una entidad |
| Nombre de la propia entidad (`propios.yaml` → `nombres`) | Es la destinataria: se rechaza como nombre del remitente (`entidad_propia`) |

Una entidad identificada en el registro se radica con su razón social, como SGDEA la conoce (observación `fuente:nombre_de_la_fuente:nombre_remitente:razon_social`).

**Reglas de P1 sin orden fijo.** Las reglas relacionan rótulo y valor en cualquier dirección:
- rótulo antes ("C.C. 1.000.000.001") o después ("1.000.000.001 C.C.", "documento 1.000.000.001 (cédula de ciudadanía)");
- tablas leídas por el título de cada columna, con celdas separadas por '|', tabuladores o los espacios que deja el OCR (número, tipo de documento, siniestro y NIT);
- formularios en líneas: el tipo escrito en otra línea del mismo bloque ("Tipo de documento: …") se vincula al número.

Un NIT con su DV válido y sin la palabra NIT (un membrete) es solo un candidato (`nit_sin_rotulo`): el rol lo decide la IA. Los números se leen con un mismo normalizador al extraer y al verificar una cita: separadores de miles con punto, coma, apóstrofo o guion, espacios alrededor de los puntos, y las confusiones del OCR (O por 0, l o I por 1, S por 5, B por 8) dentro de un número escrito en grupos de miles y formado sobre todo por cifras. Un número corregido así es lectura dudosa y va a revisión. Si el número sigue pegado a lo leído, no se extrae: nunca un valor parcial.

**Corroboración.** Un valor del documento parte de 0,90 si lo cita la IA y de 0,85 si solo lo leyeron las reglas de P1. Sube a 0,95 cuando otra lectura del documento (IA o reglas) da el mismo valor o, en un número o una fecha, cuando el valor aparece en otro lugar de la solicitud, con el mismo normalizador. Dos lecturas de OCR no se corroboran entre sí: la coincidencia entre la IA y las reglas exige que una venga de texto nativo, y la aparición en otro lugar no cuenta si los dos textos salen del OCR de la misma página.

**Contexto estable.** La IA ve los documentos con códigos D1, D2… y los fragmentos con F1, F2…, en el orden de la solicitud; los identificadores internos (aleatorios) no entran al prompt y sus respuestas se traducen de vuelta. El mismo correo leído igual produce el mismo contexto en cada corrida.

**Clasificación en su propio pedido.** La clasificación (trámite y tipo de solicitud) y la extracción de datos son dos pedidos a la IA distintos, en paralelo, sobre el mismo mapa y con las mismas herramientas de solo lectura (`radicacion/p2_analisis/clasificacion.py`). Las instrucciones de la clasificación describen cada trámite y cada tipo de solicitud con el texto de `tipos_gestion.yaml` y piden decidir por lo que la solicitud pide o comunica en su conjunto (escrito de quien envía y anexos oficiales), no por la forma del escrito: un derecho de petición, una queja o un reclamo sobre una calificación, un dictamen, una junta, sus honorarios o un expediente de calificación es de medicina laboral. Lo que opina quien reenvía sobre el área ("no es un trámite de esta área") no cuenta; si el contenido original solo está detrás de un enlace, se clasifica por quién lo envió y su asunto. El trámite, el tipo de solicitud, la justificación y las evidencias salen de la clasificación; los datos, de la extracción. Si la extracción leyó otro trámite, el caso queda en revisión (`revision:tipo_tramite:ia_sin_mayoria`). Si leyó el mismo trámite con otro tipo de solicitud, el tipo de solicitud queda en revisión (`revision:tipo_solicitud:ia_sin_mayoria`) con confianza de 0,6 como máximo. Si la clasificación falla, queda la de la extracción. Cada pedido vota por separado (abajo).

**Casos históricos parecidos.** Con `RAD_EJEMPLOS_CLASIFICACION=true` y un índice cargado ([`operacion.md`](operacion.md#índice-de-ejemplos-de-clasificación)), el pedido de clasificación recibe además los `RAD_EJEMPLOS_CLASIFICACION_K` radicados históricos más parecidos a la solicitud, con el tipo de solicitud y el tipo de remitente con que se registraron en SGDEA, delimitados como datos, y una línea con cuántos se registraron con cada tipo de solicitud. Son referencia, no evidencia: la IA decide por lo que pide o comunica la solicitud; solo cuando encaja en más de un tipo de solicitud (por ejemplo, documentos que se envían para una calificación de origen o de PCL) elige el que tienen los casos parecidos, y nunca los cita. La consulta es el asunto, el cuerpo y los campos de la solicitud, seudonimizados igual que el índice; la búsqueda es la híbrida de la base (exacta, palabras y significado con el puerto `Embeddings`, fusionadas con RRF) y sin coincidencias no devuelve ejemplos. El índice guarda solo texto seudonimizado (sin nombres, documentos, correos, teléfonos, direcciones ni enlaces) y un identificador seudónimo, nunca el número de radicado: ningún dato personal de otro caso llega al prompt. Sin índice, con el índice vacío o con vectores de otro modelo, la clasificación sigue sin ejemplos; el vector de la consulta se pide al servicio de vectores de Vertex AI (sin él, el local) con reintentos ante fallas transitorias (red, cuota, 5xx); si aun así falla, el caso sigue sin ejemplos y queda el evento `ejemplos_no_disponibles`.

**Contraste del tipo de solicitud** (`p2_analisis/contraste.py`). La confianza del trámite y tipo queda alta solo si el texto lo prueba o si así se registró lo parecido:

1. *Quién califica.* Si el formulario de dictamen adjunto nombra como entidad calificadora a una junta y el mensaje o el oficio también la nombran, prueba comunicaciones de juntas. Si califica una EPS, una AFP o una aseguradora, el mensaje o el oficio lo notifican y no nombran a una junta, prueba determinación de origen, aunque el asunto diga «calificación de PCL». La prueba cita la notificación y la entidad calificadora. Si contradice a la IA, se propone el tipo probado, por confirmar y con los dos como opciones.
2. *Lo parecido.* Sin esa prueba, la confianza no pasa de la proporción de los 15 radicados más parecidos que tienen el mismo tipo (mínimo 5; con menos, no cambia). Si otro tipo tiene tantos o más, el caso queda por confirmar con los dos como opciones y la explicación dice cuántos.

Solo aplica a Medicina Laboral: el índice no tiene lo que no corresponde al área. Sin el índice, la confianza es la que declara la IA.

**Votación de la IA.** A la IA se le hace cada pedido (clasificación y extracción) una vez (`votos=1`, con temperatura 0); los dos van en paralelo y son independientes. La clasificación y cada campo toman el valor que trae más de la mitad de las respuestas (comparado sin tildes, mayúsculas ni signos). Sin mayoría en la clasificación, el tipo queda no determinado (`tipo_no_determinado`). Si la mayoría no trae un campo, queda sin valor. Si nadie tiene mayoría en un campo, queda sin valor y en revisión (`revision:<campo>:ia_sin_mayoria`). Si alguna respuesta no llegó y por eso no hay mayoría, lo que acuerdan las que llegaron se conserva, en revisión con ese mismo motivo. Si las respuestas no son unánimes en la clasificación o en un campo de identidad (documentos, NIT, nombres), se piden respuestas de desempate (`desempate`; ninguna por defecto) y se vota con todas. Cada llamada registra sus tokens de entrada, salida y razonamiento (`<proveedor> consumo`), sin contenido.

**Forma de la respuesta.** La respuesta se normaliza antes de validarla (`respuesta_ia.py`): las claves de más se ignoran, los números pasan a texto, un trámite desconocido queda sin determinar y una confianza que no se entiende vale 0. Un dato mal formado se descarta solo él; los demás se conservan y pasan por la misma comprobación de cita.

**Nombres limpios.** Un nombre de persona nunca lleva el tipo ni el número de documento: se quitan al tomarlo de los documentos, del formulario o de la IA ("…, C.C. 1.000.000.001" → el nombre), y el validador rechaza el que aún traiga dígitos. Al final del nombre se quita una sigla escrita como sigla: con punto ("C.C.", "No.") o en mayúsculas dentro de un nombre que no está todo en mayúsculas ("Ana Pérez CC"). Una palabra que puede ser sigla o apellido ("Rosa Pa Gómez", "Laura Gómez No", cualquier sigla en un nombre todo en mayúsculas) se conserva y va a revisión (`contiene_tipo_documento`). Lo mismo un nombre con una palabra de entidad en cualquier lugar o una forma societaria al final ("Gabriel Junta Ospina", "Ana Sá"): revisión con el valor (`parece_razon_social`). Una forma societaria en medio del nombre ("Ana Sá Gómez") no cuenta (`palabras.yaml` → `empresa` y `formas_societarias`).

**Correo del remitente.** Es la dirección real de quien envía: la del remitente original de la cadena (en un reenvío interno, la del primer mensaje), nunca la del buzón que reenvía. De cada entidad se usan el correo de la consulta de empresas de SGDEA y, si está configurada la réplica de SGDEA (`RAD_REPLICA_SGDEA_PROYECTO`), los correos con que se la ha radicado (`correos_radicados`: cuántas veces en sus últimos 30 radicados, cuántas en total y la fecha del último). La fuente local entrega lo mismo desde su archivo:

- Entidad registrada con historia (al menos 5 de sus últimos 30 radicados con correo): gana el correo más usado al radicarla, aunque escriba desde otro buzón, otra área u otro sufijo del mismo dominio. Si el buzón es de la entidad, queda como opción; con menos de 8 de cada 10, la persona elige (`varios_correos_registrados`).
- Entidad registrada sin esa historia: el correo del canal es suyo salvo que su dominio y el del registro sean de organizaciones distintas (un tercero que envía en su nombre, por ejemplo un operador de correspondencia). El mismo dominio con otro sufijo ("entidad.com" y "entidad.gov.co") es de la misma entidad. Si el correo registrado es otro, queda como opción.
- Con un tercero: el correo más usado en los últimos 30 radicados de la entidad, si tiene al menos 5 (`correo_habitual_de_la_entidad`). Si lo usa en menos de 8 de cada 10, la persona elige entre los más usados y el buzón (`varios_correos_registrados`). Sin esa historia, el primer correo escrito en la solicitud con el dominio de la entidad y, si no hay, el del registro.
- Persona: el correo del canal es suyo salvo que el buzón no lleve su nombre y un correo escrito en la solicitud sí (al menos dos palabras del nombre). Por ejemplo, una alcaldía que reenvía la carta de un trabajador con el correo personal de él. Si ese correo no lleva todas las palabras del nombre, puede ser de un pariente o un homónimo: se propone y queda en revisión (`correo_con_parte_del_nombre`).

Cuando el canal es de un tercero queda la observación `correo_del_canal_es_de_un_tercero`. Un correo tomado de un documento conserva su cita literal.

**Reenvíos.** El cuerpo de un correo trae primero la línea "De: Nombre <correo>" del canal, para que el análisis sepa quién escribe. Si el correo llega desde un buzón de la propia entidad (`propios.yaml` → `dominios_correo`), esa línea es "Reenviado desde un buzón de la entidad: Nombre <correo>" y quien lo reenvió no es el remitente: el correo del remitente es el del primer remitente externo de la cadena de encabezados pegados en el cuerpo ("De: … Enviado: …", "El … escribió:"), con la cita de su encabezado (`radicacion/campos/reenvios.py`). Sin un remitente externo en la cadena, el correo del remitente queda pendiente: el buzón interno no es el de quien envía.

**Nombre de la fuente.** Con la persona identificada por su número y su nombre (las mismas palabras en otro orden o con otra escritura, o al menos tres en común si a la solicitud le falta alguna, como el segundo apellido, y la fecha de nacimiento escrita no es otra), se radica el nombre como está en la fuente.

**Tipo de evento.** Exige evidencia escrita: «tipo de evento» con una opción, origen laboral, fecha del accidente o causa. Lo del mensaje manda sobre los anexos. El origen común, un diagnóstico o una mención suelta solo lo sugieren, y dos eventos distintos se confirman con las dos opciones. Sin evidencia queda vacío: no hay valor por defecto.

**Siniestro.** El siniestro de la solicitud se busca entre los siniestros del documento del afectado aunque la persona no esté en la consulta de personas: si le pertenece, queda confirmado y da el tipo de evento. Un número que la cita rotula como otro dato (dictamen, radicado, expediente, caso, acta…) no es un siniestro (`numero_con_etiqueta_de_otro_dato`). Los registros solo comprueban lo que trae la solicitud: si no cita siniestro, el campo queda vacío, no se propone ninguno de los registrados ni se toma de ellos el tipo de evento, y se radica sin número.

**Lecturas del documento.**

- Las reglas de P1 conservan todas las lecturas distintas de un documento de identidad. Otra lectura es una discrepancia (`discrepancia_documento`) si está a una edición del documento elegido (un dígito cambiado, quitado, agregado o dos vecinos invertidos) o si su cita la presenta como la del afectado ("afectado", "trabajador", "calificado"...). Otro número de la carta (quien firma por la empresa, un testigo) no lo es, y tampoco uno que la fuente identifica como otra persona, con un nombre distinto.
- Un número o una fecha leídos por OCR o visión, sin otra fuente que los confirme, quedan con confianza 0,85 (`lectura_sin_confirmar` en `ConfianzaFuentes`). En el documento, el siniestro y las fechas que se radican, además, es motivo de revisión (`lectura_ocr_sin_confirmar`).

**Confianza de un campo con advertencia.** Una advertencia deja el campo en 0,6 como máximo (`revision`). Un aviso que no pone en duda lo leído, solo pide confirmarlo (`evento_sin_siniestro_confirmado`: el tipo de evento está escrito, pero el siniestro no está confirmado), lo deja en 0,85 (`aviso`): con el umbral por defecto (0,90) sigue por debajo y el caso sigue yendo al formulario con las opciones. El teléfono, el correo, la dirección y el municipio de la fuente institucional parten de 0,9 (`contacto_registrado`), no de 0,95: cambian con el tiempo y la solicitud puede traer unos más recientes.

**Confianza del caso.** Es el promedio de la confianza de cada campo obligatorio y de cada campo que se envía a SGDEA con valor, aunque no sea obligatorio (fecha del dictamen, radicado referenciado, siniestro, constancia); un obligatorio vacío cuenta 0. Los hallazgos no la rebajan: cada hallazgo que frena es un motivo para que el caso no se radique sin una persona (`hallazgos_por_revisar`; las observaciones `fuente:*` y `verificacion:*` sin freno solo informan), igual que un dato por debajo del umbral (`dato_bajo_el_minimo`) o una clasificación de la IA por debajo del umbral (`confianza_bajo_umbral`).

**Citas rechazadas.** Una cita de la IA que no se verifica deja siempre su observación. Frena la radicación automática (`hallazgos_por_revisar`) y deja el campo pendiente, salvo que el campo quede resuelto por una fuente verificada con el mismo valor que proponía la IA; entonces tampoco invalida la sugerencia. Un valor distinto, un campo sin resolver o una cita inventada (texto o fragmento inexistente, fragmento de otra solicitud) mantienen el freno; con el campo resuelto, es además motivo de revisión (`cita_rechazada`).

**Motivos de revisión obligatorios.** El umbral de confianza es configurable (de 0,5 a 1), así que las defensas de la identidad y de la lectura no dependen de él: `identidad_no_confirmada`, `identidad_en_conflicto`, `discrepancia_documento`, `discrepancia_nit`, `lectura_ocr_sin_confirmar`, `cita_rechazada`, `afectado_sin_documento`, `registro_publico_nombre_no_coincide`, `registro_publico_no_registrado` y `registro_publico_cancelada_por_muerte` envían el caso al formulario con cualquier umbral.

**Tipo de documento sin número.** Con el tipo "Ninguno" (NG) el número no se exige, pero SGDEA deja sin completar un radicado con ese tipo: el caso no se radica por API y va al formulario. En medicina laboral, un afectado sin documento no se puede contrastar con la fuente: el caso va a revisión (`afectado_sin_documento`). En medicina laboral el afectado es un trabajador y un NIT no se toma como su documento.

## Radicación sin duplicados

SGDEA no deduplica por solicitud: cada envío crea un radicado. Por eso:

- Antes de cada envío el caso se guarda con la radicación **por verificar** (`radicacion_en_curso`). Si el desenlace no alcanza a guardarse (corrida caída, base no disponible, reclamo vencido y retomado por otra corrida), el caso retomado se verifica por la referencia de la solicitud y nunca se vuelve a enviar.
- Si la escritura de esa marca no se confirma (timeout o falla de red al guardar), todavía no hubo envío: se relee el caso y, con la marca escrita, se envía; sin ella, se vuelve a escribir.
- Con `sistema.cabecera_idempotencia` configurada en `radicacion/campos/catalogos/sgdea.yaml`, la radicación lleva además una llave de idempotencia con el id de la solicitud.
- El número recibido se registra (registro estructurado con `numero_radicado` y evento `radicado_recibido` en el historial) antes de guardar el caso.
- Si el guardado falla después de radicar, el caso sigue aplazado por verificar (no pasa a `error`) y se confirma en los pendientes.
- Una excepción inesperada del sistema de radicación tras el envío (respuesta ilegible, por ejemplo) deja el caso por verificar; solo una falla anterior al envío (conexión, circuito abierto, preparación de los documentos) lo deja aplazado para un nuevo intento.
- La verificación busca el radicado por la referencia de la solicitud (`rutas.consultar_por_referencia` en `sgdea.yaml`). Con un radicado único, el caso queda radicado. Sin un radicado único, la verificación cuenta como intento; un error de configuración emite además `RAD-SGDEA-CONFIGURACION` y el caso sigue por verificar. Si la consulta no obtiene respuesta (sin conexión, timeout o 5xx), no cuenta: el estado se conserva para la corrida siguiente. Al agotar `RAD_SGDEA_MAX_VERIFICACIONES` con esa consulta, el caso va al formulario con advertencia de posible duplicado (`radicacion_ambigua`, alerta `RAD-RADICACION-AMBIGUA`). Sin esa consulta configurada (valor por defecto) y con `RAD_REPLICA_SGDEA_PROYECTO`, la verificación busca en la réplica de SGDEA en BigQuery (`VerificacionReplicaSGDEA`, solo lectura, con el tope de bytes) los radicados del usuario creador cuya `descripcion` empieza por la marca, entre una hora antes del envío y una hora después de la consulta. La réplica va unos minutos atrás: durante la primera hora desde el envío, no encontrarlo no cuenta como intento. Agotados los intentos, el caso se envía otra vez solo si la réplica ya trae radicados posteriores al envío; si no los trae, sigue por verificar. Un caso que SGDEA rechaza en tres envíos va al formulario. Varios radicados con la marca van directo al formulario. Sin consulta ni réplica, la primera verificación deja el caso como radicación ambigua.

Tratamiento de cada respuesta HTTP en [`integracion_sgdea.md`](integracion_sgdea.md#31-radicación).

## Corrida de P2

En el servicio, `analisis` corre en cada vuelta de la tarea de análisis, y `pendientes` y `conciliacion` cada `RAD_PENDIENTES_INTERVALO_S`; al apagarse no reclama más casos. Una etapa ejecutada por separado tiene un presupuesto de tiempo (`RAD_TIMEOUT_CORRIDA_S` menos `RAD_MARGEN_CORRIDA_S`), y un caso solo se reclama si queda `RAD_PRESUPUESTO_CASO_S`:

| Fase | Qué hace | Lote | IA |
|---|---|---|---|
| `analisis` | Solicitudes listas o con lectura nueva: radicación por API o envío al formulario | `RAD_LOTE_ANALISIS` | Solo con información nueva |
| `pendientes` | Radicaciones aplazadas (nuevo intento) y por verificar (hasta `RAD_SGDEA_MAX_VERIFICACIONES`); adjuntos sin confirmar, incluidos los complementos de radicado (hasta `RAD_SGDEA_MAX_INTENTOS_ADJUNTOS`); formularios sin envío confirmado con el reintento vencido (sin formulario configurado se cuentan, sin reclamarlos) | `RAD_LOTE_PENDIENTES` por grupo | No |
| `conciliacion` | Radicado final de los casos con conciliación pendiente | `RAD_LOTE_CONCILIACION` | No |

La falla de un caso no detiene la corrida. La fase `analisis` se detiene tras `RAD_FALLAS_PARA_ABRIR_CIRCUITO` fallas transitorias sin un caso atendido con éxito entre ellas; la fase `conciliacion`, tras ese mismo número de fallas seguidas de cualquier tipo; la fase `pendientes` no se detiene por fallas. Si una fase no puede listar o recorrer sus casos, se registra `RAD-P2-FASE-INTERRUMPIDA` y las demás fases siguen. Resumen y alertas en [`operacion.md`](operacion.md#catálogo-de-eventos-y-alertas).

## Conciliación

Alinea la base de conocimiento con la radicación final en SGDEA, sin llamar a la IA y sin campos nuevos en SGDEA. Consultas que usa y su degradación en [`integracion_sgdea.md`](integracion_sgdea.md#42-consulta-de-la-radicación-final).

**Referencia de la solicitud.** Al radicar por API y al enviar al formulario viaja la marca `[RAD-IA:<solicitud_id>]` (`FORMATO_REFERENCIA` en `radicacion/dominio/modelos.py`). En la radicación por API va al inicio del campo de texto configurado (`sistema.campo_referencia`, por defecto `descripcion`) y en el comentario de la trazabilidad; en el formulario de validación, al inicio de `descripcion` y en el campo `referencia`.

**Qué casos se consultan.** Solo los que tienen conciliación pendiente:

| Origen | Conciliación |
|---|---|
| Radicación por API | Queda conciliada con el número de la respuesta, sin consulta. Con `RAD_CONCILIAR_AUTOMATICAS=true` y una consulta de radicados configurada (por número o por documento), queda pendiente para leer el radicado final |
| Formulario de validación | Pendiente desde el envío |

Sin ruta de consulta por número ni por documento, el caso queda con motivo `busqueda_no_configurada`, sin consultar ni vencer (la fase queda deshabilitada, alerta `RAD-CONCILIACION-DESHABILITADA`). Una consulta sin respuesta deja `consulta_no_disponible` (alerta `RAD-CONCILIACION-CONSULTA`) y cuenta como falla de la fase.

**Correlación**, en orden; solo concilia una coincidencia única:

1. número de radicado conocido;
2. marca de la solicitud en los textos del radicado (descripción y trazabilidad);
3. claves naturales: documento del afectado (sin separadores y en mayúsculas, con las letras de los documentos alfanuméricos; el NIT sin dígito de verificación) y fecha del radicado entre la recepción y la recepción + `RAD_CONCILIACION_VENTANA_DIAS` (nunca antes de la recepción; si SGDEA solo informa la fecha, se compara por fecha). El remitente, si se puede comparar, debe coincidir. Con anexos comparables (los del último envío al formulario), todos deben estar en el radicado; sin ellos, además debe coincidir al menos un valor distintivo (número de siniestro, radicado referenciado o fecha de dictamen): el remitente solo no basta. No se usa si otro caso con conciliación pendiente tiene el mismo documento y se recibió dentro de la ventana: es ambiguo. Sin documento del afectado no se buscan radicados.

Antes de los pasos 2 y 3 se descartan los radicados con la marca de otra solicitud y los que ya están asociados a otro caso. Varias coincidencias no concilian: el caso sigue pendiente con motivo `coincidencia_ambigua`. La falla de un caso (incluido su reclamo) cuenta como error y la conciliación sigue con los demás, hasta el corte por fallas descrito en [Corrida de P2](#corrida-de-p2).

**Valores finales.** Llegan con los códigos de SGDEA y se traducen a valores internos con los mismos catálogos de la radicación antes de comparar; un código que no está en los catálogos no se compara (queda en la auditoría como `campos_no_comparables`). Si la respuesta informa el origen (automático o humano), ese es el origen que queda en la conciliación.

**Espera y plazo.** La primera consulta ocurre `RAD_CONCILIACION_ESPERA_INICIAL_S` después del envío; cada consulta sin resultado duplica la espera, hasta `RAD_CONCILIACION_ESPERA_MAXIMA_S`. Vencido el plazo (`dias_maximos_conciliacion`), el caso queda `sin_conciliar` con su último motivo y alerta `RAD-SIN-CONCILIAR`.

**Al conciliar.** El caso guarda el radicado y el expediente finales, el estado final, el usuario, la fecha y los valores finales de los campos, y queda `radicada` si venía del formulario. Los anexos del último envío al formulario quedan como incluidos; los que llegaron después quedan como adjuntos pendientes del radicado. Si el caso se asoció por claves naturales (sin marca), esos anexos no se suben: quedan retenidos con alerta `RAD-ADJUNTOS-INCOMPLETOS` hasta que una persona confirme la asociación, igual que los complementos posteriores. El historial registra qué campos coinciden con lo sugerido y cuáles se corrigieron. El radicado queda visible para la deduplicación por hilo de P1: un mensaje nuevo del hilo es complemento de radicado (con anexos nuevos) o duplicado asociado al radicado (sin ellos).

**Acierto por campo.** `acierto_por_campo` agrega, sobre los casos conciliados, el porcentaje de campos que el radicador no corrigió, por campo. Su uso para ajustar `umbral_confianza` está en [`operacion.md`](operacion.md#uso-para-ajustar-el-umbral).

## Responsabilidad por tipo de decisión

| Decisión | Responsable |
|---|---|
| Qué es cada dato, de qué trámite y de qué tipo de solicitud se trata | IA (semántica), siempre con cita al fragmento de origen |
| Si un dato es válido (formato, rango, dígito de verificación, coherencia con las fuentes) | Validadores por campo |
| Si el caso se radica por API o va al formulario de validación | Nivel de confianza (`umbral_confianza`), motivos de revisión e interruptores `automatico` y `radicar` |
| Radicación de los casos del formulario | Una persona: el radicador en SGDEA o, con el permiso de radicar, desde la API o la pantalla de operación |
| Si un caso que no es del área se cierra sin radicar o se radica | Una persona: lo cierra o lo radica eligiendo el tipo de solicitud, desde la API o la pantalla de operación (o con `cli cerrar-sin-radicar`). Lo automático nunca lo radica |
| Si una reclasificación de PQRD se aprueba o se rechaza | Radicador, en SGDEA; el sistema solo la propone |
| Área responsable | Motor de reglas con catálogos versionados |

## Base de conocimiento

| Almacén | Contenido |
|---|---|
| Solicitudes | Datos del canal, anexos registrados y su estado de lectura (escrita por P1) |
| Fragmentos indexados | Texto por estructura (título, párrafo, tabla, campo), con documento, página y relación padre-hijo |
| Datos extraídos | Valor, campo y evidencia (fragmento y cita literal) |
| Páginas leídas | Origen, estado y confianza de la lectura de cada página (escrita por P1) |
| Lecturas completas | Marca de lectura completa de cada solicitud (escrita por P1) |
| Referencias de recepción | Huellas de deduplicación: id externo, contenido e hilo (escritas por P1) |
| Cola de análisis | Solicitudes listas o con lectura nueva (escrita por P1) |
| Casos | Estado de P2: análisis, reclamo, radicación y conciliación (escrito por P2) |
| Candados de corrida | Un candado por etapa ([Exclusión de corridas](#exclusión-de-corridas)) |
| Verificaciones externas | Caché de los registros públicos por huella del documento o NIT (escrita por P2, solo con la verificación externa activa) |

El historial de decisiones (sugerencias, validaciones, envíos al formulario, radicaciones y conciliaciones) va al registro de auditoría (`RegistroAuditoria`, de solo inserción), un puerto aparte de la base de conocimiento.

**Originales de los anexos.** No se guardan: se validan y se leen en memoria o en un temporal efímero y se descartan; en la solicitud quedan su huella y su procedencia. Para radicar, subir adjuntos, releer o mostrarlos, el puerto `OriginalesAnexos` los recupera del buzón por el id inmutable del mensaje y solo los usa si su `sha256` es el registrado; si ya no están o cambiaron, el caso va a una persona con el motivo `anexo_original_no_disponible`. Detalle en [`modelo_datos.md`](modelo_datos.md#originales-de-los-anexos).

Los catálogos de trámites, áreas, reglas y campos van en la imagen ([`configuracion.md`](configuracion.md#catálogos)). Tablas, columnas y volumen en [`modelo_datos.md`](modelo_datos.md).

**Contexto de la IA: el caso completo, sin recortes de relevancia.** P1 lee el asunto, el cuerpo y cada página de cada anexo, dentro de los límites de [Lectura](#lectura); lo que no alcanza a leer queda marcado `incompleto` para el radicador. La IA recibe siempre el **mapa** de la solicitud (`radicacion/p2_analisis/recuperacion.py`), todo delimitado como datos:

- quién envió el correo y si es un reenvío desde un buzón de la propia entidad;
- el asunto y el cuerpo completo, con la cadena de mensajes reenviados separada (De, fecha, Para, Asunto de cada uno);
- la lista de **todos** los documentos (código D1, D2…, nombre, tipo, páginas y las primeras palabras de cada página);
- **todos** los candidatos de las reglas de P1, con su documento, página y cita.

El texto de los anexos lo consulta la IA, como un *grep*, con dos herramientas de **solo lectura** acotadas a los fragmentos de esa solicitud (`radicacion/p2_analisis/herramientas.py`):

- `buscar(consulta, desde=None)`, que pagina los resultados;
- `leer(documento, pagina=None, parte=None)`, que entrega una página larga por partes.

La primera ronda obliga a consultar. El bucle tiene un tope de rondas y, al agotarlo, se pide la respuesta final. La IA debe buscar en todos los documentos antes de decidir cada campo. Para el afectado y el trámite pesa más el anexo oficial (dictamen, formulario, poder) que el cuerpo reenviado; si dicen cosas distintas lo reporta en `discrepancias`, el campo queda en revisión y el caso no se radica sin una persona (`revision:<campo>:discrepancia_entre_documentos`).

**Verificación de la cita.** La respuesta final tiene esquema fijo y cada dato lleva su cita literal, que se comprueba contra lo leído:

| Caso | Resultado |
|---|---|
| La cita está en otro fragmento de la misma solicitud | Se corrige el puntero |
| La IA corrigió una errata del OCR al citar | La cita pasa a ser el texto leído. Solo en texto de OCR, con a lo sumo una letra distinta cada 15 caracteres y máximo 3 |
| La cita une dos fragmentos y cada parte está escrita | La cita pasa a ser el valor tal como está escrito |
| La cita tiene más de 300 caracteres | Se recorta al primer tramo que contiene el valor y se verifica igual |
| Un "sí" de la constancia de ejecutoria sin una palabra guía (`campos.yaml` → `cita_debe_contener`) | Se conserva en revisión (`cita_sin_palabra_guia`) |
| Un valor de las reglas que sale solo de la presencia de palabras (`campos.yaml` → `alias_presencia`) | Queda vacío, con la observación `reglas:valor_por_presencia_de_palabras`, salvo que la IA lo dé con su cita. Sin la IA se propone en revisión |

El valor no tiene tope al leer la respuesta: lo decide el validador del campo.

**Búsqueda en la base:** la base ofrece búsqueda híbrida (coincidencia exacta, palabras y significado, fusionadas con *Reciprocal Rank Fusion*) limitada siempre a una sola solicitud; el contexto de la IA no la usa. La misma búsqueda, sobre el índice de ejemplos, trae los casos históricos parecidos de la clasificación.

**Enlaces.** Un enlace en el correo o en un anexo no es un riesgo: se registra como dato informativo (`enlace_externo`, "el correo menciona un enlace externo") y ni el sistema ni la IA lo abren. Si la solicitud no trae anexos legibles y el texto remite a documentos detrás de un enlace, el caso va al radicador (`documentos_solo_por_enlace`).

## Puertos y adaptadores

| Puerto | Local | Google Cloud e integración |
|---|---|---|
| `FuenteRecepcion` | `FuenteCarpeta` (JSON, EML) | `FuenteGraph` (Microsoft Graph, permisos de aplicación) y, con `RAD_REPLICA_SGDEA_PROYECTO`, `FuenteReclasificacionesSGDEA` (reclasificaciones de PQRD pendientes, en solo lectura) |
| Radicados del formulario web (sin puerto propio) | — | Con `RAD_REPLICA_SGDEA_PROYECTO`, `FuenteFormularioWebSGDEA` (réplica de SGDEA, solo lectura): cruce de P2 con el correo y pestaña «Formulario web» |
| `RegistroTrabajos` · `RegistroSolicitudes` · `RegistroEntregas` (en `servicio/trabajos.py`; solo el servicio) | SQLite | SQLite en la instancia por defecto; Firestore para varias instancias (se elige con `RAD_SERVICIO_REGISTRO`, no con el ambiente) |
| `Archivos` (contenido y resultados de los trabajos de la API) | `ArchivosDisco` | `ArchivosDisco` en la instancia; con Firestore, `ArchivosGCS` (`RAD_SERVICIO_BUCKET`) |
| Identidad de las personas (`servicio/identidad_sgdea.py`; sin puerto propio) | Sin ms-auth ni claves, la API solo atiende al propio equipo | ms-auth por la red interna (`RAD_MS_AUTH_URL`): usuario y permisos de cada [sesión](servicio.md#sesión-del-sgdea) |
| `OriginalesAnexos` | `OriginalesEfimeros` (temporal del proceso; vuelve a leer la carpeta de entrada) | `OriginalesEfimeros` (temporal de la instancia; vuelve a pedir el mensaje a `FuenteGraph`) |
| `BaseConocimiento` | SQLite (FTS5 + vectores) | BigQuery: el contenido de la solicitud se lee en una consulta y la búsqueda se resuelve en memoria |
| `Embeddings` | Hashing de n-gramas | Vertex AI |
| `RegistroReferencias` · `RelecturasPendientes` · `CandadoCorridas` · `BaseConocimientoConciliacion` | SQLite | BigQuery (los implementa la base de conocimiento) |
| `OCR` | Tesseract (por defecto), Document AI o simulado | Tesseract; Document AI opcional |
| `LectorRegiones` | Visión de la IA en Vertex AI sobre recortes de baja confianza, solo con `RAD_VISION_REGIONES=true` | Igual |
| `ProveedorIA` | Simulado, o la IA en Vertex AI con la identidad de la máquina ([`configuracion.md`](configuracion.md#ia-en-vertex-ai)) | IA en Vertex AI, con la cuenta de servicio y sin claves de API |
| `FuenteInstitucional` (en `p2_analisis/fuentes.py`) | `FuenteInstitucionalLocal` (datos sintéticos de desarrollo) | Consultas de personas y empresas de SGDEA (`FuenteInstitucionalSGDEA`) y, con `RAD_REPLICA_SGDEA_PROYECTO`, los correos y el contacto con que se ha radicado a cada entidad, leídos de la réplica en BigQuery (`HistorialCorreosSGDEA`, solo lectura, filtrado por NIT o por correo). Las dos fuentes entregan la misma forma (`correos_radicados`, `entidades_del_correo`, `contacto_radicado`), así que las reglas deciden igual. Si la réplica falla, se decide como sin ella |
| `VerificadorPersonas` · `VerificadorEmpresas` | Registros simulados (datos sintéticos; solo en local) | Cadena de registros públicos por HTTP (`radicacion/adaptadores/registros/`), en el orden configurado |
| `CacheVerificaciones` | SQLite | BigQuery (los implementa la base de conocimiento) |
| `FormularioValidacion` | Bandeja local (`.datos/bandeja/`) | Formulario de validación de SGDEA (`FormularioSGDEA`) |
| `SistemaRadicacion` | Simulado | API de SGDEA |
| `ConciliacionRadicacion` | Simulada (archivo local) | Consultas de SGDEA (`ConciliacionSGDEA`) |
| `FuenteParametros` (en `parametros.py`) | `ParametrosArchivo` (`parametros.json`) o `ParametrosFijos` | `ParametrosBigQuery` (tabla `parametros_negocio`) |
| `RegistroAuditoria` | `AuditoriaJSONL` (hash encadenado) | `AuditoriaBigQuery` (sello HMAC por evento, solo inserción) |
| `EjemplosClasificacion` | Índice SQLite (`RAD_RUTA_EJEMPLOS`; reclasificaciones: `RAD_RUTA_EJEMPLOS_RECLASIFICACION`) | Tablas `ejemplos_clasificacion` y `ejemplos_reclasificacion` de BigQuery, leídas una vez por corrida y buscadas en memoria |

## Despliegue

Una sola imagen (`Dockerfile`) para el microservicio: `python -m radicacion.app.ejecutar` con `RAD_JOB=servicio` (valor de la imagen) corre la API, la pantalla de operación y, con `RAD_FLUJO=true` (valor de la imagen), la recepción y el análisis. `RAD_JOB=p1` o `p2` corre una sola etapa y termina, solo para operación manual con el servicio detenido; con otro valor termina con código 2. Con `RAD_AMBIENTE=local` se usan los adaptadores locales; con cualquier otro valor, los de Google Cloud. Los ambientes DEV, UAT y PRD los define el despliegue, con configuración por variables `RAD_*` ([`configuracion.md`](configuracion.md)). Recursos, permisos y despliegue en [`despliegue.md`](despliegue.md).

## Seguridad

Validación de anexos, defensa contra la manipulación de la IA, aislamiento, datos personales, auditoría y cadena de suministro en [`seguridad.md`](seguridad.md).
