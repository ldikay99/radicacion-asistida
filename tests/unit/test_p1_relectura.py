"""P1 · Lo que no se leyó por tiempo se vuelve a leer en la siguiente corrida, sin duplicar, y P2 reevalúa el caso."""
from __future__ import annotations

import time
from collections import Counter
from email.message import EmailMessage

import pytest
from graph_falso import BuzonGraph

from muestras import generar_muestras as gm
from radicacion.adaptadores.conciliacion_local import ConciliacionSimulada
from radicacion.adaptadores.fuente_graph import PREFIJO_ID
from radicacion.adaptadores.ocr_simulado import resultado_sintetico
from radicacion.adaptadores.originales import OriginalesEfimeros
from radicacion.adaptadores.sgdea_simulado import SGDEASimulado
from radicacion.app import job_p2
from radicacion.app.contenedor import construir_p1, construir_p2
from radicacion.app.job_p1 import ProcesadorRecepcion
from radicacion.config import Config
from radicacion.dominio.modelos import (
    EstadoLecturaAnexo,
    EstadoSolicitud,
    MotivoRevision,
    ParteSinLeer,
)
from radicacion.p1_recepcion import relectura
from radicacion.p1_recepcion.lectura import Tramo
from radicacion.p1_recepcion.pipeline import ProyectoRecepcion
from radicacion.puertos import OpcionesOCR, RelecturasPendientes, ResultadoOCR

E = EstadoLecturaAnexo
SIN_LECTURA = MotivoRevision.ANEXO_SIN_LECTURA_COMPLETA.value


class OCRConTiempo:
    def __init__(self) -> None:
        self.agotan: set[int] = set()
        self.segundos = 0.0
        self.llamadas: Counter[int] = Counter()

    def leer_imagen(self, contenido: bytes, mime: str, opciones: OpcionesOCR | None = None) -> ResultadoOCR:
        pagina = int((opciones.clave or "x:0").split(":")[1]) if opciones else 0
        self.llamadas[pagina] += 1
        if self.segundos:
            time.sleep(self.segundos)
        if pagina in self.agotan:
            raise RuntimeError("Tesseract process timeout")
        return resultado_sintetico(f"Folio {pagina} del dictamen de calificación con texto suficiente.", 0.95)


def correo(paginas: int, asunto: str = "Dictamen escaneado") -> bytes:
    m = EmailMessage()
    m["From"] = "remitente@ejemplo.co"
    m["Subject"] = asunto
    m.set_content("Adjunto el dictamen escaneado.")
    m.add_attachment(gm.tiff([[f"Folio {i}"] for i in range(1, paginas + 1)]), maintype="image", subtype="tiff",
                     filename="dictamen.tif")
    return m.as_bytes()


class Entorno:
    def __init__(self, tmp_path, **cfg) -> None:
        self.cfg = Config(dir_datos=tmp_path / "datos", proveedor_ocr="simulado", aislar_lectura=False,
                          paginas_prioritarias=2, **cfg)
        c1 = construir_p1(self.cfg)
        self.kb, self.auditoria = c1.kb, c1.auditoria
        self.ocr = OCRConTiempo()
        self.buzon = BuzonGraph(ids_inmutables=True)
        # La relectura vuelve a pedir el original al mismo buzón del que llegó.
        originales = OriginalesEfimeros([(PREFIJO_ID, self.buzon.fuente())], dir_temporal=tmp_path / "temporal")
        self.p1 = ProyectoRecepcion(self.cfg, c1.kb, originales, self.ocr, c1.auditoria)
        self.c2 = construir_p2(self.cfg, sgdea=SGDEASimulado(), conciliacion=ConciliacionSimulada())

    def corrida(self) -> dict[str, int]:
        """Una corrida del job P1 y, después, una del job P2."""
        resumen = ProcesadorRecepcion(self.p1, self.buzon.fuente()).ejecutar(20)
        job_p2.ejecutar(self.c2)
        return resumen

    def solicitud(self):
        [s] = [self.kb.obtener_solicitud(f[0]) for f in self.kb._consultar("SELECT id FROM solicitudes")]
        return s

    def paginas(self, sid: str) -> Counter[int | None]:
        """Fragmentos por página del anexo."""
        return Counter(f.pagina for f in self.kb.fragmentos(sid) if f.documento_id.startswith("anx"))

    def caso(self, sid: str):
        return self.kb.obtener_caso(sid)


