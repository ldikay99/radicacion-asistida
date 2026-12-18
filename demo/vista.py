"""Lo que el sistema produjo en una corrida, traducido a lenguaje de negocio para las pantallas."""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from pathlib import Path

from demo import paginas
from demo.radicacion_demo import MOTIVO_DEMO
from radicacion.campos.esquema import cargar_esquema
from radicacion.dominio.modelos import TipoDocumento
from radicacion.p1_recepcion.lectura import claves_candidatas

CANALES = {"correo": "Correo electrónico", "formulario_web": "Formulario web", "ventanilla": "Ventanilla",
           "otro": "Otro canal"}

ETIQUETAS = {
    "tipo_remitente": "Calidad de quien envía", "tipo_documento_remitente": "Tipo de documento de quien envía",
    "documento_remitente": "Documento de quien envía", "nombre_remitente": "Nombre o razón social de quien envía",
    "pais_remitente": "País de quien envía", "departamento_remitente": "Departamento de quien envía",
    "municipio_remitente": "Municipio de quien envía", "direccion_remitente": "Dirección de quien envía",
    "correo_remitente": "Correo de quien envía", "telefono_remitente": "Teléfono de quien envía",
    "nit_remitente": "NIT de quien envía", "nit_junta": "NIT de la junta de calificación",
    "tipo_documento_afectado": "Tipo de documento del afectado", "documento_afectado": "Documento del afectado",
    "nombre_afectado": "Nombre del afectado", "genero_afectado": "Género del afectado",
    "pais_afectado": "País del afectado", "departamento_afectado": "Departamento del afectado",
    "municipio_afectado": "Municipio del afectado", "direccion_afectado": "Dirección del afectado",
    "correo_afectado": "Correo del afectado", "telefono_afectado": "Teléfono del afectado",
    "tipo_tramite": "Tipo de trámite", "tipo_solicitud": "Tipo de solicitud", "tipo_evento": "Tipo de evento",
    "fecha_dictamen": "Fecha del dictamen", "radicado_referenciado": "Radicado relacionado",
    "constancia_ejecutoria": "Constancia de ejecutoria", "numero_siniestro": "Número de siniestro",
}
GRUPOS = {"remitente": "Quien envía", "afectado": "Persona afectada", "tramite": "Trámite"}
ORIGENES = {
    "formulario": "Formulario", "canal": "Canal de recepción", "institucional": "Fuente institucional",
    "documento": "Documento", "clasificacion": "Clasificación", "derivado": "Deducido de otros datos",
    "registro_publico": "Registro público",
}
METODOS = {"ia": "IA", "regla": "Reglas de lectura", "formulario": "Campo del formulario",
           "canal": "Dirección del remitente", "institucional": "Registro institucional",
           "clasificacion": "Clasificación", "derivado": "Regla de negocio", "registro_publico": "Registro público"}
VALORES = {
    "tipo_remitente": {"afectado": "La persona afectada", "apoderado": "Apoderado", "familiar": "Familiar",
                       "tercero": "Empresa o entidad"},
    "tipo_evento": {"accidente": "Accidente de trabajo", "enfermedad": "Enfermedad laboral"},
    "constancia_ejecutoria": {"si": "Sí", "no": "No"},
    "pais_remitente": {"CO": "Colombia"}, "pais_afectado": {"CO": "Colombia"},
}
_CAUSAS_IA = {
    "clave_rechazada": "La clave de la IA no fue aceptada",
    "sin_saldo": "La cuenta de la IA no tiene saldo",
    "sin_cupo": "La cuenta de la IA llegó a su tope de consultas por minuto",
    "modelo_no_disponible": "La IA configurada no existe o la cuenta no tiene acceso a ella",
    "pedido_rechazado": "La IA rechazó la consulta",
    "solicitud_muy_larga": "La solicitud es más larga de lo que admite la IA",
    "servicio_caido": "El servicio de la IA está caído",
    "sin_respuesta": "La IA no respondió a tiempo",
    "sin_conexion": "No hay conexión con la IA",
    "en_pausa": "La IA falló varias veces seguidas y quedó en pausa un momento",
    "respuesta_inutil": "La IA respondió sin los datos pedidos",
    "falta_instalar": "Falta instalar el componente de la IA",
}


def causa_ia(codigo: object) -> str:
    return _CAUSAS_IA.get(str(codigo), "La IA no respondió")


