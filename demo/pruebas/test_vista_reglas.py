"""Cada regla que deduce un dato tiene su explicación en español en la demostración."""
import re
from pathlib import Path

from demo.vista import REGLAS

RAIZ = Path(__file__).resolve().parents[2]


def test_toda_regla_del_codigo_tiene_su_explicacion():
    codigo = (RAIZ / "radicacion" / "p2_analisis" / "capas.py").read_text(encoding="utf-8")
    usadas = set(re.findall(r'self\._derivar\((?:[^()]|\([^()]*\))*?,\s*"([a-z_]+)"\)', codigo, re.S))
    assert len(usadas) >= 14 and usadas <= set(REGLAS), usadas - set(REGLAS)


def test_toda_regla_del_tipo_de_documento_tiene_su_explicacion():
    codigo = (RAIZ / "radicacion" / "p2_analisis" / "capas.py").read_text(encoding="utf-8")
    cuerpo = codigo.split("def _regla_del_tipo", 1)[1].split("\n    def ", 1)[0]
    reglas = set(re.findall(r'return "([a-z_]+)"', cuerpo))
    assert len(reglas) == 4 and reglas <= set(REGLAS), reglas - set(REGLAS)


def _ev(etapa, accion, **detalle):
    return {"etapa": etapa, "accion": accion, "detalle": detalle, "momento": None}


def test_firmas_sin_raices_se_cuentan_por_documento():
    from demo.vista import linea_de_tiempo
    errores = [{"documento_id": f"anx_{d}:p1", "codigo": "firma_integra_sin_confianza",
                "detalle": f"capa 1 firmante {i}/3: rsa; sin_raices_configuradas"} for d, i in (("1", 1), ("1", 2), ("1", 3), ("2", 1))]
    pasos = linea_de_tiempo([_ev("p1.lectura", "fase_prioritaria", errores=errores, textos=4)],
                            nombres={"anx_1": "Dictamen.pdf", "anx_2": "Acta.pdf"})
    assert pasos[0]["detalle"] == "Firma sin verificar: 3 firmas en «Dictamen.pdf» · Firma sin verificar en «Acta.pdf»"
    assert pasos[0]["nivel"] == "ok"


def test_el_paso_de_la_ia_cuenta_solo_los_datos_que_conservan_su_frase():
    from demo.vista import linea_de_tiempo
    eventos = [_ev("p2.sugerencia", "recibida", datos=["nombre_afectado", "documento_afectado", "correo_afectado"]),
               _ev("p2.validacion", "validada", observaciones=["ia:cita_no_encontrada:correo_afectado"])]
    paso = next(p for p in linea_de_tiempo(eventos) if p["clave"] == "sugerencia")
    assert paso["detalle"] == "trámite y 2 datos, cada uno con su frase"


def test_texto_oculto_del_correo_es_un_aviso_informativo():
    from demo.vista import _hallazgos
    h = _hallazgos([_ev("p1.seguridad", "validada", hallazgos=[
        {"codigo": "texto_oculto_correo", "severidad": "informativo", "detalle": "html_texto_oculto en html_cuerpo"}])])
    assert [(x["texto"], x["nivel"]) for x in h] == [("Texto oculto en el correo", "info")]
