@echo off
rem First-time setup on a new computer, and every later change.
rem   setup.bat            guided setup, or a menu when already set up
rem   setup.bat --check    show what is ready
setlocal
title Job Application Assistant - Setup
cd /d "%~dp0"

echo.
echo  Job Application Assistant - Setup
echo  =================================
echo.

if exist ".venv\Scripts\python.exe" goto :packages

call :find_python
if not defined PY_CMD call :offer_python
if not defined PY_CMD goto :no_python

echo  Creating the Python environment...
%PY_CMD% -m venv .venv
if errorlevel 1 goto :failed

:packages
fc /b requirements.txt ".venv\installed.txt" >nul 2>&1
if not errorlevel 1 goto :wizard
echo  Installing packages. This takes a minute or two...
".venv\Scripts\python.exe" -m pip install --quiet --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto :failed
copy /y requirements.txt ".venv\installed.txt" >nul

:wizard
".venv\Scripts\python.exe" -m app.setup_wizard %*
set "RC=%ERRORLEVEL%"
if "%~1"=="" pause
exit /b %RC%

:find_python
set "PY_CMD="
py -3 -c "import sys; raise SystemExit(sys.version_info < (3, 10))" >nul 2>&1
if not errorlevel 1 set "PY_CMD=py -3"
if defined PY_CMD exit /b 0
python -c "import sys; raise SystemExit(sys.version_info < (3, 10))" >nul 2>&1
if not errorlevel 1 set "PY_CMD=python"
if defined PY_CMD exit /b 0
if exist "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" set PY_CMD="%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
exit /b 0

:offer_python
where winget >nul 2>&1
if errorlevel 1 exit /b 0
echo  Python 3.10 or newer is needed and was not found.
choice /c YN /n /m "  Install Python 3.13 now? [Y/N] "
if errorlevel 2 exit /b 0
winget install -e --id Python.Python.3.13 --scope user
call :find_python
exit /b 0

:no_python
echo.
echo  Install Python 3.10 or newer from https://www.python.org/downloads/
echo  Tick "Add Python to PATH" in its installer, then run setup.bat again.
pause
exit /b 1

:failed
echo.
echo  Setup stopped. The message above says why. Fix it and run setup.bat again.
pause
exit /b 1
