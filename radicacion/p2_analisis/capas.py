from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import date
from functools import lru_cache
from typing import TypeVar

from radicacion.campos import (
    REVISION,
    Resultado,
    clave_documento,
    clave_nit,
    normalizar_tipo,
    separar_tipo,
    tipo_en_cita,
    validar,
    valor_en_cita,
)
from radicacion.campos.contacto import (
    REVISIONES_DE_FORMA,
    _VARIOS as _VARIOS_TELEFONOS,
    completar_indicativo,
    es_dominio_publico,
    misma_raiz,
    mismo_dominio,
    mismo_telefono,
)
from radicacion.campos.documentos import NIT, clase_nit
from radicacion.campos.esquema import (
    CANAL,
    CLASIFICACION,
    DERIVADO,
    DOCUMENTO,
    FORMULARIO,
    INSTITUCIONAL,
    PRELLENADO,
    REGISTRO_PUBLICO,
    Esquema,
)
from radicacion.campos.nombres_de_pila import genero_por_nombre
from radicacion.campos.personas import (
    CAMPOS_NOMBRE,
    CERCANO,
    DISTINTO,
    FINAL_PERDIDO,
    IGUAL,
    OTRA_ESCRITURA,
    PARCIAL,
    TIPOS_EMPRESA,
    a_una_edicion,
    contrastar_nombres,
    limpiar_nombre,
    es_razon_social,
    mismo_nombre_incompleto,
    nombre_abreviado_de,
    nombres_compatibles,
    razon_social_corta_de,
    variacion_de_nombre,
)
from radicacion.campos.validadores import valores_catalogo
from radicacion.dominio.modelos import (
    DatoExtraido,
    EstadoCampo,
    Evidencia,
    Fragmento,
    SugerenciaIA,
    TipoDocumento,
    TipoFragmento,
    TipoGestion,
    ValidacionCampo,
)
from radicacion.p1_recepcion.extraccion import Junta, cargar_juntas
from radicacion.p2_analisis.fuentes import (
    Contacto,
    EmpresaInstitucional,
    FuenteInstitucional,
    PersonaInstitucional,
    SiniestroInstitucional,
    UsoCorreo,
)
from radicacion.p2_analisis.evento import (
    COMUN,
    ENFERMEDAD,
    LABORAL,
    clase_de_cita,
    enfermedad_comun_en_textos,
    evento_en_textos,
)
from radicacion.p2_analisis.genero import TRATO, genero_en_textos
from radicacion.p2_analisis.lugares import lugar_junto, municipios_de
from radicacion.p2_analisis.repeticiones import Repeticiones, documentos, posiciones_de_direccion
from radicacion.p2_analisis.verificacion import PedidoEmpresa, PedidoPersona, Respuesta, VerificacionExterna
from radicacion.puertos import (
    CANCELADA_POR_MUERTE,
    EMPRESA_ACTIVA,
    NO_VIGENTE,
    EmpresaVerificada,
    PersonaVerificada,
    ResultadoVerificacion,
)
from radicacion.texto import colapsar_espacios, plegar, solo_digitos

log = logging.getLogger(__name__)

FRAGMENTO_INSTITUCIONAL = "fuente_institucional"
FRAGMENTO_CANAL = "canal"
FRAGMENTO_DERIVADO = "derivado"
FRAGMENTO_CLASIFICACION = "clasificacion"
FRAGMENTO_REGISTRO_PUBLICO = "registro_publico"
_NOMBRES_EVIDENCIA = {FRAGMENTO_INSTITUCIONAL: "Fuente institucional", FRAGMENTO_CANAL: "Canal de recepción",
                      FRAGMENTO_DERIVADO: "Derivado de otros campos", FRAGMENTO_CLASIFICACION: "Clasificación",
                      FRAGMENTO_REGISTRO_PUBLICO: "Registro público"}
_IDENTIDAD = {"documento", "nit", "tipo_documento", "siniestro", "radicado", "radicado_judicial", "fecha", "si_no",
              "tipo_evento", "tipo_remitente"}
_NOMBRES = {"nombre_persona", "nombre_o_razon_social"}
_CONTACTO = ("pais", "departamento", "municipio", "direccion", "correo", "telefono")
_CONTACTO_DEL_TEXTO = ("telefono", "correo")
_CONTACTO_QUE_CAMBIA = frozenset({"municipio", "direccion", "correo", "telefono"})
_AVISOS = frozenset({"evento_sin_siniestro_confirmado"})
PRELLENADO_DISTINTO = "prellenado_distinto_del_documento"
_DOCUMENTOS_COLOMBIANOS = frozenset({"CC", "TI", "RC", "CE", "PE", "PT"})
_ROLES = ("afectado", "remitente")
_RADICADOS_PARA_COSTUMBRE = 5
_COSTUMBRE_FIRME = 0.8
CONTACTO_SIN_CONFIRMAR = "contacto_de_entidad_no_confirmada"
_MINIMO_DEL_BUZON, _PROPORCION_DEL_BUZON = 5, 0.9
BUZON_SIN_VINCULO = "buzon_sin_vinculo_con_la_entidad"
DOMINIO_PARECIDO = "dominio_parecido_al_de_la_entidad"
CORREO_NO_REGISTRADO = "correo_distinto_del_registrado"
_COPIADO_DEL_AFECTADO = "copiado_del_afectado"
GENERO_CONTRADICTORIO = "genero_contradictorio"
_GENERO_POR_NOMBRE = "genero_por_el_nombre"
EVENTO_CONTRADICTORIO = "evento_contradictorio"
EVENTO_DE_ORIGEN_COMUN = "evento_de_origen_comun"
EVENTO_POR_DIAGNOSTICO = "evento_por_el_diagnostico"
EVENTO_SOLO_MENCIONADO = "evento_solo_mencionado"
_VARIOS_TIPOS = "siniestro_con_varios_tipos_de_evento"
_EN_DOS_LINEAS = "nombre_en_dos_lineas"
# Registrado igual para el mismo documento: la lectura borrosa o el largo del número ya no lo ponen en duda.
_RESUELTA_AL_CONFIRMAR = {"nombre_afectado": "lectura_dudosa", "numero_siniestro": "formato_no_confirmado"}
_ROLES_DE_TERCERO = frozenset({"apoderado", "familiar"})
_LECTURA_SENSIBLE = frozenset({"documento", "nit", "siniestro", "radicado", "radicado_judicial", "fecha"})
_ADVERTENCIA_NOMBRE = {CERCANO: "nombre_difiere_institucional", PARCIAL: "nombre_incompleto_institucional",
                       DISTINTO: "nombre_no_coincide_institucional"}
_ADVERTENCIA_NOMBRE_REGISTRO = {CERCANO: "nombre_difiere_registro_publico",
                                PARCIAL: "nombre_incompleto_registro_publico",
                                DISTINTO: "nombre_no_coincide_registro_publico"}
FUENTES_VERIFICADAS = frozenset({FORMULARIO, CANAL, INSTITUCIONAL, DOCUMENTO, DERIVADO, REGISTRO_PUBLICO})
_CRITICOS_LECTURA = frozenset({"documento", "siniestro", "fecha"})
_ETIQUETA_AFECTADO = re.compile(r"afectad[oa]|trabajador|calificad[oa]|paciente|afiliad[oa]|accionante|"
                                r"peticionari[oa]", re.IGNORECASE)
_RE_JUNTA = re.compile(r"junta\s+(?:regional|de\s+calificaci[oó]n)", re.IGNORECASE)
_ES_JUNTA = re.compile(r"\b(?:junta|jrci|jnci)\b", re.IGNORECASE)
_CORREO_EN_TEXTO = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,}")
_RANGO_FORMULARIO, _RANGO_MENSAJE, _RANGO_CITADO, _RANGO_ANEXO, _SIN_RANGO = 0, 1, 1.5, 2, 3
_MAX_CONSULTAS_OTRAS_PERSONAS = 4


def _en_orden_del_registro(nombre: str, referencia: str) -> str | None:
    propias = [(plegar(p), p) for p in colapsar_espacios(nombre).split()]
    destino = [plegar(p) for p in colapsar_espacios(referencia).split()]
    if sorted(c for c, _ in propias) != sorted(destino):
        return None
    salida = []
    for clave in destino:
        indice = next(i for i, (c, _) in enumerate(propias) if c == clave)
        salida.append(propias.pop(indice)[1])
    return " ".join(salida)


def _correo_abreviado(correo: str, palabras: list[str]) -> bool:
    """La parte local armada con el comienzo de las palabras del nombre, en orden, con algo más que el primer nombre:
    'lasintep' de Laura Andrea Sintética Prueba."""
    local = re.sub(r"[^a-z]", "", plegar(correo.partition("@")[0]))

    @lru_cache(maxsize=None)
    def armar(i: int, j: int) -> tuple[int, int] | None:
        if i == len(local):
            return 0, 0
        mejor = None
        for k in range(j, len(palabras)):
            p = palabras[k]
            for n in range(min(len(p), len(local) - i), 0, -1):
                if local[i:i + n] == p[:n] and (resto := armar(i + n, k + 1)):
                    usado = (resto[0] + 1, max(resto[1], n if k else 0))
                    mejor = max(mejor or usado, usado)
        return mejor

    hallado = bool(local) and armar(0, 0)
    return bool(hallado) and hallado[0] >= 2 and hallado[1] >= 4


def _palabras_en_correo(correo: str, palabras: list[str]) -> int:
    local = plegar(correo.partition("@")[0])
    return sum(1 for p in set(palabras) if p in local)


def _misma_direccion(a: str, b: str) -> bool:
    if colapsar_espacios(plegar(a)) == colapsar_espacios(plegar(b)):
        return True
    corta, larga = sorted((re.findall(r"\d+", a), re.findall(r"\d+", b)), key=len)
    return len(corta) >= 3 and larga[:len(corta)] == corta


def _nombre_en_correo(correo: str, palabras: list[str]) -> bool:
    largas = [p for p in palabras if len(p) >= 4]
    return bool(palabras) and (_palabras_en_correo(correo, largas) >= 2 or _correo_abreviado(correo, palabras))


def _otros_en_la_cita(dato: str, validador: str, valor: str, cita: str) -> list[str]:
    cifras = solo_digitos(valor)[-7:]
    linea = next((x for x in cita.splitlines() if (valor.lower() in x.lower() if dato == "correo"
                                                     else cifras and cifras in solo_digitos(x))), None)
    if linea is None:
        return []
    if dato == "correo":
        candidatos = [m.group(0).strip(".") for m in _CORREO_EN_TEXTO.finditer(linea)]
    else:
        candidatos = [p for p in _VARIOS_TELEFONOS.split(linea) if len(solo_digitos(p)) >= 7]
    validos = (validar(validador, c) for c in candidatos)
    return list(dict.fromkeys(r.normalizado for r in validos if r.utilizable and r.normalizado))


def _mismo_contacto(dato: str, a: str, b: str) -> bool:
    if dato == "telefono":
        return a.endswith(b) or b.endswith(a) or mismo_telefono(a, b)
    if dato == "direccion":
        return _misma_direccion(a, b)
    return a.strip().lower() == b.strip().lower()


_NOMBRE_Y_CORREO = re.compile(r"(?P<nombre>[^\W\d_][^<>;,:\n|\[\]]{3,80}?)\s*<(?P<correo>[\w.+-]+@[\w-]+(?:\.[\w-]+)+)>")
_CELDA = re.compile(r"(?P<etiqueta>[^|:\n]{2,40}):\s*(?P<valor>[^|\n]+)")
_ES_ENCABEZADO = re.compile(r"^\W*(?:de|from|reenviado\s+desde)\b[^:\n]{0,30}:\s*[^\n]*@", re.IGNORECASE)
_FORMA_ANTES_DEL_NIT = re.compile(
    r"(?<!\w)(?P<forma>S\.?\s?A\.?\s?S\.?|S\.?\s?A\.?|LTDA\.?|E\.?\s?S\.?\s?P\.?|E\.?\s?S\.?\s?E\.?|S\.?\s?C\.?\s?A\.?)"
    r"\s*[.,;-]?\s*N\.?\s?I\.?\s?T\.?(?!\w)", re.IGNORECASE)
_FECHA_NUMERICA = re.compile(r"\b\d{1,2}\s*[/.\-]\s*\d{1,2}\s*[/.\-]\s*\d{2,4}\b")
T = TypeVar("T")


@dataclass(frozen=True)
class Topes:
    """Máximo de confianza global ante cada hallazgo. Todos por debajo del umbral por defecto (0.90)."""
    sin_evidencia_clasificacion: float = 0.5
    cita_sospechosa: float = 0.3
    lectura_incompleta: float = 0.4
    discrepancia_p1: float = 0.6
    cita_rechazada: float = 0.6
    subtipo_invalido: float = 0.6
    clasificacion_incoherente: float = 0.7
    fuente_no_coincide: float = 0.6
    fuente_no_disponible: float = 0.85
    no_determinado: float = 0.3
    campo_en_revision: float = 0.6
    identidad_no_confirmada: float = 0.6
    remitente_no_corresponde: float = 0.6
    registro_publico_no_coincide: float = 0.6
    identidad_en_conflicto: float = 0.5


@dataclass(frozen=True)
class ConfianzaFuentes:
    formulario: float = 0.95
    prellenado: float = 0.85
    canal: float = 0.95
    institucional: float = 0.95
    documento_coincide: float = 0.95
    documento_muy_repetido: float = 0.98
    documento_ia: float = 0.90
    documento_regla: float = 0.85
    genero_por_nombre: float = 0.8
    confirmado_institucional: float = 0.95
    registro_publico: float = 0.95
    # Medidos contra SGDEA: lo registrado antes acierta menos que lo escrito en la solicitud.
    contacto_registrado: float = 0.7
    departamento_registrado: float = 0.85
    entidad_sin_registro: float = 0.7
    revision: float = 0.6
    aviso: float = 0.85
    no_confirmado: float = 0.6
    lectura_sin_confirmar: float = 0.85


@dataclass(frozen=True)
class Opcion:
    valor: str
    fuente: str
    metodo: str
    evidencia: Evidencia
    confianza: float
    dudosa: bool = False
    origenes: tuple[str, ...] = ()
    regla: str | None = None
    leida: bool = False
    advertencia: str | None = None


@dataclass
class _Eleccion:
    opcion: Opcion
    resultado: Resultado
    advertencias: list[str] = field(default_factory=list)
    coincide_documento: bool = False
    apariciones: list[Fragmento] = field(default_factory=list)

    @property
    def documentos(self) -> list[str]:
        return documentos(self.apariciones)


@dataclass
class _Consulta:
    clave: str
    encontrado: bool
    identificada: bool = False
    empresa: bool = False
    verificada: bool = False

    @property
    def confirma(self) -> bool:
        return (self.encontrado and self.identificada) or self.verificada


