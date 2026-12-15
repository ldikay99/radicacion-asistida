"""Fuentes concretas de los registros públicos contra servidores falsos (httpx.MockTransport, sin red)."""
from __future__ import annotations

import json
from urllib.parse import parse_qs

import httpx
import pytest

from radicacion.adaptadores.registros import adres, datos_abiertos, registraduria
from radicacion.adaptadores.registros.base import ConfigRegistro
from radicacion.puertos import (
    CANCELADA_POR_MUERTE,
    NO_VIGENTE,
    VIGENTE,
    ResultadoVerificacion,
)

REG, NO_REG, NO_DISP = (ResultadoVerificacion.REGISTRADA, ResultadoVerificacion.NO_REGISTRADA,
                        ResultadoVerificacion.NO_DISPONIBLE)
NUMERO = "1012345678"
TOKEN_DETALLE = "Qk1Sa2xBc3ludGV0aWNv/x+Z=="

FORMULARIO_ADRES = """<html><head><script>
async function getRecaptchaToken() { const token = await grecaptcha.enterprise.execute(
    '6LdjqjksAAAAAAduGUnDTl7-kSoeSDI7S-vAazXp', { action: 'LOGIN' }); }</script></head><body>
<form name="afiliado" method="post" action="./ConsultarAfiliadoWeb_2.aspx" id="afiliado">
<input type="hidden" name="RadScriptManager1_TSM" id="RadScriptManager1_TSM" value="" />
<input type="hidden" name="__EVENTTARGET" id="__EVENTTARGET" value="" />
<input type="hidden" name="__EVENTARGUMENT" id="__EVENTARGUMENT" value="" />
<input type="hidden" name="__LASTFOCUS" id="__LASTFOCUS" value="" />
<input type="hidden" name="__VIEWSTATE" id="__VIEWSTATE" value="vs-sintetico" />
<input type="hidden" name="__VIEWSTATEGENERATOR" id="__VIEWSTATEGENERATOR" value="6E080EAE" />
<input type="hidden" name="__EVENTVALIDATION" id="__EVENTVALIDATION" value="ev-sintetico" />
<div id="formulario"><span id="lbTipoDoc">Tipo Documento:</span>
<select name="tipoDoc" id="tipoDoc"><option selected="selected" value="CC">Cedula de Ciudadanía</option></select>
<span id="lbNumDoc">Número:</span><input name="txtNumDoc" type="text" id="txtNumDoc" />
<span id="RegularExpressionValidator1" style="display:none;">Número de Identificación No Válida.</span>
<span id="RequiredFieldValidator1" style="display:none;">El campo Número de Identificación es requerido</span>
<span id="Error" style="color:Red;font-weight:bold;"></span>
<input type="hidden" name="recaptchaToken" id="recaptchaToken" />
<input type="submit" name="btnConsultar" value="Consultar" id="btnConsultar" /></div>
</form></body></html>"""
CON_VENTANA = FORMULARIO_ADRES.replace("</body>", f"""<script type='text/javascript'>window.open('RespuestaConsulta.aspx?\
tokenId={TOKEN_DETALLE}','menubar=yes,scrollbars=1,resizable=1');</script></body>""")
_PIE = f"""<form name="form1" method="post" action="./RespuestaConsulta.aspx?tokenId={TOKEN_DETALLE}" id="form1">
<input type="hidden" name="__VIEWSTATE" id="__VIEWSTATE" value="vs-detalle" />
<div id="divInfo"><p class="titleRespuesta">ADMINISTRADORA DE LOS RECURSOS DEL SISTEMA GENERAL DE SEGURIDAD SOCIAL
EN SALUD - ADRES</p><p class="subtitulo3"><strong>Resultados de la consulta</strong></p>
<p>Información Básica del Afiliado :</p><div class="center"><div>{{basica}}</div></div>
<p>Datos de afiliación :</p><div>{{afiliacion}}</div>
<table class="tabla_limpia"><tr><td><span id="lblFecha">Fecha de Impresión:</span></td>
<td><span id="lblProceso">01/12/2026 10:00:00</span></td><td><span id="lblOrigen">Estación de origen:</span></td>
<td><span id="lblEstacion">203.0.113.10</span></td></tr></table>{{panel}}
<p class="pie">La fecha de 31/12/2999 determina que el afiliado se encuentra vinculado con la entidad.</p>
</div></form>"""


