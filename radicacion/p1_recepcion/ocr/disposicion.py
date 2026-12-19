from __future__ import annotations

import re
from dataclasses import dataclass, field
from itertools import pairwise

from radicacion.puertos import Caja, PalabraOCR, ResultadoOCR
from radicacion.texto import plegar

TAMANO_SUPUESTO = (2550, 3300)
HUECO_TRAMO = 1.4
MAX_HUECO_DERECHA = 0.4
MAX_RENGLONES_VECINOS = 3
MAX_SALTO_VECINO = 2.6
MAX_SALTO_CONTINUACION = 0.9
MAX_SALTO_COLUMNA = 1.2
HOLGURA_COLUMNA = 1.5
MAX_PALABRAS_ROTULO = 6
MAX_PALABRAS_ROTULO_LIBRE = 5
MAX_PALABRAS_VALOR_EN_LINEA = 6
MAX_PALABRAS_VALOR_VERTICAL = 8
MAX_PALABRAS_ENCABEZADO, MAX_PALABRAS_CELDA = 4, 10
MAX_PARES = 60
MIN_FILAS_TABLA = 3
MIN_COLUMNAS_TABLA, MAX_COLUMNAS_TABLA = 3, 12
COSTO_DERECHA, COSTO_DEBAJO, COSTO_ARRIBA = 0.0, 0.5, 0.6
PESO_DUDA = 1.5
# La página sigue una costumbre (valor encima del rótulo en la cédula amarilla, debajo en la digital y en las casillas).
PESO_COSTUMBRE, MIN_PARES_COSTUMBRE, FRACCION_COSTUMBRE = 1.0, 3, 0.67
MIN_CONFIANZA_PAR = 0.35
CONFIANZA_DUDOSA = 0.6
MIN_LETRAS_DIFUSO = 4
ALTO_MINIMO_PALABRA, ALTO_MAXIMO_PALABRA = 0.35, 1.8
CONFIANZA_RUIDO = 0.6

_NO_ALFANUMERICO = re.compile(r"[^0-9a-zñ ]+")
_LETRAS = re.compile(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ]")
_DIGITOS = re.compile(r"\d")
_CERO_DE_MES = re.compile(r"(?<=\d)0(?=ct)")
_GRUPO_RH = re.compile(r"(ab|a|b|o|0)[a-z]?\s*([+-]|positivo|negativo|pos|neg)")
_ENLACES = frozenset({"#", "-", "/", "&", "+", "°", "º", "Nº", "N°"})
_BORDES_ROTULO = re.compile(r"^[^\w¿(]+|[^\w.)]+$")
_MES = r"(?:ene|feb|mar|abr|may|jun|jul|ago|sep|set|oct|nov|dic)[a-z]*"
_FECHA = re.compile(r"\d{1,2}\s*[-/. ]\s*\d{1,2}\s*[-/. ]\s*\d{2,4}|\d{1,2}\s*[-/. ]?\s*" + _MES
                    + r"\s*[-/. ]?\s*\d{2,4}|\d{4}-\d{1,2}-\d{1,2}"
                    r"|\d{1,2}\s+de\s+" + _MES + r"\s+de(?:l)?\s+\d{4}")


def _normal(texto: str) -> str:
    return " ".join(_NO_ALFANUMERICO.sub("", plegar(texto).replace("-", " ")).split())


def _valida_sexo(v: str) -> bool:
    return _normal(v) in {"m", "f", "masculino", "femenino", "hombre", "mujer", "x"}


def _valida_estatura(v: str) -> bool:
    return re.fullmatch(r"[12][.,]\d{2}(?:\s*m)?", v.strip(" .").lower()) is not None


def _valida_rh(v: str) -> bool:
    return _GRUPO_RH.fullmatch(_sin_bordes(v)) is not None


def _rh(v: str) -> str:
    m = _GRUPO_RH.fullmatch(_sin_bordes(v))
    if m is None:
        return v
    return m.group(1).upper().replace("0", "O") + ("-" if m.group(2) in ("-", "negativo", "neg") else "+")


def _sin_bordes(v: str) -> str:
    return plegar(v).strip(" .").lstrip("-—")


def _valida_fecha(v: str) -> bool:
    # La lectura confunde la O de OCT con un cero y lo pega al día («120CT»).
    return _FECHA.search(_CERO_DE_MES.sub(" o", plegar(v))) is not None


