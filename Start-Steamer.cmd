@echo off
setlocal
cd /d "%~dp0"
set "DESKTOP=%~dp0frontend\src-tauri\target\release\steamer-desktop.exe"
if not exist "%DESKTOP%" goto missing
if not exist "frontend\dist\index.html" goto missing
if not exist ".venv\Scripts\python.exe" goto missing
if /i "%~1"=="--acceptance" (
    start "" "%DESKTOP%" --acceptance
) else (
    start "" "%DESKTOP%"
)
exit /b %errorlevel%
:missing
echo Steamer desktop files are missing. Check .venv and run Build-Steamer.cmd.
echo Browser fallback: Start-Acceptance.cmd
pause
exit /b 1
