from __future__ import annotations

import ast
import io
import json
import logging
import re
import sys
import threading
import warnings
from dataclasses import dataclass
from datetime import date

import pytest

from radicacion.config import RAIZ
from radicacion.dominio.modelos import EventoAuditoria
from radicacion.p1_recepcion.formatos.aislamiento import Aislador
from radicacion.seguridad.pii import enmascarar, enmascarar_dict
from radicacion.transversal.auditoria import preparar_evento
from radicacion.transversal.registro_logs import configurar_logging

pytestmark = pytest.mark.seguridad


@pytest.fixture()
def registros():
    flujo = io.StringIO()
    previos = (sys.excepthook, threading.excepthook)
    handler = configurar_logging("DEBUG", flujo)
    yield lambda: [json.loads(linea) for linea in flujo.getvalue().splitlines()]
    logging.getLogger().removeHandler(handler)
    logging.captureWarnings(False)
    sys.excepthook, threading.excepthook = previos


def _sin_origen(linea: dict) -> str:
    return json.dumps({k: v for k, v in linea.items() if k != "logging.googleapis.com/sourceLocation"},
                      ensure_ascii=False)


@pytest.mark.parametrize(("texto", "prohibidos"), [
    ("identificado con 1 023 456 789 de Bogotá", ["023 456", "456 789"]),
    ("CC 12345", ["12345"]),
    ("cedula 1,023,456,789", ["023,456", "1,023"]),
    ("C.C. 1'023.456.789", ["1'023", "023.456"]),
    ("CE AB12345", ["AB12345"]),
    ("pasaporte AB123456", ["AB123456"]),
    ("NIT: 860 011 153 - 6", ["011 153", "860 011"]),
    ("la empresa 900123456-7 pagó", ["900123456"]),
    ("(310) 555-0147", ["555-0147", "310"]),
    ("310 5550147 / 3105 550 147", ["5550147", "550 147"]),
    ("+573105550147", ["310555"]),
    ("teléfono (1) 345 6789 ext 123", ["345 6789"]),
    ("tel 345-6789", ["345-6789"]),
    ('"juan perez"@correo.example', ["juan perez"]),
    ("juan.perez (arroba) correo.example", ["juan.perez"]),
    ("Juan Pérez <juan.perez@correo.example>", ["juan.perez", "Juan Pérez"]),
    ("escriba a jose.o'brien+ml@correo-ejemplo.com.co ya", ["jose", "brien"]),
    ("vive en Cra 7 # 12-34 Apto 501", ["12-34", "Cra 7", "501"]),
    ("Calle 100 No. 8A-55", ["8A-55", "Calle 100"]),
    ("KR 45 BIS A SUR # 26-85 INT 3 TORRE 2", ["26-85", "KR 45", "TORRE 2"]),
    ("Avenida El Dorado # 68C-61 Of 201", ["68C-61"]),
    ("Carrera 15 93-60 piso 4", ["93-60", "Carrera 15"]),
    ("Dg 23 Sur N° 4-15", ["4-15"]),
    ("Calle 23 Norte # 4N-15 barrio Versalles", ["4N-15", "Versalles"]),
    ("Manzana 4 Casa 12 barrio La Paz", ["Manzana 4 Casa 12"]),
    ("Vereda El Carmen finca La Esperanza", ["El Carmen", "La Esperanza"]),
    ("Atentamente, María Fernanda Ordóñez", ["Ordóñez", "María Fernanda"]),
    ("Yo, Pedro Pablo Ruiz Díaz, mayor de edad", ["Ruiz", "Pedro Pablo"]),
    ("siniestro No. 45678", ["45678"]),
    ("nació el 12/04/1990", ["12/04/1990"]),
    ("fecha de nacimiento 1990-04-12", ["1990-04-12"]),
    ("nacido el 12 de abril de 1990", ["12 de abril"]),
    ("diagnóstico M54.5", ["M54.5"]),
    ("Dx: G560", ["G560"]),
    ("tarjeta 4111 1111 1111 1111", ["1111 1111"]),
    ("https://graph.microsoft.com/v1.0/users/buzon.real@entidad.example/messages/AAMk=", ["buzon.real"]),
])
def test_casos_adversos_no_quedan_en_claro(texto: str, prohibidos: list[str]) -> None:
    resultado = enmascarar(texto)
    assert not [p for p in prohibidos if p in resultado], resultado


