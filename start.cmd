@echo off
chcp 65001 >nul
cd /d "%~dp0"

set "PY="
where python >nul 2>nul && set "PY=python"
if not defined PY where py >nul 2>nul && set "PY=py"
if not defined PY (
  echo Python не найден. Установите Python 3 и запустите start.cmd снова.
  pause
  exit /b 1
)

%PY% server.py
if errorlevel 1 pause
