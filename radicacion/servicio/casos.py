from __future__ import annotations

import io
import json
import threading
import zlib
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from typing import Any

from radicacion.dominio.modelos import (
    Canal,
    Caso,
    EstadoSolicitud,
    EventoAuditoria,
    Solicitud,
    TipoGestion,
    referencia_solicitud,
)
from radicacion.p2_analisis import correcciones as reglas_correccion
from radicacion.p2_analisis.pipeline import NoPermitido
from radicacion.p2_analisis.radicacion import cerrado_sin_radicar, por_verificar, ya_radicado
from radicacion.p2_analisis.radicador import armar_resumen
from radicacion.parametros import AJUSTES, INTERRUPTORES, Parametros
from radicacion.puertos import MensajeEntrada, OriginalNoDisponible
from radicacion.reglas.catalogo import cargar_catalogo
from radicacion.seguridad import enmascarar
from radicacion.servicio.flujo import Flujo
from radicacion.servicio.procesador import SolicitudSinProcesar, _ruta_resultado
from radicacion.servicio.trabajos import Archivos, Trabajo
from radicacion.transversal.auditoria import registrar_evento

CORREO, CASO, REPLICA = "correo:", "caso:", "replica:"
RECLASIFICACIONES, FORMULARIO_WEB = "reclasificaciones", "formulario_web"
CONSULTAS_REPLICA = (RECLASIFICACIONES, FORMULARIO_WEB)
CANAL_DE_LA_CONSULTA = {RECLASIFICACIONES: Canal.RECLASIFICACION_PQRD, FORMULARIO_WEB: Canal.FORMULARIO_WEB}
_SIN_EXPONER = ("opciones",)


def del_flujo(clave: str) -> bool:
    return clave.startswith((CORREO, CASO, REPLICA))


class _Uno:

    def __init__(self, fuente, mensaje: MensajeEntrada) -> None:
        self._fuente, self._mensaje = fuente, mensaje

    def pendientes(self, limite: int = 20):
        yield self._mensaje

    def __getattr__(self, nombre: str):
        return getattr(self._fuente, nombre)


