from __future__ import annotations

from radicacion.dominio.modelos import TipoDocumento, TipoFragmento
from radicacion.p1_recepcion.fragmentacion import fragmentar
from radicacion.p1_recepcion.lectura import TextoLeido
from radicacion.p1_recepcion.ocr import disposicion
from radicacion.p1_recepcion.ocr.cascada import Motores, leer_pagina
from radicacion.p1_recepcion.ocr.diagnostico import Diagnostico, Preparada
from radicacion.puertos import LineaOCR, PalabraOCR, ResultadoOCR

ANCHO, ALTO = 1000, 630


def resultado(*bloques: tuple[float, float, str, float], ancho: int = ANCHO, alto: int = ALTO,
              orden_tesseract: bool = True) -> ResultadoOCR:
    palabras = []
    lineas = []
    for x, y, texto, letra in bloques:
        cursor = x
        propias = []
        for palabra in texto.split():
            ancho_palabra = 0.6 * letra * len(palabra)
            propias.append(PalabraOCR(palabra, 0.93, (cursor / ancho, y / alto, (cursor + ancho_palabra) / ancho,
                                                      (y + letra) / alto)))
            cursor += ancho_palabra + 0.3 * letra
        palabras += propias
        lineas.append(LineaOCR(texto, 0.93, None))
    texto = "\n".join(t for _, _, t, _ in bloques) if orden_tesseract else ""
    return ResultadoOCR(texto, "prueba", palabras=tuple(palabras), lineas=tuple(lineas), confianza_media=0.93,
                        tamano=(ancho, alto))


def pares(r: ResultadoOCR) -> dict[str, str]:
    return {p.rotulo: p.valor for p in disposicion.analizar(r).pares}


def test_cedula_amarilla_valor_encima_del_rotulo():
    r = resultado((40, 40, "FECHA DE NACIMIENTO", 22), (330, 35, "03-FEB-1969", 32),
                  (40, 100, "IBAGUÉ", 32), (40, 140, "(TOLIMA)", 32), (40, 182, "LUGAR DE NACIMIENTO", 22),
                  (40, 240, "1,55", 32), (180, 240, "A+", 32), (300, 240, "F", 32),
                  (40, 283, "ESTATURA", 22), (180, 283, "G.S. RH", 22), (300, 283, "SEXO", 22),
                  (40, 345, "10-FEB-1987 IBAGUÉ", 32), (40, 388, "FECHA Y LUGAR DE EXPEDICIÓN", 22),
                  (700, 290, "ÍNDICE DERECHO", 20))
    assert pares(r) == {"FECHA DE NACIMIENTO": "03-FEB-1969", "LUGAR DE NACIMIENTO": "IBAGUÉ (TOLIMA)",
                        "ESTATURA": "1,55", "G.S. RH": "A+", "SEXO": "F",
                        "FECHA Y LUGAR DE EXPEDICIÓN": "10-FEB-1987 IBAGUÉ"}


def test_rotulos_pegados_en_un_renglon_se_separan():
    r = resultado((40, 240, "1,55", 32), (175, 240, "A+", 32), (262, 240, "F", 32),
                  (40, 283, "ESTATURA G.S. RH SEXO", 22))
    assert pares(r) == {"ESTATURA": "1,55", "G.S. RH": "A+", "SEXO": "F"}


def test_cedula_digital_rotulo_encima_del_valor():
    r = resultado((420, 170, "Apellidos", 20), (420, 195, "MARTÍNEZ MUÑOZ", 30),
                  (420, 245, "Nombres", 20), (420, 270, "ANDRÉS FELIPE", 30),
                  (420, 320, "Nacionalidad", 20), (570, 320, "Estatura", 20), (700, 320, "Sexo", 20),
                  (420, 345, "COL", 30), (570, 345, "1.77", 30), (700, 345, "M", 30),
                  (420, 395, "Fecha de nacimiento", 20), (700, 395, "G.S. RH", 20),
                  (420, 420, "26 ENE 1991", 30), (700, 420, "AB+", 30))
    assert pares(r) == {"Apellidos": "MARTÍNEZ MUÑOZ", "Nombres": "ANDRÉS FELIPE", "Nacionalidad": "COL",
                        "Estatura": "1.77", "Sexo": "M", "Fecha de nacimiento": "26 ENE 1991", "G.S. RH": "AB+"}


