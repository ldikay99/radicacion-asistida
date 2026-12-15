"""IA simulada del banco de campos: dos variantes, ninguna ve la verdad."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from radicacion.adaptadores.ia_simulada import _BLOQUE, IASimulada
from radicacion.campos import menciones
from radicacion.campos.documentos import NIT
from radicacion.p2_analisis.sugerencia import extraer_primer_json
from radicacion.reglas.catalogo import Catalogo
from radicacion.texto import buscar_fechas, plegar

VARIANTES_IA = ("reglas", "lectora")
_MAX_CITA = 300
_LETRA = "A-Za-zÁÉÍÓÚÑÜáéíóúñü"
_PALABRA = rf"[A-ZÁÉÍÓÚÑ][{_LETRA}]+"
_SEP = r"(?:[ \t]+|[ \t]*\n[ \t]*)"
_NOMBRE = rf"(?P<nombre>{_PALABRA}(?:{_SEP}(?:de{_SEP}(?:la{_SEP}|los{_SEP})?)?{_PALABRA}){{1,5}})"
_CORTE = {"identificacion", "identificado", "identificada", "documento", "cedula", "empleador", "siniestro", "fecha",
          "nit", "regimen", "nacimiento", "sexo", "visita", "empresa", "mayor", "con", "cc", "c", "ti", "ce", "pa"}
_AFECTADO = re.compile(r"(?i:afectad[oa]|trabajador(?:a)?|calificad[oa]|paciente|afiliad[oa])[ \t]*:?[ \t]+"
                       + _NOMBRE)
_FIRMANTE = re.compile(r"\bYo,\s+" + _NOMBRE)
_REPRESENTA = re.compile(r"(?i:en\s+calidad\s+de\s+apoderad[oa]|en\s+nombre\s+de|en\s+representaci[oó]n\s+de)")
_PARIENTE = re.compile(r"(?i:en\s+nombre\s+de\s+mi\s+"
                       r"(?P<pariente>madre|padre|hijo|hija|esposo|esposa|hermano|hermana))")
_APODERADO = re.compile(r"(?i:en\s+calidad\s+de\s+(?P<pariente>apoderad[oa]))")
_EMPRESA = re.compile(r"Empresa\s+remitente\s*:?\s+(?P<nombre>[^,]{4,120}?),\s*NIT")
_JUNTA = re.compile(r"(?P<nombre>Junta\s+Regional\s+de\s+Calificaci[oó]n\s+de\s+Invalidez(?:\s+(?:de|del)\s+"
                    rf"[{_LETRA}.\s]+?)?)\s+remite")
_SINIESTRO = re.compile(r"(?i:siniestro)\s*(?:(?i:no|nro|n°|número)\.?)?\s*[:#.\-]?\s*(?P<valor>\d{9,15})(?!\d)")
_DICTAMEN = re.compile(r"(?i:fecha\s+del\s+dictamen|dictamen.{0,80}?de\s+fecha)\s*:?\s*", re.DOTALL)
_RADICADO = re.compile(r"(?<![A-Za-z0-9])(?P<valor>(?:ENT|SAL|EXP)(?:[ \-]?\d){6,20})(?!\d)")
_CONSTANCIA = re.compile(r"(?i:constancia de (?:ejecutoria|firmeza)|acta de ejecutoria)")
_LINEAS_MEMBRETE = 4
_AJENO = re.compile(r"(?i:empleador|empresa[ \t]*:|cliente|proveedor)")
_EVENTOS = {"accidente de trabajo": "accidente", "enfermedad laboral": "enfermedad"}


@dataclass(frozen=True)
class _Frag:
    id: str
    texto: str


def _fragmentos(contenido: str) -> list[_Frag]:
    return [_Frag(m["id"], m["texto"]) for m in _BLOQUE.finditer(contenido) if m["sosp"] == "no"]


def _nombre(texto: str) -> str:
    """Corta el nombre en la primera palabra que es una etiqueta (lo que sigue en la tabla o la línea)."""
    palabras = []
    for p in texto.split():
        if plegar(p).strip(".:") in _CORTE:
            break
        palabras.append(p)
    return " ".join(palabras)


def _dato(campo: str, valor: str, f: _Frag, inicio: int, fin: int) -> dict:
    inicio = max(inicio, fin - _MAX_CITA)
    return {"campo": campo, "valor": valor, "fragmento_id": f.id, "cita": f.texto[inicio:fin].strip()}


def _documento_tras(f: _Frag, desde: int, hasta: int = 160) -> tuple[str, int] | None:
    """Primer documento con etiqueta (no NIT) que empieza poco después de `desde`: (número tal como está, fin)."""
    for m in menciones(f.texto):
        if m.tipo != NIT and desde <= m.inicio <= desde + hasta:
            return f.texto[m.inicio:m.fin].split()[-1].rstrip(".,;"), m.fin
    return None


@dataclass
class _Persona:
    campo: str
    nombre: str
    frag: _Frag
    inicio: int
    fin: int


def leer(fragmentos: list[_Frag]) -> list[dict]:
    """Datos que una lectura atenta propone con su cita literal."""
    datos: list[dict] = []
    representa = any(_REPRESENTA.search(f.texto) for f in fragmentos)
    firmante = _primera(fragmentos, _FIRMANTE, "remitente")
    afectado = _primera(fragmentos, _AFECTADO, "afectado")
    if afectado is None and firmante is not None and not representa:
        afectado = _Persona("afectado", firmante.nombre, firmante.frag, firmante.inicio, firmante.fin)
    for persona in (afectado, firmante):
        if persona is None:
            continue
        datos.append(_dato(f"nombre_{persona.campo}", persona.nombre, persona.frag, persona.inicio, persona.fin))
        documento = _documento_tras(persona.frag, persona.fin)
        if documento:
            datos.append(_dato(f"documento_{persona.campo}", documento[0], persona.frag, persona.inicio,
                               documento[1]))
    if afectado and not any(d["campo"] == "documento_afectado" for d in datos):
        datos.extend(_primer_documento(fragmentos))
    datos.extend(_remitente_entidad(fragmentos, firmante is None))
    datos.extend(_solicitud(fragmentos))
    vistos: set[str] = set()
    return [d for d in datos if not (d["campo"] in vistos or vistos.add(d["campo"]))]


def _primera(fragmentos: list[_Frag], patron: re.Pattern[str], campo: str) -> _Persona | None:
    for f in fragmentos:
        for m in patron.finditer(f.texto):
            nombre = _nombre(m["nombre"])
            palabras = len(nombre.split())
            if palabras >= 2:
                fin = m.start("nombre") + list(re.finditer(r"\S+", m["nombre"]))[palabras - 1].end()
                return _Persona(campo, nombre, f, m.start(), fin)
    return None


def _primer_documento(fragmentos: list[_Frag]) -> list[dict]:
    for f in fragmentos:
        for m in menciones(f.texto):
            if m.tipo != NIT:
                return [_dato("documento_afectado", f.texto[m.inicio:m.fin].split()[-1].rstrip(".,;"), f, m.inicio,
                              m.fin)]
    return []


def _remitente_entidad(fragmentos: list[_Frag], sin_firmante: bool) -> list[dict]:
    """Empresa que se presenta como remitente, junta que remite o membrete (NIT en las primeras líneas)."""
    datos: list[dict] = []
    for i, f in enumerate(fragmentos):
        if (m := _EMPRESA.search(f.texto)) or (m := _JUNTA.search(f.texto)):
            datos.append(_dato("nombre_remitente", " ".join(m["nombre"].split()), f, m.start("nombre"),
                               m.end("nombre")))
        for r in (_APODERADO, _PARIENTE):
            if (t := r.search(f.texto)):
                datos.append(_dato("tipo_remitente", t["pariente"], f, t.start(), t.end()))
        if sin_firmante:
            datos.extend(_membrete(fragmentos, i))
    return datos


def _membrete(fragmentos: list[_Frag], i: int) -> list[dict]:
    """NIT de quien escribe: el del membrete (primeras líneas) o el que sigue a 'Empresa remitente'."""
    f = fragmentos[i]
    empresa = _EMPRESA.search(f.texto)
    for m in menciones(f.texto):
        inicio_linea = f.texto.rfind("\n", 0, m.inicio) + 1
        if m.tipo != NIT or _AJENO.search(f.texto[inicio_linea:m.inicio]):
            continue
        membrete = f.texto.count("\n", 0, m.inicio) < _LINEAS_MEMBRETE
        if not (membrete or (empresa and empresa.end() <= m.inicio + 4)):
            continue
        datos = [_dato("nit_remitente", f.texto[m.inicio:m.fin].split()[-1], f, m.inicio, m.fin)]
        if membrete and not empresa:
            if (anterior := f.texto[:inicio_linea].strip()):
                linea = anterior.splitlines()[-1].strip()
                datos.append(_dato("nombre_remitente", linea, f, inicio_linea - 1 - len(linea), inicio_linea))
            elif i > 0 and (previo := fragmentos[i - 1]).texto.isupper() \
                    and 4 <= len(previo.texto.strip()) <= 120:
                datos.append(_dato("nombre_remitente", previo.texto.strip(), previo, 0, len(previo.texto)))
        return datos
    return []


def _solicitud(fragmentos: list[_Frag]) -> list[dict]:
    datos: list[dict] = []
    texto = " ".join(plegar("\n".join(f.texto for f in fragmentos)).split())
    eventos = {v for k, v in _EVENTOS.items() if k in texto}
    for f in fragmentos:
        if (m := _SINIESTRO.search(f.texto)):
            datos.append(_dato("numero_siniestro", m["valor"], f, m.start(), m.end()))
        if (m := _DICTAMEN.search(f.texto)):
            fechas = [x for x in buscar_fechas(f.texto) if m.end() <= x[1] <= m.end() + 40]
            if fechas:
                _, inicio, fin = fechas[0]
                datos.append(_dato("fecha_dictamen", f.texto[inicio:fin], f, m.start(), fin))
        if (m := _CONSTANCIA.search(f.texto)):
            datos.append(_dato("constancia_ejecutoria", "si", f, m.start(), m.end()))
        radicados = list(_RADICADO.finditer(f.texto))
        if (m := next((r for r in radicados if r["valor"].startswith("ENT")), radicados[0] if radicados else None)):
            valor = re.sub(r"[ \-]", "", m["valor"])
            datos.append(_dato("radicado_referenciado", valor, f, m.start(), m.end()))
        if len(eventos) == 1:
            frase = next(k for k, v in _EVENTOS.items() if v in eventos)
            if (m := re.search(r"\s+".join(frase.split()), plegar(f.texto))):
                datos.append(_dato("tipo_evento", " ".join(f.texto[m.start():m.end()].split()), f, m.start(),
                                   m.end()))
    return datos


class IACampos:
    """Implementa `ProveedorIA`: clasificación de `IASimulada` y propuesta de campos según la variante."""

    def __init__(self, catalogo: Catalogo | Path, variante: str) -> None:
        if variante not in VARIANTES_IA:
            raise ValueError(f"variante de IA desconocida: {variante}")
        self.variante = variante
        self.nombre = f"simulada_{variante}"
        self._base = IASimulada(catalogo)
        self.llamadas = 0

    def generar_con_herramientas(self, instrucciones_sistema: str, contenido_usuario: str, herramientas) -> str:
        """Lee con las herramientas todas las páginas de la solicitud, como la IA real, y propone sobre lo leído."""
        lecturas = []
        for codigo, documento_id in herramientas.codigos.items():
            paginas = sorted({f.pagina for f in herramientas.fragmentos if f.documento_id == documento_id
                              and f.pagina is not None}) or [None]
            for p in paginas:
                parte = 1
                while True:
                    lectura = herramientas.ejecutar("leer", {"documento": codigo, "pagina": p, "parte": parte})
                    lecturas.append(lectura)
                    if f"parte={parte + 1}" not in lectura:
                        break
                    parte += 1
        return self.generar(instrucciones_sistema, contenido_usuario + "\n\n" + "\n\n".join(lecturas))

    def generar(self, instrucciones_sistema: str, contenido_usuario: str) -> str:
        self.llamadas += 1
        respuesta = extraer_primer_json(self._base.generar(instrucciones_sistema, contenido_usuario)) or {}
        respuesta["datos"] = [] if self.variante == "reglas" else leer(_fragmentos(contenido_usuario))
        return json.dumps(respuesta, ensure_ascii=False)
