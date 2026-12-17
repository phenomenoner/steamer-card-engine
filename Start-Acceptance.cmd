@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "STEAMER_ACCEPTANCE_HOME=%~dp0.state\acceptance-center"
".venv\Scripts\python.exe" -B tools\start_acceptance.py
if errorlevel 1 pause
