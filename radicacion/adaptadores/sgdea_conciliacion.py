"""Conciliación sobre SGDEA."""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone

from radicacion.adaptadores.sgdea_cliente import ClienteSGDEA, ErrorSGDEA, json_respuesta, lista_registros, primero
from radicacion.campos.sgdea import Codigos, decodificar
from radicacion.campos.validadores import codigo_sgdea
from radicacion.dominio.modelos import OrigenDecision, TipoGestion
from radicacion.puertos import ConsultaConciliacion, RadicadoExistente
from radicacion.reglas.catalogo import Catalogo
from radicacion.texto import plegar

log = logging.getLogger(__name__)

ZONA_SGDEA = timezone(timedelta(hours=-5))
_FORMATOS_FECHA = ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y", "%Y-%m-%d %H:%M:%S")
_SOLO_FECHA = re.compile(r"\d{4}-\d{2}-\d{2}|\d{2}/\d{2}/\d{4}")
_PAGINA = "{pagina}"
_ORIGENES = {"automatico": OrigenDecision.AUTOMATICA, "automatica": OrigenDecision.AUTOMATICA,
             "api": OrigenDecision.AUTOMATICA, "humano": OrigenDecision.RADICADOR, "humana": OrigenDecision.RADICADOR,
             "manual": OrigenDecision.RADICADOR, "radicador": OrigenDecision.RADICADOR}


class ConciliacionSGDEA:
    def __init__(self, cliente: ClienteSGDEA, catalogo: Catalogo, ventana_dias: int, max_candidatos: int = 20, *,
                 codigos: Codigos = codigo_sgdea) -> None:
        self._cliente = cliente
        self._cat = cliente.catalogo
        self._rutas = cliente.catalogo.rutas
        self._claves = cliente.catalogo.respuesta
        self._catalogo = catalogo
        self._ventana = timedelta(days=ventana_dias)
        self._max = max_candidatos
        self._codigos = codigos
        self._por_sgdea = {d.sgdea: n for n, d in catalogo.campos.items() if d.sgdea}
        self._formatos_fecha = (self._cat.sistema.formato_fecha, *self._cat.sistema.formatos_fecha_alternos)
        self.por_documento = bool(self._rutas.buscar_radicados)
        self.habilitada = bool(self._rutas.consultar_radicado) or self.por_documento

    def consultar(self, consulta: ConsultaConciliacion) -> list[RadicadoExistente]:
        registros: list[dict] = []
        if consulta.numero_radicado and self._rutas.consultar_radicado:
            registros = self._get(self._rutas.consultar_radicado, "consultar_radicado",
                                  numero=consulta.numero_radicado)
        if not registros and self.por_documento and consulta.documento:
            registros = self._buscar(consulta)
        registros = sorted(registros, key=lambda r: not _con_marca(self._textos(r), consulta))
        if len(registros) > self._max:
            log.warning("conciliacion sgdea: candidatos truncados total=%d maximo=%d", len(registros), self._max)
        radicados = (self._radicado(r, consulta) for r in registros[: self._max])
        return [r for r in radicados if r is not None]

    def _buscar(self, consulta: ConsultaConciliacion) -> list[dict]:
        ruta = self._rutas.buscar_radicados
        parametros = dict(documento=consulta.documento,
                          desde=(consulta.recibido_en - self._ventana).date().isoformat(),
                          hasta=(consulta.recibido_en + self._ventana).date().isoformat())
        if _PAGINA not in ruta:
            return self._get(ruta, "buscar_radicados", **parametros)
        paginacion = self._cat.paginacion
        registros: list[dict] = []
        for indice in range(paginacion.max_paginas):
            pagina = paginacion.primera + indice
            cuerpo = self._cuerpo(ruta, "buscar_radicados", pagina=pagina, **parametros)
            lote = lista_registros(cuerpo) if cuerpo is not None else []
            registros += lote
            if not lote or _ultima(cuerpo, indice):
                return registros
        log.warning("conciliacion sgdea: paginas truncadas maximo=%d", paginacion.max_paginas)
        return registros

    def _get(self, ruta: str, operacion: str, **parametros: object) -> list[dict]:
        cuerpo = self._cuerpo(ruta, operacion, **parametros)
        return lista_registros(cuerpo) if cuerpo is not None else []

    def _cuerpo(self, ruta: str, operacion: str, **parametros: object) -> object | None:
        """Cuerpo JSON de una consulta; None si SGDEA responde 404."""
        respuesta = self._cliente.solicitar("GET", self._cliente.url("api", ruta, **parametros), operacion=operacion)
        if respuesta.status_code == 404:
            return None
        if respuesta.status_code != 200:
            raise ErrorSGDEA(operacion, respuesta.status_code)
        return json_respuesta(respuesta, operacion)

    def _textos(self, registro: dict) -> list[str]:
        return [t for k in self._claves.textos if (t := primero(registro, [k]))]

    def _radicado(self, registro: dict, consulta: ConsultaConciliacion) -> RadicadoExistente | None:
        numero = primero(registro, self._claves.numero_radicado)
        if not numero:
            return None
        id_radicado = primero(registro, self._claves.id_radicado)
        textos = self._textos(registro)
        if not _con_marca(textos, consulta) and id_radicado and self._rutas.trazabilidad_radicado:
            textos += self._textos_trazabilidad(id_radicado)
        valores, no_comparables = self._valores(registro, consulta)
        documentos = self._nombres(id_radicado) \
            if not _con_marca(textos, consulta) and consulta.anexos and id_radicado else None
        radicado_en, sin_hora = _fecha(primero(registro, self._claves.fecha_radicado))
        return RadicadoExistente(
            numero_radicado=numero, id_sgdea=id_radicado, expediente=primero(registro, self._claves.expediente),
            estado=primero(registro, self._claves.estado), radicado_en=radicado_en, radicado_sin_hora=sin_hora,
            usuario=primero(registro, self._claves.usuario), textos=tuple(textos),
            documento=valores.get("documento_afectado"), remitente=valores.get("correo_remitente"),
            documentos=documentos, valores=valores, no_comparables=tuple(no_comparables),
            origen=_ORIGENES.get(plegar(primero(registro, self._claves.origen) or "")))

    def _valores(self, registro: dict, consulta: ConsultaConciliacion) -> tuple[dict[str, str], list[str]]:
        """Valores finales en valores internos."""
        crudos = {campo: v for sgdea, campo in self._por_sgdea.items() if (v := primero(registro, [sgdea]))}
        tipo = self._tipo_gestion(crudos.get("tipo_tramite"))
        valores: dict[str, str] = {}
        no_comparables: list[str] = []
        for campo, crudo in crudos.items():
            if _por_omision(self._cat.si_falta.get(campo), crudo):
                continue
            interno = self._interno(campo, crudo, tipo, consulta)
            if interno is None:
                no_comparables.append(campo)
            else:
                valores[campo] = interno
        return valores, no_comparables

    def _interno(self, campo: str, crudo: str, tipo: TipoGestion | None, consulta: ConsultaConciliacion) -> str | None:
        if campo == "tipo_tramite":
            return tipo.value if tipo else None
        if campo == "tipo_solicitud":
            definicion = self._catalogo.tipo(tipo) if tipo else None
            return next((n for n, s in definicion.subtipos.items() if str(s.codigo_sgdea) == crudo), None) \
                if definicion else None
        return decodificar(self._catalogo.campos[campo], crudo, self._formatos_fecha,
                           preferido=consulta.sugeridos.get(campo), codigos=self._codigos, tramite=tipo).valor

    def _tipo_gestion(self, tipo_tramite: str | None) -> TipoGestion | None:
        if not tipo_tramite:
            return None
        return next((t for t, tramite in self._cat.tramites.items()
                     if plegar(tramite.tipo_tramite) == plegar(tipo_tramite)), None)

    def _textos_trazabilidad(self, id_radicado: str) -> list[str]:
        try:
            registros = self._get(self._rutas.trazabilidad_radicado, "trazabilidad_radicado", id=id_radicado)
        except ErrorSGDEA:
            return []
        return [t for r in registros for k in self._claves.textos if (t := primero(r, [k]))]

    def _nombres(self, id_radicado: str) -> tuple[str, ...] | None:
        try:
            return tuple(d.nombre for d in self._cliente.documentos_radicado(id_radicado))
        except ErrorSGDEA:
            return None


