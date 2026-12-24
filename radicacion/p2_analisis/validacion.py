from __future__ import annotations

import logging
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date

from radicacion.campos import clave_documento, clave_nit, separar_tipo, si_no, validar, valor_en_cita
from radicacion.campos.documentos import NIT, etiqueta_contradice, exige_numero, numero_corregido_en
from radicacion.campos.contacto import es_dominio_propio
from radicacion.campos.esquema import DOCUMENTO, PRELLENADO
from radicacion.campos.personas import CAMPOS_NOMBRE, limpiar_nombre
from radicacion.campos.reenvios import encabezados, remitente_confiable, remitente_original
from radicacion.campos.validadores import casilla_de_sexo, genero_en_casilla
from radicacion.dominio.modelos import (
    Canal,
    DatoExtraido,
    EstadoCampo,
    Evidencia,
    Fragmento,
    ResultadoValidacion,
    Solicitud,
    SugerenciaIA,
    TipoDocumento,
    TipoGestion,
)
from radicacion.p2_analisis.capas import (
    BUZON_SIN_VINCULO,
    CONTACTO_SIN_CONFIRMAR,
    DOMINIO_PARECIDO,
    FUENTES_VERIFICADAS,
    GENERO_CONTRADICTORIO,
    ConfianzaFuentes,
    Opcion,
    RechazoIA,
    Resolutor,
    Topes,
    junta_por_nombre,
    leida,
    opciones_formulario,
    valor_comparable,
)
from radicacion.p2_analisis.fuentes import FuenteInstitucional
from radicacion.p2_analisis.repeticiones import Repeticiones
from radicacion.p2_analisis.sugerencia import PREFIJO_VOTO
from radicacion.p2_analisis.verificacion import VerificacionExterna
from radicacion.puertos import BaseConocimiento
from radicacion.reglas.catalogo import Catalogo
from radicacion.reglas.texto import contar_palabras, normalizar_espacios, plegar
from radicacion.transversal import avance

log = logging.getLogger(__name__)

MIN_CITA_DATO = 4
MIN_CITA_CLASIFICACION = 8
_CANALES_CON_CORREO = {Canal.CORREO, Canal.FORMULARIO_WEB}

OBS_CITA_SOSPECHOSA = "cita_sospechosa"
OBS_SIN_EVIDENCIA_CLASIFICACION = "sin_evidencia_clasificacion"
OBS_SIN_SUGERENCIA = "sin_sugerencia_ia"
OBS_LECTURA_INCOMPLETA = "lectura_incompleta"
OBS_REVISION = "revision"
OBS_REQUERIDO_PENDIENTE = "requerido_pendiente"
OBS_FUENTE_NO_DISPONIBLE = "fuente:no_disponible"
_CONFIRMADAS = frozenset({"institucional", "formulario", "canal"})
_RECHAZOS_SIEMPRE_TOPE = frozenset({"fragmento_de_otra_solicitud", "cita_inexistente", "fragmento_inexistente"})
OBS_CITA_RECHAZADA = "cita_rechazada"
OBS_AFECTADO_SIN_DOCUMENTO = "afectado_sin_documento"
OBS_POSIBLE_ACUSE = "posible_acuse_automatico"
_POR_PALABRAS = "valor_por_presencia_de_palabras"
_INICIO_DEL_MENSAJE = 400
_ACUSE = re.compile(
    r"respuesta automatica|automatic reply|out of office|fuera de (?:la )?oficina|recibimos su (?:correo|solicitud|mensaje|"
    r"comunicacion)|(?:hemos|se ha|ha sido|fue) recibid[oa] (?:su|con exito|correctamente|exitosamente|satisfactoriamente)|"
    r"su (?:correo|solicitud|mensaje|comunicacion)(?: \S+){0,6} (?:ha sido|fue) recibid[oa]")
# «Solicito acuse de recibo» lo escribe una persona en el mensaje: en el asunto sí identifica al acuse.
_ACUSE_EN_ASUNTO = re.compile(r"acuse de recib|confirmacion de recib|" + _ACUSE.pattern)
# No impiden que se radique solo y pesan una cuarta parte en la seguridad del caso, que mide la identidad y el trámite.
# El correo no está: ahí llega la respuesta.
AVISAN_SIN_FRENAR = frozenset({
    "pais_remitente", "departamento_remitente", "municipio_remitente", "direccion_remitente", "telefono_remitente",
    "pais_afectado", "departamento_afectado", "municipio_afectado", "direccion_afectado", "telefono_afectado",
    "genero_afectado", "condicion_especial_afectado", "lgbti_afectado", "radicado_referenciado", "nit_remitente",
    "nit_junta", "fecha_nacimiento_afectado"})