@pytest.fixture
def entorno(tmp_path) -> Entorno:
    return Entorno(tmp_path)


def test_la_base_local_lista_las_relecturas_pendientes(entorno):
    assert isinstance(entorno.kb, RelecturasPendientes)


def test_pagina_que_agota_el_tiempo_se_relee_en_la_siguiente_corrida_sin_duplicar_y_p2_reevalua(entorno):
    entorno.buzon.agregar("m1", correo(3))
    entorno.ocr.agotan = {2}
    resumen = entorno.corrida()
    s = entorno.solicitud()
    [anexo] = s.anexos
    assert (resumen["nuevas"], resumen["releidas"]) == (1, 0)
    assert anexo.lectura == E.INCOMPLETO and anexo.relectura.pendiente
    assert [(p.documento_id, p.pagina, p.corte, p.intentos) for p in anexo.relectura.partes] == [
        (anexo.id, 2, False, 1)]
    antes = entorno.paginas(s.id)
    assert set(antes) == {1, 3}
    caso = entorno.caso(s.id)
    assert SIN_LECTURA in caso.motivos_revision and caso.estado == EstadoSolicitud.ENVIADA_FORMULARIO
    assert caso.lectura_evaluada == 1
    enviado = entorno.c2.formulario.resumen(s.id)["resumen"]
    assert enviado["anexos"][0]["lectura"] == "incompleto"
    llamadas = dict(entorno.ocr.llamadas)

    entorno.ocr.agotan = set()
    resumen = entorno.corrida()
    assert (resumen["recibidas"], resumen["releidas"]) == (0, 1)
    anexo = entorno.solicitud().anexos[0]
    assert anexo.lectura == E.LEIDO and anexo.relectura is None
    despues = entorno.paginas(s.id)
    assert set(despues) == {1, 2, 3} and despues[1] == antes[1] and despues[3] == antes[3]
    assert entorno.ocr.llamadas[1] == llamadas[1] and entorno.ocr.llamadas[3] == llamadas[3]
    caso = entorno.caso(s.id)
    assert caso.lectura_evaluada == 2 and SIN_LECTURA not in caso.motivos_revision
    assert entorno.c2.formulario.resumen(s.id)["resumen"]["anexos"][0]["lectura"] == "leido"
    assert any("Folio 2" in f.texto for f in entorno.kb.fragmentos(s.id))
    assert [e.accion for e in _eventos(entorno, s.id) if e.accion.startswith("fase_relectura")] == ["fase_relectura"]

    total = len(entorno.kb.fragmentos(s.id))
    resumen = entorno.corrida()
    assert resumen["releidas"] == 0 and entorno.kb.solicitudes_por_releer(10) == []
    assert len(entorno.kb.fragmentos(s.id)) == total and entorno.caso(s.id).lectura_evaluada == 2


def test_pagina_que_siempre_agota_el_tiempo_deja_de_releerse_y_queda_en_revision(entorno):
    entorno.buzon.agregar("m1", correo(2))
    entorno.ocr.agotan = {2}
    entorno.corrida()
    sid = entorno.solicitud().id
    for intentos, releidas in ((2, 1), (3, 1)):
        assert entorno.corrida()["releidas"] == releidas
        [parte] = entorno.solicitud().anexos[0].relectura.partes
        assert parte.intentos == intentos
    anexo = entorno.solicitud().anexos[0]
    assert not anexo.relectura.pendiente and anexo.lectura == E.INCOMPLETO
    assert entorno.kb.solicitudes_por_releer(10) == []
    llamadas = entorno.ocr.llamadas[2]
    assert entorno.corrida()["releidas"] == 0 and entorno.ocr.llamadas[2] == llamadas
    caso = entorno.caso(sid)
    assert SIN_LECTURA in caso.motivos_revision and caso.estado == EstadoSolicitud.ENVIADA_FORMULARIO
    assert set(entorno.paginas(sid)) == {1}


