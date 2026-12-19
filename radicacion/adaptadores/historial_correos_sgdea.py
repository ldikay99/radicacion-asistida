from __future__ import annotations

import threading
import time
from collections import Counter, OrderedDict
from collections.abc import Callable, Iterable
from typing import Any

from radicacion.adaptadores.historico_sgdea import TIPO_DOCUMENTO_NIT
from radicacion.base_conocimiento.consultas_bigquery import TOPE_BYTES_CONSULTA, EjecutorBigQuery, arreglo, escalar
from radicacion.base_conocimiento.identificadores import TablasBigQuery
from radicacion.campos import clave_nit, validar
from radicacion.campos.divipola import pais_de_codigo_sgdea
from radicacion.p2_analisis.fuentes import RADICADOS_RECIENTES, UsoContacto, UsoCorreo
from radicacion.texto import colapsar_espacios, plegar, solo_digitos

MAX_FILAS = 50
_CORREO_SQL = r"LOWER(REGEXP_REPLACE(TRIM(r.email), r'\s+', ' '))"
_NIT_SQL = r"LTRIM(REGEXP_REPLACE(r.numero_documento, r'[^0-9]', ''), '0')"
_CORTE_SQL = ("(@hasta IS NULL OR DATE(m.fecha_radicacion) < @hasta) "
              "AND (@excluir IS NULL OR m.id_radicado <> @excluir)")


def claves_de_nit(nit: str) -> list[str]:
    # La réplica guarda el NIT con o sin el DV pegado: las mismas formas que `clave_nit` lleva a la base.
    base = clave_nit(nit)
    if not base:
        return []
    return [base, *(base + str(d) for d in range(10))] if len(base) == 9 and base[0] in "89" else [base]


class HistorialCorreosSGDEA:
    def __init__(self, proyecto_replica: str, dataset: str, proyecto_consultas: str | None = None,
                 cliente: Any | None = None, *, max_bytes_facturados: int = TOPE_BYTES_CONSULTA,
                 ttl_cache_s: float = 300.0, max_cache: int = 512, reloj: Callable[[], float] = time.monotonic) -> None:
        self._tablas = TablasBigQuery(proyecto_replica, dataset)
        self._bq = EjecutorBigQuery(proyecto_consultas or proyecto_replica, "p2", cliente,
                                    max_bytes_facturados=max_bytes_facturados, solo_lectura=True)
        self._ttl = ttl_cache_s
        self._max_cache = max_cache
        self._reloj = reloj
        self._cache: OrderedDict[tuple, tuple[float, tuple]] = OrderedDict()
        self._candado = threading.Lock()

    def _desde(self) -> str:
        ml, rem = self._tablas.sql("public_medicina_laboral"), self._tablas.sql("public_medicina_laboral_remitente")
        return f"FROM {ml} m JOIN {rem} r ON r.id = m.remitente_id "  # nosec B608 - tablas validadas

    def sql_correos_de(self) -> str:
        return (
            f"WITH usos AS (SELECT {_CORREO_SQL} AS correo, DATE(m.fecha_radicacion) AS dia, "  # nosec B608 - tablas validadas; valores parametrizados
            "ROW_NUMBER() OVER (ORDER BY DATE(m.fecha_radicacion) DESC, m.id_radicado DESC) AS orden "
            + self._desde()
            + f"WHERE r.tipo_documento_id = @tipo_nit AND {_NIT_SQL} IN UNNEST(@claves) "  # nosec B608
            f"AND STRPOS(r.email, '@') > 1 AND {_CORTE_SQL}) "
            "SELECT correo, COUNTIF(orden <= @recientes) AS recientes, COUNT(*) AS total, "
            "CAST(MAX(dia) AS STRING) AS ultima FROM usos GROUP BY correo "
            "ORDER BY recientes DESC, total DESC, correo LIMIT @tope")

    def sql_contacto_de(self) -> str:
        dep, mun = self._tablas.sql("public_departamento"), self._tablas.sql("public_municipio")
        return (
            "SELECT CAST(d.codigodivipola AS STRING) AS departamento, "  # nosec B608 - tablas validadas; valores parametrizados
            "CAST(mu.codigodivipola AS STRING) AS municipio, r.pais_id AS pais, r.direccion, r.telefono "
            + self._desde()
            + f"LEFT JOIN {dep} d ON d.iddepartamento = r.departamento_id "
            f"LEFT JOIN {mun} mu ON mu.idmunicipio = r.municipio_id "
            f"WHERE r.tipo_documento_id = @tipo_nit AND {_NIT_SQL} IN UNNEST(@claves) AND {_CORTE_SQL} "
            "ORDER BY DATE(m.fecha_radicacion) DESC, m.id_radicado DESC LIMIT @recientes")

    def sql_entidades_del_correo(self) -> str:
        return (
            "SELECT r.numero_documento, COUNT(*) AS veces "  # nosec B608 - tablas validadas; valores parametrizados
            + self._desde()
            + f"WHERE r.tipo_documento_id = @tipo_nit AND {_CORREO_SQL} = @correo AND {_CORTE_SQL} "
            "GROUP BY r.numero_documento ORDER BY veces DESC LIMIT @tope")

    @staticmethod
    def _corte(hasta: str | None, excluir: str | None) -> list[Any]:
        return [escalar("hasta", "DATE", hasta), escalar("excluir", "STRING", excluir),
                escalar("tipo_nit", "INT64", TIPO_DOCUMENTO_NIT), escalar("tope", "INT64", MAX_FILAS)]

    # La misma forma sirve a los correos y al contacto de la entidad.
    def parametros_correos_de(self, nit: str, hasta: str | None = None, excluir: str | None = None) -> list[Any]:
        return [arreglo("claves", "STRING", claves_de_nit(nit)), escalar("recientes", "INT64", RADICADOS_RECIENTES),
                *self._corte(hasta, excluir)]

    def parametros_entidades_del_correo(self, correo: str, hasta: str | None = None,
                                        excluir: str | None = None) -> list[Any]:
        return [escalar("correo", "STRING", _correo(correo)), *self._corte(hasta, excluir)]

    def correos_de(self, nit: str, hasta: str | None = None, excluir: str | None = None) -> tuple[UsoCorreo, ...]:
        if not clave_nit(nit):
            return ()
        return self._en_cache(("correos", clave_nit(nit), hasta, excluir), lambda: tuple(
            UsoCorreo(correo=f["correo"], recientes=int(f["recientes"]), total=int(f["total"]), ultima=f["ultima"])
            for f in self._bq.consultar(self.sql_correos_de(), self.parametros_correos_de(nit, hasta, excluir),
                                        "historial_correos")))

    def contacto_de(self, nit: str, hasta: str | None = None, excluir: str | None = None) -> tuple[UsoContacto, ...]:
        if not clave_nit(nit):
            return ()
        return self._en_cache(("contacto", clave_nit(nit), hasta, excluir), lambda: usos_de_contacto(
            dict(f.items()) for f in self._bq.consultar(self.sql_contacto_de(),
                                                        self.parametros_correos_de(nit, hasta, excluir),
                                                        "historial_contacto")))

    def entidades_del_correo(self, correo: str, hasta: str | None = None,
                             excluir: str | None = None) -> tuple[tuple[str, int], ...]:
        if "@" not in (correo or ""):
            return ()

        def consultar() -> tuple[tuple[str, int], ...]:
            veces: Counter[str] = Counter()
            for f in self._bq.consultar(self.sql_entidades_del_correo(),
                                        self.parametros_entidades_del_correo(correo, hasta, excluir),
                                        "historial_entidad_correo"):
                if clave := clave_nit(f["numero_documento"] or ""):
                    veces[clave] += int(f["veces"])
            return tuple(veces.most_common())

        return self._en_cache(("entidades", _correo(correo), hasta, excluir), consultar)

    def _en_cache(self, llave: tuple, consultar: Callable[[], tuple]) -> tuple:
        with self._candado:
            entrada = self._cache.get(llave)
            if entrada is not None and entrada[0] >= self._reloj():
                self._cache.move_to_end(llave)
                return entrada[1]
        valor = consultar()
        with self._candado:
            self._cache[llave] = (self._reloj() + self._ttl, valor)
            self._cache.move_to_end(llave)
            while len(self._cache) > self._max_cache:
                self._cache.popitem(last=False)
        return valor


