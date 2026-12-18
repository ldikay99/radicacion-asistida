"""Casos de una carpeta externa, vista del correo, cita en el cuerpo y comparación contra la verdad de SGDEA."""
from __future__ import annotations

import json
import re
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from email.message import EmailMessage
from email.policy import SMTP
from pathlib import Path

import pytest

from demo import bandeja, correo, entorno, presentacion
from demo.casos import _pdf_institucional
from demo.motor import Motor
from radicacion.servicio.trabajos import Prioridad
from radicacion.transversal import avance

pytestmark = pytest.mark.skipif(shutil.which("tesseract") is None, reason="requiere Tesseract (OCR real)")

CUERPO = ("Buenos días.\n\nRemitimos la solicitud de calificación de pérdida de capacidad laboral (PCL) de la "
          "trabajadora afectada: Luisa Fernanda Rincón Ávila, C.C. 1.000.456.123, por el accidente de trabajo "
          "reportado bajo el siniestro No. 601248753.\n\nCordialmente,\nTalento Humano\n")


def _multipart(destino: Path) -> None:
    msg = EmailMessage(policy=SMTP)
    msg["From"] = "Talento Humano Ejemplo <talento@empresa-ficticia.example>"
    msg["To"] = "Radicación <radicacion@aseguradora-ficticia.example>, otra@aseguradora-ficticia.example"
    msg["Cc"] = "copia@empresa-ficticia.example"
    msg["Subject"] = "Solicitud de calificación de PCL - siniestro 601248753"
    msg["Date"] = "Mon, 02 Mar 2026 09:15:00 -0500"
    msg.set_content(CUERPO)
    msg.add_alternative("<html><head><style>p{color:red}</style><script>alert(1)</script></head><body><p>"
                        + CUERPO.replace("\n", "<br>") + "</p></body></html>", subtype="html")
    msg.add_attachment(_pdf_institucional("EMPRESA FICTICIA", "900.000.000-1", "FORMATO DE REMISIÓN",
                                          [("parrafo", "Documento de soporte de la solicitud.")]),
                       maintype="application", subtype="pdf", filename="soporte.pdf")
    destino.mkdir(parents=True)
    (destino / "mensaje.eml").write_bytes(msg.as_bytes())


def _solo_html(destino: Path) -> None:
    msg = EmailMessage(policy=SMTP)
    msg["From"] = "persona@correo-ficticio.example"
    msg["To"] = "radicacion@aseguradora-ficticia.example"
    msg["Subject"] = "Consulta"
    msg["Date"] = "Tue, 03 Mar 2026 10:00:00 -0500"
    msg.set_content("<html><body><div>Hola,</div><div>quiero saber en qué va mi trámite.</div>"
                    "<script>robar()</script></body></html>", subtype="html")
    destino.mkdir(parents=True)
    (destino / "mensaje.eml").write_bytes(msg.as_bytes())


@pytest.fixture(scope="module")
def carpeta_casos(tmp_path_factory) -> Path:
    raiz = tmp_path_factory.mktemp("casos_externos")
    _multipart(raiz / "ENT 2026 0001")
    (raiz / "ENT 2026 0001" / "verdad.json").write_text(json.dumps({
        "documento_afectado": "1000456123", "numero_siniestro": "609999999",
        "nombre_afectado": "Luisa Fernanda Rincón Ávila"}, ensure_ascii=False), encoding="utf-8")
    (raiz / "ENT 2026 0001" / "meta.json").write_text("{}", encoding="utf-8")
    _solo_html(raiz / "ENT 2026 0002")
    (raiz / "_capturas").mkdir()
    (raiz / "sin_correo").mkdir()
    return raiz


@pytest.fixture(scope="module")
def motor(carpeta_casos, tmp_path_factory):
    parche = pytest.MonkeyPatch()
    parche.setenv("RAD_AMBIENTE", "local")
    parche.setenv("RAD_PROVEEDOR_IA", "simulado")
    parche.delenv("RAD_PROYECTO_GCP", raising=False)
    try:
        yield Motor(tmp_path_factory.mktemp("trabajo"), casos_externos=carpeta_casos)
    finally:
        parche.undo()


