"""P2 con la verificación externa: identidad confirmada por el registro público."""
from __future__ import annotations

import logging
from datetime import date

import pytest
from p2_apoyo import CATALOGO, entorno
from test_p2_identidad import _motivos
from test_p2_validacion import campos, dato, preparar, sugerencia
from test_verificacion_externa import CacheMemoria

from radicacion.adaptadores.fuente_institucional_local import FuenteInstitucionalLocal
from radicacion.adaptadores.registros.simulado import (
    VerificadorEmpresasSimulado,
    VerificadorPersonasSimulado,
)
from radicacion.app.contenedor import ConfiguracionIncompleta, construir_verificacion
from radicacion.config import VERIFICAR_CUANDO, Config
from radicacion.p2_analisis.validacion import EntradaValidacion, Validador
from radicacion.p2_analisis.verificacion import VerificacionExterna
from radicacion.puertos import PersonaVerificada, ResultadoVerificacion

CITA = "controversia del dictamen junta regional"
LLAVE = b"v" * 32


class Espia:
    """Registro que cuenta las consultas y delega en el simulado."""

    def __init__(self, real) -> None:
        self.real, self.llamadas = real, []

    def admite(self, tipo):
        return self.real.admite(tipo)

    def consultar(self, *args):
        self.llamadas.append(args)
        return self.real.consultar(*args)


def verificacion(cuando=VERIFICAR_CUANDO, personas=None, empresas=None) -> VerificacionExterna:
    return VerificacionExterna(personas or VerificadorPersonasSimulado(), empresas or VerificadorEmpresasSimulado(),
                               CacheMemoria(), LLAVE, cuando=cuando,
                               tipos_alternativos=Config.model_fields["verificacion_tipos_alternativos"].default)


def validar(kb, sid, s, verif=None, auditadas=None):
    al_verificar = (lambda sid, consultas: auditadas.append(consultas)) if auditadas is not None else None
    return Validador(kb, CATALOGO, FuenteInstitucionalLocal(), hoy=date(2026, 12, 2), verificacion=verif,
                     al_verificar=al_verificar).validar(EntradaValidacion(solicitud_id=sid, sugerencia=s))


def afectado(nombre, documento, etiqueta="cédula"):
    kb, sid, f = preparar([f"Afectado {nombre}, con {etiqueta} {documento}, " + CITA])
    datos = [dato("documento_afectado", documento, f.id, f"{etiqueta} {documento}"),
             dato("nombre_afectado", nombre, f.id, f"Afectado {nombre}")]
    return kb, sid, sugerencia(f.id, cita=CITA, datos=datos)


def remitente(razon_social, nit):
    texto = f"Empresa remitente {razon_social}, NIT {nit}. Afectada Laura Sintética Uno, con cédula 1012345678, " + CITA
    kb, sid, f = preparar([texto])
    datos = [dato("documento_afectado", "1012345678", f.id, "cédula 1012345678"),
             dato("nombre_afectado", "Laura Sintética Uno", f.id, "Afectada Laura Sintética Uno"),
             dato("nit_remitente", nit, f.id, f"NIT {nit}"),
             dato("nombre_remitente", razon_social, f.id, f"Empresa remitente {razon_social}")]
    return kb, sid, sugerencia(f.id, cita=CITA, datos=datos)


def test_persona_que_la_fuente_no_encuentra_y_el_registro_confirma():
    kb, sid, s = afectado("Sofía Sintética Nueve", "1098765432")
    sin = validar(kb, sid, s)
    auditadas: list = []
    r = validar(kb, sid, s, verificacion(), auditadas)
    c = campos(r)
    assert "verificacion:identidad_confirmada:afectado" in r.observaciones
    assert "fuente:persona_no_encontrada" in r.observaciones
    assert c["tipo_documento_afectado"].valor == "CC" and c["nombre_afectado"].valor == "Sofía Sintética Nueve"
    assert c["documento_afectado"].confianza > campos(sin)["documento_afectado"].confianza
    assert c["nombre_afectado"].confianza > campos(sin)["nombre_afectado"].confianza
    for campo in ("telefono_afectado", "correo_afectado", "direccion_afectado"):
        assert c[campo].fuente != "institucional"
    assert auditadas == [[{"rol": "afectado", "clase": "persona", "motivos": ["no_encontrada"],
                           "resultado": "registrada", "origen": "consulta", "fuente": "simulado",
                           "contraste": "igual", "tipo": "CC"}]]