def test_anexo_de_una_pagina_que_agota_el_tiempo_queda_en_error_y_se_relee(entorno):
    entorno.buzon.agregar("m1", correo(1))
    entorno.ocr.agotan = {1}
    entorno.corrida()
    s = entorno.solicitud()
    assert s.anexos[0].lectura == E.ERROR
    assert SIN_LECTURA in entorno.caso(s.id).motivos_revision
    entorno.ocr.agotan = set()
    entorno.corrida()
    assert entorno.solicitud().anexos[0].lectura == E.LEIDO and set(entorno.paginas(s.id)) == {1}


def test_con_un_solo_intento_no_se_relee(tmp_path):
    entorno = Entorno(tmp_path, max_intentos_lectura=1)
    entorno.buzon.agregar("m1", correo(2))
    entorno.ocr.agotan = {2}
    entorno.corrida()
    anexo = entorno.solicitud().anexos[0]
    assert anexo.lectura == E.INCOMPLETO and not anexo.relectura.pendiente
    assert entorno.kb.solicitudes_por_releer(10) == []


def test_corte_por_el_tiempo_de_la_solicitud_se_relee_desde_donde_quedo(tmp_path):
    entorno = Entorno(tmp_path, tiempo_maximo_solicitud_s=1.0, hilos_ocr=1)
    entorno.buzon.agregar("m1", correo(10))
    entorno.ocr.segundos = 0.3
    entorno.corrida()
    s = entorno.solicitud()
    anexo = s.anexos[0]
    [corte] = [p for p in anexo.relectura.partes if p.corte]
    leidas = set(entorno.paginas(s.id))
    assert anexo.lectura == E.INCOMPLETO and anexo.relectura.pendiente
    assert leidas and max(leidas) < corte.pagina <= 10 and corte.hasta is None
    llamadas = sum(entorno.ocr.llamadas[p] for p in leidas)

    entorno.ocr.segundos = 0.0
    assert entorno.corrida()["releidas"] == 1
    anexo = entorno.solicitud().anexos[0]
    paginas = entorno.paginas(s.id)
    assert anexo.lectura == E.LEIDO and anexo.relectura is None
    assert set(paginas) == set(range(1, 11)) and all(paginas[p] == 1 for p in leidas)
    assert sum(entorno.ocr.llamadas[p] for p in leidas) == llamadas
    assert SIN_LECTURA not in entorno.caso(s.id).motivos_revision


def test_la_base_local_lista_primero_las_mas_antiguas_con_relectura_pendiente(entorno):
    from datetime import datetime, timezone

    from radicacion.dominio.modelos import Anexo, Canal, RelecturaAnexo, Solicitud

    def guardar(sid: str, dia: int, pendiente: bool) -> None:
        anexo = Anexo(id=f"anx_{sid}", nombre="a.pdf", relectura=RelecturaAnexo(
            partes=[parte(1, documento=f"anx_{sid}")], pendiente=pendiente))
        entorno.kb.guardar_solicitud(Solicitud(id=sid, canal=Canal.CORREO, anexos=[anexo],
                                               recibido_en=datetime(2026, 12, dia, tzinfo=timezone.utc)))

    guardar("sol_b", 3, True)
    guardar("sol_a", 1, True)
    guardar("sol_c", 2, False)
    assert entorno.kb.solicitudes_por_releer(10) == ["sol_a", "sol_b"]
    assert entorno.kb.solicitudes_por_releer(1) == ["sol_a"] and entorno.kb.solicitudes_por_releer(0) == []


def test_falla_transitoria_al_releer_detiene_la_relectura_de_la_corrida(entorno, monkeypatch):
    import httpx

    monkeypatch.setattr(entorno.p1, "solicitudes_por_releer", lambda limite: ["sol_a", "sol_b"])
    llamadas = []

    def releer(sid):
        llamadas.append(sid)
        raise httpx.ConnectError("caída")

    monkeypatch.setattr(entorno.p1, "releer", releer)
    resumen = ProcesadorRecepcion(entorno.p1, entorno.buzon.fuente()).ejecutar(20)
    assert (resumen["errores"], resumen["releidas"], llamadas) == (1, 0, ["sol_a"])


