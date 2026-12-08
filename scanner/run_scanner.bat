@echo off
cd /d "%~dp0"
start "Scanner" /min cmd /c ".venv\Scripts\python.exe app.py >> ..\logs\scanner.log 2>&1"
