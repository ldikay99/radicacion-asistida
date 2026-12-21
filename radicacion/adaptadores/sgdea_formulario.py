"""Formulario de validación de SGDEA (pre-radicación)."""
from __future__ import annotations

import json
import logging

from radicacion.adaptadores.sgdea_cliente import ClienteSGDEA, ErrorSGDEA
from radicacion.adaptadores.sgdea_radicacion import (
    MotivosBloqueo,
    descripcion_radicado,
    documentos_solicitud,
    multipart,
)
from radicacion.campos import divipola
from radicacion.campos.documentos import catalogo_tipos
from radicacion.campos.sgdea import Codigos, codificar
from radicacion.campos.validadores import codigo_sgdea
from radicacion.dominio.modelos import Caso, Solicitud, TipoGestion
from radicacion.puertos import OriginalesAnexos
from radicacion.reglas.catalogo import Catalogo

log = logging.getLogger(__name__)

PARTE_CASO = "caso"
_CLASIFICACION = frozenset({"tipo_tramite", "tipo_solicitud"})


class FormularioNoConfigurado(RuntimeError):
    """No hay ruta del formulario de validación en `catalogos/sgdea.yaml`."""


class FormularioSGDEA:
    def __init__(self, cliente: ClienteSGDEA, originales: OriginalesAnexos, catalogo: Catalogo, *,
                 codigos: Codigos = codigo_sgdea, motivos_bloqueo: MotivosBloqueo | None = None) -> None:
        self._cliente = cliente
        self._originales = originales
        self._catalogo = catalogo
        self._cat = cliente.catalogo
        self._codigos = codigos
        self._motivos_bloqueo = motivos_bloqueo
        self.configurado = bool(self._cat.rutas.formulario_validacion)

    def enviar(self, caso: Caso, solicitud: Solicitud, resumen: dict) -> None:
        if not self.configurado:
            raise FormularioNoConfigurado("ruta del formulario de validación no configurada")
        with self._originales.en_uso(solicitud.id):
            documentos = documentos_solicitud(solicitud, self._originales, self._cat, self._motivos_bloqueo)
        descripcion = "\n".join((resumen["referencia"], descripcion_radicado(solicitud, documentos)))
        cuerpo = json.dumps(self.cuerpo(caso, resumen, descripcion), ensure_ascii=False).encode("utf-8")
        url = self._cliente.url("api", self._cat.rutas.formulario_validacion, solicitud_id=caso.solicitud_id)
        respuesta = self._cliente.solicitar(
            "PUT", url, operacion="formulario_validacion", timeout=self._cliente.cfg.timeout_radicacion_s,
            files=[(PARTE_CASO, (None, cuerpo, "application/json")), *multipart(documentos.adjuntos)])
        if respuesta.status_code == 409:
            log.info("formulario sgdea: la pre-radicacion ya se radico solicitud=%s", caso.solicitud_id)
            return
        if not 200 <= respuesta.status_code < 300:
            raise ErrorSGDEA("formulario_validacion", respuesta.status_code)

    def cuerpo(self, caso: Caso, resumen: dict, descripcion: str) -> dict:
        """Caso prellenado con los nombres del contrato."""
        tipo = TipoGestion(resumen["tipo_gestion"]["valor"])
        tramite = self._cat.tramite(tipo)
        # no_corresponde no es un tipo de gestión de SGDEA: viaja sin tipo y con la causa.
        fuera = tipo == TipoGestion.NO_CORRESPONDE
        subtipo = resumen["subtipo"]["valor"]
        return {
            "referencia": resumen["referencia"], "solicitudId": caso.solicitud_id, "estado": resumen["estado"],
            "canal": resumen["canal"], "recibidoEn": resumen["recibido_en"], "asunto": resumen["asunto"],
            "descripcion": descripcion,
            "tipoTramite": tramite.tipo_tramite if tramite else None,
            "tipoGestion": None if fuera else resumen["tipo_gestion"],
            "subtipo": None if fuera else {**resumen["subtipo"], "tipoSolicitud": self._codigo_subtipo(tipo, subtipo)},
            "noCorresponde": resumen["subtipo"] if fuera else None,
            "sugerenciaIa": resumen["sugerencia_ia"], "confianzaIa": resumen["confianza_ia"],
            "confianzaAjustada": resumen["confianza_ajustada"], "motivos": resumen["motivos_revision"],
            "advertencias": resumen["advertencias"], "camposSenalados": resumen["campos_senalados"],
            "duplicadoDe": resumen["duplicado_de"],
            "campos": [self._campo(c, tipo, subtipo) for c in resumen["campos"]
                       if not (fuera and c["campo"] in _CLASIFICACION)],
            "datosPendientes": resumen["datos_pendientes"], "observaciones": resumen["observaciones"],
            "anexos": [{"id": a["id"], "nombre": a["nombre"], "tipo": a["tipo"], "tamanoBytes": a["tamano_bytes"],
                        "lectura": a["lectura"], "bloqueado": a["bloqueado"]} for a in resumen["anexos"]],
            "documentosEnEspera": resumen["documentos_en_espera"],
        }

    def _campo(self, campo: dict, tipo: TipoGestion, subtipo: str | None) -> dict:
        definicion = self._catalogo.campos.get(campo["campo"])
        interno = campo["valor"]
        advertencias = list(campo["advertencias"])
        valor = None
        if interno is not None and definicion is not None and definicion.sgdea:
            valor, motivo = self._valor_dto(campo["campo"], definicion, interno, tipo, subtipo)
            if motivo:
                advertencias.append(motivo)
        evidencia = {"documento": campo["documento"], "pagina": campo["pagina"], "cita": campo["cita"]} \
            if campo["cita"] else None
        return {
            "campo": campo["campo"], "campoDto": campo["sgdea"], "grupo": campo["grupo"],
            "obligatorio": campo["obligatorio"], "valor": valor,
            "texto": _texto(definicion.validador if definicion else None, interno),
            "confianza": campo["confianza"], "fuente": campo["fuente"], "metodo": campo["metodo"],
            "evidencia": evidencia, "validacion": campo["validacion"], "advertencias": advertencias,
        }

    def _valor_dto(self, nombre: str, definicion, interno: str, tipo: TipoGestion,
                   subtipo: str | None) -> tuple[str | None, str | None]:
        if nombre == "tipo_tramite":
            tramite = self._cat.tramite(tipo)
            return (tramite.tipo_tramite, None) if tramite else (None, "tramite_sin_radicacion_sgdea")
        if nombre == "tipo_solicitud":
            codigo = self._codigo_subtipo(tipo, subtipo)
            return (codigo, None) if codigo else (None, "sin_codigo_sgdea")
        codificado = codificar(definicion, interno, self._cat.sistema.formato_fecha, self._codigos, tramite=tipo)
        return codificado.valor, codificado.motivo

    def _codigo_subtipo(self, tipo: TipoGestion, subtipo: str | None) -> str | None:
        definicion = self._catalogo.tipo(tipo)
        if not subtipo or definicion is None or subtipo not in definicion.subtipos:
            return None
        codigo = definicion.subtipos[subtipo].codigo_sgdea
        return str(codigo) if codigo is not None else None


def _texto(validador: str | None, valor: str | None) -> str | None:
    """Forma legible de un valor interno: nombre del tipo de documento, del departamento o del municipio."""
    if valor is None:
        return None
    if validador == "tipo_documento":
        definicion = catalogo_tipos().tipos.get(valor)
        return definicion.nombre if definicion else valor
    if validador == "municipio":
        municipio = divipola.municipio(valor)
        return municipio.nombre if municipio else valor
    if validador == "departamento":
        return divipola.validar_departamento(valor).detalle.get("nombre", valor)
    return valor
