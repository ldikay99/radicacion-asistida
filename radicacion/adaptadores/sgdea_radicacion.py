"""Radicación en SGDEA."""
from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

import httpx

from radicacion.adaptadores.sgdea_cliente import (
    ALERTA_CONFIGURACION,
    ClienteSGDEA,
    ErrorConfiguracion,
    ErrorSGDEA,
    RespuestaIncierta,
    SinConexion,
    json_respuesta,
    lista_registros,
    primero,
)
from radicacion.campos.sgdea import (
    SIN_CODIGO,
    SIN_VALOR,
    CatalogoSGDEA,
    Codigos,
    Tramite,
    clave_archivo,
    codificar,
    nombres_archivo,
    sin_tildes,
)
from radicacion.campos.documentos import exige_numero
from radicacion.campos.validadores import codigo_sgdea
from radicacion.dominio.modelos import (
    ADJUNTO_SOPORTE,
    FORMATO_REFERENCIA,
    CampoRechazado,
    Caso,
    Desenlace,
    ResultadoRadicacion,
    Solicitud,
    TipoGestion,
    ahora,
    referencia_solicitud,
)
from radicacion.p2_analisis.radicador import clasificacion_final
from radicacion.puertos import OriginalesAnexos, OriginalNoDisponible, RegistroAuditoria, VerificacionRadicacion
from radicacion.seguridad import nombre_con_extension_real
from radicacion.reglas.catalogo import Catalogo
from radicacion.texto import solo_digitos

log = logging.getLogger(__name__)

SOPORTE = ADJUNTO_SOPORTE
SIN_IDENTIFICAR = "sin_identificar"
NO_RADICABLE = "codigo_no_radicable"
_CODIGO_ERROR = re.compile(r"\b[A-Z]{2,10}-[A-Z]{2,20}-\d{3,5}\b")
_YA_EXISTE = re.compile(r"already exists|ya existe|duplicad", re.IGNORECASE)
_PISTAS_ARCHIVO = re.compile(r"archivo|filename|file name|nombre del documento", re.IGNORECASE)
_MAX_TEXTO_ERROR = 8000
_PREFIJO_CAUSA = "error al radicar entrada:"
_REINTENTAR = re.compile(r"intente nuevamente", re.IGNORECASE)

CANAL = "canalRadicacion"
MEDIO_RESPUESTA = "medioRespuesta"
USUARIO_CREADOR = "usuarioCreador"
AUTORIZACION_DATOS = "autorizacionDatos"
OFICINA = "oficina"
DESCRIPCION = "descripcion"
ARCHIVOS = "files"
SOPORTES = "storageIds"
REENVIO = "reenvio_tras_verificar"
# La causa que se registra llega hasta el primer valor: lo que sigue puede ser un dato personal.
_VALOR_EN_CAUSA = re.compile(r"[\d:=@(\[{'\"«“]")
MAX_REENVIOS_RECHAZADOS = 2


@dataclass(frozen=True)
class ParametrosRadicacion:
    """El canal de radicación no es un parámetro: cada trámite tiene su código en `sgdea.yaml` (`canal_radicacion`)."""
    usuario_creador: int
    max_verificaciones: int = 3
    max_intentos_adjuntos: int = 3
    formato_referencia: str = FORMATO_REFERENCIA
    # La réplica va minutos atrás: antes de esta espera, no hallar el radicado no cuenta como verificación.
    espera_replica: timedelta = timedelta(minutes=60)
    margen_ventana: timedelta = timedelta(hours=1)


@dataclass(frozen=True)
class DocumentoAdjunto:
    nombre: str
    contenido: bytes = field(repr=False)
    mime: str = "application/octet-stream"
    clave: str = ""


@dataclass(frozen=True)
class ResultadoAdjuntos:
    pendientes: list[str]
    intentos: int
    verificado: bool
    motivo: str | None = None


@dataclass
class _Formulario:
    campos: dict[str, str] = field(default_factory=dict)
    rechazos: list[CampoRechazado] = field(default_factory=list)
    observaciones: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Documentos:
    adjuntos: list[DocumentoAdjunto]
    cuarentena: list[tuple[str, str]]
    en_sgdea: list[str]
    sin_original: list[tuple[str, str]] = field(default_factory=list)   # (anexo, motivo): no se radica sin ellos


@dataclass(frozen=True)
class _ErrorValidacion:
    campos_sgdea: list[str]
    codigo: str | None
    texto: str
    causa: str = ""


MotivosBloqueo = Callable[[str], dict[str, str]]


def motivos_bloqueo_desde_auditoria(auditoria: RegistroAuditoria) -> MotivosBloqueo:
    """Motivo (código del hallazgo bloqueante) de cada anexo en cuarentena, según la auditoría de seguridad de P1."""
    def leer(solicitud_id: str) -> dict[str, str]:
        motivos: dict[str, str] = {}
        for evento in auditoria.eventos(solicitud_id):
            if evento.etapa != "p1.seguridad":
                continue
            for h in evento.detalle.get("hallazgos") or []:
                if isinstance(h, dict) and h.get("severidad") in ("bloqueante", "cuarentena") and h.get("anexo_id"):
                    motivos.setdefault(str(h["anexo_id"]), str(h.get("codigo") or "bloqueado"))
        return motivos
    return leer


