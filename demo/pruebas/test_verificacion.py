"""Pruebas de la verificación en registros públicos en la demostración: modo."""
from __future__ import annotations

import json
import re
import shutil

import pytest

from demo import casos, entorno, vista
from demo.motor import Motor
from demo.pruebas.test_demo import _RedBloqueada
from radicacion.dominio.modelos import MotivoRevision


def _verificacion(*consultas: dict) -> dict:
    return {"etapa": "p2.verificacion", "accion": "registros_publicos", "momento": "2026-12-10T10:00:00+00:00",
            "detalle": {"consultas": list(consultas)}}


def _validacion(observaciones: list[str], fuentes: dict | None = None) -> dict:
    return {"etapa": "p2.validacion", "accion": "validada", "momento": "2026-12-10T10:00:01+00:00",
            "detalle": {"confianza_ajustada": 0.9, "datos_pendientes": [], "observaciones": observaciones,
                        "fuentes": fuentes if fuentes is not None else {"documento_afectado": "documento"}}}


def _consulta(rol: str, resultado: str, fuente: str | None, clase: str = "persona", origen: str = "consulta") -> dict:
    return {"rol": rol, "clase": clase, "motivos": ["no_encontrada"], "resultado": resultado, "origen": origen,
            "fuente": fuente, "contraste": "igual"}


FUENTES = {"persona": ("adres", "registraduria"), "empresa": ("datos_abiertos",)}


def test_si_activa_la_verificacion_con_los_simulados_en_los_ficticios(monkeypatch):
    monkeypatch.setenv("RAD_AMBIENTE", "local")
    monkeypatch.delenv("RAD_VERIFICACION_FUENTES_PERSONAS", raising=False)
    monkeypatch.delenv("RAD_VERIFICACION_FUENTES_EMPRESAS", raising=False)
    monkeypatch.setenv("RAD_VERIFICACION_EXTERNA", "si")
    assert entorno.fuentes_verificacion(casos_externos=False) == {"persona": ("simulado",), "empresa": ("simulado",)}
    assert entorno.fuentes_verificacion(casos_externos=True) == FUENTES
    monkeypatch.setenv("RAD_VERIFICACION_EXTERNA", "no")
    assert entorno.fuentes_verificacion(casos_externos=True) is None
    monkeypatch.delenv("RAD_VERIFICACION_EXTERNA")
    assert entorno.fuentes_verificacion(casos_externos=False) is None


def _paso(eventos: list[dict], tiempos=(2.43,)) -> dict:
    pasos = vista.linea_de_tiempo(eventos, verificacion=FUENTES, tiempos=list(tiempos))
    claves = [p["clave"] for p in pasos]
    assert claves.index("verificacion") == claves.index("validacion") - 1
    paso = next(p for p in pasos if p["clave"] == "verificacion")
    assert paso["titulo"] == "Verificación en registros públicos"
    return paso


def test_paso_con_cada_resultado_su_fuente_y_su_tiempo():
    paso = _paso([
        _verificacion(_consulta("afectado", "registrada", "adres"),
                      _consulta("remitente", "registrada", "datos_abiertos", clase="empresa", origen="cache")),
        _validacion(["verificacion:identidad_confirmada:afectado", "verificacion:nombre_no_coincide:remitente"]),
    ])
    assert paso["detalle"] == "Tomó 2,4 s" and paso["nivel"] == "aviso"
    afectado, remitente = paso["consultas"]
    assert afectado == {"quien": "Persona afectada", "fuente": "ADRES", "resultado": "Confirmada", "nivel": "ok",
                        "guardada": False}
    assert remitente["quien"] == "Quien envía (empresa)"
    assert remitente["fuente"] == "datos abiertos de cámaras de comercio"
    assert remitente["resultado"] == "La razón social no coincide" and remitente["guardada"]


@pytest.mark.parametrize(("resultado", "fuente", "observacion", "texto", "nivel"), [
    ("no_registrada", "adres", "verificacion:no_registrada:afectado", "No registrada", "aviso"),
    ("registrada", "registraduria", "verificacion:cancelada_por_muerte:afectado", "Cédula cancelada por fallecimiento",
     "alerta"),
    ("registrada", "adres", "verificacion:nombre_no_coincide:afectado", "El nombre no coincide", "aviso"),
    ("registrada", "adres", "verificacion:identidad_confirmada:afectado", "Confirmada", "ok"),
])
def test_resultados_de_una_persona(resultado, fuente, observacion, texto, nivel):
    paso = _paso([_verificacion(_consulta("afectado", resultado, fuente)), _validacion([observacion])])
    assert paso["consultas"][0]["resultado"] == texto and paso["consultas"][0]["nivel"] == nivel
    assert paso["nivel"] == nivel


def test_fuente_sin_respuesta_nombra_los_registros_configurados():
    paso = _paso([_verificacion(_consulta("afectado", "no_disponible", None)),
                  _validacion(["verificacion:no_disponible"])], tiempos=(0.01,))
    consulta = paso["consultas"][0]
    assert consulta["resultado"] == "La fuente no respondió" and consulta["fuente"] == "ADRES y Registraduría"
    assert paso["detalle"] == "Tomó menos de 0,1 s"


