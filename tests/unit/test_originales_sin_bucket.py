from __future__ import annotations

import io
import zipfile

from graph_falso import BuzonGraph, mime
from sgdea_apoyo import RUTA_RADICAR, SGDEAFalso, caso, radicacion

from muestras import generar_muestras as gm
from radicacion.adaptadores.fuente_graph import PREFIJO_ID
from radicacion.adaptadores.originales import OriginalesEfimeros
from radicacion.app import job_p1
from radicacion.app.contenedor import construir_p1
from radicacion.config import Config
from radicacion.dominio.modelos import Desenlace, MotivoRevision
from radicacion.p1_recepcion.registro import registrar
from radicacion.p2_analisis.pipeline import _motivo_por_desenlace
from radicacion.puertos import MensajeEntrada

MENSAJE = "AAMkAGI2-inmutable"
DICTAMEN = b"%PDF-1.4 dictamen sintetico de calificacion"


def _recibido(tmp_path, adjuntos=(("dictamen.pdf", DICTAMEN),)):
    buzon = BuzonGraph()
    buzon.agregar(MENSAJE, mime("Controversia dictamen", adjuntos=adjuntos))
    fuente = buzon.fuente()
    originales = OriginalesEfimeros([(PREFIJO_ID, fuente)], dir_temporal=tmp_path / "temporal")
    solicitud, contenidos = fuente.descargar(MensajeEntrada(PREFIJO_ID + MENSAJE))
    registrada, _ = registrar(solicitud, contenidos, originales)
    originales.descartar(registrada.id)
    buzon.peticiones.clear()
    return buzon, originales, registrada


def _radicar(originales, registrada):
    servidor = SGDEAFalso()
    resultado = radicacion(servidor, originales).radicar(caso(solicitud_id=registrada.id), registrada)
    return servidor, resultado


def _escrituras(buzon):
    return [p for p in buzon.peticiones if p.method != "GET" and "oauth2" not in p.url.path]


def test_radicar_dias_despues_vuelve_a_bajar_el_original_y_verifica_su_huella(tmp_path):
    buzon, originales, registrada = _recibido(tmp_path)
    servidor, resultado = _radicar(originales, registrada)
    assert resultado.desenlace == Desenlace.RADICADO
    assert DICTAMEN in [contenido for contenido, _ in servidor.cargados.values()]
    [descarga] = [p for p in buzon.peticiones if p.url.path.endswith("/$value")]
    assert MENSAJE in descarga.url.path and 'IdType="ImmutableId"' in descarga.headers["Prefer"]
    assert _escrituras(buzon) == []


def test_un_original_con_otra_huella_no_se_usa_y_no_se_radica(tmp_path):
    buzon, originales, registrada = _recibido(tmp_path)
    buzon.mensajes[MENSAJE].mime = mime("Controversia dictamen", adjuntos=(("dictamen.pdf", DICTAMEN + b" otro"),))
    servidor, resultado = _radicar(originales, registrada)
    assert resultado.desenlace == Desenlace.RECHAZO_DATO
    assert [r.motivo for r in resultado.rechazos] == ["anexo_original_distinto"]
    assert servidor.a("POST", RUTA_RADICAR) == [] and servidor.cargados == {}


def test_un_correo_borrado_del_buzon_va_a_una_persona_sin_radicar(tmp_path):
    buzon, originales, registrada = _recibido(tmp_path)
    del buzon.mensajes[MENSAJE]
    servidor, resultado = _radicar(originales, registrada)
    assert resultado.desenlace == Desenlace.RECHAZO_DATO
    assert [r.motivo for r in resultado.rechazos] == ["anexo_original_no_disponible"]
    assert _motivo_por_desenlace(resultado) == MotivoRevision.ANEXO_ORIGINAL_NO_DISPONIBLE
    assert servidor.a("POST", RUTA_RADICAR) == []


def test_el_documento_dentro_de_un_comprimido_se_recupera_del_contenedor_raiz(tmp_path):
    paquete = io.BytesIO()
    with zipfile.ZipFile(paquete, "w") as z:
        z.writestr("soportes/dictamen.pdf", DICTAMEN)
    buzon, originales, registrada = _recibido(tmp_path, adjuntos=(("carta.pdf", b"%PDF-1.4 carta"),
                                                                  ("soportes.zip", paquete.getvalue())))
    raiz = registrada.anexos[1]
    recuperado = originales.obtener(registrada.id, raiz)
    with zipfile.ZipFile(io.BytesIO(recuperado)) as z:
        assert z.read("soportes/dictamen.pdf") == DICTAMEN
    assert raiz.procedencia.posicion == 1 and len([p for p in buzon.peticiones if p.url.path.endswith("/$value")]) == 1


def test_nunca_se_persiste_el_original(tmp_path):
    marca = b"%MARCA-DEL-ORIGINAL-SIN-BUCKET"
    original = gm.pdf([["Dictamen de calificacion de origen."]]) + marca
    (tmp_path / "entrada").mkdir()
    (tmp_path / "entrada" / "m1.eml").write_bytes(mime("Controversia", adjuntos=(("dictamen.pdf", original),)))
    cfg = Config(dir_datos=tmp_path / "datos", dir_entrada=tmp_path / "entrada", proveedor_ocr="simulado")
    c = construir_p1(cfg)
    resumen = job_p1.ejecutar(c, c.fuente, limite=5)
    assert resumen["leidas"] == 1
    temporales = [p for p in c.originales._raiz.rglob("*") if p.is_file()]
    assert temporales == []
    guardados = [p for p in (tmp_path / "datos").rglob("*") if p.is_file()]
    assert guardados and not any(marca in p.read_bytes() for p in guardados)