MOTIVOS = {
    "asignacion_automatica_desactivada": "La radicación automática está desactivada por parámetro",
    "hallazgo_seguridad": "Se detectó un riesgo de seguridad en la solicitud",
    "duplicado": "Es igual a una solicitud ya recibida",
    "ia_no_disponible": "La IA no respondió",
    "sin_sugerencia": "No hay una propuesta válida de la IA",
    "tipo_no_determinado": "No se pudo determinar el tipo de gestión",
    "confianza_bajo_umbral": "La confianza no alcanza el umbral",
    "hallazgos_por_revisar": "Hay hallazgos que debe revisar una persona",
    "dato_bajo_el_minimo": "Un dato no alcanza el mínimo para radicar sin revisión",
    "datos_pendientes": "Hay datos sin evidencia verificable",
    "obligatorio_sin_evidencia": "Falta al menos un dato obligatorio",
    "cita_fragmento_sospechoso": "Una cita apunta a texto con instrucciones ocultas",
    "fuente_no_disponible": "La fuente institucional no respondió",
    "documento_protegido": "Un anexo tiene contraseña", "documento_danado": "Un anexo está dañado",
    "documento_ilegible": "Un anexo no se puede leer", "documento_faltante": "Falta el documento soporte",
    "rechazo_dato_sgdea": "El gestor documental no admite uno de los datos", "radicacion_ambigua": "Posible radicado duplicado",
    "error_analisis": "Error durante el análisis",
    "documentos_solo_por_enlace": "Los documentos solo están disponibles por un enlace",
    "identidad_no_confirmada": "No se pudo confirmar la identidad de la persona o empresa",
    "identidad_en_conflicto": "La solicitud identifica a otra persona en una parte de más peso: elija quién es",
    "discrepancia_documento": "El documento de identidad no coincide entre las fuentes",
    "discrepancia_nit": "El NIT no corresponde a quien envía",
    "lectura_ocr_sin_confirmar": "Un dato clave se leyó de una imagen y no se pudo confirmar",
    "cita_rechazada": "Una cita de la IA no se pudo verificar",
    "afectado_sin_documento": "La persona afectada no tiene documento de identidad",
    "registro_publico_nombre_no_coincide": "El nombre no coincide con el del registro público",
    "registro_publico_no_registrado": "El documento no aparece en el registro público",
    "registro_publico_cancelada_por_muerte": "El registro público reporta la cédula cancelada por fallecimiento",
    "anexo_sin_lectura_completa": "Un anexo no se leyó entero",
}
HALLAZGOS = {
    "pdf_texto_oculto": "Texto invisible dentro del PDF",
    "instruccion_oculta": "Instrucción oculta dirigida a la IA",
    "extension_corregida": "La extensión del archivo no correspondía a su contenido (se corrigió)",
    "tipo_no_permitido": "Tipo de archivo no permitido",
    "enlace_externo": "El correo menciona un enlace externo (no se abre)",
    "documentos_solo_por_enlace": "Los documentos solo están disponibles por un enlace (no se abre)",
    "anexo_sin_lectura_completa": "Un anexo no se leyó entero (en parte, protegido, dañado o en un formato que no se lee)",
}
AVISOS = {
    "documento_desbloqueado": ("Tenía contraseña: se abrió con uno de los documentos o NIT del caso", "ok"),
    "firma_valida": ("Firma digital válida: el documento está íntegro y el certificado es de confianza", "ok"),
    "firma_integra_sin_confianza": ("Firma digital íntegra, pero el certificado no es de una entidad de confianza",
                                    "aviso"),
    "firma_alterada": ("Firma digital alterada: el documento cambió después de firmarse", "alerta"),
    "firma_algoritmo_debil": ("Firma digital con un algoritmo débil", "alerta"),
    "firma_certificado_vencido": ("Firma digital con certificado vencido", "aviso"),
    "firma_certificado_revocado": ("Firma digital con certificado revocado", "alerta"),
    "firma_cobertura_parcial": ("El documento se modificó después de la última firma", "alerta"),
    "pagina_en_blanco": ("Página en blanco", "info"),
    "texto_oculto_con_datos": ("Texto invisible con números, correos o instrucciones: no se usa como dato", "alerta"),
    "texto_oculto_omitido": ("Texto invisible en la página: no se usa como dato", "info"),
    "campo_ocr_dudoso": ("Un número leído de la imagen quedó dudoso", "aviso"),
    "campo_ocr_propuesto": ("Un número leído de la imagen tiene una corrección propuesta", "aviso"),
    "texto_omitido": ("La lectura de la imagen omitió texto", "aviso"),
    "baja_calidad": ("Lectura de baja calidad", "aviso"),
}
ADVERTENCIAS = {
    "contacto_distinto_al_registrado": "La solicitud trae uno y los radicados anteriores tienen otro: elija cuál va",
    "contacto_solo_en_la_solicitud": "Está en un solo documento y no en los radicados anteriores: confírmelo",
    "dv_invalido": "El dígito de verificación no coincide",
    "longitud_no_confirmada": "El formato no se pudo confirmar",
    "lectura_dudosa": "Sale de una página con lectura de baja calidad",
    "genero_ambiguo_sin_catalogo_de_origen": "El género en la fuente es ambiguo",
    "nombre_no_coincide_institucional": "El nombre no coincide con el registro institucional",
    "otra_persona_con_mas_respaldo": "Otra persona aparece en una parte de más peso de la solicitud: elija quién es",
    "siniestro_no_corresponde_al_afectado": "El siniestro no pertenece a la persona afectada",
    "correo_con_parte_del_nombre": "El correo lleva solo parte del nombre: puede ser de otra persona",
    "razon_social_junto_al_nit": "Razón social tomada junto al NIT, sin confirmar en la fuente",
    "parece_razon_social": "El nombre contiene una palabra de entidad",
    "contiene_tipo_documento": "El nombre contiene lo que parece una sigla de documento",
    "cita_sin_palabra_guia": "La cita no dice que el dictamen esté en firme",
    "valor_por_presencia_de_palabras": "El valor sale solo de la presencia de palabras; falta confirmarlo",
    "nombre_difiere_registro_publico": "El nombre está escrito distinto en el registro público",
    "nombre_incompleto_registro_publico": "El nombre está incompleto frente al registro público",
    "nombre_no_coincide_registro_publico": "El nombre no coincide con el del registro público",
    "no_registrado_registro_publico": "El documento no aparece en el registro público",
    "evento_sin_siniestro_confirmado": "No hay un siniestro confirmado que respalde el tipo de evento",
    "discrepancia_documento": "La solicitud trae más de un valor para este dato",
    "discrepancia_formulario": "No coincide con lo escrito en el formulario",
    "discrepancia_canal": "No coincide con el remitente del correo",
    "discrepancia_institucional": "No coincide con los radicados anteriores",
    "nombre_no_coincide_documento": "El nombre no coincide con el de la solicitud",
    "nombre_no_coincide_formulario": "El nombre no coincide con el del formulario",
    "nombre_no_coincide_canal": "El nombre no coincide con el del remitente del correo",
    "ubicacion_de_quien_envia": "Tomado de quien envía: confirme dónde vive la persona",
    "contacto_de_quien_envia": "Tomado de quien envía: confirme el teléfono de la persona",
}
REGLAS = {
    "correo_de_quien_envia": "Quien envía es la misma persona afectada: su correo es el buzón desde el que escribió.",
    "tipo_escrito_con_el_numero": "El tipo de documento está escrito junto al número (por ejemplo «C.C.» o «NIT»).",
    "tipo_por_la_forma_del_numero": "El tipo de documento se deduce de la forma del número (cantidad de dígitos y dígito de verificación).",
    "nit_de_la_entidad_que_remite": "El documento de quien envía es el NIT de la entidad que remite, citado en la solicitud.",
    "mismo_documento_que_el_afectado": "Quien envía tiene el mismo documento que la persona afectada: es la misma persona.",
    "documento_distinto_al_afectado": "Quien envía tiene un documento distinto al de la persona afectada y no se presenta como apoderado: es un tercero.",
    "registrado_como_afectado": "Escribe una persona que no da su documento: se registra con los datos de la persona afectada, como se radican estas solicitudes. Queda para revisión.",
    "entidad_que_no_es_apoderada": "Quien envía es una entidad (por su nombre) y no se presenta como apoderada: es un tercero.",
    "entidad_se_identifica_con_nit": "Quien envía es una entidad (por su nombre): se identifica con NIT.",
    "junta_del_catalogo": "El nombre de quien envía es el de una junta de calificación del catálogo: se toma su NIT.",
    "entidad_registrada_con_ese_nombre": "El nombre de quien envía coincide con una sola entidad del registro institucional: se toma su NIT.",
    "buzon_de_la_entidad": "Lo que llega desde este buzón se ha radicado casi siempre a nombre de esta entidad: se toma su NIT.",
    "entidad_del_buzon": "El buzón que envió es de una entidad del registro institucional nombrada en la solicitud: se toma su NIT.",
    "buzon_del_afectado": "El nombre del buzón que envió es el de la persona afectada: escribe ella misma.",
    "copiado_del_afectado": "Quien envía es la persona afectada: el dato se copia de los datos de la persona afectada.",
    "departamento_del_municipio": "El municipio existe en un solo departamento: es ese.",
    "pais_por_la_ubicacion": "Hay municipio o departamento de Colombia: el país es Colombia.",
    "pais_del_remitente": "La persona vive en Colombia: quien envía está en Colombia.",
    "pais_por_el_documento": "El documento de la persona es colombiano.",
    "ubicacion_de_quien_envia": "Tomado de quien envía: confirme dónde vive la persona.",
    "contacto_de_quien_envia": "Tomado de quien envía: confirme el teléfono de la persona.",
    "municipio_unico_del_departamento": "Es el único municipio del departamento.",
}
FUENTES_OBS = {
    "persona_no_encontrada": "Persona no encontrada en los radicados anteriores",
    "empresa_no_encontrada": "Empresa o entidad no encontrada en los radicados anteriores",
    "siniestro_no_corresponde": "El siniestro no corresponde a la persona afectada",
    "no_disponible": "La fuente institucional no respondió",
}
QUIEN = {"afectado": "Persona afectada", "remitente": "Quien envía"}
FUENTES_REGISTRO = {"adres": "ADRES", "registraduria": "Registraduría",
                    "datos_abiertos": "datos abiertos de cámaras de comercio", "simulado": "registro simulado"}