def detalle_encontrado(numero=NUMERO, tipo="CC", nombres="LAURA", apellidos="SINTÉTICA UNO") -> str:
    basica = f"""<table cellspacing="0" rules="all" border="1" id="GridViewBasica">
<tr class="DataGrid_Header"><th scope="col">COLUMNAS</th><th scope="col">DATOS</th></tr>
<tr class="DataGrid_Item"><td>TIPO DE IDENTIFICACIÓN</td><td>{tipo}</td></tr>
<tr class="DataGrid_AlternatingItem"><td>NÚMERO DE IDENTIFICACION</td><td>{numero}</td></tr>
<tr class="DataGrid_Item"><td>NOMBRES</td><td>{nombres}</td></tr>
<tr class="DataGrid_AlternatingItem"><td>APELLIDOS</td><td>{apellidos}</td></tr>
<tr class="DataGrid_Item"><td>FECHA DE NACIMIENTO</td><td>**/**/**</td></tr>
<tr class="DataGrid_AlternatingItem"><td>DEPARTAMENTO</td><td>BOGOTA D.C.</td></tr>
<tr class="DataGrid_Item"><td>MUNICIPIO</td><td>BOGOTA D.C.</td></tr></table>"""
    afiliacion = """<table id="GridViewAfiliacion"><tr class="DataGrid_Header"><th>ESTADO</th><th>ENTIDAD</th>
<th>REGIMEN</th><th>FECHA DE AFILIACIÓN EFECTIVA</th><th>FECHA DE FINALIZACIÓN DE AFILIACIÓN</th>
<th>TIPO DE AFILIADO</th></tr><tr class="DataGrid_Item"><td>ACTIVO</td><td>EPS SINTETICA</td><td>CONTRIBUTIVO</td>
<td>01/01/2020</td><td>31/12/2999</td><td>COTIZANTE</td></tr></table>"""
    return _PIE.replace("{basica}", basica).replace("{afiliacion}", afiliacion).replace("{panel}", "")


DETALLE_ENCONTRADO = detalle_encontrado()
DETALLE_NO_ENCONTRADO = _PIE.replace("{basica}", "").replace("{afiliacion}", "").replace(
    "{panel}", f"""<div id="PanelNoAfiliado" class="title"><img src="../Images/imagen_consulta_bdua.png" /><br />
<span id="lblError" class="error">El afiliado con número de documento {NUMERO} no se encuentra en BDUA</span></div>""")
ERROR_VALIDACION = FORMULARIO_ADRES.replace('<span id="Error" style="color:Red;font-weight:bold;"></span>',
                                            '<span id="Error">Número de Documento no Valido</span>')
CORTINA = "<html><body><h2>Estamos en proceso de actualización</h2></body></html>"


class ADRESFalsa:
    """GET del formulario con cookie; postback que exige cookie y ocultos; detalle con la misma sesión."""

    def __init__(self, respuesta=CON_VENTANA, detalle=DETALLE_ENCONTRADO, formulario=FORMULARIO_ADRES) -> None:
        self.respuesta, self.detalle, self.formulario = respuesta, detalle, formulario
        self.solicitudes: list[httpx.Request] = []
        self.postbacks: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.solicitudes.append(request)
        html = {"content-type": "text/html; charset=utf-8"}
        if request.url.path.endswith("CortinaWeb.aspx"):
            return httpx.Response(200, text=CORTINA, headers=html)
        if request.url.path.endswith("RespuestaConsulta.aspx"):
            assert "sesion=adres" in request.headers.get("cookie", "")
            assert request.url.query.decode() == f"tokenId={TOKEN_DETALLE}"
            return httpx.Response(200, text=self.detalle, headers=html)
        if request.method == "GET":
            if self.formulario is None:
                return httpx.Response(302, headers={"location": "/BDUA_Internet/Pages/CortinaWeb.aspx"})
            return httpx.Response(200, text=self.formulario,
                                  headers={**html, "set-cookie": "cookiesession1=sesion=adres; Path=/; Secure"})
        campos = {k: v[0] for k, v in parse_qs(request.content.decode(), keep_blank_values=True).items()}
        self.postbacks.append(campos)
        if "sesion=adres" not in request.headers.get("cookie", "") or campos.get("__VIEWSTATE") != "vs-sintetico":
            return httpx.Response(500, text="<html><body>Server Error</body></html>", headers=html)
        return httpx.Response(200, text=self.respuesta, headers=html)


