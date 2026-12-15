"""El buzón real: ingreso con código, lectura completa y por cambios, y ninguna escritura."""
from __future__ import annotations

import os
import stat
import threading

import httpx
import pytest

from radicacion.adaptadores.buzon_lectura import (
    GRAPH,
    BuzonLectura,
    BuzonNoDisponible,
    IngresoRequerido,
    MarcadorVencido,
    SesionMicrosoft,
)
from tests.microsoft_falso import MicrosoftFalso


@pytest.fixture()
def falso() -> MicrosoftFalso:
    return MicrosoftFalso()


def _sesion(falso, tmp_path, **opciones) -> SesionMicrosoft:
    return SesionMicrosoft("org", ("a", "b"), tmp_path / "permiso" / "buzon.json", http=falso.http, **opciones)


def _entrar(falso, tmp_path) -> BuzonLectura:
    sesion = _sesion(falso, tmp_path)
    sesion.pedir_codigo()
    falso.entro.set()
    assert sesion.esperar_ingreso(lambda: True)
    return BuzonLectura(sesion, http=falso.http, dormir=lambda _: None)


def test_el_ingreso_espera_a_la_persona_y_solo_pide_leer(falso, tmp_path):
    sesion = _sesion(falso, tmp_path)
    codigo = sesion.pedir_codigo(1)
    assert codigo.codigo == "COD-B" and falso.permisos == "https://graph.microsoft.com/Mail.Read offline_access"
    threading.Timer(0.2, falso.entro.set).start()
    assert not sesion.abierta and sesion.esperar_ingreso(lambda: True) and sesion.abierta
    archivo = tmp_path / "permiso" / "buzon.json"
    if os.name == "posix":
        assert stat.S_IMODE(archivo.stat().st_mode) == 0o600
    assert "acceso-" not in archivo.read_text(encoding="utf-8")
    assert _sesion(falso, tmp_path).acceso() == "acceso-2"


def test_un_ingreso_que_se_deja_de_esperar_o_se_rechaza(falso, tmp_path):
    sesion = _sesion(falso, tmp_path)
    sesion.pedir_codigo()
    vueltas = iter([True, True, False])
    assert not sesion.esperar_ingreso(lambda: next(vueltas, False)) and not sesion.abierta
    falso.ingreso_rechazado = "AADSTS65001: The user or administrator has not consented"
    with pytest.raises(BuzonNoDisponible, match="administrador"):
        sesion.esperar_ingreso(lambda: True)


def test_lista_todo_por_paginas_y_luego_solo_lo_que_cambia(falso, tmp_path):
    for k in range(10):
        falso.llega(f"m{k}", b"x", fecha=f"2026-12-{k + 1:02d}T10:00:00Z")
    buzon = _entrar(falso, tmp_path)
    lotes = list(buzon.cambios("c-entrada"))
    assert [m["id"] for lote, _ in lotes for m in lote] == [f"m{k}" for k in range(9, -1, -1)]
    marcador = lotes[-1][1]
    assert [bool(m) for _, m in lotes] == [False] * 3 + [True]
    falso.llega("m10", b"x")
    falso.sale("m3")
    [(lote, siguiente)] = buzon.cambios("c-entrada", marcador)
    assert [(m["id"], "@removed" in m) for m in lote] == [("m10", False), ("m3", True)] and siguiente != marcador
    falso.marcador_vencido = True
    with pytest.raises(MarcadorVencido):
        list(buzon.cambios("c-entrada", siguiente))


def test_carpetas_anidadas_adjuntos_y_correo_original(falso, tmp_path):
    falso.llega("a/b+c=", b"From: x\r\n\r\nhola", adjuntos=("uno.pdf", "dos.pdf"))
    buzon = _entrar(falso, tmp_path)
    assert [(c["nombre"], c["total"]) for c in buzon.carpetas()] == [
        ("Bandeja de entrada", 1), ("Bandeja de entrada / Radicación", 0)]
    assert buzon.entrada() == "c-entrada" and buzon.mensaje("a/b+c=") == b"From: x\r\n\r\nhola"
    assert [a["name"] for a in buzon.adjuntos("a/b+c=")] == ["uno.pdf", "dos.pdf"]


def test_reintenta_lo_pasajero_renueva_el_permiso_y_explica_lo_demas(falso, tmp_path):
    falso.llega("m", b"hola")
    buzon = _entrar(falso, tmp_path)
    falso.errores = [httpx.Response(429, headers={"Retry-After": "1"}), httpx.Response(503), httpx.Response(401)]
    assert buzon.mensaje("m") == b"hola" and falso.accesos == 2
    falso.errores = [httpx.Response(403)]
    with pytest.raises(BuzonNoDisponible, match="no tiene permiso"):
        buzon.mensaje("m")
    falso.errores, falso.permiso_vencido = [httpx.Response(401)], True
    with pytest.raises(IngresoRequerido):
        buzon.mensaje("m")
    assert not (tmp_path / "permiso" / "buzon.json").exists()


def test_nunca_escribe_en_el_buzon_ni_entrega_el_permiso_a_otro_sitio(falso, tmp_path):
    falso.llega("m", b"hola", adjuntos=("uno.pdf",))
    buzon = _entrar(falso, tmp_path)
    buzon.carpetas(), list(buzon.cambios("c-entrada")), buzon.adjuntos("m"), buzon.mensaje("m")
    assert {metodo for metodo, url in falso.peticiones if url.startswith(GRAPH)} == {"GET"}
    with pytest.raises(BuzonNoDisponible):
        list(buzon.cambios("c-entrada", "https://otro.example/v1.0/me"))
    assert not any("otro.example" in url for _, url in falso.peticiones)
