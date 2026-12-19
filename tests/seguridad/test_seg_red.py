from __future__ import annotations

import ast
import socket
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest

from radicacion.adaptadores.fuente_graph import ConfigGraph, FuenteGraph
from radicacion.adaptadores.registros.adres import RegistroADRES
from radicacion.adaptadores.registros.base import ConfigRegistro
from radicacion.adaptadores.registros.datos_abiertos import EmpresasDatosAbiertos
from radicacion.adaptadores.registros.registraduria import VigenciaRegistraduria
from radicacion.adaptadores.sgdea_cliente import ClienteSGDEA, ConfigSGDEA, ErrorSGDEA
from radicacion.config import Config
from radicacion.p1_recepcion.formatos import firmas
from radicacion.puertos import MensajeEntrada, ResultadoVerificacion
from radicacion.seguridad.urls import ip_publica

RAIZ = Path(__file__).resolve().parents[2]
PUBLICA = "93.184.216.34"
_RED = {"httpx", "requests", "urllib.request", "urllib3", "http.client", "socket", "smtplib", "ftplib", "aiohttp",
        "grpc", "websocket", "websockets", "pycurl", "telnetlib", "poplib", "imaplib", "xmlrpc.client"}


class Red:
    def __init__(self) -> None:
        self.peticiones: list[httpx.Request] = []
        self.ips = [PUBLICA]
        self.resueltos: list[str] = []
        self.respuesta = lambda _req: httpx.Response(200, content=b"respuesta")

    def __call__(self, peticion: httpx.Request) -> httpx.Response:
        self.peticiones.append(peticion)
        return self.respuesta(peticion)

    def resolver(self, nombre, puerto, *_, **__):
        self.resueltos.append(nombre)
        return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, puerto))
                for ip in self.ips]


@pytest.fixture
def red(monkeypatch) -> Red:
    red = Red()
    cliente = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **k: cliente(transport=httpx.MockTransport(red), **k))
    monkeypatch.setattr(socket, "getaddrinfo", red.resolver)
    return red


@pytest.mark.parametrize("ips", [
    ["127.0.0.1"], ["169.254.169.254"], ["10.0.0.5"], ["172.16.3.4"], ["192.168.1.1"], ["100.64.0.1"], ["0.0.0.0"],
    ["::1"], ["fe80::1"], ["fd00:ec2::254"], ["::ffff:169.254.169.254"], ["64:ff9b::a9fe:a9fe"], ["224.0.0.1"],
    [PUBLICA, "10.0.0.5"], ["10.0.0.5", PUBLICA], [],
])
def test_la_revocacion_no_consulta_un_nombre_que_resuelve_a_una_direccion_interna(red, ips):
    red.ips = ips
    assert firmas._descargar("http://ocsp.autoridad.ejemplo/estado", 5.0, b"consulta") is None
    assert firmas._descargar("https://crl.autoridad.ejemplo/lista.crl", 5.0) is None
    assert red.peticiones == [] and red.resueltos == ["ocsp.autoridad.ejemplo", "crl.autoridad.ejemplo"]


@pytest.mark.parametrize("url", [
    "http://169.254.169.254/computeMetadata/v1/instance/service-accounts/default/token",
    "http://metadata.google.internal/computeMetadata/v1/", "http://127.0.0.1:8080/", "http://localhost/",
    "http://[::1]/", "http://10.1.2.3/crl", "http://2130706433/", "http://0x7f.0.0.1/", "http://[fd00::1]:8443/x",
])
def test_la_revocacion_no_consulta_direcciones_internas_escritas_en_el_certificado(monkeypatch, url):
    peticiones: list[httpx.Request] = []
    cliente = httpx.Client

    def servidor(peticion: httpx.Request) -> httpx.Response:
        peticiones.append(peticion)
        return httpx.Response(200, content=b"x")

    monkeypatch.setattr(httpx, "Client", lambda **k: cliente(transport=httpx.MockTransport(servidor), **k))
    internas = {"metadata.google.internal": "169.254.169.254", "localhost": "127.0.0.1"}
    resolver = socket.getaddrinfo
    monkeypatch.setattr(socket, "getaddrinfo", lambda nombre, puerto, *a, **k: (
        [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (internas[nombre], puerto))] if nombre in internas
        else resolver(nombre, puerto, *a, **{**k, "flags": socket.AI_NUMERICHOST})))
    assert firmas._descargar(url, 5.0) is None and peticiones == []