@dataclass
class _PorVerificar:
    numero: str
    empresa: bool = False
    tipo: str | None = None
    inferido: bool = False
    motivos: list[str] = field(default_factory=list)
    efectos: list[Callable[[], None]] = field(default_factory=list)


@dataclass(frozen=True)
class RechazoIA:
    campo: str
    valor: str
    codigo: str
    motivo: str
    de_cita: bool = True


@dataclass
class Resolucion:
    campos: list[EstadoCampo]
    datos: list[DatoExtraido]
    hallazgos: list[tuple[str, float | None]]
    rechazos_ia: list[RechazoIA]
    verificaciones: list[dict] = field(default_factory=list)


def evidencia_sistema(fragmento_id: str, valor: str) -> Evidencia:
    return Evidencia(fragmento_id=fragmento_id, documento_nombre=_NOMBRES_EVIDENCIA[fragmento_id], cita=valor)


def opciones_formulario(fragmentos: Iterable[Fragmento], esquema: Esquema, confianza: float,
                        fuente: str = FORMULARIO) -> dict[str, list[Opcion]]:
    opciones: dict[str, list[Opcion]] = {}
    for f in fragmentos:
        if f.tipo != TipoFragmento.CAMPO or f.tipo_documento != TipoDocumento.CAMPOS_FORMULARIO:
            continue
        clave, separador, valor = f.texto.partition(": ")
        campo = (clave if fuente == PRELLENADO and clave in esquema.campos else esquema.por_formulario(clave)
                 ) if separador else None
        if campo and valor.strip():
            evidencia = Evidencia(fragmento_id=f.id, documento_nombre=f.documento_nombre, pagina=f.pagina, cita=f.texto)
            opciones.setdefault(campo, []).append(Opcion(valor.strip(), fuente, fuente, evidencia, confianza,
                                                         dudosa=f.requiere_revision))
    return opciones


def leida(fragmento: Fragmento | None) -> bool:
    """El texto del fragmento salió de una lectura (OCR o visión), no del texto nativo del documento."""
    return bool(fragmento and fragmento.origen_texto and fragmento.origen_texto != "nativo")


def valor_comparable(validador: str, valor: str | None) -> str:
    if validador == "documento":
        return clave_documento(separar_tipo(valor or "")[1])
    if validador == "nit":
        return clave_nit(valor or "")
    return colapsar_espacios(plegar(valor or ""))


@lru_cache(maxsize=1)
def _juntas() -> tuple[Junta, ...]:
    return cargar_juntas()


def junta_por_nit(nit: str) -> Junta | None:
    clave = clave_nit(nit)
    return next((j for j in _juntas() if clave_nit(j.nit) == clave), None)


def junta_por_nombre(nombre: str | None) -> Junta | None:
    return next((j for j in _juntas() if j.patron.search(nombre)), None) if nombre else None


