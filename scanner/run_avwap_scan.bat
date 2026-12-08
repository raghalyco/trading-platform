@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (set PY=.venv\Scripts\python.exe) else (set PY=python)
%PY% avwap_scanner.py --universe nifty500 %* > avwap_run.log 2>&1
type avwap_run.log
pause