@pytest.mark.parametrize(("texto", "prohibidos"), [
    ("JUAN CARLOS PEREZ GOMEZ identificado", ["PEREZ", "GOMEZ"]),
    ("Juan Carlos Pérez Gómez solicita calificación", ["Pérez", "Gómez"]),
    ("el señor juan carlos pérez", ["juan carlos", "pérez"]),
    ("diagnóstico M54.5 lumbago no especificado", ["M54.5", "lumbago"]),
    ("Dx: F32.1 episodio depresivo moderado; G560 síndrome del túnel carpiano",
     ["F32.1", "G560", "depresivo", "túnel"]),
    ("PCL 35,5% origen laboral", ["35,5"]),
    ("GET https://api.example/consulta?documento=10234&nombre=Juan%20Perez", ["Juan%20Perez"]),
    ("SELECT * FROM casos WHERE documento = '10234' AND nombre = 'Juan Perez'", ["Juan Perez", "10234"]),
    ('{"nombre": "Juan Perez", "cedula": "10234", "diagnostico": "lumbago"}', ["Juan Perez", "10234", "lumbago"]),
    ("Persona(nombre='Juan Perez', documento='10234', correo='j@x.example')", ["Juan Perez", "10234", "j@x"]),
    ("GET /v1.0/users/x/messages?$filter=from/emailAddress/address%20eq%20%27ana.gomez%27&$search=%22cita%22",
     ["ana.gomez", "cita"]),
])
def test_los_registros_enmascaran_tambien_texto_estructurado_y_nombres(registros, texto, prohibidos) -> None:
    logging.getLogger("radicacion.prueba").warning("%s", texto)
    salida = _sin_origen(registros()[-1])
    assert not [p for p in prohibidos if p in salida], salida


OPERATIVOS = [
    "solicitud sol_1a2b3c4d5e6f anexo anx_00ff11aa22bb fragmento frg_abcdef012345 evento evt_0123456789abcdef",
    "motivo=reclamos_agotados etapa=p2.validacion codigo=pdf_javascript desenlace=radicado",
    "atendidas=12 errores=0 duracion_s=12.345 paginas=250 intentos=3 segundos=600",
    "RAD-P1-RESUMEN RAD-SGDEA-CONFIGURACION estado=503",
    "modelo=gemini-2.5-flash entrada=12345 cacheados=0 salida=678 razonamiento=90",
    "2026-12-18T10:15:30.123456+00:00",
    "sha256=9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
    "corrida_id=p1_0123456789abcdef",
    'File "/app/radicacion/p2_analisis/pipeline.py", line 561, in _analizar',
    "Traceback (most recent call last):",
    "error=ReadTimeout codigo=None",
    "sgdea.error_configuracion motivo=verificar:token:401",
    "confianza=0.93 umbral=0.90 pendientes=2 observaciones=['revision:genero_afectado:ia_sin_mayoria']",
    "Anexo anx_5bc1eb8dffd043b5 página 3: origen=ocr estado=leido confianza=0.87",
    "kb.bq.candado ocupado job=p2 corrida=p2_00aa11bb22cc33dd desde=2026-12-18 10:00:00 vence=2026-12-18 10:20:00",
    "verificacion clase=persona tipo=CC resultado=encontrado fuente=adres",
    "Tarea aislada extraer_tramo excedió límites tras 240.0 s",
]


@pytest.mark.parametrize("texto", OPERATIVOS)
def test_lo_que_operacion_necesita_no_se_enmascara(registros, texto: str) -> None:
    logging.getLogger("radicacion.prueba").info("%s", texto)
    assert registros()[-1]["message"] == texto


