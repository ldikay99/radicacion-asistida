# Hoja de ruta: qué falta para mejorar e implementar

## 1. Información del gestor documental, por correo y por formulario web

Para aprender cómo se radica cada flujo (PQRD, tutelas, Medicina Laboral, entes de control, correspondencia) por cada canal de entrada:

| # | Qué | Correo | Formulario web |
|---|---|---|---|
| 1 | Lo que llegó tal cual | Correo original (asunto, cuerpo, remitente, fecha) unido a su radicado | Lo diligenciado por el ciudadano tal como se envió, separado de lo radicado |
| 2 | Anexos | Archivos adjuntos | Archivos subidos en el formulario |
| 3 | Qué se radicó y quién | Valores finales y usuario (persona o sistema) | Igual, más los campos que cambió la persona |
| 4 | Correcciones posteriores | Reclasificaciones y cambios de campos | Igual |
| 5 | Estructura por flujo | Campos y obligatorios para radicar en cada flujo | Además, la definición de cada formulario y su correspondencia con lo radicado |
| 6 | Entrega en vivo | Buzón de correo | Servicio, evento o tabla con la solicitud y sus anexos |

Preguntas abiertas:
- ¿El formulario web radica al enviarse o deja la solicitud en bandeja para una persona?
- Código de canal para lo que entra por la web y procesa la IA.
- Dónde queda registrado el canal de entrada de correspondencia.

Muestra para arrancar: unos 300 radicados recientes por flujo y por canal, con lo que llegó, sus anexos, lo radicado y quién lo radicó.

## 2. Para operar en un ambiente

- Gestor documental: credenciales de acceso, usuario creador dedicado para lo automático, servicio del formulario de validación (con opciones, evidencia y motivos), consulta de la radicación final y verificación por referencia tras un corte de conexión.
- Infraestructura: despliegue de los dos procesos (recepción y análisis), cuentas de servicio, secretos, almacenamiento y base de datos, y red. Servidor de referencia: 8 vCPU, 32 GB de memoria y 200 GB de disco SSD, con los hilos de OCR según los vCPU.
- Correo: aplicación y buzón del ambiente.
- Negocio: umbral de confianza inicial, reglas de clasificación y asignación por flujo y canal, y convenciones de radicación que hoy varían.
- Jurídica: autorización para enviar datos de salud reales a la IA.

## 3. Mejoras técnicas

1. Correos con muchos anexos: confirmar con casos de 100 a 200 anexos que se leen completos en varias corridas (`evaluar-reales --corridas-p1 N`) y leer páginas en paralelo según los vCPU.
2. Casos históricos como ejemplos para la clasificación: cargar el índice (`cargar-ejemplos`) y activarlo.
3. Búsqueda en la base de conocimiento: usar en el análisis el recuperador híbrido (exacta, palabras y vectores) y el léxico de seudonimización.
4. Nuevos flujos: PQRD, tutelas, entes de control y correspondencia, con su estructura y muestras.
5. Recepción por formulario web como canal de entrada.
6. Capa cognitiva: entrenamiento con casos validados y reentrenamiento periódico, según los resultados del aprendizaje continuo.
