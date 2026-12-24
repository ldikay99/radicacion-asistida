from __future__ import annotations

from radicacion.campos import divipola, validadores
from radicacion.campos.documentos import catalogo_tipos
from radicacion.campos.esquema import cargar_esquema
from radicacion.p2_analisis.correcciones import no_radicables
from radicacion.pantalla.vista import VALORES

_MOTIVOS = {
    "no_editable": "Este dato no se puede editar",
    "no_radicable": "El gestor documental no acepta este valor por este medio",
    "vacio": "Escriba un valor",
    "longitud_invalida": "La longitud no es válida para este dato",
    "formato_invalido": "El formato no es válido",
    "caracteres_no_numericos": "Solo admite números",
    "correo_de_relleno": "Ese correo no es de una persona",
    "correo_de_la_entidad": "Ese correo es de la entidad, no de la persona",
    "dv_invalido": "El dígito de verificación no coincide",
    "fecha_futura": "La fecha no puede ser futura",
    "municipio_de_otro_departamento": "El municipio no es de ese departamento",
}


def texto_motivo(motivo: str | None) -> str:
    if not motivo:
        return "El valor no es válido"
    return _MOTIVOS.get(motivo) or (motivo.replace("_", " ").capitalize())


def opciones(campo: str, actuales: dict[str, str | None]) -> list[list[str]] | None:
    """[valor, texto] para los datos con lista cerrada; None si se escriben libremente."""
    definicion = cargar_esquema().campos.get(campo)
    if definicion is None:
        return None
    v = definicion.validador
    if v == "tipo_documento":
        fuera = no_radicables(campo)
        return [[k, d.nombre] for k, d in catalogo_tipos().tipos.items() if k not in fuera]
    if v in ("genero", "tipo_remitente", "tipo_evento", "condicion_especial"):
        nombres = VALORES.get(campo) or {}
        return [[k, nombres.get(k) or k.replace("_", " ").capitalize()] for k in validadores.valores_catalogo()[v]]
    if v == "si_no":
        return [["si", "Sí"], ["no", "No"]]
    d = divipola._cargar()
    if v == "pais":
        return sorted(([k, n.title()] for k, n in d.paises.items()), key=lambda x: (x[0] != "CO", x[1]))
    if v == "departamento":
        return sorted(([k, n.title()] for k, n in d.departamentos.items()), key=lambda x: x[1])
    if v == "municipio":
        dpto = actuales.get(definicion.contexto.get("departamento", ""))
        return sorted(([k, m.nombre.title()] for k, m in d.municipios.items() if not dpto or m.departamento == dpto),
                      key=lambda x: x[1])
    return None
