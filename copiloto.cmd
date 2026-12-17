@echo off
rem Starts copiloto on Windows with its environment's Python.
cd /d "%~dp0"
set "PY="
for /f "delims=" %%i in ('uv python find --script copiloto.py 2^>nul') do set "PY=%%i"
if not defined PY (
  uv sync --script copiloto.py -q
  for /f "delims=" %%i in ('uv python find --script copiloto.py') do set "PY=%%i"
)
"%PY%" copiloto.py %*
