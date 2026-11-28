@echo off
rem Indeed External Apply, unattended (mode 3), in its own Brave (port 9332,
rem profile data/browser_profile_indeed). Runs beside run_external_only.bat (LinkedIn).
rem EU countries x roles; settings in external_config.json "indeed".
title Indeed External Apply
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo ERROR: .venv bulunamadi.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" external_main.py --source indeed --mode 3
set "RC=%ERRORLEVEL%"
pause
exit /b %RC%