RESULTADOS_REGISTRO = (
    ("cancelada_por_muerte", "Cédula cancelada por fallecimiento", "alerta"),
    ("nombre_no_coincide", "El nombre no coincide", "aviso"),
    ("no_registrada", "No registrada", "aviso"),
    ("documento_no_vigente", "Documento no vigente", "aviso"),
    ("empresa_no_activa", "Empresa no activa", "aviso"),
    ("razon_social_distinta", "Razón social distinta en el registro mercantil", "neutra"),
    ("empresa_no_registrada", "No figura en el registro mercantil", "neutra"),
    ("registro_difiere_de_la_fuente", "El registro público difiere de la fuente institucional", "neutra"),
    ("identidad_confirmada", "Confirmada", "ok"),
    ("sin_contraste", "Documento registrado; sin nombre para comparar", "neutra"),
)
OBS_REGISTRO = {
    "identidad_confirmada": ("identidad confirmada en el registro público", "ok"),
    "nombre_no_coincide": ("el nombre no coincide con el del registro público", "aviso"),
    "no_registrada": ("el documento no aparece en el registro público", "aviso"),
    "cancelada_por_muerte": ("el registro público reporta la cédula cancelada por fallecimiento", "alerta"),
    "documento_no_vigente": ("el registro público reporta el documento no vigente", "aviso"),
    "empresa_no_activa": ("la empresa no figura activa en el registro público", "aviso"),
    "sin_contraste": ("el registro público confirma el documento, pero no hay un nombre que comparar", "info"),
    "tipo_del_registro": ("el tipo de documento se tomó del registro público", "info"),
    "razon_social_distinta": ("la razón social legal es distinta del nombre con que se radica (no cambia el dato)", "info"),
    "empresa_no_registrada": ("no figura en el registro mercantil (las juntas y entidades públicas no están en él)", "info"),
    "registro_difiere_de_la_fuente": ("el registro público no coincide con la fuente institucional; prevalece la institucional", "info"),
    "no_disponible": ("el registro público no respondió", "info"),
}
_NO_CONFIRMADA = {"fuente:persona_no_encontrada", "fuente:remitente_no_encontrado", "fuente:empresa_no_encontrada",
                  "fuente:identidad_no_confirmada", "fuente:no_disponible"}
_MOTIVOS_IA = {"cita_inexistente": "la cita no existe en la solicitud", "valor_no_esta_en_cita": "el valor no está en "
               "la cita", "fragmento_inexistente": "cita a un texto que no existe", "cita_corta": "cita demasiado "
               "corta", "formato_invalido": "formato inválido"}


def _humano(codigo: str) -> str:
    texto = codigo.replace("_", " ").strip()
    return texto[:1].upper() + texto[1:]


def etiqueta(campo: str) -> str:
    return ETIQUETAS.get(campo, _humano(campo))


def datos_caso(caso) -> dict:
    """Lo que la vista muestra del caso de la bandeja (los externos no llevan textos escritos a mano)."""
    return {"id": caso.id, "titulo": caso.titulo, "que_muestra": caso.que_muestra, "origen": caso.origen,
            "canal": CANALES.get(caso.canal, caso.canal), "con_verdad": caso.verdad is not None}


def armar(e, solicitud_id: str | None, eventos: list[dict], caso: dict,
          ia_real: bool, correo: dict | None = None, *, verificacion: dict | None = None,
          tiempos: list[float] | tuple = ()) -> dict:
    if not solicitud_id:
        return {"caso": caso, "error": "La solicitud no se registró"}
    datos_del_caso = caso
    solicitud = e.kb.obtener_solicitud(solicitud_id)
    caso = e.kb.obtener_caso(solicitud_id)
    fragmentos = e.kb.fragmentos(solicitud_id)
    por_id = {f.id: f for f in fragmentos}
    documentos = _documentos(e, solicitud, fragmentos, eventos)
    return {
        "caso": datos_del_caso,
        "ia": {"real": ia_real, "rotulo": "IA activa" if ia_real else "IA apagada: respuestas de prueba"},
        "mensaje": _mensaje(solicitud),
        "correo": _correo(correo, solicitud, documentos),
        "recepcion": _recepcion(solicitud, eventos, documentos),
        "documentos": documentos,
        "analisis": _analisis(e, caso, por_id, documentos, eventos) if caso else None,
        "decision": _decision(e, caso, solicitud) if caso else None,
        "linea_de_tiempo": linea_de_tiempo(eventos, verificacion=verificacion, tiempos=tiempos),
    }


def _correo(correo: dict | None, solicitud, documentos: dict) -> dict:
    correo = correo or {}
    anexos = []
    for anexo in solicitud.anexos:
        doc = documentos.get(anexo.id, {})
        paginas_doc = doc.get("paginas", [])
        anexos.append({"id": anexo.id, "nombre": anexo.nombre, "tipo": doc.get("tipo") or anexo.tipo_mime_declarado,
                       "mime": anexo.tipo_mime_real or anexo.tipo_mime_declarado,
                       "tamano_kb": max(1, round(anexo.tamano_bytes / 1024)), "paginas": len(paginas_doc),
                       "escaneado": any(p.get("es_imagen") for p in paginas_doc), "bloqueado": anexo.bloqueado,
                       "miniatura": paginas_doc[0].get("miniatura") if paginas_doc else None,
                       "lectura": doc.get("lectura")})
    return {"formato": correo.get("formato", "correo"), "de": correo.get("de") or {"nombre": solicitud.remitente,
                                                                                   "correo": solicitud.remitente},
            "para": correo.get("para", []), "cc": correo.get("cc", []),
            "fecha": correo.get("fecha") or solicitud.recibido_en.isoformat(),
            "asunto": correo.get("asunto") or solicitud.asunto or "", "cuerpo": solicitud.cuerpo or correo.get("cuerpo", ""),
            "tiene_html": correo.get("tiene_html", False), "adjuntos": anexos,
            "campos": [{"etiqueta": _humano(k), "valor": v} for k, v in solicitud.campos.items()]}


def _interno_verdad(e, campo: str, entrada: dict, tipo, sugerido: str | None) -> tuple[str | None, bool]:
    """Valor interno del dato de SGDEA, con los catálogos del producto (como la conciliación)."""
    from radicacion.campos.sgdea import cargar_catalogo_sgdea, decodificar
    from radicacion.reglas.texto import plegar

    cat = cargar_catalogo_sgdea()
    crudo = entrada.get("crudo")
    if campo == "tipo_tramite":
        return entrada.get("tipo_gestion") or None, True
    if campo == "tipo_solicitud":
        return entrada.get("subtipo") or None, True
    defecto = cat.si_falta.get(campo)
    if crudo is None or (defecto is not None and plegar(str(crudo)).strip() == plegar(
            ("true" if defecto else "false") if isinstance(defecto, bool) else str(defecto)).strip()):
        return None, True
    definicion = e.catalogo.campos.get(campo)
    if definicion is None:
        return None, False
    formatos = [cat.sistema.formato_fecha, *cat.sistema.formatos_fecha_alternos]
    resultado = decodificar(definicion, crudo, formatos, preferido=sugerido, tramite=tipo)
    return (resultado.valor, True) if resultado.valor is not None else (None, False)


