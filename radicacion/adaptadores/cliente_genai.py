from __future__ import annotations

import os
import threading
from typing import Any

_CLIENTES: dict[tuple, tuple[Any, Any]] = {}
_CANDADO = threading.Lock()


# Un cliente por proceso y configuración: crearlo en cada caso repite la credencial y la conexión (≈ 1 s por pedido).
def crear_cliente(genai: Any, *, proyecto: str | None, region: str, http_options: Any = None) -> Any:
    llave = (os.getpid(), id(genai), proyecto, region, repr(http_options))
    with _CANDADO:
        if llave not in _CLIENTES:
            _CLIENTES[llave] = (genai, genai.Client(vertexai=True, project=proyecto, location=region,
                                                    http_options=http_options))
        return _CLIENTES[llave][1]
