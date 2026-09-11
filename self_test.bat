@echo off
setlocal
cd /d "%~dp0"

set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo ERROR: .venv\Scripts\python.exe bulunamadi. Once install_external.bat calistir.
  if /I not "%~1"=="--no-pause" pause
  exit /b 1
)

"%PY%" tools\check.py %*
set "CHECK_RESULT=%ERRORLEVEL%"
if /I not "%~1"=="--no-pause" pause
exit /b %CHECK_RESULT%
