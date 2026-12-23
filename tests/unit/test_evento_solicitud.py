from __future__ import annotations

import pytest
from p2_apoyo import KBMemoria, registrar
from test_p2_validacion import campos, dato, sugerencia, validar

from radicacion.adaptadores.fuente_institucional_local import FuenteInstitucionalLocal
from radicacion.pantalla.vista import ADVERTENCIAS

NOMBRE, CC = "Laura Sintética Uno", "1012345678"
PIDE = f"Presento controversia y apelación frente al dictamen de la junta regional. {NOMBRE}, C.C. {CC}."
SOLO_AVISA = {"evento_sin_siniestro_confirmado"}


@pytest.fixture
def fuente(tmp_path):
    def crear(*siniestros):
        filas = ", ".join(f"{{numero: '{n}', documento_afectado: '{CC}', tipo_evento: {t}}}" for n, t in siniestros)
        ruta = tmp_path / "fuente.yaml"
        ruta.write_text(f"personas: [{{documento: '{CC}', tipo_documento: CC, nombre: {NOMBRE}}}]\n"
                        f"siniestros: [{filas}]\nempresas: []\n", encoding="utf-8")
        return FuenteInstitucionalLocal(ruta)
    return crear


def evento(fuente, *anexos, cuerpo="", ia=None, siniestro=None, borrosa=False):
    kb = KBMemoria()
    sid = registrar(kb, [f"{PIDE} {cuerpo}", *anexos])
    fragmentos = kb.fragmentos(sid)
    for f in fragmentos[1:]:
        f.requiere_revision = borrosa
    datos = [dato("documento_afectado", CC, fragmentos[0].id, f"C.C. {CC}"),
             dato("nombre_afectado", NOMBRE, fragmentos[0].id, NOMBRE)]
    if ia:
        valor, cita = ia
        datos.append(dato("tipo_evento", valor, next(f.id for f in fragmentos if cita in f.texto), cita))
    if siniestro:
        datos.append(dato("numero_siniestro", siniestro, fragmentos[0].id, siniestro))
    return campos(validar(kb, sid, sugerencia(fragmentos[0].id, datos=datos), fuente=fuente))["tipo_evento"]


@pytest.mark.parametrize("texto,esperado", [
    (f"Tipo de evento: Enfermedad. Paciente {NOMBRE}", "enfermedad"),
    (f"{NOMBRE} Origen: Enfermedad laboral", "enfermedad"),
    (f"{NOMBRE} Tipo de evento: Accidente X Enfermedad", "accidente"),
    (f"{NOMBRE} Tipo de evento: Accidente  Enfermedad X", "enfermedad"),
    (f"{NOMBRE} Fecha del accidente: 12/03/2026", "accidente"),
    (f"{NOMBRE} sufrió accidente de trabajo ocurrido el 12 de marzo de 2026", "accidente"),
    (f"{NOMBRE} calificación de origen AT", "accidente"),
    (f"{NOMBRE} secuelas derivadas del accidente laboral", "accidente"),
])
def test_evento_escrito_con_su_rotulo_fecha_o_causa(fuente, texto, esperado):
    c = evento(fuente(), texto)
    assert c.valor == esperado and set(c.advertencias) <= SOLO_AVISA


@pytest.mark.parametrize("texto", [
    "Tipo de evento: Accidente  Enfermedad", "Tipo de evento: Accidente / Enfermedad",
    "Calificación de accidente de trabajo o enfermedad laboral", "Origen EL, AT, PCL",
    "Antecedente de accidente de trabajo: niega", "No se trata de un accidente de trabajo", "Enfermedad laboral: no",
    "Antecedentes de accidente laboral del 12/03/2020", "En caso de accidente de trabajo llame al 6015550000",
    "Es enfermedad laboral la contraída por exposición a factores de riesgo", "Prevención de enfermedad laboral",
    "El dictamen del 12 de marzo de 2026", "Dolor at 1234567", "Se presenta controversia",
])
def test_lo_que_no_prueba_un_evento_queda_vacio(fuente, texto):
    assert evento(fuente(), f"{NOMBRE}. {texto}").valor is None


