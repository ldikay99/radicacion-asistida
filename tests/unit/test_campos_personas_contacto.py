"""Nombres, razón social, teléfonos, correos, direcciones y DIVIPOLA."""
from __future__ import annotations

import pytest

from radicacion.campos import validar
from radicacion.campos.contacto import normalizar_direccion
from radicacion.campos.divipola import id_sgdea, validar_departamento, validar_municipio, validar_pais
from radicacion.campos.personas import es_razon_social


def estado(r) -> str:
    return "ok" if r.valido else r.severidad


@pytest.mark.parametrize("nombre, normalizado", [
    ("María de los Ángeles Pérez-Gómez", "María de los Ángeles Pérez-Gómez"),
    ("José Ñúñez Müller", "José Ñúñez Müller"),
    ("Ana D'Alessandro", "Ana D'Alessandro"),
    ("Sra. Laura Gómez de la Torre", "Laura Gómez de la Torre"),
    ("LUIS ALBERTO DEL CASTILLO", "LUIS ALBERTO DEL CASTILLO"),
    ("PEREZ GOMEZ, JUAN", "PEREZ GOMEZ JUAN"),
    ("Juan  Carlos   Rodríguez", "Juan Carlos Rodríguez"),
])
def test_nombres_validos(nombre, normalizado):
    r = validar("nombre_persona", nombre)
    assert r.valido and r.normalizado == normalizado, r


@pytest.mark.parametrize("nombre, motivo", [
    ("Juan P3rez", "contiene_digitos"), ("1012345678", "contiene_digitos"), ("juan@correo.co", "basura_ocr"),
    ("Ana | Gómez [", "basura_ocr"), ("N/A", "sin_dato"), ("NOMBRES APELLIDOS", "palabra_de_formulario"),
    ("Sr.", "sin_nombre"), ("Ana; Gómez", "caracteres_invalidos"),
])
def test_nombres_rechazados(nombre, motivo):
    r = validar("nombre_persona", nombre)
    assert (r.severidad, r.motivo) == ("rechazo", motivo), r


@pytest.mark.parametrize("nombre, motivo", [
    ("Juan", "nombre_incompleto"), ("María J. López", "con_iniciales"), ("Ana B Gómez", "letra_suelta"),
    ("GoNZaLEZ Pérez", "mayusculas_mezcladas"), ("Ana Gómez Gómez Gómez", "palabra_repetida"),
    ("Xkqrt Bcdfg Ana", "consonantes_improbables"), ("Ana Bea Clara Diana Elena Fabiola Gina", "demasiadas_palabras"),
    ("Nombre Juan Pérez", "contiene_palabra_de_formulario"),
    ("Inversiones Pérez S.A.S.", "parece_razon_social"), ("Clínica del Norte Ltda", "parece_razon_social"),
    ("Gabriel Junta Ospina", "parece_razon_social"), ("Ana Sá", "parece_razon_social"),
])
def test_nombres_en_revision(nombre, motivo):
    r = validar("nombre_persona", nombre)
    assert (r.severidad, r.motivo) == ("revision", motivo), r


@pytest.mark.parametrize("nombre", ["Ana Sá Gómez", "María Eu Pérez", "Luis Cía Rojas", "Juan Sas Mora"])
def test_forma_societaria_en_medio_del_nombre_no_es_empresa(nombre):
    assert not es_razon_social(nombre)
    assert validar("nombre_persona", nombre).valido


@pytest.mark.parametrize("nombre", ["Construcciones Ficticias S.A.S.", "Construcciones Ficticias S. A. S.",
                                    "Distribuidora Ficticia LTDA", "Energía Ficticia S.A. E.S.P.",
                                    "Comercial Ficticia S.A.S. en liquidación", "Ficticia Uno S.A. NIT 900123456",
                                    "Gabriel Junta Ospina", "Fondo de Pensiones Ficticio", "Unión Temporal Ficticia"])