@pytest.mark.parametrize("url", [
    "file:///etc/passwd", "ftp://crl.autoridad.ejemplo/lista.crl", "gopher://crl.autoridad.ejemplo/", "ldap://x/y",
    "http://usuario:clave@crl.autoridad.ejemplo/lista.crl", "https://token@crl.autoridad.ejemplo/", "http:///lista",
    "http://crl.autoridad.ejemplo:99999/", "//crl.autoridad.ejemplo/lista.crl", "",
])
def test_la_revocacion_solo_admite_http_y_https_sin_credenciales(red, url):
    assert firmas._descargar(url, 5.0) is None and red.peticiones == []


def test_la_revocacion_se_conecta_a_la_direccion_que_valido(red):
    assert firmas._descargar("http://ocsp.autoridad.ejemplo:8080/estado?x=1", 5.0, b"consulta") == b"respuesta"
    assert firmas._descargar("https://crl.autoridad.ejemplo/lista.crl", 5.0) == b"respuesta"
    ocsp, crl = red.peticiones
    assert (ocsp.method, str(ocsp.url)) == ("POST", f"http://{PUBLICA}:8080/estado?x=1")
    assert ocsp.headers["host"] == "ocsp.autoridad.ejemplo:8080" and ocsp.content == b"consulta"
    assert ocsp.headers["content-type"] == "application/ocsp-request"
    assert (crl.method, str(crl.url)) == ("GET", f"https://{PUBLICA}/lista.crl")
    assert crl.headers["host"] == "crl.autoridad.ejemplo"
    assert crl.extensions["sni_hostname"] == "crl.autoridad.ejemplo"
    assert red.resueltos == ["ocsp.autoridad.ejemplo", "crl.autoridad.ejemplo"]


def test_la_revocacion_no_sigue_redirecciones_ni_acepta_respuestas_enormes(red):
    red.respuesta = lambda _req: httpx.Response(302, headers={"Location": "http://169.254.169.254/"})
    assert firmas._descargar("http://crl.autoridad.ejemplo/lista.crl", 5.0) is None and len(red.peticiones) == 1
    red.respuesta = lambda _req: httpx.Response(200, content=b"x" * (firmas.MAX_DESCARGA + 1))
    assert firmas._descargar("http://crl.autoridad.ejemplo/lista.crl", 5.0) is None
    assert firmas._descargar("http://crl.autoridad.ejemplo/lista.crl", 0.0) is None and len(red.peticiones) == 2


def test_la_revocacion_corta_una_respuesta_que_llega_a_cuentagotas(red, monkeypatch):
    reloj = [1000.0]

    class Cuentagotas(httpx.SyncByteStream):
        def __iter__(self):
            for _ in range(6):
                reloj[0] += 4.0
                yield b"x" * 8

    monkeypatch.setattr(firmas.time, "monotonic", lambda: reloj[0])
    red.respuesta = lambda _req: httpx.Response(200, stream=Cuentagotas())
    assert firmas._descargar("http://crl.autoridad.ejemplo/lista.crl", 10.0) is None
    assert reloj[0] == 1012.0


@pytest.mark.parametrize("ip, esperado", [
    ("64:ff9b::a9fe:a9fe", False), ("64:ff9b::7f00:1", False), ("64:ff9b::a00:1", False), ("64:ff9b::808:808", True),
    ("2002:a9fe:a9fe::1", False), ("::ffff:10.0.0.1", False), ("::ffff:8.8.8.8", True), ("8.8.8.8", True),
    ("2607:f8b0:4005:80a::200e", True), ("fe80::1%eth0", False), ("169.254.169.254", False),
])
def test_direcciones_de_transicion_a_ipv4_se_juzgan_por_la_ipv4_que_llevan(ip, esperado):
    assert ip_publica(ip) is esperado


def _graph(paginas: dict[str, dict]) -> tuple[FuenteGraph, list[httpx.Request]]:
    peticiones: list[httpx.Request] = []

    def servidor(peticion: httpx.Request) -> httpx.Response:
        peticiones.append(peticion)
        if "oauth2/v2.0/token" in peticion.url.path:
            return httpx.Response(200, json={"access_token": "ficha-secreta", "expires_in": 3600})
        return httpx.Response(200, json=paginas.get(str(peticion.url), {"value": []}))

    fuente = FuenteGraph(ConfigGraph("inquilino", "aplicacion", "secreto", "buzon@ejemplo.co"),
                         httpx.Client(transport=httpx.MockTransport(servidor)), dormir=lambda _s: None)
    return fuente, peticiones


