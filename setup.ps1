# Installs what copiloto needs on Windows that isn't in the repo:
#   - Silero VAD (speech detector, ONNX)
#   - the Python dependencies (via uv)
# Run it from PowerShell:  powershell -ExecutionPolicy Bypass -File setup.ps1
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$SileroUrl = "https://raw.githubusercontent.com/snakers4/silero-vad/v6.3/src/silero_vad/data/silero_vad.onnx"
$SileroSha256 = "f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31"

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "uv is missing: https://docs.astral.sh/uv/getting-started/installation/"
    exit 1
}

Write-Host "-> Silero VAD"
New-Item -ItemType Directory -Force -Path models | Out-Null
if (-not (Test-Path models\silero_vad.onnx)) {
    Invoke-WebRequest -Uri $SileroUrl -OutFile models\silero_vad.onnx -UseBasicParsing
}
$sum = (Get-FileHash models\silero_vad.onnx -Algorithm SHA256).Hash.ToLower()
if ($sum -ne $SileroSha256) {
    Remove-Item models\silero_vad.onnx
    Write-Host "Silero VAD checksum mismatch."
    exit 1
}

Write-Host "-> Python dependencies"
uv sync --script copiloto.py -q
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

if (-not (Test-Path config.toml)) {
    Copy-Item config.example.toml config.toml
    Write-Host "-> created config.toml: fill it in before starting."
}
Write-Host "Done. Start with: .\copiloto.cmd"