class Resolutor:
    """Resuelve los campos de UNA solicitud. Se crea uno por validación."""

    def __init__(self, esquema: Esquema, fuente: FuenteInstitucional | None, confianzas: ConfianzaFuentes,
                 topes: Topes, hoy: date | None = None, verificacion: VerificacionExterna | None = None) -> None:
        self._esquema = esquema
        self._fuente = fuente
        self._verificacion = verificacion
        self._por_verificar: dict[str, _PorVerificar] = {}
        self._verificaciones: list[dict] = []
        self._cf = confianzas
        self._topes = topes
        self._hoy = hoy
        self._canal: str | None = None
        self._canal_digitado = False
        self._canal_nombre: str | None = None
        self._fragmentos: list[Fragmento] = []
        self._repeticiones = Repeticiones()
        self._correos_con_nombre: set[str] = set()
        self._por_convencion = False
        self._nit_por_mencion: str | None = None
        self._nit_por_buzon: str | None = None
        self._ops: dict[str, list[Opcion]] = {}
        self._elegidos: dict[str, _Eleccion | None] = {}
        self._rechazados: dict[str, Resultado] = {}
        self._ctx_extra: dict[str, dict[str, str]] = {}
        self._consultas: dict[str, _Consulta] = {}
        self._confirmados: set[str] = set()
        self._advertencias: dict[str, list[str]] = {}
        self._opciones_revision: dict[str, list[str]] = {}
        self._referencias: dict[str, str] = {}
        self._nombre_de_fuente: set[str] = set()
        self._confianzas: dict[str, float] = {}
        self._hallazgos: list[tuple[str, float | None]] = []
        self._rechazos_ia: list[RechazoIA] = []

    def resolver(self, tipo: TipoGestion, sugerencia: SugerenciaIA | None, opciones: dict[str, list[Opcion]],
                 canal: str | None = None, canal_digitado: bool = False, *, canal_nombre: str | None = None,
                 evidencia_canal: Evidencia | None = None, fragmentos: list[Fragmento] | None = None,
                 repeticiones: Repeticiones | None = None, citado_desde: dict[str, int] | None = None) -> Resolucion:
        self._repeticiones = repeticiones or Repeticiones(fragmentos or [])
        self._citado_desde = citado_desde or {}
        self._correos_con_nombre = set()
        self._encabezado: list[Opcion] = []
        self._ops = {c: list(v) for c, v in opciones.items() if c in self._esquema.campos}
        self._canal = canal
        self._canal_digitado = canal_digitado
        self._canal_nombre = canal_nombre
        self._fragmentos = [f for f in fragmentos or [] if not f.sospechoso]
        self._opcion_canal = None
        self._sin_vinculo: str | None = None
        self._correo_persona: dict[str, str] = {}
        self._correo_registro = None
        self._correos_radicados: tuple[UsoCorreo, ...] = ()
        if canal:
            self._opcion_canal = Opcion(canal, CANAL, CANAL, evidencia_canal or evidencia_sistema(FRAGMENTO_CANAL, canal),
                                        self._cf.canal)
            self._agregar("correo_remitente", self._opcion_canal)
        self._clasificacion(tipo, sugerencia)
        self._nombre_en_la_fila("afectado")
        self._identificar("afectado")
        self._remitente()
        self._otra_persona_con_mas_respaldo()
        self._evento_de_la_solicitud()
        self._correo_del_remitente()
        self._correo_con_su_nombre("afectado")
        for rol in _ROLES:
            self._tipo_inferido(rol)
        self._verificar_registros()
        for rol in reversed(_ROLES):
            self._ubicacion(rol)
        self._ubicacion_de_quien_envia()
        self._telefono_de_quien_envia()
        self._correo_de_persona_registrada()
        self._genero_del_afectado()
        for campo in self._esquema.campos:
            if self._esquema.campos[campo].aplica_a(tipo) or self._ops.get(campo):
                self._elegir(campo)
        nombres = [c for c in self._esquema.campos if self._esquema.campos[c].aplica_a(tipo) or self._elegidos.get(c)]
        campos = [self._estado(c, tipo) for c in nombres]
        datos = [self._dato(c) for c in nombres if self._elegidos.get(c)]
        return Resolucion(campos, datos, list(dict.fromkeys(self._hallazgos)), list(dict.fromkeys(self._rechazos_ia)),
                          self._verificaciones)

    def _clasificacion(self, tipo: TipoGestion, sugerencia: SugerenciaIA | None) -> None:
        if sugerencia is None or tipo == TipoGestion.NO_DETERMINADO:
            return
        evidencia = sugerencia.evidencias_clasificacion[0] if sugerencia.evidencias_clasificacion else None
        for campo, valor in (("tipo_tramite", tipo.value), ("tipo_solicitud", sugerencia.subtipo)):
            if valor:
                ev = evidencia or evidencia_sistema(FRAGMENTO_CLASIFICACION, valor)
                self._agregar(campo, Opcion(valor, CLASIFICACION, CLASIFICACION, ev, sugerencia.confianza))
        if sugerencia.subtipo and sugerencia.alternativas:
            self._opciones_revision["tipo_solicitud"] = [sugerencia.subtipo, *sugerencia.alternativas]

    def _correo_con_su_nombre(self, rol: str) -> None:
        """'Andrea Prueba <aprueba@entidad.example>' en un encabezado: el correo lleva el nombre de la persona."""
        primera = self._primera(f"nombre_{rol}")
        if primera is None:
            return
        nombre = primera.valor
        campo = f"correo_{rol}"
        for f in self._repeticiones.de("nombre_persona", nombre):
            for m in _NOMBRE_Y_CORREO.finditer(f.texto):
                visible = colapsar_espacios(m["nombre"])
                if not (nombre_abreviado_de(visible, nombre) or nombre_abreviado_de(nombre, visible)):
                    continue
                correo = m["correo"].lower()
                if not any(o.valor.strip().lower() == correo for o in self._ops.get(campo, [])):
                    evidencia = Evidencia(fragmento_id=f.id, documento_nombre=f.documento_nombre, pagina=f.pagina,
                                          cita=m.group(0).strip())
                    self._agregar(campo, Opcion(correo, DOCUMENTO, "regla", evidencia, self._cf.documento_regla))
                self._correos_con_nombre.add(correo)
                return

    def _nombre_en_la_fila(self, rol: str) -> None:
        campo = f"nombre_{rol}"
        primera = self._primera(f"documento_{rol}")
        if self._ops.get(campo) or primera is None or primera.fuente != DOCUMENTO:
            return
        clave = clave_documento(separar_tipo(primera.valor)[1])
        for f in self._repeticiones.de("documento", primera.valor):
            for linea in f.texto.splitlines():
                celdas = list(_CELDA.finditer(linea))
                if not any(clave_documento(c["valor"]) == clave for c in celdas):
                    continue
                for c in celdas:
                    valor = c["valor"].strip()
                    if re.search(r"(?i)\bnombre", c["etiqueta"]) and validar("nombre_persona", valor).utilizable:
                        evidencia = Evidencia(fragmento_id=f.id, documento_nombre=f.documento_nombre, pagina=f.pagina,
                                              cita=c.group(0).strip())
                        self._agregar(campo, Opcion(valor, DOCUMENTO, "regla", evidencia, self._cf.documento_regla))
                        return

    def _genero_del_afectado(self) -> None:
        campo = "genero_afectado"
        if campo not in self._esquema.campos:
            return
        elegido, documento = self._elegir("nombre_afectado"), self._primera("documento_afectado")
        nombre = (elegido.resultado.normalizado or elegido.opcion.valor) if elegido else None
        for h in genero_en_textos(self._repeticiones.fragmentos, nombre, documento.valor if documento else None):
            evidencia = Evidencia(fragmento_id=h.fragmento.id, documento_nombre=h.fragmento.documento_nombre,
                                  pagina=h.fragmento.pagina, cita=h.cita)
            confianza = self._cf.documento_regla if h.regla == TRATO else self._cf.documento_ia
            self._agregar(campo, Opcion(h.genero, DOCUMENTO, "regla", evidencia, confianza,
                                        dudosa=h.fragmento.requiere_revision, regla=h.regla, leida=leida(h.fragmento)))
        if elegido is None or "lectura_dudosa" in elegido.advertencias:
            return
        # Si el nombre registrado o el otro candidato dice otro género, no se sabe de quién es el nombre.
        otros = [self._referencias.get("nombre_afectado"), *self._opciones_revision.get("nombre_afectado", [])]
        generos = {genero_por_nombre(n) for n in (nombre, *otros) if n}
        if len(generos) == 1 and (genero := generos.pop()):
            self._derivar(campo, genero, ("nombre_afectado",), _GENERO_POR_NOMBRE)

    def _genero_contradicho(self, campo: str, eleccion: _Eleccion, otras: list[tuple[Opcion, Resultado]]) -> None:
        if self._esquema.campos[campo].validador != "genero":
            return
        propio = eleccion.resultado.normalizado
        distintos = list(dict.fromkeys(r.normalizado for _, r in otras if r.normalizado and r.normalizado != propio))
        if propio and distintos:
            self._opciones_revision[campo] = [propio, *distintos]
            eleccion.advertencias.append(GENERO_CONTRADICTORIO)
            return
        if eleccion.opcion.fuente == DOCUMENTO and any(o.fuente == INSTITUCIONAL for o, _ in otras):
            self._confirmados.add(campo)
        if any(not o.dudosa for o, _ in otras) and "lectura_dudosa" in eleccion.advertencias:
            eleccion.advertencias.remove("lectura_dudosa")

    def _identificar(self, rol: str) -> None:
        campo_doc, campo_tipo = f"documento_{rol}", f"tipo_documento_{rol}"
        primera = self._primera(campo_doc)
        if primera is None:
            return
        tipo = self._tipo_de(primera)
        if tipo:
            self._derivar(campo_tipo, tipo, (campo_doc,), self._regla_del_tipo(primera, tipo))
        tipo_pedido = normalizar_tipo(next((o.valor for o in self._ordenadas(campo_tipo)), None))
        numero = separar_tipo(primera.valor)[1]
        if tipo_pedido == NIT:
            self._identificar_empresa(rol, numero)
            return
        exito, personas = self._consultar(lambda: self._fuente.personas(numero, tipo=tipo_pedido))
        if not exito:
            self._sin_confirmar(rol, numero, "fuente_no_disponible", tipo=tipo_pedido)
            return
        consulta = _Consulta(clave_documento(numero), bool(personas))
        self._consultas[rol] = consulta
        if not personas:
            if rol == "afectado":
                self._sin_confirmar(rol, numero, "no_encontrada", tipo=tipo_pedido, efecto=lambda: self._hallazgos.append(
                    ("fuente:persona_no_encontrada", None)))
                self._siniestro_propio(numero, tipo_pedido)
            else:
                self._hallazgos.append(("fuente:remitente_no_encontrado", None))
                self._sin_confirmar(rol, numero, "no_encontrada", tipo=tipo_pedido)
            return
        persona = next((p for p in personas if normalizar_tipo(p.tipo_documento) == tipo_pedido), personas[0])
        nombre = self._nombre_solicitud(rol, tipo_pedido)
        contraste = contrastar_nombres(nombre, persona.nombre) if nombre and persona.nombre else None
        if contraste == DISTINTO:
            self._opciones_revision[f"nombre_{rol}"] = [nombre, persona.nombre]
        otros = self._otros_datos(numero, tipo_pedido, persona, nombre) if rol == "afectado" else None
        nacimiento_distinto = rol == "afectado" and self._nacimiento_distinto(persona)
        incompleto = contraste == PARCIAL and mismo_nombre_incompleto(nombre, persona.nombre) and not nacimiento_distinto
        variacion = None if contraste in (None, IGUAL) or incompleto or nacimiento_distinto else (
            variacion_de_nombre(nombre, persona.nombre) or self._nombre_en_dos_lineas(rol, persona.nombre))
        consulta.identificada = contraste == IGUAL or incompleto or variacion is not None or otros is not None
        if persona.nombre:
            self._referencias[f"nombre_{rol}"] = persona.nombre
            self._elegidos.pop(f"nombre_{rol}", None)
        if not consulta.identificada:
            self._sin_confirmar(rol, numero, "no_identificada", tipo=tipo_pedido,
                                efecto=lambda: self._no_identificada(rol))
            return
        self._persona(rol, persona)
        if otros == "siniestro" and persona.nombre and contraste in (None, CERCANO, PARCIAL):
            self._tomar_nombre_de_fuente(rol, persona.nombre, otros)
        elif incompleto:
            self._tomar_nombre_de_fuente(rol, persona.nombre, "nombre_incompleto")
        elif variacion:
            self._tomar_nombre_de_fuente(rol, persona.nombre, variacion)
            if variacion in (OTRA_ESCRITURA, FINAL_PERDIDO):
                self._advertir(f"nombre_{rol}", _ADVERTENCIA_NOMBRE[CERCANO])
                self._opciones_revision[f"nombre_{rol}"] = [persona.nombre, nombre]
        elif contraste == IGUAL and nombre and colapsar_espacios(plegar(nombre)) != colapsar_espacios(
                plegar(persona.nombre or "")):
            self._tomar_nombre_de_fuente(rol, persona.nombre, "nombre_igual")

    def _identificar_empresa(self, rol: str, numero: str) -> None:
        exito, empresa = self._consultar(lambda: self._fuente.empresa(numero))
        if not exito:
            self._sin_confirmar(rol, numero, "fuente_no_disponible", empresa=True)
            return
        consulta = _Consulta(clave_nit(numero), empresa is not None, empresa=True)
        self._consultas[rol] = consulta
        if empresa is None:
            self._hallazgos.append(("fuente:empresa_no_encontrada", None))
            habituales = self._contacto_habitual(rol, numero)
            self._sin_confirmar(rol, numero, "no_encontrada", empresa=True,
                                efecto=lambda: self._contacto_sin_confirmar(habituales))
            return
        positivos, contradicciones = self._contraste_empresa(rol, numero, empresa)
        incompleto = "nombre_junta_incompleto" in contradicciones
        otras = [c for c in contradicciones if c != "nombre_junta_incompleto"]
        consulta.identificada = bool(positivos) and not otras and (not incompleto or "dominio_y_nit" in positivos)
        if empresa.razon_social:
            self._referencias[f"nombre_{rol}"] = empresa.razon_social
            self._elegidos.pop(f"nombre_{rol}", None)
        if incompleto:
            contradicciones.remove("nombre_junta_incompleto")
            self._hallazgos.append((f"fuente:nombre_junta_incompleto:{rol}", None))
            self._advertir(f"nombre_{rol}", "nombre_junta_incompleto")
        if contradicciones:
            for motivo in contradicciones:
                self._hallazgos.append((f"discrepancia_nit:{rol}:{motivo}", self._topes.remitente_no_corresponde))
            for campo in ("nit_remitente", "nit_junta", f"documento_{rol}") if rol == "remitente" else (f"documento_{rol}",):
                self._advertir(campo, "nit_no_corresponde_al_remitente" if rol == "remitente" else "nit_no_corresponde")
        if not consulta.identificada:
            if contradicciones or incompleto:
                self._no_identificada(rol)
            else:
                self._sin_confirmar(rol, numero, "no_identificada", empresa=True,
                                    efecto=lambda: self._no_identificada(rol))
            return
        if rol == "remitente":
            self._canal_de_la_entidad(empresa, numero)
        self._contacto_habitual(rol, numero)
        self._institucionales(rol, empresa)
        self._agregar_institucional(f"tipo_documento_{rol}", NIT)
        if empresa.razon_social:
            self._tomar_razon_social(rol, empresa.razon_social)
        if rol == "remitente" and empresa.correo:
            self._correo_registro = empresa.correo
        if rol == "remitente":
            self._correos_radicados = empresa.correos_radicados

    # Lo que SGDEA registró en los radicados recientes de la entidad pesa más que su ficha y que la carta: cuando
    # difiere de la ficha, en tres conjuntos reales acierta 18 veces y la ficha 1.
    def _contacto_habitual(self, rol: str, numero: str) -> list[tuple[str, Opcion]]:
        consulta = getattr(self._fuente, "contacto_radicado", None) if self._fuente else None
        if rol != "remitente" or consulta is None:
            return []
        exito, usos = self._consultar(lambda: consulta(numero))
        campos = []
        for uso in usos or () if exito else ():
            if uso.con_dato >= _RADICADOS_PARA_COSTUMBRE and uso.veces >= _COSTUMBRE_FIRME * uso.con_dato:
                campo = f"{uso.dato}_{rol}"
                opcion = Opcion(uso.valor, INSTITUCIONAL, INSTITUCIONAL,
                                evidencia_sistema(FRAGMENTO_INSTITUCIONAL, uso.valor), self._registrada(campo, uso.valor))
                self._agregar(campo, opcion)
                self._hallazgos.append((f"contacto_habitual_de_la_entidad:{uso.dato}", None))
                campos.append((campo, opcion))
        return campos

    # Con un NIT que ninguna fuente confirma (pudo leerse mal) el contacto de sus radicados se propone, pero lo revisa
    # una persona: su acierto solo se midió frente a la ficha de entidades registradas.
    def _contacto_sin_confirmar(self, habituales: list[tuple[str, Opcion]]) -> None:
        for campo, opcion in habituales:
            self._ops[campo] = [replace(o, advertencia=CONTACTO_SIN_CONFIRMAR) if o is opcion else o
                                for o in self._ops.get(campo, [])]
            self._elegidos.pop(campo, None)

    def _contraste_empresa(self, rol: str, numero: str,
                           empresa: EmpresaInstitucional) -> tuple[list[str], list[str]]:
        positivos: list[str] = []
        contradicciones: list[str] = []
        nombre = self._nombre_solicitud(rol, NIT)
        if nombre and empresa.razon_social:
            contraste = contrastar_nombres(nombre, empresa.razon_social, razon_social=True)
            if contraste == IGUAL or (not _RE_JUNTA.search(empresa.razon_social) and self._nit_citado(rol, numero)
                                      and razon_social_corta_de(nombre, empresa.razon_social)):
                positivos.append("razon_social")
            elif contraste == DISTINTO and (es_razon_social(nombre) or _RE_JUNTA.search(nombre)):
                contradicciones.append("razon_social")
        if rol != "remitente":
            return positivos, contradicciones
        por_nit, por_nombre = junta_por_nit(numero), junta_por_nombre(nombre)
        encabezado = None if nombre else self._nombre_del_encabezado()
        if encabezado and (contrastar_nombres(encabezado, empresa.razon_social or "", razon_social=True) == IGUAL
                           or (por_nit is not None and junta_por_nombre(encabezado) == por_nit)):
            positivos.append("nombre_en_el_encabezado")
        if por_nombre and por_nombre != por_nit:
            contradicciones.append("junta")
        elif por_nit and nombre and por_nombre is None:
            contradicciones.append("nombre_junta_incompleto" if _RE_JUNTA.search(nombre) else "junta")
        elif por_nit and por_nombre:
            positivos.append("junta")
        elif por_nit and nombre is None and self._nit_citado(rol, numero):
            positivos.append("junta_por_nit")
        if rol == "remitente" and clave_nit(numero) == self._nit_por_mencion:
            positivos.append("dominio_y_mencion")
        if clave_nit(numero) == self._nit_por_buzon:
            positivos.append("buzon_de_la_entidad")
        dominio = None if self._canal_digitado else self._dominio_de_la_empresa(empresa)
        if "razon_social" not in positivos and dominio is False:
            if self._nit_citado(rol, numero) and self._correo_citado(
                    lambda c: mismo_dominio(c, empresa.correo) is True) is not None:
                positivos.append("nit_y_correo_de_la_entidad")
            else:
                contradicciones.append("dominio")
        elif dominio and self._nit_citado(rol, numero):
            positivos.append("dominio_y_nit")
        return positivos, contradicciones

    def _dominio_de_la_empresa(self, empresa: EmpresaInstitucional) -> bool | None:
        propio = mismo_dominio(self._canal, empresa.correo)
        if propio is not True and any(mismo_dominio(self._canal, c) is True for c in empresa.correos_registrados):
            return True
        return True if propio is False and misma_raiz(self._canal, empresa.correo) else propio

    def _vinculo_del_canal(self, empresa: EmpresaInstitucional, numero: str) -> str | None:
        canal = (self._canal or "").strip().lower()
        registrados = [c.strip().lower() for c in (empresa.correo, *empresa.correos_registrados) if c]
        if canal in registrados or clave_nit(numero) == self._nit_por_buzon \
                or any(mismo_dominio(canal, c) is True for c in registrados):
            return None
        if any(misma_raiz(canal, c) for c in registrados):
            return DOMINIO_PARECIDO
        return BUZON_SIN_VINCULO

    # Decir que se es una entidad no lo prueba: nombre visible, membrete, NIT y encabezados citados los escribe quien envía.
    def _canal_de_la_entidad(self, empresa: EmpresaInstitucional, numero: str) -> None:
        if not self._canal or self._canal_digitado:
            return
        motivo = self._vinculo_del_canal(empresa, numero)
        if motivo is None:
            return
        self._hallazgos.append((f"remitente:{motivo}", None))
        self._advertir("documento_remitente", motivo)
        self._sin_vinculo = motivo

    def _nit_citado(self, rol: str, numero: str) -> bool:
        """El NIT está escrito en la solicitud (cita del documento o del formulario), no derivado de otro dato."""
        clave = clave_nit(numero)
        return any(o.fuente in (DOCUMENTO, FORMULARIO) and clave_nit(separar_tipo(o.valor)[1]) == clave
                   for campo in (f"documento_{rol}", "nit_remitente", "nit_junta") if campo in self._esquema.campos
                   for o in self._ops.get(campo, []))

    def _otros_datos(self, numero: str, tipo: str | None, persona: PersonaInstitucional,
                     nombre: str | None) -> str | None:
        """Dato que confirma la identidad del afectado sin el nombre completo: el siniestro de la solicitud es suyo."""
        confirmado = "siniestro" if self._siniestro_propio(numero, tipo) else None
        nacimiento = validar("fecha", persona.fecha_nacimiento or "")
        if confirmado or not nacimiento.utilizable:
            return confirmado
        escrita = self._elegir("fecha_nacimiento_afectado") if "fecha_nacimiento_afectado" in self._esquema.campos \
            else None
        if escrita and escrita.resultado.normalizado == nacimiento.normalizado \
                and not _fecha_ambigua(escrita.opcion.valor) \
                and not _fecha_ambigua(escrita.opcion.evidencia.cita) and nombre and persona.nombre \
                and nombres_compatibles(nombre, persona.nombre):
            self._confirmados.add("fecha_nacimiento_afectado")
            return "fecha_nacimiento"
        return None

    def _nacimiento_distinto(self, persona: PersonaInstitucional) -> bool:
        """La solicitud trae escrita otra fecha de nacimiento: puede ser un familiar de nombre parecido."""
        registrada = validar("fecha", persona.fecha_nacimiento or "")
        escrita = self._elegir("fecha_nacimiento_afectado") if "fecha_nacimiento_afectado" in self._esquema.campos \
            else None
        return bool(escrita) and registrada.utilizable and escrita.resultado.normalizado != registrada.normalizado

    def _siniestro_propio(self, numero: str, tipo: str | None) -> bool:
        siniestro = self._elegir("numero_siniestro")
        if not siniestro:
            return False
        exito, siniestros = self._consultar(lambda: self._fuente.siniestros(numero, tipo=tipo))
        if not exito:
            return False
        buscado = solo_digitos(siniestro.resultado.normalizado or "")
        propio = next((s for s in siniestros or [] if solo_digitos(s.numero) == buscado), None)
        if propio is None:
            if siniestros or self._consultas.get("afectado") is None or self._consultas["afectado"].encontrado:
                self._hallazgos.append(("fuente:siniestro_no_corresponde", self._topes.fuente_no_coincide))
                self._advertir("numero_siniestro", "siniestro_no_corresponde_al_afectado")
            return False
        self._confirmados.add("numero_siniestro")
        self._elegidos.pop("numero_siniestro", None)
        if propio.tipo_evento:
            self._agregar_institucional("tipo_evento", propio.tipo_evento)
            tipos = list(dict.fromkeys([propio.tipo_evento, *propio.tipos_evento]))
            if len(tipos) > 1:
                self._advertir("tipo_evento", _VARIOS_TIPOS)
                self._opciones_revision["tipo_evento"] = tipos
        return True

    def _evento_de_la_solicitud(self) -> None:
        campo = "tipo_evento"
        primera, nombre = self._primera("documento_afectado"), self._nombre_solicitud("afectado", None)
        documento = primera.valor if primera else None
        previas = self._ops.get(campo, [])
        hallados = evento_en_textos(self._repeticiones.fragmentos, nombre, documento, self._en_el_mensaje)
        por_clase: dict[str, list[tuple[str, Opcion]]] = {}
        for o in previas:
            valor = validar(campo, o.valor).normalizado if o.fuente == DOCUMENTO else None
            clase = clase_de_cita(o.evidencia.cita)
            if valor and not (o.metodo == "regla" and clase == LABORAL):
                por_clase.setdefault(clase, []).append((valor, o))
        leidos = por_clase.pop(LABORAL, [])
        debiles = [par for pares in por_clase.values() for par in pares]
        tipos = list(dict.fromkeys([h.tipo for h in hallados] + [t for t, _ in leidos]))
        opciones = [o for _, o in leidos]
        for h in hallados:
            evidencia = Evidencia(fragmento_id=h.fragmento.id, documento_nombre=h.fragmento.documento_nombre,
                                  pagina=h.fragmento.pagina, cita=h.cita)
            # Una lectura borrosa no convierte «accidente» en «enfermedad»; una marca de casilla sí puede confundirse.
            opciones.append(Opcion(h.tipo, DOCUMENTO, "regla", evidencia, self._cf.documento_regla,
                                   dudosa=h.marcado and h.fragmento.requiere_revision, leida=leida(h.fragmento)))
        registradas = [o for o in previas if o.fuente == INSTITUCIONAL]
        varios = _VARIOS_TIPOS in self._advertencias.get(campo, [])
        if registradas and not varios:
            firmes = {h.tipo for h in hallados if h.firme} | {t for t, _ in leidos}
            propio = registradas[0].valor
            # El siniestro citado y del afectado dice cuál de los eventos mencionados es el de la solicitud.
            opciones = [o for o in opciones if o.valor == propio] or [o for o in opciones if firmes]
            self._ops[campo] = [*registradas, *opciones[:1]]
            self._elegidos.pop(campo, None)
            return
        aviso = None
        if not tipos and debiles:
            opciones = [debiles[0][1]]
            aviso = EVENTO_DE_ORIGEN_COMUN if clase_de_cita(opciones[0].evidencia.cita) == COMUN else EVENTO_POR_DIAGNOSTICO
        elif len(tipos) == 1 and not leidos:
            otros = [t for t, _ in debiles]
            if enfermedad_comun_en_textos(self._repeticiones.fragmentos, nombre, documento):
                otros.append(ENFERMEDAD)
            if any(t != tipos[0] for t in otros):
                tipos = list(dict.fromkeys([*tipos, *otros]))
            elif not any(h.firme for h in hallados):
                aviso = EVENTO_SOLO_MENCIONADO
        if len(tipos) > 1:
            aviso = EVENTO_CONTRADICTORIO
            self._opciones_revision[campo] = tipos
            opciones = [o for o in opciones if validar(campo, o.valor).normalizado == tipos[0]]
        if varios and (aviso or not opciones):
            self._ops[campo] = registradas
            return
        if varios:
            self._advertencias[campo] = [a for a in self._advertencias[campo] if a != _VARIOS_TIPOS]
            self._opciones_revision.pop(campo, None)
        self._ops[campo] = [replace(o, dudosa=o.dudosa and o.metodo == "regla", advertencia=aviso or o.advertencia)
                            for o in opciones[:1]]
        self._elegidos.pop(campo, None)

    def _en_el_mensaje(self, fragmento: Fragmento, posicion: int) -> bool:
        if fragmento.tipo_documento != TipoDocumento.CUERPO:
            return False
        corte = self._citado_desde.get(fragmento.id)
        return corte is None or posicion < corte

    def _no_identificada(self, rol: str) -> None:
        self._hallazgos.append((f"fuente:identidad_no_confirmada:{rol}", self._topes.identidad_no_confirmada))
        self._advertir(f"documento_{rol}", "identidad_no_confirmada")

    def _otra_persona_con_mas_respaldo(self) -> None:
        elegido = self._elegir("documento_afectado")
        if elegido is None or elegido.opcion.fuente not in (DOCUMENTO, FORMULARIO):
            return
        propio = clave_documento(separar_tipo(elegido.resultado.normalizado or elegido.opcion.valor)[1])
        nombre = self._elegir("nombre_afectado")
        nombres = [n for n in (nombre.resultado.normalizado or nombre.opcion.valor if nombre else None,
                               self._referencias.get("nombre_afectado")) if n]
        rango = min([self._rango("documento", propio), *(self._rango("nombre_persona", n) for n in nombres)])
        if rango == _RANGO_FORMULARIO:
            return
        explicados = {propio} | {clave_documento(separar_tipo(o.valor)[1]) for o in self._ops.get("documento_remitente", [])}
        otras: dict[str, str | None] = {}
        al_mismo_nivel: dict[str, tuple[str, str]] = {}
        consultas = 0
        for opcion in self._ordenadas("documento_afectado"):
            tipo, numero = separar_tipo(opcion.valor)
            clave = clave_documento(numero)
            if opcion.fuente not in (DOCUMENTO, FORMULARIO) or tipo == NIT or len(clave) < 5 or clave in otras \
                    or any(clave == e or a_una_edicion(clave, e) for e in explicados):
                continue
            suyo, registrado = self._rango("documento", numero), None
            if suyo >= rango > _RANGO_MENSAJE and consultas < _MAX_CONSULTAS_OTRAS_PERSONAS:
                consultas += 1
                registrado = self._nombre_registrado(numero)
                if registrado:
                    suyo = min(suyo, self._rango("nombre_persona", registrado))
            elif suyo == rango and consultas < _MAX_CONSULTAS_OTRAS_PERSONAS:
                # Dos personas escritas en el mismo mensaje: quién es el afectado no lo decide solo quien lo lee.
                consultas += 1
                registrado = self._nombre_registrado(numero)
            if suyo < rango:
                if registrado is None and consultas < _MAX_CONSULTAS_OTRAS_PERSONAS:
                    consultas += 1
                    registrado = self._nombre_registrado(numero)
                otras[clave] = registrado
            elif registrado and suyo == rango:
                al_mismo_nivel[clave] = (numero, registrado)
        if not otras and al_mismo_nivel and not self._atado_a_la_solicitud():
            otras = {c: nombre for c, (numero, nombre) in al_mismo_nivel.items() if self._con_siniestros(numero)}
        if not otras:
            return
        self._hallazgos.append(("identidad_en_conflicto:afectado", self._topes.identidad_en_conflicto))
        self._advertir("documento_afectado", "otra_persona_con_mas_respaldo")
        self._opciones_revision["documento_afectado"] = [elegido.resultado.normalizado or elegido.opcion.valor, *otras]
        if nombre is not None:
            propios = [nombre.resultado.normalizado or nombre.opcion.valor]
            self._opciones_revision["nombre_afectado"] = list(dict.fromkeys(
                [*propios, *(n for n in otras.values() if n)]))
            self._advertir("nombre_afectado", "otra_persona_con_mas_respaldo")

    def _atado_a_la_solicitud(self) -> bool:
        siniestro = self._elegir("numero_siniestro")
        return "numero_siniestro" in self._confirmados and siniestro is not None \
            and self._rango("siniestro", siniestro.resultado.normalizado or siniestro.opcion.valor) < _RANGO_ANEXO

    def _con_siniestros(self, numero: str) -> bool:
        """Tiene casos propios en la fuente: puede ser el afectado (un médico o un abogado no los tiene)."""
        if self._fuente is None:
            return False
        try:
            return bool(self._fuente.siniestros(numero))
        except Exception:  # noqa: BLE001 - sin la fuente no hay a quién contraponer
            return False

    def _nombre_registrado(self, numero: str) -> str | None:
        """Nombre de la persona con ese documento en la fuente, sin que su falta cuente como falla del caso."""
        if self._fuente is None:
            return None
        try:
            return next((p.nombre for p in self._fuente.personas(numero) if p.nombre), None)
        except Exception:  # noqa: BLE001 - sin la fuente queda solo lo que dice la solicitud
            return None

    def _rango(self, validador: str, valor: str | None) -> float:
        return min((self._rango_en(f, validador, valor) for f in self._repeticiones.de(validador, valor)),
                   default=_SIN_RANGO)

    def _rango_en(self, fragmento: Fragmento, validador: str, valor: str | None) -> float:
        if fragmento.tipo_documento == TipoDocumento.CAMPOS_FORMULARIO:
            return _RANGO_FORMULARIO
        if fragmento.tipo_documento != TipoDocumento.CUERPO:
            return _RANGO_ANEXO
        corte = self._citado_desde.get(fragmento.id)
        if corte is None:
            return _RANGO_MENSAJE
        posicion = _posicion(validador, valor or "", fragmento.texto)
        return _RANGO_MENSAJE if posicion is not None and posicion < corte else _RANGO_CITADO

    def _tomar_nombre_de_fuente(self, rol: str, nombre: str, confirmacion: str) -> None:
        campo = f"nombre_{rol}"
        self._ops[campo] = [o for o in self._ops.get(campo, []) if o.fuente == INSTITUCIONAL]
        self._elegidos.pop(campo, None)
        self._agregar_institucional(campo, nombre)
        self._nombre_de_fuente.add(rol)
        self._hallazgos.append((f"fuente:nombre_de_la_fuente:{campo}:{confirmacion}", None))

    def _tomar_razon_social(self, rol: str, razon_social: str) -> None:
        campo = f"nombre_{rol}"
        nombre = self._nombre_solicitud(rol, NIT)
        if nombre and contrastar_nombres(nombre, razon_social, razon_social=True) == DISTINTO:
            self._hallazgos.append((f"fuente:nombre_citado_distinto:{campo}", None))
        self._ops[campo] = [o for o in self._ops.get(campo, []) if o.fuente == INSTITUCIONAL]
        self._elegidos.pop(campo, None)
        self._agregar_institucional(campo, razon_social)
        self._hallazgos.append((f"fuente:nombre_de_la_fuente:{campo}:razon_social", None))

    def _nombre_solicitud(self, rol: str, tipo: str | None) -> str | None:
        elegido = self._opcion_de_nombre(rol, tipo)
        return elegido[1] if elegido else None

    def _nombre_del_encabezado(self) -> str | None:
        # el nombre del «De:» no se radica (puede ser el de un buzón o un operador), pero reconoce a una entidad
        elegido = self._opcion_de_nombre("remitente", NIT, self._encabezado)
        return elegido[1] if elegido else None

    def _opcion_de_nombre(self, rol: str, tipo: str | None,
                          opciones: list[Opcion] | None = None) -> tuple[Opcion, str] | None:
        d = self._esquema.campos[f"nombre_{rol}"]
        for opcion in self._ordenadas(f"nombre_{rol}") if opciones is None else opciones:
            if opcion.fuente in (INSTITUCIONAL, REGISTRO_PUBLICO):
                continue
            resultado = validar(d.validador, opcion.valor, {"tipo_documento": tipo} if tipo else {})
            if resultado.utilizable:
                return opcion, resultado.normalizado or opcion.valor
        return None

    def _nombre_en_dos_lineas(self, rol: str, registrado: str) -> str | None:
        elegido = self._opcion_de_nombre(rol, None)
        if elegido is None or elegido[0].fuente != DOCUMENTO:
            return None
        opcion, nombre = elegido
        cita = (opcion.evidencia.cita or "").strip()
        texto = next((f.texto for f in self._fragmentos if f.id == opcion.evidencia.fragmento_id), "")
        posicion = texto.find(cita) if cita else -1
        if posicion < 0:
            return None
        antes, despues = texto[:posicion], texto[posicion + len(cita):]
        siguiente = re.match(r"[ \t]*\n([^\n]*)", despues)
        anterior = re.search(r"([^\n]*)\n[ \t]*$", antes)
        candidatos = [f"{nombre} {' '.join(siguiente[1].split()[:n])}" for n in (1, 2, 3)] if siguiente else []
        candidatos += [f"{' '.join(anterior[1].split()[-n:])} {nombre}" for n in (1, 2, 3)] if anterior else []
        return _EN_DOS_LINEAS if any(contrastar_nombres(c, registrado) == IGUAL for c in candidatos) else None

    def _persona(self, rol: str, p: PersonaInstitucional) -> None:
        self._institucionales(rol, p)
        correo = validar("correo_persona", p.correo or "")
        if correo.valido and correo.normalizado:
            self._correo_persona[rol] = correo.normalizado
        if p.tipo_documento:
            self._agregar_institucional(f"tipo_documento_{rol}", p.tipo_documento)
        if rol == "afectado":
            if p.genero:
                self._agregar_institucional("genero_afectado", p.genero)
            self._ctx_extra["genero_afectado"] = {"catalogo_genero": p.catalogo_genero or ""}
            if p.fecha_nacimiento:
                self._ctx_extra["documento_afectado"] = {"fecha_nacimiento": p.fecha_nacimiento}

    def _institucionales(self, rol: str, contacto: Contacto) -> None:
        for dato in _CONTACTO:
            valor = getattr(contacto, dato)
            if valor:
                self._agregar_institucional(f"{dato}_{rol}", valor)

    def _remitente(self) -> None:
        nombres_ia = [o.valor for o in self._ops.get("nombre_remitente", []) if o.metodo == "ia"]
        self._encabezado = [o for o in self._ops.get("nombre_remitente", [])
                            if o.fuente == DOCUMENTO and _ES_ENCABEZADO.match(o.evidencia.cita or "")]
        self._ops["nombre_remitente"] = [o for o in self._ops.get("nombre_remitente", []) if o not in self._encabezado]
        self._elegidos.pop("nombre_remitente", None)
        self._persona_citada_desde_buzon_de_entidad()
        # el afectado que escribe desde el buzón de su empleador firma con el membrete y el NIT de la entidad
        self._afectado_por_nombre_del_buzon()
        for campo_nit in ("nit_remitente", "nit_junta") if self._primera("documento_remitente") is None else ():
            elegido = self._elegir(campo_nit)
            if elegido and campo_nit == "nit_junta" \
                    and not self._junta_envia(elegido.resultado.normalizado, nombres_ia):
                self._hallazgos.append(("nit_junta_no_es_del_remitente", None))
                continue
            if elegido:
                self._derivar("documento_remitente", f"{NIT} {elegido.resultado.normalizado}", (campo_nit,),
                              "nit_de_la_entidad_que_remite")
                self._razon_social_junto_al_nit(elegido.opcion)
                break
        for paso in (self._empresa_por_nombre, self._empresa_por_su_buzon, self._empresa_por_dominio_y_mencion,
                     self._afectado_por_nombre_del_buzon,
                     self._persona_sin_documento_como_afectado):
            if self._primera("documento_remitente") is None:
                paso()
        primera = self._primera("documento_remitente")
        if primera is None:
            self._entidad_sin_documento()
            return
        afectado = self._elegir("documento_afectado")
        if afectado and clave_documento(primera.valor) == clave_documento(afectado.resultado.normalizado or ""):
            if self._por_convencion and self._rol_citado() not in _ROLES_DE_TERCERO:
                self._derivar("tipo_remitente", "tercero", ("documento_remitente",), "registrado_como_afectado")
            elif not self._por_convencion:
                self._derivar("tipo_remitente", "afectado", ("documento_remitente", "documento_afectado"),
                              "mismo_documento_que_el_afectado")
            self._copiar_afectado()
        else:
            if self._rol_citado() not in _ROLES_DE_TERCERO:
                self._derivar("tipo_remitente", "tercero", ("documento_remitente",), "documento_distinto_al_afectado")
            self._identificar("remitente")

    def _junta_envia(self, nit: str | None, nombres_ia: list[str]) -> bool:
        if any(_ES_JUNTA.search(n) for n in nombres_ia):
            return True
        if self._canal_digitado or not self._canal or not nit:
            return False
        if self._canal_nombre and _ES_JUNTA.search(self._canal_nombre):
            return True
        if self._fuente is None:
            return False
        exito, empresa = self._consultar(lambda: self._fuente.empresa(nit))
        if not exito or empresa is None:
            return False
        return any(self._canal.strip().lower() == c.strip().lower() or mismo_dominio(self._canal, c) is True
                   for c in (empresa.correo, *empresa.correos_registrados) if c)

    def _entidad_sin_documento(self) -> None:
        if "tipo_documento_remitente" not in self._esquema.campos:
            return
        nombre = self._nombre_solicitud("remitente", None)
        if not nombre or not (es_razon_social(nombre) or _ES_JUNTA.search(nombre)):
            return
        if self._rol_citado() not in _ROLES_DE_TERCERO:
            self._derivar("tipo_remitente", "tercero", ("nombre_remitente",), "entidad_que_no_es_apoderada")
            self._advertir("tipo_remitente", "remitente_sin_documento")
        if not self._ops.get("tipo_documento_remitente"):
            self._derivar("tipo_documento_remitente", NIT, ("nombre_remitente",), "entidad_se_identifica_con_nit")
            self._advertir("tipo_documento_remitente", "tipo_documento_inferido")

    def _tipo_inferido(self, rol: str) -> None:
        campo_doc, campo_tipo = f"documento_{rol}", f"tipo_documento_{rol}"
        if self._ops.get(campo_tipo) or campo_tipo not in self._esquema.campos:
            return
        primera = self._primera(campo_doc)
        if primera is None:
            return
        cifras = separar_tipo(primera.valor)[1]
        if not cifras.isdigit():
            return
        nombre = self._nombre_solicitud(rol, None) or ""
        entidad = bool(nombre) and (es_razon_social(nombre) or bool(_RE_JUNTA.search(nombre)))
        if entidad or (rol == "remitente" and clase_nit(clave_nit(cifras)) == "juridica"):
            tipo = NIT
        elif 5 <= len(cifras) <= 10:
            tipo = "CC"
        else:
            return
        if tipo == NIT and rol == "afectado":
            return
        self._derivar(campo_tipo, tipo, (campo_doc,), "tipo_por_la_forma_del_numero")
        self._sin_confirmar(rol, cifras, "tipo_inferido", tipo=tipo, empresa=tipo == NIT, inferido=True,
                            efecto=lambda: self._advertir(campo_tipo, "tipo_documento_inferido"))

    def _sin_confirmar(self, rol: str, numero: str, motivo: str, *, tipo: str | None = None, empresa: bool = False,
                       inferido: bool = False, efecto: Callable[[], None] | None = None) -> None:
        activa = self._verificacion is not None and motivo in self._verificacion.cuando
        pendiente = self._por_verificar.get(rol)
        if activa and pendiente is None:
            pendiente = self._por_verificar[rol] = _PorVerificar(numero)
        if pendiente is not None:
            pendiente.tipo = tipo or pendiente.tipo
            pendiente.empresa = pendiente.empresa or empresa
        if not activa:
            if efecto is not None:
                efecto()
            return
        pendiente.motivos.append(motivo)
        pendiente.inferido = pendiente.inferido or inferido
        if efecto is not None:
            pendiente.efectos.append(efecto)

    def _verificar_registros(self) -> None:
        if not self._por_verificar:
            return
        pedidos = {rol: PedidoEmpresa(p.numero) if p.empresa else PedidoPersona(p.numero, p.tipo)
                   for rol, p in self._por_verificar.items()}
        respuestas = self._verificacion.verificar(pedidos)
        for rol, pendiente in self._por_verificar.items():
            self._aplicar_registro(rol, pendiente, respuestas[rol])

    def _aplicar_registro(self, rol: str, pendiente: _PorVerificar, respuesta: Respuesta) -> None:
        registro = respuesta.registro
        empresa = isinstance(registro, EmpresaVerificada)
        traza = {"rol": rol, "clase": "empresa" if empresa else "persona", "motivos": list(pendiente.motivos),
                 "resultado": registro.resultado.value, "origen": respuesta.origen, "fuente": registro.fuente}
        self._verificaciones.append(traza)
        if registro.resultado == ResultadoVerificacion.NO_DISPONIBLE:
            self._hallazgos.append(("verificacion:no_disponible", None))
            self._efectos(pendiente)
            return
        if registro.resultado == ResultadoVerificacion.NO_REGISTRADA:
            if empresa:
                self._hallazgos.append((f"verificacion:empresa_no_registrada:{rol}", None))
            else:
                self._hallazgos.append((f"verificacion:no_registrada:{rol}", self._topes.registro_publico_no_coincide))
                self._advertir(f"documento_{rol}", "no_registrado_registro_publico")
            self._efectos(pendiente)
            return
        if isinstance(registro, PersonaVerificada) and registro.vigencia == CANCELADA_POR_MUERTE:
            self._hallazgos.append((f"verificacion:cancelada_por_muerte:{rol}", None))
        elif isinstance(registro, PersonaVerificada) and registro.vigencia == NO_VIGENTE:
            self._hallazgos.append((f"verificacion:documento_no_vigente:{rol}", None))
        tipo = NIT if empresa else normalizar_tipo(registro.tipo) or pendiente.tipo
        referencia = registro.razon_social if empresa else registro.nombre
        nombre = self._nombre_solicitud(rol, tipo)
        contraste = contrastar_nombres(nombre, referencia, razon_social=empresa) if nombre and referencia else None
        traza["contraste"] = contraste or "sin_nombre"
        if empresa and registro.estado and registro.estado != EMPRESA_ACTIVA:
            self._hallazgos.append((f"verificacion:empresa_no_activa:{rol}", None))
        if contraste != IGUAL:
            if contraste is None:
                self._hallazgos.append((f"verificacion:sin_contraste:{rol}", None))
            elif empresa:
                self._hallazgos.append((f"verificacion:razon_social_distinta:{rol}", None))
            else:
                self._hallazgos.append((f"verificacion:nombre_no_coincide:{rol}",
                                        self._topes.registro_publico_no_coincide))
                self._advertir(f"nombre_{rol}", _ADVERTENCIA_NOMBRE_REGISTRO[contraste])
            self._efectos(pendiente)
            return
        if "no_identificada" in pendiente.motivos:
            self._hallazgos.append((f"verificacion:registro_difiere_de_la_fuente:{rol}", None))
            self._efectos(pendiente)
            return
        traza["tipo"] = tipo
        self._identidad_registrada(rol, pendiente, tipo, nombre, referencia, empresa)

    def _identidad_registrada(self, rol: str, pendiente: _PorVerificar, tipo: str | None, nombre: str,
                              referencia: str, empresa: bool) -> None:
        self._hallazgos.append((f"verificacion:identidad_confirmada:{rol}", None))
        if rol == "afectado" and "no_encontrada" in pendiente.motivos and not empresa:
            self._hallazgos.append(("fuente:persona_no_encontrada", None))
        clave = clave_nit(pendiente.numero) if empresa else clave_documento(pendiente.numero)
        consulta = self._consultas.get(rol)
        if consulta is None or consulta.empresa != empresa:
            consulta = self._consultas[rol] = _Consulta(clave, False, empresa=empresa)
        consulta.verificada = True
        campo_tipo, primera = f"tipo_documento_{rol}", self._primera(f"tipo_documento_{rol}")
        if tipo and pendiente.inferido and tipo != pendiente.tipo:
            self._ops[campo_tipo] = [o for o in self._ops.get(campo_tipo, []) if o.fuente != DERIVADO]
            for campo in (f"documento_{rol}", f"nombre_{rol}"):
                self._elegidos.pop(campo, None)
            self._agregar_registro(campo_tipo, tipo)
            self._hallazgos.append((f"verificacion:tipo_del_registro:{rol}", None))
        elif tipo and (primera is None or normalizar_tipo(primera.valor) != tipo):
            self._agregar_registro(campo_tipo, tipo)
        if tipo and normalizar_tipo(self._primera(campo_tipo).valor) == tipo:
            self._confirmados.add(campo_tipo)
        campo_nombre = f"nombre_{rol}"
        reordenado = None if empresa or rol in self._nombre_de_fuente else _en_orden_del_registro(nombre, referencia)
        if reordenado and colapsar_espacios(plegar(reordenado)) != colapsar_espacios(plegar(nombre)):
            self._ops[campo_nombre] = [o for o in self._ops.get(campo_nombre, []) if o.fuente == REGISTRO_PUBLICO]
            self._elegidos.pop(campo_nombre, None)
            self._agregar_registro(campo_nombre, reordenado)
            self._hallazgos.append((f"verificacion:nombre_del_registro:{campo_nombre}", None))
        self._confirmados.add(campo_nombre)

    @staticmethod
    def _efectos(pendiente: _PorVerificar) -> None:
        for efecto in pendiente.efectos:
            efecto()

    def _correo_del_remitente(self) -> None:
        canal, registro = self._opcion_canal, self._correo_registro
        habitual = self._correo_habitual()
        elegido: Opcion | None = None
        if registro or habitual:
            referencia = registro or habitual[0]
            de_la_entidad = canal is not None and self._sin_vinculo != BUZON_SIN_VINCULO and (
                mismo_dominio(canal.valor, referencia) is not False or misma_raiz(canal.valor, referencia))
            # Con historia, el más usado acierta más que el canal en los cuatro conjuntos reales: 25 contra 5.
            if canal is not None and habitual is not None and canal.valor.strip().lower() != habitual[0]:
                elegido = self._por_costumbre(canal, *habitual)
                if de_la_entidad:
                    opciones = self._opciones_revision.setdefault("correo_remitente", [elegido.valor])
                    if canal.valor not in opciones:
                        opciones.append(canal.valor)
            elif canal is not None and (de_la_entidad or habitual is not None):
                elegido = canal
                opciones = [canal.valor]
                for otro in (habitual and habitual[0], registro):
                    if otro and str(otro).strip().lower() not in {o.strip().lower() for o in opciones}:
                        opciones.append(str(otro))
                if len(opciones) > 1:
                    self._opciones_revision["correo_remitente"] = opciones
            elif habitual is not None:
                elegido = self._por_costumbre(canal, *habitual)
            else:
                citado = None if self._correo_escrito(str(registro)) else \
                    self._correo_citado(lambda c: mismo_dominio(c, registro) is True)
                elegido = (citado
                           or Opcion(str(registro), INSTITUCIONAL, INSTITUCIONAL,
                                     evidencia_sistema(FRAGMENTO_INSTITUCIONAL, str(registro)),
                                     self._registrada("correo_remitente", str(registro))))
            if canal is not None and elegido is not canal and not de_la_entidad:
                self._hallazgos.append(("correo_del_canal_es_de_un_tercero", None))
                # El buzón es el que usa la entidad y el correo registrado es de otra organización: lo elige una persona.
                if self._nit_por_buzon and not elegido.advertencia:
                    elegido = replace(elegido, advertencia="varios_correos_registrados")
                if self._sin_vinculo or self._nit_por_buzon:
                    opciones = self._opciones_revision.setdefault("correo_remitente", [elegido.valor])
                    if canal.valor not in opciones:
                        opciones.append(canal.valor)
        elif canal is not None and not self._canal_digitado:
            palabras = self._palabras_del_nombre("remitente")
            largas = [p for p in palabras if len(p) >= 4]
            if largas and _palabras_en_correo(canal.valor, largas) < 2 and not self._buzon_propio(canal.valor, palabras):
                elegido = self._correo_citado(lambda c: _palabras_en_correo(c, largas) >= 2)
                if elegido is not None:
                    self._hallazgos.append(("correo_del_canal_es_de_un_tercero", None))
                    if _palabras_en_correo(elegido.valor, palabras) < len(set(palabras)):
                        elegido = replace(elegido, advertencia="correo_con_parte_del_nombre")
        if elegido is None:
            return
        if elegido is canal and self._sin_vinculo:
            elegido = replace(canal, advertencia=self._sin_vinculo)
        prioridad = self._esquema.campos["correo_remitente"].prioridad
        resto = [o for o in self._ops.get("correo_remitente", [])
                 if o is not elegido and o.fuente not in (CANAL, INSTITUCIONAL)
                 and prioridad(o.fuente) > prioridad(elegido.fuente)]
        self._ops["correo_remitente"] = [elegido, *resto]
        self._elegidos.pop("correo_remitente", None)

    # Saber el nombre y el documento de una persona no da su contacto: un correo distinto del registrado lo confirma alguien.
    def _correo_de_persona_registrada(self) -> None:
        canal, consulta = self._opcion_canal, self._consultas.get("remitente")
        registrado = self._correo_persona.get("remitente")
        if canal is None or self._canal_digitado or not registrado or consulta is None or consulta.empresa \
                or not consulta.confirma or canal.valor.strip().lower() == registrado:
            return
        mismo = consulta is self._consultas.get("afectado")
        for campo in ("correo_remitente", "correo_afectado") if mismo else ("correo_remitente",):
            elegido = self._elegir(campo)
            valor = (elegido.resultado.normalizado or elegido.opcion.valor).lower() if elegido else None
            if valor == canal.valor.strip().lower():
                if "contacto_distinto_al_registrado" in elegido.advertencias:
                    elegido.advertencias.remove("contacto_distinto_al_registrado")
                self._advertir(campo, CORREO_NO_REGISTRADO)
                self._opciones_revision[campo] = [valor, registrado]
                self._hallazgos.append((f"{campo}:{CORREO_NO_REGISTRADO}", None))

    def _correo_habitual(self) -> tuple[str, int, int] | None:
        uso = [(u.correo, u.recientes) for u in self._correos_radicados if u.recientes]
        total = sum(veces for _, veces in uso)
        if total < _RADICADOS_PARA_COSTUMBRE or self._canal_digitado:
            return None
        buzon = (self._canal or "").strip().lower()
        correo, veces = max(uso, key=lambda u: (u[1], u[0] == buzon))
        return correo, veces, total

    def _por_costumbre(self, canal: Opcion | None, correo: str, veces: int, total: int) -> Opcion:
        buzon = canal.valor.strip().lower() if canal is not None else None
        elegido = Opcion(correo, INSTITUCIONAL, INSTITUCIONAL, evidencia_sistema(FRAGMENTO_INSTITUCIONAL, correo),
                         self._registrada("correo_remitente", correo))
        self._hallazgos.append(("correo_habitual_de_la_entidad", None))
        if veces < _COSTUMBRE_FIRME * total:
            elegido = replace(elegido, advertencia="varios_correos_registrados")
            self._opciones_revision["correo_remitente"] = list(dict.fromkeys(
                [correo, *([buzon] if buzon else []),
                 *(u.correo for u in self._correos_radicados if u.recientes)][:5]))
        return elegido

    def _buzon_propio(self, correo: str, palabras: list[str]) -> bool:
        nombre = " ".join(palabras)
        visible = self._canal_nombre or ""
        return (_correo_abreviado(correo, palabras) or bool(visible) and not es_razon_social(visible)
                and (nombre_abreviado_de(visible, nombre) or nombre_abreviado_de(nombre, visible)))

    def _correo_citado(self, condicion) -> Opcion | None:
        for f in self._fragmentos:
            for m in _CORREO_EN_TEXTO.finditer(f.texto):
                correo = m.group(0).strip(".")
                if condicion(correo):
                    evidencia = Evidencia(fragmento_id=f.id, documento_nombre=f.documento_nombre, pagina=f.pagina,
                                          cita=correo)
                    return Opcion(correo, DOCUMENTO, "regla", evidencia, self._cf.documento_regla, leida=leida(f))
        return None

    def _palabras_del_nombre(self, rol: str) -> list[str]:
        elegido = self._elegir(f"nombre_{rol}")
        nombre = elegido.resultado.normalizado if elegido else None
        return [p for p in re.findall(r"[a-z]+", plegar(nombre or "")) if p not in _palabras_nombre_omitidas()]

    def _empresa_por_nombre(self) -> None:
        nombre = self._nombre_solicitud("remitente", NIT) or self._nombre_del_encabezado()
        if not nombre or (not es_razon_social(nombre) and not _RE_JUNTA.search(nombre)):
            return
        junta = junta_por_nombre(nombre)
        if junta is not None:
            self._derivar("documento_remitente", f"{NIT} {clave_nit(junta.nit)}", ("nombre_remitente",),
                          "junta_del_catalogo")
            return
        registradas = getattr(self._fuente, "empresas_registradas", None) if self._fuente else None
        if registradas is None:
            return
        _, empresas = self._consultar(registradas)
        iguales = {clave_nit(e.nit) for e in empresas or [] if e.razon_social
                   and contrastar_nombres(nombre, e.razon_social, razon_social=True) == IGUAL}
        if len(iguales) == 1:
            self._derivar("documento_remitente", f"{NIT} {iguales.pop()}", ("nombre_remitente",),
                          "entidad_registrada_con_ese_nombre")

    def _razon_social_junto_al_nit(self, opcion: Opcion) -> None:
        if self._primera("nombre_remitente") is not None or opcion.fuente != DOCUMENTO:
            return
        cita = opcion.evidencia.cita or ""
        m = _FORMA_ANTES_DEL_NIT.search(cita)
        if m is None:
            return
        inicio = max(cita.rfind("\n", 0, m.start()), cita.rfind(":", 0, m.start())) + 1
        if not re.search(r"[^\W\d_]{2}", cita[inicio:m.start()]):
            return
        razon = " ".join(cita[inicio:m.end("forma")].split()).strip(" ,;-")
        self._agregar("nombre_remitente", Opcion(razon, DOCUMENTO, "regla", opcion.evidencia, self._cf.documento_regla,
                                                 leida=opcion.leida, advertencia="razon_social_junto_al_nit"))

    def _entidad_del_buzon(self) -> tuple[EmpresaInstitucional, tuple[Fragmento, str]] | None:
        registradas = getattr(self._fuente, "empresas_registradas", None) if self._fuente else None
        if registradas is None or not self._canal or self._canal_digitado or not self._fragmentos:
            return None
        _, empresas = self._consultar(registradas)
        del_dominio = [e for e in empresas or [] if e.razon_social and mismo_dominio(self._canal, e.correo)]
        for corta in (False, True):
            candidatas = [(e, m) for e in del_dominio if (m := _mencion(e.razon_social, self._fragmentos, corta))]
            if candidatas:
                return candidatas[0] if len({clave_nit(e.nit) for e, _ in candidatas}) == 1 else None
        return None

    def _persona_citada_desde_buzon_de_entidad(self) -> None:
        primera = self._primera("documento_remitente")
        if primera is None or primera.fuente != DOCUMENTO or self._tipo_de(primera) == NIT:
            return
        afectado = self._elegir("documento_afectado")
        if afectado and clave_documento(primera.valor) == clave_documento(afectado.resultado.normalizado or ""):
            return
        entidad = self._entidad_del_buzon()
        if entidad is None:
            return
        self._ops["documento_remitente"] = [o for o in self._ops.get("documento_remitente", [])
                                            if o.fuente != DOCUMENTO]
        self._ops["nombre_remitente"] = [o for o in self._ops.get("nombre_remitente", []) if o.fuente != DOCUMENTO]
        self._elegidos.pop("documento_remitente", None)
        self._elegidos.pop("nombre_remitente", None)
        self._hallazgos.append(("remitente_es_la_entidad_del_buzon", None))
        self._registrar_entidad(*entidad)

    def _registrar_entidad(self, empresa: EmpresaInstitucional, mencion: tuple[Fragmento, str]) -> None:
        fragmento, cita = mencion
        evidencia = Evidencia(fragmento_id=fragmento.id, documento_nombre=fragmento.documento_nombre,
                              pagina=fragmento.pagina, cita=cita)
        self._agregar("nombre_remitente", Opcion(cita, DOCUMENTO, "regla", evidencia, self._cf.documento_regla,
                                                 leida=leida(fragmento)))
        self._derivar("documento_remitente", f"{NIT} {clave_nit(empresa.nit)}", ("nombre_remitente",),
                      "entidad_del_buzon")
        self._nit_por_mencion = clave_nit(empresa.nit)

    def _empresa_por_su_buzon(self) -> None:
        consulta = getattr(self._fuente, "entidades_del_correo", None) if self._fuente else None
        if consulta is None or not self._canal or self._canal_digitado or self._rol_citado() in _ROLES_DE_TERCERO:
            return
        exito, usos = self._consultar(lambda: consulta(self._canal))
        if not exito or not usos:
            return
        nit, veces = usos[0]
        total = sum(n for _, n in usos)
        if total < _MINIMO_DEL_BUZON or veces < _PROPORCION_DEL_BUZON * total:
            return
        exito, empresa = self._consultar(lambda: self._fuente.empresa(nit))
        if exito and empresa is not None:
            self._nit_por_buzon = clave_nit(empresa.nit)
            self._derivar("documento_remitente", f"{NIT} {self._nit_por_buzon}", ("correo_remitente",),
                          "buzon_de_la_entidad")

    def _empresa_por_dominio_y_mencion(self) -> None:
        entidad = self._entidad_del_buzon()
        if entidad is None:
            return
        self._registrar_entidad(*entidad)

    def _persona_sin_documento_como_afectado(self) -> None:
        personal = bool(self._canal) and es_dominio_publico(self._canal)
        if self._canal_digitado or not self._canal_nombre or self._rol_citado() == "apoderado" or not personal:
            return
        nombres = [self._canal_nombre, *(o.valor for o in self._ops.get("nombre_remitente", []))]
        if any(es_razon_social(n) or _RE_JUNTA.search(n) for n in nombres if n):
            return
        if not validar("nombre_persona", self._canal_nombre).utilizable:
            return
        afectado = self._elegir("documento_afectado")
        if afectado is None or self._nombre_solicitud("afectado", None) is None:
            return
        self._por_convencion = True
        self._derivar("documento_remitente", afectado.opcion.valor, ("documento_afectado",),
                      "registrado_como_afectado")
        self._advertir("documento_remitente", "remitente_registrado_como_afectado")

    def _afectado_por_nombre_del_buzon(self) -> None:
        if not self._canal_nombre or self._canal_digitado:
            return
        afectado = self._elegir("documento_afectado")
        nombre = self._nombre_solicitud("afectado", None)
        if afectado and nombre and nombre_abreviado_de(self._canal_nombre, nombre):
            self._derivar("documento_remitente", afectado.opcion.valor, ("documento_afectado",), "buzon_del_afectado")
            self._advertir("documento_remitente", "remitente_por_nombre_del_buzon")

    def _otra_ubicacion(self, validador: str, opcion: Opcion) -> bool:
        if validador not in _LECTURA_SENSIBLE:
            return False
        origen = next((f for f in self._fragmentos if f.id == opcion.evidencia.fragmento_id), None)
        for f in self._fragmentos:
            if f.id == opcion.evidencia.fragmento_id:
                continue
            if opcion.leida and leida(f) and origen is not None and \
                    (f.documento_id, f.pagina) == (origen.documento_id, origen.pagina):
                continue
            if valor_en_cita(validador, opcion.valor, f.texto):
                return True
        return False

    def _rol_citado(self) -> str | None:
        """Relación del remitente que el documento dice con cita (p. ej. 'en calidad de apoderado')."""
        for opcion in self._ops.get("tipo_remitente", []):
            if opcion.fuente == DOCUMENTO:
                resultado = validar("tipo_remitente", opcion.valor)
                if resultado.utilizable:
                    return resultado.normalizado
        return None

    def _copiar_afectado(self) -> None:
        consulta = self._consultas.get("afectado")
        if consulta:
            self._consultas["remitente"] = consulta
        if "afectado" in self._correo_persona:
            self._correo_persona["remitente"] = self._correo_persona["afectado"]
        if "nombre_afectado" in self._referencias:
            self._referencias["nombre_remitente"] = self._referencias["nombre_afectado"]
            self._elegidos.pop("nombre_remitente", None)
        nombre_afectado = self._nombre_solicitud("afectado", None)
        if "afectado" in self._nombre_de_fuente or self._por_convencion:
            self._ops["nombre_remitente"] = []
            self._elegidos.pop("nombre_remitente", None)
        elif nombre_afectado:
            self._ops["nombre_remitente"] = [
                o for o in self._ops.get("nombre_remitente", [])
                if contrastar_nombres(o.valor, nombre_afectado) not in (PARCIAL, CERCANO)]
            self._elegidos.pop("nombre_remitente", None)
        for dato in (*_CONTACTO_DEL_TEXTO, "direccion", "departamento", "municipio"):
            if self._primera(f"{dato}_remitente") and not any(
                    o.fuente in (FORMULARIO, DOCUMENTO) for o in self._ops.get(f"{dato}_afectado", [])):
                propias = [o for o in self._ordenadas(f"{dato}_remitente") if o.fuente in (FORMULARIO, DOCUMENTO)]
                if propias:
                    self._agregar(f"{dato}_afectado", propias[0])
                elif dato == "correo" and self._opcion_canal is not None and not self._por_convencion:
                    self._derivar("correo_afectado", self._opcion_canal.valor, ("correo_remitente", "documento_remitente"),
                                  "correo_de_quien_envia")
        self._buzon_del_afectado()
        self._ubicacion("afectado")
        for dato in ("tipo_documento", "nombre", *_CONTACTO):
            origen = self._elegir(f"{dato}_afectado")
            destino = f"{dato}_remitente"
            if origen and DERIVADO in self._esquema.campos[destino].fuentes:
                self._derivar(destino, origen.resultado.normalizado or origen.opcion.valor,
                              (f"{dato}_afectado", "documento_remitente"), "copiado_del_afectado")
                if dato in _CONTACTO and dato != "correo":
                    self._ops[destino] = [o for o in self._ops[destino] if o.fuente in (FORMULARIO, DERIVADO)]
                    self._elegidos.pop(destino, None)

    def _buzon_del_afectado(self) -> None:
        canal = self._opcion_canal
        if canal is None or self._por_convencion or self._canal_digitado or not es_dominio_publico(canal.valor) \
                or not validar("correo_persona", canal.valor).valido:
            return
        self._ops["correo_afectado"] = [o for o in self._ops.get("correo_afectado", []) if o.fuente == FORMULARIO]
        self._derivar("correo_afectado", canal.valor, ("correo_remitente", "documento_remitente"), "correo_de_quien_envia")
        self._elegidos.pop("correo_afectado", None)

    def _ubicacion(self, rol: str) -> None:
        """Un municipio que existe en un solo departamento dice también el departamento, y los dos, el país."""
        campo, origen = f"departamento_{rol}", f"municipio_{rol}"
        self._municipio_junto_a_la_direccion(rol)
        self._municipio_unico(rol)
        if not self._ops.get(campo) and DERIVADO in self._esquema.campos[campo].fuentes:
            for opcion in self._ordenadas(origen):
                municipio = validar("municipio", opcion.valor).normalizado
                if municipio and re.fullmatch(r"\d{5}", municipio):
                    self._derivar(campo, municipio[:2], (origen,), "departamento_del_municipio")
                    break
        self._pais(rol)

    def _municipio_junto_a_la_direccion(self, rol: str) -> None:
        campo = f"municipio_{rol}"
        direccion = self._elegir(f"direccion_{rol}")
        if direccion is None or self._ops.get(campo) or DOCUMENTO not in self._esquema.campos[campo].fuentes:
            return
        departamento = self._departamento_de(rol)
        hallados: dict[str, tuple[Fragmento, str, str]] = {}
        for f in self._repeticiones.de("direccion", direccion.opcion.valor):
            for linea in f.texto.splitlines():
                for inicio, fin in posiciones_de_direccion(linea, direccion.opcion.valor):
                    if lugar := lugar_junto(linea, inicio, fin, departamento):
                        hallados.setdefault(lugar[0], (f, lugar[1], lugar[2]))
        if len(hallados) != 1:
            return
        f, cita, valor = next(iter(hallados.values()))
        evidencia = Evidencia(fragmento_id=f.id, documento_nombre=f.documento_nombre, pagina=f.pagina, cita=cita)
        self._agregar(campo, Opcion(valor, DOCUMENTO, "regla", evidencia, self._cf.documento_regla))

    def _municipio_unico(self, rol: str) -> None:
        campo = f"municipio_{rol}"
        if self._ops.get(campo) or DERIVADO not in self._esquema.campos[campo].fuentes:
            return
        departamento = self._elegir(f"departamento_{rol}")
        codigo = departamento.resultado.normalizado if departamento else None
        propios = municipios_de(codigo) if codigo else []
        if len(propios) == 1:
            self._derivar(campo, propios[0], (f"departamento_{rol}",), "municipio_unico_del_departamento")

    def _ubicacion_de_quien_envia(self) -> None:
        """Sin más datos, el municipio y la dirección de quien envía se proponen para la persona afectada, a confirmar."""
        if self._ops.get("municipio_afectado") or self._ops.get("departamento_afectado") \
                or any(DERIVADO not in self._esquema.campos[c].fuentes for c in ("municipio_afectado", "departamento_afectado")):
            return
        municipio = self._elegir("municipio_remitente")
        codigo = municipio.resultado.normalizado if municipio else None
        if not codigo or not re.fullmatch(r"\d{5}", codigo):
            return
        departamento = self._elegir("departamento_remitente")
        dpto = departamento.resultado.normalizado if departamento else None
        tipo = self._elegir("tipo_remitente")
        documento = self._primera("documento_remitente")
        propuesta = not ((tipo and tipo.resultado.normalizado == "afectado")
                         or (documento and documento.regla == "mismo_documento_que_el_afectado"))
        direccion = self._elegir("direccion_remitente")
        pares = [("municipio_afectado", codigo, "municipio_remitente"),
                 ("departamento_afectado", dpto or codigo[:2], "departamento_remitente")]
        if direccion and self._elegir("direccion_afectado") is None:
            pares.append(("direccion_afectado", direccion.resultado.normalizado or direccion.opcion.valor,
                          "direccion_remitente"))
        for campo, valor, origen in pares:
            self._derivar(campo, valor, (origen,), "ubicacion_de_quien_envia")
            if propuesta:
                self._advertir(campo, "ubicacion_de_quien_envia")
        self._pais("afectado")

    def _telefono_de_quien_envia(self) -> None:
        if DERIVADO not in self._esquema.campos["telefono_afectado"].fuentes or self._elegir("telefono_afectado"):
            return
        telefono = self._elegir("telefono_remitente")
        if telefono is None:
            return
        tipo = self._elegir("tipo_remitente")
        if not (tipo and tipo.resultado.normalizado == "afectado"):
            return  # el teléfono de un tercero no es el de la persona (38 de 38 radicados reales)
        self._derivar("telefono_afectado", telefono.resultado.normalizado or telefono.opcion.valor,
                      ("telefono_remitente",), "contacto_de_quien_envia")

    def _pais(self, rol: str) -> None:
        campo = f"pais_{rol}"
        if self._ops.get(campo) or DERIVADO not in self._esquema.campos[campo].fuentes:
            return
        for origen in (f"municipio_{rol}", f"departamento_{rol}"):
            if self._elegir(origen):
                self._derivar(campo, "CO", (origen,), "pais_por_la_ubicacion")
                return
        if rol != "afectado":
            return
        remitente = self._elegir("pais_remitente")
        if remitente and remitente.resultado.normalizado == "CO":
            self._derivar(campo, "CO", ("pais_remitente",), "pais_del_remitente")
            return
        tipo = self._elegir("tipo_documento_afectado")
        if tipo and tipo.resultado.normalizado in _DOCUMENTOS_COLOMBIANOS:
            self._derivar(campo, "CO", ("tipo_documento_afectado",), "pais_por_el_documento")

    def _elegir(self, campo: str) -> _Eleccion | None:
        if campo in self._elegidos:
            return self._elegidos[campo]
        self._elegidos[campo] = None
        d = self._esquema.campos[campo]
        contexto = {"hoy": self._hoy.isoformat()} if self._hoy else {}
        for clave, dependencia in d.contexto.items():
            previo = self._elegir(dependencia)
            if previo and previo.resultado.normalizado:
                contexto[clave] = previo.resultado.normalizado
        contexto.update({k: v for k, v in self._ctx_extra.get(campo, {}).items() if v})
        validas: list[tuple[Opcion, Resultado]] = []
        for opcion in self._ordenadas(campo):
            resultado = validar(d.validador, opcion.valor, contexto)
            if resultado.utilizable:
                validas.append((opcion, resultado))
            else:
                self._rechazar(campo, opcion, resultado)
        if not validas:
            return None
        if d.validador == "genero":
            validas = _genero_mas_respaldado(validas)
        confirma_prellenado = self._con_el_prellenado(campo, validas)
        opcion, resultado = validas[0]
        if resultado.motivo == "fijo_sin_indicativo" and not self._de_la_fuente(opcion):
            completo = completar_indicativo(resultado.normalizado, self._departamento_de(campo.rpartition("_")[2]))
            if completo:
                resultado = validar(d.validador, completo)
        coincide = opcion.fuente == DOCUMENTO and (any(
            o.fuente == DOCUMENTO and not (o.leida and opcion.leida)
            and _comparable(d.validador, r) == _comparable(d.validador, resultado) for o, r in validas[1:])
            or self._otra_ubicacion(d.validador, opcion))
        apariciones = self._repeticiones.de(d.validador, resultado.normalizado, opcion.valor)
        eleccion = _Eleccion(opcion, resultado, list(self._advertencias.get(campo, [])), coincide, apariciones)
        if opcion.fuente == DOCUMENTO and len(eleccion.documentos) > 1 or confirma_prellenado:
            eleccion.coincide_documento = True
        if resultado.severidad == REVISION and resultado.motivo:
            if resultado.motivo in REVISIONES_DE_FORMA and self._de_la_fuente(opcion):
                self._hallazgos.append((f"fuente:forma_registrada:{campo}:{resultado.motivo}", None))
            else:
                eleccion.advertencias.append(resultado.motivo)
        if opcion.dudosa and len(eleccion.documentos) < 2 and all(f.requiere_revision for f in apariciones):
            eleccion.advertencias.append("lectura_dudosa")
        self._discrepancias(campo, eleccion, validas[1:])
        self._genero_contradicho(campo, eleccion, validas[1:])
        self._contacto_distinto(campo, eleccion, validas[1:])
        self._varios_en_la_cita(campo, eleccion)
        self._correo_de_otra_persona(campo, eleccion)
        self._correo_distinto_del_registrado(campo, eleccion)
        self._contacto_sin_contraste(campo, eleccion, validas[1:])
        referencia = self._referencias.get(campo)
        if referencia and opcion.fuente == INSTITUCIONAL:
            self._confirmados.add(campo)
        elif referencia:
            razon_social = contexto.get("tipo_documento") in TIPOS_EMPRESA or es_razon_social(referencia)
            contraste = contrastar_nombres(resultado.normalizado or opcion.valor, referencia, razon_social)
            if contraste == IGUAL:
                self._confirmados.add(campo)
            else:
                eleccion.advertencias.append(_ADVERTENCIA_NOMBRE[contraste])
        sobra = _RESUELTA_AL_CONFIRMAR.get(campo) if campo in self._confirmados else None
        if sobra in eleccion.advertencias:
            eleccion.advertencias.remove(sobra)
        if opcion.advertencia and campo not in self._confirmados:
            eleccion.advertencias.append(opcion.advertencia)
        if d.validador == "tipo_evento" and opcion.fuente == DOCUMENTO and "numero_siniestro" not in self._confirmados:
            eleccion.advertencias.append("evento_sin_siniestro_confirmado")
        self._nombre_sin_su_documento(campo, eleccion)
        self._elegidos[campo] = eleccion
        return eleccion

    def _nombre_sin_su_documento(self, campo: str, eleccion: _Eleccion) -> None:
        if campo != "nombre_remitente" or eleccion.opcion.fuente != DOCUMENTO or eleccion.opcion.metodo != "ia" \
                or eleccion.coincide_documento or campo in self._confirmados:
            return
        documento = self._primera("documento_remitente")
        if documento is None or documento.fuente not in (DOCUMENTO, FORMULARIO):
            eleccion.advertencias.append("nombre_sin_su_documento")

    def _con_el_prellenado(self, campo: str, validas: list[tuple[Opcion, Resultado]]) -> bool:
        # Un documento que dice lo mismo que el prellenado lo confirma con su evidencia; si dice otra cosa, se elige.
        if validas[0][0].fuente != PRELLENADO:
            return False
        validador = self._esquema.campos[campo].validador
        propio = _comparable(validador, validas[0][1])
        leidas = [(o, r) for o, r in validas[1:] if o.fuente == DOCUMENTO]
        igual = next(((o, r) for o, r in leidas if _comparable(validador, r) == propio), None)
        if igual is not None:
            validas.remove(igual)
            validas.insert(0, igual)
            return True
        otras = list(dict.fromkeys(r.normalizado for _, r in leidas if r.normalizado))
        if otras:
            self._opciones_revision[campo] = [validas[0][1].normalizado or validas[0][0].valor, *otras]
            self._advertencias.setdefault(campo, []).append(PRELLENADO_DISTINTO)
        return False

    def _departamento_de(self, rol: str) -> str | None:
        for campo in (f"departamento_{rol}", f"municipio_{rol}"):
            for opcion in self._ordenadas(campo):
                codigo = validar(campo.partition("_")[0], opcion.valor).normalizado or ""
                if re.fullmatch(r"\d{2}|\d{5}", codigo):
                    return codigo[:2]
        return None

    def _de_la_fuente(self, opcion: Opcion) -> bool:
        if opcion.fuente == INSTITUCIONAL:
            return True
        origen = self._elegidos.get(opcion.origenes[0]) if opcion.fuente == DERIVADO and opcion.origenes \
            and opcion.regla == _COPIADO_DEL_AFECTADO else None
        return origen is not None and origen.opcion.fuente == INSTITUCIONAL

    def _rechazar(self, campo: str, opcion: Opcion, resultado: Resultado) -> None:
        self._rechazados[campo] = resultado
        prefijo = {"ia": "ia", "regla": "reglas", INSTITUCIONAL: "fuente"}.get(opcion.metodo, opcion.metodo)
        if opcion.metodo == "ia":
            self._rechazos_ia.append(RechazoIA(campo, opcion.valor, f"ia:formato_invalido:{campo}", "formato_invalido",
                                               de_cita=False))
        else:
            self._hallazgos.append((f"{prefijo}:formato_invalido:{campo}", None))

    def _discrepancias(self, campo: str, eleccion: _Eleccion, otras: list[tuple[Opcion, Resultado]]) -> None:
        d = self._esquema.campos[campo]
        elegida = eleccion.opcion
        for opcion, resultado in otras:
            if opcion.fuente == CANAL or opcion.fuente == CLASIFICACION:
                continue
            if d.validador in _IDENTIDAD:
                if _comparable(d.validador, resultado) == _comparable(d.validador, eleccion.resultado):
                    continue
                if d.validador == "documento" and elegida.fuente == DOCUMENTO and opcion.fuente == DOCUMENTO \
                        and not self._otra_lectura_del_documento(campo, eleccion.resultado, opcion, resultado):
                    continue
                if d.validador in ("documento", "nit"):
                    tipo = "nit" if d.validador == "nit" else "documento"
                    self._hallazgos.append((f"discrepancia_{tipo}:{campo}", None))
                if elegida.fuente == DOCUMENTO and opcion.fuente == DOCUMENTO:
                    if self._mas_repetido(d.validador, eleccion, opcion, resultado):
                        continue
                    self._hallazgos.append((f"discrepancia_reglas:{campo}", self._topes.discrepancia_p1))
                    eleccion.advertencias.append("discrepancia_documento")
                else:
                    eleccion.advertencias.append(f"discrepancia_{opcion.fuente}")
            elif d.validador in _NOMBRES and {elegida.fuente, opcion.fuente} & {FORMULARIO, DOCUMENTO, PRELLENADO}:
                if contrastar_nombres(elegida.valor, opcion.valor) in (CERCANO, DISTINTO):
                    eleccion.advertencias.append(f"nombre_no_coincide_{opcion.fuente}")

    def _mas_repetido(self, validador: str, eleccion: _Eleccion, otra: Opcion, resultado: Resultado) -> bool:
        rivales = documentos(self._repeticiones.de(validador, resultado.normalizado, otra.valor))
        return len(eleccion.documentos) > max(1, len(rivales))

    def _contacto_repetido(self, campo: str, eleccion: _Eleccion) -> bool:
        """En varios documentos, y sin otro del mismo tipo junto a la persona que se repita tanto."""
        dato, _, rol = campo.rpartition("_")
        veces = len(eleccion.documentos)
        if dato == "municipio" or veces < 2:
            return False
        if dato not in _CONTACTO_DEL_TEXTO:
            return True
        validador = self._esquema.campos[campo].validador
        persona = [f for nombre in (f"documento_{rol}", f"nombre_{rol}") for o in self._ops.get(nombre, [])
                   for f in self._repeticiones.de(self._esquema.campos[nombre].validador, o.valor)]
        rivales = self._repeticiones.otros_contactos(validador, eleccion.resultado.normalizado or eleccion.opcion.valor, persona)
        return all(len(documentos(self._repeticiones.de(validador, r))) < veces for r in rivales)

    def _correo_distinto_del_registrado(self, campo: str, eleccion: _Eleccion) -> None:
        registrado = self._correo_persona.get("afectado")
        if campo != "correo_afectado" or not registrado or eleccion.opcion.fuente not in (DOCUMENTO, DERIVADO):
            return
        valor = eleccion.resultado.normalizado or eleccion.opcion.valor
        if valor.strip().lower() != registrado.strip().lower():
            self._opciones_revision[campo] = [valor, registrado]
            eleccion.advertencias.append("contacto_distinto_al_registrado")

    def _contacto_sin_contraste(self, campo: str, eleccion: _Eleccion, otras: list[tuple[Opcion, Resultado]]) -> None:
        if campo == "correo_remitente" or campo.rpartition("_")[0] not in ("telefono", "correo", "direccion", "municipio") \
                or eleccion.opcion.fuente != DOCUMENTO:
            return
        valor = eleccion.resultado.normalizado or eleccion.opcion.valor
        if "contacto_distinto_al_registrado" in eleccion.advertencias:
            return
        confirmado = any(o.fuente != DOCUMENTO for o, _ in otras) or (
            self._opcion_canal is not None and valor.lower() == self._opcion_canal.valor.strip().lower())
        if valor.lower() in self._correos_con_nombre:
            return
        if not confirmado and not self._contacto_repetido(campo, eleccion):
            eleccion.advertencias.append("contacto_solo_en_la_solicitud")

    def _contacto_distinto(self, campo: str, eleccion: _Eleccion, otras: list[tuple[Opcion, Resultado]]) -> None:
        """La solicitud trae un teléfono o un correo y la fuente tiene otro: puede haber cambiado o ser de otro uso."""
        dato, _, rol = campo.rpartition("_")
        entidad = self._es_entidad(rol)
        if dato not in (*_CONTACTO_DEL_TEXTO, *(("direccion",) if entidad else ())) \
                or eleccion.opcion.fuente not in (DOCUMENTO, INSTITUCIONAL):
            return
        propio = eleccion.resultado.normalizado or eleccion.opcion.valor
        distintos = [r.normalizado or o.valor for o, r in otras
                     if {o.fuente, eleccion.opcion.fuente} == {DOCUMENTO, INSTITUCIONAL}]
        distintos = [v for v in dict.fromkeys(distintos) if not _mismo_contacto(dato, v, propio)]
        if distintos:
            self._opciones_revision[campo] = [propio, *distintos]
            if eleccion.opcion.fuente == INSTITUCIONAL and (dato == "telefono" or entidad):
                self._hallazgos.append((f"fuente:contacto_distinto:{campo}", None))
            else:
                eleccion.advertencias.append("contacto_distinto_al_registrado")

    def _varios_en_la_cita(self, campo: str, eleccion: _Eleccion) -> None:
        dato = campo.rpartition("_")[0]
        if dato not in _CONTACTO_DEL_TEXTO or eleccion.opcion.fuente != DOCUMENTO:
            return
        propio = eleccion.resultado.normalizado or eleccion.opcion.valor
        otros = [v for v in _otros_en_la_cita(dato, self._esquema.campos[campo].validador, propio,
                                              eleccion.opcion.evidencia.cita or "")
                 if not _mismo_contacto(dato, v, propio)]
        if otros:
            self._opciones_revision[campo] = list(dict.fromkeys([*(self._opciones_revision.get(campo) or [propio]),
                                                                 *otros]))

    def _correo_de_otra_persona(self, campo: str, eleccion: _Eleccion) -> None:
        if campo != "correo_afectado" or eleccion.opcion.fuente not in (DOCUMENTO, DERIVADO):
            return
        correo = eleccion.resultado.normalizado or eleccion.opcion.valor
        if _nombre_en_correo(correo, self._palabras_del_nombre("afectado")):
            return
        afectado = self._nombre_solicitud("afectado", None) or self._referencias.get("nombre_afectado") or ""
        for opcion in self._ops.get("nombre_remitente", []):
            nombre = opcion.valor
            if es_razon_social(nombre) or (afectado and contrastar_nombres(nombre, afectado) != DISTINTO):
                continue
            palabras = [p for p in re.findall(r"[a-z]+", plegar(nombre)) if p not in _palabras_nombre_omitidas()]
            if _nombre_en_correo(correo, palabras):
                eleccion.advertencias.append("correo_de_otra_persona")
                return

    def _es_entidad(self, rol: str) -> bool:
        consulta = self._consultas.get(rol)
        return rol == "remitente" and consulta is not None and consulta.empresa and consulta.encontrado

    def _otra_lectura_del_documento(self, campo: str, elegido: Resultado, opcion: Opcion, resultado: Resultado) -> bool:
        a, b = _comparable("documento", elegido), _comparable("documento", resultado)
        if not (a_una_edicion(a, b) or (campo == "documento_afectado"
                                        and _ETIQUETA_AFECTADO.search(opcion.evidencia.cita or ""))):
            return False
        rol = campo.removeprefix("documento_")
        nombre = self._nombre_solicitud(rol, None)
        if not nombre or self._fuente is None:
            return True
        try:
            otras = self._fuente.personas(b)
        except Exception:  # noqa: BLE001 - sin fuente no se puede descartar: queda la discrepancia
            return True
        return not any(p.nombre and contrastar_nombres(nombre, p.nombre) == DISTINTO for p in otras)

    def _confianza(self, campo: str) -> float:
        if campo in self._confianzas:
            return self._confianzas[campo]
        self._confianzas[campo] = 0.0
        eleccion = self._elegidos.get(campo)
        if eleccion is None:
            return 0.0
        opcion = eleccion.opcion
        confianza = opcion.confianza
        if opcion.fuente == DERIVADO and opcion.origenes:
            confianza = min(self._confianza(o) for o in opcion.origenes)
            if opcion.regla == _GENERO_POR_NOMBRE:
                confianza = min(confianza, self._cf.genero_por_nombre)
        if eleccion.coincide_documento:
            confianza = max(confianza, self._cf.documento_muy_repetido if len(eleccion.documentos) > 2
                            else self._cf.documento_coincide)
        if self._confirmado(campo) and eleccion.resultado.valido:
            confianza = max(confianza, self._cf.confirmado_institucional)
        elif opcion.leida and not eleccion.coincide_documento and \
                self._esquema.campos[campo].validador in _LECTURA_SENSIBLE:
            confianza = min(confianza, self._cf.lectura_sin_confirmar)
            d = self._esquema.campos[campo]
            if d.validador in _CRITICOS_LECTURA and d.sgdea:
                self._hallazgos.append((f"lectura_sin_confirmar:{campo}", None))
        if opcion.fuente == DERIVADO and opcion.regla == _COPIADO_DEL_AFECTADO:
            confianza = min(confianza, self._confianza("documento_remitente"))
        if eleccion.resultado.severidad == REVISION:
            confianza = min(confianza, self._cf.aviso)
        for rol in _ROLES:
            consulta = self._consultas.get(rol)
            no_encontrada_empresa = consulta is not None and consulta.empresa and not consulta.encontrado
            if campo == f"documento_{rol}" and consulta and not consulta.confirma and not no_encontrada_empresa \
                    and consulta.encontrado:
                confianza = min(confianza, self._cf.no_confirmado)
            if campo == f"documento_{rol}" and no_encontrada_empresa and not consulta.confirma and not consulta.verificada:
                confianza = min(confianza, self._cf.entidad_sin_registro)
        if eleccion.advertencias:
            confianza = min(confianza, *(self._cf.aviso if a in _AVISOS else self._cf.revision
                                         for a in eleccion.advertencias))
        self._confianzas[campo] = round(confianza, 4)
        return self._confianzas[campo]

    def _confirmado(self, campo: str) -> bool:
        if campo in self._confirmados:
            return True
        for rol in _ROLES:
            consulta = self._consultas.get(rol)
            if campo == f"documento_{rol}" and consulta and consulta.confirma:
                eleccion = self._elegidos.get(campo)
                valor = separar_tipo(eleccion.opcion.valor)[1] if eleccion else ""
                clave = clave_nit(valor) if eleccion and eleccion.resultado.detalle.get("dv") else clave_documento(valor)
                return clave == consulta.clave
        return False

    def _estado(self, campo: str, tipo: TipoGestion) -> EstadoCampo:
        d = self._esquema.campos[campo]
        eleccion = self._elegidos.get(campo)
        obligatorio = tipo in d.obligatorio
        if eleccion is None:
            rechazado = self._rechazados.get(campo)
            return EstadoCampo(campo=campo, obligatorio=obligatorio, validacion=_validacion(rechazado))
        return EstadoCampo(
            campo=campo, obligatorio=obligatorio, valor=eleccion.resultado.normalizado,
            fuente=eleccion.opcion.fuente, metodo=eleccion.opcion.metodo,
            evidencia=self._escrito_igual(campo, eleccion) or eleccion.opcion.evidencia,
            derivado_de=list(eleccion.opcion.origenes),
            regla=eleccion.opcion.regla if eleccion.opcion.fuente == DERIVADO else None,
            validacion=_validacion(eleccion.resultado), confianza=self._confianza(campo),
            advertencias=list(dict.fromkeys(eleccion.advertencias)),
            opciones=self._opciones_de(campo, eleccion), documentos=eleccion.documentos)

    def _escrito_igual(self, campo: str, eleccion: _Eleccion) -> Evidencia | None:
        if eleccion.opcion.fuente not in (INSTITUCIONAL, REGISTRO_PUBLICO) \
                or eleccion.opcion.evidencia.fragmento_id not in _NOMBRES_EVIDENCIA:
            return None
        d = self._esquema.campos[campo]
        dato = campo.rpartition("_")[0]
        for opcion in self._ordenadas(campo):
            if opcion.fuente not in (DOCUMENTO, FORMULARIO) or opcion.dudosa:
                continue
            resultado = validar(d.validador, opcion.valor)
            if not resultado.utilizable:
                continue
            if dato in ("telefono", "direccion", "correo"):
                igual = _mismo_contacto(dato, resultado.normalizado or opcion.valor,
                                        eleccion.resultado.normalizado or eleccion.opcion.valor)
            elif d.validador in _NOMBRES:
                igual = contrastar_nombres(opcion.valor, eleccion.opcion.valor) == IGUAL
            else:
                igual = _comparable(d.validador, resultado) == _comparable(d.validador, eleccion.resultado)
            if igual:
                return opcion.evidencia
        return self._correo_escrito(eleccion.opcion.valor) if dato == "correo" else None

    def _opciones_de(self, campo: str, eleccion: _Eleccion) -> list[str]:
        if campo in self._opciones_revision:
            return list(self._opciones_revision[campo])
        d = self._esquema.campos[campo]
        if d.validador != "tipo_evento" or not eleccion.advertencias:
            return []
        sugerido = eleccion.resultado.normalizado or eleccion.opcion.valor
        return [sugerido, *(v for v in valores_catalogo()["tipo_evento"] if v != sugerido)]

    def _dato(self, campo: str) -> DatoExtraido:
        eleccion = self._elegidos[campo]
        return DatoExtraido(campo=campo, valor=eleccion.resultado.normalizado or eleccion.opcion.valor,
                            evidencia=eleccion.opcion.evidencia, metodo=eleccion.opcion.metodo, verificado=True)

    def _ordenadas(self, campo: str) -> list[Opcion]:
        d = self._esquema.campos[campo]
        metodo = {"ia": 0, "regla": 1}
        return sorted(self._ops.get(campo, []), key=lambda o: (d.prioridad(o.fuente), metodo.get(o.metodo, 2)))

    def _primera(self, campo: str) -> Opcion | None:
        return next(iter(self._ordenadas(campo)), None)

    def _agregar(self, campo: str, opcion: Opcion) -> None:
        if campo in CAMPOS_NOMBRE and opcion.fuente in (DOCUMENTO, FORMULARIO):
            limpio = limpiar_nombre(opcion.valor)
            if limpio and limpio != opcion.valor:
                opcion = replace(opcion, valor=limpio)
        if opcion.fuente in self._esquema.campos[campo].fuentes:
            self._ops.setdefault(campo, []).append(opcion)
            self._elegidos.pop(campo, None)

    def _agregar_institucional(self, campo: str, valor: str) -> None:
        if campo == "correo_afectado" and self._correo_escrito(valor) is None:
            return
        self._agregar(campo, Opcion(str(valor), INSTITUCIONAL, INSTITUCIONAL,
                                    evidencia_sistema(FRAGMENTO_INSTITUCIONAL, str(valor)), self._registrada(campo, valor)))

    def _correo_escrito(self, correo: str) -> Evidencia | None:
        patron = re.compile(rf"(?<![\w.+-]){re.escape(correo.strip())}(?![\w-]|\.\w)", re.IGNORECASE)
        for f in self._fragmentos:
            if m := patron.search(f.texto):
                return Evidencia(fragmento_id=f.id, documento_nombre=f.documento_nombre, pagina=f.pagina, cita=m.group(0))
        return None

    def _registrada(self, campo: str, valor: str) -> float:
        """Teléfono, correo y dirección registrados envejecen: la solicitud puede traer unos más recientes."""
        dato = campo.rpartition("_")[0]
        if dato == "correo" and self._correo_escrito(valor):
            return self._cf.documento_ia
        if dato == "departamento":
            return self._cf.departamento_registrado
        return self._cf.contacto_registrado if dato in _CONTACTO_QUE_CAMBIA else self._cf.institucional

    def _agregar_registro(self, campo: str, valor: str) -> None:
        self._agregar(campo, Opcion(str(valor), REGISTRO_PUBLICO, REGISTRO_PUBLICO,
                                    evidencia_sistema(FRAGMENTO_REGISTRO_PUBLICO, str(valor)), self._cf.registro_publico))

    def _derivar(self, campo: str, valor: str, origenes: tuple[str, ...], regla: str) -> None:
        self._agregar(campo, Opcion(valor, DERIVADO, DERIVADO, evidencia_sistema(FRAGMENTO_DERIVADO, valor), 0.0,
                                    origenes=origenes, regla=regla))

    def _advertir(self, campo: str, codigo: str) -> None:
        self._advertencias.setdefault(campo, []).append(codigo)
        if self._elegidos.get(campo):
            self._elegidos[campo].advertencias.append(codigo)

    def _tipo_de(self, opcion: Opcion) -> str | None:
        """Tipo escrito con el número ('CC 123') o la etiqueta que lo precede en la cita ('cédula 123')."""
        prefijo, numero = separar_tipo(opcion.valor)
        if prefijo:
            return prefijo
        if opcion.fuente != DOCUMENTO:
            return None
        return tipo_en_cita(opcion.evidencia.cita, numero) or self._tipo_junto_al_numero(numero)

    def _regla_del_tipo(self, opcion: Opcion, tipo: str) -> str:
        numero = separar_tipo(opcion.valor)[1]
        if opcion.fuente == FORMULARIO:
            return "tipo_escrito_con_el_numero"
        origen = self._primera(opcion.origenes[0]) if opcion.fuente == DERIVADO and opcion.origenes else opcion
        if origen is not None and origen.fuente in (DOCUMENTO, FORMULARIO) \
                and normalizar_tipo(tipo_en_cita(origen.evidencia.cita, numero)) == normalizar_tipo(tipo):
            return "tipo_escrito_con_el_numero"
        if opcion.fuente == DERIVADO and normalizar_tipo(tipo) == NIT:
            return "entidad_se_identifica_con_nit"
        if self._tipo_junto_al_numero(numero) == tipo:
            return "tipo_escrito_en_otra_parte"
        return "tipo_dado_con_el_numero"

    def _tipo_junto_al_numero(self, numero: str) -> str | None:
        """Una tabla cita la fila sin la etiqueta; el mismo número con su etiqueta en otra parte de la solicitud la dice."""
        tipos = {t for f in self._repeticiones.de("documento", numero) for linea in f.texto.splitlines()
                 if (t := tipo_en_cita(linea, numero))}
        return tipos.pop() if len(tipos) == 1 else None

    def _consultar(self, consulta: Callable[[], T]) -> tuple[bool, T | None]:
        """La fuente es externa: su caída no detiene el caso, solo baja la confianza. (éxito, resultado)."""
        if self._fuente is None:
            self._hallazgos.append(("fuente:no_configurada", self._topes.fuente_no_disponible))
            return False, None
        try:
            return True, consulta()
        except Exception as error:  # noqa: BLE001 - cualquier falla externa se trata igual
            log.warning("fuente institucional no disponible: %s", type(error).__name__)
            self._hallazgos.append(("fuente:no_disponible", self._topes.fuente_no_disponible))
            return False, None


