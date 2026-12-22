"""Los buzones conectados: lista al día, varios a la vez, y nada se radica ni se mueve con los interruptores apagados."""
from __future__ import annotations

import json
import shutil
import threading
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.policy import SMTP

import httpx
import pytest

from demo.buzon import PRINCIPAL, Buzones
from demo.llaves import LlaveApagada, Llaves
from demo.motor import Motor
from demo.radicacion_real import NoSeRadica, RadicacionReal, Registro, SalidaConLlave
from demo.servidor import ENCABEZADO_SESION, crear_servidor
from radicacion.adaptadores.buzon_lectura import BuzonLectura
from tests.microsoft_falso import MicrosoftFalso
from tests.unit import sgdea_apoyo as apoyo

pytestmark = pytest.mark.skipif(shutil.which("tesseract") is None, reason="requiere Tesseract (OCR real)")


def _correo(asunto: str, mensaje_id: str | None = None) -> bytes:
    m = EmailMessage(policy=SMTP)
    m["From"], m["To"], m["Subject"] = "Ana Ficticia <ana@ficticio.example>", "radicacion@ficticio.example", asunto
    if mensaje_id:
        m["Message-ID"] = mensaje_id
    m["Date"] = "Tue, 01 Dec 2026 10:00:00 -0500"
    m.set_content("Solicito la calificación de Luisa Sintética Uno, C.C. 1000000012, siniestro 600000012.")
    m.add_attachment(b"Siniestro 600000012", maintype="text", subtype="plain", filename="soporte.txt")
    return m.as_bytes()


def _hasta(condicion, limite: float = 20) -> None:
    fin = time.monotonic() + limite
    while not condicion():
        assert time.monotonic() < fin
        time.sleep(0.02)


@pytest.fixture()
def conectado(tmp_path):
    yield from _demo(tmp_path, con_clave=False)


@pytest.fixture()
def operacion(tmp_path):
    yield from _demo(tmp_path, con_clave=True)


def _demo(tmp_path, *, con_clave: bool):
    falso = MicrosoftFalso(por_pagina=40)
    gestor = apoyo.SGDEAFalso()
    for k in range(120):
        falso.llega(f"m{k}", _correo(f"Solicitud {k}"), asunto=f"Solicitud {k}", adjuntos=("soporte.txt",),
                    fecha=f"2026-12-01T{k // 60:02d}:{k % 60:02d}:00Z")
    falso.llega("ml", _correo("Otra carpeta"), carpeta="c-ml", asunto="Otra carpeta")
    casos = tmp_path / "casos"
    (casos / "guardado").mkdir(parents=True)
    (casos / "guardado" / "mensaje.eml").write_bytes(_correo("Guardado"))

    def abrir() -> Motor:
        llaves = Llaves(tmp_path / "interruptores.jsonl")
        buzon = Buzones("org", ("a", "b"), tmp_path / "permisos", tmp_path / "trabajo" / "buzon", llaves,
                        http=falso.http, revisar_s=0.05)
        if con_clave:
            buzon.con_clave("ml@ficticio.example", "app", "clave")
        real = RadicacionReal(llaves, Registro(tmp_path / "radicaciones.json"), apoyo.config(), 77,
                              transporte=httpx.MockTransport(gestor)) if con_clave else None
        motor = Motor(tmp_path / "trabajo", casos_externos=casos, buzon=buzon, llaves=llaves, radicacion_real=real)
        buzon.iniciar()
        return motor
    motor = abrir()
    servidor = crear_servidor(motor, "127.0.0.1", 0)
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{servidor.server_address[1]}"

    def pedir(ruta: str, metodo: str = "GET", **encabezados) -> dict:
        encabezados = {ENCABEZADO_SESION: servidor.sesion, **encabezados}
        with urllib.request.urlopen(urllib.request.Request(base + ruta, method=metodo, headers=encabezados), timeout=60) as r:
            return json.load(r)
    motor.gestor_falso = gestor
    pedir.base = base
    _SESIONES[base] = servidor.sesion
    yield falso, motor, pedir, abrir
    servidor.shutdown()
    motor.buzon.detener()
    motor.gestor.detener()