@pytest.mark.parametrize("siguiente", [
    "https://atacante.ejemplo/v1.0/users/buzon@ejemplo.co/messages",
    "https://graph.microsoft.com.atacante.ejemplo/v1.0/users/x",
    "https://graph.microsoft.com@atacante.ejemplo/v1.0/users/x",
    "https://graph.microsoft.com/v1.0@atacante.ejemplo/users/x",
    "https://graph.microsoft.com:8443/v1.0/users/x",
])
def test_graph_no_envia_la_ficha_a_una_pagina_siguiente_de_otro_origen(siguiente):
    fuente, peticiones = _graph({})
    primera = "https://graph.microsoft.com/v1.0" + fuente._url_listado()
    fuente, peticiones = _graph({str(httpx.URL(primera)): {"value": [], "@odata.nextLink": siguiente}})
    with pytest.raises(ValueError, match="no es la suya"):
        list(fuente.pendientes())
    assert [p.url.host for p in peticiones] == ["login.microsoftonline.com", "graph.microsoft.com"]


def test_graph_sigue_la_pagina_siguiente_de_su_propio_origen():
    fuente, _ = _graph({})
    primera = str(httpx.URL("https://graph.microsoft.com/v1.0" + fuente._url_listado()))
    segunda = "https://graph.microsoft.com/v1.0/users/buzon@ejemplo.co/mailFolders/inbox/messages?$skip=50"
    fuente, peticiones = _graph({primera: {"value": [], "@odata.nextLink": segunda}})
    assert list(fuente.pendientes()) == []
    assert [str(p.url) for p in peticiones[1:]] == [primera, str(httpx.URL(segunda))]


def test_un_identificador_de_mensaje_hostil_no_cambia_el_destino_en_graph():
    fuente, peticiones = _graph({})
    hostil = "AAA/../../../users/otro@ejemplo.co/messages?$select=body#x"
    fuente.descargar(MensajeEntrada(id_externo=f"graph:{hostil}"))
    pedido = peticiones[-1].url
    assert pedido.host == "graph.microsoft.com" and pedido.query == b""
    assert pedido.raw_path == (b"/v1.0/users/buzon@ejemplo.co/messages/"
                               b"AAA%2F..%2F..%2F..%2Fusers%2Fotro%40ejemplo.co%2Fmessages%3F%24select%3Dbody%23x/$value")


def _sgdea(peticiones: list[httpx.Request]) -> ClienteSGDEA:
    def servidor(peticion: httpx.Request) -> httpx.Response:
        peticiones.append(peticion)
        if peticion.url.path.endswith("/token"):
            return httpx.Response(200, json={"access_token": "ficha", "expires_in": 3600})
        return httpx.Response(200, json=[])

    cfg = ConfigSGDEA(url="https://sgdea.ejemplo.test/api", token_url="https://sso.ejemplo.test/token",
                      client_id="radicacion", client_secret="secreto")
    return ClienteSGDEA(cfg, http=httpx.Client(transport=httpx.MockTransport(servidor)))


@pytest.mark.parametrize("valor", ["..", "."])
def test_un_valor_de_solo_puntos_no_entra_en_una_ruta_de_sgdea(valor):
    peticiones: list[httpx.Request] = []
    cliente = _sgdea(peticiones)
    with pytest.raises(ErrorSGDEA):
        cliente.url("api", "/radicados/{id}/documentos", id=valor)
    with pytest.raises(ErrorSGDEA):
        cliente.documentos_radicado(valor)
    assert peticiones == []


def test_un_valor_hostil_queda_como_un_solo_segmento_en_la_ruta_de_sgdea():
    peticiones: list[httpx.Request] = []
    cliente = _sgdea(peticiones)
    url = cliente.url("api", "/radicados/{id}/documentos?desde={desde}", id="../../admin?x=1#y", desde="a&b=c")
    assert url == "https://sgdea.ejemplo.test/api/radicados/..%2F..%2Fadmin%3Fx%3D1%23y/documentos?desde=a%26b%3Dc"
    cliente.solicitar("GET", url, operacion="prueba")
    pedido = peticiones[-1].url
    assert pedido.host == "sgdea.ejemplo.test" and pedido.raw_path.startswith(b"/api/radicados/..%2F..%2Fadmin")
    assert parse_qs(pedido.query.decode()) == {"desde": ["a&b=c"]}


@pytest.mark.parametrize("campo, url", [
    ("url", "http://sgdea.ejemplo.test/api"), ("token_url", "http://sso.ejemplo.test/token"),
    ("url", "https://usuario:clave@sgdea.ejemplo.test/api"), ("url_personas", "ftp://sgdea.ejemplo.test/personas"),
    ("url_empresas", "https:///empresas"), ("url", "sgdea.ejemplo.test/api"), ("token_url", "file:///etc/passwd"),
])
def test_sgdea_no_arranca_con_una_direccion_insegura(campo, url):
    valores = {"url": "https://sgdea.ejemplo.test/api", "token_url": "https://sso.ejemplo.test/token",
               "client_id": "radicacion", "client_secret": "secreto", campo: url}
    with pytest.raises(ValueError, match="https"):
        ConfigSGDEA(**valores)


