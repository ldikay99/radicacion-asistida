"""Campos de radicación: esquema declarativo, validadores deterministas por campo y catálogos."""
from radicacion.campos.documentos import (
    clave_documento,
    clave_nit,
    menciones,
    normalizar_tipo,
    pista_numero,
    separar_nit,
    separar_tipo,
    tipo_en_cita,
)
from radicacion.campos.esquema import cargar_esquema
from radicacion.campos.resultado import REVISION, Resultado
from radicacion.campos.validadores import si_no, validar, validar_siniestro, valor_en_cita

__all__ = [
    "REVISION", "Resultado", "cargar_esquema", "clave_documento", "clave_nit",
    "menciones", "normalizar_tipo", "pista_numero", "separar_nit", "separar_tipo", "si_no", "tipo_en_cita",
    "validar", "validar_siniestro", "valor_en_cita",
]
