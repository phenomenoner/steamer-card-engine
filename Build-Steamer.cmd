@echo off
setlocal
cd /d "%~dp0frontend"
set "VITE_STEAMER_WORKSHOP_V4=1"
set "TAURI_CONFIG="
set "CARGO_TARGET_DIR="
call npm.cmd run typecheck
if errorlevel 1 goto error
call npm.cmd run build
if errorlevel 1 goto error
cd /d "%~dp0frontend\src-tauri"
cargo build --locked --release --features desktop --bin steamer-desktop --target-dir target
if errorlevel 1 goto error
echo Built Steamer. Run Start-Steamer.cmd or Start-Acceptance-Window.cmd.
exit /b 0
:error
echo Build failed. Close any running source desktop before rebuilding.
pause
exit /b 1
