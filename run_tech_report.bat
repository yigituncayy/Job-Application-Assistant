@echo off
REM Teknoloji ve beceri acigi raporunu uretir, JSON/CSV disa aktarir ve acar.
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -m app.tech_report --json --csv --open
) else (
    python -m app.tech_report --json --csv --open
)
pause