def contra_verdad(e, solicitud_id: str, verdad: dict[str, dict]) -> dict:
    """"Después" con el radicado real: lo que sugirió el sistema contra lo que quedó en SGDEA, campo por campo."""
    from radicacion.dominio.modelos import TipoGestion
    from radicacion.p2_analisis.conciliacion import comparar

    caso = e.kb.obtener_caso(solicitud_id)
    sugeridos = {c.campo: c.valor for c in (caso.validacion.campos if caso and caso.validacion else []) if c.valor}
    tipo_real = (verdad.get("tipo_tramite") or {}).get("tipo_gestion")
    tipo = TipoGestion(tipo_real) if tipo_real in {t.value for t in TipoGestion} else None
    campos, cuenta = [], {"coincide": 0, "difiere": 0, "falto": 0, "sobra": 0, "no_comparable": 0}
    for nombre in [c for c in e.catalogo.campos if c in verdad or c in sugeridos]:
        sugerido = sugeridos.get(nombre)
        final, comparable = _interno_verdad(e, nombre, verdad[nombre], tipo, sugerido) if nombre in verdad else (None, True)
        texto = (verdad.get(nombre) or {}).get("texto")
        if final is None and sugerido is None:
            continue
        if not comparable:
            estado = "no_comparable"
        elif final is None:
            estado = "sobra"
        elif sugerido is None:
            estado = "falto"
        else:
            estado = "coincide" if comparar({nombre: sugerido}, {nombre: final}).get(nombre) else "difiere"
        cuenta[estado] += 1
        mostrar_final = _valor(nombre, final, e.catalogo) if final is not None else (texto if not comparable else None)
        campos.append({"campo": nombre, "etiqueta": etiqueta(nombre), "sugerido": _valor(nombre, sugerido, e.catalogo),
                       "final": mostrar_final, "estado": estado, "coincide": estado == "coincide"})
    comparados = cuenta["coincide"] + cuenta["difiere"]
    return {"aplica": True, "modo": "real", "campos": campos, "cuenta": cuenta,
            "acierto": round(100 * cuenta["coincide"] / comparados) if comparados else None,
            "cobertura": round(100 * comparados / (comparados + cuenta["falto"])) if comparados + cuenta["falto"] else None}


def _mensaje(s) -> dict:
    return {"remitente": s.remitente, "asunto": s.asunto, "recibido_en": s.recibido_en.isoformat(),
            "canal": CANALES.get(s.canal.value, s.canal.value), "cuerpo": s.cuerpo,
            "campos": [{"etiqueta": _humano(k), "valor": v} for k, v in s.campos.items()]}


def _avisos_por_anexo(eventos: list[dict]) -> dict[str, list[dict]]:
    salida: dict[str, list[dict]] = defaultdict(list)
    for ev in eventos:
        if ev["etapa"] != "p1.lectura":
            continue
        for err in ev["detalle"].get("errores") or []:
            anexo = str(err.get("documento_id", "")).split(":", 1)[0]
            texto, nivel = AVISOS.get(err.get("codigo"), (_humano(str(err.get("codigo"))), "aviso"))
            salida[anexo].append({"codigo": err.get("codigo"), "texto": texto, "nivel": nivel})
    return salida


_DE_CLAVE = ("pdf_cifrado", "pdf_con_clave_usuario", "office_con_clave", "zip_cifrado")


def _hallazgos(eventos: list[dict]) -> list[dict]:
    salida, vistos = [], set()
    abiertos = {a for a, avisos in _avisos_por_anexo(eventos).items() if any(x["codigo"] == "documento_desbloqueado"
                                                                               for x in avisos)}
    for ev in eventos:
        if ev["etapa"] != "p1.seguridad":
            continue
        for h in ev["detalle"].get("hallazgos") or []:
            if h.get("anexo_id") in abiertos and h.get("codigo") in _DE_CLAVE:
                continue
            if (h.get("codigo"), h.get("anexo_id")) in vistos or (
                    h.get("severidad") == "informativo" and h.get("codigo") != "enlace_externo"):
                continue
            vistos.add((h.get("codigo"), h.get("anexo_id")))
            salida.append({"anexo_id": h.get("anexo_id"), "codigo": h.get("codigo"), "severidad": h.get("severidad"),
                           "texto": HALLAZGOS.get(h.get("codigo"), _humano(str(h.get("codigo")))),
                           "nivel": "alerta" if h.get("severidad") in ("bloqueante", "cuarentena")
                           else "aviso" if h.get("severidad") == "advertencia" else "info"})
    return salida


MAXIMO_INTERNO = 100 * 1024 * 1024


def _documentos(e, solicitud, fragmentos, eventos) -> dict:
    """Cuerpo, campos del formulario y cada anexo con sus páginas (imagen, método de lectura, calidad y texto)."""
    avisos = _avisos_por_anexo(eventos)
    por_doc: dict[str, list] = defaultdict(list)
    for f in sorted(fragmentos, key=lambda f: (f.pagina or 0, f.orden)):
        por_doc[f.documento_id].append(f)
    salida: dict[str, dict] = {}
    for clave, tipo in (("cuerpo", TipoDocumento.CUERPO), ("campos", TipoDocumento.CAMPOS_FORMULARIO)):
        propios = [f for d, fs in por_doc.items() for f in fs if f.tipo_documento == tipo]
        if propios:
            salida[clave] = {"id": clave, "nombre": propios[0].documento_nombre, "tipo": "texto",
                             "paginas": [{"numero": 1, "imagen": None, "fragmentos": [_frag(f) for f in propios],
                                          "metodo": "Texto del mensaje", "calidad": None, "revision": False,
                                          "es_imagen": False}]}
    claves = claves_de(solicitud, fragmentos, e.cfg)
    for anexo in solicitud.anexos:
        original = e.almacen.leer(anexo.ruta_almacen) if anexo.ruta_almacen and not anexo.bloqueado else b""
        mime = anexo.tipo_mime_real or anexo.tipo_mime_declarado
        contenido, _ = paginas.por_mostrar(original, mime, "", claves, MAXIMO_INTERNO)
        salida[anexo.id] = {
            "id": anexo.id, "nombre": anexo.nombre, "tipo": _tipo_archivo(mime), "tamano_kb": round(anexo.tamano_bytes / 1024),
            "lectura": _lectura(anexo.lectura.value if anexo.lectura else None, anexo.bloqueado),
            "bloqueado": anexo.bloqueado, "avisos": avisos.get(anexo.id, []),
            "firma": next((a for a in avisos.get(anexo.id, []) if str(a["codigo"]).startswith("firma_")), None),
            "paginas": _paginas(anexo.id, por_doc.get(anexo.id, []), contenido, mime), "mime": mime,
        }
        for interno in sorted((d for d in por_doc if d.startswith(f"{anexo.id}:")), key=_orden_interno):
            contenido, tipo = paginas.por_mostrar(original, mime, interno.split(":", 1)[1], claves, MAXIMO_INTERNO)
            salida[interno] = {
                "id": interno, "nombre": por_doc[interno][0].documento_nombre.split(" > ", 1)[-1], "dentro_de": anexo.nombre,
                "tipo": _tipo_archivo(tipo), "tamano_kb": round(len(contenido) / 1024), "lectura": _lectura("leido", False),
                "bloqueado": False, "avisos": [], "firma": None, "mime": tipo,
                "paginas": _paginas(interno, por_doc[interno], contenido, tipo),
            }
    return salida


def claves_de(solicitud, fragmentos, cfg) -> tuple[str, ...]:
    """Las mismas claves con que la lectura abre un PDF con contraseña, para mostrarlo abierto. Nunca se guardan."""
    return claves_candidatas(solicitud, cfg.max_claves_candidatas, [f.texto for f in fragmentos])