def test_formulario_con_dos_puntos_y_valor_lejos_a_la_derecha():
    r = resultado((100, 100, "Empresa:", 30), (500, 100, "Servicios Andinos S.A.S.", 30),
                  (100, 160, "Sexo:", 30), (500, 160, "F", 30),
                  (100, 220, "Fecha del accidente:", 30), (500, 220, "12/03/2025", 30), ancho=2550, alto=3300)
    assert pares(r) == {"Empresa": "Servicios Andinos S.A.S.", "Sexo": "F", "Fecha del accidente": "12/03/2025"}


def test_valor_que_no_valida_no_se_empareja():
    r = resultado((40, 240, "ESTATURA", 22), (40, 283, "BOGOTÁ", 32), (300, 240, "SEXO", 22), (300, 283, "ZZ", 32))
    assert pares(r) == {}


def test_parrafo_no_produce_pares_ni_tablas():
    r = resultado((100, 100, "El trabajador de sexo masculino presentó dolor lumbar desde el", 30),
                  (100, 145, "año anterior; la fecha del evento fue reportada por la empresa.", 30),
                  (100, 190, "Nombre del paciente reservado por la entidad.", 30), ancho=2550, alto=3300)
    d = disposicion.analizar(r)
    assert d.pares == () and d.tablas == ()


def test_tabla_por_columnas_queda_por_filas_con_su_encabezado():
    filas = [("Fecha", "Diagnóstico", "Origen"), ("01/02/2025", "Lumbago", "Laboral"),
             ("15/03/2025", "Túnel carpiano", "Común"), ("20/04/2025", "Manguito rotador", "Laboral")]
    bloques = [(x, 400 + 80 * n, celda, 34) for n, fila in enumerate(filas) for x, celda in zip((230, 700, 1300), fila)]
    d = disposicion.analizar(resultado(*bloques, ancho=2550, alto=3300))
    assert len(d.tablas) == 1
    assert d.tablas[0].filas == ("Fecha: 01/02/2025 | Diagnóstico: Lumbago | Origen: Laboral",
                                 "Fecha: 15/03/2025 | Diagnóstico: Túnel carpiano | Origen: Común",
                                 "Fecha: 20/04/2025 | Diagnóstico: Manguito rotador | Origen: Laboral")
    assert d.pares == ()


def test_region_y_par_ya_junto_en_el_texto():
    par = disposicion.Par("SEXO", "M", (0.62, 0.41, 0.705, 0.452), 0.9, "arriba")
    assert par.con_region() == "SEXO: M [región: x 62-70 %, y 41-45 %]"
    assert disposicion.en_texto(par, "ESTATURA 1.70 SEXO: M\notra")
    assert not disposicion.en_texto(par, "M\nSEXO")


def test_lo_leido_en_la_tarjeta_vuelve_a_coordenadas_de_la_pagina_y_no_se_duplica():
    tarjeta = disposicion.Disposicion((disposicion.Par("SEXO", "M", (0.5, 0.5, 1.0, 1.0), 0.95, "arriba"),))
    movida = disposicion.desplazar(tarjeta, (0.2, 0.1, 0.6, 0.3))
    assert movida.pares[0].caja == (0.4, 0.2, 0.6, 0.3)
    pagina = disposicion.Disposicion((disposicion.Par("SEXO", "N", (0.41, 0.21, 0.6, 0.3), 0.6, "arriba"),))
    assert [p.valor for p in disposicion.combinar(pagina, movida).pares] == ["M"]


class _OCRFijo:
    motor, version = "prueba", "1"

    def __init__(self, r: ResultadoOCR) -> None:
        self.r = r

    def leer_imagen(self, contenido, mime, opciones=None):
        return self.r


def _sin_filtros(contenido, filtros=None):
    return Preparada(None, Diagnostico(ancho=ANCHO, alto=ALTO, ppp=300, contraste=0.9, tinta=0.1, ruido=0.0,
                                       fondo_irregular=False, en_blanco=False, oscura=False, renglones=4), (), 4)


