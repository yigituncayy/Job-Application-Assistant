@echo off
REM Gelen kutusu triyaji penceresini acar.
cd /d "%~dp0"
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" -m app.mailbox.gui
) else (
    start "" pythonw -m app.mailbox.gui
)
