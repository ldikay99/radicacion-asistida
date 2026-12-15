from __future__ import annotations

from radicacion.adaptadores.registros.base import (
    FuenteEmpresasHTTP,
    RegistroNoDisponible,
    SesionRegistro,
)
from radicacion.puertos import EMPRESA_ACTIVA, EmpresaVerificada
from radicacion.texto import colapsar_espacios, plegar

URL_CONSULTA = "https://www.datos.gov.co/resource/c82u-588k.json"
CAMPOS = "razon_social,estado_matricula,nit,organizacion_juridica,fecha_cancelacion"
MAXIMO_FILAS = "50"
CANCELADA = "cancelada"
_SIN_ESTADO = ("no asignado", "sin estado")


def estado(fila: dict) -> str | None:
    """`activa`, `cancelada`, None (sin estado conocido) u otro estado tal como lo trae el registro."""
    texto = colapsar_espacios(plegar(str(fila.get("estado_matricula") or "")))
    if not texto:
        return CANCELADA if fila.get("fecha_cancelacion") else None
    if "cancel" in texto:
        return CANCELADA
    if texto.startswith("activ") or texto.startswith("matricula nueva"):
        return EMPRESA_ACTIVA
    return None if texto.startswith(_SIN_ESTADO) else texto


def _preferencia(fila: dict) -> int:
    valor = estado(fila)
    return 0 if valor == EMPRESA_ACTIVA else 1 if valor is None else 3 if valor == CANCELADA else 2


class EmpresasDatosAbiertos(FuenteEmpresasHTTP):
    nombre = "datos_abiertos"
    hosts = frozenset({"www.datos.gov.co"})

    def _consultar(self, sesion: SesionRegistro, nit: str) -> EmpresaVerificada:
        cabeceras = {"Accept": "application/json"}
        if self._cfg.token_aplicacion:
            cabeceras["X-App-Token"] = self._cfg.token_aplicacion
        respuesta = sesion.obtener(URL_CONSULTA, params={"nit": nit, "$select": CAMPOS,
                                                         "$limit": MAXIMO_FILAS}, cabeceras=cabeceras)
        if respuesta.estado != 200:
            raise RegistroNoDisponible(f"http_{respuesta.estado}")
        filas = respuesta.json()
        if not isinstance(filas, list) or not all(isinstance(f, dict) for f in filas):
            raise RegistroNoDisponible("respuesta_no_reconocida")
        if not filas:
            return self._no_registrada()
        elegida = min(filas, key=_preferencia)
        return self._registrada(elegida.get("razon_social"), estado(elegida))