@pytest.mark.parametrize("variable, valor", [
    ("documentai_region", "us.atacante.ejemplo/#"), ("documentai_region", "us@atacante.ejemplo"),
    ("region_gcp", "us-east1/../x"), ("region_gcp", "atacante.ejemplo:443/"), ("graph_tenant_id", "inquilino/../otro"),
    ("graph_tenant_id", "inquilino?x=1"), ("graph_tenant_id", ""), ("region_gcp", "us east1"),
])
def test_un_valor_de_configuracion_no_cambia_el_host_ni_la_ruta_de_una_llamada(variable, valor):
    with pytest.raises(ValueError, match="letras, dígitos, puntos y guiones"):
        Config(_env_file=None, **{variable: valor})


def test_los_valores_normales_de_region_e_inquilino_se_aceptan():
    cfg = Config(_env_file=None, region_gcp="global", documentai_region="us",
                 graph_tenant_id="00000000-0000-0000-0000-000000000000")
    assert (cfg.region_gcp, cfg.documentai_region) == ("global", "us")
    assert Config(_env_file=None, graph_tenant_id="entidad.onmicrosoft.com", region_gcp="us-east1").graph_tenant_id


def test_la_carga_firmada_no_lleva_la_ficha_y_exige_https():
    peticiones: list[httpx.Request] = []
    cliente = _sgdea(peticiones)
    assert cliente.subir_firmado("https://almacen.ejemplo.test/objeto?firma=abc", b"%PDF", "application/pdf") == 200
    assert "authorization" not in peticiones[-1].headers
    with pytest.raises(ErrorSGDEA):
        cliente.subir_firmado("http://almacen.ejemplo.test/objeto", b"%PDF", "application/pdf")
    assert len(peticiones) == 1


def test_un_numero_de_documento_hostil_no_cambia_el_destino_de_un_registro_publico():
    peticiones: list[httpx.Request] = []
    formulario = ('<html><body><form><input type="hidden" name="__VIEWSTATE" value="v">'
                  '<input type="hidden" name="__EVENTVALIDATION" value="e"></form></body></html>')
    sin_afiliado = '<html><body><div id="PanelNoAfiliado">No se encuentra en la base de datos</div></body></html>'

    def servidor(peticion: httpx.Request) -> httpx.Response:
        peticiones.append(peticion)
        if peticion.url.host == "www.datos.gov.co":
            return httpx.Response(200, json=[])
        pagina = formulario if peticion.method == "GET" else sin_afiliado
        return httpx.Response(200, text=pagina, headers={"content-type": "text/html"})

    hostil = "900123456&$select=*&$limit=99999#x/../../y?z=@otro.ejemplo"
    transporte = httpx.MockTransport(servidor)
    empresa = EmpresasDatosAbiertos(ConfigRegistro(), transporte=transporte).consultar(hostil)
    persona = RegistroADRES(ConfigRegistro(), transporte=transporte).consultar("CC", hostil)
    cedula = VigenciaRegistraduria(ConfigRegistro(ip_salida="203.0.113.7"), transporte=transporte).consultar("CC", hostil)
    otro_tipo = RegistroADRES(ConfigRegistro(), transporte=transporte).consultar("CC&x=1", "1012345678")
    assert {empresa.resultado, persona.resultado, cedula.resultado} == {ResultadoVerificacion.NO_REGISTRADA}
    assert otro_tipo.resultado == ResultadoVerificacion.NO_DISPONIBLE
    abiertos, adres_formulario, adres_consulta = peticiones
    assert (abiertos.url.host, abiertos.url.path) == ("www.datos.gov.co", "/resource/c82u-588k.json")
    assert abiertos.url.params["nit"] == hostil and abiertos.url.params["$limit"] == "50"
    assert abiertos.url.params.get_list("$select") == ["razon_social,estado_matricula,nit,organizacion_juridica,"
                                                       "fecha_cancelacion"]
    for pedido in (adres_formulario, adres_consulta):
        assert (pedido.url.host, pedido.url.path, pedido.url.query) == (
            "aplicaciones2.adres.gov.co", "/BDUA_Internet/Pages/ConsultarAfiliadoWeb_2.aspx", b"")
    assert parse_qs(adres_consulta.content.decode())["txtNumDoc"] == [hostil]