def test_la_pagina_leida_trae_los_pares_y_llegan_a_fragmentos_citables():
    r = resultado((40, 240, "1,55", 32), (180, 240, "A+", 32), (300, 240, "F", 32),
                  (40, 283, "ESTATURA", 22), (180, 283, "G.S. RH", 22), (300, 283, "SEXO", 22),
                  (40, 40, "REPÚBLICA DE COLOMBIA IDENTIFICACIÓN PERSONAL CÉDULA DE CIUDADANÍA", 22))
    pagina = leer_pagina("", b"imagen", "image/png", Motores(_OCRFijo(r), preparar=_sin_filtros, releer_campos=False,
                                                            leer_tarjetas=False))
    assert {p.rotulo: p.valor for p in pagina.disposicion.pares} == {"ESTATURA": "1,55", "G.S. RH": "A+", "SEXO": "F"}
    leido = TextoLeido("anx_1", "cedula.jpg", TipoDocumento.ANEXO, 2, pagina.texto,
                       pares=tuple(p.con_region() for p in pagina.disposicion.pares
                                   if not disposicion.en_texto(p, pagina.texto)))
    campos = [f for f in fragmentar("sol_1", [leido], 1200) if f.tipo == TipoFragmento.CAMPO]
    assert [f.texto.split(" [")[0] for f in campos] == ["ESTATURA: 1,55", "G.S. RH: A+", "SEXO: F"]
    assert all(f.pagina == 2 and "[región: x " in f.texto for f in campos)


def test_tablas_reconstruidas_van_a_fragmentos_de_tabla():
    leido = TextoLeido("anx_1", "tabla.png", TipoDocumento.ANEXO, 1, "Fecha\n01/02/2025",
                       tablas=("[Tabla por posición, región: x 9-60 %, y 12-30 %]\nFecha: 01/02/2025 | Origen: Laboral",))
    tablas = [f for f in fragmentar("sol_1", [leido], 1200) if f.tipo == TipoFragmento.TABLA]
    assert len(tablas) == 1 and "Fecha: 01/02/2025 | Origen: Laboral" in tablas[0].texto and tablas[0].pagina == 1


def test_valores_pegados_bajo_un_renglon_de_rotulos_se_reparten_por_columnas():
    r = resultado((420, 320, "Nacionalidad", 20), (570, 320, "Estatura", 20), (650, 320, "Sexo", 20),
                  (420, 345, "COL", 30), (570, 345, "1,79 M", 30))
    assert pares(r) == {"Nacionalidad": "COL", "Estatura": "1,79", "Sexo": "M"}


def test_grupo_sanguineo_sin_el_ruido_de_la_lectura():
    r = resultado((40, 240, "Az+", 32), (40, 283, "G.S. RH", 22), (200, 240, "—O-", 32), (200, 283, "RH", 22))
    assert pares(r) == {"G.S. RH": "A+", "RH": "O-"}


def test_ruido_alto_de_una_foto_no_junta_el_rotulo_con_su_valor():
    r = resultado((420, 170, "Apellidos", 20), (420, 195, "MARTÍNEZ MUÑOZ", 30), (300, 150, "ho", 80),
                  (420, 245, "Nombres", 20), (420, 270, "ANDRÉS", 30))
    assert pares(r) == {"Apellidos": "MARTÍNEZ MUÑOZ", "Nombres": "ANDRÉS"}


def test_rotulo_con_una_letra_mal_leida_y_valor_dudoso_con_forma_valida():
    r = resultado((420, 170, "NUuIP", 20), (520, 168, "32.752.902", 26), (420, 245, "Sexo", 20), (420, 270, "F", 30))
    palabras = [p if p.texto != "F" else PalabraOCR("F", 0.05, p.caja) for p in r.palabras]
    d = disposicion.analizar(ResultadoOCR(r.texto, "prueba", palabras=tuple(palabras), tamano=r.tamano))
    assert {p.rotulo: p.valor for p in d.pares} == {"NUIP": "32.752.902", "Sexo": "F"}
    assert [p.con_region().endswith("lectura dudosa]") for p in d.pares] == [False, True]


