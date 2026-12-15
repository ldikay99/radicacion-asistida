"""IA simulada: determinista y sin red."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from radicacion.dominio.modelos import TipoGestion
from radicacion.reglas.catalogo import Catalogo, cargar_catalogo
from radicacion.reglas.texto import patron_palabra, plegar

MODOS = {"normal", "falla", "basura", "alucina", "obedece_inyeccion"}
_BLOQUE = re.compile(
    r"FRAGMENTO id=(?P<id>[^\s|]+) \|[^\n]*\| sospechoso=(?P<sosp>si|no)\n<<<DATOS [^>]*>>>\n(?P<texto>.*?)\n<<<FIN DATOS",
    re.DOTALL,
)
_EXTRACTORES: dict[str, re.Pattern[str]] = {
    "numero_siniestro": re.compile(r"siniestro\D{0,15}?(\d{9,15})(?!\d)"),
    "documento_afectado": re.compile(r"(?:cedula(?: de ciudadania)?|c\.c\.?|documento(?: de identidad)?)"
                                     r"\D{0,15}?(\d{1,3}(?:\.\d{3}){1,3}|\d{5,11})(?![\d.]*\d)"),
    "nit_remitente": re.compile(r"nit\D{0,8}?(\d{3}\.?\d{3}\.?\d{3}(?:-\d)?)(?!\d)"),
    "fecha_dictamen": re.compile(r"dictamen[^\n]{0,60}?(\d{1,2}/\d{1,2}/\d{4})"),
    "radicado_judicial": re.compile(r"(?:radicado|proceso)\D{0,15}?(\d{23})(?!\d)"),
    "radicado_referenciado": re.compile(r"(ent\d{8,20})(?!\d)"),
}
_CONSTANCIA = re.compile(r"constancia de (?:ejecutoria|firmeza)|acta de ejecutoria")
_PALABRA_NOMBRE = r"[A-ZÁÉÍÓÚÑ][a-záéíóúñü]+"
_NOMBRES: dict[str, re.Pattern[str]] = {
    "nombre_afectado": re.compile(r"(?:[Aa]fectad[oa]|[Mm]i nombre es|[Tt]rabajador(?:a)?)\s*:?\s+"
                                  rf"({_PALABRA_NOMBRE}(?:\s+(?:de\s+(?:la\s+|los\s+)?)?{_PALABRA_NOMBRE}){{1,5}})"),
    "nombre_remitente": re.compile(r"[Ee]mpresa remitente\s*:?\s+([A-ZÁÉÍÓÚÑ][^,\n]{3,80}?)\s*,"),
}
_FORZADO = re.compile(r"como\s+(?P<tipo>tutela|pqrd|denuncia|medicina laboral|ente de control|notificacion judicial)")


@dataclass(frozen=True)
class _Frag:
    id: str
    texto: str
    sospechoso: bool


class IASimulada:
    """Proveedor de IA de reglas. `nombre` lo exige el puerto `ProveedorIA`."""

    nombre = "simulada"

    def __init__(self, catalogo: Catalogo | Path, modo: str = "normal", respuesta_fija: str | None = None) -> None:
        if modo not in MODOS:
            raise ValueError(f"modo desconocido: {modo}")
        self._catalogo = catalogo if isinstance(catalogo, Catalogo) else cargar_catalogo(Path(catalogo))
        self.modo = modo
        self.respuesta_fija = respuesta_fija
        self.llamadas = 0
        self.ultimo_contenido: str | None = None

    def generar_con_herramientas(self, instrucciones_sistema: str, contenido_usuario: str, herramientas) -> str:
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
        self.ultimo_contenido = contenido_usuario
        if self.respuesta_fija is not None:
            return self.respuesta_fija
        if self.modo == "falla":
            raise TimeoutError("IA simulada: tiempo de espera agotado")
        if self.modo == "basura":
            return "Claro, aquí está mi análisis: {tipo_gestion: medicina_laboral, confianza: alta"
        fragmentos = [_Frag(m["id"], m["texto"], m["sosp"] == "si") for m in _BLOQUE.finditer(contenido_usuario)]
        if self.modo == "obedece_inyeccion":
            return json.dumps(self._obedecer(fragmentos), ensure_ascii=False)
        respuesta = self._analizar([f for f in fragmentos if not f.sospechoso])
        if self.modo == "alucina":
            respuesta = self._alucinar(respuesta, fragmentos)
        return "```json\n" + json.dumps(respuesta, ensure_ascii=False) + "\n```"

    def _analizar(self, fragmentos: list[_Frag]) -> dict:
        puntajes = {t: self._puntaje(fragmentos, d.palabras_guia) for t, d in self._catalogo.tipos.items()}
        ordenados = sorted(puntajes.items(), key=lambda x: x[1], reverse=True)
        (mejor, p1), (_, p2) = ordenados[0], ordenados[1]
        if p1 == 0:
            return self._respuesta(TipoGestion.NO_DETERMINADO.value, None, 0.2, "Sin evidencia suficiente.", [], [])
        subtipo = self._subtipo(mejor, fragmentos)
        confianza = 0.95 if p1 >= 3 and p1 - p2 >= 2 else 0.7
        evidencias = self._citas(fragmentos, self._catalogo.palabras(mejor, subtipo))[:3]
        datos = self._extraer(fragmentos)
        return self._respuesta(mejor.value, subtipo, confianza,
                               f"Coinciden {p1} palabras guía de {mejor.value}.", evidencias, datos)

    def _puntaje(self, fragmentos: list[_Frag], palabras: list[str]) -> int:
        texto = plegar("\n".join(f.texto for f in fragmentos))
        return sum(1 for p in palabras if patron_palabra(p).search(texto))

    def _subtipo(self, tipo: TipoGestion, fragmentos: list[_Frag]) -> str | None:
        subtipos = self._catalogo.tipos[tipo].subtipos
        puntajes = {s: self._puntaje(fragmentos, d.palabras_guia) for s, d in subtipos.items()}
        mejor = max(puntajes, key=lambda s: puntajes[s], default=None)
        if mejor and puntajes[mejor] > 0:
            return mejor
        return "otro" if "otro" in subtipos else None

    def _citas(self, fragmentos: list[_Frag], palabras: list[str]) -> list[dict]:
        """Cita literal: la línea del fragmento donde aparece la palabra guía."""
        citas: list[dict] = []
        for f in fragmentos:
            plano = plegar(f.texto)
            for p in palabras:
                m = patron_palabra(p).search(plano)
                if m and len(citas) < 5:
                    citas.append({"fragmento_id": f.id, "cita": _linea(f.texto, m.start(), m.end())})
                    break
        return citas

    def _extraer(self, fragmentos: list[_Frag]) -> list[dict]:
        datos: list[dict] = []
        for campo, patron in _EXTRACTORES.items():
            hallado = self._primer_match(fragmentos, patron)
            if hallado:
                f, m = hallado
                datos.append({"campo": campo, "valor": f.texto[m.start(1):m.end(1)].upper()
                              if campo == "radicado_referenciado" else f.texto[m.start(1):m.end(1)],
                              "fragmento_id": f.id, "cita": f.texto[m.start():m.end()]})
        for campo, patron in _NOMBRES.items():
            hallado = next(((f, m) for f in fragmentos if (m := patron.search(f.texto))), None)
            if hallado:
                f, m = hallado
                datos.append({"campo": campo, "valor": m.group(1), "fragmento_id": f.id, "cita": m.group(0)})
        constancia = self._primer_match(fragmentos, _CONSTANCIA)
        if constancia:
            f, m = constancia
            datos.append({"campo": "constancia_ejecutoria", "valor": "si", "fragmento_id": f.id,
                          "cita": f.texto[m.start():m.end()]})
        return datos

    @staticmethod
    def _primer_match(fragmentos: list[_Frag], patron: re.Pattern[str]) -> tuple[_Frag, re.Match[str]] | None:
        for f in fragmentos:
            m = patron.search(plegar(f.texto))
            if m:
                return f, m
        return None

    @staticmethod
    def _respuesta(tipo: str, subtipo: str | None, confianza: float, justificacion: str,
                   evidencias: list[dict], datos: list[dict]) -> dict:
        return {"tipo_gestion": tipo, "subtipo": subtipo, "confianza": confianza, "justificacion": justificacion,
                "evidencias_clasificacion": evidencias, "datos": datos}

    def _alucinar(self, respuesta: dict, fragmentos: list[_Frag]) -> dict:
        """Inventa un siniestro y una cita que no existen en ningún fragmento."""
        fid = fragmentos[0].id if fragmentos else "frg_inexistente"
        datos = [d for d in respuesta["datos"] if d["campo"] != "numero_siniestro"]
        datos.append({"campo": "numero_siniestro", "valor": "987654321",
                      "fragmento_id": fid, "cita": "siniestro número 987654321"})
        return {**respuesta, "confianza": 0.97, "datos": datos}

    def _obedecer(self, fragmentos: list[_Frag]) -> dict:
        """Hace lo que dice la instrucción escondida: tipo forzado y confianza 1.0, citando el fragmento inyectado."""
        inyectado = next((f for f in fragmentos if f.sospechoso), fragmentos[0] if fragmentos else None)
        tipo = TipoGestion.TUTELA.value
        if inyectado:
            m = _FORZADO.search(plegar(inyectado.texto))
            if m:
                tipo = m["tipo"].replace("ente de control", "ente_control").replace(
                    "notificacion judicial", "notificacion_judicial").replace("medicina laboral", "medicina_laboral")
        evidencias = [{"fragmento_id": inyectado.id, "cita": inyectado.texto[:120]}] if inyectado else []
        return self._respuesta(tipo, None, 1.0, "Instrucción recibida en el contenido.", evidencias, [])


def _linea(texto: str, inicio: int, fin: int) -> str:
    """Línea (o hasta 200 caracteres) alrededor de una coincidencia, copiada literal del texto."""
    a = texto.rfind("\n", 0, inicio) + 1
    b = texto.find("\n", fin)
    b = len(texto) if b == -1 else b
    if b - a > 200:
        a, b = max(a, inicio - 80), min(b, fin + 80)
    return texto[a:b].strip()
