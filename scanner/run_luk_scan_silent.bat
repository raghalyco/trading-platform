@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (set PY=.venv\Scripts\python.exe) else (set PY=python)
rem Skip outside the scan window (config.SCAN_RESUME_AT..SCAN_PAUSE_AFTER, Mon-Fri IST)
%PY% market_hours.py > luk_run.log 2>&1
if errorlevel 3 exit /b 0
%PY% luk_scanner.py --universe nifty500 %* > luk_run.log 2>&1