PESO_DE_CONTACTO = 0.25
# Sin un valor que sirva no se envían: lo mal escrito no se usa ni frena.
_SE_OMITEN = frozenset({"correo_afectado", "telefono_afectado", "direccion_afectado", "genero_afectado",
                        "condicion_especial_afectado", "lgbti_afectado"})
_AVISOS_SIN_FRENO = frozenset({"evento_sin_siniestro_confirmado"})
# Ponen en duda quién es la persona o la entidad: frenan en cualquier campo.
_DE_IDENTIDAD = frozenset({
    CONTACTO_SIN_CONFIRMAR, BUZON_SIN_VINCULO, DOMINIO_PARECIDO, "nit_no_corresponde", "nit_no_corresponde_al_remitente",
    "identidad_no_confirmada", "otra_persona_con_mas_respaldo", "parece_nit",
    GENERO_CONTRADICTORIO})
_ROL_POR_IA = frozenset({"nit_remitente", "nit_junta"})
_NIT_DE_REGLAS = frozenset({"nit", "nit_junta", "nit_sin_rotulo"})
_MAX_PRECARGA = 4

__all__ = ["ConfianzaFuentes", "EntradaValidacion", "Topes", "Validador"]


def parece_acuse(s: Solicitud | None) -> bool:
    if s is None or s.anexos:
        return False
    inicio = " ".join(plegar(s.cuerpo or "").split())[:_INICIO_DEL_MENSAJE]
    return bool(_ACUSE.search(inicio) or _ACUSE_EN_ASUNTO.search(" ".join(plegar(s.asunto or "").split())))


def _solo_avisa(c: EstadoCampo) -> bool:
    if _DE_IDENTIDAD & set(c.advertencias):
        return False
    return c.campo in AVISAN_SIN_FRENAR or bool(c.advertencias) and set(c.advertencias) <= _AVISOS_SIN_FRENO


@dataclass
class _Acumulado:
    observaciones: list[str] = field(default_factory=list)
    frenos: list[str] = field(default_factory=list)
    pendientes: list[str] = field(default_factory=list)
    rechazos: int = 0

    def hallazgo(self, codigo: str, tope: float | None = None) -> None:
        if codigo not in self.observaciones:
            self.observaciones.append(codigo)
        if tope is not None and codigo not in self.frenos:
            self.frenos.append(codigo)

    def pendiente(self, campo: str) -> None:
        if campo not in self.pendientes:
            self.pendientes.append(campo)


@dataclass
class EntradaValidacion:
    solicitud_id: str
    sugerencia: SugerenciaIA | None
    datos_p1: list[DatoExtraido] = field(default_factory=list)
    lectura_completa: bool = True


@dataclass(frozen=True)
class _Verificado:
    dato: DatoExtraido
    fragmento: Fragmento
    advertencia: str | None = None


