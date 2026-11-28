@echo off
rem LinkedIn External Apply (Brave 9331). Runs beside run_indeed.bat (Brave 9332).
title LinkedIn External Apply
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo ERROR: .venv bulunamadi.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" external_main.py --source linkedin
set "RC=%ERRORLEVEL%"
pause
exit /b %RC%