def test_carga_de_la_carpeta_externa(motor):
    assert motor.externos and motor.raiz_firma is None
    assert sorted(motor.casos) == ["ent-2026-0001", "ent-2026-0002"]
    caso = motor.casos["ent-2026-0001"]
    assert caso.origen == "externo" and caso.que_muestra == "" and caso.verdad is not None
    assert caso.resumen["asunto"].startswith("Solicitud de calificación")
    assert caso.resumen["de"]["correo"] == "talento@empresa-ficticia.example"
    assert [a["nombre"] for a in caso.resumen["adjuntos"]] == ["soporte.pdf"]
    assert [p.name for p in caso.archivos_de_entrada()] == ["mensaje.eml"]
    assert motor.casos["ent-2026-0002"].verdad is None


def test_vista_del_correo_multipart(carpeta_casos):
    datos = correo.leer(carpeta_casos / "ENT 2026 0001" / "mensaje.eml")
    assert datos["de"] == {"nombre": "Talento Humano Ejemplo", "correo": "talento@empresa-ficticia.example"}
    assert [p["correo"] for p in datos["para"]] == ["radicacion@aseguradora-ficticia.example",
                                                    "otra@aseguradora-ficticia.example"]
    assert [p["correo"] for p in datos["cc"]] == ["copia@empresa-ficticia.example"]
    assert datos["tiene_html"] and "\n\nCordialmente," in datos["cuerpo"]
    assert datos["adjuntos"][0]["tipo"] == "application/pdf" and datos["adjuntos"][0]["tamano_bytes"] > 0
    solo_html = correo.leer(carpeta_casos / "ENT 2026 0002" / "mensaje.eml")
    assert solo_html["cuerpo"] == "Hola,\nquiero saber en qué va mi trámite."
    assert "robar" not in solo_html["cuerpo"] and "<" not in solo_html["cuerpo"]


def test_la_cita_del_cuerpo_se_resalta_en_el_correo(motor):
    corrida = motor.procesar("ent-2026-0001", esperar=True)
    assert corrida.estado == "terminada", corrida.error
    r = corrida.resultado
    assert r["caso"]["origen"] == "externo" and r["caso"]["con_verdad"]
    cuerpo = " ".join(r["correo"]["cuerpo"].split())
    del_cuerpo = [c for c in r["analisis"]["campos"] if c["cita"] and c["ubicacion"]["documento"] == "cuerpo"]
    assert del_cuerpo, "ningún dato citado del cuerpo del correo"
    for campo in del_cuerpo:
        cita = " ".join(campo["cita"].split())
        assert cita in cuerpo or re.sub(r"^Asunto:\s*", "", cita) in r["correo"]["asunto"]
    adjunto = r["correo"]["adjuntos"][0]
    assert adjunto["nombre"] == "soporte.pdf" and adjunto["miniatura"] and not adjunto["escaneado"]
    obs = [o["texto"] for o in r["analisis"]["observaciones"]]
    assert not any("ficticios" in t for t in obs if "Persona" in t)


def test_comparacion_contra_la_verdad_de_sgdea(motor):
    corrida = next(c for c in motor.corridas.values() if c.caso_id == "ent-2026-0001")
    r = motor.despues(corrida.id)
    assert r["modo"] == "real"
    estados = {c["campo"]: c["estado"] for c in r["campos"]}
    assert estados["documento_afectado"] == "coincide"
    assert estados["numero_siniestro"] == "difiere"
    assert r["cuenta"]["coincide"] >= 1 and r["cuenta"]["difiere"] >= 1
    assert r["acierto"] is not None and r["acierto"] < 100


def test_persona_desconocida_se_dice_sin_inventar(motor):
    corrida = motor.procesar("ent-2026-0002", esperar=True)
    assert corrida.estado == "terminada", corrida.error
    assert corrida.resultado["correo"]["cuerpo"]
    despues = motor.despues(corrida.id)
    assert despues.get("modo") != "real"