def test_nombre_distinto_al_del_registro_va_a_revision():
    kb, sid, s = afectado("Rosa Pérez Ejemplo", "1098765432")
    r = validar(kb, sid, s, verificacion())
    c = campos(r)
    assert "verificacion:nombre_no_coincide:afectado" in r.observaciones
    assert "nombre_no_coincide_registro_publico" in c["nombre_afectado"].advertencias
    assert c["nombre_afectado"].valor == "Rosa Pérez Ejemplo"
    assert r.confianza_ajustada <= 0.6 and "registro_publico_nombre_no_coincide" in _motivos(r, s)


def test_nombre_en_otro_orden_se_radica_como_en_el_registro():
    kb, sid, s = afectado("Nueve Sofía Sintética", "1098765432")
    c = campos(validar(kb, sid, s, verificacion()))
    assert c["nombre_afectado"].valor == "Sofía Sintética Nueve" and c["nombre_afectado"].fuente == "registro_publico"
    kb, sid, s = afectado("SOFIA SINTETICA NUEVE", "1098765432")
    c = campos(validar(kb, sid, s, verificacion()))
    assert c["nombre_afectado"].valor == "SOFIA SINTETICA NUEVE"


def test_numero_no_registrado_va_a_revision():
    kb, sid, s = afectado("Ana Sintética Ausente", "1055555555")
    r = validar(kb, sid, s, verificacion())
    assert "verificacion:no_registrada:afectado" in r.observaciones
    assert "no_registrado_registro_publico" in campos(r)["documento_afectado"].advertencias
    assert "registro_publico_no_registrado" in _motivos(r, s)


def test_registro_caido_el_caso_sigue_como_hoy():
    kb, sid, s = afectado("Ana Sintética Caída", "1099999999")
    sin = validar(kb, sid, s)
    con = validar(kb, sid, s, verificacion())
    assert sorted(con.observaciones) == sorted(sin.observaciones + ["verificacion:no_disponible"])
    assert [(x.campo, x.valor, x.confianza, x.advertencias) for x in con.campos] == \
        [(x.campo, x.valor, x.confianza, x.advertencias) for x in sin.campos]
    assert con.confianza_ajustada == sin.confianza_ajustada


def test_tipo_inferido_se_reemplaza_por_el_del_registro():
    kb, sid, s = afectado("Camilo Sintético Once", "1034567890", etiqueta="documento")
    sin = campos(validar(kb, sid, s))
    assert sin["tipo_documento_afectado"].valor == "CC" and "tipo_documento_inferido" in \
        sin["tipo_documento_afectado"].advertencias
    r = validar(kb, sid, s, verificacion())
    c = campos(r)
    assert "verificacion:tipo_del_registro:afectado" in r.observaciones
    assert c["tipo_documento_afectado"].valor == "TI" and c["tipo_documento_afectado"].fuente == "registro_publico"
    assert "tipo_documento_inferido" not in c["tipo_documento_afectado"].advertencias


def test_tipo_escrito_distinto_al_del_registro_queda_en_discrepancia():
    kb, sid, s = afectado("Camilo Sintético Once", "1034567890")
    r = validar(kb, sid, s, verificacion())
    c = campos(r)
    assert c["tipo_documento_afectado"].valor == "CC"
    assert any(a.startswith("discrepancia") for a in c["tipo_documento_afectado"].advertencias)


def test_persona_que_la_fuente_identifica_no_se_consulta():
    personas = Espia(VerificadorPersonasSimulado())
    kb, sid, f = preparar()
    r = validar(kb, sid, sugerencia(f.id), verificacion(personas=personas))
    assert not personas.llamadas and not any(o.startswith("verificacion:") for o in r.observaciones)


