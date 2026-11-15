@echo off
setlocal
cd /d "%~dp0"
where python >nul 2>&1
if errorlevel 1 (
echo Please install Python 3.12 and enable Add Python to PATH.
pause
exit /b 1
)
where ffmpeg >nul 2>&1
if errorlevel 1 (
echo FFmpeg is missing. See README.md for installation instructions.
pause
exit /b 1
)
powershell -NoProfile -Command "try { Invoke-WebRequest http://127.0.0.1:3211/api/styles -UseBasicParsing -TimeoutSec 2 | Out-Null; exit 0 } catch { exit 1 }"
if not errorlevel 1 (
echo Port 3211 is already running. Opening the existing app.
start "" http://127.0.0.1:3211
exit /b
)
if not exist ".venv\Scripts\python.exe" python -m venv .venv
if errorlevel 1 goto failed
.venv\Scripts\python.exe -m pip install -r requirements.txt
if errorlevel 1 goto failed
start "" http://127.0.0.1:3211
.venv\Scripts\python.exe server.py
pause
exit /b
:failed
echo Setup failed. See the error above.
pause
exit /b 1
