"""Fuente institucional sobre SGDEA: siglas por tipo."""
from __future__ import annotations

import logging

import httpx
import pytest

from radicacion.adaptadores.fuente_institucional_sgdea import FuenteInstitucionalSGDEA
from radicacion.adaptadores.sgdea_cliente import ErrorSGDEA
from radicacion.campos import validar
from radicacion.p2_analisis.fuentes import FuenteInstitucional
from radicacion.transversal.resiliencia import CircuitoAbierto, CortaCircuitos
from sgdea_apoyo import SGDEAFalso, cliente, falla, respuesta

PERSONA = {
    "numeroDocumento": "52123456", "tipoDocumento": "CC", "nombre1": "Laura", "nombre2": None,
    "apellido1": "Sintética", "apellido2": "Uno", "genero": "2", "email": "laura@correo.test",
    "telefono": "3005550102", "direccion": "CL 10 20 30", "pais": {"idPais": 425},
    "departamento": {"idDepartamento": 6}, "municipio": {"idMunicipio": 999999, "nombre": "Chía"},
    "siniestros": [{"idSiniestro": 501234563, "fechaAT": "2024/01/02 00:00:00", "tipoEvento": "Accidente de trabajo"},
                   {"idSiniestro": 501234563}, {"idSiniestro": None}],
}


def _personas(servidor: SGDEAFalso, encontrados: dict[tuple[str, str], dict]) -> None:
    def manejar(request: httpx.Request) -> httpx.Response:
        clave = (request.url.params["tipoDocumento"], request.url.params["numeroDocumento"])
        return httpx.Response(200, json=encontrados[clave]) if clave in encontrados else httpx.Response(404)
    servidor.en("GET", "/personas", manejar)


def _consultas(servidor: SGDEAFalso) -> list[tuple[str, str]]:
    return [(r.url.params["tipoDocumento"], r.url.params["numeroDocumento"]) for r in servidor.a("GET", "/personas")]


def _fuente(servidor: SGDEAFalso, **opciones) -> FuenteInstitucionalSGDEA:
    return FuenteInstitucionalSGDEA(cliente(servidor), **opciones)


def test_cumple_el_puerto():
    assert isinstance(_fuente(SGDEAFalso()), FuenteInstitucional)


def test_persona_con_la_sigla_de_su_tipo_y_datos_en_divipola():
    servidor = SGDEAFalso()
    _personas(servidor, {("CC", "52123456"): PERSONA})
    [p] = _fuente(servidor).personas("52.123.456", tipo="CC")
    assert _consultas(servidor) == [("CC", "52123456")]
    assert (p.documento, p.tipo_documento, p.nombre) == ("52123456", "CC", "Laura Sintética Uno")
    assert (p.pais, p.departamento, p.municipio) == ("CO", "11", "Chía")
    assert servidor.a("GET", "/personas")[0].headers["Authorization"].startswith("Bearer ")


@pytest.mark.parametrize("tipo,sigla,numero", [("PT", "PPT", "12345678"), ("PE", "PEP", "123456789012345"),
                                               ("RC", "NUIP", "1098765432"), ("CE", "CE", "123456")])
def test_sigla_segun_el_catalogo_de_tipos(tipo, sigla, numero):
    servidor = SGDEAFalso()
    _personas(servidor, {(sigla, numero): {**PERSONA, "numeroDocumento": numero, "tipoDocumento": sigla}})
    [p] = _fuente(servidor).personas(numero, tipo=tipo)
    assert _consultas(servidor) == [(sigla, numero)] and p.tipo_documento == tipo


def test_404_con_tipo_firme_no_prueba_otras_siglas():
    servidor = SGDEAFalso()
    _personas(servidor, {})
    assert _fuente(servidor).personas("1012345678", tipo="CC") == []
    assert _consultas(servidor) == [("CC", "1012345678")]


def test_404_ambiguo_con_tipo_dudoso_prueba_alternativas_plausibles():
    servidor = SGDEAFalso()
    _personas(servidor, {("TI", "1012345678"): {**PERSONA, "numeroDocumento": "1012345678", "tipoDocumento": "TI"}})
    [p] = _fuente(servidor).personas("1012345678")
    siglas = [s for s, _ in _consultas(servidor)]
    assert siglas[:2] == ["CC", "TI"] and p.tipo_documento == "TI"
    assert "PPT" not in siglas and "PEP" not in siglas


