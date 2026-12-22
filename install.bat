@echo off
setlocal
cd /d "%~dp0"

echo LinkedIn Apply Assistant - Setup
echo.

set "PY_CMD="
py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if not errorlevel 1 set "PY_CMD=py -3"

if not defined PY_CMD (
    python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
    if not errorlevel 1 set "PY_CMD=python"
)

if not defined PY_CMD (
    echo ERROR: Python 3.10 or newer was not found.
    echo Install Python from python.org and enable "Add Python to PATH".
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo Creating virtual environment...
    call %PY_CMD% -m venv .venv
    if errorlevel 1 goto :error
)

echo Updating pip...
".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 goto :error

echo Installing Python packages...
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto :error

echo Installing Playwright Chromium...
".venv\Scripts\python.exe" -m playwright install chromium
if errorlevel 1 goto :error

if not exist "app\external\profile.json" copy "app\external\profile.example.json" "app\external\profile.json" >nul
if not exist "app\external\career_knowledge.json" copy "app\external\career_knowledge.example.json" "app\external\career_knowledge.json" >nul

echo.
echo Setup completed successfully.
echo You can now run start.bat or run.bat.
pause
exit /b 0

:error
echo.
echo ERROR: Setup failed. Copy the complete error output and send it for review.
pause
exit /b 1
