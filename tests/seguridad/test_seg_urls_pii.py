"""Trucos de URL (SSRF / suplantación) y enmascarado de datos personales."""
from __future__ import annotations

import pytest

from radicacion.seguridad import enmascarar, enmascarar_dict, extraer_urls, ip_publica, url_permitida

pytestmark = pytest.mark.seguridad

DOMINIOS = ("positiva.gov.co", "sealmail.juntanacional.co")


@pytest.mark.parametrize("url", [
    "https://positiva.gov.co",
    "https://positiva.gov.co/ruta/doc.pdf?x=1#a",
    "https://www.positiva.gov.co/",
    "HTTPS://Portal.Positiva.Gov.Co/",
    "https://positiva.gov.co:443/x",
    "https://sealmail.juntanacional.co/descarga/abc",
])
def test_url_permitida(url: str) -> None:
    assert url_permitida(url, DOMINIOS)


@pytest.mark.parametrize("url", [
    "http://positiva.gov.co/",
    "https://positiva.gov.co@evil.com/",
    "https://user:pass@positiva.gov.co/",
    "https://evil.com\\@positiva.gov.co/",
    "https://evil.com#@positiva.gov.co",
    "https://positiva.gov.co.evil.com/",
    "https://evilpositiva.gov.co/",
    "https://positiva.gov.co:8443/",
    "https://positiva.gov.co:0/",
    "https://positiva.gov.co./",
    "https://192.168.1.10/",
    "https://169.254.169.254/latest/meta-data/",
    "https://[::1]/",
    "https://2130706433/",
    "https://0x7f.0.0.1/",
    "https://xn--positva-9ya.gov.co/",
    "https://positivа.gov.co/",
    "https://pоsitiva.gov.co/",
    "javascript:alert(1)//positiva.gov.co",
    "data:text/html;base64,PHNjcmlwdD4=",
    "file:///etc/passwd",
    "ftp://positiva.gov.co/",
    "https://positiva.gov.co/\nSet-Cookie: x",
    "https://positiva.gov.co%2eevil.com/",
    "",
    "https://" + "a" * 3000 + ".positiva.gov.co/",
])
def test_url_rechazada(url: str) -> None:
    assert not url_permitida(url, DOMINIOS)


def test_extraer_urls_incluye_esquemas_raros_y_quita_puntuacion() -> None:
    texto = "Ver https://positiva.gov.co/a. También javascript:alert(1) y file:///c:/x, www.evil.com"
    urls = extraer_urls(texto)
    assert "https://positiva.gov.co/a" in urls and "javascript:alert(1" in urls[1]
    assert any(u.startswith("file:") for u in urls) and "www.evil.com" in urls


def test_extraer_urls_ancho_completo() -> None:
    assert extraer_urls("ｈｔｔｐｓ://evil.com/x") == ["https://evil.com/x"]


@pytest.mark.parametrize(("ip", "esperado"), [
    ("8.8.8.8", True), ("10.0.0.1", False), ("127.0.0.1", False), ("169.254.169.254", False),
    ("::ffff:10.0.0.1", False), ("fd00::1", False), ("no-ip", False),
])
def test_ip_publica(ip: str, esperado: bool) -> None:
    assert ip_publica(ip) is esperado


