"""Motor de reglas: cada regla vigente de Medicina Laboral y el área por tipo de gestión."""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import yaml

from radicacion.config import Config
from radicacion.dominio.modelos import TipoGestion as T
from radicacion.reglas.motor import MotorReglas

MOTOR = MotorReglas(Config().dir_catalogos)
ML = T.MEDICINA_LABORAL
NIT_GESTAR = "860069804"
NIT_BELISARIO = "800215546"
NIT_SIN_PROVEEDOR = "900123456"
NIT_JUNTA = "830106999"


def asignar(subtipo=None, texto="", **datos):
    return MOTOR.asignar(ML, subtipo, datos, texto)


def test_ml01_remitente_generico_va_a_13_aunque_haya_constancia():
    a = asignar("comunicaciones_juntas", documento_remitente="00000000", numero_siniestro="202500012343",
                constancia_ejecutoria="si")
    assert (a.codigo_oficina, a.regla_aplicada) == ("13", "ML-01")
    assert a.area == "Medicina Laboral - Mesa Back ML"


def test_ml01_remitente_no_identificado_va_a_13():
    assert asignar("controversia", numero_siniestro="202500012343").regla_aplicada == "ML-01"


def test_ml02_constancia_de_junta_con_siniestro_va_a_14():
    a = asignar("comunicaciones_juntas", nit_remitente=NIT_JUNTA, numero_siniestro="202500012343",
                constancia_ejecutoria="si")
    assert (a.codigo_oficina, a.regla_aplicada) == ("14", "ML-02")


def test_ml02_constancia_sin_siniestro_va_a_13():
    a = asignar("comunicaciones_juntas", nit_remitente=NIT_JUNTA, constancia_ejecutoria="si")
    assert (a.codigo_oficina, a.regla_aplicada) == ("13", "ML-03")


def test_ml02_constancia_de_remitente_que_no_es_junta_no_va_a_14():
    a = asignar("comunicaciones_juntas", nit_remitente=NIT_GESTAR, numero_siniestro="202500012343",
                constancia_ejecutoria="si")
    assert a.regla_aplicada == "ML-04" and a.codigo_oficina == "11"


def test_ml03_sin_siniestro_va_a_13():
    a = asignar("controversia", nit_remitente=NIT_GESTAR)
    assert (a.codigo_oficina, a.regla_aplicada) == ("13", "ML-03")


def test_ml03_siniestro_que_parece_celular_cuenta_como_ausente():
    a = asignar("controversia", nit_remitente=NIT_GESTAR, numero_siniestro="3001234567")
    assert a.regla_aplicada == "ML-03"


@pytest.mark.parametrize("subtipo, oficina", [("controversia", "11"), ("copias_expediente", "11"),
                                              ("determinacion_origen", "8"), ("adicion_diagnostica", "8")])
def test_ml04_gestar_por_nit(subtipo, oficina):
    a = asignar(subtipo, nit_remitente=NIT_GESTAR, numero_siniestro="202500012346")
    assert (a.codigo_oficina, a.regla_aplicada) == (oficina, "ML-04")
    assert a.detalle["proveedor"] == "GESTAR" and a.detalle["proveedor_por"] == "nit"


@pytest.mark.parametrize("subtipo, oficina", [("comunicaciones_juntas", "10"), ("perdida_capacidad_laboral", "7"),
                                              ("aporte_pruebas", "7")])
def test_ml04_belisario_por_nit(subtipo, oficina):
    a = asignar(subtipo, nit_remitente=NIT_BELISARIO, numero_siniestro="202500012341")
    assert (a.codigo_oficina, a.regla_aplicada) == (oficina, "ML-04")


def test_ml04_nit_tiene_prioridad_sobre_el_digito():
    a = asignar("controversia", nit_remitente=NIT_BELISARIO, numero_siniestro="202500012341")
    assert a.detalle["proveedor"] == "BELISARIO" and a.codigo_oficina == "10"


def test_ml04_nit_con_puntos_y_digito_de_verificacion():
    a = asignar("controversia", nit_remitente="860.069.804-2", numero_siniestro="202500012346")
    assert a.regla_aplicada == "ML-04" and a.codigo_oficina == "11"


def test_ml04_documento_remitente_tambien_se_busca_como_nit():
    a = asignar("controversia", documento_remitente=NIT_BELISARIO, numero_siniestro="202500012346")
    assert a.regla_aplicada == "ML-04" and a.detalle["proveedor"] == "BELISARIO"


@pytest.mark.parametrize("digito", ["1", "2", "3", "4", "5"])
def test_ml05_digito_1_a_5_es_gestar(digito):
    a = asignar("controversia", nit_remitente=NIT_SIN_PROVEEDOR, numero_siniestro="20250001234" + digito)
    assert (a.regla_aplicada, a.detalle["proveedor"], a.codigo_oficina) == ("ML-05", "GESTAR", "11")
    assert a.detalle["ultimo_digito_siniestro"] == digito


@pytest.mark.parametrize("digito", ["6", "7", "8", "9", "0"])
def test_ml05_digito_6_a_0_es_belisario(digito):
    a = asignar("determinacion_origen", nit_remitente=NIT_SIN_PROVEEDOR, numero_siniestro="20250001234" + digito)
    assert (a.regla_aplicada, a.detalle["proveedor"], a.codigo_oficina) == ("ML-05", "BELISARIO", "7")


def test_ml05_gestar_centro_excelencia_es_8_y_belisario_juntas_es_10():
    assert asignar("aporte_pruebas", nit_remitente=NIT_SIN_PROVEEDOR, numero_siniestro="202500012343").codigo_oficina == "8"
    assert asignar("controversia", nit_remitente=NIT_SIN_PROVEEDOR, numero_siniestro="202500012340").codigo_oficina == "10"