def _orden_interno(documento_id: str) -> list[int]:
    return [int(p) if p.isdigit() else 0 for p in documento_id.split(":")[1:]]


def dibujar_pagina(contenido: bytes, mime: str | None, carpeta: Path, archivo: str, numero: int) -> None:
    """Guarda la página y su miniatura, si no están ya (por la lectura en vivo o porque alguien la abrió)."""
    if (carpeta / f"{archivo}-{numero}-mini.png").is_file():
        return
    imagen = paginas.pagina(contenido, mime, numero)
    if imagen is not None:
        paginas.guardar(imagen, carpeta / f"{archivo}-{numero}.png", paginas.ANCHO_PAGINA)
        paginas.guardar(imagen, carpeta / f"{archivo}-{numero}-mini.png", paginas.ANCHO_MINIATURA)


def _paginas(documento_id: str, frags: list, contenido: bytes, mime: str | None) -> list[dict]:
    archivo = documento_id.replace(":", "_")
    total = paginas.total(contenido, mime) if contenido else 0
    return [_pagina(n, [f for f in frags if (f.pagina or 1) == n], n <= total, archivo)
            for n in sorted({f.pagina or 1 for f in frags} | set(range(1, total + 1)))]


def _pagina(numero: int, frags: list, con_imagen: bool, anexo_id: str) -> dict:
    origenes = Counter(f.origen_texto or "nativo" for f in frags)
    origen = origenes.most_common(1)[0][0] if origenes else None
    confianzas = [f.confianza_lectura for f in frags if f.confianza_lectura is not None]
    metodo = {"nativo": "Texto del documento", "ocr": "Lectura de imagen (OCR)",
              "ocr_reintento": "Lectura de imagen con reintento", "vision": "Lectura asistida"}.get(origen or "",
                                                                                                    "Sin texto")
    return {"numero": numero, "metodo": metodo, "es_imagen": origen in ("ocr", "ocr_reintento", "vision"),
            "calidad": round(sum(confianzas) / len(confianzas), 2) if confianzas else None,
            "revision": any(f.requiere_revision for f in frags),
            "imagen": f"{anexo_id}-{numero}.png" if con_imagen else None,
            "miniatura": f"{anexo_id}-{numero}-mini.png" if con_imagen else None,
            "fragmentos": [_frag(f) for f in frags]}


def _frag(f) -> dict:
    return {"id": f.id, "texto": f.texto, "sospechoso": f.sospechoso, "revision": f.requiere_revision}


def _tipo_archivo(mime: str | None) -> str:
    return {"application/pdf": "PDF", "message/rfc822": "Correo", "application/vnd.ms-outlook": "Correo",
            "application/zip": "Archivo comprimido", "application/x-7z-compressed": "Archivo comprimido",
            "application/msword": "Word", "application/vnd.ms-excel": "Excel", "text/plain": "Texto",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "Word",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "Excel",
            "application/vnd.openxmlformats-officedocument.presentationml.presentation": "PowerPoint",
            "image/jpeg": "Imagen JPEG", "image/png": "Imagen PNG",
            "image/tiff": "Imagen TIFF"}.get(mime or "", mime or "desconocido")


def _lectura(codigo: str | None, bloqueado: bool) -> dict:
    if bloqueado:
        return {"texto": "Bloqueado por seguridad", "nivel": "alerta"}
    textos = {"leido": ("Leído", "ok"), "protegido": ("Con contraseña", "aviso"), "danado": ("Dañado", "alerta"),
              "ilegible": ("Ilegible", "alerta"), "no_soportado": ("Formato no soportado", "aviso"),
              "incompleto": ("Leído en parte", "aviso"), "error_lectura": ("Error de lectura", "alerta")}
    texto, nivel = textos.get(codigo or "", ("Sin leer", "info"))
    return {"texto": texto, "nivel": nivel}


def _recepcion(solicitud, eventos, documentos) -> dict:
    hallazgos = _hallazgos(eventos)
    nombres = {a.id: a.nombre for a in solicitud.anexos}
    for h in hallazgos:
        h["documento"] = nombres.get(h.get("anexo_id"))
    revision = [{"documento": d["nombre"], "pagina": p["numero"]} for d in documentos.values()
                for p in d["paginas"] if p["revision"]]
    return {"seguridad": {"hallazgos": hallazgos},
            "paginas_revision": revision,
            "anexos": [d["id"] for d in documentos.values() if d["id"] not in ("cuerpo", "campos")]}


def _valor(campo: str, valor: str | None, catalogo) -> str | None:
    if valor is None:
        return None
    if campo in VALORES and valor in VALORES[campo]:
        return VALORES[campo][valor]
    if campo == "tipo_tramite":
        definicion = next((d for t, d in catalogo.tipos.items() if t.value == valor), None)
        return definicion.nombre if definicion else valor
    if campo == "tipo_solicitud":
        for definicion in catalogo.tipos.values():
            if valor in definicion.subtipos:
                return definicion.subtipos[valor].nombre
    if campo.startswith("municipio_"):
        from radicacion.campos import divipola
        m = divipola.municipio(valor)
        return f"{m.nombre.title()} ({valor})" if m else valor
    if campo.startswith("departamento_"):
        from radicacion.campos import divipola
        try:
            nombre = divipola._cargar().departamentos.get(valor)
        except Exception:
            nombre = None
        return f"{nombre.title()} ({valor})" if nombre else valor
    if campo == "genero_afectado":
        return valor.capitalize()
    if campo.startswith("fecha_") and re.fullmatch(r"\d{4}-\d{2}-\d{2}", valor):
        return f"{valor[8:10]}/{valor[5:7]}/{valor[:4]}"
    return valor


def valor_legible(campo: str, valor: str, catalogo=None) -> str:
    if campo.startswith("tipo_documento"):
        from radicacion.campos.documentos import catalogo_tipos
        definicion = catalogo_tipos().tipos.get(valor)
        return definicion.nombre if definicion else valor
    if catalogo is None and campo in ("tipo_tramite", "tipo_solicitud"):
        return valor
    return _valor(campo, valor, catalogo) or valor


def _grupo(campo: str) -> str:
    if campo.endswith("_remitente") or campo == "nit_junta":
        return "remitente"
    if campo.endswith("_afectado"):
        return "afectado"
    return "tramite"


def _documento_de(evidencia, por_id: dict, documentos: dict) -> dict | None:
    if not evidencia:
        return None
    f = por_id.get(evidencia.get("fragmento_id"))
    if f is None:
        return None
    clave = "cuerpo" if f.tipo_documento == TipoDocumento.CUERPO else \
        "campos" if f.tipo_documento == TipoDocumento.CAMPOS_FORMULARIO else f.documento_id
    if clave not in documentos:
        return None
    return {"documento": clave, "nombre": documentos[clave]["nombre"], "pagina": f.pagina or 1, "fragmento_id": f.id}


def confirmados_en_registro(observaciones: list[str], eventos: list[dict]) -> dict[str, str]:
    """Fuente del registro público que confirmó la identidad de cada rol (solo los confirmados)."""
    fuentes: dict[str, str | None] = {}
    for ev in eventos:
        if ev.get("etapa") == "p2.verificacion":
            for consulta in (ev.get("detalle") or {}).get("consultas") or []:
                fuentes[consulta.get("rol")] = consulta.get("fuente")
    salida = {}
    for rol in QUIEN:
        if f"verificacion:identidad_confirmada:{rol}" in observaciones:
            codigo = fuentes.get(rol)
            salida[rol] = FUENTES_REGISTRO.get(codigo or "", "registro público")
    return salida