def test_con_datos_reales_la_ia_real_exige_permiso(monkeypatch):
    monkeypatch.setenv("RAD_AMBIENTE", "local")
    monkeypatch.setenv("RAD_PROVEEDOR_IA", "gemini")
    monkeypatch.setenv("RAD_PROYECTO_GCP", "proyecto-de-prueba")
    monkeypatch.delenv(entorno.VARIABLE_DATOS_REALES, raising=False)
    assert entorno.ia_real() is True
    assert entorno.ia_real(casos_externos=True) is False
    monkeypatch.setenv(entorno.VARIABLE_DATOS_REALES, "si")
    assert entorno.ia_real(casos_externos=True) is True


def test_con_datos_reales_y_la_ia_apagada_se_avisa(monkeypatch, caplog):
    monkeypatch.setenv("RAD_AMBIENTE", "local")
    monkeypatch.delenv(entorno.VARIABLE_DATOS_REALES, raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "clave")
    for proveedor, falta in (("simulado", "RAD_PROVEEDOR_IA"), ("anthropic", entorno.VARIABLE_DATOS_REALES)):
        monkeypatch.setenv("RAD_PROVEEDOR_IA", proveedor)
        caplog.clear()
        assert entorno.aviso_ia(entorno.exigir_local(), casos_externos=True) == "IA apagada: los resultados son de prueba."
        assert falta in caplog.text
        assert entorno.aviso_ia(entorno.exigir_local(), casos_externos=False) is None
    monkeypatch.setenv(entorno.VARIABLE_DATOS_REALES, "si")
    assert entorno.aviso_ia(entorno.exigir_local(), casos_externos=True) is None
    assert entorno.configuracion(Path("x"), None, casos_externos=True).proveedor_ia == "anthropic"


@pytest.mark.parametrize("proveedor,falta", [("claude", "openai, anthropic"), ("anthropic", "ANTHROPIC_API_KEY")])
def test_una_ia_mal_configurada_no_arranca(monkeypatch, capsys, proveedor, falta):
    from demo.__main__ import main
    monkeypatch.setenv("RAD_AMBIENTE", "local")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("RAD_PROVEEDOR_IA", proveedor)
    assert main(["--sin-navegador"]) == 2
    assert falta in capsys.readouterr().err


def test_la_pantalla_no_muestra_la_causa_tecnica_de_la_falla_de_ia():
    from demo import vista
    paso = vista._paso({"etapa": "p2.sugerencia", "accion": "falla_ia", "detalle": {"causa": "clave_rechazada"}})
    assert (paso["titulo"], paso["detalle"]) == ("La IA no respondió", "reprocese más tarde")
    assert "clave" not in paso["titulo"] + paso["detalle"]


def test_carpeta_inexistente(tmp_path, monkeypatch):
    monkeypatch.setenv("RAD_AMBIENTE", "local")
    with pytest.raises(FileNotFoundError):
        bandeja.externa(tmp_path / "no_existe")
    from demo.__main__ import main
    assert main(["--sin-navegador", "--casos", str(tmp_path / "no_existe")]) == 2


def test_fuente_de_un_archivo_y_sin_los_registros_del_mismo_caso(tmp_path, monkeypatch):
    from demo import motor as motor_demo
    from demo import vista

    archivo = tmp_path / "fuente.json"
    archivo.write_text(json.dumps({"personas": [
        {"documento": "1000456123", "tipo_documento": "CC", "nombre": "Luisa Fernanda Rincón Ávila",
         "origenes": ["CASO-A"]},
        {"documento": "52000111", "tipo_documento": "CC", "nombre": "Persona Ficticia Dos",
         "origenes": ["CASO-A", "CASO-B"]}]}), encoding="utf-8")
    monkeypatch.delenv(entorno.VARIABLE_FUENTE, raising=False)
    assert entorno.ruta_fuente() is None
    monkeypatch.setenv(entorno.VARIABLE_FUENTE, str(archivo))
    assert entorno.ruta_fuente() == archivo
    assert "demostración" not in vista._texto_fuente("persona_no_encontrada")
    fuente = motor_demo.fuente_institucional()
    assert fuente.personas("1.000.456.123") and fuente.personas("52000111")
    propia = motor_demo.fuente_institucional("CASO-A")
    assert propia.personas("1000456123") == [] and propia.personas("52000111")
    monkeypatch.setenv(entorno.VARIABLE_FUENTE, str(tmp_path / "no_existe.json"))
    assert entorno.ruta_fuente() is None


