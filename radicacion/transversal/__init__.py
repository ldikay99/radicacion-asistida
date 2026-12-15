"""Componentes transversales: auditoría encadenada, logging con enmascarado, observabilidad y resiliencia."""
from radicacion.transversal.auditoria import AuditoriaJSONL, AuditoriaMemoria
from radicacion.transversal.registro_logs import FiltroPII, configurar_logging
from radicacion.transversal.resiliencia import CircuitoAbierto, CortaCircuitos, reintentar

__all__ = [
    "AuditoriaJSONL", "AuditoriaMemoria", "FiltroPII", "configurar_logging",
    "CircuitoAbierto", "CortaCircuitos", "reintentar",
]
