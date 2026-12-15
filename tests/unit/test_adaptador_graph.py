"""FuenteGraph: lectura en flujo, reclamo atómico con ETag, máquina de estados en categorías y movimiento."""
from __future__ import annotations

from datetime import timedelta

import httpx
import pytest
from graph_falso import BASE, BuzonGraph, mime

from radicacion.adaptadores.fuente_graph import CategoriasCorreo, ConfigGraph, FuenteGraph
from radicacion.config import Config
from radicacion.dominio.modelos import Canal
from radicacion.puertos import Cierre, FuenteRecepcion, MensajeEntrada, MensajeNoDisponible, TipoIngreso


def _buzon(*ids: str, **kw) -> BuzonGraph:
    buzon = BuzonGraph(**kw)
    for i in ids:
        buzon.agregar(i, mime(f"Asunto {i}"))
    return buzon


def test_cumple_el_puerto():
    assert isinstance(_buzon().fuente(), FuenteRecepcion)


def test_lee_mensajes_paginados_como_solicitudes():
    buzon = _buzon("m1", "m2", "m3", por_pagina=1)
    fuente = buzon.fuente()
    solicitudes = [fuente.descargar(m) for m in fuente.pendientes(limite=10)]
    assert [s.asunto for s, _ in solicitudes] == ["Asunto m1", "Asunto m2", "Asunto m3"]
    s, contenidos = solicitudes[0]
    assert s.canal == Canal.CORREO and s.id_externo == "graph:m1"
    assert len(s.anexos) == 1 and contenidos[s.anexos[0].id].startswith(b"%PDF")
    assert buzon.tokens == 1


def test_respeta_el_limite_y_no_lee_contenido_al_listar():
    buzon = _buzon("m1", "m2")
    pendientes = list(buzon.fuente().pendientes(limite=1))
    assert [m.id_externo for m in pendientes] == ["graph:m1"]
    assert not any(r.url.path.endswith("/$value") for r in buzon.peticiones)


def test_reintenta_ante_429_y_5xx():
    buzon = _buzon("m1")
    buzon.fallas["listar"] = [429, 503]
    assert len(list(buzon.fuente().pendientes(limite=5))) == 1


def test_error_no_reintentable_se_propaga():
    def servidor(req: httpx.Request) -> httpx.Response:
        if "oauth2" in req.url.path:
            return httpx.Response(200, json={"access_token": "t1", "expires_in": 3600})
        return httpx.Response(400)
    fuente = FuenteGraph(ConfigGraph("t", "c", "s", "b@e.co"), httpx.Client(transport=httpx.MockTransport(servidor)))
    with pytest.raises(httpx.HTTPStatusError):
        list(fuente.pendientes())


def test_pide_ids_inmutables_y_filtra_por_ventana():
    buzon = _buzon("m1")
    list(buzon.fuente(ventana_dias=30).pendientes())
    listado = buzon.peticiones[-1]
    assert 'IdType="ImmutableId"' in listado.headers["Prefer"]
    assert "receivedDateTime ge 2026-11-01T08:00:00Z" in str(listado.url.params.get("$filter"))


def test_reclamo_con_if_match_conserva_categorias_manuales():
    buzon = _buzon("m1")
    buzon.tocar("m1", ["Urgente", "Revisar"])
    fuente = buzon.fuente()
    mensaje = next(fuente.pendientes())
    reclamado = fuente.reclamar(mensaje)
    assert reclamado is not None and reclamado.reclamos == 1
    patch = next(r for r in buzon.peticiones if r.method == "PATCH")
    assert patch.headers["If-Match"] == mensaje.version
    assert buzon.categorias("m1") == ["Urgente", "Revisar", f"RAD:EN-PROCESO:1:{fuente.token_reclamo}"]


def test_412_significa_que_otro_proceso_lo_tomo():
    buzon = _buzon("m1")
    a, b = buzon.fuente(), buzon.fuente()
    visto_a, visto_b = next(a.pendientes()), next(b.pendientes())
    assert a.reclamar(visto_a) is not None
    assert b.reclamar(visto_b) is None
    assert sum("EN-PROCESO" in c for c in buzon.categorias("m1")) == 1


def test_reclamo_vigente_no_se_lista_y_vencido_se_retoma_con_contador():
    buzon = _buzon("m1")
    a, b = buzon.fuente(), buzon.fuente()
    a.reclamar(next(a.pendientes()))
    assert list(b.pendientes()) == []
    buzon.ahora += timedelta(seconds=1801)
    retomado = b.reclamar(next(b.pendientes()))
    assert retomado.reclamos == 2
    assert buzon.categorias("m1") == [f"RAD:EN-PROCESO:2:{b.token_reclamo}"]


