@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo ERROR: Setup has not been completed.
    echo Run install.bat first.
    pause
    exit /b 1
)

".venv\Scripts\python.exe" main.py
set "EXIT_CODE=%ERRORLEVEL%"

if not "%EXIT_CODE%"=="0" (
    echo.
    echo The program closed with error code %EXIT_CODE%.
    echo Check the data\debug folder and copy the terminal error.
)

pause
exit /b %EXIT_CODE%