def _analisis(e, caso, por_id: dict, documentos: dict, eventos: list[dict] | None = None) -> dict:
    s, v = caso.sugerencia, caso.validacion
    catalogo = e.catalogo
    tipo = None
    if s is not None:
        definicion = catalogo.tipo(s.tipo_gestion)
        subtipo = definicion.subtipos.get(s.subtipo) if definicion and s.subtipo else None
        tipo = {"codigo": s.tipo_gestion.value, "nombre": definicion.nombre if definicion else "No determinado",
                "subtipo": subtipo.nombre if subtipo else None, "confianza": s.confianza,
                "justificacion": s.justificacion or None,
                "evidencias": [{"cita": ev.cita, "ubicacion": _documento_de(ev.model_dump(), por_id, documentos)}
                               for ev in s.evidencias_clasificacion]}
    campos = []
    esquema = cargar_esquema()
    por_campo = {c.campo: c for c in (v.campos if v else [])}
    pendientes = list(v.datos_pendientes) if v else []
    for c in (v.campos if v else []):
        ev = c.evidencia.model_dump() if c.evidencia else None
        ubicacion = _documento_de(ev, por_id, documentos)
        cita = ev["cita"] if ev and ubicacion else None
        campos.append({
            "campo": c.campo, "etiqueta": etiqueta(c.campo), "grupo": _grupo(c.campo), "obligatorio": c.obligatorio,
            "valor": c.valor, "valor_mostrar": valor_legible(c.campo, c.valor, catalogo) if c.valor else None,
            "validador_ui": (esquema.campos[c.campo].validador if c.campo in esquema.campos else None),
            "origen": ORIGENES.get(c.fuente or "", None), "metodo": METODOS.get(c.metodo or "", None),
            "fuente": c.fuente, "metodo_codigo": c.metodo, "pendiente": c.campo in pendientes,
            "confianza": c.confianza if c.valor else None, "cita": cita, "ubicacion": ubicacion,
            "frase": ev.get("cita") if ev else None,
            "valido": bool(c.validacion.valido) if c.validacion else None, "documentos": len(c.documentos),
            "otros_valores": [_valor(c.campo, o, catalogo) for o in c.opciones if o != c.valor],
            "advertencias": [ADVERTENCIAS.get(a, _humano(a)) for a in c.advertencias],
            "regla": REGLAS.get(c.regla or "", _humano(c.regla) if c.regla else None),
            "derivado_de": [{"campo": o, "etiqueta": etiqueta(o), "valor": _valor(o, por_campo[o].valor, catalogo)
                             if o in por_campo and por_campo[o].valor else None} for o in c.derivado_de],
        })
    return {"tipo": tipo, "campos": campos, "grupos": GRUPOS,
            "observaciones": [_observacion(o) for o in (v.observaciones if v else [])],
            "codigos": list(v.observaciones) if v else [], "pendientes": pendientes,
            "confianza_ajustada": v.confianza_ajustada if v else 0.0,
            "registro_publico": confirmados_en_registro(v.observaciones if v else [], eventos or [])}


def _texto_fuente(codigo: str) -> str:
    """Hallazgo de la fuente institucional, en palabras."""
    return FUENTES_OBS.get(codigo, _humano(codigo))


def _observacion(codigo: str) -> dict:
    partes = codigo.split(":")
    if partes[0] == "requerido_pendiente":
        return {"tipo": "falta", "texto": f"Falta: {etiqueta(partes[1])}"}
    if partes[0] == "revision" and len(partes) >= 3:
        return {"tipo": "revision", "texto": f"{etiqueta(partes[1])}: {ADVERTENCIAS.get(partes[2], _humano(partes[2]))}"}
    if partes[0] == "fuente":
        return {"tipo": "fuente", "texto": _texto_fuente(partes[1])}
    if partes[0] == "discrepancia_reglas":
        return {"tipo": "discrepancia", "texto": f"Las fuentes no coinciden en: {etiqueta(partes[1])}"}
    if partes[0] in ("ia", "reglas") and len(partes) >= 3:
        quien = "IA" if partes[0] == "ia" else "Reglas de lectura"
        campo = "la clasificación" if partes[2] == "clasificacion" else etiqueta(partes[2])
        return {"tipo": "descartado", "texto": f"{quien}: se descartó {campo.lower()} "
                                               f"({_MOTIVOS_IA.get(partes[1], _humano(partes[1]).lower())})"}
    if partes[0] == "verificacion":
        return _observacion_registro(partes[1:])
    if partes[0] == "cita_sospechosa":
        return {"tipo": "seguridad", "texto": "Una cita apunta a texto con instrucciones ocultas"}
    textos = {"sin_evidencia_clasificacion": "La clasificación no tiene una cita verificable",
              "tipo_no_determinado": "No se pudo determinar el tipo de gestión",
              "lectura_incompleta": "La lectura de la solicitud no terminó",
              "clasificacion_sin_palabras_guia": "La cita de la clasificación no la respalda",
              "sin_sugerencia_ia": "No hubo propuesta de la IA"}
    return {"tipo": "otro", "texto": textos.get(codigo, _humano(codigo))}


def _observacion_registro(partes: list[str]) -> dict:
    if partes[:1] == ["no_disponible"]:
        return {"tipo": "registro", "nivel": "aviso",
                "texto": "Los registros públicos no respondieron: el caso sigue con lo ya verificado"}
    if len(partes) >= 2 and partes[0] == "nombre_del_registro":
        return {"tipo": "registro", "nivel": "info",
                "texto": f"{etiqueta(partes[1])}: se tomó como aparece en el registro público"}
    if len(partes) >= 2 and partes[0] in OBS_REGISTRO:
        texto, nivel = OBS_REGISTRO[partes[0]]
        return {"tipo": "registro", "nivel": nivel, "texto": f"{QUIEN.get(partes[1], _humano(partes[1]))}: {texto}"}
    return {"tipo": "registro", "nivel": "info", "texto": f"Registro público: {_humano(partes[0]).lower()}"}


def incompleto(confianza: float | None, faltantes: list[str], sin_evidencia: list[str]) -> dict | None:
    """Cuando la confianza vale 0 porque falta un dato obligatorio o un dato no tiene evidencia."""
    if confianza is None or confianza > 0 or not (faltantes or sin_evidencia):
        return None
    datos = list(dict.fromkeys([*faltantes, *sin_evidencia]))
    n = len(datos)
    titulo = (f"Falta{'n' if n != 1 else ''} {n} dato{'s' if n != 1 else ''} obligatorio{'s' if n != 1 else ''}"
              if faltantes and not sin_evidencia else
              f"{n} dato{'s' if n != 1 else ''} sin completar o sin evidencia")
    return {"cantidad": n, "titulo": titulo, "datos": datos}