def test_reclamos_agotados_pasa_a_revision():
    buzon = _buzon("m1")
    buzon.tocar("m1", ["RAD:EN-PROCESO:2:abc", "RAD:REINTENTO:1", "Manual"])
    buzon.ahora += timedelta(hours=1)
    fuente = buzon.fuente(max_reclamos=2)
    assert fuente.reclamar(next(fuente.pendientes())) is None
    assert buzon.categorias("m1") == ["Manual", "RAD:REINTENTO:1", "RAD:REVISION:reclamos_agotados"]
    assert list(fuente.pendientes()) == []


def test_cierre_relee_conserva_lo_agregado_por_una_persona_y_maneja_el_cambio_de_id():
    buzon = _buzon("m1")
    fuente = buzon.fuente()
    reclamado = fuente.reclamar(next(fuente.pendientes()))
    buzon.tocar("m1", buzon.categorias("m1") + ["Prioridad alta"])
    final = fuente.cerrar(reclamado, Cierre(TipoIngreso.NUEVA, solicitud_id="sol_1"))
    assert final == "graph:m1-procesadas"
    assert buzon.mensajes["m1-procesadas"].carpeta == "procesadas"
    assert buzon.categorias("m1-procesadas") == ["Prioridad alta", "RAD:NUEVA", "RAD:SOLICITUD:sol_1"]


def test_cierre_no_pisa_a_otro_proceso_que_retomo_el_mensaje():
    buzon = _buzon("m1")
    a, b = buzon.fuente(), buzon.fuente()
    reclamado_a = a.reclamar(next(a.pendientes()))
    buzon.ahora += timedelta(hours=1)
    b.reclamar(next(b.pendientes()))
    assert a.cerrar(reclamado_a, Cierre(TipoIngreso.NUEVA, solicitud_id="sol_a")) is None
    assert buzon.categorias("m1") == [f"RAD:EN-PROCESO:2:{b.token_reclamo}"]
    assert a.aplazar(reclamado_a, "ConnectError") is True
    assert buzon.categorias("m1") == [f"RAD:EN-PROCESO:2:{b.token_reclamo}"]


def test_cierre_reintenta_ante_conflicto_de_una_persona():
    buzon = _buzon("m1")
    fuente = buzon.fuente()
    reclamado = fuente.reclamar(next(fuente.pendientes()))
    cambios = iter([["Etiqueta"]])

    def persona(mensaje_id: str) -> None:
        nueva = next(cambios, None)
        if nueva is not None:
            buzon.tocar(mensaje_id, buzon.categorias(mensaje_id) + nueva)
    buzon.antes_de_escribir = persona
    assert fuente.cerrar(reclamado, Cierre(TipoIngreso.DUPLICADO, solicitud_id="sol_2", asociada_a="sol_1",
                                           numero_radicado="RAD-1")) is not None
    assert buzon.categorias("m1-procesadas") == ["Etiqueta", "RAD:DUPLICADO", "RAD:SOLICITUD:sol_2",
                                                 "RAD:ASOCIADA:sol_1", "RAD:RADICADO:RAD-1"]


def test_revision_no_se_mueve_y_no_vuelve_a_listarse():
    buzon = _buzon("m1")
    fuente = buzon.fuente()
    reclamado = fuente.reclamar(next(fuente.pendientes()))
    assert fuente.cerrar(reclamado, Cierre.revision("Error raro/2")) == "graph:m1"
    assert buzon.categorias("m1") == ["RAD:REVISION:Error_raro_2"]
    assert buzon.mensajes["m1"].carpeta == "entrada"
    assert list(fuente.pendientes()) == []


def test_sin_carpeta_de_procesadas_no_se_mueve():
    buzon = _buzon("m1")
    fuente = buzon.fuente(carpeta_procesadas=None)
    reclamado = fuente.reclamar(next(fuente.pendientes()))
    assert fuente.cerrar(reclamado, Cierre(TipoIngreso.NUEVA, solicitud_id="s")) == "graph:m1"
    assert not any(r.url.path.endswith("/move") for r in buzon.peticiones)
    assert list(fuente.pendientes()) == []


def test_desenlace_que_quedo_en_entrada_se_reubica_y_no_se_lista():
    buzon = _buzon("m1", "m2")
    buzon.tocar("m1", ["RAD:NUEVA", "RAD:SOLICITUD:s1"])
    fuente = buzon.fuente()
    assert [m.id_externo for m in fuente.pendientes()] == ["graph:m2"]
    assert buzon.mensajes["m1-procesadas"].carpeta == "procesadas"


