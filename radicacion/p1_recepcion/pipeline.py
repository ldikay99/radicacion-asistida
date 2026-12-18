from __future__ import annotations

import logging
import threading
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace

from radicacion.config import Config
from radicacion.dominio.modelos import (
    Anexo,
    DatoExtraido,
    EstadoLecturaAnexo,
    EventoAuditoria,
    Fragmento,
    RelecturaAnexo,
    ResultadoSeguridad,
    Solicitud,
    TipoDocumento,
)
from radicacion.p1_recepcion import relectura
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
    IndiceDeduplicacion,
    clave_deduplicacion,
    contenidos_por_id,
    huella_referencia,
    referencias_recepcion,
    registrar,
    sha256,
    texto_propio,
)
from radicacion.puertos import (
    OCR,
    AlmacenDocumentos,
    BaseConocimiento,
    LectorRegiones,
    MensajeEntrada,
    RegistroAuditoria,
    RegistroReferencias,
    RelecturasPendientes,
    TipoIngreso,
)
from radicacion.seguridad import enmascarar, validar_solicitud
from radicacion.transversal import avance

log = logging.getLogger(__name__)
_PRECEDENCIA = (CAPA_ID_EXTERNO, CAPA_CONTENIDO)
RELECTURA_NUEVA, RELECTURA_SIN_NOVEDAD, RELECTURA_OMITIDA = "lectura_nueva", "sin_novedad", "omitida"


@dataclass(frozen=True)
class Ingreso:
    """Resultado de `ingresar`: tipo, solicitud que contiene el mensaje y a qué quedó asociado."""
    tipo: TipoIngreso
    solicitud_id: str
    asociada_a: str | None = None
    numero_radicado: str | None = None
    reanudada: bool = False


def _original(anteriores: dict[str, list[str]], solicitud_id: str) -> tuple[str | None, str | None]:
    for capa in _PRECEDENCIA:
        for candidata in anteriores.get(capa, []):
            if candidata != solicitud_id:
                return capa, candidata
    return None, None


@dataclass(frozen=True)
class _Partes:
    """Partes sin leer por tiempo de los anexos de una fase: las que quedan y las páginas que aún no se indexan."""
    por_anexo: dict[str, list]
    retenidas: set[tuple[str, int | None]]