class Casos:
    def __init__(self, flujo: Flujo, archivos: Archivos) -> None:
        self.flujo = flujo
        self.cfg = flujo.cfg
        self._archivos = archivos
        self._catalogo = cargar_catalogo(self.cfg.dir_catalogos)
        self._resultados: dict[tuple[str, int], dict[str, Any]] = {}
        self._mutex = threading.Lock()
        self._formulario_web = None
        self._decisiones = [threading.Lock() for _ in range(64)]
        self.consultas = tuple(c for c in CONSULTAS_REPLICA if self._replica(c) is not None)

    # ------------------------------------------------------------------ consulta

    def listar(self, estados: list[EstadoSolicitud], limite: int) -> list[dict[str, Any]]:
        casos = self.flujo.p2.kb.casos_por_estado(estados or list(EstadoSolicitud), limite)
        return [_resumen_corto(c) for c in casos]

    def detalle(self, solicitud_id: str) -> dict[str, Any] | None:
        kb = self.flujo.p2.kb
        self._olvidar(solicitud_id)
        caso, solicitud = kb.obtener_caso(solicitud_id), kb.obtener_solicitud(solicitud_id)
        if solicitud is None:
            return None
        caso = caso or Caso(solicitud_id=solicitud_id, estado=EstadoSolicitud.RECIBIDA)
        paginas = kb.paginas_leidas(solicitud_id)
        resumen = armar_resumen(caso, solicitud, self._catalogo, referencia_solicitud(solicitud_id))
        return {**{k: v for k, v in resumen.items() if k not in _SIN_EXPONER},
                "estado_desde": caso.estado_desde, "origen_decision": caso.origen_decision,
                "porcentajes": _porcentajes(caso, paginas, self.flujo.parametros),
                "analisis": _analisis(caso), "radicacion": _radicacion(caso),
                "cierre": caso.cierre.model_dump(mode="json") if caso.cierre else None,
                "conciliacion": caso.conciliacion.model_dump(mode="json") if caso.conciliacion else None,
                "propuesta": caso.propuesta.model_dump(mode="json") if caso.propuesta else None,
                "documentos": _documentos(solicitud, paginas),
                "historial": self._historial(solicitud_id)}

    def paginas(self, solicitud_id: str, documento_id: str) -> list[dict[str, Any]] | None:
        kb = self.flujo.p2.kb
        solicitud = kb.obtener_solicitud(solicitud_id)
        if solicitud is None or documento_id not in {"cuerpo", "campos", *(a.id for a in solicitud.anexos)}:
            return None
        propio = lambda d: d == documento_id or d.startswith(f"{documento_id}:")  # noqa: E731
        textos: dict[tuple[str, int | None], list[Any]] = {}
        for f in sorted(kb.fragmentos(solicitud_id), key=lambda f: (f.documento_id, f.pagina or 0, f.orden)):
            if propio(f.documento_id):
                textos.setdefault((f.documento_id, f.pagina), []).append(f)
        lecturas = {(p.documento_id, p.pagina): p for p in kb.paginas_leidas(solicitud_id) if propio(p.documento_id)}
        salida = []
        for clave in sorted({*textos, *lecturas}, key=lambda c: (c[0], c[1] or 0)):
            lectura, partes = lecturas.get(clave), textos.get(clave, [])
            salida.append({"documento": clave[0], "pagina": clave[1],
                           "lectura": lectura.model_dump(mode="json", exclude={"documento_nombre"}) if lectura else None,
                           "texto": "\n".join(f.texto for f in partes),
                           "sospechoso": any(f.sospechoso for f in partes)})
        return salida

    def original(self, solicitud_id: str, anexo_id: str) -> tuple[bytes, str] | None:
        solicitud = self.flujo.p2.kb.obtener_solicitud(solicitud_id)
        anexo = next((a for a in (solicitud.anexos if solicitud else []) if a.id == anexo_id), None)
        if anexo is None or anexo.bloqueado:
            return None
        try:
            return self.flujo.p2.originales.obtener(solicitud_id, anexo), anexo.nombre
        except OriginalNoDisponible:
            return None

    def correos(self, limite: int) -> list[dict[str, Any]]:
        return [{"id": m.id_externo, "recibido_en": m.recibido_en, "remitente": m.remitente, "asunto": m.asunto,
                 "reintentos": m.reintentos} for m in self.flujo.buzon.pendientes(limite)]

    # ------------------------------------------------------------------ decisiones de una persona

    def exigir_reprocesable(self, solicitud_id: str) -> None:
        kb = self.flujo.p2.kb
        self._olvidar(solicitud_id)
        caso = kb.obtener_caso(solicitud_id)
        if caso is None and kb.obtener_solicitud(solicitud_id) is None:
            raise NoPermitido("caso_inexistente")
        if caso is not None and (cerrado_sin_radicar(caso) or ya_radicado(caso) or por_verificar(caso)
                                 or caso.asignacion is not None):
            raise NoPermitido(f"estado_{caso.estado.value}")

    def cerrar(self, solicitud_id: str, actor: str, categoria: str | None, motivo: str | None) -> dict[str, Any]:
        with self._decision(solicitud_id):
            self._olvidar(solicitud_id)
            caso = self.flujo.p2.p2.cerrar_sin_radicar(solicitud_id, actor, categoria,
                                                       enmascarar(motivo) if motivo else None)
        return _resumen_corto(caso)

    def radicar(self, solicitud_id: str, actor: str, correcciones: dict[str, str | None],
                tipo_solicitud: str | None = None, tipo_gestion: TipoGestion | None = None) -> dict[str, Any]:
        c = self.flujo.p2
        with self._decision(solicitud_id):
            self._olvidar(solicitud_id)
            previo = c.kb.obtener_caso(solicitud_id)
            if previo is None:
                raise NoPermitido("caso_inexistente")
            if not ya_radicado(previo):
                hallado = c.conciliador.conciliar_ahora(solicitud_id)
                if hallado == "conciliadas":
                    raise NoPermitido("ya_radicado_en_el_gestor")
                if hallado in ("errores", "ambiguas"):
                    raise NoPermitido("gestor_sin_confirmar")
            caso = c.p2.radicar_confirmado(solicitud_id, actor, correcciones, tipo_solicitud, tipo_gestion)
        return _resumen_corto(caso)

    def _corregible(self, solicitud_id: str) -> Caso:
        caso = self.flujo.p2.kb.obtener_caso(solicitud_id)
        if caso is None:
            raise NoPermitido("caso_inexistente")
        if ya_radicado(caso) or por_verificar(caso) or cerrado_sin_radicar(caso):
            raise NoPermitido(f"estado_{caso.estado.value}")
        return caso

    def revisar_correccion(self, solicitud_id: str, campo: str, valor: str,
                           correcciones: dict[str, str | None]) -> dict[str, Any]:
        """Solo valida: lo corregido se guarda al radicar."""
        from radicacion.pantalla import edicion, vista

        caso = self._corregible(solicitud_id)
        normalizado, motivo = reglas_correccion.validar_uno(
            campo, valor, reglas_correccion.valores_actuales(caso, correcciones))
        sugerido = reglas_correccion.valores_actuales(caso, {}).get(campo)
        return {"campo": campo, "valor": normalizado, "mostrar": vista.valor_legible(campo, normalizado),
                "aviso": edicion.texto_motivo(motivo) if motivo else None, "igual_al_sugerido": normalizado == sugerido}

    def opciones(self, solicitud_id: str, campo: str, correcciones: dict[str, str | None]) -> list[list[str]]:
        from radicacion.pantalla import edicion

        return edicion.opciones(campo, reglas_correccion.valores_actuales(self._corregible(solicitud_id), correcciones)) or []

    def _decision(self, solicitud_id: str) -> threading.Lock:
        # Pedidos simultáneos del mismo caso en esta instancia esperan su turno en vez de chocar en el reclamo.
        return self._decisiones[zlib.crc32(solicitud_id.encode()) % len(self._decisiones)]

    def interruptores(self) -> dict[str, bool]:
        return {nombre: bool(self.flujo.parametros.vigente(p)) for nombre, p in INTERRUPTORES.items()}

    def cambiar_interruptor(self, nombre: str, activo: bool, actor: str, motivo: str) -> dict[str, bool]:
        motivo = enmascarar(motivo)
        if self.flujo.parametros.cambiar(INTERRUPTORES[nombre], activo, actor, motivo):
            self.auditar("", "interruptor_cambiado", actor, interruptor=nombre, activo=activo, motivo=motivo)
        return self.interruptores()

    def ajustes(self) -> dict[str, float]:
        return {nombre: self.flujo.parametros.vigente(p) for nombre, p in AJUSTES.items()}

    def cambiar_ajustes(self, valores: dict[str, float], actor: str, motivo: str) -> dict[str, float]:
        motivo = enmascarar(motivo)
        for nombre, valor in valores.items():
            antes = self.flujo.parametros.vigente(AJUSTES[nombre])
            if self.flujo.parametros.cambiar(AJUSTES[nombre], valor, actor, motivo):
                self.auditar("", "ajuste_cambiado", actor, ajuste=nombre, antes=antes, valor=valor, motivo=motivo)
        return self.ajustes()

    def auditar(self, solicitud_id: str, accion: str, actor: str, **detalle: Any) -> None:
        registrar_evento(self.flujo.p2.auditoria, EventoAuditoria(solicitud_id=solicitud_id, etapa="servicio.casos",
                                                          accion=accion, actor=actor, detalle=detalle))

    # ------------------------------------------------------------------ trabajos del flujo

    def atender(self, trabajo: Trabajo) -> None:
        clave = trabajo.clave
        if clave.startswith(CORREO):
            resultado = self._procesar_correo(clave.removeprefix(CORREO), trabajo)
        elif clave.startswith(CASO):
            resultado = self._reprocesar(clave.removeprefix(CASO), trabajo)
        elif clave.startswith(REPLICA):
            resultado = self._consultar_replica(clave.removeprefix(REPLICA))
        else:
            raise SolicitudSinProcesar("trabajo_desconocido")
        with self._mutex:
            self._resultados[(trabajo.id, trabajo.intentos)] = resultado

    def publicar(self, trabajo: Trabajo) -> None:
        with self._mutex:
            resultado = self._resultados.pop((trabajo.id, trabajo.intentos), None)
        contenido = json.dumps(resultado, ensure_ascii=False, default=str).encode("utf-8")
        self._archivos.guardar(_ruta_resultado(trabajo), io.BytesIO(contenido))

    def resultado(self, trabajo: Trabajo) -> dict[str, Any] | None:
        archivo = self._archivos.abrir(_ruta_resultado(trabajo))
        if archivo is None:
            return None
        with archivo:
            return json.load(archivo)

    def _procesar_correo(self, id_externo: str, trabajo: Trabajo) -> dict[str, Any]:
        p1 = self.flujo.p1
        mensaje = p1.fuente.obtener(id_externo)
        solicitudes: list[str] = []
        resumen: dict[str, int] = {}
        if mensaje is not None:
            resumen, solicitudes = self.flujo.recibir_de(_Uno(self.flujo.buzon, mensaje), 1, releer=False)
        ingreso = None if solicitudes else p1.p1.reanudar(id_externo)
        solicitud_id = solicitudes[0] if solicitudes else ingreso.solicitud_id if ingreso else None
        if solicitud_id is None:
            raise SolicitudSinProcesar("correo_a_revision" if resumen.get("revision") else
                                       "correo_en_proceso" if resumen.get("omitidas") else "correo_no_disponible")
        self._olvidar(solicitud_id)
        caso = self.flujo.p2.p2.analizar(solicitud_id)
        return {"correo": id_externo, "solicitud": solicitud_id, "estado": caso.estado.value if caso else None}

    def _reprocesar(self, solicitud_id: str, trabajo: Trabajo) -> dict[str, Any]:
        self.exigir_reprocesable(solicitud_id)
        caso = self.flujo.p2.p2.reanalizar(solicitud_id, f"trabajo:{trabajo.id}")
        return {"solicitud": solicitud_id, "estado": caso.estado.value if caso else None}

    def _consultar_replica(self, nombre: str) -> dict[str, Any]:
        fuente = self._replica(nombre)
        if fuente is None:
            raise SolicitudSinProcesar("replica_no_configurada")
        hasta = datetime.now(timezone.utc)
        if nombre == RECLASIFICACIONES:
            resumen, solicitudes = self.flujo.recibir_de(fuente, self.cfg.lote_recepcion, releer=False)
            if resumen["errores"] and not resumen["recibidas"]:
                raise SolicitudSinProcesar("replica_no_disponible")
            if solicitudes:
                self.flujo.analisis.despertar()
            propuestas = self.flujo.p2.kb.casos_por_estado([EstadoSolicitud.PROPUESTA], self.cfg.lote_pendientes)
            return {"consultado_en": hasta, "recibidas": resumen["recibidas"], "solicitudes": solicitudes,
                    "propuestas": [_resumen_corto(c) for c in propuestas]}
        radicados = fuente.recientes(hasta - timedelta(days=self.cfg.formulario_web_dias), hasta,
                                     self.cfg.formulario_web_usuario)
        return {"consultado_en": hasta, "dias": self.cfg.formulario_web_dias, "total": len(radicados),
                "lista": [_plano(asdict(r)) for r in radicados]}

    def _replica(self, nombre: str):
        if nombre in CANAL_DE_LA_CONSULTA and not self.cfg.revision_activa(nombre):
            return None
        if nombre == RECLASIFICACIONES:
            return self.flujo.p1.reclasificaciones
        if nombre == FORMULARIO_WEB:
            if self._formulario_web is None:
                from radicacion.app.contenedor import construir_formulario_web
                self._formulario_web = construir_formulario_web(self.cfg, "p2")
            return self._formulario_web
        return None

    def _historial(self, solicitud_id: str) -> list[dict[str, Any]]:
        eventos = getattr(self.flujo.p2.auditoria, "eventos", None)
        if eventos is None:
            return []
        return [{"momento": e.momento, "etapa": e.etapa, "accion": e.accion, "actor": e.actor, "detalle": e.detalle}
                for e in sorted(eventos(solicitud_id), key=lambda e: e.momento)]

    def _olvidar(self, solicitud_id: str) -> None:
        olvidar = getattr(self.flujo.p2.kb, "olvidar", None)
        if olvidar is not None:
            olvidar(solicitud_id)