def test_nunca_hay_un_valor_por_defecto(fuente):
    assert evento(fuente()).valor is None


def test_dos_eventos_quedan_por_confirmar_con_las_dos_opciones(fuente):
    c = evento(fuente(), f"{NOMBRE} Fecha del accidente: 12/03/2026", f"{NOMBRE} Origen: enfermedad laboral")
    assert "evento_contradictorio" in c.advertencias and sorted(c.opciones) == ["accidente", "enfermedad"]
    assert c.confianza <= 0.6


def test_lo_que_pide_el_mensaje_manda_sobre_los_anexos(fuente):
    c = evento(fuente(), f"{NOMBRE} Fecha del accidente: 12/03/2020", cuerpo="Origen: enfermedad laboral.")
    assert c.valor == "enfermedad" and set(c.advertencias) <= SOLO_AVISA


@pytest.mark.parametrize("ia,aviso", [
    (("enfermedad", "Origen: enfermedad común"), "evento_de_origen_comun"),
    (("enfermedad", "Diagnóstico M75.1 síndrome de manguito"), "evento_por_el_diagnostico"),
])
def test_origen_comun_o_un_diagnostico_solo_sugieren(fuente, ia, aviso):
    c = evento(fuente(), f"{NOMBRE} {ia[1]}", ia=ia)
    assert c.valor == "enfermedad" and aviso in c.advertencias and c.opciones == ["enfermedad", "accidente"]


def test_una_mencion_suelta_necesita_que_la_lectura_la_respalde(fuente):
    texto = f"{NOMBRE} Investigó accidente de trabajo"
    assert "evento_solo_mencionado" in evento(fuente(), texto).advertencias
    assert set(evento(fuente(), texto, ia=("accidente", "accidente de trabajo")).advertencias) <= SOLO_AVISA


def test_una_pagina_borrosa_no_confunde_las_palabras_pero_si_una_casilla(fuente):
    assert "lectura_dudosa" not in evento(fuente(), f"{NOMBRE} Origen: accidente de trabajo", borrosa=True).advertencias
    assert "lectura_dudosa" in evento(fuente(), f"{NOMBRE} Tipo de evento: Accidente X Enfermedad", borrosa=True).advertencias


def test_el_siniestro_citado_del_afectado_decide_entre_menciones(fuente):
    c = evento(fuente(("501234563", "enfermedad")), f"{NOMBRE} Investigó accidente de trabajo",
               cuerpo="Siniestro 501234563", siniestro="501234563")
    assert (c.valor, c.fuente, c.advertencias) == ("enfermedad", "institucional", [])
    c = evento(fuente(("501234563", "enfermedad")), f"{NOMBRE} Fecha del accidente: 12/03/2026",
               cuerpo="Siniestro 501234563", siniestro="501234563")
    assert set(c.advertencias) - SOLO_AVISA and sorted(c.opciones) == ["accidente", "enfermedad"]


def test_el_anexo_de_otra_persona_no_dice_el_evento(fuente):
    assert evento(fuente(), "Pedro Ficticio Dos, C.C. 80999888. Fecha del accidente: 12/03/2026").valor is None


def test_un_siniestro_con_varios_tipos_se_resuelve_con_lo_escrito(fuente, monkeypatch):
    registro = fuente(("501234563", "enfermedad"))
    uno = registro.siniestros(CC)[0].model_copy(update={"tipos_evento": ("enfermedad", "accidente")})
    monkeypatch.setattr(registro, "siniestros", lambda *_, **__: [uno])
    c = evento(registro, f"{NOMBRE} Fecha del accidente: 12/03/2026", cuerpo="Siniestro 501234563", siniestro="501234563")
    assert (c.valor, c.advertencias) == ("accidente", [])
    c = evento(registro, cuerpo="Siniestro 501234563", siniestro="501234563")
    assert "siniestro_con_varios_tipos_de_evento" in c.advertencias


def test_los_avisos_del_evento_tienen_texto_en_pantalla():
    assert {"evento_contradictorio", "evento_de_origen_comun", "evento_por_el_diagnostico",
            "evento_solo_mencionado"} <= set(ADVERTENCIAS)
