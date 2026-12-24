# Integración con SGDEA

Contrato con SGDEA: qué servicios llama el sistema de recepción y radicación, qué envía y qué espera recibir. Los ejemplos usan solo datos sintéticos.

## 1. Alcance y flujo

- Solo el análisis (P2) y las operaciones de la API sobre los casos llaman a los servicios de SGDEA. La recepción (P1) no los usa; con `pqrd` en `RAD_FLUJOS_ACTIVOS`, solo lee la réplica de SGDEA en BigQuery para recibir las reclasificaciones de PQRD ([sección 6](#6-réplica-de-sgdea-en-bigquery)).
- Si el caso no tiene ningún motivo de revisión ([motivos](arquitectura.md#motivos-de-revisión); entre ellos, una confianza menor que `umbral_confianza`), el sistema radica por API y registra la trazabilidad y los adjuntos.
- Si tiene alguno, si SGDEA rechaza un dato o si no se puede confirmar que una radicación por API quedó creada, envía el caso prellenado al **formulario de validación de SGDEA**. Allí el radicador confirma o corrige los datos, y SGDEA radica. Una persona con el permiso de radicar también puede confirmarlo desde la API o la pantalla de operación del servicio: entonces el sistema lo radica por API, con las mismas garantías ([`servicio.md`](servicio.md#radicar-lo-confirmado)). Comportamiento sin formulario configurado en la [sección 4](#4-servicios-configurables).
- La decisión del radicador no vuelve al sistema. Después, el sistema **concilia**: consulta en SGDEA la radicación final y la asocia al caso.
- La correlación usa la referencia `[RAD-IA:<solicitud_id>]`, que viaja en campos de texto existentes ([sección 5](#5-restricciones)).
- Durante el análisis, el sistema consulta personas y empresas en SGDEA como fuente institucional (solo lectura) y, con la réplica configurada, los radicados anteriores de cada entidad y los del formulario web ([sección 6](#6-réplica-de-sgdea-en-bigquery)).
- Lo que no corresponde a Medicina Laboral nunca se radica solo. Si una persona confirma que no corresponde, se cierra sin radicar: desde ese momento no se llama a SGDEA por ese caso ([4.1](#41-envío-al-formulario-de-validación-pre-radicación)). Si decide radicarlo, elige el tipo de solicitud.

```mermaid
flowchart LR
    P2[Análisis · P2] --> NC{¿Sin motivos<br/>de revisión?}
    NC -- Sí --> API[Radicación por API<br/>+ trazabilidad + adjuntos]
    NC -- No --> FV[Envío del caso prellenado<br/>al formulario de validación]
    API -- dato rechazado o<br/>radicación sin confirmar --> FV
    FV --> RAD[Radicador confirma o corrige<br/>SGDEA radica]
    API --> SG[(SGDEA)]
    RAD --> SG
    SG -. consulta de la radicación final .-> CO[Conciliación en P2]
    P2 -. personas y empresas .-> SG
```

## 2. Autenticación

**Lo que soporta el cliente**

| Aspecto | Comportamiento |
|---|---|
| Proveedor | Keycloak, endpoint de token del realm (`RAD_SGDEA_TOKEN_URL`) |
| Grant | `client_credentials` (por defecto) o `password` (`RAD_SGDEA_GRANT`) |
| Solicitud de token | `POST` `application/x-www-form-urlencoded` con `grant_type`, `client_id`, `client_secret` (si se configuró), `username` y `password` (solo con `password`) y `scope` (si se configuró) |
| Credenciales | Un cliente por ambiente (DEV, UAT, PRD): `RAD_SGDEA_CLIENT_ID`, `RAD_SGDEA_CLIENT_SECRET`, o `RAD_SGDEA_USUARIO` y `RAD_SGDEA_CONTRASENA`. Los secretos se guardan en un gestor de secretos |
| Respuesta esperada | JSON con `access_token` y `expires_in`. Si falta `expires_in`, se toma 60 s |
| Uso | `Authorization: Bearer <token>` y `Accept: application/json` en todas las llamadas. Un solo token sirve para la API, personas y empresas |
| Renovación | El token se guarda en caché hasta 30 s antes de vencer. Ante un 401, se renueva una vez y se repite la llamada |
| Errores del token | 400, 401, 403, 404, 405, un cuerpo que no es JSON o una respuesta sin `access_token`: error de configuración ([tratamiento](#convenciones-comunes)). Otro código o una falla de red: se reintenta en la siguiente corrida |
| Transporte | Solo `https`, con certificado verificado. No se siguen redirecciones |

## 3. Servicios que se consumen

### Convenciones comunes

- **URL base por servicio y ambiente:** `RAD_SGDEA_URL` (API), `RAD_SGDEA_URL_PERSONAS` y `RAD_SGDEA_URL_EMPRESAS` (sin valor, se usa la de la API). Todas las variables de SGDEA en [`configuracion.md`](configuracion.md#variables-de-entorno).
- **Rutas:** son relativas y se configuran en `radicacion/campos/catalogos/sgdea.yaml`. Los parámetros de ruta (`{id}`, `{nit}`, …) se envían codificados para URL.
- **Respuestas de lista:** el sistema acepta un arreglo, un objeto con la lista en `content`, `data`, `items`, `resultados` o `documentos`, o un objeto solo.
- **Claves de respuesta:** se leen en el orden de preferencia de `sgdea.yaml` → `respuesta` y se toma la primera que tenga valor. Los valores pueden ser texto o número. Los textos vacíos, `"null"` y `"none"` cuentan como ausentes.
- **Tiempo máximo por llamada:** `RAD_SGDEA_TIMEOUT_S` (15 s) para el token, las consultas, la trazabilidad, la reserva y la confirmación de soportes; `RAD_SGDEA_TIMEOUT_RADICACION_S` (60 s) para la radicación, la carga a la URL firmada, los adjuntos y el envío al formulario.

**Manejo de errores, común a todos los servicios**

| Situación | Tratamiento |
|---|---|
| 401 | Se renueva el token y se repite una vez. Si persiste: error de configuración |
| 403 | Error de configuración |
| Error de configuración en la radicación | El caso queda aplazado y se abre el corta-circuitos. Si al retomarlo en la fase de pendientes SGDEA vuelve a rechazar la configuración, se emite la alerta `RAD-SGDEA-CONFIGURACION` ([operación](operacion.md#catálogo-de-eventos-y-alertas)). En la verificación por referencia, ver 4.3 |
| Error de configuración del token, al subir adjuntos o al consultar los documentos de un radicado | Alerta `RAD-SGDEA-CONFIGURACION` en el momento. El tratamiento del caso es el del servicio que hizo la llamada |
| Falla de conexión antes de enviar | Se reintenta de inmediato (2 intentos en total). Si persiste, el caso se aplaza para la siguiente corrida |
| Timeout de lectura, conexión cortada o cuerpo ilegible | Respuesta incierta: el tratamiento depende del servicio (ver cada uno) |
| Fallas seguidas | Tras 5 fallas seguidas se deja de llamar al servicio por 60 s (corta-circuitos; ajustable). Un error de configuración en la radicación abre el corte de inmediato |

### 3.1 Radicación

| | |
|---|---|
| Método y ruta | `POST` `/medicina/radicar-entrada` (`tramites.medicina_laboral.radicar`) |
| Formato | `multipart/form-data` solo con partes de texto: los campos del DTO y una parte `storageIds` por soporte, cargado antes de radicar (3.1.2). SGDEA no acepta otro tipo de contenido (responde 415). Sin `rutas.presign` (null) los archivos viajan en la parte `files`, una vez por archivo |
| Comportamiento de SGDEA | No es idempotente: cada envío aceptado consume un número nuevo. No es transaccional: el número y el radicado se guardan antes de vincular los soportes, generar el comprobante, abrir el caso y enviar el comprobante por correo a `emailRemitente`; una falla tardía responde 400 con el radicado ya creado |
| Tiempo máximo | `RAD_SGDEA_TIMEOUT_RADICACION_S` (60 s) |
| Llave de idempotencia | Opcional: `sistema.cabecera_idempotencia` en `sgdea.yaml` (null por defecto). Con un nombre (p. ej. `Idempotency-Key`), la radicación lleva esa cabecera con el id de la solicitud; el reenvío tras una corrección de formato lleva `<solicitud_id>-2` |
| Alcance | Solo Medicina Laboral tiene ruta de radicación. Los demás trámites van siempre al formulario |

**DTO de radicación: campos de datos (29)**

Obligatorio = el sistema no radica por API sin ese valor: el caso va al formulario.

| Campo DTO | Contenido | Formato | Obligatorio | Catálogo de origen |
|---|---|---|---|---|
| `tipoTramite` | Trámite | Texto fijo: `Medicina laboral` | Sí | `sgdea.yaml` → `tramites.tipo_tramite` |
| `tipoSolicitud` | Tipo de solicitud | Entero | Sí | `tipos_gestion.yaml`: 1 Determinación de origen, 2 Aporte de pruebas, 3 Pérdida de capacidad laboral, 4 Controversia, 5 Comunicaciones de juntas, 6 Copias de expediente, 7 Adición diagnóstica, 8 Otro. El 8 (Genérica en SGDEA) deja el caso sin completar: no se radica por API y va al formulario (`codigo_no_radicable`, `sgdea.yaml` → `no_radicables`) |
| `tipoEvento` | Evento del siniestro | Entero | Sí | `valores.yaml`: 1 accidente, 2 enfermedad |
| `fechaDictamen` | Fecha del dictamen | Solo `dd/MM/yyyy` | No. Sin dato: texto `null` (el campo nunca se omite) | — |
| `radicadoRelacionado` | Radicado al que responde | Texto | No. Sin dato: vacío | — |
| `constancia` | Constancia de ejecutoria o firmeza | `true` / `false` | No. Sin dato: `false`. En SGDEA `true` cierra el caso y lo envía al gestor de forma automática: solo se envía `true` con el tipo de solicitud de juntas (5), la oficina automática (14) y `fechaDictamen`; si no, `false` | `sgdea.yaml` → `constancia` |
| `numeroSiniestro` | Número de siniestro | Texto | No. Sin dato: el campo no se envía (`sistema.omitir_sin_dato`) | — |
| `tipoRemitente` | Relación de quien envía con el afectado | Entero | Sí | `valores.yaml`, con el catálogo del trámite (`codigo_sgdea_por_tramite`). Medicina Laboral: 1 afectado, 2 apoderado, 3 tercero. PQRD: 1 apoderado, 2 tercero, 3 trabajador (quien pide por sí mismo). Ninguno tiene "familiar": un familiar va como tercero. Sin código en el trámite del caso, el caso no se radica por API: va al formulario con el campo señalado (`sin_codigo_sgdea`); nunca se usa el código de otro trámite |
| `tipoDocumentoRemitente` | Tipo de documento de quien envía | Entero | Sí | `tipos_documento.yaml` (ver tabla de tipos) |
| `numeroDocumentoRemitente` | Documento o NIT de quien envía | Texto en mayúsculas, sin puntos, espacios ni guiones, de 15 caracteres como máximo. NIT sin dígito de verificación | Sí. El tipo 12 "Ninguno" no se radica por API: va al formulario (`codigo_no_radicable`) | — |
| `nombreRemitente` | Nombre o razón social | Texto, espacios simples | Sí | — |
| `paisRemitente` | País | Entero | Sí | `divipola_alias.yaml`: Colombia = 425 (único país con código) |
| `departamentoRemitente` | Departamento | Entero: id interno de SGDEA | Sí | `sgdea_ubicacion.csv`: equivalencia DIVIPOLA → id de SGDEA (33 departamentos) |
| `municipioRemitente` | Municipio | Entero: id interno de SGDEA | Sí | `sgdea_ubicacion.csv` (1.121 municipios). Se reconoce por código DIVIPOLA, por nombre oficial o por un nombre común sin ambigüedad (`divipola_alias.yaml`: Cúcuta, Bogotá D.C., Cartagena, Mompox, Tumaco...); un nombre que comparten dos municipios exige el departamento |
| `direccionRemitente` | Dirección | Texto | Sí | — |
| `emailRemitente` | Correo | Texto | Sí | — |
| `telefonoRemitente` | Teléfono | Solo dígitos, número nacional de 10 como máximo | No: sin dato se envía vacío (`si_falta`) | — |
| `tipoDocumentoAfectado` | Tipo de documento del afectado | Entero | Sí | `tipos_documento.yaml` |
| `numeroDocumentoAfectado` | Documento del afectado | Igual que `numeroDocumentoRemitente` | Sí. El tipo 12 "Ninguno" no se radica por API: va al formulario (`afectado_sin_documento`, `codigo_no_radicable`). Sin documento, la conciliación no puede buscar por claves naturales (4.2): solo concilia por la marca de la solicitud | — |
| `nombreAfectado` | Nombre completo | Texto, espacios simples | Sí | — |
| `generoId` | Género | Entero | No. Sin dato: el campo no se envía (`sistema.omitir_sin_dato`) | `valores.yaml`: 2 mujer, 3 hombre, 4 trans, 5 no binario, 6 otro o indeterminado. El 1 (Ninguno) es "sin dato": no se envía |
| `paisAfectado` | País | Entero | Sí | Igual que `paisRemitente` |
| `departamentoAfectado` | Departamento | Entero: id interno de SGDEA | Sí | `sgdea_ubicacion.csv` |
| `municipioAfectado` | Municipio | Entero: id interno de SGDEA | Sí | `sgdea_ubicacion.csv` |
| `direccionAfectado` | Dirección | Texto | No. Sin dato: el campo no se envía (`sistema.omitir_sin_dato`) | — |
| `emailAfectado` | Correo | Texto | No. Sin dato: el campo no se envía (`sistema.omitir_sin_dato`) | — |
| `telefonoAfectado` | Teléfono | Igual que `telefonoRemitente` | No. Sin dato: el campo no se envía (`sistema.omitir_sin_dato`) | — |
| `condicionEspecialId` | Condición especial | Entero | No. Sin dato: el campo no se envía (`sistema.omitir_sin_dato`). Solo la escribe una persona o el formulario web | `valores.yaml` → `condicion_especial`: 1 No aplica … 20 Otra |
| `esLgtb` | LGBTI | `true` / `false` | No. Sin dato: el campo no se envía (`sistema.omitir_sin_dato`). Solo lo escribe una persona o el formulario web | — |

Tipos de documento (`codigo_sgdea`): 1 CC, 2 CE, 3 CD, 4 PPT, 5 PEP, 6 TI, 7 registro civil (NUIP), 8 sociedad extranjera, 9 fideicomiso, 10 NIT, 11 pasaporte, 12 ninguno (no se radica por API). Medicina Laboral y PQRD comparten esta numeración. Entes de control usa otra para algunos tipos (`codigo_sgdea_por_tramite`): 6 pasaporte, 7 TI, 9 NUIP, 10 fideicomiso, 11 NIT, 12 ninguno; los demás coinciden. SGDEA no tiene código para PEP-TUTOR, salvoconducto, certificado de nacido vivo, adulto o menor sin identificación, sin identificación (RIPS) ni documento extranjero: ese valor no se reemplaza por otro código y el caso va al formulario con el campo señalado (`sin_codigo_sgdea`).

Longitudes: el texto se envía completo, sin recortes. Los campos con límite en SGDEA lo declaran en `campos.yaml` (`longitud_sgdea`): número de documento, 15 caracteres; teléfono, 10 dígitos. Un valor más largo (un pasaporte de 16, un teléfono extranjero) no se recorta ni se radica por API: el validador lo deja en revisión (`excede_longitud_sgdea`, `telefono_extranjero`) y, si llega a la radicación, el caso no se envía por API: va al formulario con el campo señalado (`excede_longitud_sgdea`). Un teléfono con el indicativo de Colombia (+57) se envía sin él. Si SGDEA rechaza un campo, el caso va al formulario con el campo señalado.

**Validación de los datos antes de radicar**

Cada valor pasa su validador (`radicacion/campos/`). El resultado es válido, revisión (el valor se conserva y una persona lo confirma; el caso no se radica por API) o rechazo (el valor no se usa).

| Dato | Válido | Revisión | Rechazo |
|---|---|---|---|
| PPT | 7 u 8 dígitos | 6 dígitos | Otra longitud |
| PEP | 15 dígitos | 6 o 7 dígitos (`longitud_no_confirmada`) | Otra longitud |
| NUIP (registro civil) | 10 u 11 dígitos | 9 dígitos (`longitud_no_confirmada`) | Otra longitud |
| Cualquier documento | Hasta 15 caracteres | Más de 15 (`excede_longitud_sgdea`) | — |
| Tipo 12 "Ninguno" | — | Con un número real (`numero_con_tipo_sin_numero`) | Sin número o con relleno (`tipo_sin_numero`): no hay documento que validar |
| NIT sin guion que no es un NIT posible (por ejemplo, 10 dígitos que empiezan por 8 o 9, o 11 que empiezan por 1) | El último dígito es el DV, calculado como la DIAN, de lo que queda y lo que queda es un NIT posible: base + DV. Así se separa también el NIT de una persona natural (cédula + DV). Un remitente sin tipo escrito con ese número se consulta como NIT | El último dígito no cuadra como DV de una base de persona jurídica (`nit_dv_no_confirmado`). Se conserva el número completo: puede ser una base con el DV mal escrito o un número sin DV, y recortarlo podría identificar a otra empresa | — |
| NIT con guion y DV errado | — | `dv_invalido` | — |
| Celular | 10 dígitos que empiezan por 3. El indicativo 3 está asignado completo a la telefonía móvil y se abren bloques nuevos con el tiempo; un bloque que aún no figura en el plan de la librería se acepta y queda marcado (`prefijo_en_plan=no`) | — | Otra longitud |
| Fijo | 10 dígitos: 60 + indicativo + número | 7 dígitos (`fijo_sin_indicativo`): forma anterior al cambio de numeración; se completa con el departamento de la persona o entidad (tabla de la Resolución CRC 5826 de 2019) y, si no se conoce, va a revisión. Si ya está en SGDEA se envía como está, con seguridad de 0,85 como máximo | Indicativos sin asignar |
| Teléfono extranjero | — | `telefono_extranjero`; con más de 10 dígitos, además `longitud_sgdea=excedida` | — |
| Fijo con el indicativo de una cifra, vigente hasta agosto de 2021 (`(1) 555 0123`, `57 4 444 1234`, `091 5550123`) | Se convierte al formato vigente, 60 + indicativo + número (`6044441234`), y queda `indicativo_antiguo=si` | Ocho cifras seguidas sin separar el indicativo (`indicativo_antiguo`): puede ser un documento | — |
| Varios números en el mismo dato (`300… / 601…`) | El primer celular o, si no hay, el primero válido | — | Ninguno válido |
| Prefijos de marcación (`+57`, `0057`, `03`, `0`, `05`, `07`, `09`) y rótulos (`Cel.`, `PBX`) | Se quitan | — | — |
| Teléfono de relleno | — | — | Un solo dígito repetido (`3333333333`, `0000000`) o una secuencia (`1234567`): `telefono_de_relleno` |
| Correo de relleno | — | Parte local de relleno con un dominio real (`no@`, `sin@`, `ninguno@`, `na@`, `correo@`, `xxx@`…): `correo_de_relleno`; puede ser un buzón legítimo | Dominio de relleno (`@sincorreo.com`, `@ninguno.com`…): `correo_de_relleno`. Listas en `palabras.yaml` |
| Documento con forma de relleno | — | Válido para su tipo pero con un solo dígito repetido o una secuencia (`11111111`, `12345678`, `1234567890`): `documento_de_relleno`; puede ser real | — |
| Correo de la propia entidad | Como correo del remitente (marcado `dominio_propio=si`) | — | Como correo del afectado: `correo_de_la_entidad`. Dominios en `propios.yaml` → `dominios_correo` (incluye subdominios) |
| Dirección | Nomenclatura urbana; manzana con casa, lote, apartamento, interior, bloque o local (`MZ 9 CA 9`); rural (vereda, finca, km…). Los guiones largo y corto cuentan como guion; la vía pegada al número (`CRA99`, `CL9`, `AV9`) y el "No." pegado se separan. Se valida sobre la forma normalizada (`KR 87B 19A 21`) y se envía como la escribió la persona | Más de 200 caracteres (`longitud_mayor_a_200`); barrio, casa o lote sin manzana completa (`predio_sin_nomenclatura`); sin números (`sin_numeracion`); otra forma (`nomenclatura_no_reconocida`) | Vacía |
| Nombre de persona | Incluye dos palabras iguales seguidas (apellidos iguales) y formas societarias en medio (un apellido "Sá") | Tres palabras iguales seguidas; letras sueltas, iniciales, nombre incompleto…; palabra que puede ser sigla de documento (`Rosa Pa Gómez`: `contiene_tipo_documento`); palabra de entidad en cualquier lugar o forma societaria al final (`Gabriel Junta Ospina`, `Ana Sá`: `parece_razon_social`). Se envía el valor como lo escribió la persona | Dígitos, signos |
| Nombre del afectado con documento de empresa (NIT, sociedad extranjera, fideicomiso) | Se valida como razón social, no como persona | — | Sin letras, rótulo de formulario |

**DTO de radicación: campos del sistema (6) y archivos**

| Campo | Formato | Valor |
|---|---|---|
| `canalRadicacion` | Entero | Catálogo, por trámite. El canal "Mail - AI" tiene un código distinto en cada trámite, registrado en `sgdea.yaml` → `canal_radicacion`: 5 en Medicina Laboral, 7 en PQRD. Todo trámite con radicación debe tenerlo; si falta, el catálogo no carga |
| `usuarioCreador` | Entero | Configuración del ambiente (`RAD_SGDEA_USUARIO_CREADOR`) |
| `medioRespuesta` | Entero | `1` (`sgdea.yaml`) |
| `autorizacionDatos` | `true` / `false` | `false` (`sgdea.yaml`) |
| `oficina` | Entero | Código de la oficina que asignan las reglas de asignación. La oficina automática (14) cierra el caso en SGDEA: solo viaja junto con la constancia (ver `constancia`); si no, se envía la oficina de respaldo (13) |
| `descripcion` | Texto completo, sin límite de nuestro lado | Empieza por `[RAD-IA:<solicitud_id>]`. Siguen la fecha de recepción, las constancias (anexos no enviados, documentos que ya estaban en SGDEA), el asunto y el cuerpo íntegro. El texto de la persona nunca se recorta |
| `storageIds` | Texto; uno por soporte | Ids de los soportes cargados y confirmados antes de radicar (3.1.2): el soporte de la solicitud (`solicitud.txt`, texto UTF-8 con canal, recepción, remitente, asunto y cuerpo) y los anexos originales. No se envían los anexos bloqueados por seguridad ni los de un formato que SGDEA no admite: quedan como constancia en `descripcion`. Nombres sin rutas ni los caracteres `/ \ < > : " \| ? *`, con un solo punto (el de la extensión), de 90 caracteres como máximo y sin repetidos (`_2`, `_3`) |

**Respuesta esperada (2xx)**

```json
{ "id": 100001, "idRadicado": "ENT20260000000001", "estado": "Radicación", "documentoEntradaId": "3f6c2a9e-…" }
```

`estado` es un texto de catálogo de SGDEA: el sistema no decide nada con él.

| Dato | Claves que se leen, en orden |
|---|---|
| Número de radicado | `idRadicado`, `numeroRadicado`, `radicado` |
| Id interno del radicado (para la trazabilidad y los adjuntos) | `id` |

**Errores**

| Respuesta | Tratamiento |
|---|---|
| 2xx con número | Radicado. Luego se crea la trazabilidad (3.2). Con `storageIds`, SGDEA vincula los soportes al radicar (si falla, responde 400); 3.3 y 3.4 se usan para los archivos que viajan en `files`, para los anexos que llegan después (complemento) y tras una verificación por referencia (3.1.1) |
| 2xx sin número o con un cuerpo ilegible | Por verificar (3.1.1) |
| 400/422 | Toda falla de la radicación llega como 400, también las que dejan el radicado creado. El sistema lee el código (`code`) y la causa (`message`, sin el prefijo "Error al radicar entrada:") del cuerpo JSON; si el cuerpo no es JSON, busca un código con la forma `LETRAS-LETRAS-NNN` en los primeros 8.000 caracteres. Decide con `sgdea.yaml` → `errores`: |
| · código de validación previa (`ML-VALIDATION-…`, `GLOBAL-MULTIPART-…`, `GLOBAL-HTTP-…`) | Nada quedó creado. Se buscan en el cuerpo los nombres de los campos del DTO. Aplica **una** corrección de formato y reenvía: teléfono solo con dígitos; con la parte `files`, nombres de archivo de 60 caracteres como máximo. El texto de los campos no se altera nunca (tildes, eñes, mayúsculas). Si no hay corrección o el error persiste, el caso va al formulario con los campos señalados |
| · `ML-RADICAR-0001`, otro código o sin código | El radicado pudo quedar creado: por verificar (3.1.1). No se reenvía sin comprobar antes que el radicado no existe (3.1.1) |
| · `ML-RADICAR-0001` con una causa que SGDEA confirme como previa a crear el radicado | Se registra en `errores.causas_de_dato` (el caso va al formulario con esos campos) o en `errores.causas_de_configuracion` (error de configuración). Las dos listas vienen vacías: mientras SGDEA no confirme qué causas ocurren antes de crear el radicado, toda causa queda por verificar |
| 409, o 400/422 con "ya existe", "already exists" o "duplicad…" | Se busca el radicado por la referencia (4.3) y se asocia. Si no se encuentra, queda por verificar |
| 408, 429 | Aplazado para la siguiente corrida |
| 404, 405, otros 4xx | Error de configuración (ruta, permisos): aplazado ([tratamiento](#convenciones-comunes)) |
| 5xx, timeout de lectura o conexión cortada tras enviar | Por verificar. No se reenvía sin comprobar antes que el radicado no existe (3.1.1) |
| Antes de enviar: trámite sin ruta de radicación, dato obligatorio sin código, anexo sin original o soportes que superan los límites | Nada se envía: el caso va al formulario con el campo señalado. Sin oficina o sin canal en el catálogo: error de configuración. Una falla al preparar el envío: aplazado |

**3.1.1 Por verificar.** Antes de cada envío el caso se guarda como por verificar (`radicacion_en_curso`): si el proceso se corta durante el envío, queda así y no se reenvía. Con el circuito abierto el caso queda aplazado; una falla inesperada de la llamada, por verificar. Cada vez que la fase de pendientes retoma el caso, se consulta el radicado por la referencia (4.3). Un resultado único se asocia al caso como radicado. Si no lo hay, la consulta cuenta como un intento; con la ruta `consultar_por_referencia`, al llegar a `RAD_SGDEA_MAX_VERIFICACIONES` (3) intentos el caso va al formulario con la advertencia `posible_duplicado` (alerta `RAD-RADICACION-AMBIGUA`). Sin la ruta `consultar_por_referencia`, la verificación se hace en la réplica de SGDEA en BigQuery si está configurada (`RAD_REPLICA_SGDEA_PROYECTO`): radicados del usuario creador con la marca al inicio de `descripcion`; en la primera hora desde el envío no encontrarlo no cuenta como intento, porque la réplica va unos minutos atrás. Agotados los intentos, el caso se envía otra vez solo si la réplica ya trae radicados posteriores al envío: lo que no está en ella no se creó. Si no los trae, sigue por verificar. Un caso que SGDEA rechaza en tres envíos va al formulario. Sin ruta ni réplica, el caso va al formulario en la primera verificación.

**3.1.2 Carga previa de soportes.** Los bytes no viajan en la radicación. Antes de radicar, una vez por intento de radicación (la corrección de formato reutiliza los mismos `storageIds`):

1. `POST` `/api/v1/documentos/presign` (`rutas.presign`), JSON: `modulo` `MEDICINA`, `origenTipo` `RADICACION_TEMP`, `origenId` 0, `tipoDocumento` `ENTRADA`, un `correlationId` nuevo (`TMP-<uuid>`) y por archivo `nombre`, `contentType` y `tamanoBytes`. Debe responder 200 con un elemento por archivo, en el mismo orden, con `storageId` y `putUrl` (URL firmada https; si trae `nombre`, debe coincidir), o `rechazado: true` con el `motivo`. Una respuesta incompleta o sin destino es un error de configuración.
2. `PUT` a cada `putUrl` con el archivo como cuerpo y el mismo `Content-Type` declarado. Sin credenciales.
3. `POST` `/api/v1/documentos/confirm` (`rutas.confirmar_documento`) con `{"modulo":"MEDICINA","storageId":…}` por archivo. Aquí SGDEA valida el contenido real (vacío, no corresponde a la extensión, ejecutable, PDF con JavaScript). Solo un 200 confirma.

Límites (`sgdea.yaml` → `almacenamiento`): 50 MB por archivo, 50 MB y 30 archivos por radicación, y las extensiones admitidas. Un anexo de una extensión no admitida no se envía y queda como constancia en `descripcion`. Si los soportes superan los límites, si SGDEA rechaza uno al reservarlo o al confirmarlo, el caso va al formulario (`anexos_superan_limite`, `anexo_rechazado_por_sgdea`, `anexo_no_valido_para_sgdea`): nada quedó radicado. Un 5xx, 408, 429, una falla de red o un 400 de la confirmación que pide intentar de nuevo aplaza el caso a la siguiente corrida, con una reserva nueva; otro código (p. ej. un 403 de la URL firmada) es un error de configuración. El soporte `solicitud.txt` se declara `text/plain`.

**Formato de error.** Todas las respuestas de error llegan con este cuerpo:

```json
{ "status": 400, "error": "Bad Request", "message": "Error al radicar entrada: No se encontró la oficina",
  "path": "/medicina/radicar-entrada", "code": "ML-RADICAR-0001" }
```

### 3.2 Trazabilidad

| | |
|---|---|
| Método y ruta | `POST` `/trazabilidad/crear` (`rutas.trazabilidad`), cuerpo JSON |
| Cuándo | Justo después de una radicación por API con número |

```json
{
  "proceso": "ML100001",
  "secuencia": "ENT2026000001",
  "estado": "Por asignar",
  "descripcion": "Radicación automática radicó el caso ENT2026000001",
  "comentario": "Radicación automática [RAD-IA:sol_3f9a1c0d2b7e4a56]",
  "nombre": "Radicación automática",
  "accion": "Radicación automática radicó el caso ENT2026000001",
  "tramite": "Medicina Laboral"
}
```

- `proceso` = `proceso_trazabilidad` (`ML`) + el id interno del radicado (o, si no llegó, el número).
- `descripcion`, `nombre` y `accion` son textos fijos y cortos del sistema (`sistema.trazabilidad` en `sgdea.yaml`) con el número del radicado; `comentario` es el texto fijo más la marca `[RAD-IA:<solicitud_id>]`. La trazabilidad no lleva texto de la persona ni la lista de anexos no enviados: esa lista va completa en la `descripcion` del radicado.
- Errores: un 2xx confirma la creación. Cualquier otra respuesta queda anotada en el caso (`trazabilidad_no_creada`) y no se reintenta. La referencia se conserva en `descripcion` del radicado.

### 3.3 Documentos del radicado

| | |
|---|---|
| Método y ruta | `GET` `/medicina/documentos/{id}` (`rutas.documentos_radicado`), `{id}` = id interno del radicado |
| Para qué | Confirmar que los adjuntos quedaron cargados y, en la conciliación, comparar los anexos |
| Campos leídos | Por documento: `id` o `idDocumento`, y `nombre` o `nombreDocumento` |
| Comparación | Por nombre, sin tildes, mayúsculas ni signos. Si SGDEA renombra los archivos, basta con que tenga tantos documentos propios como los enviados. Los que genera SGDEA al radicar se reconocen por el prefijo `ENT` |
| Errores | Cualquier código distinto de 200: adjuntos sin verificar. Se reintenta en las siguientes corridas |

### 3.4 Adjuntos de un radicado

| | |
|---|---|
| Método y ruta | `POST` `/radicados/{id}/adjuntos` (`rutas.adjuntos`), `multipart/form-data` con la parte `files` repetida |
| Cuándo | Solo para los archivos que 3.3 no reporta: tras radicar con los archivos en `files`, tras verificar por referencia, o cuando llegan anexos nuevos a una solicitud ya radicada (complemento) |
| Errores | Un 2xx se confirma con una nueva consulta (3.3). Si falla, se reintenta en las siguientes corridas hasta `RAD_SGDEA_MAX_INTENTOS_ADJUNTOS` (3). Al agotarlos: alerta `RAD-ADJUNTOS-INCOMPLETOS` |

### 3.5 Personas (fuente institucional)

| | |
|---|---|
| Método y ruta | `GET` `/personas?tipoDocumento=<sigla>&numeroDocumento=<número>` (`rutas.personas`, URL de personas) |
| Siglas | CC, TI, NUIP, CE, PA, PEP, PPT, CD, NIT. Si el tipo es dudoso, se prueban en orden las alternativas CC, TI, CE, PPT, PEP, PA que el número admite; con un tipo válido para el número solo se consulta ese |
| Número | Se consulta sin separadores y en mayúsculas; si no hay resultado y el número tiene ceros a la izquierda, se consulta de nuevo sin ellos. Solo se toman los registros cuyo `numeroDocumento` coincide (con o sin ceros a la izquierda) |
| Campos leídos | `numeroDocumento`, `tipoDocumento`, `nombreCompleto` (o `nombre1`, `nombre2`, `apellido1`, `apellido2`), `genero` / `generoId` / `sexo`, `fechaNacimiento`, `email` / `correoElectronico` / `correo`, `telefono` / `celular`, `direccion`, `pais` / `departamento` / `municipio` (objeto con `idPais` / `idDepartamento` / `idMunicipio` / `id` y `nombre` / `descripcion`, o valor simple), `siniestros[]` con `idSiniestro` / `numeroSiniestro`, `estado` y `tipoEvento` / `tipoSiniestro` |
| Género | Mismos códigos que el DTO (`genero_por_fuente.sgdea_personas`): 2 mujer, 3 hombre, 4 trans, 5 no binario, 6 otro. El 1 (Ninguno) se toma como sin dato |
| Tipo de documento leído | `tipoDocumento` llega como sigla (CC, NI, PT, PPT, CE, CD, PA, TI, PEP) o como código del DTO (1 a 11; p. ej. 10 = NIT, 7 = registro civil). Ambas formas se aceptan; el 12 (Ninguno) o un valor vacío deja el tipo consultado |
| No encontrado | 204, 400 o 404 |
| Errores | Otro código, timeout o falla de red: el caso sigue sin fuente institucional (motivo `fuente_no_disponible`) y va al formulario. Las respuestas se guardan en caché 5 minutos |

### 3.6 Empresas (fuente institucional)

| | |
|---|---|
| Método y ruta | `GET` `/medicina/juntas-eps-arl/numero-identificacion/{nit}` (`rutas.empresas`, URL de empresas), `{nit}` sin dígito de verificación |
| Campos leídos | `numeroDocumento` / `nit`, `razonSocial` / `nombre` / `nombreRemitente`, `correo` / `email` / `correoElectronico`, `telefono`, `direccion` / `direccionRemitente`, y la ubicación como en 3.5 |
| No encontrado y errores | Igual que en 3.5, también la caché de 5 minutos |
| Registro completo (opcional) | `GET` de la ruta `rutas.empresas_listado` (en null por defecto): lista de las mismas empresas, con los mismos campos. Con ella P2 identifica por su razón social citada a una entidad remitente que no escribió su NIT ([Resolución de campos](arquitectura.md#resolución-de-campos)); se guarda en la caché como las demás consultas. Sin ella, esa identificación no se hace |

## 4. Servicios configurables

Las rutas las define SGDEA y se configuran en `sgdea.yaml` sin cambiar el código. Mientras una esté en null, el sistema se comporta como indica la tabla.

| Servicio | Clave en `sgdea.yaml` (null por defecto) | Comportamiento mientras no esté configurado |
|---|---|---|
| 4.1 Envío al formulario de validación | `formulario_validacion` | P2 corre y radica por API los casos sin motivos de revisión; los demás quedan con el envío pendiente, sin consumir intentos, con alerta `RAD-FORMULARIO-NO-CONFIGURADO` una vez por corrida. Al configurar la ruta se envían en la siguiente corrida |
| 4.2 Consulta de la radicación final | `consultar_radicado`, `buscar_radicados`, `trazabilidad_radicado` | Conciliación deshabilitada: los casos del formulario no se asocian a su radicado y no se mide el acierto por campo |
| 4.3 Verificación por referencia | `consultar_por_referencia` | Con la réplica de SGDEA configurada, la radicación sin respuesta confirmada (3.1.1) se verifica en ella; sin réplica, va al formulario con advertencia de posible duplicado en la primera verificación |

### 4.1 Envío al formulario de validación (pre-radicación)

**Para qué.** Dejar en SGDEA el caso prellenado para que el radicador lo confirme o lo corrija y lo radique.

**Contrato**

- `PUT /formulario-validacion/{solicitud_id}` (`rutas.formulario_validacion` en `sgdea.yaml`; null por defecto): `multipart/form-data` con la parte `caso` (JSON, `application/json`) y la parte `files` repetida con el soporte de la solicitud y los anexos, con los mismos nombres y límites de extensión que 3.1.2. Los bytes viajan aquí: no pasan por la carga previa.
- Tiempo máximo: `RAD_SGDEA_TIMEOUT_RADICACION_S`.
- Cuándo se envía: al decidir el envío, y de nuevo si llega lectura nueva (complemento o documento faltante), si SGDEA rechaza un dato o si una radicación no se pudo confirmar. Cada uno de estos reenvíos reinicia el conteo de intentos.
- Un caso que la IA clasifica como «no corresponde» viaja con `tipoTramite`, `tipoGestion` y `subtipo` en null y la categoría en `noCorresponde` (no tiene código en SGDEA). Si una persona confirma que no corresponde, el caso se cierra sin radicar ([`arquitectura.md`](arquitectura.md#estados-del-caso)): desde ese momento no se reenvía, no se radica ni se concilia, y no se llama a SGDEA. Si decide radicarlo, elige el tipo de solicitud desde la API o la pantalla de operación.
- Los valores van en los códigos y formatos del DTO, con los mismos catálogos y conversiones que la radicación (3.1); `texto` lleva la forma legible (valor interno o nombre del tipo de documento, departamento o municipio). Un valor sin código va con `valor: null` y el motivo (`sin_codigo_sgdea`) en `advertencias`.

```json
{
  "referencia": "[RAD-IA:sol_3f9a1c0d2b7e4a56]",
  "solicitudId": "sol_3f9a1c0d2b7e4a56",
  "estado": "enviada_formulario",
  "canal": "correo",
  "recibidoEn": "2026-11-20T09:42:00-05:00",
  "asunto": "Controversia dictamen de calificación",
  "descripcion": "[RAD-IA:sol_3f9a1c0d2b7e4a56]\nRecibido: 2026-11-20T09:42:00-05:00\nAsunto: Controversia dictamen de calificación\n<cuerpo completo del correo>",
  "tipoTramite": "Medicina laboral",
  "tipoGestion": { "valor": "medicina_laboral", "nombre": "Medicina Laboral" },
  "subtipo": { "valor": "controversia", "nombre": "Controversia (PCL u origen)", "tipoSolicitud": "4" },
  "noCorresponde": null,
  "sugerenciaIa": true,
  "confianzaIa": 0.86,
  "confianzaAjustada": 0.78,
  "motivos": ["confianza_bajo_umbral", "datos_pendientes"],
  "advertencias": [],
  "camposSenalados": [],
  "duplicadoDe": null,
  "campos": [
    {
      "campo": "documento_afectado", "campoDto": "numeroDocumentoAfectado", "grupo": "afectado",
      "obligatorio": true, "valor": "1000000001", "texto": "1000000001", "confianza": 0.97,
      "fuente": "documento", "metodo": "ia",
      "evidencia": { "documento": "carta_controversia.pdf", "pagina": 1,
                     "cita": "identificada con cédula de ciudadanía No. 1.000.000.001" },
      "validacion": { "valido": true, "motivo": null, "severidad": null },
      "advertencias": []
    },
    {
      "campo": "genero_afectado", "campoDto": "generoId", "grupo": "afectado",
      "obligatorio": true, "valor": "2", "texto": "MUJER", "confianza": 0.9,
      "fuente": "institucional", "metodo": "institucional", "evidencia": null,
      "validacion": { "valido": true, "motivo": null, "severidad": null }, "advertencias": []
    },
    {
      "campo": "fecha_dictamen", "campoDto": "fechaDictamen", "grupo": "solicitud",
      "obligatorio": false, "valor": null, "texto": null, "confianza": 0.0,
      "fuente": null, "metodo": null, "evidencia": null, "validacion": null, "advertencias": []
    }
  ],
  "datosPendientes": ["fecha_dictamen"],
  "observaciones": [],
  "anexos": [
    { "id": "anx_7c21e0a9b4d35f18", "nombre": "carta_controversia.pdf", "tipo": "application/pdf",
      "tamanoBytes": 284113, "lectura": "leido", "bloqueado": false }
  ],
  "documentosEnEspera": []
}
```

| Elemento | Contenido |
|---|---|
| `descripcion` | La misma `descripcion` que llevaría la radicación por API (3.1): marca de la solicitud al inicio, recepción, constancias, asunto y cuerpo completos, sin recortes |
| `tipoTramite`, `tipoGestion`, `subtipo` | Clasificación propuesta: trámite y tipo de solicitud. `tipoGestion.valor` es `medicina_laboral`, `pqrd`, `tutela`, `ente_control`, `notificacion_judicial`, `denuncia` o `no_determinado`; `subtipo.tipoSolicitud` es el código del DTO o null. `tipoTramite` es null si el trámite no tiene radicación en SGDEA |
| `noCorresponde` | Solo si la IA clasificó la solicitud como «no corresponde a Medicina Laboral»: la categoría, p. ej. `{ "valor": "reporte_desplazamiento", "nombre": "Reporte de desplazamiento de trabajadores" }`. Entonces `tipoTramite`, `tipoGestion` y `subtipo` van en null y `campos` no trae `tipo_tramite` ni `tipo_solicitud`: el radicador elige el trámite. En los demás casos, null |
| `campos[].valor` | Valor con los mismos códigos y formatos del DTO (3.1). `texto` es la forma legible. Pueden venir campos sin nombre DTO (`campoDto: null`), como el NIT de la empresa o de la junta: son informativos |
| `campos[].evidencia` | Cita textual, anexo y página que soportan el valor. Es nula para los datos de fuente institucional, del canal o derivados |
| `campos[].fuente` | `formulario`, `canal`, `institucional`, `registro_publico`, `documento`, `clasificacion` o `derivado` |
| `motivos` | Códigos de envío al formulario (`MotivoRevision`); lista completa y significado en [`arquitectura.md`](arquitectura.md#motivos-de-revisión) |
| `advertencias` | `posible_duplicado`: una radicación por API pudo haber quedado creada. El radicador verifica antes de radicar |
| `camposSenalados` | Campos que SGDEA rechazó en la radicación por API: `{ "campo": "telefono_afectado", "motivo": "RAD-VAL-001" }` |
| `estado` | `enviada_formulario`, o `esperando_documento` (falta un obligatorio por un anexo protegido, dañado, ilegible o ausente; `documentosEnEspera` lista los anexos) |
| `anexos[].lectura` | `leido`, `protegido`, `danado`, `ilegible`, `no_soportado`, `incompleto`, `error_lectura`, `bloqueado` ([significado](arquitectura.md#formatos-que-se-leen)) |

**Respuesta.** El sistema solo usa el código de estado (ver Errores); no lee el cuerpo.

**Comportamiento requerido**

1. El formulario **guarda lo enviado** (valores, confianza, evidencia, motivos y anexos) como trazabilidad del caso, y el radicador lo puede consultar.
2. Al radicar, SGDEA **conserva la referencia** `[RAD-IA:<solicitud_id>]` al inicio de `descripcion`, o en el comentario de la trazabilidad, aunque el radicador edite el texto.
3. Un **reenvío de la misma solicitud reemplaza** el anterior (operación idempotente por `solicitud_id`). El sistema reenvía después de cualquier falla, incluido un timeout.
4. Si la pre-radicación ya se radicó, la respuesta es `409`. El sistema la toma como envío confirmado: la conciliación (4.2) trae el radicado.
5. La decisión del radicador no se notifica al sistema: se obtiene con 4.2.

**Errores.** Un 2xx (o 409) confirma el envío. Cualquier otra respuesta, timeout o falla de red deja el envío pendiente, con alerta `RAD-FORMULARIO-NO-ENVIADO`: se reintenta en los pendientes con espera creciente (`RAD_FORMULARIO_ESPERA_INICIAL_S`, 120 s, que se duplica hasta `RAD_FORMULARIO_ESPERA_MAXIMA_S`, 6 h). Tras `RAD_FORMULARIO_MAX_INTENTOS` (10) fallas no se reintenta más (alerta `RAD-FORMULARIO-AGOTADO`) hasta que llegue lectura nueva. Tampoco se reintenta si el caso ya está radicado o conciliado.

### 4.2 Consulta de la radicación final

**Para qué.** Asociar cada caso a su radicado final y comparar, campo por campo, lo sugerido con lo radicado. Solo lectura. La lógica de correlación está en [`arquitectura.md`](arquitectura.md#conciliación).

| Consulta | Clave en `sgdea.yaml` | Ruta de ejemplo | Parámetros |
|---|---|---|---|
| Por número | `consultar_radicado` | `GET /medicina/radicados/{numero}` | `{numero}`: número de radicado |
| Por documento y fechas | `buscar_radicados` | `GET /medicina/radicados?numeroDocumentoAfectado={documento}&desde={desde}&hasta={hasta}&page={pagina}` | `{documento}`: documento del afectado sin separadores y en mayúsculas; conserva las letras de los documentos alfanuméricos (CE, PA, PEP, PPT); el NIT va sin dígito de verificación. `{desde}` / `{hasta}`: `AAAA-MM-DD`, fecha de recepción ± `RAD_CONCILIACION_VENTANA_DIAS` (3); de lo encontrado, la [correlación](arquitectura.md#conciliación) solo acepta radicados entre la recepción y la recepción + 3 días. `{pagina}`: opcional |
| Trazabilidad del radicado | `trazabilidad_radicado` | `GET /trazabilidad/{id}` | `{id}`: id interno del radicado |

La ruta puede incluir parámetros de consulta. **Paginación:** si la ruta de búsqueda lleva `{pagina}`, el sistema pide páginas desde `paginacion.primera` (0) hasta que una página llegue vacía, traiga `last: true` o alcance `totalPages`, con un tope de `paginacion.max_paginas` (5) páginas por consulta (`sgdea.yaml`). Sin `{pagina}`, hace una sola consulta. De lo leído, pone primero los registros que traen la marca de la solicitud y luego toma como máximo 20 candidatos.

**Respuesta esperada** (lista o sobre `content`). Los campos van en la raíz de cada registro, con los nombres y códigos del DTO:

```json
{
  "content": [
    {
      "id": 100001,
      "numeroRadicado": "ENT2026000001",
      "numeroExpediente": "EXP-2026-00001",
      "estadoRadicado": "Por asignar",
      "fechaRadicacion": "2026-11-20T15:05:12-05:00",
      "usuarioRadicador": "radicador.prueba",
      "origen": "humano",
      "descripcion": "[RAD-IA:sol_3f9a1c0d2b7e4a56]\nRecibido: 2026-11-20T09:42:00-05:00\nAsunto: Controversia dictamen de calificación",
      "comentario": null,
      "tipoTramite": "Medicina laboral",
      "tipoSolicitud": "4",
      "tipoEvento": "2",
      "fechaDictamen": "02/10/2026",
      "tipoDocumentoAfectado": "1",
      "numeroDocumentoAfectado": "1000000001",
      "nombreAfectado": "Ana Prueba Ejemplo",
      "generoId": "2",
      "emailRemitente": "ana.prueba@ejemplo.com",
      "documentos": [ { "id": 9911, "nombre": "carta_controversia.pdf" } ]
    }
  ]
}
```

| Dato | Claves que se leen, en orden |
|---|---|
| Número de radicado | `idRadicado`, `numeroRadicado`, `radicado` |
| Id interno | `id` |
| Expediente | `expediente`, `numeroExpediente` |
| Estado | `estado`, `estadoRadicado` |
| Fecha | `fechaRadicacion`, `fechaRadicado`, `fechaCreacion`. ISO 8601 con zona horaria. Sin zona, se asume hora de Colombia (UTC−5). También se aceptan `dd/MM/yyyy HH:mm:ss`, `dd/MM/yyyy HH:mm`, `dd/MM/yyyy` y `yyyy-MM-dd HH:mm:ss`. Si solo viene la fecha (`dd/MM/yyyy` o `yyyy-MM-dd`), la ventana de la correlación se compara por fecha, no como medianoche |
| Usuario | `usuarioRadicador`, `usuario`, `creadoPor` |
| Textos donde se busca la referencia | `descripcion`, `comentario`, `observaciones`, `proceso`, `accion` (también en los registros de la trazabilidad) |
| Valores finales | Los 29 campos del DTO por su nombre, con los mismos códigos de catálogo. Antes de comparar se traducen a los valores internos con los catálogos de la radicación (tipo de documento, género, tipo de remitente, tipo de evento, país, departamento, municipio, tipo de solicitud, trámite, constancia y fecha). Un código que no está en los catálogos no se compara (no cuenta como corrección). Los valores por omisión de un campo sin dato (`No aplica`, `null`, `false`) no se comparan |
| Origen (`automatico` / `humano`) | `origen`, `origenRadicacion`. Si viene, reemplaza el origen registrado en la conciliación. Se aceptan `automatico`/`automatica`/`api` y `humano`/`humana`/`manual`/`radicador` |
| Documentos | Opcional en el registro. Los nombres se leen con 3.3 |

**Errores.** 200: candidatos. 404 o lista vacía: sin resultados. Otro código, timeout o falla: consulta no disponible (alerta `RAD-CONCILIACION-CONSULTA`). En todos los casos sin conciliar, la consulta se repite: la primera, 1 hora después del envío; luego cada espera se duplica, hasta 24 horas. Vencido `dias_maximos_conciliacion` (15 días por defecto), el caso queda sin conciliar con alerta `RAD-SIN-CONCILIAR`.

**Degradación.**

| Configuración | Efecto |
|---|---|
| Sin ninguna de las dos consultas | Conciliación deshabilitada (aviso `RAD-CONCILIACION-DESHABILITADA` en cada corrida) |
| Solo por número | Solo se concilian las radicaciones por API (con `RAD_CONCILIAR_AUTOMATICAS=true`). Un caso del formulario sin número de radicado no se consulta ni vence: queda pendiente (`busqueda_no_configurada`) y se revisa cada `RAD_CONCILIACION_ESPERA_MAXIMA_S` |
| Sin trazabilidad del radicado | La referencia se busca solo en los textos del registro. Si no aparece, la correlación usa las claves naturales ([correlación](arquitectura.md#conciliación)) |

### 4.3 Verificación por referencia

**Para qué.** Saber si una radicación cuya respuesta no llegó (5xx, timeout o conexión cortada) se creó de todos modos, sin volver a enviarla. También se usa para asociar el radicado cuando SGDEA responde 409 o "ya existe".

| | |
|---|---|
| Clave en `sgdea.yaml` | `consultar_por_referencia` |
| Ruta de ejemplo | `GET /medicina/radicados?referencia={referencia}` |
| Parámetro | `{referencia}`: id de la solicitud (`sol_3f9a1c0d2b7e4a56`). SGDEA debe encontrar los radicados cuya `descripcion` contenga `[RAD-IA:sol_3f9a1c0d2b7e4a56]`. Tras un timeout puede no existir trazabilidad: la referencia solo está en `descripcion` |
| Respuesta | La misma forma de 4.2. Se usan el número y el `id`. Solo cuenta un resultado único |
| Errores | 404 u otro código 4xx distinto de 401/403, un cuerpo ilegible o una respuesta sin un radicado único cuentan como "no encontrado": la consulta suma un intento de verificación (3.1.1). Un 5xx, un timeout o una falla de conexión no suman intento: se vuelve a consultar en la corrida siguiente. 401/403: error de configuración, que también cuenta como intento y emite la alerta `RAD-SGDEA-CONFIGURACION`. Con el corta-circuitos abierto no se consulta ni se cuenta intento |

**Llave de idempotencia (opcional).** La radicación la envía si se configura el nombre de la cabecera (`sistema.cabecera_idempotencia`, ver 3.1). Aun así, el sistema no reenvía una radicación con respuesta incierta: la verifica por referencia.

## 5. Restricciones

- **Sin cambios en el esquema de la base de SGDEA.** Lo único nuevo es el formulario de validación (4.1) y las consultas (4.2 y 4.3) sobre datos existentes.
- **La referencia viaja en texto existente:** al inicio de `descripcion` (que viaja completa, sin recortes) y en el `comentario` de la trazabilidad. Formato fijo: `[RAD-IA:<solicitud_id>]`. El id tiene la forma `sol_` + 16 caracteres hexadecimales.
- **Catálogos locales.** El sistema no consulta catálogos por API: usa equivalencias locales, con 33 departamentos y 1.121 municipios por código DIVIPOLA, y Colombia como único país. Un valor sin código lleva el caso al formulario. Las equivalencias coinciden con los catálogos públicos de SGDEA (canal, tipo de remitente, tipo de solicitud, evento, tipo de documento, medio de respuesta, género, departamentos y municipios).
- **Sin envíos en ráfaga.** La radicación va una a una y nunca se reintenta a ciegas un envío que pudo llegar.
- **Volumen y frecuencia.** El análisis corre en una sola instancia a la vez, cada 15 segundos o en cuanto llega un correo, con llamadas secuenciales; los pendientes y la conciliación, cada 5 minutos. Una persona puede además radicar un caso confirmado desde la API. Topes por vuelta:

| Paso | Tope por vuelta | Llamadas por caso |
|---|---|---|
| Análisis | 50 solicitudes (`RAD_LOTE_ANALISIS`) | Personas: 1 por persona; más si el número tiene ceros a la izquierda o el tipo de documento es dudoso (con caché de 5 min). Empresas: 1 por NIT. Radicación: 1 reserva de soportes + 1 carga y 1 confirmación por soporte + 1 `POST` (2 si hay corrección de formato) + 1 trazabilidad + 1 o 2 documentos + 0 o 1 adjuntos. O bien 1 envío al formulario |
| Pendientes | 100 casos por grupo (`RAD_LOTE_PENDIENTES`): aplazados, por verificar, adjuntos, formularios sin envío confirmado con el reintento vencido | 1 verificación por referencia, o 1 a 3 llamadas de adjuntos, o 1 envío al formulario |
| Conciliación | 100 casos (`RAD_LOTE_CONCILIACION`) | 1 consulta por número, o hasta 5 páginas de búsqueda. Si el candidato no trae la referencia: hasta 1 consulta de trazabilidad y 1 de documentos por candidato (20 candidatos como máximo). Cerca de 19 consultas por caso en los 15 días de plazo |

- **Tiempos de espera y reintentos:** en [Convenciones comunes](#convenciones-comunes) y en cada servicio.

## 6. Réplica de SGDEA en BigQuery

Con `RAD_REPLICA_SGDEA_PROYECTO` (y `RAD_REPLICA_SGDEA_DATASET`), el sistema lee la réplica de SGDEA en BigQuery. Solo lectura: cada consulta es un `SELECT` parametrizado, con un cliente que rechaza cualquier otra sentencia y el tope de bytes de `RAD_BIGQUERY_MAX_BYTES`. Nada se escribe en SGDEA por esta vía.

| Uso | Quién consulta | Tablas | Detalle |
|---|---|---|---|
| Reclasificaciones de PQRD pendientes (solo con `pqrd` en `RAD_FLUJOS_ACTIVOS`) | P1 | Las de la tabla siguiente | [`arquitectura.md`](arquitectura.md#reclasificaciones-de-pqrd) |
| Radicados del formulario web del mismo afectado (cruce con el correo) | P2 | `public_medicina_laboral`, `public_medicina_laboral_afectado`, `public_medicina_laboral_remitente`, `public_medicina_laboral_solicitud` | [`arquitectura.md`](arquitectura.md#formulario-web) |
| Correos, ubicación, dirección y teléfono con que se ha radicado a cada entidad | P2 y el servicio | `public_medicina_laboral`, `public_medicina_laboral_remitente`, `public_departamento`, `public_municipio` | [`arquitectura.md`](arquitectura.md#resolución-de-campos) |
| Revisión de los radicados web recientes (pestaña «Formulario web») | El servicio y la herramienta local de pantallas | Las del cruce, más `public_medicina_laboral_tipo_solicitud` | [`arquitectura.md`](arquitectura.md#formulario-web) |
| Índices de ejemplos y de reclasificaciones decididas | `cli cargar-ejemplos`, `cli cargar-reclasificaciones` | Las del cruce; las de reclasificaciones | [`operacion.md`](operacion.md#índice-de-ejemplos-de-clasificación) |

### 6.1 Reclasificaciones de PQRD

La reclasificación se aprueba o se rechaza en SGDEA; el sistema solo entrega la propuesta.

| Tabla de la réplica | Uso |
|---|---|
| `public_solicitud_reclasificacion` | Solicitudes del trámite 8 al 12 en `PENDIENTE` o `EN_PROCESO`: id, estado, fecha y motivo |
| `public_datos_reclasificacion` · `public_datos_reclasificacion_medicina_laboral` | Formulario prellenado por PQRD (`tipo_modulo = 'MEDICINA_LABORAL'`) |
| `public_pqrd` · `public_pqrd_solicitud` | Número y fecha del radicado de PQRD y su texto (`observaciones`) |
| `public_iapqrd_radicados_pqrd` | Asunto y correo originales, si PQRD lo recibió por correo |
| `public_documento_pqrd` | Nombre, formato y tamaño de los documentos del radicado (`DISPONIBLE`, de radicación o anexo). El contenido no está en la réplica |
| `public_medicina_laboral` · `public_medicina_laboral_afectado` · `public_medicina_laboral_solicitud` · `public_medicina_laboral_remitente` | Radicados de Medicina Laboral del mismo afectado, su trámite y si llegaron del mismo remitente |

Las consultas se etiquetan con `job=p1`. Hay una por corrida para la lista de pendientes y tres por cada reclasificación nueva (detalle, documentos y radicados relacionados). Todas corren en el proyecto del servicio. La carga del índice de reclasificaciones parecidas (`cli cargar-reclasificaciones --desde --hasta`) hace una consulta más, sobre las mismas tablas, de las reclasificaciones aprobadas o rechazadas con su respuesta (`fecha_respuesta`, `motivo_rechazo`).