def test_del_ingreso_a_procesar_un_correo_real(conectado):
    falso, motor, pedir, abrir = conectado
    antes = pedir("/api/estado")
    assert [m["asunto"] for m in antes["bandeja"]] == ["Guardado"] and not antes["buzon"]["conectado"]
    ingreso = pedir("/api/buzon/agregar", "POST")["ingreso"]
    assert ingreso["codigo"] == "COD-A" and pedir("/api/buzon/agregar", "POST")["ingreso"] == ingreso
    assert pedir("/api/buzon/otra", "POST")["ingreso"]["codigo"] == "COD-B"
    falso.entro.set()
    _hasta(lambda: motor.buzon.activo and motor.buzon.activo.completa)
    _hasta(lambda: all(m["adjuntos"] for m in pedir("/api/estado")["bandeja"]))
    g = pedir("/api/estado")
    assert (len(g["bandeja"]), g["coinciden"], g["resumen"]["total"], g["resumen"]["con_anexos"]) == (50, 120, 120, 120)
    assert g["bandeja"][0]["asunto"] == "Solicitud 119" and g["bandeja"][0]["adjuntos"][0]["nombre"] == "soporte.txt"
    assert len(pedir("/api/estado?cantidad=500")["bandeja"]) == 120
    assert [m["asunto"] for m in pedir("/api/estado?buscar=solicitud%20107")["bandeja"]] == ["Solicitud 107"]

    falso.llega("nuevo", _correo("Recién llegado"), asunto="Recién llegado", fecha="2026-12-02T10:00:00Z")
    falso.sale("m5")
    _hasta(lambda: pedir("/api/estado")["bandeja"][0]["asunto"] == "Recién llegado")
    assert pedir("/api/estado")["resumen"]["total"] == 120

    caso = pedir("/api/estado")["bandeja"][0]["id"]
    corridas = []
    hilos = [threading.Thread(target=lambda: corridas.append(pedir(f"/api/procesar/{caso}", "POST")["corrida"])) for _ in range(10)]
    [h.start() for h in hilos]
    [h.join() for h in hilos]
    assert len(set(corridas)) == 1 and sum(u.endswith("/nuevo/$value") for _, u in falso.peticiones) == 1
    motor.gestor.esperar(motor.corridas[corridas[0]].trabajo_id, 120)
    hecha = pedir(f"/api/corridas/{corridas[0]}")
    assert hecha["estado"] == "terminada" and hecha["mensaje"]["asunto"] == "Recién llegado"
    assert hecha["resultado"]["correo"]["adjuntos"][0]["nombre"] == "soporte.txt"
    assert pedir("/api/estado")["bandeja"][0]["corrida"] == corridas[0]
    assert {m for m, u in falso.peticiones if "graph" in u} == {"GET"}

    ml = next(c["id"] for c in g["buzon"]["activo"]["carpetas"] if "Radicación" in c["nombre"])
    pedir(f"/api/buzon/carpeta?id={ml}", "POST")
    _hasta(lambda: motor.buzon.activo and motor.buzon.activo.completa)
    assert [m["asunto"] for m in pedir("/api/estado")["bandeja"]] == ["Otra carpeta"]

    otro = abrir()
    assert caso in otro.casos and otro.buzon.conectado
    otro.buzon.detener()
    otro.gestor.detener()
    assert [m["asunto"] for m in pedir("/api/estado?guardados=si")["bandeja"]] == ["Guardado"]
    cuenta = g["buzon"]["activo"]["id"]
    assert not pedir(f"/api/buzon/desconectar?id={cuenta}", "POST")["conectado"]
    assert [m["asunto"] for m in pedir("/api/estado")["bandeja"]] == ["Guardado"]


def test_si_el_permiso_vence_o_el_marcador_caduca_se_recupera_o_lo_dice(conectado):
    falso, motor, pedir, _ = conectado
    pedir("/api/buzon/agregar", "POST")
    falso.entro.set()
    _hasta(lambda: motor.buzon.activo and motor.buzon.activo.completa)
    falso.mensajes["c-entrada"].pop()
    falso.marcador_vencido = True
    _hasta(lambda: pedir("/api/estado")["resumen"]["total"] == 119)
    falso.permiso_vencido = True
    falso.validos.clear()
    _hasta(lambda: not motor.buzon.conectado)
    _hasta(lambda: "conectar el buzón de nuevo" in (pedir("/api/estado")["buzon"]["activo"]["error"] or ""))


def test_otra_pagina_del_navegador_no_puede_leer_la_bandeja(conectado):
    _, _, pedir, _ = conectado
    for encabezados in ({"Host": "otro.example"}, {"Sec-Fetch-Site": "cross-site"}):
        with pytest.raises(urllib.error.HTTPError) as error:
            pedir("/api/estado", **encabezados)
        assert error.value.code == 403


def _rechaza(pedir, ruta: str, texto: str) -> None:
    with pytest.raises(urllib.error.HTTPError) as error:
        pedir(ruta, "POST")
    assert error.value.code == 409 and texto in json.load(error.value)["error"]


def _procesado(falso, motor, pedir) -> tuple[str, str]:
    _hasta(lambda: motor.buzon.activo.completa)
    caso = pedir("/api/estado")["bandeja"][0]["id"]
    corrida = pedir(f"/api/procesar/{caso}", "POST")["corrida"]
    motor.gestor.esperar(motor.corridas[corrida].trabajo_id, 120)
    return caso, corrida


