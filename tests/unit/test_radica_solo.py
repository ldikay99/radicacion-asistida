import pytest
from p2_apoyo import CATALOGO

from radicacion.dominio.modelos import EstadoCampo, ResultadoValidacion, SugerenciaIA, TipoGestion
from radicacion.p2_analisis.confianza import como_desplazamiento, motivos_radicador
from radicacion.p2_analisis.radicador import radicable
from radicacion.p2_analisis.validacion import _Acumulado, Validador
from radicacion.parametros import Parametros, ParametrosFijos


def _ia(tipo, subtipo):
    return SugerenciaIA(tipo_gestion=tipo, subtipo=subtipo, confianza=0.95, justificacion="prueba")


def _motivos(sugerencia, **cambios):
    datos = {"valido": True, "confianza_ajustada": 0.95, "minima": 0.95, **cambios}
    return motivos_radicador(ResultadoValidacion(**datos), sugerencia, Parametros(ParametrosFijos({})))


def test_un_desplazamiento_se_radica_como_otro():
    s = como_desplazamiento(_ia(TipoGestion.NO_CORRESPONDE, "reporte_desplazamiento"))
    assert (s.tipo_gestion, s.subtipo) == (TipoGestion.MEDICINA_LABORAL, "otro") and _motivos(s) == []
    assert radicable(CATALOGO, s.tipo_gestion, s.subtipo, como_otro=s.radica_como_otro)


@pytest.mark.parametrize("tipo,subtipo", [(TipoGestion.NO_CORRESPONDE, "respuesta_automatica"),
                                         (TipoGestion.NO_CORRESPONDE, "reembolso_gastos"),
                                         (TipoGestion.MEDICINA_LABORAL, "otro"), (TipoGestion.TUTELA, "fallo")])
def test_una_respuesta_automatica_y_lo_demas_no_se_radican_solos(tipo, subtipo):
    s = como_desplazamiento(_ia(tipo, subtipo))
    assert s.subtipo == subtipo and _motivos(s)


@pytest.mark.parametrize("campo,advertencia,frena", [
    ("telefono_remitente", "fijo_sin_indicativo", False), ("direccion_afectado", "sin_nomenclatura", False),
    ("tipo_evento", "evento_sin_siniestro_confirmado", False), ("tipo_evento", "varios_valores", True),
    ("correo_remitente", "varios_correos_registrados", True), ("correo_afectado", "x", True),
    ("telefono_remitente", "contacto_de_entidad_no_confirmada", True),
    ("nit_junta", "nit_no_corresponde", True), ("nit_remitente", "nit_no_corresponde_al_remitente", True),
    ("documento_afectado", "x", True), ("nombre_afectado", "x", True)])
def test_solo_frena_lo_grave(campo, advertencia, frena):
    validador = Validador(None, CATALOGO, None)
    acumulado = _Acumulado()
    validador._revision([EstadoCampo(campo=campo, obligatorio=True, valor="v", confianza=0.6,
                                     advertencias=[advertencia])], acumulado)
    assert bool(acumulado.frenos) is frena and acumulado.observaciones
