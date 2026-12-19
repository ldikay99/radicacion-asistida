"""URLs dentro de correos y anexos: solo se siguen las de dominios permitidos y por HTTPS."""
from __future__ import annotations

import ipaddress
import re
import unicodedata
from urllib.parse import urlsplit

_URL = re.compile(
    r"(?:\b(?:https?|ftps?|file|smb|javascript|vbscript|data|blob|ws|wss)\s*:[^\s<>\"'`]+|\bwww\.[^\s<>\"'`]+)",
    re.IGNORECASE)
_ETIQUETA_DNS = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")
_MAX_LARGO_URL = 2048
DOMINIOS_PERMITIDOS = ("positiva.gov.co", "sealmail.juntanacional.co")
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


def extraer_urls(texto: str) -> list[str]:
    normal = unicodedata.normalize("NFKC", texto or "")
    return list(dict.fromkeys(m.group(0).rstrip(".,;:!?)]}") for m in _URL.finditer(normal)))


def url_permitida(url: str, dominios: tuple[str, ...]) -> bool:
    """True solo si es https, sin credenciales, puerto 443, host ASCII y exacto o subdominio de la lista."""
    if not url or len(url) > _MAX_LARGO_URL or _caracteres_sospechosos(url):
        return False
    try:
        partes = urlsplit(url.strip())
        puerto = partes.port
    except ValueError:
        return False
    if partes.scheme.lower() != "https" or "@" in partes.netloc or puerto not in (None, 443):
        return False
    host = _host_valido(partes.hostname)
    return host is not None and any(_coincide(host, d) for d in dominios)


def _caracteres_sospechosos(url: str) -> bool:
    """Barra invertida, espacios, controles o caracteres no ASCII: cada navegador los interpreta distinto."""
    return any(c == "\\" or c.isspace() or ord(c) < 0x20 or ord(c) > 0x7E for c in url.strip())


def _host_valido(host: str | None) -> str | None:
    if not host or host.endswith(".") or "%" in host:
        return None
    host = host.lower()
    if _es_ip(host):
        return None
    etiquetas = host.split(".")
    if len(etiquetas) < 2 or not all(_ETIQUETA_DNS.match(e) for e in etiquetas):
        return None
    if any(e.startswith("xn--") for e in etiquetas):
        return None
    return host


def _es_ip(host: str) -> bool:
    """IPv4/IPv6 literal, incluidas las formas decimales, octales o hexadecimales que aceptan los navegadores."""
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        pass
    return bool(re.fullmatch(r"(0x[0-9a-f]+|[0-9]+)(\.(0x[0-9a-f]+|[0-9]+)){0,3}", host))


def _coincide(host: str, dominio: str) -> bool:
    dominio = dominio.lower().strip(".")
    return host == dominio or host.endswith("." + dominio)


def ip_publica(ip: str) -> bool:
    """True si la IP resuelta es pública. Usar después de resolver DNS y antes de conectar (anti-SSRF)."""
    try:
        direccion = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if isinstance(direccion, ipaddress.IPv6Address):
        if direccion.ipv4_mapped:
            direccion = direccion.ipv4_mapped
        elif direccion in _NAT64:
            # Detrás de un traductor NAT64 esta dirección llega a la IPv4 que lleva dentro.
            direccion = ipaddress.IPv4Address(int(direccion) & 0xFFFFFFFF)
    return direccion.is_global and not direccion.is_multicast
