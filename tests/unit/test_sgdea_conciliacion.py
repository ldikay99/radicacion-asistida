"""Conciliación sobre SGDEA: rutas en null (deshabilitada)."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sgdea_apoyo import CATALOGO, ID_RADICADO, SGDEAFalso, catalogo_con, cliente, respuesta

from radicacion.adaptadores.sgdea_cliente import ErrorSGDEA
from radicacion.adaptadores.sgdea_conciliacion import ZONA_SGDEA, ConciliacionSGDEA
from radicacion.dominio.modelos import OrigenDecision
from radicacion.puertos import ConciliacionRadicacion, ConsultaConciliacion

RECIBIDO = datetime(2026, 12, 1, 15, tzinfo=timezone.utc)
RUTAS = dict(consultar_radicado="/radicados/numero/{numero}",
             buscar_radicados="/radicados/buscar/{documento}/{desde}/{hasta}",
             trazabilidad_radicado="/trazabilidad/radicado/{id}")
REGISTRO = {"id": ID_RADICADO, "idRadicado": "ENT20260000000777", "expediente": "EXP-1", "estado": "Radicado",
            "fechaRadicacion": "02/12/2026 09:30:00", "usuarioRadicador": "radicador.sintetico",
            "descripcion": "Recibido: 2026-12-01", "numeroDocumentoAfectado": "1012345678",
            "emailRemitente": "ana@correo.test", "numeroSiniestro": "501234563"}


def _consulta(**cambios) -> ConsultaConciliacion:
    base = dict(solicitud_id="sol_x", referencia="[RAD-IA:sol_x]", recibido_en=RECIBIDO, documento="1012345678",
                remitente="ana@correo.test", anexos=("acta.pdf",))
    return ConsultaConciliacion(**{**base, **cambios})


def _adaptador(servidor: SGDEAFalso, **rutas) -> ConciliacionSGDEA:
    return ConciliacionSGDEA(cliente(servidor, catalogo_con(**rutas)), CATALOGO, ventana_dias=3)


def test_sin_rutas_configuradas_queda_deshabilitada():
    adaptador = _adaptador(SGDEAFalso())
    assert isinstance(adaptador, ConciliacionRadicacion) and adaptador.habilitada is False


def test_busqueda_por_documento_y_fechas_normaliza_el_radicado():
    servidor = SGDEAFalso()
    servidor.documentos[ID_RADICADO] = ["ENT20260000000777.pdf", "acta.pdf"]
    servidor.en("GET", "/radicados/buscar/1012345678/2026-11-28/2026-12-04", respuesta(200, {"content": [REGISTRO]}))
    servidor.en("GET", f"/trazabilidad/radicado/{ID_RADICADO}",
                respuesta(200, [{"comentario": "Radicación [RAD-IA:sol_x]"}]))
    adaptador = _adaptador(servidor, **RUTAS)
    [r] = adaptador.consultar(_consulta())
    assert adaptador.habilitada
    assert (r.numero_radicado, r.id_sgdea, r.expediente, r.estado, r.usuario) == (
        "ENT20260000000777", ID_RADICADO, "EXP-1", "Radicado", "radicador.sintetico")
    assert r.radicado_en == datetime(2026, 12, 2, 9, 30, tzinfo=ZONA_SGDEA)
    assert "Radicación [RAD-IA:sol_x]" in r.textos and r.documentos is None
    assert (r.documento, r.remitente, r.valores["numero_siniestro"]) == ("1012345678", "ana@correo.test", "501234563")


def test_sin_marca_consulta_los_documentos_para_comparar_anexos():
    servidor = SGDEAFalso()
    servidor.documentos[ID_RADICADO] = ["ENT20260000000777.pdf", "acta.pdf"]
    servidor.en("GET", "/radicados/buscar/1012345678/2026-11-28/2026-12-04", respuesta(200, [REGISTRO]))
    [r] = _adaptador(servidor, buscar_radicados=RUTAS["buscar_radicados"]).consultar(_consulta())
    assert r.documentos == ("ENT20260000000777.pdf", "acta.pdf") and not servidor.a("GET", "/trazabilidad/radicado/991")


def test_numero_conocido_usa_la_consulta_por_numero():
    servidor = SGDEAFalso()
    servidor.en("GET", "/radicados/numero/ENT20260000000777", respuesta(200, REGISTRO))
    [r] = _adaptador(servidor, **RUTAS).consultar(_consulta(numero_radicado="ENT20260000000777", anexos=()))
    assert r.numero_radicado == "ENT20260000000777"
    assert not [x for x in servidor.llamadas if x.url.path.startswith("/radicados/buscar")]


def test_no_encontrado_y_falla_de_sgdea():
    servidor = SGDEAFalso()
    adaptador = _adaptador(servidor, buscar_radicados=RUTAS["buscar_radicados"])
    assert adaptador.consultar(_consulta()) == []
    servidor.en("GET", "/radicados/buscar/1012345678/2026-11-28/2026-12-04", respuesta(503))
    with pytest.raises(ErrorSGDEA):
        adaptador.consultar(_consulta())


def test_candidatos_acotados_y_registros_sin_numero_descartados():
    servidor = SGDEAFalso()
    registros = [{**REGISTRO, "idRadicado": f"R{i}", "id": None} for i in range(30)] + [{"descripcion": "x"}]
    servidor.en("GET", "/radicados/buscar/1012345678/2026-11-28/2026-12-04", respuesta(200, registros))
    adaptador = _adaptador(servidor, buscar_radicados=RUTAS["buscar_radicados"])
    assert len(adaptador.consultar(_consulta(anexos=()))) == 20


def test_sin_documento_ni_numero_no_busca_radicados():
    servidor = SGDEAFalso()
    adaptador = _adaptador(servidor, **RUTAS)
    assert adaptador.consultar(_consulta(documento=None)) == []
    assert not [x for x in servidor.llamadas if x.url.path.startswith("/radicados/buscar")]


def test_busqueda_por_documento_disponible_solo_con_su_ruta():
    assert _adaptador(SGDEAFalso(), **RUTAS).por_documento is True
    solo_numero = _adaptador(SGDEAFalso(), consultar_radicado=RUTAS["consultar_radicado"])
    assert solo_numero.habilitada is True and solo_numero.por_documento is False


CODIFICADO = {**REGISTRO, "generoId": "6", "tipoDocumentoAfectado": "1", "tipoEvento": "2", "paisAfectado": "425",
              "departamentoAfectado": "6", "municipioAfectado": "149", "constancia": "true",
              "fechaDictamen": "15/03/2026", "tipoSolicitud": "4", "tipoTramite": "Medicina laboral",
              "tipoRemitente": "97"}


def test_valores_finales_se_traducen_a_valores_internos_y_el_codigo_desconocido_no_se_compara():
    servidor = SGDEAFalso()
    servidor.en("GET", "/radicados/numero/ENT20260000000777", respuesta(200, CODIFICADO))
    consulta = _consulta(numero_radicado="ENT20260000000777", anexos=(),
                         sugeridos={"genero_afectado": "INDETERMINADO", "tipo_remitente": "afectado"})
    [r] = _adaptador(servidor, **RUTAS).consultar(consulta)
    assert {k: r.valores[k] for k in ("genero_afectado", "tipo_documento_afectado", "tipo_evento", "pais_afectado",
                                      "departamento_afectado", "municipio_afectado", "constancia_ejecutoria",
                                      "fecha_dictamen", "tipo_solicitud", "tipo_tramite")} == {
        "genero_afectado": "INDETERMINADO", "tipo_documento_afectado": "CC", "tipo_evento": "enfermedad",
        "pais_afectado": "CO", "departamento_afectado": "11", "municipio_afectado": "11001",
        "constancia_ejecutoria": "si", "fecha_dictamen": "2026-03-15", "tipo_solicitud": "controversia",
        "tipo_tramite": "medicina_laboral"}
    assert "tipo_remitente" not in r.valores and r.no_comparables == ("tipo_remitente",)


def test_tipo_remitente_se_traduce_con_el_catalogo_del_tramite_del_radicado():
    servidor = SGDEAFalso()
    servidor.en("GET", "/radicados/numero/ENT20260000000777", respuesta(200, {**CODIFICADO, "tipoRemitente": "2"}))
    [r] = _adaptador(servidor, **RUTAS).consultar(_consulta(numero_radicado="ENT20260000000777", anexos=()))
    assert r.valores["tipo_remitente"] == "apoderado"


def test_genero_compartido_sin_sugerencia_toma_el_primer_valor_del_codigo():
    servidor = SGDEAFalso()
    servidor.en("GET", "/radicados/numero/ENT20260000000777", respuesta(200, CODIFICADO))
    [r] = _adaptador(servidor, **RUTAS).consultar(_consulta(numero_radicado="ENT20260000000777", anexos=(),
                                                             sugeridos={"genero_afectado": "MUJER"}))
    assert r.valores["genero_afectado"] == "OTRO"


@pytest.mark.parametrize("valor, origen", [("humano", OrigenDecision.RADICADOR), ("Automático", OrigenDecision.AUTOMATICA),
                                           ("otro", None)])
def test_origen_de_la_radicacion_si_la_respuesta_lo_trae(valor, origen):
    servidor = SGDEAFalso()
    servidor.en("GET", "/radicados/numero/ENT20260000000777", respuesta(200, {**REGISTRO, "origen": valor}))
    [r] = _adaptador(servidor, **RUTAS).consultar(_consulta(numero_radicado="ENT20260000000777", anexos=()))
    assert r.origen == origen


def _paginado(servidor: SGDEAFalso, max_paginas: int = 5) -> ConciliacionSGDEA:
    cat = catalogo_con(buscar_radicados="/radicados/buscar/{documento}/{desde}/{hasta}/{pagina}")
    cat = cat.model_copy(update={"paginacion": cat.paginacion.model_copy(update={"max_paginas": max_paginas})})
    return ConciliacionSGDEA(cliente(servidor, cat), CATALOGO, ventana_dias=3)


def test_paginacion_lee_hasta_la_ultima_pagina():
    servidor = SGDEAFalso()
    base = "/radicados/buscar/1012345678/2026-11-28/2026-12-04"
    servidor.en("GET", f"{base}/0", respuesta(200, {"content": [{**REGISTRO, "idRadicado": "R0"}], "last": False}))
    marcado = {**REGISTRO, "idRadicado": "R1", "descripcion": "[RAD-IA:sol_x] Controversia"}
    servidor.en("GET", f"{base}/1", respuesta(200, {"content": [marcado], "last": True}))
    radicados = _paginado(servidor).consultar(_consulta(anexos=()))
    assert [r.numero_radicado for r in radicados] == ["R1", "R0"]
    assert not servidor.a("GET", f"{base}/2")


def test_paginacion_respeta_el_tope_de_paginas():
    servidor = SGDEAFalso()
    base = "/radicados/buscar/1012345678/2026-11-28/2026-12-04"
    for pagina in range(4):
        servidor.en("GET", f"{base}/{pagina}", respuesta(200, {"content": [{**REGISTRO, "idRadicado": f"R{pagina}"}],
                                                                "totalPages": 9}))
    assert len(_paginado(servidor, max_paginas=2).consultar(_consulta(anexos=()))) == 2
    assert len([x for x in servidor.llamadas if x.url.path.startswith(base)]) == 2


def test_candidato_con_la_marca_se_conserva_al_truncar():
    servidor = SGDEAFalso()
    registros = [{**REGISTRO, "idRadicado": f"R{i}", "id": None} for i in range(30)]
    registros[25]["descripcion"] = "[RAD-IA:sol_x] Controversia"
    servidor.en("GET", "/radicados/buscar/1012345678/2026-11-28/2026-12-04", respuesta(200, registros))
    radicados = _adaptador(servidor, buscar_radicados=RUTAS["buscar_radicados"]).consultar(_consulta(anexos=()))
    assert len(radicados) == 20 and radicados[0].numero_radicado == "R25"


@pytest.mark.parametrize("valor", ["01/12/2026", "2026-12-01"])
def test_fecha_sin_hora_queda_marcada(valor):
    servidor = SGDEAFalso()
    servidor.en("GET", "/radicados/numero/ENT20260000000777", respuesta(200, {**REGISTRO, "fechaRadicacion": valor}))
    [r] = _adaptador(servidor, **RUTAS).consultar(_consulta(numero_radicado="ENT20260000000777", anexos=()))
    assert r.radicado_sin_hora and r.radicado_en.date().isoformat() == "2026-12-01"


def test_fecha_con_hora_no_queda_marcada():
    servidor = SGDEAFalso()
    servidor.en("GET", "/radicados/numero/ENT20260000000777", respuesta(200, REGISTRO))
    [r] = _adaptador(servidor, **RUTAS).consultar(_consulta(numero_radicado="ENT20260000000777", anexos=()))
    assert not r.radicado_sin_hora
