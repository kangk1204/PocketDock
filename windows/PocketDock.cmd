@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONNOUSERSITE=1"
set "PYTHONPATH="
set "PYTHONHOME="
set "POCKETDOCK_DATA=%LOCALAPPDATA%\PocketDock\data"
set "UV_NO_CONFIG=1"
set "UV_PYTHON_PREFERENCE=only-managed"
set "UV_HTTP_RETRIES=3"
set "UV_PYTHON_INSTALL_DIR=%LOCALAPPDATA%\PocketDock\python"
set "UV=%~dp0tools\uv.exe"
set "PY=%~dp0.venv\Scripts\python.exe"
title PocketDock
echo [1/4] 설치 환경 확인 중 / Checking local installation
if not exist "%PY%" (
  powershell.exe -NoProfile -NonInteractive -Command "if ((Get-Item .).PSDrive.Free -lt 6GB) { Write-Host '6 GB free space required'; exit 1 }"
  if errorlevel 1 goto failed
  "%UV%" venv --python 3.11 .venv
  if errorlevel 1 goto failed
)
"%PY%" -X utf8 launcher.py %*
if errorlevel 1 goto failed
exit /b 0
:failed
echo 실행을 완료하지 못했습니다. 네트워크, 디스크 여유 공간 및 위 오류를 확인하고 다시 실행하세요.
echo Check the network, disk space and the error above before retrying.
if not "%~1"=="--check" pause
exit /b 1