def _completar(motor, corrida: str) -> None:
    """Deja el caso con todos los datos, como si la persona hubiera confirmado los que faltaban."""
    contexto = motor._contexto(motor.corridas[corrida])
    kb, sid = contexto["ensamblado"].kb, contexto["solicitud_id"]
    listo, version = apoyo.caso(solicitud_id=sid), kb.obtener_caso(sid).version
    listo.version = version
    kb.guardar_caso(listo)


def _escrituras(falso) -> list[str]:
    return [u for m, u in falso.peticiones if m != "GET" and "graph" in u]


def test_varios_buzones_a_la_vez(operacion):
    falso, motor, pedir, abrir = operacion
    falso.ajeno = MicrosoftFalso(por_pagina=40)
    falso.ajeno.llega("z", _correo("Del otro buzón"), asunto="Del otro buzón")
    _hasta(lambda: motor.buzon.activo.completa)
    assert pedir("/api/estado")["resumen"]["total"] == 120 and not falso.entro.is_set()

    pedir("/api/buzon/agregar", "POST")
    falso.entro.set()
    _hasta(lambda: len(pedir("/api/estado")["buzon"]["lista"]) == 2)
    _hasta(lambda: motor.buzon.activo.id != PRINCIPAL and motor.buzon.activo.completa)
    g = pedir("/api/estado")
    otro = g["buzon"]["activo"]["id"]
    assert [m["asunto"] for m in g["bandeja"]] == ["Del otro buzón"] and g["buzon"]["activo"]["cuenta"] == falso.cuenta
    caso, corrida = _procesado(falso, motor, pedir)
    motor.llaves.impedimentos.clear()
    motor.llaves.poner("mover", True)
    _rechaza(pedir, f"/api/corridas/{corrida}/mover", "Elija primero")
    assert not pedir(f"/api/corridas/{corrida}")["radicacion"]["correo"]["se_puede"]

    pedir(f"/api/buzon/ver?id={PRINCIPAL}", "POST")
    assert pedir("/api/estado")["resumen"]["total"] == 120
    pedir(f"/api/buzon/desconectar?id={otro}", "POST")
    assert [b["conectado"] for b in pedir("/api/estado")["buzon"]["lista"]] == [True, False]
    falso.entro.clear()
    assert pedir(f"/api/buzon/reconectar?id={otro}", "POST")["ingreso"]["codigo"] == "COD-A"
    falso.entro.set()
    _hasta(lambda: [b["conectado"] for b in pedir("/api/estado")["buzon"]["lista"]] == [True, True])

    pedir(f"/api/buzon/desconectar?id={PRINCIPAL}", "POST")
    vuelto = abrir()
    assert [(b.id == PRINCIPAL, b.conectado) for b in vuelto.buzon.buzones.values()] == [(True, False), (False, True)]
    vuelto.buzon.detener()
    vuelto.gestor.detener()
    assert pedir(f"/api/buzon/reconectar?id={PRINCIPAL}", "POST")["ingreso"] is None
    assert len(pedir(f"/api/buzon/quitar?id={otro}", "POST")["lista"]) == 1
    assert not list((motor.dir.parent / "permisos").glob(f"{otro}*")) and caso in motor.casos
    _hasta(lambda: motor.buzon.activo.completa)


def test_con_los_interruptores_apagados_no_sale_nada(operacion):
    falso, motor, pedir, _ = operacion
    caso, corrida = _procesado(falso, motor, pedir)
    _completar(motor, corrida)
    assert {k: v["activa"] for k, v in pedir("/api/llaves").items()} == {"automatico": False, "radicar": False,
                                                                              "mover": False}
    _rechaza(pedir, f"/api/corridas/{corrida}/radicar", "está apagado")
    _rechaza(pedir, "/api/llaves/mover?activa=si", "Elija primero la carpeta")
    pedir("/api/buzon/destino?id=c-ml", "POST")
    _rechaza(pedir, f"/api/corridas/{corrida}/mover", "está apagado")
    assert motor.gestor_falso.llamadas == [] and _escrituras(falso) == [] and motor.radicaciones.de(caso) is None


