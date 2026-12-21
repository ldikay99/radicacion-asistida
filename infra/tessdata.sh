#!/usr/bin/env bash
# Instala en el equipo local los mismos modelos de Tesseract de la imagen (Dockerfile), verificados por sha256.
# Uso: infra/tessdata.sh [carpeta]   y luego   export TESSDATA_PREFIX=<carpeta>
set -euo pipefail
DESTINO="${1:-$HOME/.local/share/radicacion/tessdata}"
MODELOS=(
  "spa.traineddata https://github.com/tesseract-ocr/tessdata_fast/raw/4.1.0/spa.traineddata 6f2e04d02774a18f01bed44b1111f2cd7f3ba7ac9dc4373cd3f898a40ea6b464"
  "osd.traineddata https://github.com/tesseract-ocr/tessdata/raw/3.04.00/osd.traineddata 9cf5d576fcc47564f11265841e5ca839001e7e6f38ff7f7aacf46d15a96b00ff"
)
install -d -m 0755 "$DESTINO"
for linea in "${MODELOS[@]}"; do
  read -r nombre url suma <<<"$linea"
  if [ -f "$DESTINO/$nombre" ] && echo "$suma  $DESTINO/$nombre" | sha256sum -c --quiet - >/dev/null 2>&1; then
    continue
  fi
  temporal="$(mktemp "$DESTINO/.$nombre.XXXXXX")"
  curl -fsSL --proto '=https' --max-time 300 -o "$temporal" "$url"
  if ! echo "$suma  $temporal" | sha256sum -c --quiet -; then
    rm -f "$temporal"
    echo "sha256 distinto en $nombre: no se instala" >&2
    exit 1
  fi
  chmod 0644 "$temporal"
  mv -f "$temporal" "$DESTINO/$nombre"
done
echo "export TESSDATA_PREFIX=$DESTINO"
