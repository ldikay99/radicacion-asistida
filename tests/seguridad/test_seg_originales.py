from __future__ import annotations

import hashlib

import pytest
from graph_falso import BuzonGraph, mime
from originales_apoyo import OriginalesPrueba

from radicacion.adaptadores.fuente_graph import PREFIJO_ID
from radicacion.adaptadores.originales import OriginalesEfimeros
from radicacion.dominio.modelos import Anexo, ProcedenciaAnexo
from radicacion.p1_recepcion.registro import registrar
from radicacion.puertos import ORIGINAL_DISTINTO, ORIGINAL_NO_DISPONIBLE, MensajeEntrada, OriginalNoDisponible

pytestmark = pytest.mark.seguridad

DICTAMEN, AJENO = b"%PDF-1.4 dictamen del caso", b"%PDF-1.4 historia clinica de otra persona"


def _anexo(contenido: bytes, id_externo: str, posicion: int | None = 0) -> Anexo:
    return Anexo(nombre="dictamen.pdf", sha256=hashlib.sha256(contenido).hexdigest(),
                 procedencia=ProcedenciaAnexo(id_externo=id_externo, posicion=posicion))


def _motivo(originales, solicitud_id: str, anexo: Anexo) -> str:
    with pytest.raises(OriginalNoDisponible) as error:
        originales.obtener(solicitud_id, anexo)
    return error.value.motivo


def test_la_procedencia_apuntada_a_otro_mensaje_no_entrega_su_contenido(tmp_path):
    originales = OriginalesPrueba(tmp_path)
    originales.canal.mensajes = {"prueba:propio": [("dictamen.pdf", DICTAMEN), ("otro.pdf", b"%PDF-1.4 soporte")],
                                 "prueba:ajeno": [("historia.pdf", AJENO)]}
    assert originales.obtener("sol_1", _anexo(DICTAMEN, "prueba:propio")) == DICTAMEN
    assert _motivo(originales, "sol_1", _anexo(DICTAMEN, "prueba:ajeno")) == ORIGINAL_DISTINTO
    assert _motivo(originales, "sol_1", _anexo(DICTAMEN, "prueba:propio", posicion=1)) == ORIGINAL_DISTINTO
    assert _motivo(originales, "sol_1", _anexo(DICTAMEN, "prueba:propio", posicion=7)) == ORIGINAL_DISTINTO
    assert _motivo(originales, "sol_1", _anexo(DICTAMEN, "prueba:propio", posicion=-1)) == ORIGINAL_DISTINTO
    assert _motivo(originales, "sol_1", _anexo(DICTAMEN, "prueba:borrado")) == ORIGINAL_NO_DISPONIBLE


def test_lo_retenido_de_otro_caso_o_cambiado_en_el_disco_no_se_entrega(tmp_path):
    originales = OriginalesPrueba(tmp_path)
    originales.canal.mensajes = {"prueba:propio": [("dictamen.pdf", DICTAMEN)]}
    anexo = _anexo(DICTAMEN, "prueba:propio")
    with originales.en_uso("sol_1"), originales.en_uso("sol_2"):
        originales.retener("sol_2", [AJENO])
        originales.retener("sol_1", [DICTAMEN])
        retenido = next(p for p in tmp_path.rglob(anexo.sha256))
        retenido.write_bytes(AJENO)
        assert originales.obtener("sol_1", anexo) == DICTAMEN and originales.canal.pedidos == ["prueba:propio"]
        ajeno = _anexo(AJENO, "prueba:propio")
        assert originales.obtener("sol_2", ajeno) == AJENO
        assert _motivo(originales, "sol_1", ajeno) == ORIGINAL_DISTINTO


@pytest.mark.parametrize("huella", ["../../../../etc/passwd", "..", "/etc/passwd", "", None, "A" * 64])
def test_una_huella_que_no_es_una_huella_no_lee_nada_fuera_de_lo_retenido(tmp_path, huella):
    secreto = tmp_path / "secreto"
    secreto.write_bytes(b"llave privada")
    originales = OriginalesPrueba(tmp_path / "temporal")
    anexo = Anexo(nombre="x.pdf", sha256=huella, procedencia=ProcedenciaAnexo(id_externo="prueba:nada", posicion=0))
    with pytest.raises(OriginalNoDisponible):
        originales.obtener("../../secreto", anexo)
    with pytest.raises(OriginalNoDisponible):
        originales.obtener("sol_1", anexo.model_copy(update={"sha256": f"../{secreto.name}"}))


def test_el_buzon_solo_devuelve_mensajes_propios_por_su_identificador(tmp_path):
    buzon = BuzonGraph()
    buzon.agregar("AAMk-propio", mime("Controversia dictamen", adjuntos=(("dictamen.pdf", DICTAMEN),)))
    fuente = buzon.fuente()
    originales = OriginalesEfimeros([(PREFIJO_ID, fuente)], dir_temporal=tmp_path / "temporal")
    solicitud, contenidos = fuente.descargar(MensajeEntrada(PREFIJO_ID + "AAMk-propio"))
    registrada, _ = registrar(solicitud, contenidos, originales)
    originales.descartar(registrada.id)
    anexo = registrada.anexos[0]
    assert originales.obtener(registrada.id, anexo) == DICTAMEN
    buzon.peticiones.clear()
    for desviado in ("../../otro.buzon@entidad.example/messages/AAMk-propio", "AAMk-propio/../../../users/otro/messages/x",
                     "AAMk-propio?$expand=attachments", "AAMk-propio/attachments"):
        ajeno = anexo.model_copy(update={"procedencia": ProcedenciaAnexo(id_externo=PREFIJO_ID + desviado, posicion=0)})
        # El buzón simulado decodifica la ruta y puede resolver al mismo mensaje; nunca a otro contenido.
        try:
            assert originales.obtener(registrada.id, ajeno) == DICTAMEN
        except OriginalNoDisponible:
            pass
    rutas = [p.url.raw_path.decode() for p in buzon.peticiones if "oauth2" not in p.url.path]
    propio = rutas[0].split("/messages/")[0]
    assert len(rutas) == 4 and all(r.split("/messages/")[0] == propio and r.count("/messages/") == 1 for r in rutas)
    assert all("/" not in r.split("/messages/", 1)[1].removesuffix("/$value") and "?" not in r for r in rutas)
    sin_canal = anexo.model_copy(update={"procedencia": ProcedenciaAnexo(id_externo="archivo:correo1.eml", posicion=0)})
    with pytest.raises(OriginalNoDisponible):
        originales.obtener(registrada.id, sin_canal)
