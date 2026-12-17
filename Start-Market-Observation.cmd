@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
    echo Steamer Python is unavailable.
    exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" -I -B "tools\record_acceptance_market.py"
