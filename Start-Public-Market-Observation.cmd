@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if not exist ".venv\Scripts\python.exe" (
    echo Steamer Python is unavailable.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -I -B -X utf8 "tools\record_public_market.py"
if errorlevel 1 (
    pause
    exit /b 1
)
