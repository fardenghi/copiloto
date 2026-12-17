#!/bin/bash
# Instala lo que copiloto necesita y no viene en el repo:
#   - audiotee (captura del audio del sistema), compilado desde el código fuente
#   - Silero VAD (detector de voz, ONNX)
#   - las dependencias de Python (vía uv)
set -euo pipefail
cd "$(dirname "$0")"

AUDIOTEE_COMMIT=56ac954369a09318e46b88a6eec33c2d2b0d32a3
SILERO_URL=https://raw.githubusercontent.com/snakers4/silero-vad/v6.3/src/silero_vad/data/silero_vad.onnx
SILERO_SHA256=f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31

[ "$(uname)" = "Darwin" ] || { echo "copiloto funciona solo en macOS (Apple Silicon)."; exit 1; }
command -v uv >/dev/null || { echo "Falta uv: brew install uv"; exit 1; }
command -v swift >/dev/null || { echo "Falta Swift: xcode-select --install"; exit 1; }

echo "→ audiotee"
if [ ! -d vendor/audiotee ]; then
  git clone -q https://github.com/makeusabrew/audiotee.git vendor/audiotee
  git -C vendor/audiotee checkout -q "$AUDIOTEE_COMMIT"
fi
if ! out=$(cd vendor/audiotee && swift build -c release 2>&1); then
  echo "$out" | tail -20; echo "Falló la compilación de audiotee."; exit 1
fi

echo "→ Silero VAD"
mkdir -p modelos
[ -f modelos/silero_vad.onnx ] || curl -sfL -o modelos/silero_vad.onnx "$SILERO_URL"
echo "$SILERO_SHA256  modelos/silero_vad.onnx" | shasum -a 256 -c --quiet || { echo "El checksum de Silero VAD no coincide."; rm modelos/silero_vad.onnx; exit 1; }

echo "→ dependencias de Python"
uv sync --script copiloto.py -q

[ -f config.toml ] || { cp config.example.toml config.toml; echo "→ creé config.toml: completalo antes de arrancar."; }
echo "Listo. Arrancá con: ./copiloto"
