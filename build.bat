@echo off
REM One-click build: creates .venv if needed, installs everything, builds dist\PurgeOS\PurgeOS.exe
cd /d "%~dp0"
REM keep temp files on this drive (avoids "No space left on device" on a full C:)
if not exist ".tmp" mkdir ".tmp"
set TEMP=%~dp0.tmp
set TMP=%~dp0.tmp
if not exist ".venv\Scripts\python.exe" python -m venv .venv
".venv\Scripts\python.exe" -m pip install --no-cache-dir -r requirements.txt -r requirements-dev.txt
".venv\Scripts\python.exe" build.py --onedir
echo.
echo Finished. Your app: dist\PurgeOS\PurgeOS.exe
pause
