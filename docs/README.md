# Documentación

Presentación del producto y arranque local en el [`README.md`](../README.md) de la raíz.

| Documento | Responde |
|---|---|
| [Arquitectura](arquitectura.md) | Componentes, canales de entrada y flujos activos, deduplicación entre canales, lectura, estados del caso, resolución de campos, radicación sin duplicados, conciliación y originales de los anexos |
| [Estructura](estructura.md) | Qué hay en cada carpeta y módulo, y dónde va un cambio |
| [Servicio](servicio.md) | El microservicio: flujo del buzón, operaciones sobre los casos con sus permisos, interruptores, pantalla de operación, solicitudes de otros sistemas, salud y apagado, y API de la herramienta local de pantallas |
| [Modelo de datos](modelo_datos.md) | Motores de base de datos, tablas, llaves, volumen, costo, retención y creación del esquema |
| [Integración con SGDEA](integracion_sgdea.md) | Servicios que se consumen, contratos, códigos por trámite, restricciones y réplica de SGDEA en BigQuery |
| [Seguridad](seguridad.md) | Amenazas, validación de anexos, firmas, defensa de la IA, identidad de quien envía, datos personales y auditoría |
| [Configuración](configuracion.md) | Variables de entorno, parámetros de negocio y catálogos |
| [Despliegue](despliegue.md) | El Cloud Run Service, integración continua, imagen, recursos de Google Cloud, permisos, secretos, red y registros |
| [Operación](operacion.md) | Línea de comandos, registros, alertas, métricas, consultas, supresión de datos y evaluación de calidad |
| [Herramienta local de pantallas](../demo/README.md) | Pantallas, pestañas de la bandeja, edición, cierre sin radicar, buzones, interruptores y qué es real y qué simulado |
| [Volumetría y costos](presentacion/analisis_rag_costos.html) | Presentación del análisis de volumen y costos |

## Por dónde empezar

| Para | Leer |
|---|---|
| Entender el sistema | Arquitectura y Estructura |
| Cambiar el código | Estructura, Arquitectura y Configuración |
| Integrar otro sistema | Servicio e Integración con SGDEA |
| Desplegar u operar | Despliegue, Configuración y Operación |
| Revisar datos y seguridad | Modelo de datos y Seguridad |

## Diagramas

Cada diagrama tiene su fuente Mermaid (`.mmd`) junto al SVG en [`diagramas/`](diagramas/).

| Diagrama | Muestra |
|---|---|
| [Flujo general](diagramas/flujo_general.svg) | Del buzón a la radicación automática, la decisión de una persona o el cierre sin radicar |
| [Componentes en Google Cloud](diagramas/componentes_gcp.svg) | El microservicio, sus almacenes y los servicios externos |
| [Lectura por página](diagramas/lectura_por_pagina.svg) | Texto nativo, OCR, relectura y visión |
| [Validación de anexos](diagramas/validacion_de_anexos.svg) | Controles antes de leer un archivo |
| [Estados del caso](diagramas/estados_del_caso.svg) | Transiciones de un caso, incluidas la radicación por una persona, la propuesta y el cierre sin radicar |
| [Modelo de datos](diagramas/modelo_datos.svg) | Tablas y relaciones |
| [Ciclo de los datos](diagramas/ciclo_de_datos.svg) | Qué tabla lee y escribe cada paso |