def _importa(nodo: ast.AST) -> set[str]:
    if isinstance(nodo, ast.Import):
        return {a.name for a in nodo.names}
    if isinstance(nodo, ast.ImportFrom) and nodo.module:
        return {nodo.module, *(f"{nodo.module}.{a.name}" for a in nodo.names)}
    return set()


def test_lo_que_lee_correos_y_anexos_no_tiene_como_salir_a_la_red():
    con_red = set()
    for ruta in RAIZ.glob("radicacion/**/*.py"):
        relativa = ruta.relative_to(RAIZ).as_posix()
        if relativa.startswith(("radicacion/adaptadores/", "radicacion/servicio/")):
            continue
        importados = set().union(*(_importa(n) for n in ast.walk(ast.parse(ruta.read_text(encoding="utf-8")))))
        if any(i == m or i.startswith(m + ".") for i in importados for m in _RED):
            con_red.add(relativa)
    assert con_red == {"radicacion/p1_recepcion/formatos/firmas.py"}


def test_los_lectores_de_xml_y_html_no_cargan_recursos_externos():
    sin_proteccion = []
    for ruta in RAIZ.glob("radicacion/**/*.py"):
        modulo = ast.parse(ruta.read_text(encoding="utf-8"))
        # Opciones compartidas en un diccionario del módulo (`**_OPCIONES`): cuentan como si fueran literales.
        fijas = {n.targets[0].id: dict(zip((k.value for k in n.value.keys), n.value.values, strict=True))
                 for n in modulo.body if isinstance(n, ast.Assign) and isinstance(n.value, ast.Dict)
                 and isinstance(n.targets[0], ast.Name) and all(isinstance(k, ast.Constant) for k in n.value.keys)}
        for nodo in ast.walk(modulo):
            if not isinstance(nodo, ast.Call) or not isinstance(nodo.func, ast.Attribute):
                continue
            nombre, lugar = nodo.func.attr, f"{ruta.relative_to(RAIZ).as_posix()}:{nodo.lineno}"
            claves = {k.arg: k.value for k in nodo.keywords if k.arg is not None}
            for k in nodo.keywords:
                if k.arg is None and isinstance(k.value, ast.Name):
                    claves = {**fijas.get(k.value.id, {}), **claves}
            if nombre in ("XMLParser", "HTMLParser", "iterparse"):
                red = claves.get("no_network")
                if not (isinstance(red, ast.Constant) and red.value is True):
                    sin_proteccion.append(lugar)
                entidades = claves.get("resolve_entities")
                if nombre != "HTMLParser" and not (isinstance(entidades, ast.Constant) and entidades.value is False):
                    sin_proteccion.append(lugar)
            origen = nodo.func.value.id if isinstance(nodo.func.value, ast.Name) else ""
            if origen in ("etree", "lxml_html") and nombre in ("fromstring", "document_fromstring", "XML", "parse",
                                                                "fragment_fromstring", "HTML"):
                if len(nodo.args) < 2 and "parser" not in claves:
                    sin_proteccion.append(lugar)
            if nombre in ("XSLT", "XInclude", "xinclude", "ElementInclude"):
                sin_proteccion.append(lugar)
    assert sin_proteccion == []


def test_las_conexiones_salientes_verifican_el_certificado_tienen_tiempo_maximo_y_no_siguen_redirecciones():
    hallazgos = []
    for ruta in [*RAIZ.glob("radicacion/**/*.py"), *RAIZ.glob("demo/*.py")]:
        relativa = ruta.relative_to(RAIZ).as_posix()
        arbol = ast.parse(ruta.read_text(encoding="utf-8"))
        for nodo in ast.walk(arbol):
            if not isinstance(nodo, ast.Call):
                continue
            claves = {k.arg: k.value for k in nodo.keywords}
            for clave, prohibido in (("verify", False), ("follow_redirects", True), ("allow_redirects", True)):
                valor = claves.get(clave)
                if isinstance(valor, ast.Constant) and valor.value is prohibido:
                    hallazgos.append(f"{relativa}:{nodo.lineno} {clave}={prohibido}")
            if ast.unparse(nodo.func) in ("httpx.Client", "httpx.AsyncClient") and relativa.startswith("radicacion/") \
                    and "timeout" not in claves:
                hallazgos.append(f"{relativa}:{nodo.lineno} sin tiempo máximo")
            if ast.unparse(nodo.func) in ("urlopen", "urllib.request.urlopen", "requests.get", "requests.post",
                                          "ssl._create_unverified_context", "urlretrieve"):
                hallazgos.append(f"{relativa}:{nodo.lineno} {ast.unparse(nodo.func)}")
    assert hallazgos == []
