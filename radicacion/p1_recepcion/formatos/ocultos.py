from __future__ import annotations

import re

from radicacion.p1_recepcion.formatos.base import Aviso

TEXTO_OCULTO_CON_DATOS = "texto_oculto_con_datos"
TEXTO_OCULTO_OMITIDO = "texto_oculto_omitido"
TAMANO_MINIMO_VISIBLE_PT = 2
UMBRAL_BLANCO = 240
_DATOS_EN_OCULTO = re.compile(r"\d(?:[\s.,-]?\d){4,}|[\w.+-]+@[\w-]+\.\w")


def es_blanco(rojo: int, verde: int, azul: int) -> bool:
    return min(rojo, verde, azul) > UMBRAL_BLANCO


def hex_blanco(valor: str | None) -> bool:
    return bool(re.fullmatch(r"[0-9a-fA-F]{6}", valor or "")) \
        and es_blanco(*(int(valor[i:i + 2], 16) for i in (0, 2, 4)))


def con_datos(texto: str) -> bool:
    from radicacion.seguridad.instrucciones import detectar_instrucciones_ocultas

    return bool(_DATOS_EN_OCULTO.search(texto) or detectar_instrucciones_ocultas(texto))


def aviso_oculto(quitado: str, donde: str = "") -> Aviso:
    codigo = TEXTO_OCULTO_CON_DATOS if con_datos(quitado) else TEXTO_OCULTO_OMITIDO
    return Aviso(codigo, f"{donde + ': ' if donde else ''}{len(quitado)} caracteres")


def avisar_ocultos(avisos: list[Aviso], quitado: list[str], donde: str = "") -> None:
    texto = " ".join(t.strip() for t in quitado if t.strip())
    if texto:
        avisos.append(aviso_oculto(texto, donde))
