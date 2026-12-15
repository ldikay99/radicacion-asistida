"""Conciliación: alinea el caso con su radicación final en SGDEA, sin llamar a la IA."""
from __future__ import annotations

import logging
import re
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from radicacion.campos.contacto import mismo_telefono
from radicacion.campos.sgdea import clave_archivo, clave_documento_conciliacion, documento_conciliacion
from radicacion.config import Config
from radicacion.dominio.modelos import (
    Caso,
    Conciliacion,
    Desenlace,
    EstadoConciliacion,
    EstadoSolicitud,
    EventoAuditoria,
    OrigenDecision,
    ResultadoRadicacion,
    Solicitud,
    ahora,
    referencia_solicitud,
)
from radicacion.p2_analisis.casos import ConflictoVersion, RegistroCasos, transicion
from radicacion.p2_analisis.radicacion import ya_radicado
from radicacion.p2_analisis.radicador import valores_sugeridos
from radicacion.parametros import Parametros
from radicacion.puertos import (
    BaseConocimientoConciliacion,
    ConciliacionRadicacion,
    ConsultaConciliacion,
    RadicadoExistente,
    RegistroAuditoria,
)
from radicacion.seguridad import nombre_con_extension_real
from radicacion.texto import colapsar_espacios, plegar, solo_digitos
from radicacion.transversal.resiliencia import Presupuesto

log = logging.getLogger(__name__)

ALERTA_SIN_CONCILIAR = "RAD-SIN-CONCILIAR"
ALERTA_CONSULTA = "RAD-CONCILIACION-CONSULTA"
ALERTA_RETENIDOS = "RAD-ADJUNTOS-INCOMPLETOS"
OBSERVACION_RETENIDO = "complemento_retenido"
METODO_RESPUESTA = "respuesta_radicacion"
METODO_NUMERO = "numero"
METODO_REFERENCIA = "referencia"
METODO_CLAVES = "claves_naturales"
MOTIVO_NO_ENCONTRADA = "no_encontrada"
MOTIVO_AMBIGUA = "coincidencia_ambigua"
MOTIVO_CONSULTA = "consulta_no_disponible"
MOTIVO_SIN_BUSQUEDA = "busqueda_no_configurada"
CAMPOS_SENAL = ("numero_siniestro", "radicado_referenciado", "fecha_dictamen")
CLAVES_RESUMEN = ("consultadas", "conciliadas", "no_encontradas", "ambiguas", "sin_conciliar", "omitidas",
                  "errores", "sin_tiempo", "detenida_por_fallas", "deshabilitada")
_RESULTADO_POR_MOTIVO = {MOTIVO_AMBIGUA: "ambiguas", MOTIVO_CONSULTA: "errores"}
_FORMATOS_FECHA = ("%Y-%m-%d", "%d/%m/%Y")


@dataclass(frozen=True)
class Correlacion:
    radicado: RadicadoExistente | None
    metodo: str | None = None
    motivo: str | None = None


def correlacionar(consulta: ConsultaConciliacion, candidatos: Iterable[RadicadoExistente], ventana: timedelta,
                  ocupados: Collection[str] = frozenset()) -> Correlacion:
    """Radicado de la solicitud entre los candidatos, solo si la coincidencia es única."""
    unicos = list({c.numero_radicado: c for c in candidatos if c.numero_radicado}.values())
    if consulta.numero_radicado:
        por_numero = [c for c in unicos if c.numero_radicado == consulta.numero_radicado]
        if por_numero:
            return Correlacion(por_numero[0], METODO_NUMERO)
    otra_marca = _marca_ajena(consulta)
    libres = [c for c in unicos if c.numero_radicado not in ocupados and not otra_marca(c)]
    con_marca = [c for c in libres if any(consulta.referencia in t for t in c.textos)]
    if con_marca:
        return Correlacion(con_marca[0], METODO_REFERENCIA) if len(con_marca) == 1 \
            else Correlacion(None, motivo=MOTIVO_AMBIGUA)
    fuertes = [c for c in libres if _claves_coinciden(consulta, c, ventana)]
    if len(fuertes) == 1:
        return Correlacion(fuertes[0], METODO_CLAVES)
    return Correlacion(None, motivo=MOTIVO_AMBIGUA if fuertes else MOTIVO_NO_ENCONTRADA)


