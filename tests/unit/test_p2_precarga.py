from __future__ import annotations

import threading

from p2_apoyo import CATALOGO, MOTOR, AuditoriaMemoria, KBMemoria, dato_p1, registrar

from radicacion.adaptadores.formulario_local import FormularioLocal
from radicacion.adaptadores.fuente_institucional_local import FuenteInstitucionalLocal
from radicacion.adaptadores.ia_simulada import IASimulada
from radicacion.adaptadores.sgdea_simulado import SGDEASimulado
from radicacion.config import Config
from radicacion.dominio.modelos import Canal
from radicacion.p2_analisis.pipeline import ProyectoAnalisis
from radicacion.p2_analisis.validacion import Validador

NIT = "860069804"
CANAL = "radicacion@empresa-ficticia.example"


class Fuente(FuenteInstitucionalLocal):

    def __init__(self):
        super().__init__()
        self.consultas: list[tuple[str, str, str]] = []
        self.consultada = threading.Event()

    def _anotar(self, metodo, valor):
        self.consultas.append((metodo, str(valor), threading.current_thread().name))
        self.consultada.set()

    def personas(self, documento, tipo=None):
        self._anotar("personas", documento)
        return super().personas(documento, tipo)

    def siniestros(self, documento, tipo=None):
        self._anotar("siniestros", documento)
        return super().siniestros(documento, tipo)

    def empresa(self, nit):
        self._anotar("empresa", nit)
        return super().empresa(nit)

    def entidades_del_correo(self, correo):
        self._anotar("entidades_del_correo", correo)
        return ((NIT, 9),)

    def contacto_radicado(self, nit):
        self._anotar("contacto_radicado", nit)
        return ()


def _caso(kb):
    sid = registrar(kb, ["Remito el dictamen de Laura Sintética Uno, C.C. 1012345678. Empresa NIT 860.069.804-2."])
    s = kb.obtener_solicitud(sid)
    kb.guardar_solicitud(s.model_copy(update={"canal": Canal.CORREO, "remitente": CANAL}))
    dato_p1(kb, sid, "documento_identidad", "CC 1012345678", "C.C. 1012345678")
    dato_p1(kb, sid, "nit", "860.069.804-2", "NIT 860.069.804-2")
    return sid


def test_precarga_consulta_el_buzon_y_los_documentos_y_nit_de_las_reglas():
    kb, fuente = KBMemoria(), Fuente()
    sid = _caso(kb)
    Validador(kb, CATALOGO, fuente).precargar(sid, kb.datos(sid))
    hechas = {(m, v) for m, v, _ in fuente.consultas}
    assert {("entidades_del_correo", CANAL), ("empresa", NIT), ("contacto_radicado", NIT),
            ("personas", "CC 1012345678"), ("siniestros", "CC 1012345678")} <= hechas
    assert Validador(kb, CATALOGO, None).precargar(sid, kb.datos(sid)) is None


def test_la_precarga_corre_mientras_la_ia_responde_y_no_cambia_el_resultado(tmp_path):
    resultados = []
    for precargar in (True, False):
        kb, fuente = KBMemoria(), Fuente()
        sid = _caso(kb)
        esperas = []

        class IA(IASimulada):
            def generar_con_herramientas(self, sistema, usuario, herramientas):
                esperas.append(fuente.consultada.wait(timeout=5))
                return super().generar_con_herramientas(sistema, usuario, herramientas)

        p2 = ProyectoAnalisis(Config(), kb, IA(CATALOGO), FormularioLocal(tmp_path), SGDEASimulado(), fuente,
                              AuditoriaMemoria(), MOTOR, CATALOGO)
        if not precargar:
            p2._precargar = lambda *a: None
            fuente.consultada.set()
        caso = p2.analizar(sid)
        if precargar:
            assert esperas and all(esperas)
            assert any(h.startswith("precarga") for _, _, h in fuente.consultas)
        resultados.append({c.campo: c.valor for c in caso.validacion.campos})
    assert resultados[0] == resultados[1]