def fuente_adres(servidor) -> adres.RegistroADRES:
    return adres.RegistroADRES(ConfigRegistro(), None, None, httpx.MockTransport(servidor))


def test_adres_flujo_completo_sin_captcha_y_con_detalle(caplog):
    servidor = ADRESFalsa()
    r = fuente_adres(servidor).consultar("CC", NUMERO)
    assert (r.resultado, r.tipo, r.nombres, r.apellidos, r.fuente) == (REG, "CC", "LAURA", "SINTÉTICA UNO", "adres")
    hosts = [(s.method, s.url.host, s.url.path.rsplit("/", 1)[-1]) for s in servidor.solicitudes]
    assert hosts == [("GET", "aplicaciones2.adres.gov.co", "ConsultarAfiliadoWeb_2.aspx"),
                     ("POST", "aplicaciones2.adres.gov.co", "ConsultarAfiliadoWeb_2.aspx"),
                     ("GET", "aplicaciones2.adres.gov.co", "RespuestaConsulta.aspx")]
    postback = servidor.postbacks[0]
    assert (postback["__EVENTTARGET"], postback["tipoDoc"], postback["txtNumDoc"], postback["recaptchaToken"]) == \
        ("btnConsultar", "CC", NUMERO, "")
    assert postback["__EVENTVALIDATION"] == "ev-sintetico" and "btnConsultar" not in postback
    assert NUMERO not in caplog.text and "LAURA" not in caplog.text and TOKEN_DETALLE not in caplog.text


def test_adres_no_lee_mas_que_tipo_numero_nombres_y_apellidos():
    r = fuente_adres(ADRESFalsa(detalle=detalle_encontrado(tipo="TI"))).consultar("TI", NUMERO)
    assert (r.resultado, r.tipo, r.nombre) == (REG, "TI", "LAURA SINTÉTICA UNO")
    assert not hasattr(r, "fecha_nacimiento") and "BOGOTA" not in repr(r) and "EPS" not in repr(r)


def test_adres_toma_el_tipo_que_muestra_el_registro():
    r = fuente_adres(ADRESFalsa(detalle=detalle_encontrado(tipo="CE"))).consultar("CC", NUMERO)
    assert (r.resultado, r.tipo) == (REG, "CE")
    r = fuente_adres(ADRESFalsa(detalle=detalle_encontrado(tipo="NU"))).consultar("CC", NUMERO)
    assert (r.resultado, r.tipo) == (REG, "CC")


def test_adres_no_encontrado():
    assert fuente_adres(ADRESFalsa(detalle=DETALLE_NO_ENCONTRADO)).consultar("CC", NUMERO).resultado == NO_REG


def test_adres_con_otro_numero_en_el_detalle_no_toma_la_identidad():
    servidor = ADRESFalsa(detalle=detalle_encontrado(numero="1012345679"))
    assert fuente_adres(servidor).consultar("CC", NUMERO).resultado == NO_DISP
    servidor = ADRESFalsa(detalle=detalle_encontrado(numero="001.012.345.678"))
    assert fuente_adres(servidor).consultar("CC", NUMERO).resultado == REG


@pytest.mark.parametrize("servidor", [
    ADRESFalsa(respuesta=ERROR_VALIDACION),
    ADRESFalsa(formulario=None),
    ADRESFalsa(formulario=CORTINA),
    ADRESFalsa(respuesta="<html><body><p>Página inesperada</p></body></html>"),
    ADRESFalsa(respuesta=FORMULARIO_ADRES),
    ADRESFalsa(detalle=detalle_encontrado(nombres="&lt;script&gt;", apellidos="")),
    ADRESFalsa(detalle=CON_VENTANA),
])
def test_adres_sin_respuesta_utilizable_es_no_disponible(servidor):
    assert fuente_adres(servidor).consultar("CC", NUMERO).resultado == NO_DISP


def test_adres_tipos_y_concurrencia():
    f = fuente_adres(ADRESFalsa())
    assert f.admite("CC") and f.admite("PT") and f.admite("RC") and not f.admite("NIT") and not f.admite("NG")
    assert not f.usa_captcha and f.concurrencia == 2


