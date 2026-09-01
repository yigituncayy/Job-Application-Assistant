@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo ERROR: .venv bulunamadi.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" external_main.py
set "RC=%ERRORLEVEL%"
pause
exit /b %RC%
