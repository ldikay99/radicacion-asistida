from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from bq_falso import instalar_modulo, parametros
from sgdea_apoyo import SGDEAFalso, cliente, respuesta

from radicacion.adaptadores.fuente_institucional_local import FuenteInstitucionalLocal, HistorialDelArchivo
from radicacion.adaptadores.fuente_institucional_sgdea import FuenteInstitucionalSGDEA
from radicacion.adaptadores.historial_correos_sgdea import HistorialCorreosSGDEA, claves_de_nit, usos_de_contacto
from radicacion.app.contenedor import construir_historial_correos
from radicacion.campos.documentos import digito_verificacion_nit
from radicacion.config import Config
from radicacion.p2_analisis.fuentes import HistorialCorreos, UsoContacto, UsoCorreo

NIT = "900111222"
_ESCRITURA = ("INSERT ", "UPDATE ", "DELETE ", "MERGE ", "CREATE ", "DROP ", "TRUNCATE ")


class _ClienteBQ:
    def __init__(self, filas: list[dict]) -> None:
        self.filas, self.consultas = filas, []

    def query(self, sql, job_config):
        self.consultas.append((sql, job_config))
        return SimpleNamespace(result=lambda: list(self.filas))


def _historial(monkeypatch, filas: list[dict]) -> tuple[HistorialCorreosSGDEA, _ClienteBQ]:
    instalar_modulo(monkeypatch)
    bq = _ClienteBQ(filas)
    return HistorialCorreosSGDEA("proyecto-replica", "replica_sgdea", "proyecto-p2", bq,
                                 max_bytes_facturados=123_000_000), bq


def test_correos_de_una_entidad_por_nit_con_parametros_tope_y_solo_lectura(monkeypatch):
    historial, bq = _historial(monkeypatch, [
        {"correo": "radicacion@eps-ficticia.example", "recientes": 25, "total": 900, "ultima": "2026-11-30"},
        {"correo": "otra@eps-ficticia.example", "recientes": 5, "total": 40, "ultima": "2026-11-02"}])
    usos = historial.correos_de("900.111.222-7", hasta="2026-12-01", excluir="ENT-CASO")
    assert usos[0] == UsoCorreo(correo="radicacion@eps-ficticia.example", recientes=25, total=900, ultima="2026-11-30")
    (sql, config), = bq.consultas
    assert sql.lstrip().upper().startswith("WITH") and not any(p in sql.upper() for p in _ESCRITURA)
    assert "`proyecto-replica.replica_sgdea.public_medicina_laboral_remitente`" in sql and NIT not in sql
    p = parametros(config)
    assert p["claves"] == claves_de_nit(NIT) and NIT in p["claves"] and f"{NIT}7" in p["claves"]
    assert (p["hasta"], p["excluir"], p["recientes"], p["tipo_nit"]) == ("2026-12-01", "ENT-CASO", 30, 10)
    assert config.maximum_bytes_billed == 123_000_000 and config.labels["job"] == "p2"


def test_sin_corte_la_consulta_va_con_nulos_y_se_guarda_en_cache(monkeypatch):
    historial, bq = _historial(monkeypatch, [])
    assert historial.correos_de(NIT) == () and historial.correos_de(NIT) == ()
    assert len(bq.consultas) == 1
    p = parametros(bq.consultas[0][1])
    assert p["hasta"] is None and p["excluir"] is None
    assert historial.correos_de("") == () and historial.entidades_del_correo("sin-arroba") == ()
    assert len(bq.consultas) == 1


def test_entidades_del_correo_juntan_el_nit_con_y_sin_dv(monkeypatch):
    con_dv = NIT + str(digito_verificacion_nit(NIT))
    historial, bq = _historial(monkeypatch, [{"numero_documento": con_dv, "veces": 6},
                                             {"numero_documento": "900.111.222", "veces": 3},
                                             {"numero_documento": "800222333", "veces": 1},
                                             {"numero_documento": None, "veces": 4}])
    assert historial.entidades_del_correo(" Radicacion@EPS-Ficticia.example ") == ((NIT, 9), ("800222333", 1))
    sql, config = bq.consultas[0]
    assert sql.lstrip().upper().startswith("SELECT") and "radicacion@" not in sql.lower()
    assert parametros(config)["correo"] == "radicacion@eps-ficticia.example"