@pytest.mark.parametrize("pagina, estado", [
    (DETALLE_ENCONTRADO, adres.ENCONTRADA),
    (CON_VENTANA, adres.DETALLE),
    (DETALLE_NO_ENCONTRADO, adres.NO_ENCONTRADA),
    (ERROR_VALIDACION, adres.VALIDACION),
    (FORMULARIO_ADRES, adres.NO_RECONOCIDA),
    ("<html><body><table><tr><td>NOMBRES</td><td>LAURA</td></tr></table></body></html>", adres.NO_RECONOCIDA),
    ("<html><body><p>El afiliado no se encuentra en BDUA</p></body></html>", adres.NO_RECONOCIDA),
])
def test_adres_interpretar(pagina, estado):
    lectura = adres.interpretar(pagina)
    assert lectura.estado == estado
    if estado == adres.DETALLE:
        assert lectura.detalle == ("https://aplicaciones2.adres.gov.co/BDUA_Internet/Pages/"
                                   f"RespuestaConsulta.aspx?tokenId={TOKEN_DETALLE}")
    if estado == adres.ENCONTRADA:
        assert (lectura.tipo, lectura.nombres, lectura.apellidos) == ("CC", "LAURA", "SINTÉTICA UNO")


class RegistraduriaFalsa:
    def __init__(self, respuesta=None, estado=200) -> None:
        self.respuesta = respuesta if respuesta is not None else {"codigo": 200, "vigencia": "Vigente (Vivo)",
                                                                   "fecha": "01/12/2026"}
        self.estado = estado
        self.cuerpos: list[dict] = []
        self.ip_pedidas = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.ipify.org":
            self.ip_pedidas += 1
            return httpx.Response(200, json={"ip": "203.0.113.7"})
        assert request.url.port == 8443 and request.headers["origin"] == registraduria.ORIGEN
        self.cuerpos.append(json.loads(request.content))
        if isinstance(self.respuesta, str):
            return httpx.Response(self.estado, text=self.respuesta)
        return httpx.Response(self.estado, json=self.respuesta)


def fuente_registraduria(servidor, **cfg) -> registraduria.VigenciaRegistraduria:
    return registraduria.VigenciaRegistraduria(ConfigRegistro(**cfg), None, None, httpx.MockTransport(servidor))


def test_registraduria_existe_sin_nombres_y_pide_la_ip_una_vez():
    servidor = RegistraduriaFalsa()
    f = fuente_registraduria(servidor)
    for _ in range(3):
        r = f.consultar("CC", NUMERO)
        assert (r.resultado, r.tipo, r.nombre, r.vigencia, r.fuente) == (REG, "CC", None, VIGENTE, "registraduria")
    assert servidor.ip_pedidas == 1
    assert servidor.cuerpos[0] == {"nuip": int(NUMERO), "ip": "203.0.113.7"}


def test_registraduria_usa_la_ip_configurada():
    servidor = RegistraduriaFalsa()
    fuente_registraduria(servidor, ip_salida="198.51.100.4").consultar("CC", NUMERO)
    assert servidor.ip_pedidas == 0 and servidor.cuerpos[0]["ip"] == "198.51.100.4"


@pytest.mark.parametrize("texto, codigo", [("Cancelada por Muerte", CANCELADA_POR_MUERTE), ("Vigente (Vivo)", VIGENTE),
                                           ("Cancelada por Doble Cedulación", NO_VIGENTE)])
def test_registraduria_vigencia(texto, codigo):
    servidor = RegistraduriaFalsa({"codigo": 200, "vigencia": texto, "fecha": "01/12/2026"})
    assert fuente_registraduria(servidor).consultar("CC", NUMERO).vigencia == codigo


def test_registraduria_codigo_cero_no_existe_y_solo_admite_cc():
    f = fuente_registraduria(RegistraduriaFalsa({"codigo": 0, "vigencia": "Cedula no Existe", "fecha": "01/12/2026"}))
    assert f.consultar("CC", NUMERO).resultado == NO_REG
    assert f.consultar("CC", "12345678901").resultado == NO_REG
    assert not f.admite("TI") and f.consultar("TI", NUMERO).resultado == NO_DISP


