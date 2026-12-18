import json

from radicacion.adaptadores.fuente_institucional_local import FuenteInstitucionalLocal
from radicacion.p2_analisis.fuentes import EmpresaInstitucional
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


def test_el_correo_mas_usado_antes_no_reemplaza_al_buzon_de_la_entidad(tmp_path):
    con_historial = _de_la_eps(_fuente(tmp_path, {HABITUAL: 9, BUZON: 1}))["correo_remitente"]
    sin_historial = _de_la_eps(_fuente(tmp_path, {}))["correo_remitente"]
    assert (con_historial.valor, con_historial.fuente) == (sin_historial.valor, sin_historial.fuente) == (BUZON, "canal")


def test_un_buzon_radicado_antes_no_identifica_a_la_entidad_sin_nit_ni_razon_social(tmp_path):
    c = _resolver(_fuente(tmp_path, {BUZON: 9}))
    assert c["documento_remitente"].regla != "buzon_de_la_entidad"


def test_la_fuente_local_no_da_lo_que_la_consulta_de_sgdea_no_trae(tmp_path):
    fuente = _fuente(tmp_path, {HABITUAL: 9})
    assert not hasattr(fuente, "entidad_del_correo")
    assert set(EmpresaInstitucional.model_fields) >= {"correo", "telefono", "direccion"}
    assert not {"uso_correos", "correos_registrados"} & set(EmpresaInstitucional.model_fields)


def test_si_escribe_el_afectado_los_dos_lados_tienen_el_mismo_contacto(tmp_path):
    persona = {"documento": "1012345678", "tipo_documento": "CC", "nombre": "Laura Sintética Uno", "correo": "vieja@correo.example",
               "telefono": "3005550101", "direccion": "Calle 100 # 10-20", "departamento": "11", "municipio": "11001"}
    c = _resolver(_fuente(tmp_path, {}, persona=persona), ("documento_remitente", "1012345678", "1012345678"),
                  ("direccion_remitente", "Carrera 7 # 45-10", "Carrera 7 # 45-10"), buzon="laura.uno@gmail.com",
                  texto="Recibo respuesta en la Carrera 7 # 45-10. ")
    assert c["direccion_remitente"].valor == c["direccion_afectado"].valor
    assert c["telefono_remitente"].valor == c["telefono_afectado"].valor == "3005550101"
    assert c["correo_afectado"].valor == c["correo_remitente"].valor == "laura.uno@gmail.com"
