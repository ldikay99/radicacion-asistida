"""Lo que dicen los radicados anteriores: con qué correo se radica a cada entidad."""
import json

import pytest

from radicacion.adaptadores.fuente_institucional_local import FuenteInstitucionalLocal
from test_p2_frenos import campos, dato, sugerencia, validar
from test_p2_remitente import CARTA_PROPIA, CITA, _datos_afectado, _preparar

BUZON, HABITUAL = "jperez@eps-ficticia.example", "radicacion@eps-ficticia.example"
NIT = "900111222"


def _fuente(tmp_path, usos: dict[str, int], nit2: dict[str, int] | None = None, persona: dict | None = None):
    fechas, empresas = {}, []
    for nit, correos in ((NIT, usos), ("900333444", nit2 or {})):
        registrados = []
        for correo, veces in correos.items():
            origenes = [f"{nit}-{correo}-{n}" for n in range(veces)]
            fechas.update({o: f"2026-01-{n % 28 + 1:02d}" for n, o in enumerate(origenes)})
            registrados.append({"correo": correo, "origenes": origenes})
        empresas.append({"nit": nit, "razon_social": f"EPS Ficticia {nit[-3:]} S.A.", "correo": "info@eps-ficticia.example",
                         "telefono": "6015550000", "departamento": "11", "municipio": "11001",
                         "correos_registrados": registrados})
    ruta = tmp_path / "fuente.json"
    ruta.write_text(json.dumps({"fechas": fechas, "personas": [persona] if persona else [], "siniestros": [],
                                "empresas": empresas}), encoding="utf-8")
    return FuenteInstitucionalLocal(ruta)


def _resolver(fuente, *extra, buzon=BUZON, texto=""):
    kb, sid, f = _preparar(texto + CARTA_PROPIA, buzon, "Correspondencia")
    datos = [*_datos_afectado(f), *(dato(c, v, f.id, q) for c, v, q in extra)]
    return campos(validar(kb, sid, sugerencia(f.id, cita=CITA, datos=datos), fuente=fuente))


def _de_la_eps(fuente):
    return _resolver(fuente, ("nit_remitente", NIT, f"NIT {NIT}"), texto=f"EPS Ficticia 222 S.A. NIT {NIT}. ")


def test_el_correo_de_la_entidad_es_el_que_mas_se_usa_al_radicarla(tmp_path):
    c = _de_la_eps(_fuente(tmp_path, {HABITUAL: 9, BUZON: 1}))["correo_remitente"]
    assert (c.valor, c.fuente, c.advertencias) == (HABITUAL, "institucional", [])


def test_sin_una_costumbre_firme_la_persona_elige(tmp_path):
    c = _de_la_eps(_fuente(tmp_path, {HABITUAL: 6, BUZON: 4}))["correo_remitente"]
    assert c.valor == HABITUAL and "varios_correos_registrados" in c.advertencias and c.opciones == [HABITUAL, BUZON]


def test_con_igual_uso_va_el_buzon_que_envia(tmp_path):
    assert _de_la_eps(_fuente(tmp_path, {HABITUAL: 5, BUZON: 5}))["correo_remitente"].valor == BUZON


def test_con_pocos_radicados_no_hay_costumbre(tmp_path):
    assert _de_la_eps(_fuente(tmp_path, {HABITUAL: 3}))["correo_remitente"].valor == BUZON


def test_el_buzon_ya_radicado_a_una_entidad_la_identifica(tmp_path):
    c = _resolver(_fuente(tmp_path, {BUZON: 9}))
    assert (c["documento_remitente"].valor, c["documento_remitente"].regla) == (NIT, "buzon_de_la_entidad")
    assert c["telefono_remitente"].valor == "6015550000"


@pytest.mark.parametrize("propios, ajenos", [(4, 0), (8, 2)])
def test_un_buzon_con_poco_historial_o_de_varias_entidades_no_identifica(tmp_path, propios, ajenos):
    c = _resolver(_fuente(tmp_path, {BUZON: propios}, {BUZON: ajenos} if ajenos else None))
    assert c["documento_remitente"].regla != "buzon_de_la_entidad"


def test_el_uso_respeta_lo_radicado_antes_del_caso(tmp_path):
    fuente = _fuente(tmp_path, {HABITUAL: 9})
    fuente._fechas["CASO"] = "2026-01-04"
    vista = fuente.antes_de("CASO")
    assert vista.empresa(NIT).uso_correos == ((HABITUAL, 3),) and vista.entidad_del_correo(HABITUAL) is None
    assert fuente.entidad_del_correo(HABITUAL).nit == NIT


def test_si_escribe_el_afectado_los_dos_lados_tienen_el_mismo_contacto(tmp_path):
    persona = {"documento": "1012345678", "tipo_documento": "CC", "nombre": "Laura Sintética Uno", "correo": "vieja@correo.example",
               "telefono": "3005550101", "direccion": "Calle 100 # 10-20", "departamento": "11", "municipio": "11001"}
    c = _resolver(_fuente(tmp_path, {}, persona=persona), ("documento_remitente", "1012345678", "1012345678"),
                  ("direccion_remitente", "Carrera 7 # 45-10", "Carrera 7 # 45-10"), buzon="laura.uno@gmail.com",
                  texto="Recibo respuesta en la Carrera 7 # 45-10. ")
    assert c["direccion_remitente"].valor == c["direccion_afectado"].valor
    assert c["telefono_remitente"].valor == c["telefono_afectado"].valor == "3005550101"
    assert c["correo_afectado"].valor == c["correo_remitente"].valor == "laura.uno@gmail.com"
