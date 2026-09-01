@echo off
REM Teknoloji ve Beceri Acigi Analizi penceresini acar (sozluk duzenleme dahil).
cd /d "%~dp0"
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" -m app.tech_gui
) else (
    start "" pythonw -m app.tech_gui
)