def test_motivos_configurables():
    personas = Espia(VerificadorPersonasSimulado())
    kb, sid, s = afectado("Sofía Sintética Nueve", "1098765432")
    r = validar(kb, sid, s, verificacion(cuando=("tipo_inferido",), personas=personas))
    assert not personas.llamadas and "verificacion:identidad_confirmada:afectado" not in r.observaciones


def test_registro_que_solo_confirma_el_documento_no_confirma_la_identidad():
    kb, sid, s = afectado("Ana Sintética Vigente", "1066666666")
    sin = validar(kb, sid, s)
    con = validar(kb, sid, s, verificacion())
    assert "verificacion:sin_contraste:afectado" in con.observaciones
    assert "verificacion:identidad_confirmada:afectado" not in con.observaciones
    assert [(x.campo, x.valor, x.confianza) for x in con.campos] == [(x.campo, x.valor, x.confianza) for x in sin.campos]


def test_cedula_cancelada_por_muerte_va_a_revision_con_su_motivo():
    kb, sid, s = afectado("Ana Sintética Fallecida", "1077777777")
    r = validar(kb, sid, s, verificacion())
    assert "verificacion:cancelada_por_muerte:afectado" in r.observaciones
    assert "registro_publico_cancelada_por_muerte" in _motivos(r, s, umbral=0.5)


def test_empresa_que_la_fuente_no_tiene_se_confirma_y_conserva_el_nombre_escrito():
    """SGDEA radica el nombre con que se escribe la entidad, no la razón social legal del registro mercantil."""
    kb, sid, s = remitente("Empleador Sintético C SAS", "900.373.913-4")
    r = validar(kb, sid, s, verificacion())
    c = campos(r)
    assert "verificacion:identidad_confirmada:remitente" in r.observaciones, r.observaciones
    assert c["nombre_remitente"].valor == "Empleador Sintético C SAS"
    assert not any(o.startswith("verificacion:nombre_del_registro") for o in r.observaciones)


def test_empresa_no_activa_queda_observada():
    kb, sid, s = remitente("Empleador Sintético D Ltda", "901.234.561-3")
    r = validar(kb, sid, s, verificacion())
    assert "verificacion:empresa_no_activa:remitente" in r.observaciones, r.observaciones


def test_razon_social_distinta_solo_queda_observada():
    """La razón social legal rara vez es el nombre con que se escribe la entidad: no es motivo de revisión."""
    kb, sid, s = remitente("Constructora Sintética Z S.A.S.", "900.373.913-4")
    r = validar(kb, sid, s, verificacion())
    assert "verificacion:razon_social_distinta:remitente" in r.observaciones, r.observaciones
    assert "verificacion:identidad_confirmada:remitente" not in r.observaciones
    assert "registro_publico_nombre_no_coincide" not in _motivos(r, s, umbral=0.5)


def test_nit_ausente_del_registro_mercantil_solo_queda_observado():
    """El registro mercantil no tiene juntas, entidades públicas ni entidades sin ánimo de lucro."""
    kb, sid, s = remitente("Junta Regional de Calificación Sintética", "830.123.456-4")
    r = validar(kb, sid, s, verificacion())
    assert "verificacion:empresa_no_registrada:remitente" in r.observaciones, r.observaciones
    assert "registro_publico_no_registrado" not in _motivos(r, s, umbral=0.5)


class RegistroFijo:
    """Registro que responde siempre la misma persona."""

    def __init__(self, nombres, apellidos, tipo="CC") -> None:
        self.nombres, self.apellidos, self.tipo = nombres, apellidos, tipo

    def admite(self, tipo):
        return True

    def consultar(self, tipo, numero):
        return PersonaVerificada(ResultadoVerificacion.REGISTRADA, tipo=self.tipo, nombres=self.nombres,
                                 apellidos=self.apellidos, fuente="fijo")