def _plantillas() -> list[tuple[str, str]]:
    metodos = {"debug", "info", "warning", "error", "exception", "critical", "log"}
    halladas = []
    for archivo in sorted([*(RAIZ / "radicacion").rglob("*.py"), *(RAIZ / "demo").glob("*.py")]):
        for nodo in ast.walk(ast.parse(archivo.read_text(encoding="utf-8"))):
            if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Attribute) and nodo.func.attr in metodos \
                    and isinstance(nodo.func.value, ast.Name) and nodo.func.value.id == "log":
                textos = [a.value for a in nodo.args[:2] if isinstance(a, ast.Constant) and isinstance(a.value, str)]
                if textos:
                    halladas.append((f"{archivo.relative_to(RAIZ)}:{nodo.lineno}", textos[0]))
    return halladas


def test_las_plantillas_de_registro_del_codigo_salen_completas() -> None:
    plantillas = _plantillas()
    assert len(plantillas) > 100
    cambiadas = []
    for origen, plantilla in plantillas:
        texto = re.sub(r"%(?:\.\d+)?[sdrf]", "x1", plantilla).replace("%%", "%")
        if enmascarar(texto, estricto=True) != texto:
            cambiadas.append((origen, texto, enmascarar(texto, estricto=True)))
    assert not cambiadas, cambiadas


class _Objeto:
    def __repr__(self) -> str:
        return "Objeto(nombre='Juan Perez Gomez', cc=1023456789)"


@dataclass
class _Credenciales:
    client_secret: str = "-".join(("s3cr3t0", "valor"))
    buzon: str = "buzon@entidad.example"


def test_estructuras_en_los_campos_adicionales(registros) -> None:
    prohibidos = ["1023456789", "Juan Perez", "Ana Gomez", "s3cr3t0-valor", "buzon@entidad", "lumbago", "1990-04-12"]
    logging.getLogger("radicacion.prueba").info("partido %s%s", "10234", "56789", extra={
        "binario": b"cedula 1023456789 Juan Perez", "objeto": _Objeto(), "configuracion": _Credenciales(),
        "nombres": ["Juan Perez", "Ana Gomez"], "remitente": {"x": "Ana Gomez", "y": ("Juan Perez",)},
        "falla": ValueError("valor de la señora Ana Gomez 1023456789"), "decimal": 1023456789.0,
        "por_documento": {1023456789: "x", "buzon@entidad.example": 1}, "paciente": {"dx": "lumbago"},
        "fecha_nacimiento": date(1990, 4, 12), "tupla": ("ok", 1023456789),
        "paginas": 250, "duracion_s": 12.5, "codigo": "pdf_javascript", "leido": True, "vacio": None})
    linea = registros()[-1]
    salida = _sin_origen(linea)
    assert not [p for p in prohibidos if p in salida], salida
    assert linea["binario"] == "[bytes]" and linea["configuracion"]["client_secret"] == "[secreto]"
    assert linea["nombres"] == "[oculto]" and linea["remitente"] == "[oculto]" and linea["decimal"] == "[numero]"
    assert (linea["paginas"], linea["duracion_s"], linea["codigo"], linea["leido"], linea["vacio"]) == \
        (250, 12.5, "pdf_javascript", True, None)


def test_la_traza_encadenada_sale_enmascarada(registros) -> None:
    try:
        try:
            raise ValueError("afiliado con CC 1023456789 y correo ana@correo.example")
        except ValueError as interna:
            raise RuntimeError("no se pudo leer a la señora Ana Gomez Ruiz") from interna
    except RuntimeError:
        logging.getLogger("radicacion.prueba").exception("fallo")
    traza = registros()[-1]["exception"]
    assert "ValueError" in traza and "RuntimeError" in traza and "test_seg_registros_pii.py" in traza
    assert not [p for p in ("1023456789", "ana@correo", "Ana Gomez") if p in traza], traza


