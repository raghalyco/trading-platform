@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (set PY=.venv\Scripts\python.exe) else (set PY=python)
%PY% luk_scanner.py --universe nifty500 %* > luk_run.log 2>&1
type luk_run.log
pause
