from __future__ import annotations

import logging
import threading
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, replace
from datetime import timedelta

from radicacion.config import CAMPOS_VOLATILES_FORMULARIO, Config
from radicacion.dominio.modelos import (
    Anexo,
    Canal,
    DatoExtraido,
    EstadoLecturaAnexo,
    EventoAuditoria,
    Fragmento,
    ProcedenciaAnexo,
    RelecturaAnexo,
    ResultadoSeguridad,
    Solicitud,
    TipoDocumento,
)
from radicacion.p1_recepcion import hilos, relectura
from radicacion.p1_recepcion.extraccion import extraer_datos
from radicacion.p1_recepcion.formatos.base import CONTENIDO_NEUTRALIZADO
from radicacion.p1_recepcion.formatos.despacho import es_paginado
from radicacion.p1_recepcion.formatos.firmas import HALLAZGOS as HALLAZGOS_FIRMA
from radicacion.p1_recepcion.formatos.pdf import TEXTO_OCULTO_CON_DATOS
from radicacion.p1_recepcion.fragmentacion import Fragmentador
from radicacion.p1_recepcion.lectura import (
    Lector,
    PasoLectura,
    Prioridad,
    ResultadoLectura,
    decidir_lectura,
    estados_anexos,
)
from radicacion.p1_recepcion.registro import (
    CAPA_CONTENIDO,
    CAPA_HILO,
    CAPA_ID_EXTERNO,
    CAPA_TRASLADO,
    IndiceDeduplicacion,
    Original,
    clave_deduplicacion,
    contenidos_por_id,
    documentos,
    huella_referencia,
    huellas_traslado,
    mismo_contenido,
    mismo_original,
    original_de,
    original_reclasificado,
    referencias_recepcion,
    registrar,
    sha256,
    texto_propio,
)
from radicacion.puertos import (
    OCR,
    BaseConocimiento,
    LectorRegiones,
    MensajeEntrada,
    OriginalesAnexos,
    PaginasLeidas,
    RegistroAuditoria,
    RegistroReferencias,
    RelecturasPendientes,
    TipoIngreso,
)
from radicacion.seguridad import enmascarar, validar_solicitud
from radicacion.transversal import avance
from radicacion.transversal.auditoria import registrar_en_log

log = logging.getLogger(__name__)
_PRECEDENCIA = (CAPA_ID_EXTERNO, CAPA_CONTENIDO)
RELECTURA_NUEVA, RELECTURA_SIN_NOVEDAD, RELECTURA_OMITIDA = "lectura_nueva", "sin_novedad", "omitida"
CAPA_RECIBIDA = "recibida"


@dataclass(frozen=True)
class Ingreso:
    tipo: TipoIngreso
    solicitud_id: str
    asociada_a: str | None = None
    numero_radicado: str | None = None
    reanudada: bool = False

    @property
    def por_leer(self) -> bool:
        return self.asociada_a is None or self.solicitud_id != self.asociada_a


def _original(anteriores: dict[str, list[str]], solicitud_id: str) -> tuple[str | None, str | None]:
    for capa in _PRECEDENCIA:
        for candidata in anteriores.get(capa, []):
            if candidata != solicitud_id:
                return capa, candidata
    return None, None


def _con_instrucciones(resultado: ResultadoSeguridad) -> bool:
    return any(h.codigo == "instruccion_oculta" for h in resultado.hallazgos)


def registrar_lectura_anexos(solicitud_id: str, fase: str, lectura: ResultadoLectura) -> None:
    paginas: dict[str, set] = {}
    metodos: dict[str, set[str]] = {}
    for t in lectura.textos:
        if t.tipo_documento in (TipoDocumento.CUERPO, TipoDocumento.CAMPOS_FORMULARIO):
            continue
        raiz = t.documento_id.split(":", 1)[0]
        paginas.setdefault(raiz, set()).add((t.documento_id, t.pagina))
        metodos.setdefault(raiz, set()).add(t.origen)
    errores: dict[str, list[str]] = {}
    for e in lectura.errores:
        errores.setdefault(e.documento_id.split(":", 1)[0], []).append(e.codigo)
    for anexo_id in sorted(set(paginas) | set(errores)):
        resultado = ",".join(sorted(set(errores[anexo_id]))) if anexo_id in errores else "leido"
        log.info("lectura de anexo", extra={"solicitud_id": solicitud_id, "evento": "p1.lectura.anexo",
                                            "anexo_id": anexo_id, "fase": fase, "resultado": resultado,
                                            "metodo": "+".join(sorted(metodos.get(anexo_id, ()))) or "sin_texto",
                                            "paginas": len(paginas.get(anexo_id, ()))})


@dataclass(frozen=True)
class _Partes:
    por_anexo: dict[str, list]
    retenidas: set[tuple[str, int | None]]


# El PQRD se radica después de que el correo llega: se buscan los correos del día anterior.
_ANTES_DEL_PQRD = timedelta(hours=24)


