from __future__ import annotations

import pytest
from p2_apoyo import KBMemoria, registrar
from test_p2_validacion import campos, dato, sugerencia, validar

from radicacion.adaptadores.fuente_institucional_local import FuenteInstitucionalLocal
from radicacion.campos.nombres_de_pila import _listas, genero_por_nombre
from radicacion.pantalla.vista import ADVERTENCIAS, REGLAS

ASUNTO = "Presento controversia y apelación frente al dictamen de la junta regional."


@pytest.fixture
def fuente(tmp_path):
    def crear(genero=None, nombre="Persona Que No Escribe"):
        ruta = tmp_path / "fuente.yaml"
        registro = f"{{documento: '1012345678', tipo_documento: CC, nombre: {nombre}, genero: {genero}}}" if genero else ""
        ruta.write_text(f"personas: [{registro}]\nsiniestros: []\nempresas: []\n", encoding="utf-8")
        return FuenteInstitucionalLocal(ruta)
    return crear


def genero(fuente, nombre, *textos, dudosa=False):
    kb = KBMemoria()
    presentacion = f"{ASUNTO} {nombre}, C.C. 1012345678."
    sid = registrar(kb, [presentacion, *textos])
    fragmentos = kb.fragmentos(sid)
    for f in fragmentos[1:]:
        f.requiere_revision = dudosa
    datos = [dato("documento_afectado", "1012345678", fragmentos[0].id, "C.C. 1012345678"),
             dato("nombre_afectado", nombre, fragmentos[0].id, nombre)]
    r = validar(kb, sid, sugerencia(fragmentos[0].id, datos=datos), fuente=fuente)
    return campos(r)["genero_afectado"], r


@pytest.mark.parametrize("nombre,esperado", [
    ("Laura Sofía Rojas Peña", "MUJER"), ("ROJAS PEÑA LAURA SOFIA", "MUJER"), ("Rojas Laura Sofía", "MUJER"),
    ("Carlos Rojas", "HOMBRE"), ("Rojas Peña Carlos", "HOMBRE"),
    ("María José Rojas Peña", "MUJER"), ("José María Rojas Peña", "HOMBRE"), ("ROJAS MARIA JOSE", "MUJER"),
    ("ROJAS PEÑA JOSE MARIA", "HOMBRE"), ("José del Carmen Rojas", "HOMBRE"), ("Paola Andrea Rojas", "MUJER"),
    ("Santiago Rojas Peña", "HOMBRE"), ("Rojas Peña Santiago", "HOMBRE"), ("Cruz Rojas Diana Milena", "MUJER"),
])
def test_nombre_claro_en_cualquier_orden(nombre, esperado):
    assert genero_por_nombre(nombre) == esperado


@pytest.mark.parametrize("nombre", [
    "Guadalupe Rojas Peña", "Andrea Rojas Peña", "Alexis Rojas Peña", "Noel Rojas", "Yeisomi Rojas Peña", "Yeimil Rojas",
    "Juan Carolina Rojas", "Zunilde de Jesús Rojas Peña", "Zunilde Rojas Santiago", "Zunilde Peña Ricardo",
    "Zunilde Ricardo Peña", "Zunilde del Socorro Ricardo Brun", "Laura", "", None])
def test_nombre_ambiguo_desconocido_o_mal_leido_no_se_deduce(nombre):
    assert genero_por_nombre(nombre) is None


def test_las_listas_de_nombres_no_se_contradicen():
    listas = _listas()
    assert not listas["femenino"] & listas["masculino"]
    assert not (listas["femenino"] | listas["masculino"]) & listas["ambiguos"]
    assert listas["tambien_apellidos"] <= listas["femenino"] | listas["masculino"]


@pytest.mark.parametrize("texto,esperado", [
    ("Documento 1012345678 Sexo F", "MUJER"), ("CC 1012345678 Edad: 40 años Género: Femenino", "MUJER"),
    ("CC 1012345678\nSEXO: Masc NACIM: 01-02-1980", "HOMBRE"), ("CC 1012345678 Sexo: M [ ] F [X]", "MUJER"),
    ("CC 1012345678 GÉNERO MASCULINO X FEMENINO", "HOMBRE"), ("CC 1012345678 Edad y sexo 39 Años, Masculino", "HOMBRE"),
    ("NÚMERO 1012345678\n1.62 O+ F\nESTATURA G.S. RH SEXO", "MUJER"), ("CC 1012345678 Sexo: Femenlno", "MUJER"),
    ("No. Tipo Fecha de nacimiento Sexo Vinculación\n1012345678 CC 17/09/1979 Femenino Dependiente", "MUJER"),
    ("CC 1012345678. Paciente femenina de 40 años", "MUJER")])
def test_escrito_en_los_documentos(fuente, texto, esperado):
    g, _ = genero(fuente(), "Guadalupe Rojas Peña", texto)
    assert (g.valor, g.fuente, g.regla, g.advertencias) == (esperado, "documento", None, [])
    assert g.confianza >= 0.9 and g.evidencia.cita in texto


@pytest.mark.parametrize("texto", [
    "CC 1012345678 Sexo: M F", "CC 1012345678 Sexo Edad Estado civil", "CC 1012345678 generó una incapacidad",
    "CC 1012345678 Sexo: Menor", "CC 1012345678. Hijo de sexo masculino"])