def _resumen_corto(caso: Caso) -> dict[str, Any]:
    s, v, r = caso.sugerencia, caso.validacion, caso.radicacion
    return {"solicitud": caso.solicitud_id, "referencia": referencia_solicitud(caso.solicitud_id),
            "estado": caso.estado.value, "estado_desde": caso.estado_desde,
            "tipo_gestion": s.tipo_gestion.value if s else None, "subtipo": s.subtipo if s else None,
            "confianza": v.confianza_ajustada if v else None, "motivos_revision": list(caso.motivos_revision),
            "numero_radicado": r.numero_radicado if ya_radicado(caso) else None,
            "en_proceso": caso.reclamado_por is not None}


def _porcentajes(caso: Caso, paginas: list, parametros: Parametros) -> dict[str, float | None]:
    v, s = caso.validacion, caso.sugerencia
    aplican = [c for c in (v.campos if v else []) if c.obligatorio or c.valor]
    pendientes = set(v.datos_pendientes) if v else set()
    listos = [c for c in aplican if c.valor and not c.advertencias and c.campo not in pendientes]
    calidades = [0.0 if p.estado in ("vacia", "sin_leer") else 1.0 if p.origen_texto == "nativo" else p.confianza_lectura
                 for p in paginas if p.motivo != "en_blanco"
                 and (p.estado in ("vacia", "sin_leer") or p.origen_texto == "nativo" or p.confianza_lectura is not None)]
    return {"datos": round(len(listos) / len(aplican), 3) if aplican else None,
            "tramite": s.confianza if s else None,
            "lectura": round(sum(calidades) / len(calidades), 3) if calidades else None,
            "caso": v.confianza_ajustada if v and not pendientes else None,
            "umbral": parametros.umbral_confianza, "minimo": parametros.minimo_dato}


