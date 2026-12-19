import json

import pytest

from radicacion.adaptadores.fuente_institucional_local import FuenteInstitucionalLocal
from test_p2_frenos import campos, dato, sugerencia, validar
from test_p2_remitente import CARTA_PROPIA, CITA, _datos_afectado, _preparar

BUZON, HABITUAL = "jperez@eps-ficticia.example", "radicacion@eps-ficticia.example"
NIT = "900111222"


def _fuente(tmp_path, usos: dict[str, int], nit2: dict[str, int] | None = None, persona: dict | None = None,
            contactos: dict[str, list[dict]] | None = None):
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
    radicados = {}
    for nit, filas in (contactos or {}).items():
        radicados[nit] = [{"origen": f"{nit}-c-{n}", **fila} for n, fila in enumerate(filas)]
        fechas.update({f"{nit}-c-{n}": f"2026-02-{n % 28 + 1:02d}" for n in range(len(filas))})
    ruta.write_text(json.dumps({"fechas": fechas, "personas": [persona] if persona else [], "siniestros": [],
                                "empresas": empresas, "contactos_radicados": radicados}), encoding="utf-8")
    return FuenteInstitucionalLocal(ruta)


def _resolver(fuente, *extra, buzon=BUZON, texto=""):
    kb, sid, f = _preparar(texto + CARTA_PROPIA, buzon, "Correspondencia")
    datos = [*_datos_afectado(f), *(dato(c, v, f.id, q) for c, v, q in extra)]
    return campos(validar(kb, sid, sugerencia(f.id, cita=CITA, datos=datos), fuente=fuente))


def _de_la_eps(fuente, buzon=BUZON, texto=""):
    return _resolver(fuente, ("nit_remitente", NIT, f"NIT {NIT}"), buzon=buzon,
                     texto=f"EPS Ficticia 222 S.A. NIT {NIT}. {texto}")


TERCERO = "envios@operador-ficticio.example"


def test_otro_buzon_del_mismo_dominio_exacto_gana_el_mas_usado_y_el_canal_queda_como_opcion(tmp_path):
    kb, sid, f = _preparar(f"EPS Ficticia 222 S.A. NIT {NIT}. " + CARTA_PROPIA, BUZON, "Correspondencia")
    s = sugerencia(f.id, cita=CITA, datos=[*_datos_afectado(f), dato("nit_remitente", NIT, f.id, f"NIT {NIT}")])
    r = validar(kb, sid, s, fuente=_fuente(tmp_path, {HABITUAL: 9, BUZON: 1}))
    c = campos(r)["correo_remitente"]
    assert (c.valor, c.fuente, c.advertencias) == (HABITUAL, "institucional", [])
    assert c.opciones == [HABITUAL, BUZON]
    assert "correo_del_canal_es_de_un_tercero" not in r.observaciones


def test_el_buzon_que_mas_se_usa_se_confirma(tmp_path):
    c = _de_la_eps(_fuente(tmp_path, {BUZON: 9, HABITUAL: 1}))["correo_remitente"]
    assert (c.valor, c.fuente) == (BUZON, "canal")
    assert c.opciones == [BUZON, "info@eps-ficticia.example"]


def test_sin_historial_el_correo_es_el_de_siempre(tmp_path):
    c = _de_la_eps(_fuente(tmp_path, {}))["correo_remitente"]
    assert (c.valor, c.fuente, c.opciones) == (BUZON, "canal", [BUZON, "info@eps-ficticia.example"])


@pytest.mark.parametrize("buzon, habitual", [("radicacion@eps-ficticia.com", "radicacion@eps-ficticia.co"),
                                             ("radicacion@eps-ficticia.co", "radicacion@eps-ficticia.com"),
                                             ("juridica@eps-ficticia.com.co", "radicacion@eps-ficticia.co")])
def test_con_otro_sufijo_gana_el_habitual_y_el_buzon_queda_como_opcion(tmp_path, buzon, habitual):
    c = _de_la_eps(_fuente(tmp_path, {habitual: 30}), buzon=buzon)["correo_remitente"]
    assert (c.valor, c.fuente, c.advertencias) == (habitual, "institucional", []) and c.opciones == [habitual, buzon]


def test_desde_un_proveedor_publico_sin_la_entidad_confirmada_queda_el_buzon(tmp_path):
    buzon = "eps.ficticia.juridica@gmail.com"
    c = _de_la_eps(_fuente(tmp_path, {"eps.ficticia@gmail.com": 30}), buzon=buzon)["correo_remitente"]
    assert (c.valor, c.fuente) == (buzon, "canal")


