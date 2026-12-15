"""Verificación externa de identidad: registros públicos de personas (tipo y número) y de empresas (NIT)."""
from __future__ import annotations

import hashlib
import hmac
import logging
import threading
from collections.abc import Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import timedelta

from radicacion.campos import clave_documento, clave_nit
from radicacion.campos.documentos import NIT, validar_documento
from radicacion.dominio.modelos import ahora
from radicacion.puertos import (
    CacheVerificaciones,
    EmpresaVerificada,
    PersonaVerificada,
    ResultadoVerificacion,
    VerificadorEmpresas,
    VerificadorPersonas,
)
from radicacion.transversal import avance

log = logging.getLogger(__name__)

LARGO_MINIMO_LLAVE = 32
PERSONA = "persona"
EMPRESA = "empresa"
CONSULTA = "consulta"
CACHE = "cache"

Registro = PersonaVerificada | EmpresaVerificada


@dataclass(frozen=True)
class PedidoPersona:
    numero: str
    tipo: str | None = None


@dataclass(frozen=True)
class PedidoEmpresa:
    nit: str


Pedido = PedidoPersona | PedidoEmpresa


@dataclass(frozen=True)
class Respuesta:
    registro: Registro
    origen: str


@dataclass(frozen=True)
class _Unidad:
    """Una consulta a un registro: clase, tipo (código interno; NIT en empresas) y número normalizado."""
    clase: str
    tipo: str
    numero: str


@dataclass
class _Plan:
    """Consultas de un pedido en orden; `alternativas` se lanzan solo si la principal no está registrada."""
    principal: _Unidad | None
    alternativas: list[_Unidad] = field(default_factory=list)


class VerificacionExterna:
    """Consulta los registros públicos de las personas y empresas de un caso."""

    def __init__(self, personas: VerificadorPersonas, empresas: VerificadorEmpresas, cache: CacheVerificaciones,
                 llave: bytes, *, cuando: Sequence[str], tipos_alternativos: Sequence[str] = (),
                 concurrencia: int = 4, vigencia_dias: int = 30) -> None:
        if len(llave) < LARGO_MINIMO_LLAVE:
            raise ValueError("la llave de la huella debe tener al menos 32 bytes")
        self.cuando = frozenset(cuando)
        self._personas = personas
        self._empresas = empresas
        self._cache = cache
        self._llave = llave
        self._alternativos = tuple(tipos_alternativos)
        self._concurrencia = max(concurrencia, 1)
        self._vigencia = timedelta(days=vigencia_dias)
        self._candado = threading.Lock()
        self._por_guardar: dict[str, dict] = {}
        self._hilos: ThreadPoolExecutor | None = None

    def verificar(self, pedidos: Mapping[str, Pedido]) -> dict[str, Respuesta]:
        """Respuesta por clave del pedido (p. ej. el rol). Nunca lanza: cualquier falla es `no_disponible`."""
        planes = {clave: self._plan(pedido) for clave, pedido in pedidos.items()}
        unidades = {u for p in planes.values() for u in ([p.principal] if p.principal else []) + p.alternativas}
        if not unidades:
            return {clave: _no_disponible(pedido, CONSULTA) for clave, pedido in pedidos.items()}
        en_cache = self._leer_cache(unidades)
        resueltas: dict[_Unidad, Respuesta] = {}
        en_curso: dict[Future, _Unidad] = {}

        def lanzar(unidad: _Unidad) -> None:
            if unidad in resueltas or unidad in en_curso.values():
                return
            if unidad in en_cache:
                resueltas[unidad] = Respuesta(en_cache[unidad], CACHE)
            else:
                en_curso[self._pool().submit(avance.enlazar(self._consultar), unidad)] = unidad

        def siguientes() -> None:
            for plan in planes.values():
                principal = resueltas.get(plan.principal) if plan.principal else None
                if principal and principal.registro.resultado == ResultadoVerificacion.NO_REGISTRADA:
                    for alternativa in plan.alternativas:
                        lanzar(alternativa)

        for plan in planes.values():
            if plan.principal:
                lanzar(plan.principal)
        siguientes()
        while en_curso:
            hechas, _ = wait(list(en_curso), return_when=FIRST_COMPLETED)
            for futuro in hechas:
                unidad = en_curso.pop(futuro)
                resueltas[unidad] = Respuesta(futuro.result(), CONSULTA)
            siguientes()
        self._guardar_cache()
        return {clave: self._respuesta(planes[clave], pedido, resueltas) for clave, pedido in pedidos.items()}

    def _plan(self, pedido: Pedido) -> _Plan:
        if isinstance(pedido, PedidoEmpresa):
            nit = clave_nit(pedido.nit)
            return _Plan(_Unidad(EMPRESA, NIT, nit) if nit else None)
        numero = clave_documento(pedido.numero)
        if not numero:
            return _Plan(None)
        tipos = [t for t in dict.fromkeys([pedido.tipo or "", *self._alternativos])
                 if t and t != NIT and self._personas.admite(t)
                 and (t == pedido.tipo or validar_documento(numero, t).utilizable)]
        unidades = [_Unidad(PERSONA, t, numero) for t in tipos]
        return _Plan(unidades[0], unidades[1:]) if unidades else _Plan(None)

    @staticmethod
    def _respuesta(plan: _Plan, pedido: Pedido, resueltas: Mapping[_Unidad, Respuesta]) -> Respuesta:
        principal = resueltas.get(plan.principal) if plan.principal else None
        if principal is None:
            return _no_disponible(pedido, CONSULTA)
        if principal.registro.resultado != ResultadoVerificacion.NO_REGISTRADA:
            return principal
        alternativas = [resueltas.get(a) for a in plan.alternativas]
        for respuesta in alternativas:
            if respuesta and respuesta.registro.resultado == ResultadoVerificacion.REGISTRADA:
                return respuesta
        for respuesta in alternativas:
            if respuesta is None or respuesta.registro.resultado == ResultadoVerificacion.NO_DISPONIBLE:
                return respuesta or _no_disponible(pedido, CONSULTA)
        return principal

    def _consultar(self, unidad: _Unidad) -> Registro:
        avance.emitir("consulta", clase=unidad.clase)
        try:
            if unidad.clase == EMPRESA:
                registro: Registro = self._empresas.consultar(unidad.numero)
            else:
                registro = self._personas.consultar(unidad.tipo, unidad.numero)
        except Exception as error:  # noqa: BLE001 - el puerto no debe lanzar; si lo hace, el caso sigue como hoy
            log.warning("verificacion falla inesperada clase=%s error=%s", unidad.clase, type(error).__name__)
            return _registro(unidad.clase, ResultadoVerificacion.NO_DISPONIBLE)
        if _definitivo(registro):
            with self._candado:
                self._por_guardar[self._huella(unidad)] = _a_cache(registro)
        log.info("verificacion clase=%s tipo=%s resultado=%s fuente=%s", unidad.clase, unidad.tipo,
                 registro.resultado.value, registro.fuente)
        return registro

    def _pool(self) -> ThreadPoolExecutor:
        with self._candado:
            if self._hilos is None:
                self._hilos = ThreadPoolExecutor(self._concurrencia, thread_name_prefix="verificacion")
            return self._hilos

    def _huella(self, unidad: _Unidad) -> str:
        mensaje = f"{unidad.clase}|{unidad.tipo}|{unidad.numero}".encode()
        return hmac.new(self._llave, mensaje, hashlib.sha256).hexdigest()

    def _leer_cache(self, unidades: set[_Unidad]) -> dict[_Unidad, Registro]:
        huellas = {self._huella(u): u for u in unidades}
        try:
            filas = self._cache.leer_verificaciones(list(huellas), ahora() - self._vigencia)
        except Exception as error:  # noqa: BLE001 - sin caché se consulta el registro
            log.warning("verificacion cache no disponible error=%s", type(error).__name__)
            return {}
        salida: dict[_Unidad, Registro] = {}
        for huella, datos in filas.items():
            unidad = huellas.get(huella)
            registro = _de_cache(unidad.clase, datos) if unidad else None
            if registro is not None:
                salida[unidad] = registro
        return salida

    def _guardar_cache(self) -> None:
        with self._candado:
            registros, self._por_guardar = self._por_guardar, {}
        if not registros:
            return
        try:
            self._cache.guardar_verificaciones(registros)
        except Exception as error:  # noqa: BLE001 - la caché es una optimización: su falla no afecta el caso
            log.warning("verificacion cache sin guardar error=%s", type(error).__name__)


