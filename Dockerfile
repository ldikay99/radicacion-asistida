# syntax=docker/dockerfile:1.7
# Imagen base fijada por digest (Debian 13 trixie); se actualiza deliberadamente (escaneo de vulnerabilidades en el
# pipeline). libarchive (BSD-2) es la biblioteca del sistema con la que libarchive-c lee RAR.
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN apt-get update \
    && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends tesseract-ocr libarchive13t64 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 app \
    && install -d -m 0755 /opt/tessdata \
    && install -d -o app -g app -m 0700 /entrada /tmp/datos

# Modelos de Tesseract fijados por versión y sha256 (spa de tessdata_fast 4.1.0, el mismo del paquete tesseract-ocr-spa
# con que se mide la lectura; osd 3.04). El directorio se crea antes con 0755: si lo creara ADD, recibiría el mismo
# --chmod=644 y el usuario app no podría abrir los modelos.
ENV TESSDATA_PREFIX=/opt/tessdata
ADD --chmod=644 --checksum=sha256:6f2e04d02774a18f01bed44b1111f2cd7f3ba7ac9dc4373cd3f898a40ea6b464 \
    https://github.com/tesseract-ocr/tessdata_fast/raw/4.1.0/spa.traineddata /opt/tessdata/spa.traineddata
ADD --chmod=644 --checksum=sha256:9cf5d576fcc47564f11265841e5ca839001e7e6f38ff7f7aacf46d15a96b00ff \
    https://github.com/tesseract-ocr/tessdata/raw/3.04.00/osd.traineddata /opt/tessdata/osd.traineddata

WORKDIR /app
# Dependencias exactas y verificadas por hash (requirements/imagen.txt, generado desde pyproject.toml);
# el paquete propio se instala sin resolver dependencias y pip check confirma que no falta ninguna.
COPY requirements/imagen.txt ./requirements/imagen.txt
RUN pip install --require-hashes --only-binary=:all: -r requirements/imagen.txt
COPY pyproject.toml README.md ./
COPY radicacion ./radicacion
# Los lectores de formatos con bibliotecas nativas deben cargar (libarchive del sistema; OpenJPEG, libavif y libheif
# dentro de las ruedas): si falta alguno, la imagen no se construye.
RUN pip install --no-deps --no-build-isolation . && pip check \
    && python -c "import libarchive, python_calamine, xlrd, pi_heif; from PIL import features; \
assert features.check('jpg_2000') and features.check('avif') and pi_heif.libheif_info()"

USER app
RUN test -r /opt/tessdata/spa.traineddata && test -r /opt/tessdata/osd.traineddata
# Base local y solicitudes de prueba (RAD_AMBIENTE=local): carpetas del usuario app, que también queda como dueño de
# un volumen nuevo montado en ellas.
ENV RAD_DIR_DATOS=/tmp/datos \
    RAD_DIR_ENTRADA=/entrada \
    OMP_THREAD_LIMIT=1

# Una imagen para los dos Cloud Run Jobs y el servicio; RAD_JOB elige cuál corre:
#   RAD_JOB=p1  recepción y lectura      (equivale a python -m radicacion.app.job_p1)
#   RAD_JOB=p2  análisis y radicación    (equivale a python -m radicacion.app.job_p2)
#   RAD_JOB=servicio  servicio HTTP      (equivale a python -m radicacion.servicio)
CMD ["python", "-m", "radicacion.app.ejecutar"]