def test_sin_costumbre_firme_el_buzon_de_la_entidad_queda_entre_las_opciones(tmp_path):
    otro = "juridica@eps-ficticia.example"
    c = _de_la_eps(_fuente(tmp_path, {HABITUAL: 6, otro: 4}))["correo_remitente"]
    assert c.valor == HABITUAL and "varios_correos_registrados" in c.advertencias
    assert c.opciones == [HABITUAL, BUZON, otro]


def test_un_buzon_de_otro_dominio_ya_usado_no_contradice_la_entidad_pero_el_correo_es_el_habitual(tmp_path):
    kb, sid, f = _preparar(f"EPS Ficticia 222 S.A. NIT {NIT}. " + CARTA_PROPIA, TERCERO, "Correspondencia")
    s = sugerencia(f.id, cita=CITA, datos=[*_datos_afectado(f), dato("nit_remitente", NIT, f.id, f"NIT {NIT}")])
    r = validar(kb, sid, s, fuente=_fuente(tmp_path, {HABITUAL: 9, TERCERO: 2}))
    assert not any(o.startswith("discrepancia_nit") for o in r.observaciones), r.observaciones
    c = campos(r)["correo_remitente"]
    assert (c.valor, c.fuente) == (HABITUAL, "institucional") and "correo_del_canal_es_de_un_tercero" in r.observaciones


def test_el_buzon_que_es_el_mas_usado_al_radicar_la_entidad_queda_confirmado(tmp_path):
    kb, sid, f = _preparar(f"EPS Ficticia 222 S.A. NIT {NIT}. " + CARTA_PROPIA, TERCERO, "Correspondencia")
    s = sugerencia(f.id, cita=CITA, datos=[*_datos_afectado(f), dato("nit_remitente", NIT, f.id, f"NIT {NIT}")])
    r = validar(kb, sid, s, fuente=_fuente(tmp_path, {TERCERO: 9}))
    c = campos(r)["correo_remitente"]
    assert (c.valor, c.fuente) == (TERCERO, "canal") and "correo_del_canal_es_de_un_tercero" not in r.observaciones


def test_con_el_buzon_de_un_tercero_va_el_correo_con_que_se_radica_a_la_entidad(tmp_path):
    c = _de_la_eps(_fuente(tmp_path, {HABITUAL: 9}), buzon=TERCERO,
                   texto="Correo de contacto info@eps-ficticia.example. ")["correo_remitente"]
    assert (c.valor, c.fuente, c.advertencias) == (HABITUAL, "institucional", [])


def test_con_un_tercero_y_sin_costumbre_firme_la_persona_elige(tmp_path):
    otro = "juridica@eps-ficticia.example"
    c = _de_la_eps(_fuente(tmp_path, {HABITUAL: 6, otro: 4}), buzon=TERCERO,
                   texto="Correo de contacto info@eps-ficticia.example. ")["correo_remitente"]
    assert c.valor == HABITUAL and "varios_correos_registrados" in c.advertencias
    assert c.opciones == [HABITUAL, TERCERO, otro]


def test_con_un_tercero_y_pocos_radicados_va_el_correo_registrado(tmp_path):
    c = _de_la_eps(_fuente(tmp_path, {HABITUAL: 3}), buzon=TERCERO,
                   texto="Correo de contacto info@eps-ficticia.example. ")["correo_remitente"]
    assert c.valor == "info@eps-ficticia.example"


def test_el_buzon_ya_radicado_a_una_entidad_la_identifica(tmp_path):
    c = _resolver(_fuente(tmp_path, {BUZON: 9}))
    assert (c["documento_remitente"].valor, c["documento_remitente"].regla) == (NIT, "buzon_de_la_entidad")
    assert c["telefono_remitente"].valor == "6015550000"


@pytest.mark.parametrize("propios, ajenos", [(4, 0), (8, 2)])
def test_un_buzon_con_poco_historial_o_de_varias_entidades_no_identifica(tmp_path, propios, ajenos):
    c = _resolver(_fuente(tmp_path, {BUZON: propios}, {BUZON: ajenos} if ajenos else None))
    assert c["documento_remitente"].regla != "buzon_de_la_entidad"


def test_sin_historial_el_buzon_no_identifica_a_la_entidad(tmp_path):
    assert _resolver(_fuente(tmp_path, {}))["documento_remitente"].regla != "buzon_de_la_entidad"


def test_el_buzon_de_un_apoderado_no_identifica_a_la_entidad(tmp_path):
    c = _resolver(_fuente(tmp_path, {BUZON: 9}), ("tipo_remitente", "apoderado", "en calidad de apoderado"),
                  texto="Actúo en calidad de apoderado. ")
    assert c["documento_remitente"].regla != "buzon_de_la_entidad"