def test_rotulo_sin_marca_o_de_otra_persona_no_dice_nada(fuente, texto):
    assert genero(fuente(), "Guadalupe Rojas Peña", texto)[0].valor is None


@pytest.mark.parametrize("texto,esperado", [
    ("Remito el caso de la señora Guadalupe Rojas Peña.", "MUJER"), ("Remito el caso del señor ROJAS PEÑA GUADALUPE.", "HOMBRE"),
    ("La trabajadora Guadalupe Rojas solicita copia.", "MUJER"),
    ("Yo, Guadalupe Rojas Peña, identificada con cédula 1012345678, solicito", "MUJER")])
def test_trato_al_afectado(fuente, texto, esperado):
    g, _ = genero(fuente(), "Guadalupe Rojas Peña", texto)
    assert (g.valor, g.fuente, g.confianza) == (esperado, "documento", 0.85) and g.evidencia.cita in texto


@pytest.mark.parametrize("texto", [
    "El trabajador Guadalupe Rojas Peña, identificado con cédula 1012345678", "El paciente Guadalupe Rojas Peña asistió",
    "Señor(a) Guadalupe Rojas Peña", "el/la señor/a Guadalupe Rojas Peña identificado/a con", "Sr/a. Guadalupe Rojas Peña",
    "Atentamente, la doctora Marta Ruiz, identificada con cédula 52000111. Caso de Guadalupe Rojas Peña",
    "Mi apoderado, el señor Pedro Ruiz Mora, representa a Guadalupe Rojas Peña",
    "La señora Carolina Rojas Peña, hermana de Guadalupe Rojas Peña"])
def test_trato_generico_o_a_otra_persona_no_prueba_nada(fuente, texto):
    assert genero(fuente(), "Guadalupe Rojas Peña", texto)[0].valor is None


def test_la_cedula_de_otra_persona_no_da_el_genero(fuente):
    texto = "CEDULA DE CIUDADANIA 52000111 PEDRO RUIZ MORA\n1.70 O+ M\nESTATURA G.S. RH SEXO"
    assert genero(fuente(), "Guadalupe Rojas Peña", texto)[0].valor is None


def test_nombre_claro_queda_marcado_como_deducido_y_con_menos_confianza(fuente):
    g, r = genero(fuente(), "Laura Sofía Rojas Peña")
    assert (g.valor, g.fuente, g.regla, g.derivado_de) == ("MUJER", "derivado", "genero_por_el_nombre", ["nombre_afectado"])
    assert 0 < g.confianza <= 0.8 and "genero_afectado" not in r.datos_pendientes
    assert REGLAS[g.regla] == "Deducido por el nombre"


def test_orden_de_las_fuentes(fuente):
    escrito, trato = "CC 1012345678 Sexo: Femenino", "la señora Laura Rojas Peña"
    nombre = "Laura Rojas Peña"
    assert genero(fuente("F", nombre), nombre, trato, escrito)[0].evidencia.cita == "Sexo: Femenino"
    assert genero(fuente("F", nombre), nombre, trato)[0].evidencia.cita == trato.removeprefix("la ")
    g, _ = genero(fuente("F", nombre), nombre)
    assert (g.fuente, g.confianza) == ("institucional", 0.95)
    assert genero(fuente(), nombre)[0].fuente == "derivado"


@pytest.mark.parametrize("registrado,nombre,textos,opciones", [
    (None, "Laura Rojas Peña", ["CC 1012345678 Género: Masculino"], ["HOMBRE", "MUJER"]),
    ("F", "Carlos Rojas Peña", [], ["MUJER", "HOMBRE"]),
    (None, "Guadalupe Rojas Peña", ["CC 1012345678 Género: Masculino", "CC 1012345678 Usuario de género femenino"],
     ["HOMBRE", "MUJER"]),
    ("F", "Laura Rojas Peña", ["CC 1012345678 Género: Masculino"], ["MUJER", "HOMBRE"])])
def test_fuentes_que_se_contradicen_quedan_por_confirmar_y_frenan(fuente, registrado, nombre, textos, opciones):
    g, r = genero(fuente(registrado, nombre), nombre, *textos)
    assert g.opciones == opciones and g.valor == opciones[0] and g.confianza <= 0.6
    assert "genero_contradictorio" in g.advertencias and "genero_contradictorio" in ADVERTENCIAS
    assert "revision:genero_afectado:genero_contradictorio" in r.frenos


def test_senor_de_plantilla_no_contradice_a_dos_fuentes(fuente):
    nombre = "Laura Rojas Peña"
    g, _ = genero(fuente("F", nombre), nombre, "generada por el señor LAURA ROJAS PEÑA")
    assert (g.valor, g.advertencias) == ("MUJER", [])


def test_lectura_borrosa_avisa_salvo_que_otra_fuente_diga_lo_mismo(fuente):
    texto = "CC 1012345678 Sexo: F"
    assert genero(fuente(), "Guadalupe Rojas Peña", texto, dudosa=True)[0].advertencias == ["lectura_dudosa"]
    assert genero(fuente(), "Laura Rojas Peña", texto, dudosa=True)[0].advertencias == []