def test_radica_una_sola_vez_mueve_y_se_puede_devolver(operacion):
    falso, motor, pedir, abrir = operacion
    caso, corrida = _procesado(falso, motor, pedir)
    _completar(motor, corrida)
    pedir("/api/buzon/destino?id=c-ml", "POST")
    pedir("/api/llaves/radicar?activa=si", "POST")
    pedir("/api/llaves/mover?activa=si", "POST")
    salidas = []
    radicar = motor.gestor_falso.colas[("POST", apoyo.RUTA_RADICAR)][0]
    motor.gestor_falso.en("POST", apoyo.RUTA_RADICAR, lambda p: time.sleep(0.5) or radicar(p))

    def tocar():
        try:
            salidas.append(pedir(f"/api/corridas/{corrida}/radicar", "POST")["numero"])
        except urllib.error.HTTPError:
            salidas.append(None)
    hilos = [threading.Thread(target=tocar) for _ in range(12)]
    [h.start() for h in hilos]
    [h.join() for h in hilos]
    gestor = motor.gestor_falso
    assert [s for s in salidas if s] == [apoyo.NUMERO] and len(gestor.a("POST", apoyo.RUTA_RADICAR)) == 1
    estado = pedir(f"/api/corridas/{corrida}")["radicacion"]
    assert estado["estado"] == "radicado" and estado["correo"]["movido_a"].endswith("Radicación")
    assert estado["anexos_pendientes"] == 0 and len(_escrituras(falso)) == 1 and falso._ubicar("m119")[0] == "c-ml"
    _rechaza(pedir, f"/api/corridas/{corrida}/radicar", apoyo.NUMERO)

    otra = pedir(f"/api/procesar/{caso}?despues_de={corrida}", "POST")["corrida"]
    motor.gestor.esperar(motor.corridas[otra].trabajo_id, 120)
    _rechaza(pedir, f"/api/corridas/{otra}/radicar", "ya se radicó")
    _rechaza(pedir, f"/api/corridas/{corrida}/radicar", "más reciente")
    pedir(f"/api/corridas/{otra}/devolver", "POST")
    assert falso._ubicar("m119")[0] == "c-entrada"

    reinicio = abrir()
    assert not any(v["activa"] for v in reinicio.llaves.estado().values())
    assert reinicio.radicaciones.de(caso)["numero"] == apoyo.NUMERO
    reinicio.buzon.detener()
    reinicio.gestor.detener()


def test_apagar_mientras_se_prepara_frena_el_envio_y_apagar_despues_no_lo_deja_a_medias(operacion):
    falso, motor, pedir, _ = operacion
    caso, corrida = _procesado(falso, motor, pedir)
    _completar(motor, corrida)
    gestor = motor.gestor_falso
    pedir("/api/llaves/radicar?activa=si", "POST")

    def apagar_y_dar_acceso(_):
        motor.llaves.poner("radicar", False)
        return httpx.Response(200, json={"access_token": "t", "expires_in": 300})
    gestor.respuesta_token = apagar_y_dar_acceso
    _rechaza(pedir, f"/api/corridas/{corrida}/radicar", "está apagado")
    assert gestor.llamadas == [] and pedir(f"/api/corridas/{corrida}")["radicacion"]["estado"] == "sin_radicar"

    gestor.respuesta_token = None
    radicar = gestor.colas[("POST", apoyo.RUTA_RADICAR)][0]

    def radicar_y_apagar(peticion):
        motor.llaves.poner("radicar", False)
        return radicar(peticion)
    gestor.en("POST", apoyo.RUTA_RADICAR, radicar_y_apagar)
    gestor.guardar_adjuntos = False
    pedir("/api/llaves/radicar?activa=si", "POST")
    hecho = pedir(f"/api/corridas/{corrida}/radicar", "POST")
    assert (hecho["estado"], hecho["numero"], hecho["anexos_pendientes"]) == ("radicado", apoyo.NUMERO, 0)
    assert len(gestor.a("POST", "/trazabilidad/crear")) == 1 and _escrituras(falso) == []


def test_una_respuesta_perdida_no_se_repite_sola(operacion):
    falso, motor, pedir, abrir = operacion
    caso, corrida = _procesado(falso, motor, pedir)
    _completar(motor, corrida)
    gestor = motor.gestor_falso
    gestor.en("POST", apoyo.RUTA_RADICAR, apoyo.falla(httpx.ReadTimeout))
    pedir("/api/llaves/radicar?activa=si", "POST")
    assert pedir(f"/api/corridas/{corrida}/radicar", "POST")["estado"] == "por_verificar"
    _rechaza(pedir, f"/api/corridas/{corrida}/radicar", "búsquelo")
    assert len(gestor.a("POST", apoyo.RUTA_RADICAR)) == 1
    assert pedir(f"/api/corridas/{corrida}/liberar", "POST")["estado"] == "sin_radicar"


def test_un_corte_en_pleno_envio_queda_por_verificar(tmp_path):
    Registro(tmp_path / "r.json").apartar("caso")
    assert Registro(tmp_path / "r.json").de("caso")["estado"] == "por_verificar"


def test_un_caso_del_historico_no_se_radica(operacion):
    _, motor, pedir, _ = operacion
    corrida = motor.procesar("guardado", esperar=True)
    pedir("/api/llaves/radicar?activa=si", "POST")
    _rechaza(pedir, f"/api/corridas/{corrida.id}/radicar", "histórico")
    assert motor.gestor_falso.llamadas == []