def test_ceros_a_la_izquierda():
    servidor = SGDEAFalso()
    _personas(servidor, {("CC", "52123456"): PERSONA})
    [p] = _fuente(servidor).personas("0052123456", tipo="CC")
    assert _consultas(servidor) == [("CC", "0052123456"), ("CC", "52123456")] and p.documento == "52123456"


def test_descarta_registros_de_otro_documento_y_devuelve_todas_las_coincidencias():
    servidor = SGDEAFalso()
    otro = {**PERSONA, "numeroDocumento": "99999999"}
    duplicado = {**PERSONA, "numeroDocumento": "0052123456", "nombre1": "Laura María"}
    _personas(servidor, {("CC", "52123456"): {"content": [PERSONA, otro, duplicado]}})
    assert [p.documento for p in _fuente(servidor).personas("52123456", tipo="CC")] == ["52123456", "0052123456"]


def test_genero_del_registro_segun_el_catalogo_configurado():
    servidor = SGDEAFalso()
    _personas(servidor, {("CC", "52123456"): PERSONA})
    [p] = _fuente(servidor).personas("52123456", tipo="CC")
    assert (p.genero, p.catalogo_genero) == ("2", "sgdea_personas")
    assert validar("genero", p.genero, {"catalogo_genero": p.catalogo_genero}).normalizado == "MUJER"
    assert validar("genero", "3", {"catalogo_genero": "sgdea"}).normalizado == "HOMBRE"
    [p] = _fuente(servidor, catalogo_genero="sgdea").personas("52123456", tipo="CC")
    assert p.catalogo_genero == "sgdea"


def test_ubicacion_sin_traduccion_no_se_entrega_como_codigo():
    servidor = SGDEAFalso()
    _personas(servidor, {("CC", "52123456"): {**PERSONA, "departamento": 99, "municipio": {"idMunicipio": 999999}}})
    [p] = _fuente(servidor).personas("52123456", tipo="CC")
    assert p.departamento is None and p.municipio is None


def test_siniestros_de_la_persona_sin_repetir_la_consulta():
    servidor = SGDEAFalso()
    _personas(servidor, {("CC", "52123456"): PERSONA})
    fuente = _fuente(servidor)
    fuente.personas("52123456", tipo="CC")
    [s] = fuente.siniestros("52123456", tipo="CC")
    assert (s.numero, s.documento_afectado, s.tipo_evento) == ("501234563", "52123456", "accidente")
    assert len(_consultas(servidor)) == 1


def test_empresa_por_nit():
    servidor = SGDEAFalso()
    servidor.en("GET", "/medicina/juntas-eps-arl/numero-identificacion/860069804",
                respuesta(200, {"numeroDocumento": "860069804-2", "nombreRemitente": "Empresa Sintética A S.A.S.",
                                "correo": "contacto@empresa.test", "pais": 425, "departamento": 6, "municipio": 149}))
    e = _fuente(servidor).empresa("860.069.804-2")
    assert (e.razon_social, e.pais, e.departamento, e.municipio) == ("Empresa Sintética A S.A.S.", "CO", "11", "11001")
    assert _fuente(servidor).empresa("900123456") is None and _fuente(servidor).empresa("") is None


def test_empresa_consultada_de_nuevo_sale_de_la_cache_aunque_no_exista():
    servidor = SGDEAFalso()
    ruta = "/medicina/juntas-eps-arl/numero-identificacion/860069804"
    servidor.en("GET", ruta, respuesta(200, {"numeroDocumento": "860069804-2", "nombreRemitente": "Empresa A"}))
    fuente = _fuente(servidor)
    assert fuente.empresa("860069804").razon_social == fuente.empresa("860.069.804-2").razon_social == "Empresa A"
    assert fuente.empresa("900123456") is None and fuente.empresa("900123456") is None
    assert len(servidor.a("GET", ruta)) == 1
    assert len(servidor.a("GET", "/medicina/juntas-eps-arl/numero-identificacion/900123456")) == 1


def test_5xx_es_falla_de_la_fuente():
    servidor = SGDEAFalso()
    servidor.en("GET", "/personas", respuesta(503))
    with pytest.raises(ErrorSGDEA):
        _fuente(servidor).personas("52123456", tipo="CC")