def _decision(e, caso, solicitud) -> dict:
    umbral = e.parametros.umbral_confianza
    v = caso.validacion
    confianza = v.confianza_ajustada if v else 0.0
    automatica = not caso.motivos_revision and caso.origen_decision is not None and \
        caso.origen_decision.value == "automatica"
    faltantes = [etiqueta(c.campo) for c in (v.campos if v else []) if c.obligatorio and not c.valor]
    sin_evidencia = [etiqueta(c) for c in (v.datos_pendientes if v else []) if etiqueta(c) not in faltantes]
    salida = {"confianza": confianza, "umbral": umbral, "ruta": "automatica" if automatica else "radicador",
              "motivos": [MOTIVOS.get(m, _humano(m)) for m in caso.motivos_revision],
              "motivos_codigos": list(caso.motivos_revision),
              "incompleto": incompleto(confianza, faltantes, sin_evidencia),
              "asignacion": None, "envio": None, "formulario": None, "detenida": False}
    if salida["incompleto"]:
        salida["motivos"] = [m for m in salida["motivos"] if m != MOTIVOS["confianza_bajo_umbral"]]
    if caso.asignacion:
        salida["asignacion"] = {"area": caso.asignacion.area, "oficina": caso.asignacion.codigo_oficina,
                                "regla": caso.asignacion.regla_aplicada}
    r = caso.radicacion
    salida["detenida"] = bool(r and r.motivo == MOTIVO_DEMO)
    carga = e.radicacion.carga(solicitud.id)
    if carga:
        nombres = {d.sgdea: n for n, d in e.catalogo.campos.items() if d.sgdea}
        sistema = {"canalRadicacion": "Canal de radicación", "usuarioCreador": "Usuario que radica",
                   "medioRespuesta": "Medio de respuesta", "oficina": "Oficina asignada",
                   "autorizacionDatos": "Autorización de datos", "descripcion": "Descripción"}
        sugeridos = {c.campo: c.valor for c in (v.campos if v else []) if c.valor is not None}

        def significado(nombre: str, valor: str) -> str | None:
            campo = nombres.get(nombre)
            if campo is None:
                return None
            if campo not in sugeridos:
                return "Sin dato: valor por defecto del gestor documental"
            legible = _valor(campo, sugeridos[campo], e.catalogo)
            return legible if legible and legible != valor else None

        salida["envio"] = {
            "metodo": carga.metodo, "servicio": carga.ruta,
            "campos": [{"nombre": k, "etiqueta": etiqueta(nombres[k]) if k in nombres else sistema.get(k, k),
                        "valor": val, "significado": significado(k, val)} for k, val in carga.campos.items()],
            "archivos": carga.archivos,
        }
    if not automatica and r and r.rechazos:
        sin_servicio = any(x.motivo == "tramite_sin_radicacion_sgdea" for x in r.rechazos)
        salida["motivos"].append("El gestor documental no tiene servicio de radicación automática para este tipo de gestión"
                                 if sin_servicio else "Un dato no tiene código en el gestor documental")
        salida["motivos_codigos"].append("tramite_sin_radicacion_sgdea" if sin_servicio else "dato_sin_codigo_sgdea")
    resumen = e.formulario.resumen(solicitud.id)
    if resumen:
        salida["formulario"] = _formulario(resumen["resumen"], e.catalogo)
    return salida


def _formulario(r: dict, catalogo) -> dict:
    campos = []
    for c in r.get("campos", []):
        campos.append({"campo": c["campo"], "etiqueta": etiqueta(c["campo"]), "grupo": _grupo(c["campo"]),
                       "obligatorio": c["obligatorio"],
                       "valor": _valor(c["campo"], c["valor"], catalogo), "confianza": c["confianza"],
                       "origen": ORIGENES.get(c.get("fuente") or "", None), "cita": c.get("cita"),
                       "documento": c.get("documento"), "pagina": c.get("pagina"),
                       "advertencias": [ADVERTENCIAS.get(a, _humano(a)) for a in c.get("advertencias", [])]})
    faltantes = [etiqueta(c["campo"]) for c in r.get("campos", []) if c["obligatorio"] and c.get("valor") is None]
    sin_evidencia = [etiqueta(c) for c in r.get("datos_pendientes", []) if etiqueta(c) not in faltantes]
    return {
        "incompleto": (inc := incompleto(r.get("confianza_ajustada"), faltantes, sin_evidencia)),
        "referencia": r["referencia"], "asunto": r.get("asunto"), "canal": CANALES.get(r.get("canal") or "", ""),
        "recibido_en": r.get("recibido_en"),
        "tipo": r["tipo_gestion"]["nombre"], "subtipo": (r.get("subtipo") or {}).get("nombre"),
        "confianza": r.get("confianza_ajustada"), "motivos": [MOTIVOS.get(m, _humano(m)) for m in r["motivos_revision"]
                    if not (inc and m == "confianza_bajo_umbral")],
        "espera_documento": r.get("estado") == "esperando_documento",
        "campos": campos,
        "anexos": [{"nombre": a["nombre"], "tipo": _tipo_archivo(a.get("tipo")), "tamano_kb": round(a["tamano_bytes"] / 1024),
                    "lectura": _lectura(a.get("lectura"), a.get("bloqueado"))["texto"], "bloqueado": a["bloqueado"]}
                   for a in r.get("anexos", [])],
    }


def linea_de_tiempo(eventos: list[dict], *, verificacion: dict | None = None,
                    tiempos: list[float] | tuple = ()) -> list[dict]:
    """Pasos del historial real de la corrida, en lenguaje de negocio."""
    pasos, pendiente, n_verificacion = [], None, 0
    for ev in eventos:
        if ev["etapa"] == "p2.verificacion":
            tiempo = tiempos[n_verificacion] if n_verificacion < len(tiempos) else None
            pendiente, n_verificacion = (ev, tiempo), n_verificacion + 1
            continue
        if ev["etapa"] == "p2.validacion":
            d = ev.get("detalle") or {}
            if pendiente is not None:
                pasos.append(paso_verificacion(pendiente[0], d.get("observaciones") or [], pendiente[1],
                                               verificacion or {}))
                pendiente = None
            elif verificacion:
                pasos.append(_sin_verificacion(d))
        paso = _paso(ev)
        if paso:
            paso["momento"] = ev.get("momento")
            pasos.append(paso)
    return pasos


def _segundos(valor: float) -> str:
    return "menos de 0,1 s" if valor < 0.05 else f"{valor:.1f} s".replace(".", ",")


def _nombre_fuentes(codigos) -> str:
    nombres = [FUENTES_REGISTRO.get(c, _humano(c)) for c in codigos]
    return " y ".join([", ".join(nombres[:-1]), nombres[-1]] if len(nombres) > 1 else nombres)


def paso_verificacion(ev: dict, observaciones: list[str], tiempo: float | None,
                      fuentes: dict | None = None) -> dict:
    """Qué se consultó (persona o empresa, de quién), en qué fuente y con qué resultado."""
    consultas, niveles = [], []
    for c in (ev.get("detalle") or {}).get("consultas") or []:
        rol, empresa = c.get("rol") or "", c.get("clase") == "empresa"
        quien = QUIEN.get(rol, _humano(rol)) + (" (empresa)" if empresa else "")
        if c.get("resultado") == "no_disponible":
            texto, nivel = "La fuente no respondió", "aviso"
        else:
            texto, nivel = next(((t, n) for codigo, t, n in RESULTADOS_REGISTRO
                                 if f"verificacion:{codigo}:{rol}" in observaciones),
                                ("No registrada", "aviso") if c.get("resultado") == "no_registrada"
                                else ("Registrada", "neutra"))
            if empresa and texto == "El nombre no coincide":
                texto = "La razón social no coincide"
        configuradas = (fuentes or {}).get("empresa" if empresa else "persona") or ()
        consultas.append({"quien": quien, "fuente": FUENTES_REGISTRO.get(c.get("fuente") or "", c.get("fuente"))
                          or _nombre_fuentes(configuradas)
                          or ("registro de empresas" if empresa else "registro de personas"),
                          "resultado": texto, "nivel": nivel, "guardada": c.get("origen") == "cache"})
        niveles.append(nivel)
    nivel = "alerta" if "alerta" in niveles else "aviso" if "aviso" in niveles else "ok"
    detalle = f"Tomó {_segundos(tiempo)}" if tiempo is not None else ""
    return {"clave": "verificacion", "fase": "P2", "titulo": "Verificación en registros públicos", "detalle": detalle,
            "nivel": nivel,
            "consultas": consultas, "momento": ev.get("momento")}