@pytest.mark.parametrize(("clave", "valor"), [
    ("numero_radicado", "llamar a Juan Perez al 3001234567"),
    ("numero_radicado", "ana@correo.example"),
    ("numero_radicado", {"nombre": "Juan Perez"}),
    ("numero_radicado", ["CC 1023456789"]),
    ("id_sgdea", "JuanPerezGomez"),
    ("solicitud_id", "ana@correo.example"),
    ("solicitud_id", "1.023.456.789"),
    ("solicitud_id", 1023456789),
    ("anexo_id", ["cédula 1012345678"]),
    ("fase", "cédula 1012345678 de la señora Ana Gomez"),
    ("alerta", "3001234567"),
])
def test_un_identificador_exento_solo_pasa_si_tiene_forma_de_identificador(registros, clave, valor) -> None:
    logging.getLogger("radicacion.prueba").info("exentos", extra={clave: valor})
    assert registros()[-1][clave] != valor
    assert not re.search(r"Juan|Perez|@correo|\d{6}|023\.456", json.dumps(registros()[-1][clave])), registros()[-1]


def test_los_identificadores_de_operacion_se_conservan(registros) -> None:
    extra = {"numero_radicado": "ENT-2026-000123456", "id_sgdea": 9876543210, "solicitud_id": "sol_1a2b3c4d5e6f7a8b",
             "anexo_id": "anx_0011223344556677", "evento": "RAD-P2-RESUMEN", "alerta": "RAD-P2-RESUMEN",
             "fase": "conciliacion", "resumen": {"atendidas": 12, "errores": 0, "duracion_s": 3.5}}
    logging.getLogger("radicacion.prueba").info("resumen", extra=extra)
    linea = registros()[-1]
    assert {k: linea[k] for k in extra} == extra


def test_los_registros_de_terceros_no_llevan_url_ni_encabezados(registros) -> None:
    logging.getLogger("httpx").info('HTTP Request: GET https://x.example/a?numeroDocumento=10234 "HTTP/1.1 200 OK"')
    logging.getLogger("httpcore.http11").debug("send_request_headers.started request=<Request [b'GET']>")
    logging.getLogger("urllib3.connectionpool").debug('https://x.example:443 "GET /a?documento=10234 HTTP/1.1" 200 12')
    logging.getLogger("google.auth.transport.requests").debug("Making request: POST https://oauth2.example/token")
    logging.getLogger("google_genai.models").info("respuesta: el paciente presenta lumbago")
    assert registros() == []
    logging.getLogger("httpx").warning("sin conexión con x.example")
    assert [r["logger"] for r in registros()] == ["httpx"]


def test_las_advertencias_pasan_por_el_enmascarado() -> None:
    flujo = io.StringIO()
    previos = (sys.excepthook, threading.excepthook)
    with warnings.catch_warnings():
        warnings.simplefilter("always")
        handler = configurar_logging("INFO", flujo)
        try:
            warnings.warn("valor inesperado de la señora Ana Gomez con CC 1023456789", stacklevel=1)
        finally:
            logging.getLogger().removeHandler(handler)
            logging.captureWarnings(False)
            sys.excepthook, threading.excepthook = previos
    lineas = [json.loads(linea) for linea in flujo.getvalue().splitlines()]
    assert [linea["logger"] for linea in lineas] == ["py.warnings"] and "UserWarning" in lineas[0]["message"]
    assert "1023456789" not in lineas[0]["message"] and "Ana Gomez" not in lineas[0]["message"]


def test_una_excepcion_sin_atrapar_sale_por_el_registro_enmascarado(registros, capsys) -> None:
    try:
        raise ValueError("afiliado con CC 1023456789 y correo ana@correo.example")
    except ValueError as error:
        sys.excepthook(type(error), error, error.__traceback__)

    def falla() -> None:
        raise RuntimeError("paciente Ana Gomez Ruiz, celular 3001234567")

    hilo = threading.Thread(target=falla)
    hilo.start()
    hilo.join()
    principal, en_hilo = registros()[-2:]
    assert principal["severity"] == en_hilo["severity"] == "CRITICAL"
    assert "ValueError" in principal["exception"] and "RuntimeError" in en_hilo["exception"]
    salida = json.dumps([principal, en_hilo]) + "".join(capsys.readouterr())
    assert not [p for p in ("1023456789", "ana@correo", "Ana Gomez", "3001234567") if p in salida], salida