def test_razon_social_por_forma_al_final_o_palabra_de_entidad_en_cualquier_lugar(nombre):
    assert es_razon_social(nombre)


def test_nombre_o_razon_social_del_remitente():
    assert validar("nombre_o_razon_social", "Empresa Sintética A S.A.S.", {"tipo_documento": "NIT"}).valido
    assert validar("nombre_o_razon_social", "Laura Sintética Uno", {"tipo_documento": "CC"}).valido
    assert validar("nombre_o_razon_social", "Inversiones Uno SAS", {"tipo_documento": "CC"}).motivo == \
        "razon_social_con_documento_de_persona"
    assert validar("nombre_o_razon_social", "12345").severidad == "rechazo"


@pytest.mark.parametrize("nombre", ["Laura Gómez Gómez", "PEDRO SINTETICO SINTETICO", "Ana María Ruiz Ruiz"])
def test_dos_apellidos_iguales_seguidos_son_validos(nombre):
    assert validar("nombre_persona", nombre).valido


@pytest.mark.parametrize("tipo", ["NIT", "SX", "FI"])
def test_afectado_con_documento_de_empresa_se_valida_como_razon_social(tipo):
    r = validar("nombre_persona", "Inversiones Sintéticas Uno S.A.S.", {"tipo_documento": tipo})
    assert r.valido and r.detalle["razon_social"] == "si", r


def test_afectado_con_documento_de_persona_sigue_siendo_persona():
    assert validar("nombre_persona", "Inversiones Sintéticas Uno S.A.S.", {"tipo_documento": "CC"}).motivo == \
        "parece_razon_social"
    assert validar("nombre_persona", "Inversiones Sintéticas Uno S.A.S.").motivo == "parece_razon_social"


def test_esquema_pasa_el_tipo_de_documento_al_nombre_del_afectado():
    from radicacion.campos import cargar_esquema
    d = cargar_esquema().campos["nombre_afectado"]
    assert d.validador == "nombre_persona" and d.contexto == {"tipo_documento": "tipo_documento_afectado"}


@pytest.mark.parametrize("valor, esperado, normalizado, clase", [
    ("3001234567", "ok", "3001234567", "celular"), ("+57 300 123 4567", "ok", "3001234567", "celular"),
    ("573001234567", "ok", "3001234567", "celular"), ("300-123-4567", "ok", "3001234567", "celular"),
    ("(601) 340 32 89", "ok", "6013403289", "fijo"), ("604 555 0102", "ok", "6045550102", "fijo"),
    ("5550201", "revision", "5550201", "fijo"), ("018000918080", "revision", None, "linea_gratuita"),
    ("12345", "rechazo", None, None), ("300 ABC 4567", "rechazo", None, None), ("+1 202 555 0100", "revision", None, None),
])
def test_telefonos(valor, esperado, normalizado, clase):
    r = validar("telefono", valor)
    assert estado(r) == esperado, r
    assert normalizado is None or r.normalizado == normalizado
    assert clase is None or r.detalle.get("clase") == clase


@pytest.mark.parametrize("valor", ["3333333333", "0000000", "+57 333 333 3333", "1111111111", "0", "1234567",
                                   "9876543210", "0123456789"])
def test_telefonos_de_relleno_se_rechazan(valor):
    r = validar("telefono", valor)
    assert (r.severidad, r.motivo) == ("rechazo", "telefono_de_relleno"), r


@pytest.mark.parametrize("prefijo", ["325", "327", "331", "344", "359", "361", "399"])
def test_celular_de_10_digitos_con_prefijo_3xx_es_valido(prefijo):
    r = validar("telefono", f"{prefijo}5550101")
    assert r.valido and r.normalizado == f"{prefijo}5550101" and r.detalle["clase"] == "celular", r


def test_celular_de_bloque_conocido_no_lleva_marca_de_prefijo():
    r = validar("telefono", "3005550101")
    assert r.valido and "prefijo_en_plan" not in r.detalle
    assert validar("telefono", "3255550101").detalle["prefijo_en_plan"] == "no"


