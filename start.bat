@echo off
rem One window to start everything.
setlocal
title Job Application Assistant
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  call "%~dp0setup.bat"
  if not exist ".venv\Scripts\python.exe" exit /b 1
)

:menu
cls
echo.
echo  Job Application Assistant
echo  =========================
echo.
echo   1  LinkedIn jobs on employers' sites
echo   2  Indeed jobs
echo   3  LinkedIn Easy Apply
echo   4  Mail window
echo   5  Skills report from saved job adverts
echo.
echo   6  Setup: details, CV, keys, search
echo   7  Check setup
echo   0  Close
echo.
choice /c 12345670 /n /m "  Choose: "
set "PICK=%ERRORLEVEL%"
if "%PICK%"=="1" start "LinkedIn jobs" cmd /c .\run_external_only.bat
if "%PICK%"=="2" start "Indeed jobs" cmd /c .\run_indeed.bat
if "%PICK%"=="3" start "Easy Apply" cmd /k ".venv\Scripts\python.exe" easy_main.py
if "%PICK%"=="4" call "%~dp0run_mail_gui.bat"
if "%PICK%"=="5" ".venv\Scripts\python.exe" -m app.tech_report --json --csv --open
if "%PICK%"=="6" call "%~dp0setup.bat"
if "%PICK%"=="7" call "%~dp0setup.bat" --check & pause
if "%PICK%"=="8" exit /b 0
if "%PICK%"=="0" exit /b 0
goto :menu