def _genero_mas_respaldado(validas: list[tuple[Opcion, Resultado]]) -> list[tuple[Opcion, Resultado]]:
    fuentes: dict[str | None, set[str]] = {}
    for o, r in validas:
        fuentes.setdefault(r.normalizado, set()).add(o.regla or o.fuente)
    # Las cartas de plantilla dicen «señor» también de una mujer: no contradice a dos fuentes que coinciden.
    if fuentes.get("HOMBRE") == {TRATO} and len(fuentes.get("MUJER", ())) > 1:
        validas = [(o, r) for o, r in validas if r.normalizado != "HOMBRE"]
    if validas[0][0].fuente in (FORMULARIO, PRELLENADO):
        return validas
    return sorted(validas, key=lambda v: -len(fuentes[v[1].normalizado]))


def _mencion(razon_social: str, fragmentos: list[Fragmento], corta: bool = False) -> tuple[Fragmento, str] | None:
    palabras = [p for p in re.findall(r"[a-z0-9]+", plegar(razon_social).replace(".", ""))
                if p not in _palabras_nombre_omitidas()]
    if len(palabras) < 2 or (corta and len(palabras) < 3):
        return None
    if corta:
        palabras = palabras[:2]
    patron = re.compile(r"(?<![a-z0-9])" + r"(?:\s+(?:de|del|la|las|los|y)\s+|\s+)".join(map(re.escape, palabras))
                        + r"(?![a-z0-9])")
    for f in fragmentos:
        plano = plegar(f.texto)
        m = patron.search(plano) if len(plano) == len(f.texto) else None
        if m:
            return f, f.texto[m.start():m.end()]
    return None