def test_precalculo_en_segundo_plano_y_cache_en_disco(carpeta_casos, tmp_path, monkeypatch):
    monkeypatch.setenv("RAD_AMBIENTE", "local")
    monkeypatch.setenv("RAD_PROVEEDOR_IA", "simulado")
    monkeypatch.delenv("RAD_PROYECTO_GCP", raising=False)
    trabajo = tmp_path / "trabajo"
    primero = Motor(trabajo, casos_externos=carpeta_casos)
    primero.precalentar().join(timeout=900)
    assert set(primero.ultimas) == set(primero.casos)
    assert all(c.estado == "terminada" for c in primero.ultimas.values())
    assert len(list((trabajo / "cache").glob("*.json"))) == len(primero.casos)
    segundo = Motor(trabajo, casos_externos=carpeta_casos)
    assert set(segundo.ultimas) == set(segundo.casos) and all(c.resultado for c in segundo.ultimas.values())
    corrida = segundo.procesar("ent-2026-0001")
    assert corrida is segundo.ultimas["ent-2026-0001"] and corrida.estado == "terminada"
    assert segundo.despues(corrida.id)["modo"] == "real"
    nueva = segundo.procesar("ent-2026-0001", despues_de=corrida.id, esperar=True)
    assert nueva is not corrida and nueva.estado == "terminada" and nueva.terminada_en
    assert segundo.procesar("ent-2026-0001") is nueva
    assert Motor(trabajo, casos_externos=carpeta_casos).ultimas["ent-2026-0001"].id == nueva.id


def test_cache_de_otra_version_del_codigo_no_se_usa(carpeta_casos, tmp_path, monkeypatch):
    from demo import motor

    monkeypatch.setenv("RAD_AMBIENTE", "local")
    monkeypatch.setenv("RAD_PROVEEDOR_IA", "simulado")
    monkeypatch.delenv("RAD_PROYECTO_GCP", raising=False)
    trabajo = tmp_path / "trabajo"
    primero = Motor(trabajo, casos_externos=carpeta_casos)
    primero.precalentar().join(timeout=900)
    monkeypatch.setattr(motor, "_huella_codigo", lambda: "codigo-nuevo")
    segundo = Motor(trabajo, casos_externos=carpeta_casos)
    assert segundo.ultimas == {}


def test_precalculo_espera_memoria_y_baja_prioridad(monkeypatch):
    from demo import motor

    lecturas = iter([1000, 2000, 5000])
    esperas = []
    monkeypatch.setattr(motor, "_memoria_disponible_mb", lambda: next(lecturas))
    monkeypatch.setattr(motor.time, "sleep", esperas.append)
    motor._esperar_memoria(3072, pausa_s=0.01)
    assert esperas == [0.01, 0.01]
    monkeypatch.setattr(motor, "_memoria_disponible_mb", lambda: None)
    motor._esperar_memoria(3072)
    motor._bajar_prioridad()


def _con_freno(motor, monkeypatch) -> threading.Event:
    """La recepción de cada corrida espera a que se suelte el freno."""
    libre, recepcion = threading.Event(), Motor._recepcion
    monkeypatch.setattr(motor, "_recepcion", lambda cfg: (libre.wait(120), recepcion(cfg))[1])
    return libre


def test_cada_caso_avanza_por_su_lado_y_el_fondo_no_frena_a_las_personas(tmp_path, monkeypatch):
    motor = Motor(tmp_path / "t")
    ids = list(motor.casos)[:5]
    libre = _con_freno(motor, monkeypatch)
    fondo = motor.procesar(ids[0], prioridad=Prioridad.FONDO)
    personas = [motor.procesar(c) for c in ids[1:]]
    limite = time.monotonic() + 20
    while sum(c.etapa == "recepcion" for c in [fondo, *personas]) < 4 and time.monotonic() < limite:
        time.sleep(0.05)
    assert fondo.etapa == "recepcion" and [c.etapa for c in personas] == ["recepcion"] * 3 + ["espera"]
    assert motor.antes(personas[-1]) == 0
    libre.set()
    for c in (fondo, *personas):
        motor.gestor.esperar(c.trabajo_id, 300)
        assert c.estado == "terminada" and c.resultado["caso"]["id"] == c.caso_id
    assert len({c.carpeta for c in (fondo, *personas)}) == 5