@pytest.mark.parametrize("respuesta, estado", [("<html>no es json</html>", 200), ({"error": "x"}, 200),
                                               ({"codigo": "200"}, 200), ({"codigo": 200}, 200),
                                               ({"codigo": 1, "vigencia": "Sin datos para consultar"}, 200),
                                               ({"codigo": 500, "vigencia": "Error"}, 200),
                                               ({"codigo": 200, "vigencia": "Vigente"}, 503)])
def test_registraduria_respuesta_inesperada_es_no_disponible(respuesta, estado):
    assert fuente_registraduria(RegistraduriaFalsa(respuesta, estado)).consultar("CC", NUMERO).resultado == NO_DISP


class DatosAbiertosFalso:
    def __init__(self, filas=None, estado=200) -> None:
        self.filas = filas if filas is not None else []
        self.estado = estado
        self.solicitudes: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.solicitudes.append(request)
        if isinstance(self.filas, str):
            return httpx.Response(self.estado, text=self.filas)
        return httpx.Response(self.estado, json=self.filas)


def fuente_datos(servidor, **cfg) -> datos_abiertos.EmpresasDatosAbiertos:
    return datos_abiertos.EmpresasDatosAbiertos(ConfigRegistro(**cfg), None, None, httpx.MockTransport(servidor))


def test_datos_abiertos_prefiere_la_matricula_activa_y_envia_el_token():
    servidor = DatosAbiertosFalso([
        {"razon_social": "EMPRESA SINTETICA A EN LIQUIDACION", "estado_matricula": "CANCELADA",
         "nit": "860069804", "fecha_cancelacion": "2020-01-01T00:00:00.000"},
        {"razon_social": "EMPRESA SINTETICA A S.A.S.", "estado_matricula": "ACTIVA",
         "nit": "860069804", "organizacion_juridica": "SOCIEDAD POR ACCIONES SIMPLIFICADA"}])
    r = fuente_datos(servidor, token_aplicacion="app-token-sintetico").consultar("860069804")
    assert (r.resultado, r.razon_social, r.estado, r.fuente) == (REG, "EMPRESA SINTETICA A S.A.S.", "activa",
                                                                 "datos_abiertos")
    pedido = servidor.solicitudes[0]
    assert pedido.url.host == "www.datos.gov.co" and pedido.url.path == "/resource/c82u-588k.json"
    assert pedido.url.params["nit"] == "860069804"
    assert pedido.headers["x-app-token"] == "app-token-sintetico"


def test_datos_abiertos_sin_activa_toma_la_primera_y_sin_token_no_lo_envia():
    servidor = DatosAbiertosFalso([{"razon_social": "EMPLEADOR SINTETICO D LTDA", "estado_matricula": "CANCELADA"}])
    r = fuente_datos(servidor).consultar("901234561")
    assert (r.resultado, r.estado) == (REG, "cancelada") and "x-app-token" not in servidor.solicitudes[0].headers


@pytest.mark.parametrize("estados, elegido, estado", [
    (["MATRÍCULA CANCELADA POR TRASLADO DE DOMICILIO", "MATRÍCULA NUEVA, CONSTITUCIÓN POR TRASLADO"], 1, "activa"),
    (["CANCELADA", "NO ASIGNADO"], 1, None),
    (["SIN ESTADO", "ACTIVA"], 1, "activa"),
    (["CANCELADA", "INACTIVA"], 1, "inactiva"),
])
def test_datos_abiertos_varias_matriculas(estados, elegido, estado):
    filas = [{"razon_social": f"EMPRESA SINTETICA {i} S.A.S.", "estado_matricula": e, "nit": "901234561"}
             for i, e in enumerate(estados)]
    r = fuente_datos(DatosAbiertosFalso(filas)).consultar("901234561")
    assert (r.resultado, r.razon_social, r.estado) == (REG, f"EMPRESA SINTETICA {elegido} S.A.S.", estado)


def test_datos_abiertos_no_encontrado_va_a_revision_no_a_rechazo():
    assert fuente_datos(DatosAbiertosFalso([])).consultar("899999999").resultado == NO_REG


@pytest.mark.parametrize("filas, estado", [([], 429), ({"code": "x", "message": "y"}, 400), ("no json", 200),
                                           ({"no": "lista"}, 200), ([{"razon_social": "<script>"}], 200)])
def test_datos_abiertos_errores_son_no_disponible(filas, estado):
    assert fuente_datos(DatosAbiertosFalso(filas, estado)).consultar("860069804").resultado == NO_DISP