@pytest.mark.parametrize(("texto", "prohibido", "marcador"), [
    ("Escribir a juan.perez+pqr@correo.com.co", "juan.perez", "[correo]"),
    ("Celular 3001234567", "3001234567", "[celular]"),
    ("Cel: +57 300 123 4567", "123 4567", "[celular]"),
    ("Tel. 310-555-1234", "555-1234", "[celular]"),
    ("Fijo (601) 345 6789", "345 6789", "[telefono]"),
    ("C.C. 1.020.304.050 de Bogotá", "1.020.304.050", "[documento]"),
    ("CC 1020304050", "1020304050", "[documento]"),
    ("cédula de ciudadanía No. 79.123.456", "79.123.456", "[documento]"),
    ("identificado con 52123456 expedida", "52123456", "[numero]"),
    ("NIT 900.123.456-7", "900.123.456", "[nit]"),
    ("nit: 900123456-7", "900123456", "[nit]"),
    ("Cuenta 0012345678901234", "0012345678901234", "[numero]"),
    ("Vive en la Calle 45 # 12-34 apto 301", "45 # 12-34", "[direccion]"),
    ("Dirección: Cra. 7 No. 32-16", "7 No. 32-16", "[direccion]"),
    ("Av 68 #24B-10", "68 #24B-10", "[direccion]"),
    ("Cl 100 N° 15 - 20", "100 N° 15", "[direccion]"),
    ("El señor Juan Carlos Pérez Gómez solicita", "Juan Carlos", "[nombre]"),
    ("la señora MARÍA DEL PILAR LÓPEZ radicó", "PILAR", "[nombre]"),
    ("Paciente: Ana María Ruiz, 45 años", "Ana María", "[nombre]"),
    ("afectada Luisa Fernanda Rojas", "Luisa", "[nombre]"),
    ("ACCIONANTE: Pedro Pablo de la Torre", "Pedro", "[nombre]"),
    ("Nombre y apellidos: Carlos Andrés Mejía", "Carlos", "[nombre]"),
])
def test_enmascarar(texto: str, prohibido: str, marcador: str) -> None:
    resultado = enmascarar(texto)
    assert prohibido not in resultado and marcador in resultado, resultado


def test_enmascarar_conserva_identificadores_internos_y_texto_normal() -> None:
    texto = "Solicitud sol_0123456789abcdef procesada; el paciente presenta mejoría. PCL 32,5% en 2024."
    assert enmascarar(texto) == texto


def test_enmascarar_vacio() -> None:
    assert enmascarar("") == ""


def test_enmascarar_dict_recursivo_sin_mutar() -> None:
    original = {
        "solicitud_id": "sol_abc",
        "remitente": "juan@correo.com",
        "nombre": "Juan Pérez",
        "token": "secreto-123",
        "api_key": "AIza...",
        "tamano_bytes": 2_500_000,
        "detalle": {"nota": "Llamar al 3001234567", "lista": ["C.C. 1.020.304.050", {"cedula": 1020304050}]},
        "hallazgos": ("ok", 79123456),
        "valido": True,
    }
    copia = enmascarar_dict(original)
    assert original["remitente"] == "juan@correo.com"
    assert copia["solicitud_id"] == "sol_abc" and copia["valido"] is True and copia["tamano_bytes"] == 2_500_000
    assert copia["remitente"] == "[oculto]" and copia["nombre"] == "[oculto]"
    assert copia["token"] == "[secreto]" and copia["api_key"] == "[secreto]"
    assert copia["detalle"]["nota"] == "Llamar al [celular]"
    assert copia["detalle"]["lista"][0] == "C.C. [documento]"
    assert copia["detalle"]["lista"][1]["cedula"] == "[oculto]"
    assert copia["hallazgos"] == ["ok", "[numero]"]


def test_enmascarar_dict_profundidad_acotada() -> None:
    d: dict = {}
    actual = d
    for _ in range(50):
        actual["x"] = {}
        actual = actual["x"]
    assert "profundidad_maxima" in str(enmascarar_dict(d))


@pytest.mark.parametrize("clave", ["documento_afectado", "documento_remitente", "nit", "nit_remitente", "nit_junta",
                                   "fecha_nacimiento_afectado", "genero_afectado", "numero_siniestro"])
def test_claves_de_campos_personales_se_ocultan_completas(clave):
    """Un valor corto (que el texto libre no enmascara) bajo la clave de un campo personal no queda en claro."""
    assert enmascarar_dict({clave: "CC 12345"})[clave] == "[oculto]"


def test_claves_de_trazabilidad_no_se_ocultan():
    datos = {"numero_radicado": "ENT2026000001", "solicitud_id": "sol_0123", "tipo_documento_afectado": "CC"}
    assert enmascarar_dict(datos) == datos