class RadicacionSGDEA:
    def __init__(self, cliente: ClienteSGDEA, originales: OriginalesAnexos, catalogo: Catalogo,
                 parametros: ParametrosRadicacion, *, codigos: Codigos = codigo_sgdea,
                 motivos_bloqueo: MotivosBloqueo | None = None, verificacion: VerificacionRadicacion | None = None,
                 reloj: Callable[[], datetime] = ahora,
                 activos: frozenset[TipoGestion] = frozenset({TipoGestion.MEDICINA_LABORAL})) -> None:
        self._cliente = cliente
        self._activos = activos
        self._originales = originales
        self._catalogo = catalogo
        self._cat: CatalogoSGDEA = cliente.catalogo
        self._p = parametros
        self._codigos = codigos
        self._motivos_bloqueo = motivos_bloqueo
        self._verificacion = verificacion
        self._reloj = reloj
        self._por_sgdea = {d.sgdea: n for n, d in catalogo.campos.items() if d.sgdea}

    def radicar(self, caso: Caso, solicitud: Solicitud) -> ResultadoRadicacion:
        with self._originales.en_uso(solicitud.id):
            return self._radicar_o_continuar(caso, solicitud)

    def _radicar_o_continuar(self, caso: Caso, solicitud: Solicitud) -> ResultadoRadicacion:
        previo = caso.radicacion
        try:
            if previo and previo.exitoso and previo.numero_radicado:
                resultado = self._sin_perder(previo, self._completar_adjuntos, previo, solicitud)
            elif previo and previo.desenlace == Desenlace.POR_VERIFICAR:
                resultado = self._verificar_sin_perder(previo, solicitud)
            else:
                resultado = self._radicar(caso, solicitud)
        except ErrorConfiguracion as error:
            resultado = self._configuracion(f"{error.operacion}:{error.estado}")
        except SinConexion as error:
            resultado = _aplazado(f"sin_conexion:{error.operacion}")
        if previo and REENVIO not in resultado.observaciones:
            resultado.observaciones.extend(o for o in previo.observaciones if o == REENVIO)
        log.info("radicacion sgdea solicitud=%s desenlace=%s motivo=%s", solicitud.id,
                 resultado.desenlace.value if resultado.desenlace else None, resultado.motivo)
        return resultado

    @staticmethod
    def _sin_perder(previo: ResultadoRadicacion, paso: Callable[..., ResultadoRadicacion],
                    *args: object) -> ResultadoRadicacion:
        """Con un radicado creado, una falla no puede cambiar el desenlace: se repite en otra corrida."""
        try:
            return paso(*args)
        except Exception as error:
            log.warning("continuacion de radicacion aplazada error=%s", type(error).__name__)
            return previo

    def _verificar_sin_perder(self, previo: ResultadoRadicacion, solicitud: Solicitud) -> ResultadoRadicacion:
        try:
            return self._verificar(previo, solicitud)
        except ErrorConfiguracion as error:
            log.error("sgdea.error_configuracion motivo=verificar:%s:%s", error.operacion, error.estado,
                      extra={"alerta": ALERTA_CONFIGURACION, "solicitud_id": solicitud.id})
            return previo.model_copy(update={"intentos_verificacion": previo.intentos_verificacion + 1})
        except Exception as error:
            log.warning("verificacion de radicacion aplazada error=%s", type(error).__name__)
            return previo

    def _sin_verificacion(self, previo: ResultadoRadicacion, intentos: int) -> ResultadoRadicacion:
        desenlace = Desenlace.RADICACION_AMBIGUA if intentos >= self._p.max_verificaciones else previo.desenlace
        return previo.model_copy(update={"intentos_verificacion": intentos, "desenlace": desenlace})

    def _radicar(self, caso: Caso, solicitud: Solicitud) -> ResultadoRadicacion:
        tipo, subtipo = clasificacion_final(caso)
        if tipo not in self._activos and caso.decision_persona is None:
            return _rechazo([CampoRechazado(campo="tipo_tramite", motivo="flujo_no_activo")], [])
        tramite = self._cat.tramite(tipo)
        if tramite is None:
            return _rechazo([CampoRechazado(campo="tipo_tramite", motivo="tramite_sin_radicacion_sgdea")], [])
        oficina = solo_digitos(caso.asignacion.codigo_oficina or "") if caso.asignacion else ""
        if not oficina:
            return self._configuracion("oficina_sin_codigo")
        canal = self._cat.canal(tipo)
        if canal is None:
            return self._configuracion("canal_sin_codigo")
        try:
            formulario = self._formulario(caso, tipo, subtipo, tramite)
            documentos = self._documentos(solicitud, formulario)
        except Exception as error:
            log.warning("radicacion sgdea: falla al preparar el envio error=%s", type(error).__name__)
            return _aplazado(f"preparacion:{type(error).__name__}")
        if formulario.rechazos:
            return _rechazo(formulario.rechazos, formulario.observaciones)
        soportes: list[str] | None = None
        if self._cat.rutas.presign:
            try:
                subida = self._subir_soportes(documentos.adjuntos, formulario.observaciones)
            except ErrorConfiguracion:
                raise
            except ErrorSGDEA as error:
                return _aplazado(f"soportes:{error.clase}", formulario.observaciones)
            if isinstance(subida, ResultadoRadicacion):
                return subida
            soportes = subida
        formulario.campos.update({
            CANAL: str(canal), USUARIO_CREADOR: str(self._p.usuario_creador),
            MEDIO_RESPUESTA: str(self._cat.sistema.medio_respuesta), OFICINA: oficina,
            AUTORIZACION_DATOS: "true" if self._cat.sistema.autorizacion_datos else "false",
            DESCRIPCION: descripcion_radicado(solicitud, documentos),
        })
        self._marcar_referencia(formulario, solicitud)
        self._regla_oficina(formulario)
        enviado_en = self._reloj()
        resultado = self._enviar(caso, solicitud, tramite, formulario, documentos, soportes)
        if resultado.desenlace == Desenlace.POR_VERIFICAR and resultado.enviado_en is None:
            resultado.enviado_en = enviado_en
        return resultado

    def _enviar(self, caso: Caso, solicitud: Solicitud, tramite: Tramite, formulario: _Formulario,
                documentos: Documentos, soportes: list[str] | None = None) -> ResultadoRadicacion:
        campos, adjuntos, observaciones = dict(formulario.campos), list(documentos.adjuntos), list(formulario.observaciones)
        url = self._cliente.url("api", tramite.radicar)
        for intento in (0, 1):
            envio = {"data": campos, "files": multipart(adjuntos)} if soportes is None \
                else {"files": partes_texto(campos, soportes)}
            try:
                respuesta = self._cliente.solicitar("POST", url, operacion="radicar", **envio,
                                                    cabeceras=self._idempotencia(solicitud, intento),
                                                    timeout=self._cliente.cfg.timeout_radicacion_s)
            except RespuestaIncierta:
                return _por_verificar("sin_respuesta_tras_envio", observaciones)
            estado = respuesta.status_code
            vinculados = adjuntos if soportes is None else []  # con storageIds SGDEA los vincula al radicar
            if 200 <= estado < 300:
                return self._radicado(respuesta, caso, tramite, vinculados, observaciones)
            if estado == 409 or (estado in (400, 422) and _YA_EXISTE.search(respuesta.text[:_MAX_TEXTO_ERROR])):
                return self._asociar(solicitud, vinculados, observaciones, f"http_{estado}")
            if estado >= 500:
                return _por_verificar(f"http_{estado}", observaciones)
            if estado in (400, 422):
                error = self._error_validacion(respuesta)
                log.warning("sgdea.radicacion_rechazada solicitud=%s http=%s codigo=%s campos=%s causa=%s", solicitud.id,
                            estado, error.codigo, error.campos_sgdea, _VALOR_EN_CAUSA.split(error.causa, 1)[0].strip()[:120])
                clase, campos_dato = self._clase_error(error)
                if clase == "incierto":
                    return _por_verificar(f"http_{estado}", [*observaciones, f"error_sgdea:{error.codigo or 'sin_codigo'}"])
                if clase == "configuracion":
                    return self._configuracion(f"radicar:{error.codigo}", observaciones)
                if clase == "dato":
                    return _rechazo([CampoRechazado(campo=c, motivo=error.codigo or "validacion_sgdea")
                                     for c in campos_dato], observaciones)
                corregido = self._corregir(error, campos, adjuntos, soportes is None) if intento == 0 else None
                if corregido is None:
                    return _rechazo(self._rechazos(error), observaciones)
                campos, adjuntos, nota = corregido
                observaciones.append(nota)
                continue
            if estado in (408, 429):
                return _aplazado(f"http_{estado}", observaciones)
            return self._configuracion(f"radicar:{estado}", observaciones)
        raise AssertionError("inalcanzable")

    def _clase_error(self, error: _ErrorValidacion) -> tuple[str, list[str]]:
        """Toda falla llega como 400: solo las previas al radicado se corrigen; otra pudo crearlo."""
        reglas = self._cat.errores
        if reglas is None:
            return "formato", []
        if error.codigo is None:
            return "incierto", []
        if any(error.codigo.startswith(p) for p in reglas.antes_de_crear):
            return "formato", []
        if error.codigo != reglas.codigo_radicacion:
            return "incierto", []
        if any(error.causa.startswith(c) for c in reglas.causas_de_configuracion):
            return "configuracion", []
        for causa, campos in reglas.causas_de_dato.items():
            if error.causa.startswith(causa):
                return "dato", campos
        return "incierto", []

    def _subir_soportes(self, adjuntos: list[DocumentoAdjunto],
                        observaciones: list[str]) -> list[str] | ResultadoRadicacion:
        """Los soportes se suben antes de radicar: uno que SGDEA rechaza no deja un radicado a medias."""
        alm = self._cat.almacenamiento
        pesos = [len(d.contenido) for d in adjuntos]
        if len(adjuntos) > alm.max_archivos or sum(pesos) > alm.max_bytes_total or \
                any(p > alm.max_bytes_archivo for p in pesos):
            return _rechazo([CampoRechazado(campo="anexos", motivo="anexos_superan_limite")], observaciones)
        cuerpo = {"modulo": alm.modulo, "origenTipo": alm.origen_tipo, "origenId": 0,
                  "tipoDocumento": alm.tipo_documento, "correlationId": f"TMP-{uuid.uuid4()}",
                  "archivos": [{"nombre": d.nombre, "contentType": d.mime, "tamanoBytes": len(d.contenido)}
                               for d in adjuntos]}
        respuesta = self._cliente.solicitar("POST", self._cliente.url("api", self._cat.rutas.presign),
                                            operacion="presign", json=cuerpo)
        if respuesta.status_code != 200:
            return self._falla_previa("presign", respuesta.status_code, observaciones)
        reservas = lista_registros(json_respuesta(respuesta, "presign"))
        if len(reservas) != len(adjuntos):
            return self._configuracion("presign:respuesta_incompleta", observaciones)
        rechazados = sum(1 for r in reservas if r.get("rechazado") is True)
        if rechazados:
            return _rechazo([CampoRechazado(campo="anexos", motivo="anexo_rechazado_por_sgdea")],
                            [*observaciones, f"anexos_rechazados:{rechazados}"])
        ids: list[str] = []
        for documento, reserva in zip(adjuntos, reservas):
            id_soporte, destino = primero(reserva, ["storageId"]), primero(reserva, ["putUrl"])
            if not id_soporte or not destino:
                return self._configuracion("presign:sin_destino", observaciones)
            if reserva.get("nombre") not in (None, documento.nombre):
                return self._configuracion("presign:orden_distinto", observaciones)
            estado = self._cliente.subir_firmado(destino, documento.contenido, documento.mime)
            if not 200 <= estado < 300:
                return self._falla_previa("subida_soporte", estado, observaciones)
            ids.append(id_soporte)
        url = self._cliente.url("api", self._cat.rutas.confirmar_documento)
        for id_soporte in ids:
            respuesta = self._cliente.solicitar("POST", url, operacion="confirmar_documento",
                                                json={"modulo": alm.modulo, "storageId": id_soporte})
            if respuesta.status_code == 400 and _REINTENTAR.search(respuesta.text[:_MAX_TEXTO_ERROR]):
                return _aplazado("confirmar_documento:reintentar", observaciones)
            if respuesta.status_code == 400:
                return _rechazo([CampoRechazado(campo="anexos", motivo="anexo_no_valido_para_sgdea")],
                                observaciones)
            if respuesta.status_code != 200:
                return self._falla_previa("confirmar_documento", respuesta.status_code, observaciones)
        return ids

    def _falla_previa(self, operacion: str, estado: int, observaciones: list[str]) -> ResultadoRadicacion:
        """Falla antes de radicar: nada quedó creado, se repite en otra corrida salvo que sea de configuración."""
        if estado >= 500 or estado in (408, 429):
            return _aplazado(f"{operacion}:{estado}", observaciones)
        return self._configuracion(f"{operacion}:{estado}", observaciones)

    def _idempotencia(self, solicitud: Solicitud, intento: int) -> dict[str, str] | None:
        """Llave de idempotencia (si está configurada): el id de la solicitud; el reenvío corregido, `<id>-2`."""
        nombre = self._cat.sistema.cabecera_idempotencia
        if not nombre:
            return None
        return {nombre: solicitud.id if intento == 0 else f"{solicitud.id}-{intento + 1}"}

    def _radicado(self, respuesta: httpx.Response, caso: Caso, tramite: Tramite, adjuntos: list[DocumentoAdjunto],
                  observaciones: list[str]) -> ResultadoRadicacion:
        try:
            cuerpo = json_respuesta(respuesta, "radicar")
        except ErrorSGDEA:
            return _por_verificar("respuesta_sin_numero", observaciones)
        claves = self._cat.respuesta
        numero = primero(cuerpo, claves.numero_radicado)
        if not numero:
            return _por_verificar("respuesta_sin_numero", observaciones)
        id_radicado = primero(cuerpo, claves.id_radicado)
        if not self._trazabilidad(caso, tramite, numero, id_radicado):
            observaciones.append("trazabilidad_no_creada")
        return self._con_adjuntos(Desenlace.RADICADO, numero, id_radicado, adjuntos, observaciones)

    def _asociar(self, solicitud: Solicitud, adjuntos: list[DocumentoAdjunto], observaciones: list[str],
                 motivo: str) -> ResultadoRadicacion:
        existente = self._buscar(solicitud)
        if existente is None:
            return _por_verificar(motivo, observaciones)
        numero, id_radicado = existente
        return self._con_adjuntos(Desenlace.DUPLICADO_ASOCIADO, numero, id_radicado, adjuntos,
                                  [*observaciones, f"asociado_por:{motivo}"])

    def _verificar(self, previo: ResultadoRadicacion, solicitud: Solicitud) -> ResultadoRadicacion:
        intentos = previo.intentos_verificacion + 1
        if not self._cat.rutas.consultar_por_referencia and self._verificacion is not None:
            return self._verificar_en_replica(previo, solicitud)
        if not self._cat.rutas.consultar_por_referencia:
            return previo.model_copy(update={
                "intentos_verificacion": intentos, "desenlace": Desenlace.RADICACION_AMBIGUA,
                "observaciones": [*previo.observaciones, "verificacion_no_disponible"]})
        existente = self._buscar(solicitud, propagar_fallas=True)
        if existente is not None:
            numero, id_radicado = existente
            adjuntos = self._documentos(solicitud, _Formulario()).adjuntos
            return self._con_adjuntos(Desenlace.RADICADO, numero, id_radicado, adjuntos,
                                      [*previo.observaciones, "verificado_tras_respuesta_ambigua"],
                                      intentos_verificacion=intentos)
        return self._sin_verificacion(previo, intentos)

    def _verificar_en_replica(self, previo: ResultadoRadicacion, solicitud: Solicitud) -> ResultadoRadicacion:
        enviado, momento = previo.enviado_en or solicitud.recibido_en, self._reloj()
        margen = self._p.margen_ventana
        hallados = self._verificacion.radicados_con_marca(
            referencia_solicitud(solicitud.id, self._p.formato_referencia), self._p.usuario_creador,
            enviado - margen, momento + margen)
        intentos = previo.intentos_verificacion + 1
        if len(hallados) == 1:
            adjuntos = self._documentos(solicitud, _Formulario()).adjuntos
            return self._con_adjuntos(Desenlace.RADICADO, hallados[0].numero_radicado, hallados[0].id_sgdea, adjuntos,
                                      [*previo.observaciones, "verificado_en_replica"],
                                      intentos_verificacion=intentos)
        if hallados:
            return previo.model_copy(update={
                "intentos_verificacion": intentos, "desenlace": Desenlace.RADICACION_AMBIGUA,
                "observaciones": [*previo.observaciones, f"referencia_en_varios_radicados:{len(hallados)}"]})
        if momento - enviado < self._p.espera_replica:
            return previo
        if intentos < self._p.max_verificaciones or not self._verificacion.al_dia_desde(enviado + margen):
            return previo.model_copy(update={"intentos_verificacion": intentos})
        return self._reintentar(previo)

    @staticmethod
    def _reintentar(previo: ResultadoRadicacion) -> ResultadoRadicacion:
        """El radicado no se creó: se envía otra vez, salvo que SGDEA rechace siempre el mismo caso."""
        reenvios = previo.observaciones.count(REENVIO)
        codigo = next((o.partition(":")[2] for o in previo.observaciones if o.startswith("error_sgdea:")), None)
        if codigo and reenvios >= MAX_REENVIOS_RECHAZADOS:
            return _rechazo([CampoRechazado(campo=SIN_IDENTIFICAR, motivo=codigo)], previo.observaciones)
        return _aplazado("sin_radicado_en_sgdea", [REENVIO] * (reenvios + 1))

    def _buscar(self, solicitud: Solicitud, propagar_fallas: bool = False) -> tuple[str, str | None] | None:
        ruta = self._cat.rutas.consultar_por_referencia
        if not ruta:
            return None
        operacion = "consultar_por_referencia"
        try:
            respuesta = self._cliente.solicitar("GET", self._cliente.url("api", ruta, referencia=solicitud.id),
                                                operacion=operacion)
            if respuesta.status_code >= 500 and propagar_fallas:
                raise RespuestaIncierta(operacion, respuesta.status_code)
            if respuesta.status_code != 200:
                return None
            registros = lista_registros(json_respuesta(respuesta, operacion))
        except ErrorConfiguracion:
            raise
        except (SinConexion, RespuestaIncierta):
            if propagar_fallas:
                raise
            return None
        except ErrorSGDEA:
            return None
        claves = self._cat.respuesta
        hallados = {n: primero(r, claves.id_radicado) for r in registros if (n := primero(r, claves.numero_radicado))}
        return next(iter(hallados.items())) if len(hallados) == 1 else None

    def _con_adjuntos(self, desenlace: Desenlace, numero: str, id_radicado: str | None,
                      adjuntos: list[DocumentoAdjunto], observaciones: list[str],
                      intentos_verificacion: int = 0) -> ResultadoRadicacion:
        sincronia = self._sincronizar(id_radicado, adjuntos, 0) if id_radicado else \
            ResultadoAdjuntos([], 0, False, "sin_id_radicado")
        if not sincronia.verificado and not sincronia.pendientes:
            observaciones = [*observaciones, "adjuntos_sin_verificar"]
        return ResultadoRadicacion(exitoso=True, numero_radicado=numero, id_sgdea=id_radicado, desenlace=desenlace,
                                   motivo="adjuntos_pendientes" if sincronia.pendientes else None,
                                   adjuntos_pendientes=sincronia.pendientes, intentos_adjuntos=sincronia.intentos,
                                   intentos_verificacion=intentos_verificacion, observaciones=observaciones)

    def _completar_adjuntos(self, previo: ResultadoRadicacion, solicitud: Solicitud) -> ResultadoRadicacion:
        if not previo.adjuntos_pendientes:
            return previo
        if previo.intentos_adjuntos >= self._p.max_intentos_adjuntos or not previo.id_sgdea:
            return previo.model_copy(update={
                "adjuntos_pendientes": [], "motivo": "adjuntos_incompletos",
                "observaciones": [*previo.observaciones, f"adjuntos_no_confirmados:{len(previo.adjuntos_pendientes)}"]})
        pendientes = set(previo.adjuntos_pendientes)
        documentos = self._documentos(solicitud, _Formulario())
        todos = documentos.adjuntos
        adjuntos = [d for d in todos if d.clave in pendientes]
        sin_original = [a for a, _ in documentos.sin_original if a in pendientes]
        desconocidos = len(pendientes - {d.clave for d in adjuntos}) - len(sin_original)
        sincronia = self._sincronizar(previo.id_sgdea, adjuntos, previo.intentos_adjuntos, esperados=len(todos))
        observaciones = [*previo.observaciones, f"adjuntos_desconocidos:{desconocidos}"] if desconocidos \
            else previo.observaciones
        if sin_original:
            observaciones = [*observaciones, f"anexo_original_no_disponible:{len(sin_original)}"]
        return previo.model_copy(update={"adjuntos_pendientes": sincronia.pendientes,
                                         "intentos_adjuntos": sincronia.intentos, "observaciones": observaciones,
                                         "motivo": "adjuntos_pendientes" if sincronia.pendientes else None})

    def _sincronizar(self, id_radicado: str, documentos: list[DocumentoAdjunto], intentos: int, *,
                     esperados: int | None = None) -> ResultadoAdjuntos:
        """Una pasada: consulta lo que tiene SGDEA, sube lo que falta y vuelve a consultar."""
        if not documentos:
            return ResultadoAdjuntos([], intentos, True)
        faltantes = self._faltantes(id_radicado, documentos, esperados)
        if faltantes is None:
            return ResultadoAdjuntos([d.clave for d in documentos], intentos + 1, False, "documentos_no_consultables")
        if not faltantes:
            return ResultadoAdjuntos([], intentos, True)
        intentos += 1
        try:
            respuesta = self._cliente.solicitar(
                "POST", self._cliente.url("api", self._cat.rutas.adjuntos, id=id_radicado), operacion="adjuntos",
                files=multipart(faltantes), timeout=self._cliente.cfg.timeout_radicacion_s)
            subidos = 200 <= respuesta.status_code < 300
        except ErrorConfiguracion as error:
            log.error("sgdea.error_configuracion motivo=adjuntos:%s", error.estado,
                      extra={"alerta": ALERTA_CONFIGURACION})
            subidos = False
        except ErrorSGDEA:
            subidos = False
        if not subidos:
            return ResultadoAdjuntos([d.clave for d in faltantes], intentos, True, "adjuntos_no_subidos")
        restantes = self._faltantes(id_radicado, faltantes, esperados)
        return ResultadoAdjuntos([d.clave for d in restantes or []], intentos, restantes is not None)

    def _faltantes(self, id_radicado: str, documentos: list[DocumentoAdjunto],
                   esperados: int | None = None) -> list[DocumentoAdjunto] | None:
        """Documentos que SGDEA no reporta por nombre."""
        try:
            en_sgdea = self._cliente.documentos_radicado(id_radicado)
        except ErrorSGDEA as error:
            if isinstance(error, ErrorConfiguracion):
                log.error("sgdea.error_configuracion motivo=documentos_radicado:%s", error.estado,
                          extra={"alerta": ALERTA_CONFIGURACION})
            return None
        presentes = {clave_archivo(d.nombre) for d in en_sgdea}
        faltan = [d for d in documentos if clave_archivo(d.nombre) not in presentes]
        prefijo = self._cat.sistema.prefijo_documento_generado.upper()
        propios = [d for d in en_sgdea if not d.nombre.upper().startswith(prefijo)]
        # SGDEA puede renombrar lo recibido: sin coincidir por nombre, cuenta si tiene tantos como todo el radicado.
        return [] if faltan and len(propios) >= (esperados or len(documentos)) else faltan

    def _documentos(self, solicitud: Solicitud, formulario: _Formulario) -> Documentos:
        documentos = documentos_solicitud(solicitud, self._originales, self._cat, self._motivos_bloqueo)
        formulario.rechazos.extend(CampoRechazado(campo="anexos", motivo=motivo) for _, motivo in documentos.sin_original)
        if documentos.cuarentena:
            formulario.observaciones.append(f"anexos_en_cuarentena:{len(documentos.cuarentena)}")
        return documentos

    def _formulario(self, caso: Caso, tipo: TipoGestion, subtipo: str | None, tramite: Tramite) -> _Formulario:
        """Los campos con nombre SGDEA: valor final del caso, codificado con los catálogos."""
        f = _Formulario()
        estados = {c.campo: c for c in caso.validacion.campos} if caso.validacion else {}
        obligatorios = set(self._catalogo.requeridos(tipo))
        sistema = self._cat.sistema
        for nombre, d in self._catalogo.campos.items():
            if not d.sgdea:
                continue
            if nombre == "tipo_tramite":
                f.campos[d.sgdea] = tramite.tipo_tramite
                continue
            if nombre == "tipo_solicitud":
                codigo = self._codigo_subtipo(tipo, subtipo)
                if codigo is None:
                    f.rechazos.append(CampoRechazado(campo=nombre, motivo=SIN_CODIGO if subtipo else SIN_VALOR))
                elif self._no_radicable(nombre, codigo):
                    f.rechazos.append(CampoRechazado(campo=nombre, motivo=NO_RADICABLE))
                else:
                    f.campos[d.sgdea] = codigo
                continue
            estado = estados.get(nombre)
            valor = estado.valor if estado else None
            if valor is None and self._sin_numero(d, estados):
                f.campos[d.sgdea] = ""
                f.observaciones.append(f"sin_numero:{nombre}")
                continue
            if valor is None and nombre in sistema.omitir_sin_dato and nombre not in obligatorios:
                f.observaciones.append(f"sin_dato_omitido:{nombre}")
                continue
            if valor is None and nombre in self._cat.si_falta and nombre not in obligatorios:
                defecto = self._cat.si_falta[nombre]
                f.campos[d.sgdea] = ("true" if defecto else "false") if isinstance(defecto, bool) else defecto
                f.observaciones.append(f"valor_por_defecto:{nombre}")
                continue
            codificado = codificar(d, valor, sistema.formato_fecha, self._codigos, tramite=tipo)
            if codificado.valor is None:
                f.rechazos.append(CampoRechazado(campo=nombre, motivo=codificado.motivo or SIN_VALOR))
            elif self._no_radicable(nombre, codificado.valor):
                f.rechazos.append(CampoRechazado(campo=nombre, motivo=NO_RADICABLE))
            else:
                f.campos[d.sgdea] = codificado.valor
        self._regla_constancia(f)
        return f

    @staticmethod
    def _sin_numero(d, estados: dict) -> bool:
        """Documento sin número porque su tipo lo declara (NG "Ninguno"): se envía vacío, no se rechaza."""
        campo_tipo = d.contexto.get("tipo_documento")
        tipo = estados.get(campo_tipo).valor if campo_tipo and estados.get(campo_tipo) else None
        return d.validador == "documento" and bool(tipo) and not exige_numero(tipo)

    def _regla_constancia(self, f: _Formulario) -> None:
        """El DTO no admite constancia sin fecha de dictamen: se envía en false y queda anotado."""
        constancia = self._catalogo.campos["constancia_ejecutoria"].sgdea
        fecha = self._catalogo.campos["fecha_dictamen"].sgdea
        sin_fecha = f.campos.get(fecha) == self._cat.si_falta.get("fecha_dictamen")
        if self._cat.sistema.constancia_requiere_fecha and f.campos.get(constancia) == "true" and sin_fecha:
            f.campos[constancia] = "false"
            f.observaciones.append("constancia_sin_fecha_dictamen")

    def _no_radicable(self, nombre: str, codigo: str) -> bool:
        return codigo.isdigit() and int(codigo) in self._cat.no_radicables.get(nombre, ())

    def _regla_oficina(self, f: _Formulario) -> None:
        """La constancia y la oficina automática cierran el caso en SGDEA: van juntas y solo para juntas."""
        regla = self._cat.constancia
        if regla is None:
            return
        constancia = self._catalogo.campos["constancia_ejecutoria"].sgdea
        tipo = self._catalogo.campos["tipo_solicitud"].sgdea
        automatica = f.campos.get(OFICINA) == regla.oficina_automatica
        if f.campos.get(constancia) == "true" and not (automatica and f.campos.get(tipo) == str(regla.tipo_solicitud)):
            f.campos[constancia] = "false"
            f.observaciones.append("constancia_sin_cierre_automatico")
        if automatica and f.campos.get(constancia) != "true":
            f.campos[OFICINA] = regla.oficina_respaldo
            f.observaciones.append("oficina_automatica_sin_constancia")

    def _codigo_subtipo(self, tipo: TipoGestion, subtipo: str | None) -> str | None:
        definicion = self._catalogo.tipo(tipo)
        if not subtipo or definicion is None or subtipo not in definicion.subtipos:
            return None
        codigo = definicion.subtipos[subtipo].codigo_sgdea
        return str(codigo) if codigo is not None else None

    def _marcar_referencia(self, formulario: _Formulario, solicitud: Solicitud) -> None:
        """La marca de la solicitud va al inicio del campo de texto configurado: correlaciona la conciliación."""
        campo = self._cat.sistema.campo_referencia
        marca = referencia_solicitud(solicitud.id, self._p.formato_referencia)
        formulario.campos[campo] = "\n".join(t for t in (marca, formulario.campos.get(campo)) if t)

    def _error_validacion(self, respuesta: httpx.Response) -> _ErrorValidacion:
        """Código y causa de `code` y `message` del cuerpo; el patrón del código solo si no es JSON."""
        texto = respuesta.text[:_MAX_TEXTO_ERROR]
        nombres = [*self._por_sgdea, CANAL, MEDIO_RESPUESTA, USUARIO_CREADOR, AUTORIZACION_DATOS, OFICINA,
                   DESCRIPCION, ARCHIVOS]
        campos = [n for n in nombres if re.search(rf"(?<![A-Za-z]){re.escape(n)}(?![A-Za-z])", texto)]
        try:
            cuerpo = respuesta.json()
        except ValueError:
            cuerpo = None
        if isinstance(cuerpo, dict):
            codigo = primero(cuerpo, ["code", "codigo"])
            causa = primero(cuerpo, ["message", "mensaje"]) or ""
        else:
            hallado = _CODIGO_ERROR.search(texto)
            codigo, causa = (hallado.group(0) if hallado else None), texto
        causa = sin_tildes(causa).casefold().removeprefix(_PREFIJO_CAUSA).strip()
        return _ErrorValidacion(campos, codigo, texto, causa)

    def _rechazos(self, error: _ErrorValidacion) -> list[CampoRechazado]:
        motivo = error.codigo or "validacion_sgdea"
        if not error.campos_sgdea:
            return [CampoRechazado(campo=SIN_IDENTIFICAR, motivo=motivo)]
        return [CampoRechazado(campo=self._por_sgdea.get(n, n), motivo=motivo) for n in error.campos_sgdea]

    def _corregir(self, error: _ErrorValidacion, campos: dict[str, str], adjuntos: list[DocumentoAdjunto],
                  archivos_en_envio: bool) -> tuple[dict[str, str], list[DocumentoAdjunto], str] | None:
        """Correcciones de formato (una sola vez): teléfonos solo dígitos y nombres de archivo más cortos."""
        nuevos, documentos, aplicadas = dict(campos), list(adjuntos), []
        for nombre in error.campos_sgdea:
            definicion = self._catalogo.campos.get(self._por_sgdea.get(nombre, ""))
            if definicion and definicion.validador == "telefono" and solo_digitos(nuevos.get(nombre, "")) != nuevos.get(nombre):
                nuevos[nombre] = solo_digitos(nuevos[nombre])
                aplicadas.append(nombre)
        if archivos_en_envio and (ARCHIVOS in error.campos_sgdea or _PISTAS_ARCHIVO.search(error.texto)):
            cortos = nombres_archivo([d.nombre for d in documentos], self._cat.sistema.max_nombre_archivo_corto)
            if cortos != [d.nombre for d in documentos]:
                documentos = [replace(d, nombre=n) for d, n in zip(documentos, cortos)]
                aplicadas.append(ARCHIVOS)
        if not aplicadas:
            return None
        return nuevos, documentos, "correccion_formato:" + ",".join(dict.fromkeys(aplicadas))

    def _trazabilidad(self, caso: Caso, tramite: Tramite, numero: str, id_radicado: str | None) -> bool:
        """Textos fijos y cortos del sistema; el comentario lleva la marca de la solicitud."""
        textos = self._cat.sistema.trazabilidad
        actor = textos.nombre
        accion = f"{actor} radicó el caso {numero}"
        marca = referencia_solicitud(caso.solicitud_id, self._p.formato_referencia)
        cuerpo = {"proceso": f"{tramite.proceso_trazabilidad}{id_radicado or numero}", "secuencia": numero,
                  "estado": textos.estado, "descripcion": accion, "comentario": f"{textos.comentario} {marca}",
                  "nombre": actor, "accion": accion, "tramite": tramite.nombre_trazabilidad}
        try:
            respuesta = self._cliente.solicitar("POST", self._cliente.url("api", self._cat.rutas.trazabilidad),
                                                operacion="trazabilidad", json=cuerpo)
        except ErrorSGDEA:
            return False
        return 200 <= respuesta.status_code < 300

    def _configuracion(self, motivo: str, observaciones: list[str] | None = None) -> ResultadoRadicacion:
        log.error("sgdea.error_configuracion motivo=%s", motivo)
        return ResultadoRadicacion(exitoso=False, error=Desenlace.ERROR_CONFIGURACION.value, motivo=motivo,
                                   desenlace=Desenlace.ERROR_CONFIGURACION, observaciones=list(observaciones or []))


