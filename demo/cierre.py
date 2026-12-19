from __future__ import annotations

from demo.buzon import ORIGEN
from demo.presentacion import texto_cierre
from demo.radicacion_real import CERRADO, NoSeRadica
from radicacion.p2_analisis.pipeline import CierreNoPermitido


def cerrar(motor, corrida_id: str, categoria: str | None = None) -> dict:
    corrida = motor.corridas[corrida_id]
    caso_id = corrida.caso_id
    if motor.casos[caso_id].origen != ORIGEN:
        raise NoSeRadica("Este caso es del histórico: ya está radicado.")
    if motor.primero(caso_id) != caso_id:
        raise NoSeRadica("Este correo ya llegó por otra vía: se decide una sola vez, desde el primero.")
    if corrida.estado != "terminada" or motor.ultimas.get(caso_id) is not corrida:
        raise NoSeRadica("Hay un análisis más reciente de este correo: ábralo y ciérrelo desde ahí.")
    contexto = motor._contexto(corrida)
    tipo = ((corrida.resultado or {}).get("analisis") or {}).get("tipo")
    huella = motor._huellas.get(caso_id)
    # El registro va primero: con él, radicar y cerrar el mismo correo se excluyen.
    previo = motor.radicaciones.cerrar(caso_id, huella, {"categoria": categoria, "texto": texto_cierre(categoria, tipo)})
    try:
        contexto["ensamblado"].p2.cerrar_sin_radicar(contexto["solicitud_id"], "radicador", categoria)
    except CierreNoPermitido as error:
        motor.radicaciones.revertir(caso_id, previo)
        raise NoSeRadica("La categoría elegida no existe." if str(error) == "categoria_desconocida" else
                         "Este caso no está en manos del radicador: no se cierra desde aquí.") from error
    return motor.radicaciones.de(caso_id)


def cerrado(motor, caso_id: str) -> bool:
    return (motor.radicaciones.de(caso_id) or {}).get("estado") == CERRADO
