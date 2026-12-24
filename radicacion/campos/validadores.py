from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Mapping
from datetime import date
from functools import lru_cache
from pathlib import Path

import yaml

from radicacion.campos import contacto, divipola, documentos, personas
from radicacion.campos.resultado import Resultado, ok, rechazo, revision
from radicacion.dominio.modelos import TipoGestion
from radicacion.texto import colapsar_espacios, fechas_en, plegar, solo_digitos

RUTA_VALORES = Path(__file__).parent / "catalogos" / "valores.yaml"
FECHA_MINIMA = date(1950, 1, 1)
MAX_VALOR = 300
_SI = {"si", "true", "1", "s"}
_NO = {"no", "false", "0", "n"}
_TOKEN = re.compile(r"[0-9A-Za-z](?:[0-9A-Za-z]|[.,\-](?=[0-9A-Za-z]))*")
_RADICADO_PROPIO = re.compile(r"(ENT|SAL|EXP)(?:19|20)\d{2}\d{10}")

Contexto = Mapping[str, str]
Validador = Callable[[str, Contexto], Resultado]


@lru_cache(maxsize=1)
def _valores() -> dict:
    return yaml.safe_load(RUTA_VALORES.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def valores_catalogo() -> dict[str, dict[str, list[str]]]:
    return {nombre: {codigo: [plegar(a) for a in d["alias"]] for codigo, d in valores.items()}
            for nombre, valores in _valores().items()
            if isinstance(valores, dict) and all(isinstance(d, dict) and "alias" in d for d in valores.values())}


def codigo_sgdea(validador: str, normalizado: str | None, tramite: TipoGestion | str | None = None) -> int | None:
    """Código del valor interno en el catálogo de SGDEA del trámite (None si no está mapeado)."""
    if not normalizado:
        return None
    clave = tramite.value if isinstance(tramite, TipoGestion) else tramite
    if validador == "tipo_documento":
        definicion = documentos.catalogo_tipos().tipos.get(normalizado)
        return _codigo_de_tramite(definicion.codigo_sgdea, definicion.codigo_sgdea_por_tramite, clave)             if definicion else None
    if validador in _CATALOGOS:
        entrada = _valores()[_CATALOGOS[validador]].get(normalizado) or {}
        return _codigo_de_tramite(entrada.get("codigo_sgdea"), entrada.get("codigo_sgdea_por_tramite") or {}, clave)
    if validador == "pais":
        return divipola.codigo_sgdea_pais(normalizado)
    if validador in ("departamento", "municipio"):
        return divipola.id_sgdea(validador, normalizado)
    return None


def _codigo_de_tramite(comun: int | None, por_tramite: Mapping[str, int], tramite: str | None) -> int | None:
    if tramite is not None and tramite in por_tramite:
        return por_tramite[tramite]
    return comun


def catalogos_genero() -> frozenset[str]:
    return frozenset(_valores()["genero_por_fuente"])


def validar_valor_catalogo(catalogo: str, valor: str) -> Resultado:
    plano = colapsar_espacios(plegar(valor))
    for codigo, alias in valores_catalogo()[catalogo].items():
        if plano == plegar(codigo) or plano in alias:
            return ok(codigo)
    return rechazo("valor_desconocido")


def validar_genero(valor: str, catalogo_origen: str | None = None) -> Resultado:
    plano = colapsar_espacios(plegar(valor)).strip(".")
    por_fuente = _valores()["genero_por_fuente"].get(catalogo_origen or "", {})
    if plano in por_fuente:
        return ok(por_fuente[plano]) if por_fuente[plano] else rechazo("sin_dato")
    if plano == "m" or plano.isdigit():
        return revision("genero_ambiguo_sin_catalogo_de_origen", plano.upper())
    return validar_valor_catalogo("genero", plano)


def genero_informado(valor: str | None, catalogo_origen: str | None) -> bool:
    """False si el valor está vacío o es el código de "sin dato" del sistema de origen (p. ej. 1 Ninguno)."""
    if not valor or not str(valor).strip():
        return False
    return validar_genero(str(valor), catalogo_origen).motivo != "sin_dato"


def validar_fecha(valor: str, hoy: date | None = None) -> Resultado:
    fechas = fechas_en(valor)
    if len(fechas) != 1:
        return rechazo("fecha_no_reconocida" if not fechas else "varias_fechas")
    fecha = fechas[0]
    if fecha > (hoy or date.today()):
        return rechazo("fecha_futura", fecha.isoformat())
    if fecha < FECHA_MINIMA:
        return rechazo("fecha_improbable", fecha.isoformat())
    return ok(fecha.isoformat())


def validar_siniestro(valor: str) -> Resultado:
    """9 a 15 dígitos; un número de 10 que empieza por 3 parece celular (revisión); lo demás plausible, revisión."""
    limpio = re.sub(r"[\s.\-]", "", valor).upper()
    if not limpio:
        return rechazo("vacio")
    if set(limpio) == {"0"}:
        return rechazo("solo_ceros", limpio)
    if not limpio.isdigit():
        return revision("caracteres_no_numericos", limpio) if re.fullmatch(r"[A-Z0-9]{5,25}", limpio) \
            else rechazo("caracteres_invalidos")
    if len(limpio) == 10 and limpio[0] == "3":
        return revision("parece_celular", limpio)
    if 9 <= len(limpio) <= 15:
        return ok(limpio)
    if 5 <= len(limpio) <= 20:
        return revision("formato_no_confirmado", limpio)
    return rechazo("longitud_invalida", limpio)


def validar_radicado(valor: str) -> Resultado:
    limpio = re.sub(r"[\s\-_/.]", "", valor).upper()
    if not limpio:
        return rechazo("vacio")
    if _RADICADO_PROPIO.fullmatch(limpio):
        return ok(limpio, prefijo=limpio[:3])
    if re.fullmatch(r"(?:ENT|SAL|EXP)\d{6,20}", limpio):
        return revision("longitud_no_confirmada", limpio)
    if re.fullmatch(r"\d{6,25}", limpio):
        return revision("formato_no_confirmado", limpio)
    if re.search(r"[A-Z]", limpio):
        return rechazo("radicado_de_otra_entidad", limpio)
    return rechazo("formato_invalido", limpio)


def validar_radicado_judicial(valor: str) -> Resultado:
    """Código único del proceso: 23 dígitos."""
    if re.search(r"[A-Za-z]", valor):
        return rechazo("caracteres_no_numericos")
    digitos = solo_digitos(valor)
    return ok(digitos) if len(digitos) == 23 else rechazo("longitud_invalida", digitos)


def si_no(valor: str) -> bool | None:
    texto = plegar(valor.strip())
    return True if texto in _SI else False if texto in _NO else None


def validar_si_no(valor: str) -> Resultado:
    v = si_no(valor)
    return rechazo("valor_desconocido") if v is None else ok("si" if v else "no")


def validar_tipo_gestion(valor: str) -> Resultado:
    clave = plegar(valor.strip())
    validos = {t.value for t in TipoGestion if t != TipoGestion.NO_DETERMINADO}
    return ok(clave) if clave in validos else rechazo("valor_desconocido")


def validar_subtipo(valor: str) -> Resultado:
    clave = plegar(valor.strip())
    return ok(clave) if re.fullmatch(r"[a-z][a-z0-9_]{1,40}", clave) else rechazo("formato_invalido")


def _fecha(texto: str | None) -> date | None:
    fechas = fechas_en(texto) if texto else []
    return fechas[0] if fechas else None


VALIDADORES: dict[str, Validador] = {
    "documento": lambda v, c: documentos.validar_documento(
        v, c.get("tipo_documento"), genero=c.get("genero"), fecha_nacimiento=_fecha(c.get("fecha_nacimiento"))),
    "tipo_documento": lambda v, c: documentos.validar_tipo_documento(v),
    "nit": lambda v, c: documentos.validar_nit(v),
    "nombre_persona": lambda v, c: personas.validar_nombre_persona(v, c.get("tipo_documento")),
    "nombre_o_razon_social": lambda v, c: personas.validar_nombre_o_razon_social(v, c.get("tipo_documento")),
    "correo": lambda v, c: contacto.validar_correo(v),
    "correo_persona": lambda v, c: contacto.validar_correo(v, persona=True),
    "telefono": lambda v, c: contacto.validar_telefono(v),
    "direccion": lambda v, c: contacto.validar_direccion(v),
    "pais": lambda v, c: divipola.validar_pais(v),
    "departamento": lambda v, c: divipola.validar_departamento(v),
    "municipio": lambda v, c: divipola.validar_municipio(v, c.get("departamento")),
    "genero": lambda v, c: validar_genero(v, c.get("catalogo_genero")),
    "fecha": lambda v, c: validar_fecha(v, _fecha(c.get("hoy"))),
    "siniestro": lambda v, c: validar_siniestro(v),
    "radicado": lambda v, c: validar_radicado(v),
    "radicado_judicial": lambda v, c: validar_radicado_judicial(v),
    "si_no": lambda v, c: validar_si_no(v),
    "tipo_remitente": lambda v, c: validar_valor_catalogo("tipo_remitente", v),
    "tipo_evento": lambda v, c: validar_valor_catalogo("tipo_evento", v),
    "condicion_especial": lambda v, c: validar_valor_catalogo("condicion_especial", v),
    "tipo_gestion": lambda v, c: validar_tipo_gestion(v),
    "subtipo": lambda v, c: validar_subtipo(v),
}
_CATALOGOS = {"genero": "genero", "tipo_remitente": "tipo_remitente", "tipo_evento": "tipo_evento",
              "condicion_especial": "condicion_especial"}
_NUMERICOS = {"documento", "siniestro", "radicado", "radicado_judicial"}
_GENERO_EN_TEXTO = {
    "MUJER": re.compile(r"(?<!\w)(?:senora|sra|senorita|identificada|trabajadora|afectada|domiciliada)(?!\w|\()"),
    "HOMBRE": re.compile(r"(?<!\w)(?:senor|sr|identificado|domiciliado)(?!\w|\(|/)")}
_ROTULO_SEXO = re.compile(r"(?<!\w)(?:sexo|genero)(?!\w)")
# el borde de una casilla se lee a veces como una letra pegada a la marca ('60a/íM')
_LETRA_SEXO = re.compile(r"(?:(?<!\w)|(?<=(?<!\w)[il1]))([mfh])(?!\w|[/.]?\s*(?:de\s+)?nac)")
_OPCIONES_SEXO = re.compile(r"(?:sexo|genero)\W*([mfh])\W*(x?)\W*(?:/|o\s)?\W*([mfh])\W*(x?)(?!\w)")
_TELEFONO_EN_TEXTO = re.compile(r"(?<!\d)\(?\+?\d(?:[\s.()\-]{0,3}\d){6,13}(?!\d)")


def validar(validador: str, valor: str | None, contexto: Contexto | None = None) -> Resultado:
    """Caracteres invisibles (formato Unicode): se quitan y el valor queda en revisión."""
    if valor is None or not str(valor).strip():
        return rechazo("vacio")
    if len(valor) > MAX_VALOR:
        return rechazo("longitud_invalida")
    visible = "".join(c for c in valor if unicodedata.category(c) != "Cf")
    resultado = VALIDADORES[validador](visible, contexto or {})
    if visible != valor and resultado.utilizable and resultado.normalizado:
        return revision("caracteres_invisibles", resultado.normalizado, **resultado.detalle)
    return resultado


def genero_en_casilla(cita: str) -> str | None:
    """Letra de la casilla de sexo de un documento. Junto a H, la M es mujer; si no, masculino."""
    plano = colapsar_espacios(plegar(cita or ""))
    if not _ROTULO_SEXO.search(plano):
        return None
    letras = set(_LETRA_SEXO.findall(plano))
    if len(letras) == 1:
        elegida = letras.pop()
        return "MUJER" if elegida == "f" else "HOMBRE"
    opciones = _OPCIONES_SEXO.search(plano)
    if opciones is None or bool(opciones[2]) == bool(opciones[4]):
        return None
    elegida = opciones[1] if opciones[2] else opciones[3]
    return "MUJER" if elegida == "f" or (elegida == "m" and "h" in letras) else "HOMBRE"


def casilla_de_sexo(texto: str, letra: str) -> str | None:
    """Tramo del texto donde esa letra acompaña al rótulo de sexo; None si el texto trae casillas que se contradicen."""
    letra = re.escape(letra.strip())
    tramos = [m[0] for patron in (rf"(?<!\w){letra}(?!\w).{{0,40}}?(?:SEXO|G[EÉ]NERO)(?!\w)",
                                  rf"(?<!\w)(?:SEXO|G[EÉ]NERO)(?!\w).{{0,20}}?(?<!\w){letra}(?!\w)")
              for m in re.finditer(patron, colapsar_espacios(texto), re.IGNORECASE)]
    decididos = [t for t in sorted(tramos, key=len) if genero_en_casilla(t)]
    return decididos[0] if len({genero_en_casilla(t) for t in decididos}) == 1 else None


def nombrado_en_cita(validador: str, valor: str, cita: str) -> bool:
    if validador not in _CATALOGOS:
        return False
    resultado = validar_valor_catalogo(_CATALOGOS[validador], valor)
    alias = valores_catalogo()[_CATALOGOS[validador]].get(resultado.normalizado or "", [])
    plano = colapsar_espacios(plegar(cita or "").replace("_", " "))
    return any(re.search(rf"(?<!\w){re.escape(a)}(?!\w)", plano) for a in alias
               if validador != "genero" or len(a) > 1)


def valor_en_cita(validador: str, valor: str, cita: str) -> bool:
    """El valor debe estar soportado por la cita (no basta con que la cita exista)."""
    if validador in _NUMERICOS:
        objetivo = _alfanumerico(documentos.separar_tipo(valor)[1], validador == "documento")
        tokens = {_alfanumerico(t, validador == "documento") for t in _TOKEN.findall(cita)}
        tokens |= {documentos.clave_documento(m.numero) for m in documentos.menciones(cita)}
        tokens |= {documentos.clave_documento(n) for n, _, _ in documentos.numeros_en(cita)}
        return objetivo in tokens or (validador == "radicado_judicial" and objetivo in solo_digitos(cita))
    if validador == "nit":
        base = documentos.clave_nit(valor)
        return any(documentos.clave_nit(t) == base for t in _TOKEN.findall(cita)) or any(
            documentos.clave_nit(n) == base for n, _, _ in documentos.numeros_en(cita))
    if validador == "telefono":
        digitos = solo_digitos(valor)
        return len(digitos) >= 7 and digitos in {solo_digitos(m) for m in _TELEFONO_EN_TEXTO.findall(cita)} | {
            solo_digitos(m)[-len(digitos):] for m in _TELEFONO_EN_TEXTO.findall(cita)}
    if validador == "fecha":
        return bool(set(fechas_en(valor)) & set(fechas_en(cita)))
    if validador == "si_no":
        return True
    if validador == "correo":
        partido = r"\s*".join(map(re.escape, re.sub(r"\s+", "", plegar(valor))))
        return re.search(rf"(?<![\w.+-]){partido}(?![\w-]|\.\w)", plegar(cita)) is not None
    plano = colapsar_espacios(plegar(cita))
    if validador in ("nombre_persona", "nombre_o_razon_social"):
        palabras = set(re.findall(r"[a-z0-9ñ]+", plano))
        buscadas = [p for p in re.findall(r"[a-z0-9ñ]+", colapsar_espacios(plegar(valor))) if len(p) > 1]
        return bool(buscadas) and all(p in palabras for p in buscadas)
    if validador in _CATALOGOS:
        marcado = genero_en_casilla(cita) if validador == "genero" else None
        if marcado:
            letra = {"M": marcado, "F": "MUJER", "H": "HOMBRE"}.get(valor.strip(" .").upper())
            return (letra or validar_valor_catalogo("genero", valor).normalizado) == marcado
        if nombrado_en_cita(validador, valor, cita):
            return True
        resultado = validar_valor_catalogo(_CATALOGOS[validador], valor)
        if validador == "genero" and resultado.normalizado in _GENERO_EN_TEXTO:
            dichos = {g for g, patron in _GENERO_EN_TEXTO.items() if patron.search(plano)}
            return dichos == {resultado.normalizado}
        return validador == "tipo_evento" and resultado.normalizado is not None and \
            evento_por_diagnostico(cita) == resultado.normalizado
    return colapsar_espacios(plegar(valor)) in plano


_CIE10 = re.compile(r"(?<![A-Za-z0-9])(?P<cap>[A-TV-Z])(?P<num>\d{2})(?:\.?\d{1,2})?(?![A-Za-z0-9])")
_PALABRAS_LESION = re.compile(r"(?<!\w)(?:fractura|luxaci[oó]n|esguince|contusi[oó]n|herida|trauma\w*|amputaci[oó]n|"
                              r"quemadura|ca[ií]da)(?!\w)", re.IGNORECASE)
_PALABRAS_PATOLOGIA = re.compile(r"(?<!\w)(?:patolog[ií]a|s[ií]ndrome|tendinitis|tendinopat[ií]a|epicondilitis|"
                                 r"hipoacusia|lumbalgia|discopat[ií]a|trastorno|bursitis|tenosinovitis)(?!\w)",
                                 re.IGNORECASE)


def evento_por_diagnostico(cita: str) -> str | None:
    lesion = bool(_PALABRAS_LESION.search(cita or ""))
    patologia = bool(_PALABRAS_PATOLOGIA.search(cita or ""))
    for m in _CIE10.finditer(cita or ""):
        if m.group("cap") in "ST":
            lesion = True
        else:
            patologia = True
    if lesion == patologia:
        return None
    return "accidente" if lesion else "enfermedad"


def _alfanumerico(texto: str, sin_ceros: bool) -> str:
    limpio = re.sub(r"[^0-9A-Za-z]", "", texto).upper()
    return limpio.lstrip("0") if sin_ceros else limpio
