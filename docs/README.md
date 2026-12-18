# Documentación

| Documento | Responde |
|---|---|
| [Estructura](estructura.md) | Qué hay en cada carpeta y módulo, y dónde va un cambio |
| [Arquitectura](arquitectura.md) | Componentes, recepción, lectura, estados del caso, resolución de campos, radicación sin duplicados y conciliación |
| [Servicio](servicio.md) | Endpoints HTTP del servicio (recibir, seguir el avance, reprocesar, cancelar y entregar resultados) y de la herramienta de pantalla |
| [Modelo de datos](modelo_datos.md) | Motores de base de datos, tablas, colecciones, llaves, volumen, costo, retención y creación del esquema |
| [Integración con SGDEA](integracion_sgdea.md) | Servicios que se consumen, contratos, códigos por trámite y restricciones |
| [Seguridad](seguridad.md) | Amenazas, validación de anexos, firmas, defensa de la IA, datos personales y auditoría |
| [Configuración](configuracion.md) | Variables de entorno, parámetros de negocio y catálogos |
| [Despliegue](despliegue.md) | Integración continua, imagen, recursos de Google Cloud, permisos, secretos y red |
| [Operación](operacion.md) | Registros, alertas, métricas, consultas, supresión de datos y evaluación de calidad |
| [Interfaz web](../demo/README.md) | Pantallas, buzones, interruptores y qué es real y qué simulado |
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
| [Flujo general](diagramas/flujo_general.svg) | De la recepción a la radicación |
| [Componentes en Google Cloud](diagramas/componentes_gcp.svg) | Jobs, almacenes y servicios externos |
| [Lectura por página](diagramas/lectura_por_pagina.svg) | Texto nativo, OCR, relectura y visión |
| [Validación de anexos](diagramas/validacion_de_anexos.svg) | Controles antes de leer un archivo |
| [Estados del caso](diagramas/estados_del_caso.svg) | Transiciones de un caso |
| [Modelo de datos](diagramas/modelo_datos.svg) | Tablas y relaciones |
| [Ciclo de los datos](diagramas/ciclo_de_datos.svg) | Dónde vive cada dato en cada etapa |
