@echo off
REM Runs the Python script (creates .venv and installs packages on first run)
cd /d "%~dp0"
if not exist ".tmp" mkdir ".tmp"
set TEMP=%~dp0.tmp
set TMP=%~dp0.tmp
if not exist ".venv\Scripts\python.exe" (
  python -m venv .venv
  ".venv\Scripts\python.exe" -m pip install --no-cache-dir -r requirements.txt
)
".venv\Scripts\python.exe" main.py