def _sin_verificacion(validacion: dict) -> dict:
    """Línea discreta cuando no se consultaron los registros públicos."""
    fuentes = validacion.get("fuentes") or {}
    con_documento = any(c.startswith("documento_") or c == "nit_remitente" for c in fuentes)
    if not con_documento:
        detalle = "La solicitud no trae un documento de identidad que consultar"
    elif _NO_CONFIRMADA & set(validacion.get("observaciones") or []):
        detalle = "La identidad queda para el radicador"
    else:
        detalle = "La fuente institucional ya confirmó la identidad"
    return {"clave": "verificacion", "fase": "P2", "titulo": "Registros públicos: no se consultaron", "detalle": detalle,
            "nivel": "discreto"}


def _plural(n: int, singular: str, plural: str | None = None) -> str:
    return f"{n} {singular if n == 1 else (plural or singular + 's')}"


def _paso(ev: dict) -> dict | None:
    """Un paso del historial en palabras de negocio."""
    etapa, accion, d = ev["etapa"], ev["accion"], ev.get("detalle") or {}
    if etapa == "p1.registro" and accion == "registrada":
        canal = CANALES.get(d.get("canal"), d.get("canal") or "")
        n = d.get("anexos", 0)
        return {"clave": "recibido", "fase": "P1", "titulo": "Solicitud recibida",
                "detalle": f"Llegó por {str(canal).lower()} con {_plural(n, 'anexo')}" if n else
                           f"Llegó por {str(canal).lower()}, sin anexos", "nivel": "ok"}
    if etapa == "p1.seguridad":
        hallazgos = [h for h in d.get("hallazgos") or [] if h.get("severidad") != "informativo"]
        if hallazgos:
            conteo = Counter(HALLAZGOS.get(h["codigo"], _humano(h["codigo"])) for h in hallazgos)
            bloqueo = any(h.get("severidad") in ("bloqueante", "cuarentena") for h in hallazgos)
            return {"clave": "seguridad", "fase": "P1", "titulo": "Revisión de seguridad: " + _plural(
                        len(conteo), "aviso"), "nivel": "alerta" if bloqueo else "aviso",
                    "detalle": "; ".join(f"{t} ({n} anexos)" if n > 1 else t for t, n in conteo.items())}
        return {"clave": "seguridad", "fase": "P1", "titulo": "Revisión de seguridad",
                "detalle": "Ningún anexo trae riesgos", "nivel": "ok"}
    if etapa == "p1.lectura" and accion.startswith("fase_"):
        if not d.get("textos"):
            return None
        avisos = [AVISOS.get(x.get("codigo"), (_humano(str(x.get("codigo"))), "aviso")) for x in d.get("errores") or []]
        partes = []
        if d.get("fragmentos_sospechosos"):
            partes.append("Encontró texto con instrucciones ocultas: se muestra como evidencia, nunca se obedece")
        conteo = Counter(a[0] for a in avisos)
        resumidos = [f"{texto} ({n})" if n > 1 else texto for texto, n in conteo.most_common()]
        partes += resumidos[:2] + ([f"y {_plural(len(resumidos) - 2, 'aviso')} más"] if len(resumidos) > 2 else [])
        nivel = "alerta" if d.get("fragmentos_sospechosos") or any(a[1] == "alerta" for a in avisos) else \
            "aviso" if any(a[1] == "aviso" for a in avisos) else "ok"
        primera = accion == "fase_prioritaria"
        return {"clave": "lectura_prioritaria" if primera else "lectura_resto", "fase": "P1",
                "titulo": "Lectura del mensaje y de las primeras páginas" if primera else "Lectura del resto de los anexos",
                "detalle": " · ".join(partes) or "Sin novedades", "nivel": nivel}
    if etapa == "p1.lectura" and accion == "lectura_completa":
        return {"clave": "lectura_completa", "fase": "P1", "titulo": "Lectura terminada",
                "detalle": "Cada página queda con su texto, listo para el análisis", "nivel": "ok"}
    if etapa == "p2.recuperacion":
        return {"clave": "contexto", "fase": "P2", "titulo": "Texto de la solicitud reunido para el análisis",
                "detalle": "", "nivel": "discreto"}
    if etapa == "p2.sugerencia":
        if accion == "recibida":
            n = len(d.get("datos") or [])
            return {"clave": "sugerencia", "fase": "P2", "titulo": "La IA leyó la solicitud",
                    "detalle": f"Propuso el tipo de trámite y {_plural(n, 'dato')}, cada uno con la frase de donde sale",
                    "nivel": "ok"}
        if accion == "falla_ia":
            return {"clave": "sugerencia", "fase": "P2", "titulo": "La IA no analizó esta solicitud",
                    "detalle": f"{causa_ia(d.get('causa'))}. Los datos que falten no se buscaron: reprocese el correo",
                    "nivel": "alerta"}
        return {"clave": "sugerencia", "fase": "P2", "titulo": "La IA no dio una propuesta",
                "detalle": _humano(accion), "nivel": "aviso"}
    if etapa == "p2.validacion":
        incompleto = float(d.get("confianza_ajustada") or 0) == 0 and d.get("datos_pendientes")
        return {"clave": "validacion", "fase": "P2", "titulo": "Comprobación de cada dato",
                "detalle": "Cada frase se buscó en el documento y cada dato se contrastó con las fuentes"
                           + ("; quedan datos por completar o revisar" if incompleto else ""),
                "nivel": "aviso" if incompleto else "ok"}
    if etapa == "p2.confianza":
        if accion == "automatica":
            return {"clave": "decision", "fase": "P2", "titulo": "Decisión: radicación automática",
                    "detalle": "Cumple el nivel de confianza y no tiene motivos de revisión", "nivel": "ok"}
        return {"clave": "decision", "fase": "P2", "titulo": "Decisión: revisión de una persona",
                "detalle": "; ".join(MOTIVOS.get(m, _humano(m)) for m in d.get("motivos") or []), "nivel": "aviso"}
    if etapa == "p2.asignacion":
        return {"clave": "asignacion", "fase": "P2", "titulo": "Área asignada por reglas", "detalle": str(d.get("area") or ""),
                "nivel": "ok"}
    if etapa == "p2.radicacion" and accion == "fallo_radicacion":
        if d.get("motivo") == MOTIVO_DEMO:
            return {"clave": "radicacion", "fase": "P2", "titulo": "Radicación lista y detenida antes de enviarla",
                    "detalle": "El envío al gestor documental está apagado", "nivel": "demo"}
        return {"clave": "radicacion", "fase": "P2", "titulo": "La radicación automática no aplica",
                "detalle": "Pasa al formulario para que una persona lo revise", "nivel": "aviso"}
    if etapa == "p2.radicador" and accion == "enviado_formulario":
        return {"clave": "formulario", "fase": "P2", "titulo": "Formulario prellenado",
                "detalle": "Listo para que una persona lo confirme", "nivel": "ok"}
    return None