def test_corta_circuitos_tras_n_timeouts():
    servidor = SGDEAFalso()
    servidor.en("GET", "/personas", falla(httpx.ReadTimeout))
    fuente = _fuente(servidor, circuito=CortaCircuitos(2, 60, excepciones=(ErrorSGDEA,)))
    for documento in ("52123456", "52123457"):
        with pytest.raises(ErrorSGDEA):
            fuente.personas(documento, tipo="CC")
    with pytest.raises(CircuitoAbierto):
        fuente.personas("52123458", tipo="CC")
    assert len(servidor.a("GET", "/personas")) == 2


def test_con_la_fuente_caida_el_caso_sigue_con_fuente_no_disponible():
    from radicacion.p2_analisis.capas import ConfianzaFuentes, Opcion, Resolutor, Topes, evidencia_sistema
    from radicacion.campos.esquema import cargar_esquema
    from radicacion.dominio.modelos import TipoGestion
    servidor = SGDEAFalso()
    servidor.en("GET", "/personas", falla(httpx.ReadTimeout))
    fuente = _fuente(servidor, circuito=CortaCircuitos(1, 60, excepciones=(ErrorSGDEA,)))
    opciones = {"documento_afectado": [Opcion("CC 52123456", "formulario", "formulario",
                                              evidencia_sistema("canal", "CC 52123456"), 0.95)]}
    for _ in range(2):
        r = Resolutor(cargar_esquema(), fuente, ConfianzaFuentes(), Topes()).resolver(TipoGestion.PQRD, None, opciones)
        assert ("fuente:no_disponible", Topes().fuente_no_disponible) in r.hallazgos
    assert len(servidor.a("GET", "/personas")) == 1


def test_logs_sin_documentos_ni_nombres(caplog):
    caplog.set_level(logging.DEBUG)
    servidor = SGDEAFalso()
    _personas(servidor, {("CC", "52123456"): PERSONA})
    fuente = _fuente(servidor)
    fuente.personas("52123456", tipo="CC")
    fuente.empresa("860069804")
    for sensible in ("52123456", "Laura", "laura@correo.test", "3005550102", "tok-1-sintetico"):
        assert sensible not in caplog.text


def test_genero_ninguno_de_sgdea_no_se_entrega_como_dato():
    servidor = SGDEAFalso()
    _personas(servidor, {("CC", "52123456"): {**PERSONA, "genero": "1"}})
    [p] = _fuente(servidor).personas("52123456", tipo="CC")
    assert (p.genero, p.catalogo_genero) == (None, None)


@pytest.mark.parametrize("tipo_reportado, esperado", [("NI", "NIT"), ("10", "NIT"), ("7", "RC"), ("1", "CC"),
                                                      ("CC", "CC"), ("4", "PT"), ("12", None)])
def test_tipo_de_documento_de_personas_acepta_siglas_y_codigos_reales(tipo_reportado, esperado):
    servidor = SGDEAFalso()
    _personas(servidor, {("CC", "52123456"): {**PERSONA, "tipoDocumento": tipo_reportado}})
    [p] = _fuente(servidor).personas("52123456", tipo="CC")
    assert p.tipo_documento == (esperado or "CC")


def test_registro_de_empresas_solo_con_la_ruta_del_listado_configurada():
    from radicacion.campos.sgdea import cargar_catalogo_sgdea

    servidor = SGDEAFalso()
    servidor.en("GET", "/medicina/juntas-eps-arl", respuesta(200, [
        {"numeroDocumento": "860069804-2", "nombreRemitente": "Empresa Sintética A S.A.S.", "correo": "a@empresa.test"},
        {"numeroDocumento": None, "nombreRemitente": "Sin NIT"}]))
    assert _fuente(servidor).empresas_registradas() == []
    assert not servidor.a("GET", "/medicina/juntas-eps-arl")
    base = cargar_catalogo_sgdea()
    catalogo = base.model_copy(update={"rutas": base.rutas.model_copy(
        update={"empresas_listado": "/medicina/juntas-eps-arl"})})
    fuente = FuenteInstitucionalSGDEA(cliente(servidor, catalogo))
    [e] = fuente.empresas_registradas()
    assert (e.nit, e.razon_social) == ("860069804-2", "Empresa Sintética A S.A.S.")
    fuente.empresas_registradas()
    assert len(servidor.a("GET", "/medicina/juntas-eps-arl")) == 1