def test_un_trabajo_tomado_antes_de_anotar_la_corrida_se_procesa(tmp_path, monkeypatch):
    motor = Motor(tmp_path / "carrera")
    caso, solicitar = next(iter(motor.casos)), motor.gestor.solicitar

    def con_demora(*a, **k):
        salida = solicitar(*a, **k)
        time.sleep(0.5)
        return salida
    monkeypatch.setattr(motor.gestor, "solicitar", con_demora)
    assert motor.procesar(caso, esperar=True).estado == "terminada"


def test_repetir_el_clic_no_repite_el_proceso(tmp_path, monkeypatch):
    motor = Motor(tmp_path / "t")
    caso = next(iter(motor.casos))
    libre = _con_freno(motor, monkeypatch)

    def clics(n: int, visto: str | None) -> set[str]:
        with ThreadPoolExecutor(n) as hilos:
            return {c.id for c in hilos.map(lambda _: motor.procesar(caso, despues_de=visto), range(n))}
    primera = clics(40, None)
    libre.set()
    anterior = motor.procesar(caso, esperar=True)
    assert primera == clics(40, None) == {anterior.id} and len(motor.corridas) == 1
    libre.clear()
    segunda = clics(40, anterior.id)
    assert len(segunda) == 1 and segunda != primera
    assert motor.ultimas[caso] is anterior and anterior.resultado
    libre.set()
    nueva = motor.procesar(caso, esperar=True)
    assert {nueva.id} == segunda and motor.ultimas[caso] is nueva
    assert clics(40, anterior.id) == segunda and len(motor.corridas) == 2


def test_el_avance_cuenta_lo_que_de_verdad_paso(tmp_path):
    motor = Motor(tmp_path / "t")
    for caso in list(motor.casos)[:3]:
        corrida = motor.procesar(caso, esperar=True)
        crudos = motor.gestor.registro.eventos(corrida.trabajo_id, limite=5000)
        visibles = [v for v in map(presentacion.evento, crudos) if v]
        leidas = {(e.datos["documento"], e.datos["pagina"] or 1) for e in crudos if e.tipo == "pagina" and e.datos["texto"].strip()}
        mostradas = {(d["id"], p["numero"]) for d in corrida.resultado["documentos"].values()
                     if d["id"] != "campos" for p in d["paginas"] if p["fragmentos"]}
        assert leidas == mostradas
        momentos = [e.momento for e in crudos]
        assert visibles[0]["tipo"] == "inicio" and momentos[-1] > momentos[0]
        assert {"ia_pregunta", "ia_respuesta", "datos"} <= {v["tipo"] for v in visibles}
        datos = next(v["campos"] for v in visibles if v["tipo"] == "datos")
        assert {(d["campo"], d["valor"]) for d in datos} == {(c["campo"], c["valor_mostrar"]) for c in corrida.resultado[
            "analisis"]["campos"] if c["valor"]}


def test_la_pagina_se_ve_mientras_se_lee(tmp_path, monkeypatch):
    motor = Motor(tmp_path / "t")
    caso = next(c.id for c in motor.casos.values() if c.resumen.get("adjuntos"))
    vistas, emitir = [], avance.emitir

    def mirar(tipo, /, **datos):
        emitir(tipo, **datos)
        if tipo == "pagina" and datos["documento"] != "cuerpo" and not vistas:
            time.sleep(0.5)
            corrida = next(iter(motor.corridas.values()))
            ruta = motor.pagina(corrida.id, datos["documento"], datos["pagina"] or 1)
            vistas.append((corrida.estado, ruta.is_file()))
    monkeypatch.setattr(avance, "emitir", mirar)
    assert motor.procesar(caso, esperar=True).estado == "terminada"
    assert vistas == [("en_curso", True)]


