"""Arranque del servicio: `python -m radicacion.servicio`."""
from __future__ import annotations

import logging
import os
import sys

from radicacion.config import cargar
from radicacion.transversal.registro_logs import configurar_logging

APAGADO_S = 3
CONEXIONES_A_LA_VEZ = 200
ESPERA_ENTRE_PETICIONES_S = 5
MAXIMO_CABECERAS = 16384


def main() -> int:
    import uvicorn

    from radicacion.app.contenedor import ConfiguracionIncompleta
    from radicacion.servicio.api import Servicio, ServicioMalConfigurado, crear_api
    from radicacion.servicio.entregas import DestinoInvalido

    configurar_logging("INFO")
    cfg = cargar()
    try:
        servicio = Servicio(cfg)
    except (ServicioMalConfigurado, DestinoInvalido, ConfiguracionIncompleta) as error:
        logging.getLogger(__name__).critical("el servicio no arranca: %s", error)
        return 1
    solo_equipo = cfg.ambiente == "local" and not cfg.servicio_claves and not cfg.ms_auth_url
    host = "127.0.0.1" if solo_equipo else "0.0.0.0"  # nosec B104

    class Servidor(uvicorn.Server):
        def handle_exit(self, sig, frame) -> None:
            servicio.interrumpir()
            super().handle_exit(sig, frame)

    Servidor(uvicorn.Config(crear_api(cfg, servicio), host=host, port=int(os.environ.get("PORT", "8080")), log_config=None,
                            access_log=False, server_header=False, timeout_graceful_shutdown=APAGADO_S,
                            limit_concurrency=CONEXIONES_A_LA_VEZ, timeout_keep_alive=ESPERA_ENTRE_PETICIONES_S,
                            h11_max_incomplete_event_size=MAXIMO_CABECERAS)).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