def test_si_escribe_el_afectado_los_dos_lados_tienen_el_mismo_contacto(tmp_path):
    persona = {"documento": "1012345678", "tipo_documento": "CC", "nombre": "Laura Sintética Uno", "correo": "vieja@correo.example",
               "telefono": "3005550101", "direccion": "Calle 100 # 10-20", "departamento": "11", "municipio": "11001"}
    c = _resolver(_fuente(tmp_path, {}, persona=persona), ("documento_remitente", "1012345678", "1012345678"),
                  ("direccion_remitente", "Carrera 7 # 45-10", "Carrera 7 # 45-10"), buzon="laura.uno@gmail.com",
                  texto="Recibo respuesta en la Carrera 7 # 45-10. ")
    assert c["direccion_remitente"].valor == c["direccion_afectado"].valor
    assert c["telefono_remitente"].valor == c["telefono_afectado"].valor == "3005550101"
    assert c["correo_afectado"].valor == c["correo_remitente"].valor == "laura.uno@gmail.com"


def _radicados(n: int, **dato) -> list[dict]:
    return [dict(dato) for _ in range(n)]


ANTIOQUIA = {"pais": 425, "departamento": "5", "municipio": "5001", "direccion": "Calle 10 # 20-30",
             "telefono": "6044440000"}


def test_lo_que_sgdea_registro_al_radicar_la_entidad_gana_a_su_ficha(tmp_path):
    c = _de_la_eps(_fuente(tmp_path, {}, contactos={NIT: _radicados(5, **ANTIOQUIA) + _radicados(1, telefono="6015550000")}))
    assert [c[f"{d}_remitente"].valor for d in ("departamento", "municipio", "telefono")] == ["05", "05001", "6044440000"]
    assert c["direccion_remitente"].valor == "Calle 10 # 20-30"
    assert {c[f"{d}_remitente"].fuente for d in ("departamento", "municipio", "direccion", "telefono")} == {"institucional"}


@pytest.mark.parametrize("filas", [_radicados(4, **ANTIOQUIA),
                                   _radicados(4, **ANTIOQUIA) + _radicados(2, municipio="11001", telefono="6017770000")])
def test_con_pocos_radicados_o_sin_un_valor_firme_queda_la_ficha(tmp_path, filas):
    c = _de_la_eps(_fuente(tmp_path, {}, contactos={NIT: filas}))
    assert (c["municipio_remitente"].valor, c["telefono_remitente"].valor) == ("11001", "6015550000")


def test_una_entidad_fuera_del_registro_toma_su_ubicacion_de_sus_radicados(tmp_path):
    otro = "900555666"
    c = _resolver(_fuente(tmp_path, {}, contactos={otro: _radicados(6, **ANTIOQUIA)}),
                  ("nit_remitente", otro, f"NIT {otro}"), texto=f"Empresa Ficticia S.A.S. NIT {otro}. ")
    assert (c["documento_remitente"].valor, c["municipio_remitente"].valor, c["pais_remitente"].valor) == (otro, "05001", "CO")


def test_el_contacto_habitual_de_una_entidad_sin_confirmar_se_propone_para_revisar(tmp_path):
    otro = "900555667"
    c = _resolver(_fuente(tmp_path, {}, contactos={otro: _radicados(6, **ANTIOQUIA)}),
                  ("nit_remitente", otro, f"NIT {otro}"), texto=f"Empresa Sintética S.A.S. NIT {otro}. ")
    for d in ("municipio", "direccion", "telefono"):
        assert c[f"{d}_remitente"].fuente == "institucional"
        assert "contacto_de_entidad_no_confirmada" in c[f"{d}_remitente"].advertencias
    registrada = _de_la_eps(_fuente(tmp_path, {}, contactos={NIT: _radicados(6, **ANTIOQUIA)}))
    assert not any("contacto_de_entidad_no_confirmada" in registrada[f"{d}_remitente"].advertencias
                   for d in ("municipio", "direccion", "telefono"))


# Con historia dividida el habitual acierta más que el canal (6 contra 3), pero sin historia firme no se radica solo.
def test_sin_historia_firme_el_correo_habitual_queda_propuesto_y_en_revision(tmp_path):
    kb, sid, f = _preparar(f"EPS Ficticia 222 S.A. NIT {NIT}. " + CARTA_PROPIA, BUZON, "Correspondencia")
    s = sugerencia(f.id, cita=CITA, datos=[*_datos_afectado(f), dato("nit_remitente", NIT, f.id, f"NIT {NIT}")])
    for usos, en_revision in (({HABITUAL: 7, "juridica@eps-ficticia.example": 3}, True), ({HABITUAL: 8, BUZON: 2}, False)):
        r = validar(kb, sid, s, fuente=_fuente(tmp_path, usos))
        assert campos(r)["correo_remitente"].valor == HABITUAL
        assert ("revision:correo_remitente:varios_correos_registrados" in r.observaciones) is en_revision