def test_registro_con_una_palabra_de_mas_confirma_pero_se_radica_lo_escrito():
    kb, sid, s = afectado("Sofía Sintética Nueve", "1098765432")
    r = validar(kb, sid, s, verificacion(personas=RegistroFijo("SOFIA", "DE SINTETICA NUEVE")))
    assert "verificacion:identidad_confirmada:afectado" in r.observaciones, r.observaciones
    assert campos(r)["nombre_afectado"].valor == "Sofía Sintética Nueve"


def test_nombre_en_otro_orden_conserva_tildes_y_enes_de_la_solicitud():
    kb, sid, s = afectado("Sintética Nueve Sofía Peña", "1098765432")
    r = validar(kb, sid, s, verificacion(personas=RegistroFijo("SOFIA", "PENA SINTETICA NUEVE")))
    c = campos(r)
    assert c["nombre_afectado"].valor == "Sofía Peña Sintética Nueve" and c["nombre_afectado"].fuente == "registro_publico"


def test_registro_que_respalda_a_la_solicitud_contra_la_fuente_sigue_en_revision():
    kb, sid, s = afectado("Lucía Sintética Cien", "1012345678")
    r = validar(kb, sid, s, verificacion(personas=RegistroFijo("LUCIA", "SINTETICA CIEN")))
    assert "verificacion:registro_difiere_de_la_fuente:afectado" in r.observaciones, r.observaciones
    assert "verificacion:identidad_confirmada:afectado" not in r.observaciones
    assert "identidad_no_confirmada" in _motivos(r, s, umbral=0.5)


@pytest.mark.parametrize("caso", ["confirmada", "distinta", "no_registrada", "caida", "inferido", "empresa"])
def test_apagada_es_igual_a_sin_verificacion_y_no_consulta(caso, monkeypatch, tmp_path):
    monkeypatch.setenv("RAD_VERIFICACION_EXTERNA", "no")
    cfg = Config(dir_datos=tmp_path)
    assert cfg.verificacion_externa is False and construir_verificacion(cfg, CacheMemoria()) is None
    kb, sid, s = {
        "confirmada": lambda: afectado("Sofía Sintética Nueve", "1098765432"),
        "distinta": lambda: afectado("Rosa Pérez Ejemplo", "1098765432"),
        "no_registrada": lambda: afectado("Ana Sintética Ausente", "1055555555"),
        "caida": lambda: afectado("Ana Sintética Caída", "1099999999"),
        "inferido": lambda: afectado("Camilo Sintético Once", "1034567890", etiqueta="documento"),
        "empresa": lambda: remitente("Empleador Sintético C SAS", "900.373.913-4"),
    }[caso]()
    personas, empresas = Espia(VerificadorPersonasSimulado()), Espia(VerificadorEmpresasSimulado())
    base = validar(kb, sid, s).model_dump(mode="json")
    sin_motivos = validar(kb, sid, s, verificacion((), personas, empresas)).model_dump(mode="json")
    assert sin_motivos == base and not personas.llamadas and not empresas.llamadas
    assert not any(o.startswith("verificacion:") or o.endswith("registro_publico") for o in base["observaciones"])


def test_pipeline_apagado_no_audita_verificacion(tmp_path):
    from p2_apoyo import TEXTO_ML_CONTROVERSIA, registrar
    e = entorno(tmp_path)
    assert e.p2._validador._verificacion is None
    sid = registrar(e.kb, [TEXTO_ML_CONTROVERSIA])
    assert e.p2.analizar(sid) is not None
    assert not [x for x in e.auditoria.lista if x.etapa == "p2.verificacion"]