def _registro(clase: str, resultado: ResultadoVerificacion) -> Registro:
    return EmpresaVerificada(resultado) if clase == EMPRESA else PersonaVerificada(resultado)


def _no_disponible(pedido: Pedido, origen: str) -> Respuesta:
    return Respuesta(_registro(EMPRESA if isinstance(pedido, PedidoEmpresa) else PERSONA,
                               ResultadoVerificacion.NO_DISPONIBLE), origen)


def _definitivo(registro: Registro) -> bool:
    """Lo que se guarda en caché: registrada con nombre o razón social, o no registrada."""
    if registro.resultado == ResultadoVerificacion.NO_DISPONIBLE:
        return False
    return not (isinstance(registro, PersonaVerificada) and registro.resultado == ResultadoVerificacion.REGISTRADA
                and not registro.nombre)


def _a_cache(registro: Registro) -> dict:
    if isinstance(registro, EmpresaVerificada):
        return {"resultado": registro.resultado.value, "razon_social": registro.razon_social,
                "estado": registro.estado, "fuente": registro.fuente}
    return {"resultado": registro.resultado.value, "tipo": registro.tipo, "nombres": registro.nombres,
            "apellidos": registro.apellidos, "fuente": registro.fuente}


def _de_cache(clase: str, datos: Mapping) -> Registro | None:
    try:
        resultado = ResultadoVerificacion(datos.get("resultado"))
    except ValueError:
        return None
    if resultado == ResultadoVerificacion.NO_DISPONIBLE:
        return None
    if clase == EMPRESA:
        return EmpresaVerificada(resultado, razon_social=datos.get("razon_social"), estado=datos.get("estado"),
                                 fuente=datos.get("fuente"))
    return PersonaVerificada(resultado, tipo=datos.get("tipo"), nombres=datos.get("nombres"),
                             apellidos=datos.get("apellidos"), fuente=datos.get("fuente"))
