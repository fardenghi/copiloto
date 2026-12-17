#!/bin/bash
# Installs what copiloto needs that isn't in the repo (macOS and Linux; on Windows use setup.ps1):
#   - audiotee (macOS system audio capture), built from source
#   - Silero VAD (speech detector, ONNX)
#   - the Python dependencies (via uv)
set -euo pipefail
cd "$(dirname "$0")"

AUDIOTEE_COMMIT=56ac954369a09318e46b88a6eec33c2d2b0d32a3
SILERO_URL=https://raw.githubusercontent.com/snakers4/silero-vad/v6.3/src/silero_vad/data/silero_vad.onnx
SILERO_SHA256=f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31

command -v uv >/dev/null || { echo "uv is missing: https://docs.astral.sh/uv/getting-started/installation/"; exit 1; }

case "$(uname)" in
  Darwin)
    command -v swift >/dev/null || { echo "Swift is missing: xcode-select --install"; exit 1; }
    echo "→ audiotee"
    if [ ! -d vendor/audiotee ]; then
      git clone -q https://github.com/makeusabrew/audiotee.git vendor/audiotee
      git -C vendor/audiotee checkout -q "$AUDIOTEE_COMMIT"
    fi
    if ! out=$(cd vendor/audiotee && swift build -c release 2>&1); then
      echo "$out" | tail -20; echo "audiotee failed to build."; exit 1
    fi
    ;;
  Linux)
    # System audio is read from the PulseAudio/PipeWire monitor through libpulse.
    if ! ldconfig -p 2>/dev/null | grep -q libpulse.so; then
      echo "libpulse is missing. On Ubuntu/Debian: sudo apt install libpulse0"; exit 1
    fi
    ;;
  *)
    echo "Unsupported system: $(uname). On Windows, run setup.ps1."; exit 1 ;;
esac

echo "→ Silero VAD"
mkdir -p models
[ -f models/silero_vad.onnx ] || curl -sfL -o models/silero_vad.onnx "$SILERO_URL"
if command -v sha256sum >/dev/null; then sum=$(sha256sum models/silero_vad.onnx | cut -d' ' -f1)
else sum=$(shasum -a 256 models/silero_vad.onnx | cut -d' ' -f1); fi
[ "$sum" = "$SILERO_SHA256" ] || { echo "Silero VAD checksum mismatch."; rm models/silero_vad.onnx; exit 1; }

echo "→ Python dependencies"
uv sync --script copiloto.py -q

[ -f config.toml ] || { cp config.example.toml config.toml; echo "→ created config.toml: fill it in before starting."; }
echo "Done. Start with: ./copiloto"