def test_mover_durante_el_listado_no_salta_mensajes():
    buzon = _buzon("m1", "m2", "m3", "m4", "m5", por_pagina=2)
    fuente = buzon.fuente()
    vistos = []
    for mensaje in fuente.pendientes(limite=10):
        vistos.append(mensaje.id_externo)
        fuente.cerrar(fuente.reclamar(mensaje), Cierre(TipoIngreso.NUEVA, solicitud_id="s"))
    assert vistos == [f"graph:m{i}" for i in range(1, 6)]


def test_cerrar_mueve_el_mensaje_a_la_carpeta_de_procesadas():
    buzon = _buzon("m1")
    buzon.fuente().cerrar(MensajeEntrada("graph:m1"), Cierre(TipoIngreso.NUEVA))
    assert buzon.movidos == {"m1": "m1-procesadas"}


def test_aplazar_suma_reintento_libera_el_reclamo_y_al_superar_el_maximo_va_a_revision():
    buzon = _buzon("m1")
    buzon.tocar("m1", ["Manual"])
    fuente = buzon.fuente(max_reintentos=2)
    for esperado in (1, 2):
        mensaje = next(fuente.pendientes())
        assert mensaje.reintentos == esperado - 1
        assert fuente.aplazar(fuente.reclamar(mensaje), "ConnectError") is True
        assert buzon.categorias("m1") == ["Manual", f"RAD:REINTENTO:{esperado}"]
    assert fuente.aplazar(fuente.reclamar(next(fuente.pendientes())), "ConnectError") is False
    assert buzon.categorias("m1") == ["Manual", "RAD:REINTENTO:2", "RAD:REVISION:reintentos_agotados"]
    assert list(fuente.pendientes()) == []


def test_descargar_un_mensaje_que_ya_no_esta():
    buzon = _buzon("m1")
    fuente = buzon.fuente()
    mensaje = fuente.reclamar(next(fuente.pendientes()))
    del buzon.mensajes["m1"]
    with pytest.raises(MensajeNoDisponible):
        fuente.descargar(mensaje)
    assert fuente.cerrar(mensaje, Cierre(TipoIngreso.NUEVA)) is None


def test_categorias_configurables():
    cat = CategoriasCorreo("RADIA", {"revision": "REVISION-MANUAL", "nueva": "RADICAR"})
    cierre = cat.de_cierre(Cierre.revision("x"))
    assert cierre == ["RADIA:REVISION-MANUAL:x"] and cat.desenlace(cierre) == "revision"
    assert cat.desenlace(["RADIA:RADICAR"]) == "nueva" and cat.desenlace(["RAD:NUEVA"]) is None
    assert cat.manuales(["RAD:NUEVA", "radia:en-proceso:1:a", "Otra"]) == ["RAD:NUEVA", "Otra"]
    for prefijo, nombres in (("", None), ("A:B", None), ("RAD", {"desconocida": "X"}), ("RAD", {"nueva": "REINTENTO"})):
        with pytest.raises(ValueError):
            CategoriasCorreo(prefijo, nombres)


def test_configuracion_desde_variables():
    cfg = Config(graph_tenant_id="t", graph_client_id="c", graph_client_secret="s", buzon="b@e.co",
                 carpeta_procesadas="procesadas", correo_prefijo_categorias="RADIA", correo_max_reintentos=3)
    graph = ConfigGraph.desde_config(cfg)
    assert (graph.prefijo_categorias, graph.max_reintentos, graph.carpeta_procesadas) == ("RADIA", 3, "procesadas")
    with pytest.raises(ValueError, match="RAD_BUZON"):
        ConfigGraph.desde_config(Config(graph_tenant_id="t", graph_client_id="c", graph_client_secret="s"))


def test_id_de_otra_fuente_no_se_acepta():
    with pytest.raises(ValueError):
        _buzon().fuente().reclamar(MensajeEntrada("archivo:x.eml"))


def test_fecha_de_recepcion_es_la_de_llegada_al_buzon_y_define_los_plazos():
    from radicacion.base_conocimiento.bigquery import fecha_particion

    buzon = BuzonGraph()
    buzon.agregar("m1", mime("Controversia"), minutos=15 * 60 + 58)
    buzon.ahora = BASE + timedelta(days=3)
    fuente = buzon.fuente()
    [mensaje] = list(fuente.pendientes())
    solicitud, _ = fuente.descargar(fuente.reclamar(mensaje))
    assert solicitud.recibido_en == BASE.replace(hour=23, minute=58)
    assert fecha_particion(solicitud) == BASE.date()