def test_una_falla_deja_el_resultado_anterior_y_se_puede_reintentar(tmp_path, monkeypatch):
    motor = Motor(tmp_path / "t")
    caso = next(iter(motor.casos))
    buena = motor.procesar(caso, esperar=True)
    with monkeypatch.context() as m:
        m.setattr(motor, "_recepcion", lambda cfg: (_ for _ in ()).throw(OSError("disco")))
        mala = motor.procesar(caso, despues_de=buena.id, esperar=True)
    assert (mala.estado, mala.error) == ("error", "OSError") and motor.ultimas[caso] is buena and motor.fallo(caso)
    assert motor.procesar(caso, despues_de=buena.id) is mala
    assert motor.procesar(caso, despues_de=mala.id, esperar=True).estado == "terminada" and not motor.fallo(caso)


def test_un_resultado_sin_ia_no_se_guarda_y_se_repite(carpeta_casos, tmp_path, monkeypatch):
    from radicacion.adaptadores.ia_simulada import IASimulada

    monkeypatch.setenv("RAD_AMBIENTE", "local")
    monkeypatch.setenv("RAD_PROVEEDOR_IA", "simulado")
    monkeypatch.delenv("RAD_PROYECTO_GCP", raising=False)
    motor = Motor(tmp_path / "trabajo", casos_externos=carpeta_casos)
    caso = next(iter(motor.casos))
    with monkeypatch.context() as m:
        m.setattr(IASimulada, "generar", lambda *a, **k: (_ for _ in ()).throw(ConnectionError("cortada")))
        assert motor.sin_ia(motor.procesar(caso, esperar=True))
    assert not list(motor.dir_cache.glob("*.json"))
    motor.precalentar().join(timeout=900)
    assert not motor.sin_ia(motor.ultimas[caso]) and len(list(motor.dir_cache.glob("*.json"))) == len(motor.casos)


def test_correo_adjunto_con_un_pdf_con_clave_se_ve_abierto(tmp_path, monkeypatch):
    """Un correo reenviado como adjunto, que pasó por varios servidores, con un PDF protegido con la cédula del caso."""
    import io

    import pikepdf
    monkeypatch.setenv("RAD_AMBIENTE", "local")
    monkeypatch.setenv("RAD_PROVEEDOR_IA", "simulado")
    monkeypatch.delenv("RAD_PROYECTO_GCP", raising=False)
    cerrado = io.BytesIO()
    frase = "Dictamen de la trabajadora notificado por la junta."
    with pikepdf.open(io.BytesIO(_pdf_institucional("JUNTA FICTICIA", "900.000.000-1", "DICTAMEN",
                                                    [("parrafo", frase)]))) as documento:
        documento.save(cerrado, encryption=pikepdf.Encryption(user="1000456123", owner="otra"))
    interno = EmailMessage(policy=SMTP)
    interno["From"], interno["Subject"] = "Junta Ficticia <junta@junta-ficticia.example>", "Notificación del dictamen"
    interno.set_content("Se notifica el dictamen adjunto.")
    interno.add_attachment(cerrado.getvalue(), maintype="application", subtype="pdf", filename="dictamen.pdf")
    sellos = b"".join(b"ARC-Seal: i=%d; b=%s\r\n" % (i, b"QUJD" * 400) for i in range(4))
    externo = EmailMessage(policy=SMTP)
    externo["From"], externo["Subject"] = "Empresa <a@empresa-ficticia.example>", "Reenvío"
    externo.set_content(CUERPO)
    externo.add_attachment(sellos + interno.as_bytes(), maintype="application", subtype="octet-stream",
                           filename="NOTIFICACION.eml")
    (tmp_path / "casos" / "CASO").mkdir(parents=True)
    (tmp_path / "casos" / "CASO" / "mensaje.eml").write_bytes(externo.as_bytes())
    motor = Motor(tmp_path / "trabajo", casos_externos=tmp_path / "casos")
    corrida = motor.procesar(next(iter(motor.casos)), esperar=True)
    documentos = corrida.resultado["documentos"]
    anexo = next(d for k, d in documentos.items() if d["nombre"] == "NOTIFICACION.eml")
    dentro = documentos[f"{anexo['id']}:1"]
    assert anexo["tipo"] == "Correo" and anexo["lectura"]["texto"] == "Leído"
    assert dentro["nombre"] == "dictamen.pdf" and dentro["dentro_de"] == "NOTIFICACION.eml"
    texto = anexo["paginas"][0]["fragmentos"][0]["texto"]
    assert texto.startswith("De: Junta Ficticia <junta@junta-ficticia.example>") and "ARC-Seal" not in texto
    imagen = dentro["paginas"][0]["imagen"]
    assert ":" not in imagen and motor.imagen(corrida.id, imagen).is_file()
    assert motor.ubicar(corrida.id, dentro["id"], 1, frase, None)["estado"] != "no_ubicada"
    assert "1000456123" not in json.dumps(motor.eventos(corrida), ensure_ascii=False, default=str)