def _valida_numero(v: str) -> bool:
    return len(_DIGITOS.findall(v)) >= 5 and not _FECHA.fullmatch(plegar(v).strip(" .,"))


def _valida_edad(v: str) -> bool:
    return re.fullmatch(r"\d{1,3}(?:\s*anos)?", _normal(v)) is not None


def _valida_porcentaje(v: str) -> bool:
    return _DIGITOS.search(v) is not None and len(v) <= 12


def _valida_correo(v: str) -> bool:
    return "@" in v and " " not in v.strip()


def _valida_texto(v: str) -> bool:
    letras = len(_LETRAS.findall(v))
    return letras >= 2 and letras >= 0.6 * (letras + len(_DIGITOS.findall(v)))


def _valida_libre(v: str) -> bool:
    return any(c.isalnum() for c in v)


def _sin_valor(v: str) -> bool:
    return False


_CLASES = {
    "sexo": (_valida_sexo, ("sexo", "genero")),
    "estatura": (_valida_estatura, ("estatura",)),
    "rh": (_valida_rh, ("gs rh", "g s rh", "gsrh", "rh", "grupo sanguineo", "grupo sanguineo y rh", "grupo sanguineo rh",
                        "tipo de sangre")),
    "fecha": (_valida_fecha, ("fecha", "fecha de nacimiento", "fecha y lugar de nacimiento", "fecha de expedicion",
                              "fecha y lugar de expedicion", "fecha de expiracion", "fecha de vencimiento",
                              "fecha del dictamen", "fecha de dictamen", "fecha de estructuracion",
                              "fecha de calificacion", "fecha de accidente", "fecha del accidente", "fecha del evento",
                              "fecha de ingreso", "fecha de radicacion", "fecha de solicitud", "fecha de atencion",
                              "fecha de consulta", "fecha de diagnostico", "fecha de emision", "fecha de la solicitud",
                              "fecha de recibido", "fecha de notificacion")),
    "numero": (_valida_numero, ("numero", "nuip", "no", "numero de documento", "numero de identificacion",
                                "no de documento", "no de identificacion", "documento de identidad", "documento",
                                "identificacion", "cedula", "cc", "nit", "siniestro", "numero de siniestro",
                                "no siniestro", "no de siniestro", "radicado", "numero de radicado", "no de radicado",
                                "radicado no", "expediente", "telefono", "celular", "telefono celular",
                                "telefono fijo", "telefonos", "numero de celular", "historia clinica",
                                "no historia clinica")),
    "edad": (_valida_edad, ("edad",)),
    "porcentaje": (_valida_porcentaje, ("pcl", "porcentaje", "porcentaje de pcl", "perdida de capacidad laboral",
                                        "porcentaje de perdida de capacidad laboral", "deficiencia")),
    "correo": (_valida_correo, ("correo", "correo electronico", "email", "e mail")),
    "texto": (_valida_texto, ("apellidos", "apellido", "primer apellido", "segundo apellido", "nombres", "nombre",
                              "nombre completo", "nombres y apellidos", "apellidos y nombres", "lugar de nacimiento",
                              "lugar de expedicion", "nacionalidad", "estado civil", "ciudad", "municipio",
                              "departamento", "eps", "afp", "arl", "empresa", "empleador", "razon social", "cargo",
                              "ocupacion", "escolaridad", "paciente", "trabajador", "afiliado", "calificado",
                              "beneficiario", "solicitante", "entidad", "entidad calificadora", "tipo de evento",
                              "origen", "tipo de documento", "tipo de identificacion", "aseguradora", "profesion",
                              "actividad economica", "junta")),
    "libre": (_valida_libre, ("cie 10", "cie10", "codigo", "codigo cie 10", "direccion", "direccion de residencia",
                              "barrio", "diagnostico", "diagnosticos", "diagnostico principal")),
    "ninguno": (_sin_valor, ("firma", "indice derecho", "huella", "republica de colombia", "identificacion personal",
                             "cedula de ciudadania", "registraduria nacional del estado civil")),
}
_VOCABULARIO: dict[str, str] = {r: clase for clase, (_, rotulos) in _CLASES.items() for r in rotulos}
_UNA_PALABRA = tuple(r for r in _VOCABULARIO if " " not in r and len(r) >= 4)
# Palabras que en un párrafo aparecen sueltas: solo son rótulo con dos puntos o con mayúscula inicial.
_AMBIGUOS = frozenset({"no", "cc", "numero", "documento", "origen", "codigo", "entidad", "junta", "fecha", "nombre",
                       "cedula", "edad", "cargo", "empresa", "ciudad", "evento"})
