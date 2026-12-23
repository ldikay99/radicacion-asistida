from __future__ import annotations

from p2_apoyo import CATALOGO, fragmento

from radicacion.dominio.modelos import SugerenciaIA, TipoDocumento, TipoGestion
from radicacion.p2_analisis.contraste import DISCREPANCIA, contrastar, quien_califica
from radicacion.puertos import EjemploClasificacion

FORMULARIO = "1. INFORMACIÓN GENERAL DEL DICTAMEN\nMotivo: primera oportunidad\n2. ENTIDAD CALIFICADORA\nNombre: {}\n"
AVISO = "Señores ARL\nNotificación de calificación de pérdida de capacidad laboral del afiliado."


def _s(subtipo, confianza=1.0, tipo=TipoGestion.MEDICINA_LABORAL, **mas):
    return SugerenciaIA(tipo_gestion=tipo, subtipo=subtipo, confianza=confianza, justificacion="Lo que dijo la IA.", **mas)


def _parecidos(**conteo):
    return [EjemploClasificacion(texto="t", tipo_gestion="medicina_laboral", subtipo=s)
            for s, n in conteo.items() for _ in range(n)]


def _caso(cuerpo, calificadora=None):
    fragmentos = [fragmento("s1", cuerpo)]
    if calificadora:
        fragmentos.append(fragmento("s1", FORMULARIO.format(calificadora), documento="dictamen.pdf", pagina=1,
                                    tipo_doc=TipoDocumento.ANEXO))
    return fragmentos


def test_el_dictamen_que_notifica_una_eps_es_determinacion_de_origen_con_su_evidencia():
    fragmentos = _caso(AVISO, "EPS Ejemplo S.A.")
    r = contrastar(_s("perdida_capacidad_laboral"), fragmentos, [], CATALOGO)
    assert r.subtipo == "determinacion_origen" and r.alternativas == ["perdida_capacidad_laboral"]
    assert r.confianza == 0.6 and DISCREPANCIA in r.discrepancias
    textos = {f.id: f.texto for f in fragmentos}
    assert len(r.evidencias_clasificacion) == 2
    assert all(e.cita in textos[e.fragmento_id] for e in r.evidencias_clasificacion)


def test_si_el_texto_prueba_el_tipo_los_parecidos_no_bajan_la_confianza():
    precedentes = _parecidos(perdida_capacidad_laboral=15)
    r = contrastar(_s("determinacion_origen", 0.9), _caso(AVISO, "AFP Ejemplo"), precedentes, CATALOGO)
    assert (r.subtipo, r.confianza, r.alternativas) == ("determinacion_origen", 0.9, [])


def test_la_prueba_resuelve_el_desacuerdo_entre_los_dos_pedidos():
    s = _s("determinacion_origen", 0.6, discrepancias=[DISCREPANCIA, "correo_afectado"])
    r = contrastar(s, _caso(AVISO, "AFP Ejemplo"), [], CATALOGO, 0.9)
    assert r.confianza == 0.9 and r.discrepancias == ["correo_afectado"]


def test_el_dictamen_de_una_junta_no_es_una_primera_oportunidad():
    fragmentos = _caso("La junta regional de calificación notifica el dictamen.", "Junta Regional de Calificación")
    assert quien_califica(fragmentos).subtipo == "comunicaciones_juntas"
    r = contrastar(_s("comunicaciones_juntas"), fragmentos, _parecidos(controversia=15), CATALOGO)
    assert r.confianza == 1.0


def test_sin_aviso_o_con_una_junta_de_por_medio_no_hay_prueba():
    assert quien_califica(_caso("Adjunto el documento firmado.", "EPS Ejemplo")) is None
    assert quien_califica(_caso(AVISO + "\nSe remite a la Junta Regional de Calificación.", "EPS Ejemplo")) is None
    assert quien_califica(_caso(AVISO)) is None


def test_un_fragmento_sospechoso_no_prueba_nada():
    fragmentos = [f.model_copy(update={"sospechoso": True}) for f in _caso(AVISO, "EPS Ejemplo")]
    assert quien_califica(fragmentos) is None


def test_si_lo_parecido_se_registro_mas_de_otra_forma_quedan_las_dos_opciones():
    r = contrastar(_s("aporte_pruebas"), _caso("Envío documentos."),
                   _parecidos(aporte_pruebas=5, perdida_capacidad_laboral=10), CATALOGO)
    assert r.subtipo == "aporte_pruebas" and r.alternativas == ["perdida_capacidad_laboral"]
    assert r.confianza == 0.6 and DISCREPANCIA in r.discrepancias and "10 de 15" in r.justificacion


def test_la_confianza_no_pasa_de_la_proporcion_de_parecidos_ni_sube_la_de_la_ia():
    parecidos = _parecidos(aporte_pruebas=12, controversia=3)
    r = contrastar(_s("aporte_pruebas"), _caso("Envío documentos."), parecidos, CATALOGO)
    assert r.confianza == 0.8 and r.alternativas == ["controversia"] and not r.discrepancias
    assert contrastar(_s("aporte_pruebas", 0.7), _caso("Envío."), parecidos, CATALOGO).confianza == 0.7
    assert contrastar(_s("aporte_pruebas"), _caso("Envío."), _parecidos(aporte_pruebas=15), CATALOGO).confianza == 1.0


def test_sin_parecidos_suficientes_o_fuera_del_area_no_cambia():
    s = _s("aporte_pruebas")
    assert contrastar(s, _caso("Envío documentos."), _parecidos(controversia=4), CATALOGO) == s
    fuera = _s("reporte_desplazamiento", tipo=TipoGestion.NO_CORRESPONDE)
    assert contrastar(fuera, _caso("Reporte."), _parecidos(comunicaciones_juntas=15), CATALOGO) == fuera
    assert contrastar(None, [], [], CATALOGO) is None