def test_sin_presupuesto_no_se_relee(entorno, monkeypatch):
    from radicacion.transversal.resiliencia import Presupuesto

    monkeypatch.setattr(entorno.p1, "solicitudes_por_releer", lambda limite: ["sol_a"])
    monkeypatch.setattr(entorno.p1, "releer", lambda sid: pytest.fail("no debía releer"))
    resumen = ProcesadorRecepcion(entorno.p1, entorno.buzon.fuente(), presupuesto=Presupuesto(5),
                                  presupuesto_solicitud_s=10).ejecutar(20)
    assert (resumen["sin_tiempo"], resumen["releidas"]) == (1, 0)


def test_solicitud_radicada_no_se_relee_y_queda_sin_pendiente(entorno):
    from radicacion.dominio.modelos import ResultadoRadicacion

    entorno.buzon.agregar("m1", correo(2))
    entorno.ocr.agotan = {2}
    entorno.corrida()
    sid = entorno.solicitud().id
    caso = entorno.caso(sid)
    caso.radicacion = ResultadoRadicacion(exitoso=True, numero_radicado="RAD-PRUEBA-1")
    entorno.kb.guardar_caso(caso)
    entorno.ocr.agotan = set()
    llamadas = entorno.ocr.llamadas[2]
    assert ProcesadorRecepcion(entorno.p1, entorno.buzon.fuente()).ejecutar(20)["releidas"] == 0
    anexo = entorno.solicitud().anexos[0]
    assert entorno.ocr.llamadas[2] == llamadas and not anexo.relectura.pendiente and anexo.lectura == E.INCOMPLETO
    assert entorno.kb.solicitudes_por_releer(10) == []


def _eventos(entorno: Entorno, sid: str):
    return entorno.auditoria.eventos(sid)


A = "anx_a"


def parte(pagina: int | None, corte: bool = False, hasta: int | None = None, intentos: int = 1,
          documento: str = A) -> ParteSinLeer:
    return ParteSinLeer(documento_id=documento, pagina=pagina, corte=corte, hasta=hasta, intentos=intentos)


def _actualizar(previas, nuevas, intentadas=None, tramos=(), antes=frozenset(), despues=None, paginado=True):
    intentadas = {relectura.clave(p) for p in previas} if intentadas is None else intentadas
    despues = set(antes) if despues is None else despues
    return relectura.actualizar(previas, nuevas, intentadas, list(tramos), set(antes), despues, paginado)


def test_parte_releida_hasta_el_final_queda_resuelta():
    assert _actualizar([parte(2)], [], tramos=[Tramo(A, 1, 2)]) == []
    assert _actualizar([parte(5, corte=True)], [], tramos=[Tramo(A, 4, None)]) == []


def test_parte_releida_que_vuelve_a_agotar_el_tiempo_suma_un_intento():
    [p] = _actualizar([parte(2, intentos=2)], [parte(2)], tramos=[Tramo(A, 1, 2)])
    assert p.intentos == 3


def test_parte_releida_sin_terminar_por_otra_causa_suma_un_intento():
    [p] = _actualizar([parte(2)], [])
    assert p.intentos == 2


def test_corte_que_avanza_reemplaza_al_anterior_sin_gastar_un_intento():
    [p] = _actualizar([parte(4, corte=True, intentos=1)], [parte(9, corte=True)])
    assert (p.pagina, p.intentos) == (9, 1)


def test_corte_que_no_avanza_suma_un_intento():
    [p] = _actualizar([parte(4, corte=True, intentos=2)], [parte(4, corte=True)])
    assert (p.pagina, p.intentos) == (4, 3)


def test_parte_a_la_que_no_se_llego_por_el_tiempo_de_la_solicitud_no_gasta_intentos():
    [p] = _actualizar([parte(1, corte=True, intentos=1)], [parte(1, corte=True, intentos=0)])
    assert p.intentos == 1
    [nueva] = _actualizar([], [parte(1, corte=True, intentos=0)], intentadas=set())
    assert nueva.intentos == 0 and relectura.pendientes([nueva], 1) == [nueva]


def test_perdidas_marca_sin_intento_lo_que_no_se_empezo():
    from radicacion.p1_recepcion.lectura import ErrorLectura
    errores = [ErrorLectura(A, "excedido", "limite_tiempo_solicitud", 1, por_tiempo=True, corte=True, intentada=False),
               ErrorLectura("anx_b", "excedido", "limite_tiempo_solicitud", 3, por_tiempo=True, corte=True)]
    partes = relectura.perdidas(errores)
    assert partes[A][0].intentos == 0 and partes["anx_b"][0].intentos == 1