@pytest.mark.parametrize("valor", ["325555010", "32555501011", "4555550101"])
def test_solo_3xx_de_10_digitos_cuenta_como_celular(valor):
    assert validar("telefono", valor).severidad == "rechazo"


def test_fijo_de_7_digitos_va_a_revision_no_es_valido():
    r = validar("telefono", "555 0201")
    assert (r.severidad, r.motivo, r.detalle["clase"]) == ("revision", "fijo_sin_indicativo", "fijo")
    assert validar("telefono", "601 555 0201").valido


@pytest.mark.parametrize("valor, normalizado", [
    ("0057 300 5550123", "3005550123"), ("033005550123", "3005550123"), ("03 300 555 01 23", "3005550123"),
    ("Cel. 300 555 0123", "3005550123"), ("Celular: 300.555.0123", "3005550123"), ("WhatsApp 3005550123", "3005550123"),
    ("3005550123 - 3105550199", "3005550123"), ("3005550123-3105550199", "3005550123"),
    ("601 5550123 / 300 5550123", "3005550123"), ("6015550123/24", "6015550123"),
    ("(1) 555 0123", "6015550123"), ("1-5550123", "6015550123"), ("+57 (1) 5550123", "6015550123"),
    ("(57 2) 555 0123", "6025550123"), ("091 5550123", "6015550123"), ("(094) 555 0123", "6045550123"),
    ("07 5 555 0123", "6055550123"), ("PBX 6015550123 ext. 45", "6015550123"), ("+57 (607) 633 5500", "6076335500"),
])
def test_formas_de_escribir_un_telefono(valor, normalizado):
    r = validar("telefono", valor)
    assert r.valido and r.normalizado == normalizado, r


@pytest.mark.parametrize("valor, severidad", [
    ("3OO5550123", "revision"), ("45550123", "revision"),
    ("(3) 5550123", "rechazo"), ("603 5550123", "rechazo"), ("1550123", "rechazo"),
    ("30055501234", "rechazo"), ("300555012", "rechazo"), ("1012345678", "rechazo"),
])
def test_lo_que_no_es_un_telefono_seguro(valor, severidad):
    assert validar("telefono", valor).severidad == severidad


def test_el_indicativo_se_completa_con_el_departamento():
    from radicacion.campos.contacto import _REGION_POR_DEPARTAMENTO, completar_indicativo, mismo_telefono
    from radicacion.campos.divipola import _cargar
    assert set(_REGION_POR_DEPARTAMENTO) == set(_cargar().departamentos)
    assert [completar_indicativo("5550123", d) for d in ("11", "05", "88", "54", None)] == [
        "6015550123", "6045550123", "6085550123", "6075550123", None]
    assert mismo_telefono("5550123", "6015550123") and mismo_telefono("(1) 5550123", "601 555 0123")
    assert not mismo_telefono("5550123", "3005550123") and not mismo_telefono("5550123", "6015550124")


def test_telefono_extranjero_mas_largo_que_sgdea_va_a_revision():
    r = validar("telefono", "+1 305 555 0101")
    assert (r.severidad, r.motivo, r.normalizado) == ("revision", "telefono_extranjero", "+13055550101")
    assert r.detalle["longitud_sgdea"] == "excedida"


def test_telefono_extension_aparte():
    r = validar("telefono", "(601) 340 32 89 ext. 12")
    assert r.normalizado == "6013403289" and r.detalle["extension"] == "12"