def test_contacto_de_una_entidad_con_sus_radicados_recientes_por_nit_y_solo_lectura(monkeypatch):
    fila = {"departamento": "5", "municipio": "5001", "pais": 425, "direccion": "Calle 10 # 20-30", "telefono": "6044440000"}
    historial, bq = _historial(monkeypatch, [fila] * 4 + [{**fila, "telefono": "604 444 0000", "direccion": None}])
    usos = {u.dato: u for u in historial.contacto_de("900.111.222-7", hasta="2026-12-01", excluir="ENT-CASO")}
    assert usos["municipio"] == UsoContacto(dato="municipio", valor="05001", veces=5, con_dato=5)
    assert (usos["departamento"].valor, usos["pais"].valor) == ("05", "CO")
    assert (usos["telefono"].veces, usos["direccion"].veces, usos["direccion"].con_dato) == (5, 4, 4)
    (sql, config), = bq.consultas
    assert sql.lstrip().upper().startswith("SELECT") and not any(p in sql.upper() for p in _ESCRITURA)
    assert "`proyecto-replica.replica_sgdea.public_municipio`" in sql and NIT not in sql
    p = parametros(config)
    assert (p["claves"], p["hasta"], p["excluir"], p["recientes"]) == (claves_de_nit(NIT), "2026-12-01", "ENT-CASO", 30)
    assert config.maximum_bytes_billed == 123_000_000 and config.labels["consulta"] == "historial_contacto"
    assert historial.contacto_de("") == () and len(bq.consultas) == 1


def test_el_valor_mas_usado_y_en_empate_el_mas_reciente():
    usos = {u.dato: u for u in usos_de_contacto([{"municipio": "11001"}, {"municipio": "5001"}, {"municipio": "05001"},
                                                  {"municipio": "11001"}, {"municipio": "sin codigo"}])}
    assert (usos["municipio"].valor, usos["municipio"].veces, usos["municipio"].con_dato) == ("11001", 2, 4)
    assert set(usos) == {"municipio"}


def test_claves_del_nit_como_las_lee_clave_nit():
    assert claves_de_nit("860.069.804-2")[0] == "860069804" and len(claves_de_nit("860069804")) == 11
    assert claves_de_nit("12345") == ["12345"] and claves_de_nit("") == []


def _archivo(tmp_path) -> FuenteInstitucionalLocal:
    fechas = {f"R{n}": f"2026-01-{n:02d}" for n in range(1, 11)}
    ruta = tmp_path / "fuente.json"
    ruta.write_text(json.dumps({"fechas": fechas, "personas": [], "siniestros": [], "empresas": [
        {"nit": NIT, "razon_social": "EPS Ficticia S.A.", "correo": "info@eps-ficticia.example",
         "correos_registrados": [{"correo": "a@eps-ficticia.example", "origenes": [f"R{n}" for n in range(1, 8)]},
                                 {"correo": "b@eps-ficticia.example", "origenes": ["R8", "R9", "R10"]},
                                 "antiguo@eps-ficticia.example"]}]}), encoding="utf-8")
    return FuenteInstitucionalLocal(ruta)


def test_la_fuente_local_da_el_contacto_radicado_antes_del_caso(tmp_path):
    fechas = {f"R{n}": f"2026-01-{n:02d}" for n in range(1, 11)}
    contactos = {NIT: [{"origen": f"R{n}", "municipio": "5001" if n < 8 else "11001"} for n in range(1, 11)]}
    ruta = tmp_path / "fuente.json"
    ruta.write_text(json.dumps({"fechas": {**fechas, "CASO": "2026-01-09"}, "empresas": [],
                                "contactos_radicados": contactos}), encoding="utf-8")
    fuente = FuenteInstitucionalLocal(ruta)
    assert [(u.valor, u.veces, u.con_dato) for u in fuente.contacto_radicado(NIT)] == [("05001", 7, 10)]
    assert [(u.valor, u.veces, u.con_dato) for u in fuente.antes_de("CASO").contacto_radicado(NIT)] == [("05001", 7, 8)]
    assert fuente.contacto_radicado("") == () and FuenteInstitucionalLocal(ruta, historial=object()).contacto_radicado(NIT) == ()