def _ahora(mas_s: int = 1) -> str:
    return (datetime.now(UTC) + timedelta(seconds=mas_s)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _asuntos_hechos(motor) -> list[str]:
    return sorted(motor.casos[c.caso_id].resumen["asunto"] for c in motor.corridas.values()
                  if c.estado == "terminada" and motor.casos[c.caso_id].origen == "buzon")


def _rapido(falso, motor) -> None:
    """El automático revisa seguido y el buzón empieza sin correos por procesar."""
    falso.mensajes["c-entrada"].clear()
    motor.automatico._revisar_s = motor.automatico._pausa_s = 0.05


def _con_freno(motor, monkeypatch) -> tuple[threading.Event, threading.Event]:
    """Cada lectura avisa que terminó y espera a que se suelte el freno antes de pasar a la IA."""
    leida, libre, recepcion = threading.Event(), threading.Event(), Motor._recepcion

    def leer(cfg):
        solicitud = recepcion(cfg)
        leida.set()
        libre.wait(60)
        return solicitud
    monkeypatch.setattr(motor, "_recepcion", leer)
    return leida, libre


def test_el_proceso_automatico_toma_lo_pendiente_y_lo_que_llega_sin_radicar_ni_mover(operacion):
    falso, motor, pedir, _ = operacion
    _rapido(falso, motor)
    _hasta(lambda: motor.buzon.activo.completa)
    pedir("/api/buzon/carpeta?id=c-ml", "POST")
    falso.llega("antes", _correo("Antes de encender"), asunto="Antes de encender", fecha=_ahora(-5))
    time.sleep(0.3)
    assert len(motor.corridas) == 0 and not pedir("/api/estado")["automatico"]["activo"]

    pedir("/api/llaves/automatico?activa=si", "POST")
    for k in range(3):
        falso.llega(f"nuevo{k}", _correo(f"Nuevo {k}"), asunto=f"Nuevo {k}", fecha=_ahora(k + 1))
    _hasta(lambda: pedir("/api/estado")["automatico"]["hechos"] == 4, 120)
    time.sleep(0.5)
    estado = pedir("/api/estado")["automatico"]
    assert _asuntos_hechos(motor) == ["Antes de encender", "Nuevo 0", "Nuevo 1", "Nuevo 2"] and len(motor.corridas) == 4
    assert (estado["en_espera"], estado["sin_terminar"], estado["error"]) == (0, 0, None)
    assert motor.gestor_falso.llamadas == [] and _escrituras(falso) == []

    pedir("/api/llaves/automatico?activa=no", "POST")
    falso.llega("tarde", _correo("Ya apagado"), asunto="Ya apagado", fecha=_ahora(4))
    time.sleep(0.4)
    assert len(motor.corridas) == 4


def test_encender_toma_lo_pendiente_del_buzon_y_nunca_los_casos_guardados(operacion):
    falso, motor, pedir, _ = operacion
    _rapido(falso, motor)
    guardados = {m["id"] for m in pedir("/api/estado?guardados=si&cantidad=200")["bandeja"]}
    falso.llega("ayer", _correo("De ayer"), asunto="De ayer", fecha=_ahora(-86400))
    falso.llega("hoy", _correo("De hoy"), asunto="De hoy", fecha=_ahora(-60))
    pedir("/api/llaves/automatico?activa=si", "POST")
    _hasta(lambda: pedir("/api/estado")["automatico"]["hechos"] == 2, 120)
    time.sleep(0.5)
    assert sorted(_asuntos_hechos(motor)) == ["De ayer", "De hoy"] and len(motor.corridas) == 2
    assert guardados and not guardados & {c.caso_id for c in motor.corridas.values()}
    pedir("/api/llaves/automatico?activa=no", "POST")


def test_apagar_el_automatico_mientras_lee_no_gasta_ia_y_despues_se_puede_procesar(operacion, monkeypatch):
    falso, motor, pedir, _ = operacion
    _rapido(falso, motor)
    leida, libre = _con_freno(motor, monkeypatch)
    pedir("/api/llaves/automatico?activa=si", "POST")
    falso.llega("uno", _correo("Uno"), asunto="Uno", fecha=_ahora())
    assert leida.wait(60)
    detenida = next(iter(motor.corridas.values()))
    pedir("/api/llaves/automatico?activa=no", "POST")
    libre.set()
    _hasta(lambda: motor.gestor.registro.trabajo(detenida.trabajo_id).estado.value == "cancelado")
    assert motor.vigente(detenida.caso_id) is None and detenida.detenida and detenida.resultado is None

    def preguntas(c) -> int:
        return sum(e.tipo.startswith("ia") for e in motor.gestor.registro.eventos(c.trabajo_id, limite=5000))
    assert preguntas(detenida) == 0

    corrida = pedir(f"/api/procesar/{detenida.caso_id}", "POST")["corrida"]
    assert corrida != detenida.id
    motor.gestor.esperar(motor.corridas[corrida].trabajo_id, 120)
    assert motor.corridas[corrida].estado == "terminada" and preguntas(motor.corridas[corrida]) > 0


def test_el_automatico_lleva_varios_a_la_vez_y_la_bandeja_los_muestra_en_orden(operacion, monkeypatch):
    falso, motor, pedir, _ = operacion
    _rapido(falso, motor)
    _, libre = _con_freno(motor, monkeypatch)
    _hasta(lambda: motor.buzon.activo.completa)
    pedir("/api/llaves/automatico?activa=si", "POST")
    for k in range(7):
        falso.llega(f"v{k}", _correo(f"Varios {k}"), asunto=f"Varios {k}", fecha=_ahora(k + 1))
    _hasta(lambda: pedir("/api/estado")["automatico"]["en_proceso"] == motor.cupos.maximo == 5)
    _hasta(lambda: motor.cupos.en_uso == 5)
    time.sleep(0.2)
    assert len(motor.corridas) == 5
    assert sorted(motor.casos[c.caso_id].resumen["asunto"] for c in motor.corridas.values()) == [
        f"Varios {k}" for k in range(5)]
    libre.set()
    _hasta(lambda: pedir("/api/estado")["automatico"]["hechos"] == 7, 180)
    pedir("/api/llaves/automatico?activa=no", "POST")
    assert motor.cupos.en_uso == 0 and len(motor.corridas) == 7
    assert motor.gestor_falso.llamadas == [] and _escrituras(falso) == []


def test_el_automatico_descarga_varios_a_la_vez_y_se_ven_desde_que_se_toman(operacion, monkeypatch):
    falso, motor, pedir, _ = operacion
    _rapido(falso, motor)
    _hasta(lambda: motor.buzon.activo.completa)
    libre, bajando, original = threading.Event(), [], BuzonLectura.mensaje

    def lento(lectura, mensaje_id):
        bajando.append(mensaje_id)
        libre.wait(30)
        return original(lectura, mensaje_id)

    monkeypatch.setattr(BuzonLectura, "mensaje", lento)
    for k in range(7):
        falso.llega(f"v{k}", _correo(f"Varios {k}"), asunto=f"Varios {k}", fecha=_ahora(k + 1))
    _hasta(lambda: any(m["asunto"] == "Varios 6" for m in pedir("/api/estado")["bandeja"]))
    pedir("/api/llaves/automatico?activa=si", "POST")
    try:
        _hasta(lambda: len(bajando) == 5)
        time.sleep(0.2)
        estado = pedir("/api/estado")
        assert len(bajando) == 5 and estado["automatico"]["en_proceso"] == 5 and estado["grupos"]["en_curso"] == 5
        assert [m["asunto"] for m in estado["bandeja"] if m["en_curso"]] == [f"Varios {k}" for k in (4, 3, 2, 1, 0)]
    finally:
        pedir("/api/llaves/automatico?activa=no", "POST")
        libre.set()
    _hasta(lambda: not motor.automatico.estado()["en_proceso"])


def test_si_una_persona_pide_el_que_va_en_automatico_se_comparte_y_apagar_no_se_lo_quita(operacion, monkeypatch):
    falso, motor, pedir, _ = operacion
    _rapido(falso, motor)
    leida, libre = _con_freno(motor, monkeypatch)
    pedir("/api/llaves/automatico?activa=si", "POST")
    falso.llega("uno", _correo("Uno"), asunto="Uno", fecha=_ahora())
    assert leida.wait(60)
    automatica = next(iter(motor.corridas.values()))
    assert {pedir(f"/api/procesar/{automatica.caso_id}", "POST")["corrida"] for _ in range(5)} == {automatica.id}
    pedir("/api/llaves/automatico?activa=no", "POST")
    libre.set()
    motor.gestor.esperar(automatica.trabajo_id, 120)
    assert automatica.estado == "terminada" and len(motor.corridas) == 1


def test_sin_ia_el_automatico_reintenta_con_pausa_y_no_se_queda_en_un_correo(operacion, monkeypatch):
    falso, motor, pedir, _ = operacion
    _rapido(falso, motor)
    sin_ia = motor.sin_ia
    monkeypatch.setattr(motor, "sin_ia", lambda c: motor.casos[c.caso_id].resumen["asunto"] == "Malo" or sin_ia(c))
    pedir("/api/llaves/automatico?activa=si", "POST")
    falso.llega("malo", _correo("Malo"), asunto="Malo", fecha=_ahora(1))
    falso.llega("bueno", _correo("Bueno"), asunto="Bueno", fecha=_ahora(2))
    _hasta(lambda: pedir("/api/estado")["automatico"]["sin_terminar"] == 1, 180)
    time.sleep(0.4)
    assert _asuntos_hechos(motor) == ["Bueno", "Malo", "Malo", "Malo"]
    assert pedir("/api/estado")["automatico"]["hechos"] == 1
    pedir("/api/llaves/automatico?activa=no", "POST")


def test_las_copias_de_un_correo_se_procesan_y_se_radican_una_sola_vez(operacion):
    falso, motor, pedir, _ = operacion
    falso.llega("a", _correo("Repetido", "<uno@ficticio.example>"), asunto="Repetido", fecha="2026-12-03T10:00:00Z")
    falso.llega("b", _correo("Repetido", "<uno@ficticio.example>"), asunto="Repetido", fecha="2026-12-03T10:00:01Z")
    falso.llega("c", _correo("Repetido", "<dos@ficticio.example>"), asunto="Repetido", fecha="2026-12-03T10:00:02Z")
    _hasta(lambda: pedir("/api/estado")["bandeja"][0]["recibido"] == "2026-12-03T10:00:02Z")
    c, b, a = [m["id"] for m in pedir("/api/estado")["bandeja"][:3]]
    salidas: list[str] = []
    hilos = [threading.Thread(target=lambda x=x: salidas.append(pedir(f"/api/procesar/{x}", "POST")["corrida"]))
             for x in (a, b) * 4]
    [h.start() for h in hilos]
    [h.join() for h in hilos]
    assert len(set(salidas)) == 1 and len(motor.corridas) == 1
    motor.gestor.esperar(motor.corridas[salidas[0]].trabajo_id, 120)
    assert pedir(f"/api/procesar/{c}", "POST")["corrida"] not in salidas
    assert [m["corrida"] for m in pedir("/api/estado")["bandeja"][1:3]] == [salidas[0]] * 2

    registro = motor.radicaciones
    registro.apartar("x", "huella")
    with pytest.raises(NoSeRadica, match="Otra copia"):
        registro.apartar("y", "huella")
    registro.anotar("x", {"estado": "radicado", "numero": "ENT1", "resultado": {}})
    with pytest.raises(NoSeRadica, match="ENT1"):
        registro.apartar("y", "huella")
    registro.apartar("z", "otra")


def test_dos_clics_a_la_vez_descargan_el_correo_una_sola_vez(operacion, monkeypatch):
    falso, motor, pedir, _ = operacion
    _hasta(lambda: motor.buzon.activo.completa)
    caso, sumar = pedir("/api/estado")["bandeja"][0]["id"], motor._sumar
    monkeypatch.setattr(motor, "_sumar", lambda c: (time.sleep(0.3), sumar(c)))
    hilos = [threading.Thread(target=lambda: motor.procesar(caso)) for _ in range(10)]
    [h.start() for h in hilos]
    [h.join() for h in hilos]
    assert sum(u.endswith("/$value") for _, u in falso.peticiones) == 1 and len(motor.corridas) == 1


def test_dos_servidores_no_comparten_la_carpeta_de_trabajo(tmp_path):
    pytest.importorskip("fcntl")
    from demo.__main__ import _reservar

    primera = _reservar(tmp_path / "t")
    assert primera is not None and _reservar(tmp_path / "t") is None
    primera.close()
    assert _reservar(tmp_path / "t") is not None


def test_mientras_se_cargan_soportes_solo_salen_la_carga_y_su_confirmacion(tmp_path):
    llaves = Llaves(tmp_path / "interruptores.jsonl")
    salida = SalidaConLlave(llaves, frozenset({apoyo.RUTA_RADICAR}), apoyo.TOKEN_URL,
                            httpx.MockTransport(lambda r: httpx.Response(200)),
                            ruta_reserva=apoyo.RUTA_PRESIGN, ruta_confirmacion=apoyo.RUTA_CONFIRMAR)
    cliente = httpx.Client(transport=salida)
    with pytest.raises(LlaveApagada):
        cliente.post(apoyo.URL + apoyo.RUTA_PRESIGN)
    llaves.poner("radicar", True)
    cliente.post(apoyo.URL + apoyo.RUTA_PRESIGN)
    cliente.put(apoyo.ALMACEN_FIRMADO + "st-1")
    cliente.post(apoyo.URL + apoyo.RUTA_CONFIRMAR)
    for metodo, url in (("POST", "https://cualquiera.example/otra"), ("POST", apoyo.URL + "/trazabilidad/crear")):
        with pytest.raises(LlaveApagada):
            cliente.request(metodo, url)
    llaves.poner("radicar", False)
    with pytest.raises(LlaveApagada):
        cliente.post(apoyo.URL + apoyo.RUTA_RADICAR)


_SESIONES: dict[str, str] = {}


def _corregir(pedir_base: str, corrida: str, campo: str, valor) -> tuple[int, dict]:
    cuerpo = json.dumps({"campo": campo, "valor": valor}).encode()
    pedido = urllib.request.Request(f"{pedir_base}/api/corridas/{corrida}/campo", data=cuerpo, method="POST",
                                    headers={"Content-Type": "application/json",
                                             ENCABEZADO_SESION: _SESIONES[pedir_base]})
    try:
        with urllib.request.urlopen(pedido, timeout=30) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as error:
        return error.code, json.load(error)


def test_la_persona_corrige_un_dato_y_se_radica_con_lo_corregido(operacion):
    falso, motor, pedir, _ = operacion
    _, corrida = _procesado(falso, motor, pedir)
    _completar(motor, corrida)
    base = pedir.base
    assert _corregir(base, corrida, "correo_afectado", "no es un correo")[0] == 422
    assert _corregir(base, corrida, "referencia_interna", "x")[0] == 422
    estado, r = _corregir(base, corrida, "telefono_afectado", "300 123 4567")
    assert estado == 200 and r["ediciones"]["telefono_afectado"]["valor"] == "3001234567"
    assert pedir(f"/api/corridas/{corrida}")["ediciones"]["telefono_afectado"]["valor"] == "3001234567"
    assert _corregir(base, corrida, "correo_afectado", "")[0] == 200
    assert _corregir(base, corrida, "correo_afectado", None)[1]["ediciones"].keys() == {"telefono_afectado"}
    pedir("/api/llaves/radicar?activa=si", "POST")
    assert pedir(f"/api/corridas/{corrida}/radicar", "POST")["corregidos"] == ["telefono_afectado"]
    enviado = motor.gestor_falso.a("POST", apoyo.RUTA_RADICAR)[0].content
    assert b"3001234567" in enviado
    estado, r = _corregir(base, corrida, "telefono_afectado", "3109876543")
    assert estado == 409 and "ya se envi" in r["error"]


def _de_la_junta(remitente: str, asunto: str, fecha: str, cuerpo: str, *adjuntos: tuple[str, bytes]) -> bytes:
    m = EmailMessage(policy=SMTP)
    m["From"], m["To"], m["Subject"], m["Date"] = remitente, "ml@ficticio.example", asunto, fecha
    m.set_content(cuerpo)
    for nombre, contenido in adjuntos:
        m.add_attachment(contenido, maintype="text", subtype="plain", filename=nombre)
    return m.as_bytes()


def test_el_reenvio_de_otro_buzon_queda_asociado_al_original_con_sus_anexos_y_no_se_radica_aparte(operacion):
    falso, motor, pedir, _ = operacion
    asunto = "Notificación dictamen caso 2026-77"
    texto = "Remitimos el dictamen de Luisa Sintética Uno, C.C. 1000000012."
    dictamen = ("dictamen.txt", b"Dictamen siniestro 600000012")
    directo = _de_la_junta("Junta Ficticia <junta@ficticio.example>", asunto, "Thu, 03 Dec 2026 10:00:00 -0500",
                           texto, dictamen)
    reenvio = _de_la_junta(
        "Servicio al cliente <servicioalcliente@positiva.gov.co>", f"FW: {asunto}", "Thu, 03 Dec 2026 10:04:00 -0500",
        "REENVIO ELECTRONICO AUTOMATICO CON IA\nComunicacion derivada automaticamente al area de Medicina Laboral.\n\n"
        "From: Junta Ficticia <junta@ficticio.example>\nSent: Thursday, 03 December 2026 15:00:00\n"
        f"To: Servicio al cliente <servicioalcliente@positiva.gov.co>\nSubject: {asunto}\n\n{texto}",
        dictamen, ("soporte.txt", b"Soporte siniestro 600000012"))
    falso.llega("d", directo, asunto=asunto, fecha="2026-12-03T15:00:05Z", adjuntos=("dictamen.txt",))
    falso.llega("f", reenvio, asunto=f"FW: {asunto}", fecha="2026-12-03T15:04:10Z", adjuntos=("dictamen.txt", "soporte.txt"))
    _hasta(lambda: pedir("/api/estado")["bandeja"][0]["recibido"] == "2026-12-03T15:04:10Z")
    f, d = [m["id"] for m in pedir("/api/estado")["bandeja"][:2]]
    sola = pedir(f"/api/procesar/{f}", "POST")["corrida"]
    motor.gestor.esperar(motor.corridas[sola].trabajo_id, 120)
    juntas = pedir(f"/api/procesar/{d}", "POST")["corrida"]
    assert juntas != sola and pedir(f"/api/procesar/{f}", "POST")["corrida"] == juntas
    motor.gestor.esperar(motor.corridas[juntas].trabajo_id, 120)

    hecha = pedir(f"/api/corridas/{juntas}")
    assert [o["id"] for o in hecha["mensaje"]["asociados"]] == [f]
    assert "soporte.txt" in json.dumps(hecha["resultado"], ensure_ascii=False)
    bandeja = {m["id"]: m for m in pedir("/api/estado")["bandeja"][:2]}
    assert bandeja[f]["asociado_a"]["id"] == d and bandeja[f]["corrida"] == juntas
    assert bandeja[d]["asociado_a"] is None and [o["id"] for o in bandeja[d]["asociados"]] == [f]
    motor.llaves.impedimentos.clear()
    pedir("/api/llaves/radicar?activa=si", "POST")
    _rechaza(pedir, f"/api/corridas/{sola}/radicar", "una sola vez")
    assert motor.gestor_falso.llamadas == []
