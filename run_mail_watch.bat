@echo off
cd /d "%~dp0"
call .venv\Scripts\activate.bat 2>nul
python mail_main.py --watch --popup
pause