def _marca_ajena(consulta: ConsultaConciliacion) -> Callable[[RadicadoExistente], bool]:
    """Predicado: el candidato lleva la marca de otra solicitud (mismo formato que la referencia consultada)."""
    prefijo, separador, sufijo = consulta.referencia.partition(consulta.solicitud_id)
    patron = re.compile(re.escape(prefijo) + r"([\w\-]+)" + re.escape(sufijo)) if separador and (prefijo or sufijo) else None

    def ajena(candidato: RadicadoExistente) -> bool:
        return patron is not None and any(m != consulta.solicitud_id for t in candidato.textos
                                          for m in patron.findall(t))
    return ajena


def _claves_coinciden(consulta: ConsultaConciliacion, candidato: RadicadoExistente, ventana: timedelta) -> bool:
    if not consulta.documento or clave_documento_conciliacion(candidato.documento) != \
            clave_documento_conciliacion(consulta.documento):
        return False
    if not _en_ventana(consulta.recibido_en, candidato, ventana):
        return False
    if consulta.remitente and candidato.remitente and correo(candidato.remitente) != consulta.remitente:
        return False
    if consulta.anexos and candidato.documentos is not None:
        presentes = {clave_archivo(n) for n in candidato.documentos}
        return all(clave_archivo(n) in presentes for n in consulta.anexos)
    return any(_senal(valor) and _normal(valor) == _normal(candidato.valores.get(campo))
               for campo, valor in consulta.senales.items())


def _en_ventana(recibido_en: datetime, candidato: RadicadoExistente, ventana: timedelta) -> bool:
    """Radicado entre la recepción y la recepción + ventana. Sin hora, se compara por fecha en la zona del radicado."""
    if candidato.radicado_en is None:
        return False
    recibido = _utc(recibido_en)
    if candidato.radicado_sin_hora:
        zona = candidato.radicado_en.tzinfo or timezone.utc
        return recibido.astimezone(zona).date() <= candidato.radicado_en.date() <= \
            (recibido + ventana).astimezone(zona).date()
    return recibido <= _utc(candidato.radicado_en) <= recibido + ventana


def _senal(valor: str | None) -> bool:
    """Valor distintivo: con dígitos (descarta marcadores como "No aplica")."""
    return any(c.isdigit() for c in valor or "")


def consulta_de(caso: Caso, solicitud: Solicitud, formato_referencia: str) -> ConsultaConciliacion:
    sugeridos = valores_sugeridos(caso)
    senales = {c: v for c, v in sugeridos.items() if c in CAMPOS_SENAL and _senal(v)}
    enviados = set(caso.anexos_formulario) if caso.anexos_formulario is not None else None
    return ConsultaConciliacion(
        solicitud_id=solicitud.id, referencia=referencia_solicitud(solicitud.id, formato_referencia),
        recibido_en=solicitud.recibido_en,
        numero_radicado=caso.radicacion.numero_radicado if ya_radicado(caso) else None,
        documento=documento_conciliacion(caso), remitente=correo(solicitud.remitente),
        anexos=tuple(nombre_con_extension_real(a.nombre, a.tipo_mime_real) for a in solicitud.anexos
                      if not a.bloqueado and (enviados is None or a.id in enviados)),
        senales=senales, sugeridos=sugeridos)


def correo(valor: str | None) -> str | None:
    texto = (valor or "").strip().casefold()
    return texto or None


def _utc(momento: datetime) -> datetime:
    return momento if momento.tzinfo else momento.replace(tzinfo=timezone.utc)


def comparar(sugeridos: Mapping[str, str], finales: Mapping[str, str]) -> dict[str, bool]:
    """Campo → el valor final es el sugerido. Se omiten los campos vacíos en ambos lados."""
    resultado: dict[str, bool] = {}
    for campo, final in finales.items():
        a, b = _normal(sugeridos.get(campo)), _normal(final)
        if a is not None or b is not None:
            resultado[campo] = a == b or bool(a and b and campo.startswith("telefono_") and mismo_telefono(a, b))
    return resultado


def _normal(valor: str | None) -> str | None:
    texto = colapsar_espacios(plegar(str(valor))) if valor is not None else ""
    if not texto:
        return None
    for formato in _FORMATOS_FECHA:
        try:
            return datetime.strptime(texto, formato).date().isoformat()
        except ValueError:
            continue
    if any(c.isdigit() for c in texto) and not any(c.isalpha() for c in texto):
        return solo_digitos(texto)
    return texto