def test_todas_las_paginas_se_pueden_ver(tmp_path, monkeypatch):
    """Un escaneado largo: las primeras páginas quedan dibujadas y las demás se dibujan al abrirlas."""
    from PIL import Image, ImageDraw
    monkeypatch.setenv("RAD_AMBIENTE", "local")
    monkeypatch.setenv("RAD_PROVEEDOR_IA", "simulado")
    hojas = []
    for n in range(15):
        hoja = Image.new("L", (600, 200), 255)
        ImageDraw.Draw(hoja).text((20, 80), f"Documento del expediente, hoja {n + 1}", fill=0)
        hojas.append(hoja)
    carpeta = tmp_path / "casos" / "CASO"
    carpeta.mkdir(parents=True)
    hojas[0].save(tmp_path / "e.tif", save_all=True, append_images=hojas[1:])
    msg = EmailMessage(policy=SMTP)
    msg["From"], msg["Subject"] = "Empresa <a@empresa-ficticia.example>", "Expediente"
    msg.set_content(CUERPO)
    msg.add_attachment((tmp_path / "e.tif").read_bytes(), maintype="image", subtype="tiff", filename="expediente.tif")
    (carpeta / "mensaje.eml").write_bytes(msg.as_bytes())
    motor = Motor(tmp_path / "trabajo", casos_externos=tmp_path / "casos")
    corrida = motor.procesar(next(iter(motor.casos)), esperar=True)
    doc = next(d for d in corrida.resultado["documentos"].values() if d["nombre"] == "expediente.tif")
    assert len(doc["paginas"]) == 15 and all(p["imagen"] for p in doc["paginas"])
    ultima = doc["paginas"][-1]
    assert not (corrida.carpeta / "vista" / ultima["imagen"]).is_file()
    assert motor.imagen(corrida.id, ultima["miniatura"]).is_file() and motor.imagen(corrida.id, ultima["imagen"]).is_file()
    assert not motor.imagen(corrida.id, "otro-99.png").is_file()


def test_el_resultado_no_espera_los_dibujos_y_cualquier_pagina_se_abre(tmp_path, monkeypatch):
    motor = Motor(tmp_path / "t")
    caso = next(c.id for c in motor.casos.values() if c.resumen.get("adjuntos"))
    libre, adelantar = threading.Event(), motor._adelantar_paginas
    monkeypatch.setattr(motor, "_adelantar_paginas", lambda c: (libre.wait(60), adelantar(c)))
    corrida = motor.procesar(caso, esperar=True)
    imagenes = [(p["imagen"], p["miniatura"]) for d in corrida.resultado["documentos"].values() for p in d["paginas"] if p["imagen"]]
    assert corrida.estado == "terminada" and imagenes
    carpeta = corrida.carpeta / "vista"
    assert not any((carpeta / i).is_file() for i, _ in imagenes[1:])
    assert motor.imagen(corrida.id, imagenes[-1][0]).is_file()
    libre.set()
    limite = time.monotonic() + 60
    while not all((carpeta / a).is_file() for par in imagenes for a in par):
        assert time.monotonic() < limite
        time.sleep(0.05)
    assert not list(carpeta.glob(".*"))


def test_la_pantalla_dice_en_cuantos_documentos_esta_un_dato():
    dato = {"campo": "telefono_afectado", "valor": "3005550101", "fuente": "institucional", "documentos": 3,
            "otros_valores": ["3112223344"]}
    estado = presentacion.estado_dato(dato, {}, {})
    assert estado["codigo"] != "revisar"
    assert "Está en 3 documentos" in estado["linea"] and "otro: 3112223344" in estado["linea"]