def _aplazado(motivo: str, observaciones: list[str] | None = None) -> ResultadoRadicacion:
    return ResultadoRadicacion(exitoso=False, error=Desenlace.APLAZADO.value, motivo=motivo,
                               desenlace=Desenlace.APLAZADO, observaciones=list(observaciones or []))


def _por_verificar(motivo: str, observaciones: list[str]) -> ResultadoRadicacion:
    return ResultadoRadicacion(exitoso=False, error=Desenlace.POR_VERIFICAR.value, motivo=motivo,
                               desenlace=Desenlace.POR_VERIFICAR, observaciones=list(observaciones))


def _rechazo(rechazos: list[CampoRechazado], observaciones: list[str]) -> ResultadoRadicacion:
    return ResultadoRadicacion(exitoso=False, error=Desenlace.RECHAZO_DATO.value, motivo="rechazo_dato",
                               desenlace=Desenlace.RECHAZO_DATO, rechazos=rechazos, observaciones=list(observaciones))


def documentos_solicitud(solicitud: Solicitud, originales: OriginalesAnexos, cat: CatalogoSGDEA,
                         motivos_bloqueo: MotivosBloqueo | None = None) -> Documentos:
    motivos = motivos_bloqueo(solicitud.id) if motivos_bloqueo and any(a.bloqueado for a in solicitud.anexos) else {}
    candidatos = [DocumentoAdjunto(cat.sistema.nombre_soporte, _soporte(solicitud), "text/plain",
                                   SOPORTE)]
    cuarentena: list[tuple[str, str]] = []
    en_sgdea: list[str] = []
    sin_original: list[tuple[str, str]] = []
    admitidas = {e.casefold() for e in cat.almacenamiento.extensiones} \
        if cat.rutas.presign and cat.almacenamiento else None
    for anexo in solicitud.anexos:
        if anexo.id_sgdea:
            en_sgdea.append(anexo.id_sgdea)
        elif anexo.bloqueado:
            cuarentena.append((anexo.nombre, motivos.get(anexo.id, "bloqueado_por_seguridad")))
        else:
            nombre = nombre_con_extension_real(anexo.nombre, anexo.tipo_mime_real)
            try:
                contenido = originales.obtener(solicitud.id, anexo)
            except OriginalNoDisponible as error:
                sin_original.append((anexo.id, error.motivo))
                continue
            if not contenido:
                cuarentena.append((anexo.nombre, "sin_contenido"))
            elif admitidas is not None and nombre.rpartition(".")[2].casefold() not in admitidas:
                cuarentena.append((anexo.nombre, "formato_no_admitido"))
            else:
                candidatos.append(DocumentoAdjunto(nombre, contenido, anexo.tipo_mime_real
                                                   or anexo.tipo_mime_declarado or "application/octet-stream",
                                                   anexo.id))
    nombres = nombres_archivo([d.nombre for d in candidatos], cat.sistema.max_nombre_archivo)
    return Documentos([replace(d, nombre=n) for d, n in zip(candidatos, nombres)], cuarentena, en_sgdea, sin_original)