@dataclass(frozen=True)
class AciertoCampo:
    """Campos comparados y no corregidos por el radicador. Se suma para agregar por lotes o periodos."""
    comparados: int = 0
    sin_corregir: int = 0

    @property
    def porcentaje(self) -> float | None:
        return round(100.0 * self.sin_corregir / self.comparados, 2) if self.comparados else None

    def __add__(self, otro: AciertoCampo) -> AciertoCampo:
        return AciertoCampo(self.comparados + otro.comparados, self.sin_corregir + otro.sin_corregir)


def acierto_por_campo(casos: Iterable[Caso]) -> dict[str, AciertoCampo]:
    """Acierto de lo sugerido frente a la radicación final, por campo, sobre los casos conciliados."""
    total: dict[str, AciertoCampo] = {}
    for caso in casos:
        c = caso.conciliacion
        if c is None or c.estado != EstadoConciliacion.CONCILIADA:
            continue
        for campo, igual in c.comparacion.items():
            total[campo] = total.get(campo, AciertoCampo()) + AciertoCampo(1, int(igual))
    return total


def espera(intentos: int, inicial_s: float, maxima_s: float) -> timedelta:
    """Espera antes de la siguiente consulta: se duplica con cada intento, hasta el máximo."""
    return timedelta(seconds=min(inicial_s * 2 ** min(max(intentos, 0), 30), maxima_s))


def pendiente(momento: datetime, cfg: Config, origen: OrigenDecision) -> Conciliacion:
    return Conciliacion(desde=momento, origen=origen, proxima_consulta=momento + espera(
        0, cfg.conciliacion_espera_inicial_s, cfg.conciliacion_espera_maxima_s))


def por_respuesta(caso: Caso, momento: datetime) -> Conciliacion:
    """Radicación por API sin lectura posterior: el número de la respuesta es el radicado final."""
    r = caso.radicacion
    return Conciliacion(estado=EstadoConciliacion.CONCILIADA, desde=momento, metodo=METODO_RESPUESTA,
                        origen=OrigenDecision.AUTOMATICA, numero_radicado=r.numero_radicado if r else None,
                        estado_final=r.desenlace.value if r and r.desenlace else None, radicado_en=momento,
                        valores_finales=valores_sugeridos(caso), conciliada_en=momento)


def radicacion_conciliada(caso: Caso, solicitud: Solicitud, radicado: RadicadoExistente,
                          metodo: str | None = None) -> ResultadoRadicacion:
    """Radicado final de un caso del formulario."""
    if caso.anexos_formulario is not None:
        incluidos = set(caso.anexos_formulario)
    else:
        presentes = {clave_archivo(n) for n in radicado.documentos or ()}
        incluidos = {a.id for a in solicitud.anexos
                     if clave_archivo(nombre_con_extension_real(a.nombre, a.tipo_mime_real)) in presentes}
    cubiertos = [a.id for a in solicitud.anexos if a.id in incluidos]
    nuevos = [a for a in solicitud.anexos if a.id not in incluidos]
    subir = [a.id for a in nuevos if not a.bloqueado and not a.id_sgdea]
    observaciones = [f"complemento:{len(nuevos)}"] if nuevos else []
    if subir and metodo == METODO_CLAVES:
        observaciones.append(f"{OBSERVACION_RETENIDO}:{len(subir)}")
        subir = []
    return ResultadoRadicacion(
        exitoso=True, numero_radicado=radicado.numero_radicado, id_sgdea=radicado.id_sgdea,
        desenlace=Desenlace.RADICADO, motivo="adjuntos_pendientes" if subir else "conciliado",
        anexos_incluidos=[*cubiertos, *(a.id for a in nuevos)], adjuntos_pendientes=subir,
        observaciones=observaciones)


def retenidos_en(radicacion: ResultadoRadicacion | None) -> int:
    """Anexos nuevos retenidos (sin subir) en un radicado asociado sin marca."""
    prefijo = f"{OBSERVACION_RETENIDO}:"
    return sum(int(o[len(prefijo):]) for o in (radicacion.observaciones if radicacion else [])
               if o.startswith(prefijo) and o[len(prefijo):].isdigit())


def asociacion_sin_marca(caso: Caso) -> bool:
    """El radicado se asoció por claves naturales: no se le suben anexos sin confirmación de una persona."""
    return caso.conciliacion is not None and caso.conciliacion.metodo == METODO_CLAVES