@pytest.mark.parametrize(("validacion", "detalle"), [
    (_validacion([]), "La fuente institucional ya confirmó la identidad"),
    (_validacion([], fuentes={"tipo_tramite": "clasificacion"}), "La solicitud no trae un documento de identidad que consultar"),
])
def test_sin_consulta_una_linea_discreta(validacion, detalle):
    pasos = vista.linea_de_tiempo([validacion], verificacion=FUENTES)
    assert pasos[0] == {"clave": "verificacion", "fase": "P2", "titulo": "Registros públicos: no se consultaron",
                        "detalle": detalle, "nivel": "discreto"}
    assert vista.linea_de_tiempo([validacion])[0]["clave"] == "validacion"


def test_marca_del_nombre_solo_cuando_el_registro_confirmo():
    eventos = [_verificacion(_consulta("afectado", "registrada", "adres"),
                             _consulta("remitente", "no_registrada", "datos_abiertos", clase="empresa"))]
    obs = ["verificacion:identidad_confirmada:afectado", "verificacion:no_registrada:remitente"]
    assert vista.confirmados_en_registro(obs, eventos) == {"afectado": "ADRES"}
    assert vista.confirmados_en_registro([], eventos) == {}


def test_etiquetas_en_espanol_para_los_motivos_y_observaciones_nuevos():
    nuevos = [m.value for m in MotivoRevision if m.value.startswith("registro_publico_")]
    assert len(nuevos) == 3 and all(m.value in vista.MOTIVOS for m in MotivoRevision)
    assert vista.ORIGENES["registro_publico"] == "Registro público"
    for codigo in ("verificacion:identidad_confirmada:afectado", "verificacion:no_registrada:remitente",
                   "verificacion:cancelada_por_muerte:afectado", "verificacion:sin_contraste:afectado",
                   "verificacion:no_disponible", "verificacion:nombre_del_registro:nombre_afectado"):
        texto = vista._observacion(codigo)["texto"]
        assert "_" not in texto and "verificacion" not in texto


@pytest.fixture(scope="module")
def con_verificacion(tmp_path_factory):
    if shutil.which("tesseract") is None:
        pytest.skip("requiere Tesseract (OCR real)")
    parche = pytest.MonkeyPatch()
    parche.setenv("RAD_AMBIENTE", "local")
    parche.setenv("RAD_PROVEEDOR_IA", "simulado")
    parche.delenv("RAD_PROYECTO_GCP", raising=False)
    parche.setenv("RAD_VERIFICACION_EXTERNA", "si")
    parche.delenv("RAD_VERIFICACION_FUENTES_PERSONAS", raising=False)
    parche.delenv("RAD_VERIFICACION_FUENTES_EMPRESAS", raising=False)
    red = _RedBloqueada(parche)
    try:
        motor = Motor(tmp_path_factory.mktemp("demo-verificacion"))
        corridas = {c.id: motor.procesar(c.id, esperar=True) for c in casos.CASOS}
    finally:
        parche.undo()
    return motor, corridas, red


def test_cada_caso_muestra_la_verificacion_o_por_que_no(con_verificacion):
    motor, corridas, red = con_verificacion
    assert red.intentos == []
    consultados = 0
    for caso_id, corrida in corridas.items():
        assert corrida.estado == "terminada", (caso_id, corrida.error)
        pasos = motor.pasos(corrida)
        assert pasos == corrida.resultado["linea_de_tiempo"]
        claves = [p["clave"] for p in pasos]
        paso = pasos[claves.index("validacion") - 1]
        assert paso["clave"] == "verificacion", caso_id
        if paso["titulo"] == "Verificación en registros públicos":
            consultados += 1
            assert paso["consultas"] and all(c["fuente"] == "registro simulado" for c in paso["consultas"])
            assert re.fullmatch(r"Tomó (menos de 0,1|\d+,\d) s", paso["detalle"])
    assert consultados >= 1


def test_la_pantalla_no_muestra_documentos_ni_nombres_de_la_verificacion(con_verificacion):
    motor, corridas, _ = con_verificacion
    for corrida in corridas.values():
        pasos = [{k: v for k, v in p.items() if k != "momento"} for p in motor.pasos(corrida)
                 if "egistros públicos" in p["titulo"]]
        texto = json.dumps(pasos, ensure_ascii=False)
        assert not re.search(r"\d{5,}", texto)
        assert not re.search(r"Sint[eé]tic", texto)
        marcas = json.dumps(corrida.resultado["analisis"]["registro_publico"], ensure_ascii=False)
        assert not re.search(r"\d", marcas)


def test_la_cache_de_casos_externos_separa_el_modo_de_verificacion(con_verificacion, monkeypatch, tmp_path):
    motor, _, _ = con_verificacion
    assert motor.fuentes_verificacion == {"persona": ("simulado",), "empresa": ("simulado",)}
    monkeypatch.setattr(motor, "casos", {"x": motor.casos["formulario-web"]})
    con = motor._llave("x")
    monkeypatch.setattr(motor, "fuentes_verificacion", None)
    assert motor._llave("x") != con and con.endswith("-verificacion")
