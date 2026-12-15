from __future__ import annotations

import ipaddress
import threading

from radicacion.adaptadores.registros.base import (
    FuentePersonasHTTP,
    RegistroNoDisponible,
    SesionRegistro,
)
from radicacion.puertos import (
    CANCELADA_POR_MUERTE,
    NO_VIGENTE,
    VIGENTE,
    PersonaVerificada,
)
from radicacion.texto import plegar

URL_CONSULTA = "https://defunciones.registraduria.gov.co:8443/VigenciaCedula/consulta"
ORIGEN = "https://defunciones.registraduria.gov.co"
URL_IP = "https://api.ipify.org?format=json"
EXISTE = 200
NO_EXISTE = 0
LARGO_MAXIMO = 10


def vigencia(texto: str) -> str:
    plano = plegar(texto or "")
    if "muerte" in plano or "fallec" in plano:
        return CANCELADA_POR_MUERTE
    return VIGENTE if plano.strip().startswith("vigente") else NO_VIGENTE


class VigenciaRegistraduria(FuentePersonasHTTP):
    nombre = "registraduria"
    hosts = frozenset({"defunciones.registraduria.gov.co", "api.ipify.org"})
    tipos = frozenset({"CC"})

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._ip_publica = self._cfg.ip_salida
        self._candado_ip = threading.Lock()

    def _consultar(self, sesion: SesionRegistro, tipo: str, numero: str) -> PersonaVerificada:
        if not numero.isdigit() or len(numero) > LARGO_MAXIMO:
            return self._no_registrada()
        respuesta = sesion.enviar(URL_CONSULTA, json_={"nuip": int(numero), "ip": self._ip(sesion)},
                                  cabeceras={"Origin": ORIGEN, "Referer": f"{ORIGEN}/"})
        datos = respuesta.json() if respuesta.estado == 200 else None
        codigo = datos.get("codigo") if isinstance(datos, dict) else None
        if not isinstance(codigo, int) or isinstance(codigo, bool):
            raise self._no_reconocida(respuesta)
        if codigo == NO_EXISTE:
            return self._no_registrada()
        if codigo != EXISTE:
            raise RegistroNoDisponible("respuesta_no_reconocida")
        texto = datos.get("vigencia")
        if not isinstance(texto, str) or not texto.strip():
            raise RegistroNoDisponible("respuesta_no_reconocida")
        return self._documento_existe(tipo, vigencia(texto))

    def _ip(self, sesion: SesionRegistro) -> str:
        with self._candado_ip:
            if self._ip_publica is None:
                datos = sesion.obtener(URL_IP).json()
                valor = datos.get("ip") if isinstance(datos, dict) else None
                try:
                    self._ip_publica = str(ipaddress.ip_address(str(valor)))
                except ValueError:
                    raise RegistroNoDisponible("ip_no_disponible") from None
            return self._ip_publica
