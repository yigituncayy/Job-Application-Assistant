@echo off
cd /d "%~dp0"
start "Easy Apply" ".venv\Scripts\python.exe" easy_main.py
timeout /t 2 /nobreak >nul
start "LinkedIn External" ".venv\Scripts\python.exe" external_main.py
timeout /t 2 /nobreak >nul
start "Shortlist Center" ".venv\Scripts\python.exe" shortlist_main.py
exit /b 0