@pytest.mark.parametrize("valor, esperado, normalizado", [
    ("Ana.Perez@Correo-Ejemplo.com.co", "ok", "ana.perez@correo-ejemplo.com.co"),
    ("ana(a)ejemplo.com", "revision", "ana@ejemplo.com"), ("ana @ ejemplo . com", "revision", "ana@ejemplo.com"),
    ("noreply@ejemplo.com", "revision", "noreply@ejemplo.com"), ("ana@ejemplo", "rechazo", None),
    ("sin arroba", "rechazo", None), ("a" * 65 + "@ejemplo.com", "rechazo", None),
])
def test_correos(valor, esperado, normalizado):
    r = validar("correo", valor)
    assert estado(r) == esperado and (normalizado is None or r.normalizado == normalizado), r


@pytest.mark.parametrize("valor", ["laura@ninguno.com", "ana@sincorreo.com", "no@no.com", "x@noaplica.co"])
def test_correo_con_dominio_de_relleno_se_rechaza(valor):
    for validador in ("correo", "correo_persona"):
        r = validar(validador, valor)
        assert (r.severidad, r.motivo) == ("rechazo", "correo_de_relleno"), (validador, r)


@pytest.mark.parametrize("valor", ["no@correo.com", "sin@gmail.com", "ninguno@hotmail.com", "noaplica@correo.com",
                                   "na@gmail.com", "N.A@gmail.com", "sin_correo@gmail.com", "no.tiene@yahoo.com",
                                   "correo@gmail.com", "xxxx@gmail.com", "0000@hotmail.com", "correo@empresa.com.co"])
def test_correo_con_parte_local_de_relleno_se_conserva_en_revision(valor):
    for validador in ("correo", "correo_persona"):
        r = validar(validador, valor)
        assert (r.severidad, r.motivo) == ("revision", "correo_de_relleno"), (validador, r)
        assert r.normalizado == valor.lower()


def test_correo_de_una_letra_es_valido():
    assert validar("correo", "j@empresa.com.co").valido


@pytest.mark.parametrize("valor", ["nora.sintetica@gmail.com", "nadia@correo.test", "sinai.perez@ejemplo.com",
                                   "na.perez@ejemplo.com", "contacto@mail.com"])
def test_correos_parecidos_al_relleno_son_validos(valor):
    assert validar("correo_persona", valor).valido


@pytest.mark.parametrize("valor", ["buzon.sintetico@positiva.gov.co", "Radicacion@POSITIVA.GOV.CO",
                                   "area@sub.positiva.gov.co"])
def test_correo_de_la_entidad_no_vale_como_correo_del_afectado(valor):
    r = validar("correo_persona", valor)
    assert (r.severidad, r.motivo) == ("rechazo", "correo_de_la_entidad"), r
    remitente = validar("correo", valor)
    assert remitente.valido and remitente.detalle["dominio_propio"] == "si"


def test_dominio_parecido_al_de_la_entidad_no_es_propio():
    assert validar("correo_persona", "ana@otrapositiva.gov.co").valido
    assert validar("correo_persona", "ana@positiva.gov.co.ejemplo.com").valido


def test_dominios_propios_son_configurables(tmp_path, monkeypatch):
    from radicacion.campos import contacto
    ruta = tmp_path / "propios.yaml"
    ruta.write_text("nits: []\ntelefonos: []\ndominios_correo: [entidad-sintetica.test]\n", encoding="utf-8")
    monkeypatch.setattr(contacto, "RUTA_PROPIOS", ruta)
    contacto.propios.cache_clear()
    try:
        assert validar("correo_persona", "ana@entidad-sintetica.test").motivo == "correo_de_la_entidad"
        assert validar("correo_persona", "ana@positiva.gov.co").valido
    finally:
        contacto.propios.cache_clear()


def test_esquema_usa_el_correo_de_persona_para_el_afectado():
    from radicacion.campos import cargar_esquema
    campos = cargar_esquema().campos
    assert (campos["correo_afectado"].validador, campos["correo_remitente"].validador) == ("correo_persona", "correo")