class ProyectoRecepcion:
    """Orquesta P1. Solo depende de puertos; los adaptadores se inyectan."""

    def __init__(self, cfg: Config, kb: BaseConocimiento, almacen: AlmacenDocumentos, ocr: OCR,
                 auditoria: RegistroAuditoria, indice_duplicados: RegistroReferencias | None = None,
                 vision: LectorRegiones | None = None) -> None:
        self.cfg = cfg
        self.kb = kb
        self.almacen = almacen
        self.auditoria = auditoria
        self.lector = Lector(cfg, almacen, ocr, vision)
        if indice_duplicados is None:
            indice_duplicados = kb if isinstance(kb, RegistroReferencias) else IndiceDeduplicacion()
        self.indice_duplicados = indice_duplicados
        self._bloqueados: dict[str, set[str]] = {}
        self._duplicados: dict[str, str] = {}
        self._lock = threading.Lock()
        self._lock_complementos = threading.Lock()

    def recibir(self, solicitud: Solicitud, contenidos: Mapping[str, bytes], mensaje: MensajeEntrada | None = None,
                *, duplicado_de: str | None = None) -> ResultadoSeguridad:
        registrada, por_id = registrar(solicitud, contenidos, self.almacen)
        clave = clave_deduplicacion(registrada, por_id, self.cfg.campos_volatiles_formulario)
        registrada.clave_deduplicacion = clave
        validaciones: dict = {}
        resultado = validar_solicitud(registrada, por_id, self.cfg, html_cuerpo=registrada.cuerpo_html,
                                      validaciones=validaciones)
        self.lector.recordar_validaciones(registrada.id, validaciones)
        registrada.cuerpo_html = None
        en_cuarentena = set(resultado.anexos_bloqueados) | set(resultado.anexos_en_cuarentena)
        for anexo in registrada.anexos:
            anexo.bloqueado = anexo.id in en_cuarentena
        self.kb.guardar_solicitud(registrada)

        anteriores = self.indice_duplicados.registrar_referencias(
            registrada.id, referencias_recepcion(registrada, por_id, hilo=mensaje.hilo if mensaje else None,
                                                 clave=clave))
        capa, original = _original(anteriores, registrada.id)
        if original is None and duplicado_de:
            capa, original = CAPA_HILO, duplicado_de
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
        """Decide cómo entra un mensaje y lo registra."""
        por_id = contenidos_por_id(solicitud, contenidos)
        referencias = referencias_recepcion(solicitud, por_id, hilo=mensaje.hilo if mensaje else None)
        consulta = {c: referencias[c] for c in (CAPA_CONTENIDO, CAPA_HILO) if c in referencias}
        previas = self.indice_duplicados.buscar_referencias(consulta)
        if not previas.get(CAPA_CONTENIDO):
            destino = self._solicitud_del_hilo(previas.get(CAPA_HILO, []))
            if destino is not None:
                return self._ingresar_en_hilo(destino, solicitud, por_id, mensaje, referencias)
        self.recibir(solicitud, por_id, mensaje)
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
                       cuerpo: str | None = None, cuerpo_html: str | None = None) -> ResultadoSeguridad:
        """Agrega anexos (y el texto propio de un mensaje, como anexo de texto) a una solicitud existente."""
        with self._lock_complementos:
            resultado, registrada, bloqueados = self._anexar(solicitud_id, anexos, contenidos, cuerpo, cuerpo_html)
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
                cuerpo: str | None, cuerpo_html: str | None) -> tuple[ResultadoSeguridad, Solicitud | None, set[str]]:
        """Registro y validación de los anexos nuevos; guarda la solicitud con ellos."""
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
            texto = Anexo(nombre=f"mensaje_{len(destino.anexos) + len(nuevos) + 1}.txt", tipo_mime_declarado="text/plain")
            nuevos.append(texto)
            por_id[texto.id] = propio.encode("utf-8")
        if not nuevos:
            self._auditar(solicitud_id, "p1.registro", "complemento_sin_novedad", {})
            return ResultadoSeguridad(), None, set()

        parcial = destino.model_copy(update={"anexos": nuevos, "cuerpo": propio, "campos": {}, "cuerpo_html": None})
        registrada, por_id = registrar(parcial, por_id, self.almacen)
        validaciones: dict = {}
        resultado = validar_solicitud(registrada, por_id, self.cfg, html_cuerpo=cuerpo_html, validaciones=validaciones)
        self.lector.recordar_validaciones(solicitud_id, validaciones)
        bloqueados = set(resultado.anexos_bloqueados)
        for anexo in registrada.anexos:
            anexo.bloqueado = anexo.id in bloqueados or anexo.id in resultado.anexos_en_cuarentena
        destino.anexos.extend(registrada.anexos)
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

    def _solicitud_del_hilo(self, candidatas: list[str]) -> Solicitud | None:
        """Primera solicitud registrada del hilo."""
        for solicitud_id in candidatas:
            solicitud = self.kb.obtener_solicitud(solicitud_id)
            if solicitud is not None:
                return solicitud
        return None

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
                            cuerpo_html=None if radicado else solicitud.cuerpo_html)
        self.indice_duplicados.registrar_referencias(
            destino.id, {c: referencias[c] for c in (CAPA_ID_EXTERNO, CAPA_CONTENIDO) if c in referencias})
        tipo = TipoIngreso.COMPLEMENTO_DE_RADICADO if radicado else TipoIngreso.COMPLEMENTO
        return Ingreso(tipo, destino.id, asociada_a=destino.id, numero_radicado=radicado)

    def leer(self, solicitud_id: str) -> None:
        """Lee la solicitud completa (primero lo prioritario y luego el resto) y la deja lista para análisis."""
        solicitud = self.kb.obtener_solicitud(solicitud_id)
        if solicitud is None:
            raise KeyError(f"solicitud no registrada: {solicitud_id}")
        try:
            if not self.kb.lectura_completa(solicitud_id):
                self._reiniciar_partes(solicitud_id)
                self.lector.iniciar(solicitud.id)
                self.leer_prioritario(solicitud, seguido=True)
                self.leer_resto(solicitud)
        finally:
            self.lector.finalizar(solicitud.id)
        self.kb.marcar_lista(solicitud_id)

    def leer_prioritario(self, solicitud: Solicitud, seguido: bool = False) -> None:
        """Primeras páginas de cada anexo (y cuerpo/formulario si faltan). `seguido`: el resto se lee a continuación."""
        niveles = {Prioridad.PAGINAS_INICIALES}
        if not self.kb.fragmentos(solicitud.id):
            niveles.add(Prioridad.CUERPO_Y_FORMULARIO)
        self._fase(solicitud, self._pasos(solicitud, niveles), "prioritaria",
                   siguientes=self._pasos(solicitud, {Prioridad.RESTO}) if seguido else [])

    def leer_resto(self, solicitud: Solicitud) -> None:
        """Fase completa: resto de páginas. Al final marca la lectura completa."""
        pasos = [p for p in self._decidir(solicitud) if p.prioridad == Prioridad.RESTO]
        self._fase(solicitud, pasos, "completa")
        self.kb.marcar_lectura_completa(solicitud.id)
        with self._lock:
            self._bloqueados.pop(solicitud.id, None)
        self._auditar(solicitud.id, "p1.lectura", "lectura_completa",
                      {"fragmentos": len(self.kb.fragmentos(solicitud.id)), "datos": len(self.kb.datos(solicitud.id))})

    def solicitudes_por_releer(self, limite: int) -> list[str]:
        """Solicitudes con partes sin leer por tiempo que aún tienen intentos, las más antiguas primero."""
        if limite <= 0 or not isinstance(self.kb, RelecturasPendientes):
            return []
        return self.kb.solicitudes_por_releer(limite)

    def releer(self, solicitud_id: str) -> str:
        """Vuelve a leer lo que una corrida anterior no alcanzó a leer por tiempo (`relectura.py`)."""
        solicitud = self.kb.obtener_solicitud(solicitud_id)
        if solicitud is None or not relectura.con_relectura_pendiente(solicitud):
            return RELECTURA_OMITIDA
        pasos, intentadas = relectura.pasos(solicitud, self.cfg)
        motivo = None
        if not self.kb.lectura_completa(solicitud_id):
            motivo = "lectura_sin_terminar"
        elif self.numero_radicado(solicitud_id):
            motivo = "radicada"
        elif not pasos:
            motivo = "sin_partes_pendientes"
        if motivo is not None:
            self._quitar_pendiente(solicitud_id)
            self._auditar(solicitud_id, "p1.lectura", "relectura_omitida", {"motivo": motivo})
            return RELECTURA_OMITIDA
        try:
            self.lector.iniciar(solicitud_id)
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
        """Lee los pasos, indexa lo nuevo y guarda el estado de lectura de los anexos."""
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
        despues = leidas | {(f.documento_id, f.pagina) for f in fragmentos}
        partes = self._partes(anexos, pasos, lectura, set(intentadas), leidas, despues)
        sin_tiempo = estados_anexos(pasos, replace(lectura, errores=[e for e in lectura.errores if not e.por_tiempo]))
        cambio = self._registrar_lectura_anexos(
            solicitud.id, sin_tiempo, partes.por_anexo, {relectura.anexo_de(d) for d, _ in despues},
            {e.documento_id.split(":", 1)[0] for e in lectura.errores if e.codigo in HALLAZGOS_FIRMA},
            {e.documento_id.split(":", 1)[0] for e in lectura.errores if e.codigo == CONTENIDO_NEUTRALIZADO},
            lectura.reabiertos, lectura.liberados,
            {e.documento_id.split(":", 1)[0] for e in lectura.errores if e.codigo == TEXTO_OCULTO_CON_DATOS})
        self._auditar_fase(solicitud.id, fase, lectura, fragmentos, datos, partes.por_anexo)
        return bool(fragmentos) or cambio

    def _partes(self, anexos: Mapping[str, Anexo], pasos: list[PasoLectura], lectura: ResultadoLectura,
                intentadas: set, leidas: set, despues: set | None = None) -> _Partes:
        """Partes sin leer por tiempo de cada anexo de la fase y páginas que aún no se indexan."""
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
                                  liberados: set[str] = frozenset(), con_texto_oculto: set[str] = frozenset()) -> bool:
        """Guarda el estado de lectura de cada anexo y sus partes sin leer por tiempo."""
        if not estados and not partes and not hallazgos_firma and not neutralizados and not liberados \
                and not con_texto_oculto:
            return False
        maximo = self.cfg.max_intentos_lectura
        with self._lock_complementos:
            actual = self.kb.obtener_solicitud(solicitud_id)
            if actual is None:
                return False
            cambios = evaluables = False
            for anexo in actual.anexos:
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
        self.auditoria.registrar(EventoAuditoria(solicitud_id=solicitud_id, etapa=etapa, accion=accion,
                                                 detalle=detalle))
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
