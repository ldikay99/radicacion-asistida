"""Herramientas de la IA: búsqueda de solo lectura dentro de UNA solicitud ("grep" sobre lo que leyó P1)."""
from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace

from radicacion.dominio.modelos import Fragmento, TipoDocumento, TipoFragmento
from radicacion.seguridad import delimitar_como_datos
from radicacion.texto import plegar
from radicacion.transversal import avance

MAX_RESULTADOS_BUSQUEDA = 12
MAX_CARACTERES_RESPUESTA = 24_000
MAX_LLAMADAS = 24
MAX_CARACTERES_CONSULTA = 300
MAX_PALABRAS_CONSULTA = 20
# Cambia cuando cambia lo que devuelven las herramientas (forma parte de la llave de la caché de la evaluación).
VERSION_RESPUESTAS = 2
_LINEA_DEL_TEXTO = frozenset({TipoFragmento.PARRAFO, TipoFragmento.TITULO})
_EN_EL_MAPA = frozenset({TipoDocumento.CUERPO, TipoDocumento.CAMPOS_FORMULARIO})

DECLARACIONES: list[dict] = [
    {"name": "buscar",
     "description": "Busca en el texto de TODOS los documentos de esta solicitud (cuerpo y anexos) los fragmentos que "
                    "contienen todas las palabras de la consulta, sin importar mayúsculas ni tildes; los números se "
                    "comparan sin puntos ni espacios. Devuelve id de fragmento, documento, página y texto.",
     "parameters": {"type": "object", "properties": {
         "consulta": {"type": "string", "description": "palabras o número a buscar"},
         "desde": {"type": "integer", "description": "primer resultado a mostrar (para ver los siguientes)"}},
                    "required": ["consulta"]}},
    {"name": "leer",
     "description": "Devuelve el texto completo de una página de un documento del mapa (por su código D1, D2...). "
                    "Sin página, la primera. Una página muy larga viene en partes: pida la siguiente con parte.",
     "parameters": {"type": "object", "properties": {"documento": {"type": "string", "description": "código D1, D2..."},
                                                     "pagina": {"type": "integer"},
                                                     "parte": {"type": "integer", "description": "1, 2... (páginas largas)"}},
                    "required": ["documento"]}},
]


_REFERENCIA_DOCUMENTO = re.compile(r"(?P<codigo>[Dd]\d+)(?:\s*[,|]?\s*(?:p|pag|pág|pagina|página)\.?\s*(?P<pagina>\d+))?",
                                  re.IGNORECASE)


def _clave(texto: str) -> str:
    return re.sub(r"(?<=\d)[.\s,'](?=\d)", "", plegar(texto))


