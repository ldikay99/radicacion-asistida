"""Fuente institucional sobre SGDEA: personas (con sus siniestros) y empresas por NIT."""
from __future__ import annotations

import logging
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable

from radicacion.adaptadores.sgdea_cliente import ClienteSGDEA, ErrorSGDEA, json_respuesta, lista_registros, primero
from radicacion.campos import clave_documento, clave_nit, normalizar_tipo, separar_tipo
from radicacion.campos.divipola import divipola_de_id_sgdea, pais_de_codigo_sgdea
from radicacion.campos.documentos import validar_documento
from radicacion.campos.sgdea import sigla_personas, tipo_documento_personas
from radicacion.campos.validadores import genero_informado, validar_valor_catalogo
from radicacion.p2_analisis.fuentes import (
    EmpresaInstitucional,
    HistorialCorreos,
    PersonaInstitucional,
    SiniestroInstitucional,
    UsoContacto,
    UsoCorreo,
)
from radicacion.transversal.resiliencia import CortaCircuitos

log = logging.getLogger(__name__)

_NOMBRES = ("nombre1", "nombre2", "apellido1", "apellido2")
_NO_ENCONTRADO = (204, 400, 404)
_IDS_UBICACION = {"pais": ("idPais", "id"), "departamento": ("idDepartamento", "id"),
                  "municipio": ("idMunicipio", "id")}
_NOMBRES_UBICACION = ("nombre", "descripcion")


