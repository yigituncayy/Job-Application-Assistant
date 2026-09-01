@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo ERROR: Setup has not been completed. Run install.bat first.
    pause
    exit /b 1
)

".venv\Scripts\python.exe" manage.py %*