class Conciliador:
    """Paso de conciliación de la corrida de P2."""

    def __init__(self, kb: BaseConocimientoConciliacion, puerto: ConciliacionRadicacion, casos: RegistroCasos,
                 auditoria: RegistroAuditoria, parametros: Parametros, cfg: Config) -> None:
        self._kb = kb
        self._puerto = puerto
        self._casos = casos
        self._auditoria = auditoria
        self._parametros = parametros
        self._cfg = cfg

    def ejecutar(self, limite: int, presupuesto: Presupuesto | None = None,
                 momento: datetime | None = None) -> dict[str, int]:
        resumen: Counter[str] = Counter()
        if not self._puerto.habilitada:
            log.warning("conciliacion deshabilitada: no hay consultas de radicados configuradas")
            resumen["deshabilitada"] = 1
            return {clave: resumen.get(clave, 0) for clave in CLAVES_RESUMEN}
        presupuesto = presupuesto or Presupuesto()
        momento = momento or ahora()
        fallas = 0
        for solicitud_id in self._kb.casos_por_conciliar(momento, limite):
            if fallas >= self._cfg.fallas_para_abrir_circuito:
                resumen["detenida_por_fallas"] = 1
                break
            if not presupuesto.alcanza(self._cfg.presupuesto_caso_s):
                resumen["sin_tiempo"] = 1
                break
            resultado = self._atender(solicitud_id, momento)
            if resultado == "deshabilitada":
                if not resumen["deshabilitada"]:
                    log.warning("conciliacion deshabilitada para casos sin numero de radicado: no hay busqueda de "
                                "radicados por documento configurada")
                resumen["deshabilitada"] = 1
                continue
            resumen[resultado] += 1
            resumen["consultadas"] += resultado != "omitidas"
            fallas = fallas + 1 if resultado == "errores" else 0
        return {clave: resumen.get(clave, 0) for clave in CLAVES_RESUMEN}

    def _atender(self, solicitud_id: str, momento: datetime) -> str:
        try:
            caso = self._casos.reclamar(solicitud_id)
            if caso is None:
                return "omitidas"
            try:
                return self._conciliar(caso, momento)
            finally:
                self._casos.liberar(solicitud_id)
        except ConflictoVersion:
            return "omitidas"
        except Exception as error:
            log.error("conciliacion: caso no atendido solicitud=%s error=%s", solicitud_id, type(error).__name__,
                      extra={"alerta": ALERTA_CONSULTA, "solicitud_id": solicitud_id})
            return "errores"

    def _conciliar(self, caso: Caso, momento: datetime) -> str:
        c = caso.conciliacion
        if c is None or c.estado != EstadoConciliacion.PENDIENTE:
            return "omitidas"
        solicitud = self._kb.obtener_solicitud(caso.solicitud_id)
        if solicitud is None:
            raise LookupError("solicitud no registrada en la base de conocimiento")
        consulta = consulta_de(caso, solicitud, self._cfg.formato_referencia)
        if consulta.numero_radicado is None and not self._puerto.por_documento:
            return self._sin_busqueda(caso, momento)
        try:
            candidatos = self._puerto.consultar(consulta)
        except Exception as error:
            log.warning("conciliacion: consulta no disponible solicitud=%s error=%s", caso.solicitud_id,
                        type(error).__name__, extra={"alerta": ALERTA_CONSULTA, "solicitud_id": caso.solicitud_id})
            correlacion = Correlacion(None, motivo=MOTIVO_CONSULTA)
        else:
            correlacion = correlacionar(consulta, candidatos, timedelta(days=self._cfg.conciliacion_ventana_dias),
                                        self._ocupados(consulta, candidatos))
        if correlacion.metodo == METODO_CLAVES and self._otro_pendiente(consulta):
            correlacion = Correlacion(None, motivo=MOTIVO_AMBIGUA)
        if correlacion.radicado is not None:
            self._aplicar(caso, solicitud, correlacion, momento)
            return "conciliadas"
        return self._reprogramar(caso, correlacion.motivo or MOTIVO_NO_ENCONTRADA, momento)

    def _otro_pendiente(self, consulta: ConsultaConciliacion) -> bool:
        """Otro caso con conciliación pendiente y el mismo documento."""
        ventana = timedelta(days=self._cfg.conciliacion_ventana_dias)
        otros = self._kb.conciliaciones_pendientes_por_documento(
            consulta.documento, (consulta.recibido_en - ventana).date(), (consulta.recibido_en + ventana).date())
        return any(sid != consulta.solicitud_id for sid in otros)

    def _ocupados(self, consulta: ConsultaConciliacion, candidatos: list[RadicadoExistente]) -> set[str]:
        numeros = sorted({c.numero_radicado for c in candidatos} - {consulta.numero_radicado})
        if not numeros:
            return set()
        return {n for n, sid in self._kb.solicitudes_por_radicado(numeros).items() if sid != consulta.solicitud_id}

    def _sin_busqueda(self, caso: Caso, momento: datetime) -> str:
        """Sin búsqueda por documento no hay cómo encontrar el radicado: el caso no se consulta ni vence."""
        caso.conciliacion = caso.conciliacion.model_copy(update={
            "motivo": MOTIVO_SIN_BUSQUEDA,
            "proxima_consulta": momento + timedelta(seconds=self._cfg.conciliacion_espera_maxima_s)})
        self._casos.guardar(caso)
        return "deshabilitada"

    def _aplicar(self, caso: Caso, solicitud: Solicitud, correlacion: Correlacion, momento: datetime) -> None:
        r, c = correlacion.radicado, caso.conciliacion
        valores = {k: str(v) for k, v in r.valores.items()}
        comparacion = comparar(valores_sugeridos(caso), valores)
        origen = r.origen or c.origen
        caso.conciliacion = c.model_copy(update={
            "estado": EstadoConciliacion.CONCILIADA, "intentos": c.intentos + 1, "motivo": None,
            "proxima_consulta": None, "metodo": correlacion.metodo, "origen": origen,
            "numero_radicado": r.numero_radicado, "expediente": r.expediente, "estado_final": r.estado,
            "usuario": r.usuario, "radicado_en": r.radicado_en, "valores_finales": valores,
            "comparacion": comparacion, "conciliada_en": momento})
        if not ya_radicado(caso):
            caso.radicacion = radicacion_conciliada(caso, solicitud, r, correlacion.metodo)
            transicion(caso, EstadoSolicitud.RADICADA)
        self._casos.guardar(caso)
        retenidos = retenidos_en(caso.radicacion)
        if retenidos:
            log.warning("conciliacion: anexos nuevos retenidos; radicado asociado sin marca solicitud=%s anexos=%d",
                        caso.solicitud_id, retenidos, extra={"alerta": ALERTA_RETENIDOS,
                                                             "solicitud_id": caso.solicitud_id})
        iguales = sorted(k for k, v in comparacion.items() if v)
        self._auditar(caso.solicitud_id, "conciliada", metodo=correlacion.metodo, numero_radicado=r.numero_radicado,
                      expediente=r.expediente, origen=origen.value if origen else None,
                      campos_sin_corregir=iguales, campos_corregidos=sorted(set(comparacion) - set(iguales)),
                      campos_no_comparables=sorted(r.no_comparables), anexos_retenidos=retenidos,
                      acierto=AciertoCampo(len(comparacion), len(iguales)).porcentaje)

    def _reprogramar(self, caso: Caso, motivo: str, momento: datetime) -> str:
        c = caso.conciliacion
        intentos = c.intentos + 1
        if momento >= c.desde + timedelta(days=self._parametros.dias_maximos_conciliacion):
            caso.conciliacion = c.model_copy(update={"estado": EstadoConciliacion.SIN_CONCILIAR, "intentos": intentos,
                                                     "motivo": motivo, "proxima_consulta": None})
            self._casos.guardar(caso)
            log.error("conciliacion: plazo vencido sin radicado final solicitud=%s motivo=%s intentos=%d",
                      caso.solicitud_id, motivo, intentos,
                      extra={"alerta": ALERTA_SIN_CONCILIAR, "solicitud_id": caso.solicitud_id})
            self._auditar(caso.solicitud_id, "sin_conciliar", motivo=motivo, intentos=intentos)
            return "sin_conciliar"
        siguiente = momento + espera(intentos, self._cfg.conciliacion_espera_inicial_s,
                                     self._cfg.conciliacion_espera_maxima_s)
        caso.conciliacion = c.model_copy(update={"intentos": intentos, "motivo": motivo,
                                                 "proxima_consulta": siguiente})
        self._casos.guardar(caso)
        self._auditar(caso.solicitud_id, "no_conciliada", motivo=motivo, intentos=intentos,
                      proxima_consulta=siguiente.isoformat())
        return _RESULTADO_POR_MOTIVO.get(motivo, "no_encontradas")

    def _auditar(self, solicitud_id: str, accion: str, **detalle: object) -> None:
        self._auditoria.registrar(EventoAuditoria(solicitud_id=solicitud_id, etapa="p2.conciliacion", accion=accion,
                                                  detalle=detalle))
