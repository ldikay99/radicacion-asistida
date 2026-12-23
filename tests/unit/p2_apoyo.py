"""Apoyo de las pruebas de P2: base de conocimiento y auditoría en memoria, y solicitudes sintéticas."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from radicacion.adaptadores.conciliacion_local import ConciliacionSimulada
from radicacion.adaptadores.formulario_local import FormularioLocal
from radicacion.adaptadores.fuente_institucional_local import FuenteInstitucionalLocal
from radicacion.adaptadores.ia_simulada import IASimulada
from radicacion.adaptadores.sgdea_simulado import SGDEASimulado
from radicacion.campos.sgdea import clave_documento_conciliacion, documento_conciliacion
from radicacion.config import Config
from radicacion.parametros import Parametros, ParametrosFijos
from radicacion.dominio.modelos import (
    Anexo,
    Canal,
    Caso,
    DatoExtraido,
    EventoAuditoria,
    Evidencia,
    Fragmento,
    Solicitud,
    TipoDocumento,
    ahora,
)
from radicacion.app.job_p2 import CorridaP2
from radicacion.p2_analisis.conciliacion import Conciliador
from radicacion.p2_analisis.pipeline import ProyectoAnalisis
from radicacion.puertos import FiltroCaso, PendienteAnalisis
from radicacion.reglas.catalogo import cargar_catalogo
from radicacion.reglas.motor import MotorReglas
from radicacion.reglas.texto import plegar
from radicacion.seguridad import detectar_instrucciones_ocultas

CFG = Config()
CATALOGO = cargar_catalogo(CFG.dir_catalogos)
PEDIDOS_IA = 2
MOTOR = MotorReglas(CFG.dir_catalogos)


class KBMemoria:
    """Base de conocimiento falsa. `buscar` puntúa por palabras compartidas, siempre filtrado por solicitud."""

    def __init__(self) -> None:
        self.solicitudes: dict[str, Solicitud] = {}
        self.frags: dict[str, Fragmento] = {}
        self._datos: dict[str, list[DatoExtraido]] = {}
        self._completas: set[str] = set()
        self.casos: dict[str, Caso] = {}
        self.cola: dict[str, int] = {}
        self.fuga_en_busqueda: Fragmento | None = None
        self.sin_filtro = False

    def guardar_solicitud(self, solicitud: Solicitud) -> None:
        self.solicitudes[solicitud.id] = solicitud

    def obtener_solicitud(self, solicitud_id: str) -> Solicitud | None:
        return self.solicitudes.get(solicitud_id)

    def guardar_fragmentos(self, fragmentos: list[Fragmento]) -> None:
        for f in fragmentos:
            self.frags[f.id] = f

    def fragmentos(self, solicitud_id: str) -> list[Fragmento]:
        return [f for f in self.frags.values() if f.solicitud_id == solicitud_id]

    def obtener_fragmento(self, fragmento_id: str, solicitud_id: str | None = None) -> Fragmento | None:
        f = self.frags.get(fragmento_id)
        if f is None or (solicitud_id is not None and f.solicitud_id != solicitud_id and not self.sin_filtro):
            return None
        return f

    def buscar(self, solicitud_id: str, consulta: str, k: int = 8) -> list[Fragmento]:
        palabras = set(plegar(consulta).split())
        puntaje = lambda f: len(palabras & set(plegar(f.texto).split()))  # noqa: E731
        candidatos = [f for f in self.fragmentos(solicitud_id) if puntaje(f) > 0]
        resultado = sorted(candidatos, key=puntaje, reverse=True)[:k]
        return resultado + ([self.fuga_en_busqueda] if self.fuga_en_busqueda else [])

    def guardar_datos(self, solicitud_id: str, datos: list[DatoExtraido]) -> None:
        self._datos.setdefault(solicitud_id, []).extend(datos)

    def datos(self, solicitud_id: str) -> list[DatoExtraido]:
        return list(self._datos.get(solicitud_id, []))

    def lectura_completa(self, solicitud_id: str) -> bool:
        return solicitud_id in self._completas

    def marcar_lectura_completa(self, solicitud_id: str) -> None:
        self._completas.add(solicitud_id)

    def marcar_lista(self, solicitud_id: str) -> None:
        self.cola[solicitud_id] = self.cola.get(solicitud_id, 0) + 1

    marcar_lectura_nueva = marcar_lista

    def solicitudes_por_analizar(self, limite: int = 50) -> list[PendienteAnalisis]:
        return [PendienteAnalisis(s, v) for s, v in self.cola.items()
                if (c := self.casos.get(s)) is None or c.lectura_evaluada < v][:limite]

    def guardar_caso(self, caso: Caso) -> None:
        self.casos[caso.solicitud_id] = caso.model_copy(deep=True)

    def obtener_caso(self, solicitud_id: str) -> Caso | None:
        caso = self.casos.get(solicitud_id)
        return caso.model_copy(deep=True) if caso else None

    def actualizar_caso(self, caso: Caso, version_esperada: int) -> bool:
        previo = self.casos.get(caso.solicitud_id)
        if (previo.version if previo else 0) != version_esperada:
            return False
        self.guardar_caso(caso)
        return True

    def casos_por_estado(self, estados, limite: int = 100, *, filtro: FiltroCaso | None = None) -> list[Caso]:
        casos = [c.model_copy(deep=True) for c in self.casos.values() if c.estado in estados]
        if filtro == FiltroCaso.ADJUNTOS_PENDIENTES:
            casos = [c for c in casos if c.radicacion and c.radicacion.adjuntos_pendientes]
        elif filtro == FiltroCaso.FORMULARIO_SIN_ENVIAR:
            casos = [c for c in casos if c.formulario_enviado_en is None and c.proximo_envio_formulario is not None
                     and c.proximo_envio_formulario <= ahora()]
        return casos[:limite]

    def conciliaciones_pendientes_por_documento(self, documento: str, desde, hasta) -> list[str]:
        clave = clave_documento_conciliacion(documento)
        return sorted(c.solicitud_id for c in self.casos.values()
                      if c.conciliacion and c.conciliacion.estado == "pendiente"
                      and documento_conciliacion(c) == clave and (s := self.solicitudes.get(c.solicitud_id))
                      and desde <= s.recibido_en.date() <= hasta)

    def casos_por_conciliar(self, hasta, limite: int = 100) -> list[str]:
        pendientes = sorted((c.conciliacion.proxima_consulta, c.solicitud_id) for c in self.casos.values()
                            if c.conciliacion and c.conciliacion.estado == "pendiente"
                            and c.conciliacion.proxima_consulta and c.conciliacion.proxima_consulta <= hasta)
        return [sid for _, sid in pendientes][:limite]

    def solicitudes_por_radicado(self, numeros) -> dict[str, str]:
        asignados = {}
        for c in self.casos.values():
            numero = c.conciliacion.numero_radicado if c.conciliacion else None
            if numero is None and c.radicacion and c.radicacion.exitoso:
                numero = c.radicacion.numero_radicado
            if numero in numeros:
                asignados[numero] = c.solicitud_id
        return asignados


@dataclass
class AuditoriaMemoria:
    lista: list[EventoAuditoria] = field(default_factory=list)

    def registrar(self, evento: EventoAuditoria) -> None:
        self.lista.append(evento)

    def eventos(self, solicitud_id: str) -> list[EventoAuditoria]:
        return [e for e in self.lista if e.solicitud_id == solicitud_id]


def fragmento(sid: str, texto: str, fid: str | None = None, documento: str = "cuerpo", pagina: int | None = None,
              tipo_doc: TipoDocumento = TipoDocumento.CUERPO, orden: int = 0) -> Fragmento:
    extra = {"id": fid} if fid else {}
    return Fragmento(solicitud_id=sid, documento_id=documento, documento_nombre=documento, tipo_documento=tipo_doc,
                     pagina=pagina, orden=orden, texto=texto,
                     sospechoso=bool(detectar_instrucciones_ocultas(texto)), **extra)


def registrar(kb: KBMemoria, textos: list[str], sid: str | None = None, completa: bool = True,
              anexos: list[str] | None = None) -> str:
    """Registra una solicitud sintética con un fragmento por texto (el primero es el cuerpo)."""
    solicitud = Solicitud(canal=Canal.CORREO, asunto="Solicitud sintética", cuerpo=textos[0],
                          anexos=[Anexo(nombre=n, tipo_mime_real="application/pdf") for n in anexos or []],
                          **({"id": sid} if sid else {}))
    kb.guardar_solicitud(solicitud)
    frags = [fragmento(solicitud.id, t, documento="cuerpo" if i == 0 else f"anexo_{i}.pdf",
                       pagina=None if i == 0 else 1,
                       tipo_doc=TipoDocumento.CUERPO if i == 0 else TipoDocumento.ANEXO, orden=i)
             for i, t in enumerate(textos)]
    kb.guardar_fragmentos(frags)
    if completa:
        kb.marcar_lectura_completa(solicitud.id)
    kb.marcar_lista(solicitud.id)
    return solicitud.id


def dato_p1(kb: KBMemoria, sid: str, campo: str, valor: str, cita: str) -> DatoExtraido:
    """Dato extraído por reglas de P1 con cita al primer fragmento que la contiene."""
    f = next(x for x in kb.fragmentos(sid) if cita in x.texto)
    dato = DatoExtraido(campo=campo, valor=valor, metodo="regla", verificado=True,
                        evidencia=Evidencia(fragmento_id=f.id, documento_nombre=f.documento_nombre, cita=cita))
    kb.guardar_datos(sid, [dato])
    return dato


@dataclass
class Entorno:
    kb: KBMemoria
    ia: IASimulada
    sgdea: SGDEASimulado
    formulario: FormularioLocal
    auditoria: AuditoriaMemoria
    p2: ProyectoAnalisis
    conciliacion: ConciliacionSimulada
    conciliador: Conciliador
    cfg: Config

    def corrida(self) -> CorridaP2:
        return CorridaP2(self.p2, self.kb, self.conciliador, self.cfg)

    def otra_corrida(self) -> ProyectoAnalisis:
        """Otra corrida de P2 (otro proceso) sobre la misma base de conocimiento."""
        return ProyectoAnalisis(self.cfg, self.kb, self.ia, self.formulario, self.sgdea, FuenteInstitucionalLocal(),
                                self.auditoria, MOTOR, CATALOGO, parametros=self.p2.parametros)


def entorno(tmp: Path, modo: str = "normal", umbral: float = 0.9, respuesta_fija: str | None = None, *,
            leer_radicado_final: bool = False, habilitada: bool = True, **cfg) -> Entorno:
    kb = KBMemoria()
    ia = IASimulada(CATALOGO, modo=modo, respuesta_fija=respuesta_fija)
    sgdea = SGDEASimulado()
    formulario = FormularioLocal(tmp)
    auditoria = AuditoriaMemoria()
    config = Config(**cfg)
    parametros = Parametros(ParametrosFijos(), defectos={"umbral_confianza": umbral})
    p2 = ProyectoAnalisis(config, kb, ia, formulario, sgdea, FuenteInstitucionalLocal(), auditoria, MOTOR, CATALOGO,
                          parametros=parametros, leer_radicado_final=leer_radicado_final)
    conciliacion = ConciliacionSimulada(habilitada=habilitada)
    conciliador = Conciliador(kb, conciliacion, p2.casos, auditoria, parametros, config)
    return Entorno(kb, ia, sgdea, formulario, auditoria, p2, conciliacion, conciliador, config)


TEXTO_ML_SIN_CORREO = (
    "Asunto: controversia contra el dictamen de calificación\n"
    "Presento controversia y apelación frente al dictamen de la junta regional de calificación.\n"
    "Afectada Laura Sintética Uno, con cédula 1012345678, siniestro 501234563.\n"
    "Empresa remitente Empresa Sintética A S.A.S., NIT 860.069.804-2, medicina laboral."
)
TEXTO_ML_CONTROVERSIA = TEXTO_ML_SIN_CORREO + " Correo notificaciones@empresa-sintetica-a.example"
TEXTO_TUTELA = (
    "Juzgado Tercero Laboral. Acción de tutela, afectada Marta Sintética Dos, accionante con cédula 52123456 contra la "
    "aseguradora accionado.\n"
    "Radicado 11001310500320250012300. Se ordena auto admisorio por vulneración de derecho fundamental."
)
TEXTO_PQRD = (
    "Derecho de petición: presento queja y reclamo por inconformidad con la atención.\n"
    "Mi nombre es Pedro Sintético Tres, documento de identidad 80999888. Solicito información sobre mi reclamo."
)