class ProyectoRecepcion:
    """Orquesta P1. Solo depende de puertos; los adaptadores se inyectan."""

    def __init__(self, cfg: Config, kb: BaseConocimiento, originales: OriginalesAnexos, ocr: OCR,
                 auditoria: RegistroAuditoria, indice_duplicados: RegistroReferencias | None = None,
                 vision: LectorRegiones | None = None) -> None:
        self.cfg = cfg
        self.kb = kb
        self.originales = originales
        self.auditoria = auditoria
        self.lector = Lector(cfg, originales, ocr, vision)
        if indice_duplicados is None:
            indice_duplicados = kb if isinstance(kb, RegistroReferencias) else IndiceDeduplicacion()
        self.indice_duplicados = indice_duplicados
        self._bloqueados: dict[str, set[str]] = {}
        self._duplicados: dict[str, str] = {}
        self._lock = threading.Lock()
        self._lock_complementos = threading.Lock()
        self._candados_traslado: dict[tuple[str, str], threading.Lock] = {}

    def recibir(self, solicitud: Solicitud, contenidos: Mapping[str, bytes], mensaje: MensajeEntrada | None = None,
                *, duplicado_de: str | None = None, capa_duplicado: str = CAPA_HILO,
                traslado: str | Sequence[str] | None = None) -> ResultadoSeguridad:
        huellas = [traslado] if isinstance(traslado, str) else list(traslado or ())
        registrada, por_id = registrar(solicitud, contenidos, self.originales)
        clave = clave_deduplicacion(registrada, por_id, CAMPOS_VOLATILES_FORMULARIO)
        registrada.clave_deduplicacion = clave
        validaciones: dict = {}
        resultado = validar_solicitud(registrada, por_id, self.cfg, html_cuerpo=registrada.cuerpo_html,
                                      validaciones=validaciones, texto_plano=registrada.cuerpo_texto_plano)
        self.lector.recordar_validaciones(registrada.id, validaciones)
        registrada.cuerpo_html = registrada.cuerpo_texto_plano = None
        registrada.instruccion_oculta = _con_instrucciones(resultado)
        en_cuarentena = set(resultado.anexos_bloqueados) | set(resultado.anexos_en_cuarentena)
        for anexo in registrada.anexos:
            anexo.bloqueado = anexo.id in en_cuarentena
        self.kb.guardar_solicitud(registrada)

        referencias = referencias_recepcion(registrada, por_id, hilo=mensaje.hilo if mensaje else None, clave=clave,
                                            traslado=huellas[0] if huellas else None)
        referencias.update({f"{CAPA_TRASLADO}{i}": h for i, h in enumerate(huellas[1:], 1)})
        anteriores = self.indice_duplicados.registrar_referencias(registrada.id, referencias)
        capa, original = _original(anteriores, registrada.id)
        if original is None and duplicado_de:
            capa, original = capa_duplicado, duplicado_de
        if original:
            registrada.duplicado_de = original
            self.kb.guardar_solicitud(registrada)
        with self._lock:
            self._bloqueados[registrada.id] = set(resultado.anexos_bloqueados)
            if original:
                self._duplicados[registrada.id] = original
        self._auditar_registro(registrada, clave, original, capa)
        self._auditar_seguridad(registrada, resultado)
        return resultado

    def ingresar(self, solicitud: Solicitud, contenidos: Mapping[str, bytes],
                 mensaje: MensajeEntrada | None = None) -> Ingreso:
        # Original y reenvío pueden atenderse a la vez: buscar y registrar van juntos. La corrida ya es exclusiva
        # (candado en la base), así que basta un candado del proceso por remitente y asunto del original.
        with self._candado_traslado(original_de(solicitud) or original_reclasificado(solicitud)):
            return self._ingresar(solicitud, contenidos_por_id(solicitud, contenidos), mensaje)

    def _enlazar_cerrada(self, solicitud_id: str, cerrada: str | None) -> None:
        if cerrada:
            hilos.enlazar(self.kb, solicitud_id, cerrada)
            self._auditar(solicitud_id, "p1.registro", "hilo_de_caso_cerrado", {"caso_cerrado": cerrada})

    def _enlazar_ajeno(self, solicitud: Solicitud, ajeno: str | None) -> None:
        if ajeno:
            hilos.enlazar_ajeno(self.kb, solicitud.id, ajeno)
            self._auditar(solicitud.id, "p1.registro", "hilo_de_otro_remitente", {
                "caso_del_hilo": ajeno, "autenticacion": getattr(solicitud.autenticacion_remitente, "value", None)})

    def _candado_traslado(self, escrito: Original | None) -> AbstractContextManager:
        if escrito is None:
            return nullcontext()
        with self._lock:
            return self._candados_traslado.setdefault((escrito.remitente, escrito.asunto), threading.Lock())

    def _ingresar(self, solicitud: Solicitud, por_id: dict[str, bytes], mensaje: MensajeEntrada | None) -> Ingreso:
        reclasificado = original_reclasificado(solicitud)
        traslados = huellas_traslado(reclasificado, self._tolerancia_traslado, _ANTES_DEL_PQRD) if reclasificado else []
        if solicitud.reclasificacion is not None:
            enlazados = self._correos_reclasificados(solicitud, reclasificado, traslados)
            solicitud.reclasificacion.correos = list(dict.fromkeys([*solicitud.reclasificacion.correos, *enlazados]))
        referencias = referencias_recepcion(solicitud, por_id, hilo=mensaje.hilo if mensaje else None)
        consulta = {c: referencias[c] for c in (CAPA_CONTENIDO, CAPA_HILO) if c in referencias}
        escrito = original_de(solicitud)
        huellas = huellas_traslado(escrito, self._tolerancia_traslado) if escrito else []
        # Con una fecha ambigua se registra el tramo de cada lectura: el que llegue después la halla con cualquiera.
        propias = [huellas_traslado(replace(escrito, fecha=f, otra_lectura=None), self._tolerancia_traslado)[0]
                   for f in escrito.lecturas] if escrito else []
        consulta.update({f"{CAPA_TRASLADO}{i}": h for i, h in enumerate(huellas)})
        previas = self.indice_duplicados.buscar_referencias(consulta)
        cerrada = ajeno = None
        if not previas.get(CAPA_CONTENIDO):
            destino, cerrada, ajeno = hilos.del_remitente(self.kb, previas.get(CAPA_HILO, []), solicitud)
            if destino is not None:
                return self._ingresar_en_hilo(destino, solicitud, por_id, mensaje, referencias)
            candidatas = [s for i in range(len(huellas)) for s in previas.get(f"{CAPA_TRASLADO}{i}", [])]
            destino = self._del_mismo_original(solicitud, por_id, escrito, candidatas)
            if destino is not None:
                return self._ingresar_traslado(destino, solicitud, por_id, mensaje, escrito, propias)
            reclasificacion = self._reclasificacion_del_mismo_original(solicitud, por_id, escrito, candidatas)
            if reclasificacion is not None:
                ingreso = self._ingresar_reclasificado(reclasificacion, solicitud, por_id, mensaje, propias)
                self._enlazar_cerrada(solicitud.id, cerrada)
                self._enlazar_ajeno(solicitud, ajeno)
                return ingreso
        # La reclasificación deja huella en cada tramo del día anterior al PQRD: el correo que llegue después la halla.
        self.recibir(solicitud, por_id, mensaje, traslado=propias or traslados)
        self._enlazar_cerrada(solicitud.id, cerrada)
        self._enlazar_ajeno(solicitud, ajeno)
        original = self.duplicado_de(solicitud.id)
        if original is None:
            return Ingreso(TipoIngreso.NUEVA, solicitud.id)
        return Ingreso(TipoIngreso.DUPLICADO, solicitud.id, asociada_a=original,
                       numero_radicado=self.numero_radicado(original))

    def reanudar(self, id_externo: str) -> Ingreso | None:
        """Ingreso ya registrado para ese id externo (corrida interrumpida antes del cierre), o None."""
        anteriores = self.indice_duplicados.buscar_referencias(
            {CAPA_ID_EXTERNO: huella_referencia(CAPA_ID_EXTERNO, id_externo)}).get(CAPA_ID_EXTERNO, [])
        for solicitud_id in anteriores:
            solicitud = self.kb.obtener_solicitud(solicitud_id)
            if solicitud is None:
                continue
            radicado = self.numero_radicado(solicitud_id)
            if solicitud.id_externo != id_externo:
                tipo = TipoIngreso.COMPLEMENTO_DE_RADICADO if radicado else TipoIngreso.COMPLEMENTO
                return Ingreso(tipo, solicitud_id, asociada_a=solicitud_id, numero_radicado=radicado, reanudada=True)
            if solicitud.duplicado_de:
                return Ingreso(TipoIngreso.DUPLICADO, solicitud_id, asociada_a=solicitud.duplicado_de,
                               numero_radicado=self.numero_radicado(solicitud.duplicado_de), reanudada=True)
            return Ingreso(TipoIngreso.NUEVA, solicitud_id, reanudada=True)
        return None

    def agregar_anexos(self, solicitud_id: str, anexos: Iterable[Anexo], contenidos: Mapping[str, bytes], *,
                       cuerpo: str | None = None, cuerpo_html: str | None = None,
                       cuerpo_texto_plano: str | None = None, id_externo: str | None = None) -> ResultadoSeguridad:
        with self.originales.en_uso(solicitud_id):
            with self._lock_complementos:
                resultado, registrada, bloqueados = self._anexar(solicitud_id, anexos, contenidos, cuerpo,
                                                                 cuerpo_html, cuerpo_texto_plano, id_externo)
            if registrada is None:
                return resultado
            ids = {a.id for a in registrada.anexos}
            pasos = [p for p in decidir_lectura(registrada, self.cfg, frozenset(bloqueados)) if p.documento_id in ids]
            try:
                if pasos:
                    self.lector.iniciar(solicitud_id)
                    self._fase(registrada, pasos, "complemento")
            finally:
                self.lector.finalizar(solicitud_id)
        self.kb.marcar_lectura_nueva(solicitud_id)
        return resultado

    def _anexar(self, solicitud_id: str, anexos: Iterable[Anexo], contenidos: Mapping[str, bytes],
                cuerpo: str | None, cuerpo_html: str | None,
                cuerpo_texto_plano: str | None = None,
                id_externo: str | None = None) -> tuple[ResultadoSeguridad, Solicitud | None, set[str]]:
        destino = self.kb.obtener_solicitud(solicitud_id)
        if destino is None:
            raise KeyError(f"solicitud no registrada: {solicitud_id}")
        existentes = {a.sha256 for a in destino.anexos if a.sha256}
        nuevos: list[Anexo] = []
        por_id: dict[str, bytes] = {}
        for anexo in anexos:
            contenido = contenidos.get(anexo.id, contenidos.get(anexo.nombre))
            if contenido is None or sha256(contenido) in existentes:
                continue
            existentes.add(sha256(contenido))
            copia = anexo.model_copy(update={"bloqueado": False})
            nuevos.append(copia)
            por_id[copia.id] = contenido
        propio = texto_propio(cuerpo)
        if propio:
            texto = Anexo(nombre=f"mensaje_{len(destino.anexos) + len(nuevos) + 1}.txt", tipo_mime_declarado="text/plain",
                          procedencia=ProcedenciaAnexo(id_externo=id_externo) if id_externo else None)
            nuevos.append(texto)
            por_id[texto.id] = propio.encode("utf-8")
        if not nuevos:
            self._auditar(solicitud_id, "p1.registro", "complemento_sin_novedad", {})
            return ResultadoSeguridad(), None, set()

        parcial = destino.model_copy(update={"anexos": nuevos, "cuerpo": propio, "campos": {}, "cuerpo_html": None,
                                             "cuerpo_texto_plano": None})
        registrada, por_id = registrar(parcial, por_id, self.originales)
        validaciones: dict = {}
        resultado = validar_solicitud(registrada, por_id, self.cfg, html_cuerpo=cuerpo_html, validaciones=validaciones,
                                      texto_plano=cuerpo_texto_plano)
        self.lector.recordar_validaciones(solicitud_id, validaciones)
        bloqueados = set(resultado.anexos_bloqueados)
        for anexo in registrada.anexos:
            anexo.bloqueado = anexo.id in bloqueados or anexo.id in resultado.anexos_en_cuarentena
        destino.anexos.extend(registrada.anexos)
        destino.instruccion_oculta = destino.instruccion_oculta or _con_instrucciones(resultado)
        self.kb.guardar_solicitud(destino)
        self._auditar(solicitud_id, "p1.registro", "anexos_agregados", {
            "anexos": [a.id for a in registrada.anexos], "anexos_bloqueados": sorted(bloqueados),
            "tamano_total_bytes": sum(a.tamano_bytes for a in registrada.anexos),
            "tipos_reales": sorted({a.tipo_mime_real or "desconocido" for a in registrada.anexos}),
            "numero_radicado": self.numero_radicado(solicitud_id),
        })
        self._auditar_seguridad(registrada, resultado)
        return resultado, registrada, bloqueados

    def duplicado_de(self, solicitud_id: str) -> str | None:
        """Id de la solicitud original si esta es un duplicado (se marca, no se descarta)."""
        if solicitud_id in self._duplicados:
            return self._duplicados[solicitud_id]
        solicitud = self.kb.obtener_solicitud(solicitud_id)
        return solicitud.duplicado_de if solicitud else None

    def numero_radicado(self, solicitud_id: str) -> str | None:
        caso = self.kb.obtener_caso(solicitud_id)
        r = caso.radicacion if caso else None
        return r.numero_radicado if r and r.exitoso and r.numero_radicado else None

    def _ingresar_en_hilo(self, destino: Solicitud, solicitud: Solicitud, por_id: dict[str, bytes],
                          mensaje: MensajeEntrada | None, referencias: dict[str, str]) -> Ingreso:
        radicado = self.numero_radicado(destino.id)
        existentes = {a.sha256 for a in destino.anexos if a.sha256}
        nuevos = [a for a in solicitud.anexos if a.id in por_id and sha256(por_id[a.id]) not in existentes]
        if radicado and not nuevos:
            self.recibir(solicitud, por_id, mensaje, duplicado_de=destino.id)
            original = self.duplicado_de(solicitud.id) or destino.id
            return Ingreso(TipoIngreso.DUPLICADO, solicitud.id, asociada_a=original,
                           numero_radicado=self.numero_radicado(original))
        self.agregar_anexos(destino.id, nuevos, por_id, cuerpo=None if radicado else solicitud.cuerpo,
                            cuerpo_html=None if radicado else solicitud.cuerpo_html,
                            cuerpo_texto_plano=None if radicado else solicitud.cuerpo_texto_plano,
                            id_externo=solicitud.id_externo)
        self.indice_duplicados.registrar_referencias(
            destino.id, {c: referencias[c] for c in (CAPA_ID_EXTERNO, CAPA_CONTENIDO) if c in referencias})
        tipo = TipoIngreso.COMPLEMENTO_DE_RADICADO if radicado else TipoIngreso.COMPLEMENTO
        return Ingreso(tipo, destino.id, asociada_a=destino.id, numero_radicado=radicado)

    @property
    def _tolerancia_traslado(self) -> timedelta:
        return timedelta(minutes=self.cfg.traslado_tolerancia_min)

    def _del_mismo_original(self, solicitud: Solicitud, por_id: Mapping[str, bytes], escrito: Original | None,
                            candidatas: list[str]) -> Solicitud | None:
        if escrito is None:
            return None
        ventana = timedelta(hours=self.cfg.traslado_ventana_horas)
        propios = documentos(solicitud, por_id)
        for candidata_id in dict.fromkeys(candidatas):
            previa = self.kb.obtener_solicitud(candidata_id)
            otro = original_de(previa) if previa is not None and previa.id != solicitud.id else None
            if otro is None or not mismo_original(otro, escrito, self._tolerancia_traslado) \
                    or abs(solicitud.recibido_en - previa.recibido_en) > ventana \
                    or not mismo_contenido(previa, documentos(previa), solicitud, propios):
                continue
            raiz = self.kb.obtener_solicitud(previa.duplicado_de) if previa.duplicado_de else None
            # Una reclasificación no recibe anexos de correo: el reenvío se une al correo que ya la enlazó.
            return raiz if raiz is not None and raiz.canal != Canal.RECLASIFICACION_PQRD else previa
        return None

    def _reclasificacion_del_mismo_original(self, solicitud: Solicitud, por_id: Mapping[str, bytes],
                                            escrito: Original | None, candidatas: list[str]) -> Solicitud | None:
        if escrito is None:
            return None
        propios = documentos(solicitud, por_id)
        for candidata_id in dict.fromkeys(candidatas):
            previa = self.kb.obtener_solicitud(candidata_id)
            otro = original_reclasificado(previa) if previa is not None else None
            if otro is not None and (otro.remitente, otro.asunto) == (escrito.remitente, escrito.asunto) \
                    and mismo_contenido(previa, frozenset(), solicitud, propios):
                return previa
        return None

    def _ingresar_reclasificado(self, reclasificacion: Solicitud, solicitud: Solicitud, por_id: dict[str, bytes],
                                mensaje: MensajeEntrada | None, huellas: list[str]) -> Ingreso:
        # El radicador decide en SGDEA si aprueba la reclasificación: el correo no se radica solo.
        solicitud.reclasificaciones = [*solicitud.reclasificaciones, reclasificacion.id]
        self.recibir(solicitud, por_id, mensaje, duplicado_de=reclasificacion.id, capa_duplicado=CAPA_TRASLADO,
                     traslado=huellas)
        with self._lock_complementos:
            actual = self.kb.obtener_solicitud(reclasificacion.id)
            if actual is not None and actual.reclasificacion is not None \
                    and solicitud.id not in actual.reclasificacion.correos:
                actual.reclasificacion.correos.append(solicitud.id)
                self.kb.guardar_solicitud(actual)
        self._auditar(solicitud.id, "p1.registro", "correo_de_reclasificacion", {"reclasificacion": reclasificacion.id})
        self._auditar(reclasificacion.id, "p1.registro", "reclasificacion_con_correo", {"correos": [solicitud.id]})
        return Ingreso(TipoIngreso.DUPLICADO, solicitud.id, asociada_a=reclasificacion.id)

    def recibidas(self, ids_externos: Sequence[str]) -> set[str]:
        if not ids_externos:
            return set()
        return set(self.indice_duplicados.buscar_referencias(
            {i: huella_referencia(CAPA_RECIBIDA, i) for i in dict.fromkeys(ids_externos)}))

    def _correos_reclasificados(self, solicitud: Solicitud, escrito: Original | None, huellas: list[str]) -> list[str]:
        # Enlace y no duplicado: la reclasificación sigue su análisis y el radicador decide en SGDEA.
        if escrito is None:
            return []
        previas = self.indice_duplicados.buscar_referencias({f"{CAPA_TRASLADO}{i}": h for i, h in enumerate(huellas)})
        enlazadas: list[str] = []
        for candidata_id in dict.fromkeys(s for i in range(len(huellas)) for s in previas.get(f"{CAPA_TRASLADO}{i}", [])):
            previa = self.kb.obtener_solicitud(candidata_id)
            otro = original_de(previa) if previa is not None else None
            if otro is None or (otro.remitente, otro.asunto) != (escrito.remitente, escrito.asunto) \
                    or not mismo_contenido(previa, documentos(previa), solicitud, frozenset()):
                continue
            raiz = previa.duplicado_de or previa.id
            if raiz not in enlazadas:
                enlazadas.append(raiz)
        for correo_id in enlazadas:
            self._enlazar_reclasificacion(correo_id, solicitud.id)
        if enlazadas:
            self._auditar(solicitud.id, "p1.registro", "reclasificacion_con_correo", {"correos": enlazadas})
        return enlazadas

    def _enlazar_reclasificacion(self, correo_id: str, reclasificacion_id: str) -> None:
        # Si el correo se radica después, P2 lleva el número a la propuesta de la reclasificación.
        with self._lock_complementos:
            correo = self.kb.obtener_solicitud(correo_id)
            if correo is not None and reclasificacion_id not in correo.reclasificaciones:
                correo.reclasificaciones.append(reclasificacion_id)
                self.kb.guardar_solicitud(correo)

    def _ingresar_traslado(self, destino: Solicitud, solicitud: Solicitud, por_id: dict[str, bytes],
                           mensaje: MensajeEntrada | None, escrito: Original,
                           huellas: list[str]) -> Ingreso:
        existentes = {a.sha256 for a in destino.anexos if a.sha256}
        nuevos = [a for a in solicitud.anexos if a.id in por_id and sha256(por_id[a.id]) not in existentes]
        if nuevos:
            copias = [Anexo(nombre=a.nombre, tipo_mime_declarado=a.tipo_mime_declarado, procedencia=a.procedencia)
                      for a in nuevos]
            self.agregar_anexos(destino.id, copias, {c.id: por_id[a.id] for c, a in zip(copias, nuevos)})
        self.recibir(solicitud, por_id, mensaje, duplicado_de=destino.id, capa_duplicado=CAPA_TRASLADO,
                     traslado=huellas)
        self._auditar(solicitud.id, "p1.registro", "traslado_asociado", {
            "asociada_a": destino.id, "reenvio": escrito.reenvio or "directo", "anexos_unidos": len(nuevos),
            "segundos_entre_llegadas": round(abs((solicitud.recibido_en - destino.recibido_en).total_seconds())),
        })
        radicado = self.numero_radicado(destino.id)
        tipo = TipoIngreso.COMPLEMENTO_DE_RADICADO if radicado and nuevos else TipoIngreso.DUPLICADO
        return Ingreso(tipo, solicitud.id, asociada_a=destino.id, numero_radicado=radicado)

    def leer(self, solicitud_id: str) -> None:
        solicitud = self.kb.obtener_solicitud(solicitud_id)
        if solicitud is None:
            raise KeyError(f"solicitud no registrada: {solicitud_id}")
        try:
            if not self.kb.lectura_completa(solicitud_id):
                self._reiniciar_partes(solicitud_id)
                self.lector.iniciar(solicitud.id)
                with self.originales.en_uso(solicitud_id):
                    self.leer_prioritario(solicitud, seguido=True)
                    self.leer_resto(solicitud)
        finally:
            self.lector.finalizar(solicitud.id)
            self.originales.descartar(solicitud_id)
        self.kb.marcar_lista(solicitud_id)
        if solicitud.canal == Canal.RECLASIFICACION_PQRD and solicitud.id_externo:
            self.indice_duplicados.registrar_referencias(
                solicitud_id, {CAPA_RECIBIDA: huella_referencia(CAPA_RECIBIDA, solicitud.id_externo)})

    def leer_prioritario(self, solicitud: Solicitud, seguido: bool = False) -> None:
        """Primeras páginas de cada anexo (y cuerpo/formulario si faltan). `seguido`: el resto se lee a continuación."""
        niveles = {Prioridad.PAGINAS_INICIALES}
        if not self.kb.fragmentos(solicitud.id):
            niveles.add(Prioridad.CUERPO_Y_FORMULARIO)
        self._fase(solicitud, self._pasos(solicitud, niveles), "prioritaria",
                   siguientes=self._pasos(solicitud, {Prioridad.RESTO}) if seguido else [])

    def leer_resto(self, solicitud: Solicitud) -> None:
        pasos = [p for p in self._decidir(solicitud) if p.prioridad == Prioridad.RESTO]
        self._fase(solicitud, pasos, "completa")
        self.kb.marcar_lectura_completa(solicitud.id)
        with self._lock:
            self._bloqueados.pop(solicitud.id, None)
        self._auditar(solicitud.id, "p1.lectura", "lectura_completa",
                      {"fragmentos": len(self.kb.fragmentos(solicitud.id)), "datos": len(self.kb.datos(solicitud.id))})

    def solicitudes_por_releer(self, limite: int) -> list[str]:
        if limite <= 0 or not isinstance(self.kb, RelecturasPendientes):
            return []
        return self.kb.solicitudes_por_releer(limite)

    def releer(self, solicitud_id: str) -> str:
        solicitud = self.kb.obtener_solicitud(solicitud_id)
        if solicitud is None or not relectura.con_relectura_pendiente(solicitud):
            return RELECTURA_OMITIDA
        pasos, intentadas = relectura.pasos(solicitud, self.cfg)
        motivo = None
        if not self.kb.lectura_completa(solicitud_id):
            motivo = "lectura_sin_terminar"
        elif self.numero_radicado(solicitud_id):
            motivo = "radicada"
        elif hilos.cerrada_sin_radicar(self.kb, solicitud_id):
            motivo = "cerrada_sin_radicar"
        elif not pasos:
            motivo = "sin_partes_pendientes"
        if motivo is not None:
            self._quitar_pendiente(solicitud_id)
            self._auditar(solicitud_id, "p1.lectura", "relectura_omitida", {"motivo": motivo})
            return RELECTURA_OMITIDA
        try:
            self.lector.iniciar(solicitud_id)
            with self.originales.en_uso(solicitud_id):
                nueva = self._fase(solicitud, pasos, "relectura", intentadas)
        finally:
            self.lector.finalizar(solicitud_id)
        if not nueva:
            return RELECTURA_SIN_NOVEDAD
        self.kb.marcar_lectura_nueva(solicitud_id)
        return RELECTURA_NUEVA

    def _quitar_pendiente(self, solicitud_id: str) -> None:
        with self._lock_complementos:
            actual = self.kb.obtener_solicitud(solicitud_id)
            if actual is None:
                return
            cambio = False
            for anexo in actual.anexos:
                if anexo.relectura is not None and anexo.relectura.pendiente:
                    anexo.relectura = anexo.relectura.model_copy(update={"pendiente": False})
                    cambio = True
            if cambio:
                self.kb.guardar_solicitud(actual)

    def _reiniciar_partes(self, solicitud_id: str) -> None:
        with self._lock_complementos:
            actual = self.kb.obtener_solicitud(solicitud_id)
            if actual is None or not any(a.relectura for a in actual.anexos):
                return
            for anexo in actual.anexos:
                if anexo.relectura is not None:
                    anexo.lectura, anexo.relectura = anexo.relectura.lectura_sin_tiempo, None
            self.kb.guardar_solicitud(actual)

    def _pasos(self, solicitud: Solicitud, niveles: set[Prioridad]) -> list[PasoLectura]:
        return [p for p in self._decidir(solicitud) if p.prioridad in niveles]

    def _decidir(self, solicitud: Solicitud) -> list[PasoLectura]:
        return decidir_lectura(solicitud, self.cfg, frozenset(self._bloqueados.get(solicitud.id, set())))

    def _fase(self, solicitud: Solicitud, pasos: list[PasoLectura], fase: str,
              intentadas: frozenset | set = frozenset(), siguientes: Sequence[PasoLectura] = ()) -> bool:
        lectura = self.lector.ejecutar(solicitud, pasos, siguientes)
        existentes = self.kb.fragmentos(solicitud.id)
        leidas = {(f.documento_id, f.pagina) for f in existentes}
        actual = self.kb.obtener_solicitud(solicitud.id)
        anexos = {a.id: a for a in actual.anexos} if actual is not None else {}
        partes = self._partes(anexos, pasos, lectura, set(intentadas), leidas)
        textos = [t for t in lectura.textos if (t.documento_id, t.pagina) not in leidas | partes.retenidas]
        fragmentos = Fragmentador(solicitud.id, self.cfg.max_caracteres_fragmento, existentes).fragmentar(textos)
        datos = self._datos_nuevos(solicitud.id, fragmentos)
        if fragmentos:
            self.kb.guardar_fragmentos(fragmentos)
        if datos:
            self.kb.guardar_datos(solicitud.id, datos)
        paginas = [p for p in lectura.paginas if (p.documento_id, p.pagina) not in leidas]
        if paginas and isinstance(self.kb, PaginasLeidas):
            self.kb.guardar_paginas(solicitud.id, paginas)
        despues = leidas | {(f.documento_id, f.pagina) for f in fragmentos}
        partes = self._partes(anexos, pasos, lectura, set(intentadas), leidas, despues)
        sin_tiempo = estados_anexos(pasos, replace(lectura, errores=[e for e in lectura.errores if not e.por_tiempo]))
        avisos: dict[str, list[str]] = {}
        for e in lectura.errores:
            codigos = avisos.setdefault(relectura.anexo_de(e.documento_id), [])
            if e.codigo not in codigos:
                codigos.append(e.codigo)
        cambio = self._registrar_lectura_anexos(
            solicitud.id, sin_tiempo, partes.por_anexo, {relectura.anexo_de(d) for d, _ in despues},
            {e.documento_id.split(":", 1)[0] for e in lectura.errores if e.codigo in HALLAZGOS_FIRMA},
            {e.documento_id.split(":", 1)[0] for e in lectura.errores if e.codigo == CONTENIDO_NEUTRALIZADO},
            lectura.reabiertos, lectura.liberados,
            {e.documento_id.split(":", 1)[0] for e in lectura.errores if e.codigo == TEXTO_OCULTO_CON_DATOS}, avisos)
        self._auditar_fase(solicitud.id, fase, lectura, fragmentos, datos, partes.por_anexo)
        return bool(fragmentos) or cambio

    def _partes(self, anexos: Mapping[str, Anexo], pasos: list[PasoLectura], lectura: ResultadoLectura,
                intentadas: set, leidas: set, despues: set | None = None) -> _Partes:
        perdidas = relectura.perdidas(lectura.errores)
        tramos: dict[str, list] = {}
        for t in lectura.tramos:
            tramos.setdefault(t.anexo_id, []).append(t)
        por_anexo: dict[str, list] = {}
        retenidas: set[tuple[str, int | None]] = set()
        for anexo_id in {p.documento_id for p in pasos if p.tipo_documento == TipoDocumento.ANEXO}:
            anexo = anexos.get(anexo_id)
            previas = anexo.relectura.partes if anexo is not None and anexo.relectura is not None else []
            paginado = anexo is not None and es_paginado(anexo.tipo_mime_real or anexo.tipo_mime_declarado)
            nuevas = perdidas.get(anexo_id, [])
            por_anexo[anexo_id] = relectura.actualizar(previas, nuevas, intentadas, tramos.get(anexo_id, []), leidas,
                                                       leidas if despues is None else despues, paginado)
            retenidas |= relectura.retenidas(por_anexo[anexo_id], nuevas, self.cfg.max_intentos_lectura)
        return _Partes(por_anexo, retenidas)

    def _registrar_lectura_anexos(self, solicitud_id: str, estados: dict[str, EstadoLecturaAnexo],
                                  partes: dict[str, list], con_texto: set[str], hallazgos_firma: set[str],
                                  neutralizados: set[str] = frozenset(), reabiertos: set[str] = frozenset(),
                                  liberados: set[str] = frozenset(), con_texto_oculto: set[str] = frozenset(),
                                  avisos: Mapping[str, list[str]] | None = None) -> bool:
        avisos = avisos or {}
        if not estados and not partes and not hallazgos_firma and not neutralizados and not liberados \
                and not con_texto_oculto and not avisos:
            return False
        maximo = self.cfg.max_intentos_lectura
        with self._lock_complementos:
            actual = self.kb.obtener_solicitud(solicitud_id)
            if actual is None:
                return False
            cambios = evaluables = False
            for anexo in actual.anexos:
                nuevos = [c for c in avisos.get(anexo.id, ()) if c not in anexo.avisos]
                if nuevos:
                    anexo.avisos, cambios = [*anexo.avisos, *nuevos], True
                if anexo.id in hallazgos_firma and not anexo.hallazgo_firma:
                    anexo.hallazgo_firma = cambios = evaluables = True
                if anexo.id in con_texto_oculto and not anexo.texto_oculto:
                    anexo.texto_oculto = cambios = evaluables = True
                if anexo.id in liberados - neutralizados and anexo.bloqueado:
                    anexo.bloqueado, cambios, evaluables = False, True, True
                if anexo.id in neutralizados and not anexo.bloqueado:
                    anexo.bloqueado = cambios = evaluables = True
                if anexo.id not in estados and anexo.id not in partes:
                    continue
                previa = anexo.relectura
                anterior = previa.lectura_sin_tiempo if previa else anexo.lectura
                sin_tiempo = relectura.combinar(None if anexo.id in reabiertos else anterior, estados.get(anexo.id))
                lista = partes.get(anexo.id, previa.partes if previa else [])
                nueva = RelecturaAnexo(partes=lista, lectura_sin_tiempo=sin_tiempo,
                                       pendiente=bool(relectura.pendientes(lista, maximo))) if lista else None
                if nueva != previa:
                    anexo.relectura, cambios = nueva, True
                lectura = relectura.estado_efectivo(sin_tiempo, lista, anexo.id in con_texto)
                if lectura != anexo.lectura:
                    anexo.lectura = lectura
                    anexo.bloqueado = anexo.bloqueado or lectura == EstadoLecturaAnexo.BLOQUEADO
                    cambios = evaluables = True
            if cambios:
                self.kb.guardar_solicitud(actual)
            return evaluables

    def _datos_nuevos(self, solicitud_id: str, fragmentos: list[Fragmento]) -> list[DatoExtraido]:
        vistos = {(d.campo, d.valor) for d in self.kb.datos(solicitud_id)}
        return extraer_datos(fragmentos, vistos)

    def _auditar(self, solicitud_id: str, etapa: str, accion: str, detalle: dict) -> None:
        evento = EventoAuditoria(solicitud_id=solicitud_id, etapa=etapa, accion=accion, detalle=detalle)
        self.auditoria.registrar(evento)
        registrar_en_log(evento)
        avance.emitir("paso", solicitud_id=solicitud_id, etapa=etapa, accion=accion, detalle=detalle)

    def _auditar_registro(self, s: Solicitud, clave: str, duplicado_de: str | None, capa: str | None) -> None:
        self._auditar(s.id, "p1.registro", "registrada", {
            "canal": s.canal.value, "recibido_en": s.recibido_en.isoformat(), "anexos": len(s.anexos),
            "tamano_total_bytes": sum(a.tamano_bytes for a in s.anexos),
            "tipos_reales": sorted({a.tipo_mime_real or "desconocido" for a in s.anexos}),
            "clave_deduplicacion": clave[:16], "duplicado_de": duplicado_de, "capa_duplicado": capa,
        })

    def _auditar_seguridad(self, s: Solicitud, r: ResultadoSeguridad) -> None:
        self._auditar(s.id, "p1.seguridad", "aprobada", {
            "anexos_bloqueados": list(r.anexos_bloqueados),
            "hallazgos": [{"codigo": h.codigo, "severidad": h.severidad, "anexo_id": h.anexo_id,
                           "detalle": enmascarar(h.detalle)[:200]} for h in r.hallazgos],
        })

    def _auditar_fase(self, solicitud_id: str, fase: str, lectura: ResultadoLectura,
                      fragmentos: list[Fragmento], datos: list[DatoExtraido], partes: dict[str, list]) -> None:
        maximo = self.cfg.max_intentos_lectura
        detalle = {
            "textos": len(lectura.textos), "fragmentos": len(fragmentos),
            "fragmentos_sospechosos": sum(f.sospechoso for f in fragmentos),
            "datos_por_campo": dict(Counter(d.campo for d in datos)),
            "errores": [{"documento_id": e.documento_id, "codigo": e.codigo, "detalle": enmascarar(e.detalle)[:120]}
                        for e in lectura.errores],
        }
        sin_leer = {anexo: {"pendientes": len(relectura.pendientes(lista, maximo)),
                            "agotadas": len(lista) - len(relectura.pendientes(lista, maximo))}
                    for anexo, lista in sorted(partes.items()) if lista}
        if sin_leer:
            detalle["sin_leer_por_tiempo"] = sin_leer
        self._auditar(solicitud_id, "p1.lectura", f"fase_{fase}", detalle)
        for e in lectura.errores:
            log.info("Lectura %s: documento %s con %s", fase, e.documento_id, e.codigo)
        registrar_lectura_anexos(solicitud_id, fase, lectura)