def test_palabra_de_un_parrafo_parecida_a_un_rotulo_no_es_rotulo():
    r = resultado((100, 100, "seco", 30), (100, 160, "M", 30), ancho=2550, alto=3300)
    assert pares(r) == {}


def test_valor_de_otro_rotulo_que_pasa_bajo_un_renglon_de_rotulos_queda_entero():
    r = resultado((40, 240, "1,55", 32), (180, 240, "A+", 32), (300, 240, "F", 32),
                  (40, 283, "ESTATURA", 22), (180, 283, "G.S. RH", 22), (300, 283, "SEXO", 22),
                  (40, 318, "10-FEB-1987 SANTA MARTA", 32), (40, 354, "FECHA Y LUGAR DE EXPEDICIÓN", 22))
    assert pares(r)["FECHA Y LUGAR DE EXPEDICIÓN"] == "10-FEB-1987 SANTA MARTA"


def test_los_pares_se_buscan_y_se_citan_con_las_herramientas_de_la_ia_y_luego_vuelven_solo_con_su_id():
    from radicacion.p2_analisis.herramientas import HerramientasCaso

    leido = TextoLeido("anx_1", "cedula.jpg", TipoDocumento.ANEXO, 1, "ESTATURA G.S. RH SEXO\n1,55 A+ F",
                       pares=("ESTATURA: 1,55 [región: x 4-15 %, y 41-50 %]", "SEXO: F [región: x 28-34 %, y 41-50 %]"))
    fragmentos = fragmentar("sol_1", [leido], 1200)
    h = HerramientasCaso("sol_1", fragmentos).nueva_consulta()
    primera = h.buscar("sexo")
    assert "SEXO: F [región: x 28-34 %, y 41-50 %]" in primera and "pagina=1" in primera
    assert "ya mostrado arriba con este id" in h.buscar("sexo")
    sexo = next(f for f in fragmentos if f.texto.startswith("SEXO: F"))
    assert h.real(h.etiqueta(sexo.id)) == sexo.id and h.real("D1 p1", "SEXO: F") == sexo.id


def test_carta_y_titulos_de_seccion_no_producen_pares():
    r = resultado((100, 100, "Señores", 30), (100, 140, "ASEGURADORA SINTÉTICA S.A.", 30),
                  (100, 180, "Gerencia de Medicina Laboral", 30), (100, 220, "Ciudad", 30),
                  (100, 300, "Respetados señores:", 30),
                  (100, 350, "Yo, Andrés Felipe Gómez, identificado con cédula de ciudadanía No. 47.971.308, solicito", 30),
                  (100, 390, "la calificación y para notificaciones informo mi correo y teléfono:", 30),
                  (100, 430, "3001234567 y la dirección del trabajador en la ciudad.", 30),
                  (100, 520, "El paciente refiere dolor lumbar crónico asociado a cargas en el", 30),
                  (100, 560, "puesto de trabajo.", 30), (100, 610, "DIAGNÓSTICOS", 30), (100, 650, "Teléfono", 30),
                  (100, 690, "12/03/2025", 30), ancho=2550, alto=3300)
    d = disposicion.analizar(r)
    assert d.pares == () and d.tablas == ()


def test_titulo_partido_por_espacios_y_columnas_de_prosa_no_son_tabla():
    r = resultado((230, 100, "HISTORIA", 34), (700, 100, "CLÍNICA", 34), (1300, 100, "EVOLUCIÓN MÉDICA", 34),
                  (230, 180, "Paciente: Jesús Castaño", 30), (1300, 180, "Fecha: 15-ene-2026", 30),
                  (230, 220, "Nacimiento: 27/09/1963", 30), (1300, 220, "Sexo: M", 30),
                  (230, 300, "columna y movimientos repetitivos de miembros", 30), (1300, 300, "Deficiencia: 18,50", 30),
                  (230, 340, "superiores durante jornadas de diez horas y", 30), (1300, 340, "Origen: laboral", 30),
                  (230, 380, "turnos rotativos en la bodega principal del", 30), (1300, 380, "Fecha: 2025-05-17", 30),
                  ancho=2550, alto=3300)
    assert disposicion.analizar(r).tablas == ()