@lru_cache(maxsize=1)
def _palabras_nombre_omitidas() -> frozenset[str]:
    from radicacion.campos.personas import _palabras
    return _palabras()["formas_societarias"] | _palabras()["particulas"]


def _validacion(resultado: Resultado | None) -> ValidacionCampo | None:
    if resultado is None:
        return None
    return ValidacionCampo(valido=resultado.valido, motivo=resultado.motivo, severidad=resultado.severidad)


def _posicion(validador: str, valor: str, texto: str) -> int | None:
    if validador == "documento":
        cifras = clave_documento(separar_tipo(valor)[1])
        patron = r"(?<!\d)0*" + r"[\s.,-]?".join(map(re.escape, cifras)) + r"(?!\d)" if cifras else None
        texto_comparable = texto
    else:
        palabras = re.findall(r"\w+", plegar(valor))
        patron = r"(?<!\w)" + r"\W+".join(map(re.escape, palabras)) + r"(?!\w)" if palabras else None
        texto_comparable = plegar(texto)
    m = re.search(patron, texto_comparable, re.IGNORECASE) if patron else None
    return m.start() if m else None


def _fecha_ambigua(texto: str) -> bool:
    m = _FECHA_NUMERICA.search(texto or "")
    if not m:
        return False
    a, b = (int(x) for x in re.findall(r"\d+", m.group(0))[:2])
    return a <= 12 and b <= 12 and a != b


def _comparable(validador: str, resultado: Resultado) -> str:
    valor = resultado.normalizado or ""
    return clave_documento(valor) if validador == "documento" else valor
