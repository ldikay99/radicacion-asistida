"""Centros poblados, localidades y formas cortas de los nombres de municipios."""
from __future__ import annotations

import csv

import pytest

from radicacion.campos import divipola
from radicacion.campos.divipola import normalizar_nombre, validar_departamento, validar_municipio


@pytest.mark.parametrize("valor, departamento, codigo", [
    ("Palmitas", None, "05001"), ("Corregimiento de Palmitas", None, "05001"), ("Palmitas, Medellín", None, "05001"),
    ("La Honda, Aranzazu", None, "17050"), ("Vereda La Honda, Aranzazu, Caldas", None, "17050"),
    ("Suba", None, "11001"), ("Usaquén", None, "11001"), ("Kennedy", None, "11001"), ("Suba, Bogotá", None, "11001"),
    ("Santa Fe", "Bogotá", "11001"), ("La Candelaria", "11", "11001"), ("Ciudad Bolívar", "Bogotá D.C.", "11001"),
    ("San José de Cúcuta", None, "54001"), ("Santiago de Cali", None, "76001"), ("Cartagena de Indias", None, "13001"),
    ("Bogotá D.C.", None, "11001"), ("Villa de San Diego de Ubaté", None, "25843"),
    ("Rionegro (Antioquia)", None, "05615"), ("Rionegro Santander", None, "68615"),
    ("Rionegro, Antioquia, Colombia", None, "05615"), ("Rionegro", "Antioquia", "05615"),
    ("San Rafael", "Caldas", "17050"), ("Distrito de Cartagena", None, "13001"),
])
def test_lugar_resuelve_al_municipio(valor, departamento, codigo):
    r = validar_municipio(valor, departamento)
    assert r.valido and r.normalizado == codigo, r


@pytest.mark.parametrize("valor", ["Rionegro", "La Honda", "Santa Fe", "Robles"])
def test_nombre_compartido_sin_departamento_va_a_revision(valor):
    r = validar_municipio(valor)
    assert r.severidad == "revision" and r.motivo == "municipio_homonimo", r


def test_nombre_oficial_gana_sobre_centro_poblado_y_localidad():
    assert validar_municipio("Ciudad Bolívar", "Antioquia").normalizado == "05101"
    assert validar_municipio("Cali", "Antioquia").motivo == "municipio_no_reconocido"


def test_departamento_y_palabras_generales_no_resuelven_a_municipio():
    assert validar_municipio("Cesar").motivo == "municipio_no_reconocido"
    assert validar_municipio("Oriente").motivo == "municipio_no_reconocido"


@pytest.mark.parametrize("valor, codigo", [
    ("Departamento de Antioquia", "05"), ("Dpto. del Valle del Cauca", "76"), ("Antioquia, Colombia", "05"),
    ("Rionegro (Antioquia)", "05"), ("Medellín, Antioquia", "05"),
])
def test_departamento_con_formas_de_escritura(valor, codigo):
    assert validar_departamento(valor).normalizado == codigo


def test_catalogo_de_centros_poblados_apunta_a_municipios_existentes():
    with open(divipola.RUTA_CENTROS, encoding="utf-8", newline="") as f:
        filas = list(csv.DictReader(f))
    assert len(filas) > 7000
    assert all(divipola.municipio(f["cod_mpio"]) and f["cod_cp"].startswith(f["cod_mpio"]) for f in filas)


def test_nombres_oficiales_nunca_los_desplaza_un_lugar():
    d = divipola._cargar()
    for m in d.municipios.values():
        clave = normalizar_nombre(m.nombre)
        assert m.codigo in divipola._buscar(clave, m.codigo[:2]), m
        assert set(divipola._buscar(clave, None)) == set(d.mpios_por_nombre[clave]), m


def test_los_lugares_resueltos_son_municipios_existentes():
    d = divipola._cargar()
    assert all(d.municipios.get(c) for codigos in d.lugares_por_nombre.values() for c in codigos)