@pytest.mark.parametrize("valor, normalizada", [
    ("Carrera 87B No. 19A-21 Interior 1 Apartamento 304", "KR 87B 19A 21 IN 1 AP 304"),
    ("Diagonal 50 Bis SUR # 7 A - 20 ESTE", "DG 50 BIS S 7A 20 E"),
    ("Cra. 7 No. 45-10", "KR 7 45 10"), ("Av. Calle 26 # 68-20", "AC 26 68 20"), ("Cll 100 # 10-20 Apto 301", "CL 100 10 20 AP 301"),
    ("Transversal 5 # 12 - 30", "TV 5 12 30"),
])
def test_direcciones_urbanas(valor, normalizada):
    assert normalizar_direccion(valor) == normalizada
    r = validar("direccion", valor)
    assert r.valido and r.detalle["rural"] == "no"


def test_direccion_se_entrega_como_la_escribio_la_persona():
    r = validar("direccion", "Calle 9 Sur  # 9-99, Barrio Ñuñoa, Bogotá")
    assert r.normalizado == "Calle 9 Sur # 9-99, Barrio Ñuñoa, Bogotá"
    assert r.detalle["normalizada"] == "CL 9 S 9 99 BR NUNOA BOGOTA"
    larga = "Vereda El Rosal, finca La Esperanza, " * 8
    assert validar("direccion", larga).severidad == "revision"


def test_direcciones_rurales_y_libres():
    assert validar("direccion", "Vereda El Rosal, finca La Esperanza").detalle["rural"] == "si"
    assert validar("direccion", "Km 5 vía a La Calera").valido
    assert validar("direccion", "Barrio Centro").motivo == "sin_numeracion"
    assert validar("direccion", "Manzana 4 casa 12 barrio Centro").valido
    assert validar("direccion", "   ").severidad == "rechazo"


@pytest.mark.parametrize("valor, codigo", [
    ("05", "05"), ("5", "05"), ("Antioquia", "05"), ("Bogotá D.C.", "11"), ("BOGOTA", "11"), ("Valle", "76"),
    ("Nariño", "52"), ("San Andrés", "88"),
])
def test_departamentos(valor, codigo):
    assert validar_departamento(valor).normalizado == codigo


def test_departamento_invalido():
    assert validar_departamento("03").severidad == "rechazo"
    assert validar_departamento("Atlantida").severidad == "revision"


@pytest.mark.parametrize("valor, departamento, codigo", [
    ("05001", None, "05001"), ("5001", None, "05001"), ("Medellín", None, "05001"), ("Bogotá", None, "11001"),
    ("Cali", None, "76001"), ("Cali - Valle", None, "76001"), ("Medellín, Antioquia", None, "05001"),
    ("Córdoba", "63", "63212"), ("Córdoba", "Quindío", "63212"), ("Cúcuta", None, "54001"), ("Mompós", None, "13468"),
])
def test_municipios(valor, departamento, codigo):
    r = validar_municipio(valor, departamento)
    assert r.valido and r.normalizado == codigo, r


def test_ciudad_escrita_como_departamento_y_nombre_con_articulo():
    assert validar("departamento", "CALI").normalizado == "76"
    assert validar_municipio("CALI", "CALI").normalizado == "76001"
    assert validar_municipio("LA URIBE", "50").normalizado == "50370"
    for texto in ("Lannes", "Rionegro"):
        assert not validar("departamento", texto).valido or validar("departamento", texto).severidad == "revision"


def test_municipio_homonimo_o_de_otro_departamento_va_a_revision():
    assert validar_municipio("Córdoba").motivo == "municipio_homonimo"
    assert validar_municipio("05001", "11").motivo == "municipio_de_otro_departamento"
    assert validar_municipio("Villa Imaginaria").motivo == "municipio_no_reconocido"
    assert validar_municipio("99999").severidad == "rechazo"
    assert validar("municipio", "Córdoba", {"departamento": "23"}).severidad == "revision"


