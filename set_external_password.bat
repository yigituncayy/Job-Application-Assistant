@echo off
setlocal
cd /d "%~dp0"
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo .venv bulunamadi. Once install_external.bat calistir.
  pause
  exit /b 1
)
"%PY%" external_manage.py set-password
pause
