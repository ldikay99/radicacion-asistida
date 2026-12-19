from __future__ import annotations

import re
from email.message import Message
from email.utils import parseaddr

from radicacion.dominio.modelos import AutenticacionRemitente

_COMENTARIO = re.compile(r"\([^()]*\)")
_NO_PASA = frozenset({"fail", "softfail"})
_DMARC_PASA = frozenset({"pass", "bestguesspass"})
_ALINEACION = (("spf", "smtp.mailfrom"), ("dkim", "header.d"))


def autenticacion_del_remitente(msg: Message) -> AutenticacionRemitente | None:
    # Solo cuenta la primera cabecera: la escribe el servidor que recibe y las que trae el mensaje quedan debajo.
    resultados = _COMENTARIO.sub(" ", " ".join(str(msg.get("Authentication-Results") or "").split()).lower())
    origen = str(msg.get("X-MS-Exchange-Organization-AuthAs") or "").strip().lower()
    if not resultados.strip():
        if origen == "internal":
            return AutenticacionRemitente.INTERNA
        return AutenticacionRemitente.DUDOSA if origen else None
    spf, dkim, dmarc, compuesta = (_valor(resultados, c) for c in ("spf", "dkim", "dmarc", "compauth"))
    if dmarc == "fail" or compuesta == "fail":
        return AutenticacionRemitente.FALLA
    if origen == "internal":
        return AutenticacionRemitente.INTERNA
    if compuesta == "pass" or dmarc in _DMARC_PASA:
        return AutenticacionRemitente.PASA
    if spf in _NO_PASA and dkim != "pass":
        return AutenticacionRemitente.FALLA
    dominio = _dominio(parseaddr(str(msg.get("From") or ""))[1])
    probados = [_dominio(_valor(resultados, clave, r"[\w.@-]+")) for metodo, clave in _ALINEACION
                if {"spf": spf, "dkim": dkim}[metodo] == "pass"]
    alineado = dominio and any(p and (p == dominio or p.endswith("." + dominio) or dominio.endswith("." + p))
                               for p in probados)
    return AutenticacionRemitente.PASA if alineado else AutenticacionRemitente.DUDOSA


def _valor(resultados: str, clave: str, forma: str = r"[a-z]+") -> str | None:
    m = re.search(rf"(?:^|[;\s]){re.escape(clave)}\s*=\s*({forma})", resultados)
    return m.group(1) if m else None


def _dominio(valor: str | None) -> str:
    return (valor or "").rpartition("@")[2].strip(".").lower()
