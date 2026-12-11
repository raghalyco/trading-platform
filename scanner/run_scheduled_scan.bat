@echo off
rem Started by the Windows scheduled task "TradingScannerTelegram"
rem (register_scan_schedule.ps1). Runs the scanners and sends results to Telegram.
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (set PY=.venv\Scripts\python.exe) else (set PY=python)
set PYTHONIOENCODING=utf-8
if not exist "..\logs" mkdir "..\logs"
echo ==== %date% %time% START ==== >> "..\logs\scheduled_scan.log"
%PY% scheduled_scan.py %* >> "..\logs\scheduled_scan.log" 2>&1
echo ==== %date% %time% END (exit %errorlevel%) ==== >> "..\logs\scheduled_scan.log"