def test_pagina_ya_indexada_no_se_registra_ni_se_retiene():
    assert _actualizar([], [parte(3)], intentadas=set(), antes={(A, 3)}) == []


def test_parte_agotada_se_conserva_aunque_su_pagina_se_haya_indexado_antes():
    agotada = parte(2, intentos=3)
    assert _actualizar([agotada], [], intentadas=set(), antes={(A, 2)}) == [agotada]


def test_fases_de_una_misma_lectura_no_resuelven_partes_que_no_releen():
    previa = parte(2, corte=True, hasta=2)
    partes = _actualizar([previa], [parte(3, corte=True)], intentadas=set(), tramos=[])
    assert {(p.pagina, p.intentos) for p in partes} == {(2, 1), (3, 1)}


def test_retiene_la_pagina_mientras_le_queden_intentos():
    nuevas = [parte(2), parte(5, corte=True)]
    assert relectura.retenidas([parte(2, intentos=2), parte(5, corte=True)], nuevas, 3) == {(A, 2)}
    assert relectura.retenidas([parte(2, intentos=3)], nuevas, 3) == set()


def test_pasos_de_relectura_sin_traslapes():
    from radicacion.dominio.modelos import Anexo, Canal, RelecturaAnexo, Solicitud

    cfg = Config(max_intentos_lectura=3, paginas_prioritarias=2)
    pdf = Anexo(id=A, nombre="a.pdf", tipo_mime_real="application/pdf", lectura=E.INCOMPLETO,
                relectura=RelecturaAnexo(partes=[parte(1), parte(4), parte(6, corte=True, hasta=None), parte(7),
                                                 parte(3, intentos=3)], pendiente=True))
    txt = Anexo(id="anx_b", nombre="b.docx", lectura=E.INCOMPLETO,
                tipo_mime_real="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                relectura=RelecturaAnexo(partes=[parte(None, documento="anx_b")], pendiente=True))
    s = Solicitud(canal=Canal.CORREO, anexos=[pdf, txt])
    pasos, intentadas = relectura.pasos(s, cfg)
    assert [(p.documento_id, p.desde, p.hasta, p.relectura) for p in pasos] == [
        ("anx_b", 0, 2, True), (A, 0, 1, True), (A, 3, 4, True), (A, 5, None, True)]
    assert (A, 3, False) not in intentadas


def test_pagina_pendiente_de_un_documento_interno_relee_el_anexo_entero():
    from radicacion.dominio.modelos import Anexo, Canal, RelecturaAnexo, Solicitud

    interna = parte(2, documento=f"{A}:e1")
    pdf = Anexo(id=A, nombre="a.pdf", tipo_mime_real="application/pdf", lectura=E.INCOMPLETO,
                relectura=RelecturaAnexo(partes=[parte(5), interna], pendiente=True))
    pasos, _ = relectura.pasos(Solicitud(canal=Canal.CORREO, anexos=[pdf]), Config())
    assert [(p.desde, p.hasta) for p in pasos] == [(0, None)]
    [p] = _actualizar([interna], [parte(2, documento=f"{A}:e1")], tramos=[Tramo(A, 0, None)])
    assert p.intentos == 2
    assert _actualizar([parte(2)], [parte(2, documento=f"{A}:e1")], tramos=[Tramo(A, 0, None)])[0].intentos == 1


@pytest.mark.parametrize("actual,nuevo,esperado", [
    (E.LEIDO, E.INCOMPLETO, E.INCOMPLETO), (E.LEIDO, E.ERROR, E.INCOMPLETO), (E.LEIDO, E.ILEGIBLE, E.LEIDO),
    (E.INCOMPLETO, E.LEIDO, E.INCOMPLETO), (E.ERROR, E.LEIDO, E.INCOMPLETO), (E.ILEGIBLE, E.LEIDO, E.LEIDO),
    (None, E.LEIDO, E.LEIDO), (E.LEIDO, None, E.LEIDO), (E.PROTEGIDO, E.PROTEGIDO, E.PROTEGIDO),
])
def test_estado_de_un_anexo_leido_por_fases(actual, nuevo, esperado):
    assert relectura.combinar(actual, nuevo) == esperado