def test_pais_y_codigos_sgdea():
    assert validar_pais("Colombia").normalizado == "CO" and validar_pais("170").normalizado == "CO"
    assert validar_pais("Venezuela").severidad == "revision"
    assert (id_sgdea("departamento", "11"), id_sgdea("municipio", "11001")) == (6, 149)
    assert id_sgdea("municipio", "27493") is None


@pytest.mark.parametrize("valor, normalizada", [
    ("CL 9 # 9 \u2013 99", "CL 9 9 99"), ("KR 45 # 12 \u2014 30", "KR 45 12 30"), ("TV 5 # 12\u201230", "TV 5 12 30"),
])
def test_guion_largo_y_corto_cuentan_como_guion(valor, normalizada):
    r = validar("direccion", valor)
    assert r.valido and r.detalle["normalizada"] == normalizada and r.normalizado == valor, r


@pytest.mark.parametrize("valor, normalizada", [
    ("CRA99 # 9-99", "KR 99 9 99"), ("CL9 # 9-99", "CL 9 9 99"), ("AV9 # 9-99", "AV 9 9 99"),
    ("CALLE99A # 9-99", "CL 99A 9 99"), ("KR 9 N9-99", "KR 9 9 99"), ("Cra 9 No.9-99", "KR 9 9 99"),
])
def test_via_pegada_al_numero(valor, normalizada):
    r = validar("direccion", valor)
    assert r.valido and r.detalle["normalizada"] == normalizada and r.normalizado == valor, r


@pytest.mark.parametrize("valor, normalizada", [
    ("MZ 9 CS 9", "MZ 9 CA 9"), ("Manzana 9 Casa 9", "MZ 9 CA 9"), ("MZ9 CASA9", "MZ 9 CA 9"),
    ("MZ A LOTE 9 Barrio Las Flores", "MZ A LT 9 BR LAS FLORES"), ("Barrio Centro Mz 9 Cs 9", "BR CENTRO MZ 9 CA 9"),
    ("Manzana B apto 301", "MZ B AP 301"),
])
def test_manzana_y_casa_es_formato_valido(valor, normalizada):
    r = validar("direccion", valor)
    assert r.valido and r.detalle["normalizada"] == normalizada and r.detalle["forma"] == "manzana", r
    assert r.normalizado == valor


@pytest.mark.parametrize("valor", ["Lote 9 vía principal", "Casa 99 Barrio Centro", "Barrio La Paz MZ 9", "Urb 9"])
def test_predio_o_barrio_sin_manzana_completa_es_revision_leve(valor):
    r = validar("direccion", valor)
    assert (r.severidad, r.motivo) == ("revision", "predio_sin_nomenclatura"), r


@pytest.mark.parametrize("valor", ["Vereda El Rosal", "Km 9 vía a La Calera", "KM9 vía al mar"])
def test_vereda_y_kilometro_son_rurales_validos(valor):
    r = validar("direccion", valor)
    assert r.valido and r.detalle["rural"] == "si", r


def test_alias_de_municipios_sin_ambiguedad():
    """Cada alias apunta a un municipio que existe y no reemplaza ni duplica un nombre oficial del DANE."""
    import yaml
    from radicacion.campos import divipola
    alias = yaml.safe_load(divipola.RUTA_ALIAS.read_text(encoding="utf-8"))["municipios"]
    oficiales = {}
    for m in divipola._cargar().municipios.values():
        oficiales.setdefault(divipola.normalizar_nombre(m.nombre), set()).add(m.codigo)
    for nombre, codigo in alias.items():
        assert divipola.municipio(codigo) is not None, nombre
        assert oficiales.get(divipola.normalizar_nombre(nombre), {codigo}) == {codigo}, nombre
        assert validar_municipio(nombre).normalizado == codigo, nombre


@pytest.mark.parametrize("valor", ["Bogotá D.C.", "Bogotá, D.C.", "Bogota DC", "Cartagena", "Santa Marta", "Cucuta"])
def test_municipios_por_nombre_comun(valor):
    assert validar_municipio(valor).valido, valor