def descripcion_radicado(solicitud: Solicitud, documentos: Documentos) -> str:
    """Recepción y constancias primero, luego asunto y cuerpo completos: el texto de la persona nunca se recorta."""
    lineas = [f"Recibido: {solicitud.recibido_en.isoformat()}"]
    if documentos.cuarentena:
        lineas.append("Anexos no enviados: " + "; ".join(f"{n} ({m})" for n, m in documentos.cuarentena))
    if documentos.sin_original:
        nombres = {a.id: a.nombre for a in solicitud.anexos}
        lineas.append("Anexos no disponibles en el buzón: " + "; ".join(nombres.get(a, a) for a, _ in documentos.sin_original))
    if documentos.en_sgdea:
        lineas.append("Documentos en SGDEA: " + ", ".join(documentos.en_sgdea))
    lineas += [f"Asunto: {solicitud.asunto or ''}", solicitud.cuerpo or ""]
    return "\n".join(lineas)


def multipart(documentos: list[DocumentoAdjunto]) -> list[tuple[str, tuple[str, bytes, str]]]:
    return [(ARCHIVOS, (d.nombre, d.contenido, d.mime)) for d in documentos]


def partes_texto(campos: dict[str, str], soportes: list[str]) -> list[tuple[str, tuple[None, str]]]:
    """Multipart solo de texto (SGDEA no acepta otro tipo de contenido): los campos y un id por soporte."""
    return [*((k, (None, v)) for k, v in campos.items()), *((SOPORTES, (None, s)) for s in soportes)]


def _soporte(solicitud: Solicitud) -> bytes:
    """Soporte de la solicitud en texto plano: canal, recepción, remitente, asunto y cuerpo."""
    partes = [f"Canal: {solicitud.canal.value}", f"Recibido: {solicitud.recibido_en.isoformat()}",
              f"Remitente: {solicitud.remitente or ''}", f"Asunto: {solicitud.asunto or ''}", "", solicitud.cuerpo or ""]
    return "\n".join(partes).encode("utf-8")