PUNTOS_DE_ENTRADA = ["radicacion/app/job_p1.py", "radicacion/app/job_p2.py", "radicacion/app/cli.py",
                     "radicacion/servicio/__main__.py", "demo/__main__.py"]


@pytest.mark.parametrize("ruta", PUNTOS_DE_ENTRADA)
def test_cada_punto_de_entrada_instala_el_filtro_antes_de_leer_la_configuracion(ruta: str) -> None:
    arbol = ast.parse((RAIZ / ruta).read_text(encoding="utf-8"))
    principal = next(n for n in arbol.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    llamadas = sorted((n.lineno, ast.unparse(n.func)) for n in ast.walk(principal) if isinstance(n, ast.Call))
    orden = [nombre for _, nombre in llamadas]
    assert "configurar_logging" in orden
    lecturas = [i for i, nombre in enumerate(orden) if nombre in ("cargar", "entorno.exigir_local")]
    assert lecturas and orden.index("configurar_logging") < lecturas[0]


def test_el_proceso_aislado_de_lectura_escribe_con_el_mismo_filtro(capfd) -> None:
    aislador = Aislador(procesos=1)
    try:
        aislador.ejecutar(logging.warning, "documento del afiliado con CC 1023456789 y correo ana@correo.example",
                          tiempo_maximo=120)
    finally:
        aislador.cerrar()
    salida = capfd.readouterr().err
    assert "[documento]" in salida and "[correo]" in salida
    assert "1023456789" not in salida and "ana@correo" not in salida


def test_el_detalle_de_auditoria_no_lleva_objetos_ni_bytes_en_claro() -> None:
    evento = EventoAuditoria(solicitud_id="sol_1", etapa="p2.validacion", accion="validada", detalle={
        "codigo": "pdf_javascript", "anexos": 3, "numero_radicado": "ENT2026000001",
        "nota": "vive en KR 45 BIS A SUR # 26-85, tel (1) 345 6789, nació el 12/04/1990",
        "remitente": {"x": "Ana Gomez"}, "nombres": ["Juan Perez"], "por_documento": {"1023456789": "x"},
        "cabecera": "Authorization: Bearer abcDEF123456ghiJKL789", "tokens_entrada": 1200})
    detalle = preparar_evento(evento)["detalle"]
    salida = json.dumps(detalle, ensure_ascii=False)
    assert not [p for p in ("26-85", "345 6789", "12/04/1990", "Ana Gomez", "Juan Perez", "1023456789", "abcDEF")
                if p in salida], salida
    assert detalle["codigo"] == "pdf_javascript" and detalle["anexos"] == 3 and detalle["tokens_entrada"] == 1200
    assert detalle["numero_radicado"] == "ENT2026000001"


def test_el_enmascarado_de_auditoria_conserva_titulos_y_frases_no_personales() -> None:
    texto = ("Solicitud de Calificación de Pérdida de Capacidad Laboral; el paciente presenta mejoría. "
             "PCL 32,5% en 2024.")
    assert enmascarar(texto) == texto
    assert enmascarar_dict({"justificacion": texto, "clave": None, "tokens": 12}) == \
        {"justificacion": texto, "clave": None, "tokens": 12}


def test_un_texto_largo_se_enmascara_en_tiempo_lineal() -> None:
    import time

    texto = ("A" * 60_000) + " " + ("ab1_" * 20_000) + " " + ("9" * 50_000) + " " + ("Calle " * 5_000) + ("x=" * 20_000)
    inicio = time.monotonic()
    enmascarar(texto, estricto=True)
    assert time.monotonic() - inicio < 5