def _con_marca(textos: list[str], consulta: ConsultaConciliacion) -> bool:
    return any(consulta.referencia in t for t in textos)


def _ultima(cuerpo: object, indice: int) -> bool:
    """La respuesta paginada indica que no hay más páginas (`last` o `totalPages`)."""
    if not isinstance(cuerpo, dict):
        return True
    if isinstance(cuerpo.get("last"), bool):
        return cuerpo["last"]
    total = cuerpo.get("totalPages")
    return isinstance(total, int) and not isinstance(total, bool) and indice + 1 >= total


def _por_omision(defecto: str | bool | None, crudo: str) -> bool:
    if defecto is None:
        return False
    texto = ("true" if defecto else "false") if isinstance(defecto, bool) else defecto
    return plegar(texto) == plegar(crudo)


def _fecha(valor: str | None) -> tuple[datetime | None, bool]:
    """Fecha del radicado y si SGDEA la informó sin hora. Sin zona, hora de Colombia."""
    if not valor:
        return None, False
    try:
        fecha = datetime.fromisoformat(valor.replace("Z", "+00:00"))
    except ValueError:
        fecha = None
        for formato in _FORMATOS_FECHA:
            try:
                fecha = datetime.strptime(valor, formato)
                break
            except ValueError:
                continue
    if fecha is None:
        return None, False
    return (fecha if fecha.tzinfo else fecha.replace(tzinfo=ZONA_SGDEA)), bool(_SOLO_FECHA.fullmatch(valor.strip()))