def test_auditoria_y_registros_sin_documentos_ni_nombres(tmp_path, caplog):
    from p2_apoyo import registrar
    caplog.set_level(logging.DEBUG)
    e = entorno(tmp_path)
    e.p2 = type(e.p2)(e.cfg, e.kb, e.ia, e.formulario, e.sgdea, FuenteInstitucionalLocal(), e.auditoria,
                      e.p2._motor, CATALOGO, parametros=e.p2.parametros, verificacion=verificacion())
    texto = ("Asunto: controversia contra el dictamen de calificación\nPresento controversia y apelación frente al "
             "dictamen de la junta regional de calificación.\nAfectada Sofía Sintética Nueve, con cédula 1098765432.")
    sid = registrar(e.kb, [texto])
    assert e.p2.analizar(sid) is not None
    eventos = [x for x in e.auditoria.lista if x.etapa == "p2.verificacion" and x.solicitud_id == sid]
    assert eventos, [x.etapa for x in e.auditoria.lista]
    volcado = " ".join(x.model_dump_json() for x in eventos) + caplog.text
    assert "1098765432" not in volcado and "Sofía" not in volcado and "Sintética Nueve" not in volcado


def test_contenedor_local_usa_simulados_y_fuera_de_local_los_rechaza(tmp_path, monkeypatch):
    local = construir_verificacion(Config(dir_datos=tmp_path, verificacion_externa=True), CacheMemoria())
    assert isinstance(local, VerificacionExterna)
    nube = {"ambiente": "dev", "dir_datos": tmp_path, "verificacion_externa": True, "llave_seudonimo": "x" * 32}
    with pytest.raises(ConfiguracionIncompleta, match="RAD_VERIFICACION_FUENTES"):
        construir_verificacion(Config(**nube), CacheMemoria())
    with pytest.raises(ConfiguracionIncompleta, match="solo se permite en local"):
        construir_verificacion(Config(**nube, verificacion_fuentes_personas=("simulado",),
                                      verificacion_fuentes_empresas=("simulado",)), CacheMemoria())
    with pytest.raises(ConfiguracionIncompleta, match="desconocida"):
        construir_verificacion(Config(**nube, verificacion_fuentes_personas=("otra",),
                                      verificacion_fuentes_empresas=("otra",)), CacheMemoria())
    reales = Config(**nube, verificacion_fuentes_personas=("adres", "registraduria"),
                    verificacion_fuentes_empresas=("datos_abiertos",))
    monkeypatch.delenv("TWOCAPTCHA_API_KEY", raising=False)
    assert isinstance(construir_verificacion(reales, CacheMemoria()), VerificacionExterna)
    from radicacion.adaptadores.registros.adres import RegistroADRES
    monkeypatch.setattr(RegistroADRES, "usa_captcha", True)
    with pytest.raises(ConfiguracionIncompleta, match="TWOCAPTCHA_API_KEY"):
        construir_verificacion(reales, CacheMemoria())
    with pytest.raises(ValueError):
        Config(dir_datos=tmp_path, verificacion_cuando=("siempre",))


def test_contenedor_arma_las_fuentes_reales_en_orden(tmp_path, monkeypatch):
    from radicacion.adaptadores.registros.adres import RegistroADRES
    from radicacion.adaptadores.registros.datos_abiertos import EmpresasDatosAbiertos
    from radicacion.adaptadores.registros.registraduria import VigenciaRegistraduria
    monkeypatch.setenv("TWOCAPTCHA_API_KEY", "clave-sintetica")
    monkeypatch.setenv("DATOS_GOV_CO_APP_TOKEN", "token-sintetico")
    v = construir_verificacion(Config(ambiente="dev", dir_datos=tmp_path, verificacion_externa=True,
                                      llave_seudonimo="x" * 32, verificacion_ip_salida="198.51.100.4",
                                      verificacion_fuentes_personas=("adres", "registraduria"),
                                      verificacion_fuentes_empresas=("datos_abiertos",)), CacheMemoria())
    personas, empresas = v._personas._fuentes, v._empresas._fuentes
    assert [type(f) for f in personas] == [RegistroADRES, VigenciaRegistraduria]
    assert [type(f) for f in empresas] == [EmpresasDatosAbiertos]
    assert personas[1]._cfg.ip_salida == "198.51.100.4" and empresas[0]._cfg.token_aplicacion == "token-sintetico"
    assert "clave-sintetica" not in repr(v.__dict__) and "token-sintetico" not in repr(personas[0].__dict__)
