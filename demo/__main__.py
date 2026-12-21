"""Arranque de la demostración: `RAD_AMBIENTE=local python -m demo [--puerto 8080] [--sin-navegador]`."""
from __future__ import annotations

import argparse
import logging
import os
import shutil
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path


def _abrir(url: str) -> None:
    """Abre el navegador; en WSL, el de Windows (el puerto de WSL se ve en localhost de Windows)."""
    try:
        if "microsoft" in Path("/proc/version").read_text(encoding="utf-8").lower() and shutil.which("cmd.exe"):
            subprocess.Popen(["cmd.exe", "/c", "start", "", url], cwd="/mnt/c", stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
            return
    except OSError:
        pass
    webbrowser.open(url)


def _reservar(carpeta: Path) -> object | None:
    """Reserva la carpeta de trabajo: dos servidores sobre la misma se borrarían los turnos. None si ya está en uso."""
    try:
        import fcntl
    except ImportError:
        return carpeta
    carpeta.mkdir(parents=True, exist_ok=True)
    archivo = (carpeta / ".en_uso").open("w")
    try:
        fcntl.flock(archivo, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        archivo.close()
        return None
    return archivo


def _motivo(error: Exception) -> str:
    """El mensaje de la validación, sin el volcado de la biblioteca."""
    errores = getattr(error, "errors", None)
    return "; ".join(e["msg"] for e in errores()) if callable(errores) else str(error)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m demo", description="Demostración de recepción y radicación")
    p.add_argument("--puerto", type=int, default=int(os.environ.get("RAD_DEMO_PUERTO", "8080")))
    p.add_argument("--host", default=os.environ.get("RAD_DEMO_HOST", "127.0.0.1"))
    p.add_argument("--sin-navegador", action="store_true")
    p.add_argument("--casos", default=os.environ.get("RAD_DEMO_CASOS") or None,
                   help="carpeta con un caso por subcarpeta (mensaje.eml y, opcional, verdad.json); sin ella, los "
                        "casos ficticios")
    p.add_argument("--casos-si-existen", action="store_true",
                   help="si la carpeta de --casos no existe, usa los ficticios y lo avisa en pantalla")
    p.add_argument("--trabajo", default=None,
                   help="carpeta de trabajo y de la caché de resultados (por defecto, CASOS/_demo_trabajo con --casos; "
                        "RAD_DEMO_DIR o /tmp/radicacion-demo con los ficticios)")
    p.add_argument("--precalcular", action="store_true",
                   help="procesa en segundo plano los casos de --casos que falten; sin esto, cada uno se procesa al pedirlo")
    a = p.parse_args(argv)

    from demo import entorno
    from radicacion.transversal.registro_logs import configurar_logging

    configurar_logging("WARNING")
    logging.getLogger("demo").setLevel(logging.INFO)
    try:
        cfg = entorno.exigir_local()
        cfg.exigir_ia()
    except (entorno.AmbienteNoPermitido, ValueError) as error:
        sys.stderr.write(f"No se inicia la demostración: {_motivo(error)}\n")
        return 2
    from demo.servidor import SoloEsteEquipo, crear_servidor, solo_este_equipo
    try:
        solo_este_equipo(a.host)
    except SoloEsteEquipo as error:
        sys.stderr.write(f"No se inicia la demostración: {error}\n")
        return 2
    from demo.buzon import desde_entorno
    from demo.llaves import Llaves
    from demo.motor import Motor, fuente_institucional
    from demo.radicacion_real import desde_configuracion
    from demo.formulario_web import FormularioWeb
    from demo.reclasificaciones import Reclasificaciones
    from radicacion.app.contenedor import construir_formulario_web, construir_reclasificaciones

    sys.stdout.write("Preparando la bandeja de la demostración...\n")
    externos = Path(a.casos).expanduser() if a.casos else None
    aviso = None
    if externos is not None and not externos.is_dir():
        if not a.casos_si_existen:
            sys.stderr.write("No se inicia la demostración: la carpeta de casos no existe\n")
            return 2
        externos, aviso = None, "No hay casos reales cargados: se muestran casos ficticios."
    trabajo = Path(a.trabajo).expanduser() if a.trabajo else None
    reserva = _reservar(trabajo or (externos / "_demo_trabajo" if externos else entorno.dir_trabajo()))
    if reserva is None:
        sys.stderr.write("No se inicia la demostración: ya hay otra abierta con esta carpeta de trabajo\n")
        return 2
    correo_real = real = llaves = None
    if externos is not None:
        propio = trabajo or externos / "_demo_trabajo"
        llaves = Llaves(propio / "interruptores.jsonl")
        correo_real, real = desde_entorno(propio, llaves), desde_configuracion(entorno.exigir_local(), llaves, propio)
    motor = Motor(trabajo, casos_externos=externos, buzon=correo_real, llaves=llaves, radicacion_real=real)
    if correo_real is not None:
        correo_real.iniciar()
    if externos is not None and (replica := construir_reclasificaciones(cfg)) is not None:
        motor.reclasificaciones = Reclasificaciones(motor, replica, motor.dir / "reclasificaciones")
        motor.reclasificaciones.iniciar()
    if externos is not None and cfg.revision_activa("formulario_web") and \
            (replica_web := construir_formulario_web(cfg)) is not None:
        motor.formulario_web = FormularioWeb(motor, replica_web, dias=cfg.formulario_web_dias,
                                             usuario_web=cfg.formulario_web_usuario)
        motor.formulario_web.iniciar()
    if externos is not None and not motor.casos:
        aviso = "La carpeta de casos no tiene correos (mensaje.eml)."
    aviso = " ".join(filter(None, (entorno.aviso_ia(cfg, casos_externos=motor.externos), aviso))) or None
    threading.Thread(target=fuente_institucional, name="carga-fuente", daemon=True).start()
    if motor.externos and a.precalcular:
        motor.precalentar()
    servidor = crear_servidor(motor, a.host, a.puerto, aviso=aviso)
    url = f"http://localhost:{a.puerto}"
    sys.stdout.write(f"Demostración lista en {url} con {len(motor.casos)} casos "
                     f"{'de la carpeta externa' if motor.externos else 'ficticios'}  (Ctrl+C para terminar)\n")
    sys.stdout.flush()
    if not a.sin_navegador:
        threading.Timer(0.8, _abrir, args=(url,)).start()
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        servidor.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