def _analisis(caso: Caso) -> dict[str, Any] | None:
    s = caso.sugerencia
    if s is None:
        return None
    return {"tipo_gestion": s.tipo_gestion.value, "subtipo": s.subtipo, "confianza": s.confianza,
            "justificacion": s.justificacion, "discrepancias": list(s.discrepancias),
            "evidencias": [e.model_dump(mode="json") for e in s.evidencias_clasificacion]}


def _radicacion(caso: Caso) -> dict[str, Any] | None:
    r = caso.radicacion
    if r is None:
        return None
    return {"numero_radicado": r.numero_radicado, "exitoso": r.exitoso,
            "desenlace": r.desenlace.value if r.desenlace else None, "motivo": r.motivo,
            "rechazos": [c.model_dump() for c in r.rechazos], "adjuntos_pendientes": len(r.adjuntos_pendientes),
            "observaciones": list(r.observaciones)}


def _documentos(solicitud: Solicitud, paginas: list) -> list[dict[str, Any]]:
    por_documento: dict[str, int] = {}
    for p in paginas:
        raiz = p.documento_id.split(":", 1)[0]
        por_documento[raiz] = por_documento.get(raiz, 0) + 1
    return [{"id": a.id, "nombre": a.nombre, "tipo": a.tipo_mime_real or a.tipo_mime_declarado,
             "tamano_bytes": a.tamano_bytes, "lectura": a.lectura.value if a.lectura else None,
             "paginas_leidas": por_documento.get(a.id, 0), "bloqueado": a.bloqueado,
             "original": bool(a.sha256) and not a.bloqueado} for a in solicitud.anexos]


def _plano(datos: dict[str, Any]) -> dict[str, Any]:
    return {k: v.isoformat() if isinstance(v, (datetime, date)) else v for k, v in datos.items()}