class Validador:
    def __init__(self, kb: BaseConocimiento, catalogo: Catalogo, fuente: FuenteInstitucional | None,
                 topes: Topes | None = None, hoy: date | None = None,
                 confianzas: ConfianzaFuentes | None = None, *, verificacion: VerificacionExterna | None = None,
                 al_verificar: Callable[[str, list[dict]], None] | None = None) -> None:
        self._kb = kb
        self._catalogo = catalogo
        self._fuente = fuente
        self._verificacion = verificacion
        self._al_verificar = al_verificar
        self._topes = topes or Topes()
        self._hoy = hoy
        self._cf = confianzas or ConfianzaFuentes()

    def validar(self, e: EntradaValidacion) -> ResultadoValidacion:
        acc = _Acumulado()
        sid = e.solicitud_id
        if parece_acuse(self._kb.obtener_solicitud(sid)):
            acc.hallazgo(OBS_POSIBLE_ACUSE, 0.0)
        tipo = e.sugerencia.tipo_gestion if e.sugerencia else TipoGestion.NO_DETERMINADO
        rechazos: list[RechazoIA] = []
        datos_ia = self._verificar_lista(e.sugerencia.datos if e.sugerencia else [], sid, acc, rechazos)
        datos_p1 = self._verificar_lista(
            self._canonicos(e.datos_p1, [v.dato for v in datos_ia], tipo, con_ia=e.sugerencia is not None), sid, acc,
            con_ia=e.sugerencia is not None)
        sugerencia = e.sugerencia
        if sugerencia:
            sugerencia = self._validar_clasificacion(sugerencia, sid, acc)
        else:
            acc.hallazgo(OBS_SIN_SUGERENCIA, 0.0)
        resolucion = Resolutor(self._catalogo.esquema, self._fuente, self._cf, self._topes, self._hoy,
                               self._verificacion).resolver(
            tipo, sugerencia, self._opciones(sid, sugerencia, datos_ia, datos_p1),
            repeticiones=Repeticiones(self._kb.fragmentos(sid)), citado_desde=self._citado_desde(sid), **self._canal(sid))
        if resolucion.verificaciones and self._al_verificar is not None:
            self._al_verificar(sid, resolucion.verificaciones)
        for codigo, tope in resolucion.hallazgos:
            acc.hallazgo(codigo, tope)
        for campo in (e.sugerencia.discrepancias if e.sugerencia else []):
            voto = campo.startswith(PREFIJO_VOTO)
            campo = campo.removeprefix(PREFIJO_VOTO)
            if campo in self._catalogo.campos or campo == "tipo_solicitud":
                motivo = "ia_sin_mayoria" if voto else "discrepancia_entre_documentos"
                acc.hallazgo(f"{OBS_REVISION}:{campo}:{motivo}", self._topes.campo_en_revision)
        self._rechazos_ia([*rechazos, *resolucion.rechazos_ia], resolucion.campos, acc)
        self._revision(resolucion.campos, acc)
        self._requeridos(tipo, resolucion.campos, e.lectura_completa, acc)
        cuentan = [c for c in resolucion.campos if c.obligatorio or (c.valor and self._se_envia(c.campo))]
        pesos = [PESO_DE_CONTACTO if c.valor and _solo_avisa(c) else 1.0 for c in cuentan]
        confianza = sum(c.confianza * p for c, p in zip(cuentan, pesos, strict=True)) / sum(pesos) if cuentan else 0.0
        decisivos = [c.confianza for c in cuentan if not (c.valor and _solo_avisa(c))]
        log.info("validacion solicitud=%s confianza=%.2f pendientes=%d observaciones=%s",
                 sid, confianza, len(acc.pendientes), acc.observaciones)
        return ResultadoValidacion(valido=e.sugerencia is not None and acc.rechazos == 0,
                                   datos_verificados=resolucion.datos, datos_pendientes=acc.pendientes,
                                   observaciones=acc.observaciones, confianza_ajustada=round(confianza, 4),
                                   frenos=acc.frenos, minima=round(min(decisivos, default=0.0), 4),
                                   campos=resolucion.campos)

    def _se_envia(self, campo: str) -> bool:
        definicion = self._catalogo.campos.get(campo)
        return bool(definicion and definicion.sgdea)

    def _rechazos_ia(self, rechazos: list[RechazoIA], campos: list[EstadoCampo], acc: _Acumulado) -> None:
        estados = {c.campo: c for c in campos}
        for r in rechazos:
            estado = estados.get(r.campo)
            if r.motivo not in _RECHAZOS_SIEMPRE_TOPE and (self._sostenido(r, estado) or self._ya_confirmado(estado)):
                acc.hallazgo(r.codigo)
                continue
            if r.campo in _SE_OMITEN and r.motivo == "formato_invalido" and not (estado and (estado.valor or estado.obligatorio)):
                acc.hallazgo(r.codigo)
                continue
            acc.rechazos += 1
            if r.campo in AVISAN_SIN_FRENAR and r.motivo not in _RECHAZOS_SIEMPRE_TOPE:
                acc.hallazgo(r.codigo)
                continue
            acc.hallazgo(r.codigo, self._topes.cita_rechazada)
            if estado and estado.valor:
                acc.hallazgo(f"{OBS_CITA_RECHAZADA}:{r.campo}")
            if r.de_cita or not (estado and estado.valor):
                acc.pendiente(r.campo)

    @staticmethod
    def _ya_confirmado(estado: EstadoCampo | None) -> bool:
        """Una cita mal hecha de la IA no deja pendiente un dato que ya está registrado."""
        return bool(estado and estado.valor and not estado.advertencias and estado.fuente in _CONFIRMADAS)

    def _sostenido(self, r: RechazoIA, estado: EstadoCampo | None) -> bool:
        if estado is None or not estado.valor or estado.fuente not in FUENTES_VERIFICADAS:
            return False
        validador = self._catalogo.campos[r.campo].validador
        propuesto = validar(validador, r.valor)
        valor = propuesto.normalizado if propuesto.utilizable and propuesto.normalizado else r.valor
        return valor_comparable(validador, valor) == valor_comparable(validador, estado.valor)

    def _opciones(self, sid: str, sugerencia: SugerenciaIA | None, ia: list[_Verificado],
                  p1: list[_Verificado]) -> dict[str, list[Opcion]]:
        solicitud = self._kb.obtener_solicitud(sid)
        prellenado = solicitud is not None and solicitud.canal == Canal.RECLASIFICACION_PQRD
        opciones = opciones_formulario(self._kb.fragmentos(sid), self._catalogo.esquema,
                                       *((self._cf.prellenado, PRELLENADO) if prellenado else (self._cf.formulario,)))
        for verificados, metodo, confianza in ((ia, "ia", self._cf.documento_ia), (p1, "regla", self._cf.documento_regla)):
            for v in verificados:
                corregido = numero_corregido_en(v.dato.evidencia.cita, v.dato.valor)
                # Citar el prellenado no lo confirma: sigue siendo evidencia de PQRD, no de un documento.
                del_prellenado = prellenado and v.fragmento.tipo_documento == TipoDocumento.CAMPOS_FORMULARIO
                opciones.setdefault(v.dato.campo, []).append(Opcion(
                    v.dato.valor, PRELLENADO if del_prellenado else DOCUMENTO, metodo, v.dato.evidencia,
                    self._cf.prellenado if del_prellenado else confianza,
                    dudosa=v.fragmento.requiere_revision or corregido, leida=leida(v.fragmento),
                    advertencia=v.advertencia))
        return opciones

    def precargar(self, sid: str, datos_p1: list[DatoExtraido]) -> None:
        fuente = self._fuente
        if fuente is None:
            return
        tareas: list[Callable[[], object]] = []
        entidades = getattr(fuente, "entidades_del_correo", None)
        canal = self._canal(sid)
        if entidades is not None and canal.get("canal") and not canal.get("canal_digitado"):
            def del_buzon(correo: str = canal["canal"]) -> None:
                usos = entidades(correo)
                if usos:
                    self._precargar_empresa(usos[0][0])
            tareas.append(del_buzon)
        nits = list(dict.fromkeys(clave_nit(d.valor) for d in datos_p1 if d.campo in _NIT_DE_REGLAS and d.valor))
        documentos = list(dict.fromkeys(d.valor for d in datos_p1 if d.campo == "documento_identidad" and d.valor))
        tareas += [lambda n=n: self._precargar_empresa(n) for n in nits[:_MAX_PRECARGA] if n]
        tareas += [lambda d=d: (fuente.personas(d), fuente.siniestros(d)) for d in documentos[:_MAX_PRECARGA]]
        if not tareas:
            return
        with ThreadPoolExecutor(max_workers=min(len(tareas), _MAX_PRECARGA), thread_name_prefix="precarga") as hilos:
            for futuro in [hilos.submit(avance.enlazar(t)) for t in tareas]:
                try:
                    futuro.result()
                except Exception as error:  # noqa: BLE001 - la validación vuelve a consultar y decide
                    log.info("precarga sin respuesta solicitud=%s error=%s", sid, type(error).__name__)

    def _precargar_empresa(self, nit: str) -> None:
        self._fuente.empresa(nit)
        contacto = getattr(self._fuente, "contacto_radicado", None)
        if contacto is not None:
            contacto(nit)

    def _canal(self, sid: str) -> dict:
        solicitud = self._kb.obtener_solicitud(sid)
        if not solicitud or solicitud.canal not in _CANALES_CON_CORREO:
            return {}
        if solicitud.canal == Canal.FORMULARIO_WEB:
            return {"canal": solicitud.remitente, "canal_digitado": True}
        if not remitente_confiable(solicitud.remitente, solicitud.autenticacion_remitente):
            # Sin autenticación la dirección no prueba nada: ni es un reenvío interno ni identifica a una entidad.
            if es_dominio_propio(solicitud.remitente):
                return {}
            return {"canal": solicitud.remitente, "canal_digitado": True}
        if not solicitud.remitente or not es_dominio_propio(solicitud.remitente):
            return {"canal": solicitud.remitente, "canal_nombre": solicitud.remitente_nombre,
                    "fragmentos": self._kb.fragmentos(sid)}
        original = remitente_original(solicitud.cuerpo, solicitud.remitente)
        fragmento = next((f for f in self._kb.fragmentos(sid) if original and f.tipo_documento == TipoDocumento.CUERPO
                          and original.cita in f.texto), None)
        if original is None or fragmento is None:
            return {}
        evidencia = Evidencia(fragmento_id=fragmento.id, documento_nombre=fragmento.documento_nombre,
                              pagina=fragmento.pagina, cita=original.cita)
        return {"canal": original.correo, "canal_nombre": original.nombre, "evidencia_canal": evidencia,
                "fragmentos": self._kb.fragmentos(sid)}

    def _citado_desde(self, sid: str) -> dict[str, int]:
        """Por fragmento del cuerpo, desde qué posición su texto es un mensaje anterior citado en la cadena."""
        solicitud = self._kb.obtener_solicitud(sid)
        cuerpo = sorted((f for f in self._kb.fragmentos(sid) if f.tipo_documento == TipoDocumento.CUERPO),
                        key=lambda f: f.orden)
        if solicitud is None or not cuerpo:
            return {}
        inicios, texto = [], ""
        for f in cuerpo:
            inicios.append(len(texto))
            texto += f.texto + "\n"
        cadena = encabezados(texto)
        if solicitud.remitente and es_dominio_propio(solicitud.remitente) \
                and remitente_confiable(solicitud.remitente, solicitud.autenticacion_remitente):
            original = next((i for i, e in enumerate(cadena) if not e.interno), None)
            cadena = cadena[original + 1:] if original is not None else []
        if not cadena:
            return {}
        corte = cadena[0].inicio
        return {f.id: max(corte - inicio, 0) for f, inicio in zip(cuerpo, inicios, strict=True)
                if inicio + len(f.texto) > corte}

    def _revision(self, campos: list[EstadoCampo], acc: _Acumulado) -> None:
        """Un dato de la solicitud que necesita revisión baja la confianza aunque no sea obligatorio."""
        for c in campos:
            if not c.valor or not c.advertencias:
                continue
            se_radica = c.obligatorio or self._se_envia(c.campo)
            tope = self._topes.campo_en_revision if se_radica and not _solo_avisa(c) else None
            acc.hallazgo(f"{OBS_REVISION}:{c.campo}:{c.advertencias[0]}", tope)

    def _canonicos(self, datos: list[DatoExtraido], ia: list[DatoExtraido], tipo: TipoGestion,
                   con_ia: bool = False) -> list[DatoExtraido]:
        asignados = {(self._catalogo.campos[d.campo].validador, _clave(d.valor)): d.campo
                     for d in ia if d.campo in self._catalogo.campos}
        salida: list[DatoExtraido] = []
        for d in datos:
            if d.campo == "nit_sin_rotulo" and not con_ia:
                continue
            canonico = self._catalogo.campo_canonico(d.campo)
            if canonico:
                definicion = self._catalogo.campos[canonico]
                validador = definicion.validador
                if separar_tipo(d.valor)[0] == NIT and (tipo in definicion.excluye_nit
                                                         or (tipo == TipoGestion.NO_DETERMINADO and definicion.excluye_nit)):
                    continue
                if asignados.get((validador, _clave(d.valor)), canonico) != canonico:
                    continue
                if con_ia and canonico in _ROL_POR_IA and (validador, _clave(d.valor)) not in asignados:
                    continue
                salida.append(d.model_copy(update={"campo": canonico}))
                continue
            por_presencia = self._catalogo.campo_por_presencia(d.campo)
            if por_presencia:
                salida.append(d.model_copy(update={"campo": por_presencia, "valor": "si"}))
        return salida

    def _verificar_lista(self, datos: list[DatoExtraido], sid: str, acc: _Acumulado,
                         rechazos: list[RechazoIA] | None = None,
                         con_ia: bool = False) -> list[_Verificado]:
        de_ia = rechazos is not None
        aceptados: list[_Verificado] = []
        for dato in datos:
            if any(a.dato.campo == dato.campo and (de_ia or not self._varias_lecturas(dato.campo)
                                                   or _clave(a.dato.valor) == _clave(dato.valor)) for a in aceptados):
                continue
            verificado, motivo, fragmento = self._verificar_dato(dato, sid, de_ia)
            self._marcar_sospechoso(fragmento, acc)
            if verificado:
                advertencia = self._advertencia(verificado, de_ia)
                if con_ia and advertencia == _POR_PALABRAS:
                    acc.hallazgo(f"reglas:{advertencia}:{dato.campo}")
                    continue
                aceptados.append(_Verificado(verificado, fragmento, advertencia))
                continue
            prefijo = "ia" if de_ia else "reglas"
            if motivo == "fuente_no_permitida":
                acc.hallazgo(f"{prefijo}:{motivo}:{dato.campo}")
            elif de_ia:
                rechazos.append(RechazoIA(dato.campo, dato.valor, f"ia:{motivo}:{dato.campo}", motivo))
            else:
                acc.hallazgo(f"reglas:{motivo}:{dato.campo}")
        return aceptados

    def _advertencia(self, dato: DatoExtraido, de_ia: bool) -> str | None:
        """Una lista de palabras no decide un dato: si la IA no lo confirma con una cita, queda vacío."""
        definicion = self._catalogo.campos[dato.campo]
        if not de_ia and definicion.alias_presencia:
            return _POR_PALABRAS
        if definicion.cita_debe_contener and si_no(dato.valor) and \
                not contar_palabras(plegar(dato.evidencia.cita), definicion.cita_debe_contener):
            return "cita_sin_palabra_guia"
        return None

    def _varias_lecturas(self, campo: str) -> bool:
        definicion = self._catalogo.campos.get(campo)
        return bool(definicion and definicion.validador == "documento")

    def _verificar_dato(self, dato: DatoExtraido, sid: str,
                        de_ia: bool) -> tuple[DatoExtraido | None, str, Fragmento | None]:
        definicion = self._catalogo.campos.get(dato.campo)
        if definicion is None:
            return None, "campo_desconocido", None
        if DOCUMENTO not in definicion.fuentes:
            return None, "fuente_no_permitida", None
        if de_ia and definicion.validador == "genero" and len(dato.evidencia.cita.strip()) == 1:
            dato = self._con_casilla_de_sexo(dato, sid)
        fragmento, motivo = self._fragmento_con_cita(dato.evidencia, sid, MIN_CITA_DATO)
        cita_corregida = None
        if fragmento is None and de_ia and (motivo == "cita_inexistente" or (
                motivo == "fragmento_inexistente" and self._kb.obtener_fragmento(dato.evidencia.fragmento_id) is None)):
            fragmento = self._fragmento_que_contiene(dato.evidencia.cita, sid)
            if fragmento is not None:
                dato = dato.model_copy(update={"evidencia": dato.evidencia.model_copy(
                    update={"fragmento_id": fragmento.id})})
            else:
                hallado = self._cita_con_errata_de_ocr(dato.evidencia.cita, sid)
                if hallado is None:
                    hallado = self._valor_literal_de_la_cita(dato.valor, dato.evidencia.cita, sid)
                if hallado is not None:
                    fragmento, literal = hallado
                    cita_corregida = dato.evidencia.cita
                    dato = dato.model_copy(update={"evidencia": dato.evidencia.model_copy(
                        update={"fragmento_id": fragmento.id, "cita": literal})})
        if fragmento is None:
            return None, motivo, None
        exige_valor = de_ia or definicion.cita_contiene_valor
        soportado = valor_en_cita(definicion.validador, dato.valor, dato.evidencia.cita) or (
            (not definicion.cita_contiene_valor or definicion.validador == "nit")
            and _junta_citada(dato.valor, dato.evidencia.cita)) or (
            cita_corregida is not None and valor_en_cita(definicion.validador, dato.valor, cita_corregida))
        if exige_valor and not soportado:
            return None, "valor_no_esta_en_cita", fragmento
        contradiccion = etiqueta_contradice(definicion.validador, dato.valor, dato.evidencia.cita)
        if contradiccion:
            return None, contradiccion, fragmento
        evidencia = Evidencia(fragmento_id=fragmento.id, documento_nombre=fragmento.documento_nombre,
                              pagina=fragmento.pagina, cita=dato.evidencia.cita)
        valor = dato.valor.strip()
        if dato.campo in CAMPOS_NOMBRE:
            valor = limpiar_nombre(valor) or valor
        elif definicion.validador == "genero":
            valor = genero_en_casilla(dato.evidencia.cita) or valor
        return DatoExtraido(campo=dato.campo, valor=valor, evidencia=evidencia,
                            metodo=dato.metodo, verificado=True), "", fragmento

    def _con_casilla_de_sexo(self, dato: DatoExtraido, sid: str) -> DatoExtraido:
        fragmento = self._kb.obtener_fragmento(dato.evidencia.fragmento_id, sid)
        if fragmento is None or fragmento.solicitud_id != sid:
            return dato
        casilla = casilla_de_sexo(fragmento.texto, dato.evidencia.cita)
        return dato.model_copy(update={"evidencia": dato.evidencia.model_copy(update={"cita": casilla})}) if casilla else dato

    def _valor_literal_de_la_cita(self, valor: str, cita: str, sid: str) -> tuple[Fragmento, str] | None:
        normal = normalizar_espacios(valor or "")
        cita_normal = normalizar_espacios(cita or "")
        posicion = cita_normal.lower().find(normal.lower())
        if len(normal.replace(" ", "")) < MIN_CITA_DATO or posicion < 0:
            return None
        restos = [r.strip(" ,;:-") for r in (cita_normal[:posicion], cita_normal[posicion + len(normal):])]
        textos = [normalizar_espacios(f.texto).lower() for f in self._kb.fragmentos(sid) if f.solicitud_id == sid]
        if any(r and not any(r.lower() in t for t in textos) for r in restos):
            return None
        for f in self._kb.fragmentos(sid):
            texto = normalizar_espacios(f.texto)
            i = texto.lower().find(normal.lower()) if f.solicitud_id == sid else -1
            if i >= 0:
                return f, texto[i:i + len(normal)]
        return None

    def _cita_con_errata_de_ocr(self, cita: str, sid: str) -> tuple[Fragmento, str] | None:
        normal = normalizar_espacios(cita or "")
        if len(normal.replace(" ", "")) < 2 * MIN_CITA_DATO:
            return None
        tope = min(3, len(normal) // 15)
        if tope < 1:
            return None
        palabras = normal.split(" ")
        for f in self._kb.fragmentos(sid):
            if f.solicitud_id != sid or not f.origen_texto or f.origen_texto == "nativo":
                continue
            texto = normalizar_espacios(f.texto).split(" ")
            for i in range(len(texto) - len(palabras) + 1):
                tramo = " ".join(texto[i:i + len(palabras)])
                if abs(len(tramo) - len(normal)) <= tope and _distancia(tramo.lower(), normal.lower(), tope) <= tope:
                    return f, tramo
        return None

    def _fragmento_que_contiene(self, cita: str, sid: str, minimo: int = MIN_CITA_DATO) -> Fragmento | None:
        normal = normalizar_espacios(cita or "")
        if len(normal.replace(" ", "")) < minimo:
            return None
        return next((f for f in self._kb.fragmentos(sid) if f.solicitud_id == sid
                     and normal in normalizar_espacios(f.texto)), None)

    def _fragmento_con_cita(self, ev: Evidencia, sid: str, minimo: int) -> tuple[Fragmento | None, str]:
        """La cita debe existir literalmente (normalizando espacios) en un fragmento de la MISMA solicitud."""
        fragmento = self._kb.obtener_fragmento(ev.fragmento_id, sid)
        if fragmento is None:
            return None, "fragmento_inexistente"
        if fragmento.solicitud_id != sid:
            log.warning("cita a fragmento de otra solicitud rechazada solicitud=%s", sid)
            return None, "fragmento_de_otra_solicitud"
        cita = normalizar_espacios(ev.cita)
        if len(cita.replace(" ", "")) < minimo:
            return None, "cita_corta"
        if cita not in normalizar_espacios(fragmento.texto):
            return None, "cita_inexistente"
        return fragmento, ""

    def _validar_clasificacion(self, s: SugerenciaIA, sid: str, acc: _Acumulado) -> SugerenciaIA:
        if s.tipo_gestion == TipoGestion.NO_DETERMINADO:
            acc.hallazgo("tipo_no_determinado", self._topes.no_determinado)
            return s
        if self._catalogo.tipo(s.tipo_gestion) is None:
            acc.rechazos += 1
            acc.hallazgo("tipo_fuera_de_catalogo", 0.0)
            return s
        if not self._catalogo.subtipo_valido(s.tipo_gestion, s.subtipo):
            acc.rechazos += 1
            acc.hallazgo("subtipo_invalido", self._topes.subtipo_invalido)
        evidencias, citas_validas = self._evidencias_validas(s, sid, acc)
        s = s.model_copy(update={"evidencias_clasificacion": evidencias})
        if not citas_validas:
            acc.hallazgo(OBS_SIN_EVIDENCIA_CLASIFICACION, self._topes.sin_evidencia_clasificacion)
            return s
        palabras = self._catalogo.palabras(s.tipo_gestion, s.subtipo)
        if not any(contar_palabras(plegar(c), palabras) for c in citas_validas):
            acc.hallazgo("clasificacion_sin_palabras_guia", self._topes.clasificacion_incoherente)
        return s

    def _evidencias_validas(self, s: SugerenciaIA, sid: str, acc: _Acumulado) -> tuple[list[Evidencia], list[str]]:
        validas: list[str] = []
        evidencias: list[Evidencia] = []
        inventadas: list[str] = []
        for ev in s.evidencias_clasificacion:
            fragmento, motivo = self._fragmento_con_cita(ev, sid, MIN_CITA_CLASIFICACION)
            if fragmento is None and (motivo == "cita_inexistente" or (
                    motivo == "fragmento_inexistente" and self._kb.obtener_fragmento(ev.fragmento_id) is None)):
                fragmento = self._fragmento_que_contiene(ev.cita, sid, MIN_CITA_CLASIFICACION)
                if fragmento is not None:
                    ev = ev.model_copy(update={"fragmento_id": fragmento.id, "documento_nombre": fragmento.documento_nombre,
                                               "pagina": fragmento.pagina})
            if fragmento is None:
                acc.rechazos += 1
                codigo = f"ia:{motivo}:clasificacion"
                if motivo in ("cita_inexistente", "fragmento_inexistente"):
                    inventadas.append(codigo)
                else:
                    acc.hallazgo(codigo, self._topes.cita_rechazada)
                self._marcar_sospechoso(self._kb.obtener_fragmento(ev.fragmento_id, sid), acc, sid)
                continue
            self._marcar_sospechoso(fragmento, acc)
            evidencias.append(ev)
            validas.append(ev.cita)
        # La frase que no existe se descarta y no se muestra; frena si ninguna otra respalda el trámite.
        for codigo in inventadas:
            acc.hallazgo(codigo, None if validas else self._topes.cita_rechazada)
        return evidencias, validas

    def _marcar_sospechoso(self, fragmento: Fragmento | None, acc: _Acumulado, sid: str | None = None) -> None:
        if fragmento is not None and fragmento.sospechoso and (sid is None or fragmento.solicitud_id == sid):
            acc.hallazgo(f"{OBS_CITA_SOSPECHOSA}:{fragmento.id}", self._topes.cita_sospechosa)

    def _requeridos(self, tipo: TipoGestion, campos: list[EstadoCampo], completa: bool, acc: _Acumulado) -> None:
        presentes = {c.campo for c in campos if c.valor}
        valores = {c.campo: c.valor for c in campos}
        requeridos = self._catalogo.requeridos(tipo)
        sin_numero = [c for c in requeridos if c not in presentes and self._sin_numero(c, valores)]
        faltantes = [c for c in requeridos if c not in presentes and c not in sin_numero]
        if "documento_afectado" in sin_numero and tipo == TipoGestion.MEDICINA_LABORAL:
            acc.hallazgo(OBS_AFECTADO_SIN_DOCUMENTO)
        for campo in faltantes:
            acc.pendiente(campo)
            acc.hallazgo(f"{OBS_REQUERIDO_PENDIENTE}:{campo}")
        if faltantes and not completa:
            acc.hallazgo(OBS_LECTURA_INCOMPLETA, self._topes.lectura_incompleta)

    def _sin_numero(self, campo: str, valores: dict[str, str | None]) -> bool:
        """Documento cuyo tipo declara que no hay número (p. ej. NG "Ninguno"): el número no se exige."""
        definicion = self._catalogo.campos[campo]
        campo_tipo = definicion.contexto.get("tipo_documento")
        tipo = valores.get(campo_tipo) if campo_tipo else None
        return definicion.validador == "documento" and bool(tipo) and not exige_numero(tipo)


def _junta_citada(valor: str, cita: str) -> bool:
    junta = junta_por_nombre(cita)
    return junta is not None and clave_nit(junta.nit) == clave_nit(valor)


def _clave(valor: str) -> str:
    tipo, numero = separar_tipo(valor)
    return clave_nit(numero) if tipo == NIT or "-" in numero else clave_documento(numero)


def _distancia(a: str, b: str, tope: int) -> int:
    """Distancia de edición entre `a` y `b`, cortada en `tope + 1` (banda diagonal)."""
    if abs(len(a) - len(b)) > tope:
        return tope + 1
    previa = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        actual = [i] + [tope + 1] * len(b)
        for j in range(max(1, i - tope), min(len(b), i + tope) + 1):
            actual[j] = min(previa[j] + 1, actual[j - 1] + 1, previa[j - 1] + (ca != b[j - 1]))
        if min(actual) > tope:
            return tope + 1
        previa = actual
    return previa[-1]
