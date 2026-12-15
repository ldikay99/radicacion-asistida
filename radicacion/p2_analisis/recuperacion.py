"""Contexto de la IA: el MAPA COMPLETO de la solicitud, sin recortes de relevancia, y la búsqueda dentro de ella."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from radicacion.campos.contacto import es_dominio_propio
from radicacion.campos.reenvios import mensajes
from radicacion.config import Config
from radicacion.dominio.modelos import DatoExtraido, Fragmento, TipoDocumento
from radicacion.p2_analisis.herramientas import HerramientasCaso
from radicacion.puertos import BaseConocimiento
from radicacion.reglas.catalogo import Catalogo
from radicacion.seguridad import delimitar_como_datos
from radicacion.seguridad.instrucciones import normalizar

log = logging.getLogger(__name__)

_MAX_METADATO = 80
_PRIMERAS_PALABRAS = 110
_NO_SEGURO_METADATO = re.compile(r"[^\w .,()\-]", re.UNICODE)
_DEL_CUERPO = frozenset({TipoDocumento.CUERPO, TipoDocumento.CAMPOS_FORMULARIO})


@dataclass(frozen=True)
class Candidato:
    """Dato de las reglas de P1 que la IA puede asignar a un campo citando su id."""
    id: str
    dato: DatoExtraido


@dataclass
class Contexto:
    """Lo único que la IA verá de la solicitud: el mapa y, por las herramientas, el texto de sus documentos."""
    solicitud_id: str
    fragmentos: list[Fragmento]
    datos_p1: list[DatoExtraido]
    lectura_completa: bool
    texto: str = ""
    consultas: list[str] = field(default_factory=list)
    candidatos: list[Candidato] = field(default_factory=list)
    herramientas: HerramientasCaso | None = None

    @property
    def ids(self) -> set[str]:
        return {f.id for f in self.fragmentos}


def consultas_para(catalogo: Catalogo) -> list[str]:
    """Una consulta por campo que se toma del documento y una por tipo de gestión (sugerencias de búsqueda)."""
    por_campo = [c.consulta for c in catalogo.campos.values() if c.consulta]
    por_tipo = [" ".join(t.palabras_guia[:8]) for t in catalogo.tipos.values()]
    return list(dict.fromkeys([*por_campo, *por_tipo]))


def armar_contexto(kb: BaseConocimiento, solicitud_id: str, catalogo: Catalogo, cfg: Config) -> Contexto:
    """Mapa completo de la solicitud y herramientas sobre sus fragmentos."""
    solicitud = kb.obtener_solicitud(solicitud_id)
    posiciones = {a.id: i for i, a in enumerate(getattr(solicitud, "anexos", None) or [])}
    fragmentos = _de_la_solicitud(kb.fragmentos(solicitud_id), solicitud_id, posiciones)
    lugar = {f.id: i for i, f in enumerate(fragmentos)}
    datos_p1 = [d for d in kb.datos(solicitud_id) if d.valor]
    candidatos = sorted((d for d in datos_p1 if d.evidencia.fragmento_id in lugar
                         and (catalogo.campo_canonico(d.campo) or catalogo.campo_por_presencia(d.campo))),
                        key=lambda d: (lugar[d.evidencia.fragmento_id], d.campo, str(d.valor),
                                       d.evidencia.cita or ""))
    herramientas = HerramientasCaso(solicitud_id, fragmentos)
    contexto = Contexto(solicitud_id=solicitud_id, fragmentos=fragmentos, datos_p1=datos_p1,
                        lectura_completa=kb.lectura_completa(solicitud_id), consultas=consultas_para(catalogo),
                        candidatos=[Candidato(f"c{i}", d) for i, d in enumerate(candidatos, 1)],
                        herramientas=herramientas)
    contexto.texto = renderizar(contexto, solicitud)
    log.info("contexto solicitud=%s fragmentos=%d documentos=%d datos_p1=%d", solicitud_id, len(fragmentos),
             len(herramientas.codigos), len(datos_p1))
    return contexto


def renderizar(contexto: Contexto, solicitud=None) -> str:
    estado = "completa" if contexto.lectura_completa else "parcial (pueden faltar documentos)"
    herramientas = contexto.herramientas or HerramientasCaso(contexto.solicitud_id, contexto.fragmentos)
    cuerpo = [f for f in contexto.fragmentos if f.tipo_documento in _DEL_CUERPO]
    bloques = [f"LECTURA DE LA SOLICITUD: {estado}\nFRAGMENTOS: {len(contexto.fragmentos)} "
               f"(cuerpo: {len(cuerpo)}; documentos: {len(herramientas.codigos) - (1 if cuerpo else 0)})"]
    if solicitud is not None and solicitud.remitente:
        interno = " (buzón de la propia entidad: es un reenvío interno)" if es_dominio_propio(solicitud.remitente) else ""
        bloques.append("REMITENTE DEL CANAL" + interno + ":\n" + delimitar_como_datos(
            f"{solicitud.remitente_nombre or ''} <{solicitud.remitente}>".strip(), "CANAL"))
    bloques.append("CUERPO COMPLETO:\n" + "\n\n".join(_bloque_fragmento(f, herramientas) for f in cuerpo))
    cadena = mensajes(solicitud.cuerpo) if solicitud is not None else []
    if cadena:
        lineas = [f"{i}. " + " | ".join(f"{k}: {v}" for k, v in m.items() if v) for i, m in enumerate(cadena, 1)]
        bloques.append("CADENA DE MENSAJES DEL CUERPO (del más reciente al más antiguo):\n"
                       + delimitar_como_datos("\n".join(lineas), "CADENA"))
    bloques.append("DOCUMENTOS (código | nombre | tipo | páginas; primeras palabras de cada página; el texto completo "
                   "se consulta con las herramientas buscar y leer):\n"
                   + delimitar_como_datos(_mapa_documentos(contexto.fragmentos, herramientas), "DOCUMENTOS"))
    if contexto.candidatos:
        lineas = [f"{c.id} | {c.dato.campo} | {c.dato.valor} | {herramientas.etiqueta(c.dato.evidencia.fragmento_id)} | "
                  f"{_codigo(herramientas, contexto.fragmentos, c.dato.evidencia.fragmento_id)} | "
                  f"cita: {' '.join((c.dato.evidencia.cita or '').split())[:160]}" for c in contexto.candidatos]
        bloques.append("CANDIDATOS DE LAS REGLAS (id | dato | valor | fragmento | documento y página | cita; el rol lo "
                       "decides tú):\n" + delimitar_como_datos("\n".join(lineas), "CANDIDATOS"))
    return "\n\n".join(bloques)


def _mapa_documentos(fragmentos: list[Fragmento], herramientas: HerramientasCaso) -> str:
    lineas = []
    for codigo, documento_id in herramientas.codigos.items():
        del_documento = sorted((f for f in fragmentos if f.documento_id == documento_id),
                               key=lambda f: (f.pagina or 0, f.orden))
        if not del_documento or del_documento[0].tipo_documento in _DEL_CUERPO:
            continue
        primero = del_documento[0]
        paginas = sorted({f.pagina for f in del_documento if f.pagina is not None})
        lineas.append(f"{codigo} | {sanear_metadato(primero.documento_nombre)} | {primero.tipo_documento.value} | "
                      f"{len(paginas) or 1} página(s)")
        for pagina in paginas or [None]:
            texto = " ".join(" ".join(f.texto.split()) for f in del_documento if f.pagina == pagina)
            lineas.append(f"   p{pagina if pagina is not None else '-'}: {texto[:_PRIMERAS_PALABRAS]}")
    return "\n".join(lineas) or "(sin anexos)"


def _codigo(herramientas: HerramientasCaso, fragmentos: list[Fragmento], fragmento_id: str) -> str:
    f = next((x for x in fragmentos if x.id == fragmento_id), None)
    if f is None:
        return "-"
    codigo = next((c for c, d in herramientas.codigos.items() if d == f.documento_id), "-")
    return f"{codigo} p{f.pagina if f.pagina is not None else '-'}"


def _bloque_fragmento(f: Fragmento, herramientas: HerramientasCaso) -> str:
    codigo = next((c for c, d in herramientas.codigos.items() if d == f.documento_id), "-")
    etiqueta = herramientas.etiqueta(f.id)
    cabecera = (f"FRAGMENTO id={sanear_metadato(etiqueta)} | documento={codigo} {sanear_metadato(f.documento_nombre)} | "
                f"pagina={f.pagina if f.pagina is not None else '-'} | sospechoso={'si' if f.sospechoso else 'no'}")
    return cabecera + "\n" + delimitar_como_datos(f.texto, sanear_metadato(etiqueta))


def sanear_metadato(valor: str) -> str:
    """Los metadatos (p. ej. nombre de un anexo) también vienen del remitente: una línea, sin delimitadores."""
    limpio = _NO_SEGURO_METADATO.sub("_", normalizar(valor).replace("\n", " "))
    return limpio[:_MAX_METADATO]


def _clave_documento(documento_id: str, posiciones: dict[str, int]) -> tuple:
    anexo, _, sufijo = documento_id.partition(":")
    numeros = tuple(int(p) if p.isdigit() else 0 for p in sufijo.split(":")) if sufijo else ()
    return (posiciones.get(anexo, len(posiciones)), anexo if anexo not in posiciones else "", numeros, sufijo)


def _de_la_solicitud(fragmentos: list[Fragmento], solicitud_id: str,
                     posiciones: dict[str, int] | None = None) -> list[Fragmento]:
    """Defensa en profundidad: aunque la base devuelva algo ajeno, nunca entra al contexto."""
    propios = []
    for f in fragmentos:
        if f.solicitud_id != solicitud_id:
            log.warning("fragmento de otra solicitud descartado en recuperacion solicitud=%s", solicitud_id)
            continue
        propios.append(f)
    posiciones = posiciones or {}
    return sorted(propios, key=lambda f: (f.tipo_documento not in _DEL_CUERPO, f.documento_id != "cuerpo",
                                          _clave_documento(f.documento_id, posiciones), f.pagina or 0, f.orden))
