@echo off
setlocal
cd /d "%~dp0"

echo LinkedIn Apply Assistant - External dependencies
 echo.

if not exist ".venv\Scripts\python.exe" (
  echo .venv bulunamadi. Python venv olusturuluyor...
  where py >nul 2>nul
  if errorlevel 1 (
    echo ERROR: Python launcher ^(py^) bulunamadi.
    pause
    exit /b 1
  )
  py -3 -m venv .venv
  if errorlevel 1 goto :fail
)

".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 goto :fail
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto :fail

where node >nul 2>nul
if errorlevel 1 (
  echo.
  echo WARNING: Node.js bulunamadi.
  echo Easy Apply calisir ama External Shortlist MCP icin Node.js + npx gerekli.
) else (
  echo Node:
  node --version
)

where npx >nul 2>nul
if errorlevel 1 (
  echo WARNING: npx bulunamadi.
) else (
  echo npx:
  call npx --version
)

echo.
echo Kurulum tamamlandi. Simdi self_test.bat calistir.
pause
exit /b 0

:fail
echo.
echo Kurulum hatasi.
pause
exit /b 1