class FuenteInstitucionalSGDEA:
    def __init__(self, cliente: ClienteSGDEA, circuito: CortaCircuitos | None = None,
                 catalogo_genero: str | None = None, ttl_cache_s: float = 300.0, max_cache: int = 256,
                 reloj: Callable[[], float] = time.monotonic, historial: HistorialCorreos | None = None) -> None:
        self._cliente = cliente
        self._historial = historial
        self._circuito = circuito or CortaCircuitos(nombre="sgdea_fuente", excepciones=(ErrorSGDEA,))
        self._catalogo_genero = catalogo_genero or cliente.catalogo.personas.catalogo_genero
        self._alternativas = cliente.catalogo.personas.alternativas
        self._ttl = ttl_cache_s
        self._max_cache = max_cache
        self._reloj = reloj
        self._cache: OrderedDict[str, tuple[float, list[tuple[str, dict]]]] = OrderedDict()
        self._candado = threading.Lock()

    def personas(self, documento: str, tipo: str | None = None) -> list[PersonaInstitucional]:
        return [p for sigla, r in self._registros(documento, tipo) if (p := self._persona(r, sigla))]

    def siniestros(self, documento: str, tipo: str | None = None) -> list[SiniestroInstitucional]:
        vistos: dict[str, SiniestroInstitucional] = {}
        for _, registro in self._registros(documento, tipo):
            afectado = primero(registro, ("numeroDocumento",)) or ""
            for s in registro.get("siniestros") or []:
                numero = primero(s, ("idSiniestro", "numeroSiniestro"))
                if numero and numero not in vistos:
                    evento = primero(s, ("tipoEvento", "tipoSiniestro"))
                    resultado = validar_valor_catalogo("tipo_evento", evento) if evento else None
                    vistos[numero] = SiniestroInstitucional(
                        numero=numero, documento_afectado=afectado, estado=primero(s, ("estado",)),
                        tipo_evento=resultado.normalizado if resultado and resultado.valido else None)
        return list(vistos.values())

    def empresas_registradas(self) -> list[EmpresaInstitucional]:
        """Registro completo de juntas, EPS y ARL, si la ruta del listado está configurada (`empresas_listado`)."""
        ruta = self._cliente.catalogo.rutas.empresas_listado
        if not ruta:
            return []
        en_cache = self._leer_cache("empresas_registradas")
        if en_cache is None:
            respuesta = self._circuito.llamar(self._cliente.solicitar, "GET", self._cliente.url("empresas", ruta),
                                              operacion="empresas_listado")
            if respuesta.status_code in _NO_ENCONTRADO:
                en_cache = []
            elif respuesta.status_code != 200:
                raise ErrorSGDEA("empresas_listado", respuesta.status_code)
            else:
                en_cache = [("", r) for r in lista_registros(json_respuesta(respuesta, "empresas_listado"))]
            self._guardar_cache("empresas_registradas", en_cache)
        return [e for _, r in en_cache if (e := _empresa(r))]

    def empresa(self, nit: str) -> EmpresaInstitucional | None:
        base = clave_nit(nit)
        if not base:
            return None
        registros = self._leer_cache(f"empresa|{base}")
        if registros is None:
            ruta = self._cliente.catalogo.rutas.empresas
            respuesta = self._circuito.llamar(self._cliente.solicitar, "GET",
                                              self._cliente.url("empresas", ruta, nit=base), operacion="empresas")
            if respuesta.status_code in _NO_ENCONTRADO:
                registros = []
            elif respuesta.status_code != 200:
                raise ErrorSGDEA("empresas", respuesta.status_code)
            else:
                registros = [("", r) for r in lista_registros(json_respuesta(respuesta, "empresas"))]
            self._guardar_cache(f"empresa|{base}", registros)
        for _, r in registros:
            encontrado = primero(r, ("numeroDocumento", "nit"))
            if encontrado and clave_nit(encontrado) == base:
                empresa = _empresa(r)
                correos = self._correos_de(base) if empresa else ()
                return empresa.model_copy(update={"correos_radicados": correos}) if correos else empresa
        return None

    # La historia solo afina el correo y la identificación: si la réplica falla, se decide como sin ella.
    def _correos_de(self, nit: str) -> tuple[UsoCorreo, ...]:
        if self._historial is None:
            return ()
        try:
            return self._historial.correos_de(nit)
        except Exception as error:  # noqa: BLE001
            log.warning("historial de correos no disponible operacion=correos_de error=%s", type(error).__name__)
            return ()

    def contacto_radicado(self, nit: str) -> tuple[UsoContacto, ...]:
        if self._historial is None:
            return ()
        try:
            return self._historial.contacto_de(nit)
        except Exception as error:  # noqa: BLE001
            log.warning("historial de contacto no disponible operacion=contacto_de error=%s", type(error).__name__)
            return ()

    def entidades_del_correo(self, correo: str) -> tuple[tuple[str, int], ...]:
        if self._historial is None:
            return ()
        try:
            return self._historial.entidades_del_correo(correo)
        except Exception as error:  # noqa: BLE001
            log.warning("historial de correos no disponible operacion=entidades_del_correo error=%s",
                        type(error).__name__)
            return ()

    def _registros(self, documento: str, tipo: str | None) -> list[tuple[str, dict]]:
        prefijo, numero = separar_tipo(documento or "")
        tipo = normalizar_tipo(tipo) or prefijo
        clave = clave_documento(numero)
        if not clave:
            return []
        llave = f"{tipo or ''}|{clave}"
        en_cache = self._leer_cache(llave)
        if en_cache is not None:
            return en_cache
        limpio = re.sub(r"[^0-9A-Za-z]", "", numero).upper()
        variantes = list(dict.fromkeys([limpio, clave]))
        encontrados: list[tuple[str, dict]] = []
        for sigla in self._siglas(tipo, limpio):
            for variante in variantes:
                encontrados = [(sigla, r) for r in self._consultar(sigla, variante)
                               if clave_documento(primero(r, ("numeroDocumento",)) or "") == clave]
                if encontrados:
                    break
            if encontrados:
                break
        self._guardar_cache(llave, encontrados)
        return encontrados

    def _siglas(self, tipo: str | None, numero: str) -> list[str]:
        principal = sigla_personas(tipo)
        if principal and validar_documento(numero, tipo).valido:
            return [principal]
        alternas = [sigla_personas(t) for t in self._alternativas
                    if t != tipo and validar_documento(numero, t).utilizable]
        return list(dict.fromkeys(s for s in [principal, *alternas] if s))

    def _consultar(self, sigla: str, numero: str) -> list[dict]:
        ruta = self._cliente.catalogo.rutas.personas
        respuesta = self._circuito.llamar(self._cliente.solicitar, "GET", self._cliente.url("personas", ruta),
                                          operacion="personas",
                                          params={"tipoDocumento": sigla, "numeroDocumento": numero})
        if respuesta.status_code in _NO_ENCONTRADO:
            return []
        if respuesta.status_code != 200:
            raise ErrorSGDEA("personas", respuesta.status_code)
        return lista_registros(json_respuesta(respuesta, "personas"))

    def _persona(self, r: dict, sigla: str) -> PersonaInstitucional | None:
        documento = primero(r, ("numeroDocumento",))
        if not documento:
            return None
        nombre = primero(r, ("nombreCompleto",)) or " ".join(filter(None, (primero(r, (k,)) for k in _NOMBRES)))
        genero = primero(r, ("genero", "generoId", "sexo"))
        genero = genero if genero_informado(genero, self._catalogo_genero) else None
        return PersonaInstitucional(
            documento=documento, tipo_documento=tipo_documento_personas(primero(r, ("tipoDocumento",)))
            or normalizar_tipo(sigla),
            nombre=nombre or None, genero=genero, catalogo_genero=self._catalogo_genero if genero else None,
            fecha_nacimiento=primero(r, ("fechaNacimiento",)),
            correo=primero(r, ("email", "correoElectronico", "correo")), telefono=primero(r, ("telefono", "celular")),
            direccion=primero(r, ("direccion",)), **_ubicacion(r))

    def _leer_cache(self, clave: str) -> list[tuple[str, dict]] | None:
        with self._candado:
            entrada = self._cache.get(clave)
            if entrada is None or entrada[0] < self._reloj():
                self._cache.pop(clave, None)
                return None
            self._cache.move_to_end(clave)
            return entrada[1]

    def _guardar_cache(self, clave: str, registros: list[tuple[str, dict]]) -> None:
        with self._candado:
            self._cache[clave] = (self._reloj() + self._ttl, registros)
            self._cache.move_to_end(clave)
            while len(self._cache) > self._max_cache:
                self._cache.popitem(last=False)


def _empresa(r: dict) -> EmpresaInstitucional | None:
    nit = primero(r, ("numeroDocumento", "nit"))
    if not nit:
        return None
    return EmpresaInstitucional(
        nit=nit, razon_social=primero(r, ("razonSocial", "nombre", "nombreRemitente")),
        correo=primero(r, ("correo", "email", "correoElectronico")), telefono=primero(r, ("telefono",)),
        direccion=primero(r, ("direccion", "direccionRemitente")), **_ubicacion(r))


def _ubicacion(r: dict) -> dict[str, str | None]:
    """País, departamento y municipio en DIVIPOLA."""
    salida: dict[str, str | None] = {}
    for nivel, claves in _IDS_UBICACION.items():
        valor = r.get(nivel)
        identificador = primero(valor, claves) if isinstance(valor, dict) else primero(r, (nivel,))
        traducido = None
        if identificador and identificador.isdigit():
            numero = int(identificador)
            traducido = pais_de_codigo_sgdea(numero) if nivel == "pais" else divipola_de_id_sgdea(nivel, numero)
        elif identificador:
            traducido = identificador
        if traducido is None and isinstance(valor, dict):
            traducido = primero(valor, _NOMBRES_UBICACION)
        salida[nivel] = traducido
    return salida