_TEXTUALES = frozenset({"texto", "libre"})
_CON_FORMA = frozenset({"sexo", "estatura", "rh", "fecha", "numero", "edad"})


@dataclass(frozen=True)
class Par:
    rotulo: str
    valor: str
    caja: Caja
    confianza: float
    posicion: str

    def texto(self) -> str:
        return f"{self.rotulo}: {self.valor}"

    def con_region(self) -> str:
        duda = " · lectura dudosa" if self.confianza < CONFIANZA_DUDOSA else ""
        return f"{self.texto()} [{region(self.caja)}{duda}]"


@dataclass(frozen=True)
class Tabla:
    filas: tuple[str, ...]
    caja: Caja

    def con_region(self) -> tuple[str, ...]:
        return (f"[Tabla por posición, {region(self.caja)}]", *self.filas)


@dataclass(frozen=True)
class Disposicion:
    pares: tuple[Par, ...] = ()
    tablas: tuple[Tabla, ...] = ()


@dataclass
class _Palabra:
    texto: str
    confianza: float
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def alto(self) -> float:
        return self.y1 - self.y0


@dataclass
class _Tramo:
    palabras: list[_Palabra]
    renglon: int
    clase: str | None = None
    rotulo: str = ""
    dos_puntos: bool = False
    en_linea: list[_Palabra] = field(default_factory=list)
    usado: bool = False
    en_tabla: bool = False
    generico: bool = False
    partido: bool = False

    @property
    def texto(self) -> str:
        return " ".join(p.texto for p in self.palabras)

    @property
    def x0(self) -> float:
        return min(p.x0 for p in self.palabras)

    @property
    def x1(self) -> float:
        return max(p.x1 for p in self.palabras)

    @property
    def y0(self) -> float:
        return min(p.y0 for p in self.palabras)

    @property
    def y1(self) -> float:
        return max(p.y1 for p in self.palabras)

    @property
    def alto(self) -> float:
        altos = sorted(p.alto for p in self.palabras)
        return max(altos[len(altos) // 2], 1.0)

    @property
    def solo_rotulo(self) -> bool:
        return self.clase is not None and not self.en_linea


def region(caja: Caja) -> str:
    x0, y0, x1, y1 = (round(v * 100) for v in caja)
    return f"región: x {x0}-{x1} %, y {y0}-{y1} %"


def analizar(resultado: ResultadoOCR) -> Disposicion:
    ancho, alto = resultado.tamano or TAMANO_SUPUESTO
    palabras = [_Palabra(p.texto, p.confianza, p.caja[0] * ancho, p.caja[1] * alto, p.caja[2] * ancho,
                         p.caja[3] * alto) for p in resultado.palabras if _util(p)]
    if not palabras:
        return Disposicion()
    altos = sorted(p.alto for p in palabras if _alfanumerica(p.texto))
    mediana = altos[len(altos) // 2] if altos else 0.0
    palabras = [p for p in palabras if p.alto >= ALTO_MINIMO_PALABRA * mediana]
    renglones = []
    for i, fila in enumerate(_renglones(palabras, mediana)):
        tramos = [parte for crudo in _tramos(fila, i, mediana) if (tramo := _sin_enlaces_sueltos(crudo))
                  for parte in _partir(tramo)]
        for tramo in tramos:
            _clasificar(tramo)
        renglones.append(tramos)
    _cortar_por_columnas(renglones)
    tablas = _tablas(renglones, ancho, alto)
    pares = [_a_par(p, ancho, alto) for p in _pares(renglones, ancho)]
    return Disposicion(tuple(p for p in pares if p.valor and (p.confianza >= MIN_CONFIANZA_PAR or _con_forma(p)))
                       [:MAX_PARES], tablas)


def _util(p: PalabraOCR) -> bool:
    return p.caja is not None and (_alfanumerica(p.texto) or p.texto in _ENLACES) and p.caja[2] > p.caja[0] \
        and p.caja[3] > p.caja[1]


def _alfanumerica(texto: str) -> bool:
    return any(c.isalnum() for c in texto)


def _sin_enlaces_sueltos(tramo: _Tramo) -> _Tramo | None:
    palabras = tramo.palabras
    while palabras and not _alfanumerica(palabras[0].texto):
        palabras = palabras[1:]
    while palabras and not _alfanumerica(palabras[-1].texto):
        palabras = palabras[:-1]
    if not palabras:
        return None
    tramo.palabras = palabras
    return tramo


def _renglones(palabras: list[_Palabra], mediana: float) -> list[list[_Palabra]]:
    renglones: list[list[_Palabra]] = []
    bandas: list[tuple[float, float]] = []
    altas = []
    for p in sorted(palabras, key=lambda p: (p.y0 + p.y1) / 2):
        if mediana and p.alto > ALTO_MAXIMO_PALABRA * mediana:
            altas.append(p)
            continue
        centro = (p.y0 + p.y1) / 2
        elegido = next((i for i in range(len(renglones) - 1, max(len(renglones) - 4, -1), -1)
                        if bandas[i][0] <= centro <= bandas[i][1] and p.y0 <= sum(bandas[i]) / 2 <= p.y1), None)
        if elegido is None:
            renglones.append([p])
            bandas.append((p.y0, p.y1))
            continue
        renglones[elegido].append(p)
        y0s = sorted(q.y0 for q in renglones[elegido])
        y1s = sorted(q.y1 for q in renglones[elegido])
        bandas[elegido] = (y0s[len(y0s) // 2], y1s[len(y1s) // 2])
    for p in altas:
        centro = (p.y0 + p.y1) / 2
        dentro = [i for i, (y0, y1) in enumerate(bandas) if p.y0 <= (y0 + y1) / 2 <= p.y1]
        if dentro:
            renglones[min(dentro, key=lambda i: abs(sum(bandas[i]) / 2 - centro))].append(p)
        else:
            renglones.append([p])
            bandas.append((p.y0, p.y1))
    orden = sorted(range(len(renglones)), key=lambda i: bandas[i][0])
    return [sorted(renglones[i], key=lambda p: p.x0) for i in orden]


def _tramos(palabras: list[_Palabra], renglon: int, mediana: float) -> list[_Tramo]:
    tope = ALTO_MAXIMO_PALABRA * mediana if mediana else float("inf")
    altos = sorted(p.alto for p in palabras if p.alto <= tope) or [min(p.alto for p in palabras)]
    alto = altos[len(altos) // 2]
    tramos = [_Tramo([palabras[0]], renglon)]
    for previa, palabra in pairwise(palabras):
        if palabra.x0 - previa.x1 > HUECO_TRAMO * alto or max(previa.alto, palabra.alto) > tope:
            tramos.append(_Tramo([palabra], renglon))
        else:
            tramos[-1].palabras.append(palabra)
    return tramos


def _cortar_por_columnas(renglones: list[list[_Tramo]]) -> None:
    for r, tramos in enumerate(renglones):
        rotulos = [t for t in tramos if t.solo_rotulo]
        if len(rotulos) < 2:
            continue
        inicios = sorted(t.x0 - 0.5 * t.alto for t in rotulos)
        alto = sorted(t.alto for t in rotulos)[len(rotulos) // 2]
        for j in (r - 1, r + 1):
            if 0 <= j < len(renglones):
                renglones[j] = [parte for t in renglones[j]
                                for parte in (_cortar(t, inicios) if _bajo_los_rotulos(renglones, r, j, t, alto)
                                              else [t])]


def _bajo_los_rotulos(renglones: list[list[_Tramo]], r: int, j: int, tramo: _Tramo, alto: float) -> bool:
    if tramo.clase is not None:
        return False
    salto = _salto(renglones[r], tramo)
    otro = j + (j - r)
    if salto > MAX_SALTO_COLUMNA * alto:
        return False
    if 0 <= otro < len(renglones):
        vecinos = [t for t in renglones[otro] if t.solo_rotulo and _alineado(t, tramo)]
        if vecinos and _salto(vecinos, tramo) < salto:
            return False
    return True


def _salto(tramos: list[_Tramo], tramo: _Tramo) -> float:
    y0, y1 = min(t.y0 for t in tramos), max(t.y1 for t in tramos)
    return max(tramo.y0 - y1, y0 - tramo.y1, 0.0)


def _cortar(tramo: _Tramo, inicios: list[float]) -> list[_Tramo]:
    grupos: list[tuple[int, list[_Palabra]]] = []
    for palabra in tramo.palabras:
        columna = sum(1 for x in inicios if x <= palabra.x0)
        if grupos and grupos[-1][0] == columna:
            grupos[-1][1].append(palabra)
        else:
            grupos.append((columna, [palabra]))
    if len(grupos) == 1:
        return [tramo]
    return [_Tramo(palabras, tramo.renglon) for _, palabras in grupos]


def _rotulo_en(palabras: list[_Palabra], desde: int = 0) -> int:
    for k in range(min(MAX_PALABRAS_ROTULO, len(palabras) - desde), 0, -1):
        if _clave(" ".join(p.texto for p in palabras[desde:desde + k])) is not None:
            return k
    return 0


def _clave(rotulo: str) -> str | None:
    normal = _normal(rotulo)
    if normal in _VOCABULARIO:
        return normal
    if " " in normal or len(normal) < MIN_LETRAS_DIFUSO or not rotulo[:1].isupper():
        return None
    return next((r for r in _UNA_PALABRA if r[0] == normal[0] and _a_un_cambio(normal, r)), None)


def _a_un_cambio(a: str, b: str) -> bool:
    if abs(len(a) - len(b)) > 1 or a == b:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    corto, largo = (a, b) if len(a) < len(b) else (b, a)
    return any(largo[:i] + largo[i + 1:] == corto for i in range(len(largo)))


def _con_dos_puntos(palabras: list[_Palabra], k: int) -> bool:
    return palabras[k - 1].texto.rstrip().endswith(":") or (len(palabras) > k and palabras[k].texto == ":")


def _partir(tramo: _Tramo) -> list[_Tramo]:
    palabras = tramo.palabras
    partes, i = [], 0
    while i < len(palabras) and (k := _rotulo_en(palabras, i)):
        partes.append(palabras[i:i + k])
        i += k
    if i == len(palabras) and len(partes) > 1:
        return [_Tramo(p, tramo.renglon) for p in partes]
    cortes = [0]
    for j in range(1, len(palabras)):
        k = _rotulo_en(palabras, j)
        if k and _con_dos_puntos(palabras, j + k) and j > cortes[-1]:
            cortes.append(j)
    if len(cortes) == 1:
        return [tramo]
    return [_Tramo(palabras[a:b], tramo.renglon, partido=a > 0) for a, b in zip(cortes, [*cortes[1:], len(palabras)])]


def _clasificar(tramo: _Tramo) -> None:
    palabras = tramo.palabras
    k = _rotulo_en(palabras)
    if k:
        rotulo = " ".join(p.texto for p in palabras[:k])
        clase = _VOCABULARIO[_clave(rotulo)]
        dos_puntos = _con_dos_puntos(palabras, k)
        resto = [p for p in palabras[k:] if p.texto not in (":", "-")] if dos_puntos else palabras[k:]
        if resto and all(len(p.texto) <= 2 and p.confianza < CONFIANZA_RUIDO for p in resto):
            resto, palabras = [], palabras[:k]
        if _clave(rotulo) in _AMBIGUOS and not dos_puntos and not rotulo[:1].isupper():
            return
        if not resto:
            _rotular(tramo, clase, palabras[:k], [], dos_puntos)
        elif dos_puntos or (len(resto) <= MAX_PALABRAS_VALOR_EN_LINEA and clase not in _TEXTUALES
                            and _CLASES[clase][0](" ".join(p.texto for p in resto))):
            _rotular(tramo, clase, palabras[:k], resto, dos_puntos)
        return
    for j, palabra in enumerate(palabras[:MAX_PALABRAS_ROTULO_LIBRE]):
        if palabra.texto.rstrip().endswith(":"):
            texto = " ".join(p.texto for p in palabras[:j + 1])
            if _LETRAS.search(texto[:1]) and not _DIGITOS.search(texto) and len(texto.strip(" :")) >= 2:
                _rotular(tramo, "libre", palabras[:j + 1], palabras[j + 1:], True)
                tramo.generico = True
            return


def _todo_mayusculas(palabras: list[_Palabra]) -> bool:
    letras = [c for p in palabras for c in p.texto if c.isalpha()]
    return bool(letras) and all(c.isupper() for c in letras)


def _rotular(tramo: _Tramo, clase: str, rotulo: list[_Palabra], valor: list[_Palabra], dos_puntos: bool) -> None:
    tramo.clase, tramo.dos_puntos = clase, dos_puntos
    impreso = _BORDES_ROTULO.sub("", " ".join(p.texto for p in rotulo))
    clave = _clave(impreso) if clase != "libre" else None
    if clave is not None and _normal(impreso) != clave:
        impreso = clave.upper() if impreso.isupper() or impreso[1:2].isupper() else clave.capitalize()
    tramo.rotulo = impreso
    tramo.en_linea = valor
    tramo.palabras = rotulo + valor


@dataclass
class _Propuesto:
    rotulo: _Tramo
    valor: list[_Tramo]
    posicion: str


def _pares(renglones: list[list[_Tramo]], ancho: float) -> list[_Propuesto]:
    propuestos: list[_Propuesto] = []
    candidatos: list[tuple[float, int, int, str, _Tramo, _Tramo]] = []
    for r, tramos in enumerate(renglones):
        for i, tramo in enumerate(tramos):
            if tramo.clase in (None, "ninguno") or tramo.en_tabla:
                continue
            if tramo.en_linea:
                if _CLASES[tramo.clase][0](" ".join(p.texto for p in tramo.en_linea)):
                    propuestos.append(_Propuesto(tramo, [], "misma_linea"))
                continue
            for costo, posicion, valor in _vecinos(renglones, r, i, ancho):
                candidatos.append((costo, r, i, posicion, tramo, valor))
    candidatos.sort(key=lambda c: (c[0], c[1], c[2]))
    sentidos = [c[3] for c in _elegidos(candidatos) if c[3] != "derecha"]
    for sentido, otro in (("arriba", "debajo"), ("debajo", "arriba")):
        if len(sentidos) >= MIN_PARES_COSTUMBRE and sentidos.count(sentido) >= FRACCION_COSTUMBRE * len(sentidos):
            candidatos = sorted(((c[0] + PESO_COSTUMBRE * (c[3] == otro), *c[1:]) for c in candidatos),
                                key=lambda c: (c[0], c[1], c[2]))
    for _, _, _, posicion, rotulo, valor in _elegidos(candidatos):
        rotulo.usado = valor.usado = True
        partes = [valor]
        if rotulo.clase in _TEXTUALES and posicion != "derecha":
            partes = _continuar(renglones, partes, posicion)
        propuestos.append(_Propuesto(rotulo, partes, posicion))
    propuestos.sort(key=lambda p: (p.rotulo.renglon, p.rotulo.x0))
    return propuestos


def _elegidos(candidatos: list) -> list:
    rotulos, valores, elegidos = set(), set(), []
    for c in candidatos:
        if id(c[4]) in rotulos or id(c[5]) in valores or c[5].usado:
            continue
        rotulos.add(id(c[4]))
        valores.add(id(c[5]))
        elegidos.append(c)
    return elegidos


def _vecinos(renglones: list[list[_Tramo]], r: int, i: int, ancho: float):
    rotulo = renglones[r][i]
    validador = _CLASES[rotulo.clase][0]
    if i + 1 < len(renglones[r]):
        derecha = renglones[r][i + 1]
        hueco = derecha.x0 - rotulo.x1
        if _candidato(derecha, validador) and hueco <= MAX_HUECO_DERECHA * ancho:
            yield COSTO_DERECHA + hueco / (rotulo.alto * 40) + PESO_DUDA * (1 - _confianza(derecha)), "derecha", derecha
    # Solo un rótulo propio del renglón busca su valor arriba o abajo: el que cierra una frase («Respetados señores:»,
    # «...y teléfono:») no; y el valor encima del rótulo es costumbre de documentos impresos en mayúsculas.
    if rotulo.generico or rotulo.partido:
        return
    arriba = not rotulo.dos_puntos and _todo_mayusculas(rotulo.palabras)
    sentidos = [(1, COSTO_DEBAJO, "debajo")] + ([(-1, COSTO_ARRIBA, "arriba")] if arriba else [])
    for paso, base, posicion in sentidos:
        borde = rotulo.y1 if paso > 0 else rotulo.y0
        for k in range(1, MAX_RENGLONES_VECINOS + 1):
            j = r + paso * k
            if not 0 <= j < len(renglones):
                break
            alineados = [t for t in renglones[j] if _alineado(rotulo, t)]
            if not alineados:
                continue
            tramo = min(alineados, key=lambda t: abs(t.x0 - rotulo.x0))
            salto = (tramo.y0 - borde if paso > 0 else borde - tramo.y1) / max(rotulo.alto, tramo.alto * 0.6)
            if salto > MAX_SALTO_VECINO or tramo.solo_rotulo:
                break
            if _candidato(tramo, validador) and len(tramo.palabras) <= MAX_PALABRAS_VALOR_VERTICAL                     and not (paso < 0 and _cola_de_parrafo(renglones, j, tramo)):
                yield base + max(salto, 0.0) + PESO_DUDA * (1 - _confianza(tramo)), posicion, tramo
            break


def _cola_de_parrafo(renglones: list[list[_Tramo]], j: int, tramo: _Tramo) -> bool:
    return j > 0 and any(len(t.palabras) > MAX_PALABRAS_VALOR_VERTICAL and _alineado(t, tramo)
                         for t in renglones[j - 1])


def _confianza(tramo: _Tramo) -> float:
    return sum(p.confianza for p in tramo.palabras) / len(tramo.palabras)


def _alineado(a: _Tramo, b: _Tramo) -> bool:
    return min(a.x1, b.x1) - max(a.x0, b.x0) > 0 or abs(b.x0 - a.x0) <= HOLGURA_COLUMNA * a.alto


def _candidato(tramo: _Tramo, validador) -> bool:
    return not tramo.usado and not tramo.en_tabla and tramo.clase is None and validador(tramo.texto)


def _continuar(renglones: list[list[_Tramo]], partes: list[_Tramo], posicion: str) -> list[_Tramo]:
    paso = 1 if posicion == "debajo" else -1
    valor = partes[0]
    j = valor.renglon + paso
    if not 0 <= j < len(renglones):
        return partes
    for tramo in renglones[j]:
        salto = (tramo.y0 - valor.y1 if paso > 0 else valor.y0 - tramo.y1) / max(valor.alto, tramo.alto)
        if tramo.usado or tramo.clase is not None or tramo.en_tabla or salto > MAX_SALTO_CONTINUACION \
                or len(tramo.palabras) > MAX_PALABRAS_VALOR_VERTICAL \
                or abs(tramo.x0 - valor.x0) > HOLGURA_COLUMNA * valor.alto or not _valida_texto(tramo.texto):
            continue
        siguiente = j + paso
        if 0 <= siguiente < len(renglones) and any(t.solo_rotulo and not t.usado and _alineado(t, tramo)
                                                   for t in renglones[siguiente]):
            return partes
        tramo.usado = True
        return partes + [tramo] if paso > 0 else [tramo] + partes
    return partes


def _a_par(p: _Propuesto, ancho: float, alto: float) -> Par:
    if p.posicion == "misma_linea":
        valor = p.rotulo.en_linea
        palabras = p.rotulo.palabras
    else:
        valor = [w for t in p.valor for w in t.palabras]
        palabras = p.rotulo.palabras + valor
    rotulo = [w for w in p.rotulo.palabras if w not in valor]
    confianza = min(sum(w.confianza for w in grupo) / len(grupo) for grupo in (rotulo, valor) if grupo)
    texto = " ".join(w.texto for w in valor).strip()
    if _VOCABULARIO.get(_normal(p.rotulo.rotulo)) == "rh":
        texto = _rh(texto)
    return Par(p.rotulo.rotulo, texto, _caja(palabras, ancho, alto),
               round(confianza, 3), p.posicion)


def _caja(palabras: list[_Palabra], ancho: float, alto: float) -> Caja:
    caja = (min(w.x0 for w in palabras) / ancho, min(w.y0 for w in palabras) / alto,
            max(w.x1 for w in palabras) / ancho, max(w.y1 for w in palabras) / alto)
    return tuple(round(min(max(v, 0.0), 1.0), 4) for v in caja)


def _tablas(renglones: list[list[_Tramo]], ancho: float, alto: float) -> tuple[Tabla, ...]:
    tablas: list[Tabla] = []
    r = 0
    while r < len(renglones):
        cabecera = renglones[r]
        if not MIN_COLUMNAS_TABLA <= len(cabecera) <= MAX_COLUMNAS_TABLA or not all(
                _valida_texto(t.texto) and len(t.palabras) <= MAX_PALABRAS_ENCABEZADO and not t.en_linea
                for t in cabecera):
            r += 1
            continue
        filas = []
        j = r + 1
        while j < len(renglones) and len(renglones[j]) >= 2 and not any(
                t.clase is not None or len(t.palabras) > MAX_PALABRAS_CELDA for t in renglones[j]):
            columnas = _columnas(cabecera, renglones[j])
            if columnas is None:
                break
            filas.append((renglones[j], columnas))
            j += 1
        if len(filas) + 1 < MIN_FILAS_TABLA:
            r += 1
            continue
        lineas = []
        palabras = [w for t in cabecera for w in t.palabras]
        for tramo in cabecera:
            tramo.en_tabla = True
        for fila, columnas in filas:
            for tramo in fila:
                tramo.en_tabla = True
                palabras += tramo.palabras
            lineas.append(" | ".join(f"{cabecera[c].texto.rstrip(' :')}: {' '.join(t.texto for t in columnas[c])}"
                                     for c in range(len(cabecera)) if columnas[c]))
        tablas.append(Tabla(tuple(lineas), _caja(palabras, ancho, alto)))
        r = j
    return tuple(tablas)


def _columnas(cabecera: list[_Tramo], fila: list[_Tramo]) -> list[list[_Tramo]] | None:
    columnas: list[list[_Tramo]] = [[] for _ in cabecera]
    limites = [c.x0 for c in cabecera[1:]] + [float("inf")]
    for tramo in fila:
        centro = (tramo.x0 + tramo.x1) / 2
        indice = next(c for c, limite in enumerate(limites) if centro < limite)
        if tramo.x1 < cabecera[0].x0 - 2 * cabecera[0].alto:
            return None
        columnas[indice].append(tramo)
    return columnas if sum(1 for c in columnas if c) >= 2 else None


def en_texto(par: Par, texto: str) -> bool:
    piezas = [re.escape(p) for p in (_normal(par.rotulo), _normal(par.valor)) if p]
    if len(piezas) < 2:
        return False
    patron = re.compile(r"(?<![0-9a-zñ])" + r"\s*".join(piezas) + r"(?![0-9a-zñ])")
    return any(patron.search(_normal(linea)) for linea in texto.splitlines())


def desplazar(disposicion: Disposicion, caja: Caja) -> Disposicion:
    def mover(c: Caja) -> Caja:
        x0, y0, x1, y1 = caja
        return (round(x0 + c[0] * (x1 - x0), 4), round(y0 + c[1] * (y1 - y0), 4),
                round(x0 + c[2] * (x1 - x0), 4), round(y0 + c[3] * (y1 - y0), 4))
    return Disposicion(tuple(Par(p.rotulo, p.valor, mover(p.caja), p.confianza, p.posicion) for p in disposicion.pares),
                       tuple(Tabla(t.filas, mover(t.caja)) for t in disposicion.tablas))


def combinar(*disposiciones: Disposicion) -> Disposicion:
    pares: list[Par] = []
    tablas: list[Tabla] = []
    for d in disposiciones:
        for p in d.pares:
            igual = next((i for i, q in enumerate(pares) if _normal(q.rotulo) == _normal(p.rotulo)
                          and (_normal(q.valor) == _normal(p.valor) or _se_tocan(q.caja, p.caja))), None)
            if igual is None:
                pares.append(p)
            elif (_vale(p), p.confianza) > (_vale(pares[igual]), pares[igual].confianza):
                pares[igual] = p
        tablas += [t for t in d.tablas if all(t.filas != otra.filas for otra in tablas)]
    return Disposicion(tuple(pares), tuple(tablas))


def _se_tocan(a: Caja, b: Caja) -> bool:
    return min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1])


def _vale(p: Par) -> bool:
    clase = _VOCABULARIO.get(_normal(p.rotulo))
    return clase is None or _CLASES[clase][0](p.valor)


def _con_forma(p: Par) -> bool:
    clase = _VOCABULARIO.get(_normal(p.rotulo))
    return clase in _CON_FORMA and _CLASES[clase][0](p.valor)
