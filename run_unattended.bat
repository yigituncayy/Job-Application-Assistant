@echo off
rem Mode 3 (gozetimsiz) without the menu, in its own window.
rem Started from here it does not depend on the Claude app: an app update or
rem restart no longer takes the run down with it.
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo ERROR: .venv bulunamadi.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" external_main.py --mode 3 --search-url "https://www.linkedin.com/jobs/search-results/?keywords=system%%20administrator&geoId=91000000&f_TPR=r604800"
set "RC=%ERRORLEVEL%"
pause
exit /b %RC%