def usos_de_contacto(radicados: Iterable[dict]) -> tuple[UsoContacto, ...]:
    grupos: dict[str, dict[str, list[str]]] = {d: {} for d in _CLAVE_CONTACTO}
    for radicado in list(radicados)[:RADICADOS_RECIENTES]:
        for dato, clave in _CLAVE_CONTACTO.items():
            valor = _valor_contacto(dato, radicado.get(dato))
            if valor and (k := clave(valor)):
                grupos[dato].setdefault(k, []).append(valor)
    usos = []
    for dato, por_clave in grupos.items():
        if por_clave:
            valores = max(por_clave.values(), key=len)  # empate: el que aparece primero, el más reciente
            usos.append(UsoContacto(dato=dato, valor=valores[0], veces=len(valores),
                                    con_dato=sum(len(v) for v in por_clave.values())))
    return tuple(usos)


def _valor_contacto(dato: str, valor: Any) -> str | None:
    if valor in (None, ""):
        return None
    if dato == "pais":
        try:
            return pais_de_codigo_sgdea(int(valor))
        except (TypeError, ValueError):
            return None
    texto = colapsar_espacios(str(valor))
    if dato in ("departamento", "municipio"):
        cifras = solo_digitos(texto)
        largo = 2 if dato == "departamento" else 5
        return cifras.zfill(largo) if cifras and len(cifras) <= largo else None
    return texto or None


def _normalizado(validador: str) -> Callable[[str], str]:
    def clave(valor: str) -> str:
        resultado = validar(validador, valor)
        return colapsar_espacios(plegar(resultado.normalizado or valor)).upper() if resultado.utilizable else ""
    return clave


_CLAVE_CONTACTO: dict[str, Callable[[str], str]] = {
    "pais": str, "departamento": str, "municipio": str,
    "direccion": _normalizado("direccion"), "telefono": _normalizado("telefono"),
}


def _correo(correo: str) -> str:
    return colapsar_espacios(correo or "").lower()
