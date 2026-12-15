#!/usr/bin/env bash
# Corre un comando con los emuladores de Firestore y Cloud Storage: infra/emuladores.sh python -m pytest -q
set -euo pipefail
FIRESTORE_VERSION=1.22.0
FIRESTORE_SHA256=9b6498b7f62714d67f48f59b3818883cd682dbcd46b9f59511de81c97bb5166c
GCS_VERSION=1.56.1
GCS_SHA256=0f2f9f6884417acd5cc27126a9aa237ccc627372a4aa5008b399641de6db9469
CARPETA="${EMULADORES_DIR:-$HOME/.cache/radicacion-emuladores}"
JAVA="${EMULADORES_JAVA:-java}"
PUERTO_FIRESTORE="${PUERTO_FIRESTORE:-8971}"
PUERTO_GCS="${PUERTO_GCS:-8972}"

descargar() {
  local archivo="$CARPETA/$1"
  if [ ! -f "$archivo" ]; then
    curl -fsSL --retry 3 "$2" -o "$archivo.parcial"
    echo "$3  $archivo.parcial" | sha256sum --check --quiet
    mv "$archivo.parcial" "$archivo"
  fi
}

esperar() {
  for _ in $(seq 60); do
    if (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; then return; fi
    sleep 0.5
  done
  echo "el emulador del puerto $1 no arrancó" >&2
  exit 1
}

mkdir -p "$CARPETA"
descargar "firestore-$FIRESTORE_VERSION.jar" \
  "https://storage.googleapis.com/firebase-preview-drop/emulator/cloud-firestore-emulator-v$FIRESTORE_VERSION.jar" "$FIRESTORE_SHA256"
descargar "gcs-$GCS_VERSION.tar.gz" \
  "https://github.com/fsouza/fake-gcs-server/releases/download/v$GCS_VERSION/fake-gcs-server_${GCS_VERSION}_Linux_amd64.tar.gz" "$GCS_SHA256"
tar -xzf "$CARPETA/gcs-$GCS_VERSION.tar.gz" -C "$CARPETA" fake-gcs-server

trap 'kill $(jobs -p) 2>/dev/null || true' EXIT
"$JAVA" -Xmx1g -jar "$CARPETA/firestore-$FIRESTORE_VERSION.jar" --host 127.0.0.1 --port "$PUERTO_FIRESTORE" \
  >"$CARPETA/firestore.log" 2>&1 &
"$CARPETA/fake-gcs-server" -scheme http -host 127.0.0.1 -port "$PUERTO_GCS" -backend memory \
  -public-host "127.0.0.1:$PUERTO_GCS" >"$CARPETA/gcs.log" 2>&1 &
esperar "$PUERTO_FIRESTORE"
esperar "$PUERTO_GCS"
FIRESTORE_EMULATOR_HOST="127.0.0.1:$PUERTO_FIRESTORE" STORAGE_EMULATOR_HOST="http://127.0.0.1:$PUERTO_GCS" "$@"
