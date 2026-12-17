@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if not exist ".venv\Scripts\python.exe" (
    echo Steamer Python is unavailable.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -I -B -X utf8 "tools\analyze_market_observation.py" --public-only --open
if errorlevel 1 (
    pause
    exit /b 1
)