@dataclass
class HerramientasCaso:
    solicitud_id: str
    fragmentos: list[Fragmento]
    codigos: dict[str, str] = field(default_factory=dict)
    llamadas: int = 0
    alias: dict[str, str] = field(default_factory=dict)
    vacias: int = 0
    mostrados: set[str] | None = None
    razonamiento: tuple[int | None, int | None] = (None, None)

    def __post_init__(self) -> None:
        self.fragmentos = [f for f in self.fragmentos if f.solicitud_id == self.solicitud_id]
        if not self.codigos:
            orden = list(dict.fromkeys(f.documento_id for f in self.fragmentos))
            self.codigos = {f"D{i}": d for i, d in enumerate(orden, 1)}
        if not self.alias:
            self.alias = {f.id: f"F{i}" for i, f in enumerate(self.fragmentos, 1)}

    def nueva_consulta(self, razonamiento: tuple[int | None, int | None] = (None, None)) -> HerramientasCaso:
        return replace(self, llamadas=0, vacias=0, razonamiento=razonamiento,
                       mostrados={f.id for f in self.fragmentos if f.tipo_documento in _EN_EL_MAPA})

    def etiqueta(self, fragmento_id: str) -> str:
        return self.alias.get(fragmento_id, fragmento_id)

    def reales(self) -> dict[str, str]:
        return {a: r for r, a in self.alias.items()}

    def real(self, referencia: object, cita: object = None) -> str | None:
        texto = str(referencia or "").strip()
        reales = self.reales()
        if texto in reales or texto.upper() in reales:
            return reales.get(texto) or reales[texto.upper()]
        m = _REFERENCIA_DOCUMENTO.fullmatch(texto)
        documento = self.codigos.get(m["codigo"].upper()) if m else None
        if documento is None or not isinstance(cita, str) or not cita.strip():
            return None
        buscada = " ".join(cita.split())
        pagina = int(m["pagina"]) if m["pagina"] else None
        con_cita = [f for f in self.fragmentos if f.documento_id == documento
                    and (pagina is None or f.pagina == pagina) and buscada in " ".join(f.texto.split())]
        if len({f.pagina for f in con_cita}) != 1:
            return None
        # La lectura por posición repite valores en campos y tablas de la página: gana la línea del texto; sin ella, el primero.
        originales = [f for f in con_cita if f.tipo in _LINEA_DEL_TEXTO]
        return min(originales or con_cita, key=lambda f: f.orden).id

    def buscar(self, consulta: str, desde: int | None = None) -> str:
        # La consulta la escribe la IA y se repite en la respuesta: acotada, no infla el contexto ni la búsqueda.
        palabras = re.findall(r"[a-z0-9]+", _clave((consulta or "")[:MAX_CARACTERES_CONSULTA]))[:MAX_PALABRAS_CONSULTA]
        if not palabras:
            return "Consulta vacía."
        hallados = [f for f in self.fragmentos
                    if all(re.search(rf"(?<![a-z0-9]){re.escape(p)}", _clave(f.texto)) for p in palabras)]
        inicio = max(1, desde or 1)
        if inicio == 1:
            self.vacias += not hallados
            avance.emitir("ia_busca", texto=str(consulta)[:80], hallados=len(hallados))
        pagina = hallados[inicio - 1:inicio - 1 + MAX_RESULTADOS_BUSQUEDA]
        cabecera = f"{len(hallados)} fragmento(s) contienen: {' '.join(palabras)}"
        if len(hallados) > len(pagina):
            fin = inicio - 1 + len(pagina)
            cabecera += f" (se muestran {inicio} a {fin}"
            cabecera += f"; para ver más, buscar con desde={fin + 1})" if fin < len(hallados) else ")"
        return self._bloques(cabecera, pagina, limite=None)

    def leer(self, documento: str, pagina: int | None = None, parte: int | None = None) -> str:
        documento_id = self.codigos.get(str(documento).strip().upper())
        if documento_id is None:
            return f"No existe el documento {documento!r}: use los códigos del mapa (D1, D2...)."
        del_documento = [f for f in self.fragmentos if f.documento_id == documento_id]
        paginas = sorted({f.pagina for f in del_documento if f.pagina is not None})
        objetivo = pagina if pagina is not None else (paginas[0] if paginas else None)
        elegidos = [f for f in del_documento if f.pagina == objetivo] if paginas else del_documento
        if elegidos:
            avance.emitir("ia_lee", documento=documento_id, nombre=elegidos[0].documento_nombre, pagina=objetivo)
        partes = self._partes(elegidos)
        numero = min(max(1, parte or 1), len(partes))
        cabecera = f"{documento} página {objetivo if objetivo is not None else '-'} de {len(paginas) or 1}"
        if len(partes) > 1:
            cabecera += f", parte {numero} de {len(partes)}" + (
                f" (pida parte={numero + 1} para seguir)" if numero < len(partes) else "")
        return self._bloques(cabecera, partes[numero - 1], limite=None)

    def _partes(self, fragmentos: list[Fragmento]) -> list[list[Fragmento]]:
        """Grupos de fragmentos que caben en una respuesta (un fragmento nunca se corta: mide a lo sumo un bloque)."""
        partes: list[list[Fragmento]] = [[]]
        total = 0
        for f in fragmentos:
            if partes[-1] and total + len(f.texto) > MAX_CARACTERES_RESPUESTA:
                partes.append([])
                total = 0
            partes[-1].append(f)
            total += len(f.texto)
        return partes

    def ejecutar(self, nombre: str, argumentos: dict | None) -> str:
        """Despacha una llamada de la IA. Un nombre o argumentos desconocidos devuelven un aviso, nunca un error."""
        self.llamadas += 1
        argumentos = argumentos or {}
        acciones: dict[str, Callable[[], str]] = {
            "buscar": lambda: self.buscar(str(argumentos.get("consulta", "")), _entero(argumentos.get("desde"))),
            "leer": lambda: self.leer(str(argumentos.get("documento", "")), _entero(argumentos.get("pagina")),
                                      _entero(argumentos.get("parte"))),
        }
        accion = acciones.get(nombre)
        return accion() if accion else f"Herramienta desconocida: {nombre!r}. Use buscar o leer."

    def todo(self) -> str:
        """Todos los fragmentos (para la IA simulada, que no hace llamadas)."""
        return self._bloques("todos los fragmentos", self.fragmentos, limite=None, abreviar=False)

    def huella(self) -> str:
        h = hashlib.sha256()
        for f in self.fragmentos:
            h.update(f"{f.documento_nombre}|{f.pagina}|{f.texto}\0".encode())
        return h.hexdigest()

    def _codigo(self, documento_id: str) -> str:
        return next((c for c, d in self.codigos.items() if d == documento_id), "?")

    def _bloques(self, cabecera: str, fragmentos: list[Fragmento], limite: int | None = MAX_CARACTERES_RESPUESTA,
                 abreviar: bool = True) -> str:
        partes = [cabecera]
        total = len(cabecera)
        for f in fragmentos:
            encabezado = (f"FRAGMENTO id={self.etiqueta(f.id)} | documento={self._codigo(f.documento_id)} "
                          f"{_sanear(f.documento_nombre)} | pagina={f.pagina if f.pagina is not None else '-'} | "
                          f"sospechoso={'si' if f.sospechoso else 'no'}")
            # Lo que ya está en el mapa o en una respuesta anterior del pedido no se repite: se reenviaría en cada ronda.
            repetido = abreviar and self.mostrados is not None and f.id in self.mostrados
            bloque = (encabezado + " | ya mostrado arriba con este id" if repetido
                      else encabezado + "\n" + delimitar_como_datos(f.texto, self.etiqueta(f.id)))
            if limite is not None and total + len(bloque) > limite:
                partes.append("(respuesta recortada por tamaño: pida una página concreta con leer)")
                break
            partes.append(bloque)
            if self.mostrados is not None:
                self.mostrados.add(f.id)
            total += len(bloque)
        return "\n\n".join(partes)


def _entero(valor: object) -> int | None:
    try:
        return int(valor) if valor is not None and str(valor).strip() != "" else None
    except (TypeError, ValueError):
        return None


def _sanear(valor: str) -> str:
    from radicacion.p2_analisis.recuperacion import sanear_metadato
    return sanear_metadato(valor)