@pytest.mark.parametrize("subtipo", ["otro", None])
def test_sin_grupo_por_subtipo_las_palabras_no_deciden_va_a_respaldo(subtipo):
    texto = "Solicito copia del expediente y pago de honorarios de la junta"
    a = asignar(subtipo, texto=texto, nit_remitente=NIT_GESTAR, numero_siniestro="202500012343")
    assert (a.codigo_oficina, a.regla_aplicada) == ("13", "ML-06")
    assert a.detalle["grupo_por"] == "sin_grupo_por_subtipo"


def test_ml06_sin_grupo_determinable_va_a_13():
    a = asignar("otro", texto="Buenos días, adjunto lo solicitado.", nit_remitente=NIT_GESTAR,
                numero_siniestro="202500012343")
    assert (a.codigo_oficina, a.regla_aplicada) == ("13", "ML-06")
    assert a.detalle["regla_incompleta"] == "ML-04" and a.detalle["proveedor"] == "GESTAR"


@pytest.mark.parametrize("tipo", [T.PQRD, T.TUTELA, T.ENTE_CONTROL, T.NOTIFICACION_JUDICIAL, T.DENUNCIA,
                                  T.NO_DETERMINADO])
def test_area_por_tipo_de_gestion(tipo):
    a = MOTOR.asignar(tipo, None, {})
    assert a.regla_aplicada == f"AREA-{tipo.value.upper()}" and a.area


def test_proveedores_cargados_del_csv():
    assert MOTOR.proveedor_por_nit(NIT_GESTAR) == "GESTAR"
    assert MOTOR.proveedor_por_nit(NIT_BELISARIO) == "BELISARIO"
    assert MOTOR.proveedor_por_nit(NIT_SIN_PROVEEDOR) is None


def test_catalogo_con_condicion_desconocida_falla_al_cargar(tmp_path: Path):
    origen = Config().dir_catalogos
    for nombre in ("areas.yaml", "reglas_medicina_laboral.yaml", "empresas_proveedores.csv"):
        shutil.copy(origen / nombre, tmp_path / nombre)
    ruta = tmp_path / "reglas_medicina_laboral.yaml"
    contenido = yaml.safe_load(ruta.read_text(encoding="utf-8"))
    contenido["reglas"].insert(0, {"id": "ML-99", "condicion": "lo_que_diga_la_ia", "oficina": "14"})
    ruta.write_text(yaml.safe_dump(contenido, allow_unicode=True), encoding="utf-8")
    with pytest.raises(ValueError):
        MotorReglas(tmp_path)


def test_nit_junta_tiene_prioridad_para_proveedor_y_constancia():
    a = asignar("comunicaciones_juntas", nit_junta=NIT_JUNTA, numero_siniestro="202500012343",
                constancia_ejecutoria="si")
    assert a.regla_aplicada == "ML-02"


def test_reposicion_excluye_la_constancia():
    a = asignar("comunicaciones_juntas", texto="Se resuelve recurso de reposicion contra el dictamen",
                nit_junta=NIT_JUNTA, numero_siniestro="202500012343", constancia_ejecutoria="si")
    assert (a.regla_aplicada, a.codigo_oficina) == ("ML-05", "11")


def _motor_con(tmp_path: Path, cambiar) -> MotorReglas:
    origen = Config().dir_catalogos
    for nombre in ("areas.yaml", "reglas_medicina_laboral.yaml", "empresas_proveedores.csv"):
        shutil.copy(origen / nombre, tmp_path / nombre)
    ruta = tmp_path / "reglas_medicina_laboral.yaml"
    contenido = yaml.safe_load(ruta.read_text(encoding="utf-8"))
    cambiar(contenido)
    ruta.write_text(yaml.safe_dump(contenido, allow_unicode=True), encoding="utf-8")
    return MotorReglas(tmp_path)


def test_gerencias_medicas_sin_criterios_no_reciben_casos():
    for subtipo in ("controversia", "determinacion_origen", "otro"):
        a = asignar(subtipo, texto="gerencia médica", nit_remitente=NIT_GESTAR, numero_siniestro="202500012343")
        assert a.codigo_oficina not in ("9", "12") and a.regla_aplicada != "ML-GM"


def test_gerencia_medica_con_criterios_definidos_asigna_su_oficina(tmp_path: Path):
    def definir(c):
        c["gerencias_medicas"] = [{"oficina": "9", "subtipos": ["determinacion_origen"], "palabras": ["junta médica"]},
                                  {"oficina": "12", "subtipos": ["controversia"], "palabras": []}]
    motor = _motor_con(tmp_path, definir)
    datos = {"nit_remitente": NIT_GESTAR, "numero_siniestro": "202500012343"}
    a = motor.asignar(ML, "determinacion_origen", datos, "solicitud para la junta médica")
    assert (a.codigo_oficina, a.regla_aplicada) == ("9", "ML-GM") and "Gerencia Médica" in a.area
    assert motor.asignar(ML, "controversia", datos, "").codigo_oficina == "12"
    assert motor.asignar(ML, "determinacion_origen", datos, "sin la frase").regla_aplicada == "ML-04"


def test_gerencia_medica_con_oficina_desconocida_falla_al_cargar(tmp_path: Path):
    def definir(c):
        c["gerencias_medicas"] = [{"oficina": "99", "subtipos": ["controversia"], "palabras": []}]
    with pytest.raises(ValueError):
        _motor_con(tmp_path, definir)