def test_la_fuente_local_entrega_la_misma_forma_que_la_replica(tmp_path):
    fuente = _archivo(tmp_path)
    usos = fuente.empresa(NIT).correos_radicados
    assert [(u.correo, u.recientes, u.total, u.ultima) for u in usos] == [
        ("a@eps-ficticia.example", 7, 7, "2026-01-07"), ("b@eps-ficticia.example", 3, 3, "2026-01-10"),
        ("antiguo@eps-ficticia.example", 0, 0, None)]
    assert fuente.entidades_del_correo("A@eps-ficticia.example") == ((NIT, 7),)
    fuente._fechas["CASO"] = "2026-01-05"
    vista = fuente.antes_de("CASO")
    assert vista.empresa(NIT).uso_correos == (("a@eps-ficticia.example", 4),)
    assert vista.entidades_del_correo("b@eps-ficticia.example") == ()
    assert fuente.sin_origen("R10").empresa(NIT).uso_correos[1] == ("b@eps-ficticia.example", 2)
    assert isinstance(HistorialDelArchivo([], {}), HistorialCorreos)


def test_la_fuente_local_con_la_replica_le_pasa_el_dia_del_caso(tmp_path):
    pedidos = []

    class Replica:
        def correos_de(self, nit, hasta=None, excluir=None):
            pedidos.append(("correos", nit, hasta, excluir))
            return (UsoCorreo(correo="r@eps-ficticia.example", recientes=6, total=6, ultima="2026-01-01"),)

        def entidades_del_correo(self, correo, hasta=None, excluir=None):
            pedidos.append(("entidades", correo, hasta, excluir))
            return ((NIT, 6),)

    base = _archivo(tmp_path)
    ruta = tmp_path / "fuente.json"
    fuente = FuenteInstitucionalLocal(ruta, historial=Replica())
    fuente._fechas["CASO"] = "2026-01-05"
    assert fuente.antes_de("CASO").empresa(NIT).correos_registrados == ("r@eps-ficticia.example",)
    assert fuente.sin_origen("CASO").entidades_del_correo("r@eps-ficticia.example") == ((NIT, 6),)
    assert pedidos == [("correos", NIT, "2026-01-05", None), ("entidades", "r@eps-ficticia.example", None, "CASO")]
    assert base.empresa(NIT).correos_registrados[0] == "a@eps-ficticia.example"


def _sgdea(historial=None) -> FuenteInstitucionalSGDEA:
    servidor = SGDEAFalso()
    servidor.en("GET", f"/medicina/juntas-eps-arl/numero-identificacion/{NIT}",
                respuesta(200, {"numeroDocumento": NIT, "nombreRemitente": "EPS Ficticia S.A.",
                                "correo": "info@eps-ficticia.example"}))
    return FuenteInstitucionalSGDEA(cliente(servidor), historial=historial)


def test_la_fuente_de_sgdea_suma_la_historia_de_la_replica():
    class Replica:
        def correos_de(self, nit, hasta=None, excluir=None):
            return (UsoCorreo(correo="r@eps-ficticia.example", recientes=6, total=6),) if nit == NIT else ()

        def entidades_del_correo(self, correo, hasta=None, excluir=None):
            return ((NIT, 6),)

    empresa = _sgdea(Replica()).empresa(NIT)
    assert (empresa.correo, empresa.uso_correos) == ("info@eps-ficticia.example", (("r@eps-ficticia.example", 6),))
    assert _sgdea(Replica()).entidades_del_correo("r@eps-ficticia.example") == ((NIT, 6),)


def test_sin_replica_o_con_la_replica_caida_la_fuente_de_sgdea_es_la_de_siempre(caplog):
    class Caida:
        def correos_de(self, *a, **k):
            raise RuntimeError("sin red")

        entidades_del_correo = correos_de

    for historial in (None, Caida()):
        fuente = _sgdea(historial)
        empresa = fuente.empresa(NIT)
        assert empresa.correos_radicados == () and empresa.razon_social == "EPS Ficticia S.A."
        assert fuente.entidades_del_correo("r@eps-ficticia.example") == () and fuente.contacto_radicado(NIT) == ()
    assert "r@eps" not in caplog.text


@pytest.mark.parametrize("variables, esperado", [({}, None), ({"replica_sgdea_proyecto": "proyecto-replica"},
                                                                HistorialCorreosSGDEA)])
def test_el_historial_solo_existe_con_la_replica_configurada(variables, esperado):
    historial = construir_historial_correos(Config(proyecto_gcp="proyecto-p2", **variables))
    assert historial is None if esperado is None else isinstance(historial, esperado)
