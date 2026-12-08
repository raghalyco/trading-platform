@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (set PY=.venv\Scripts\python.exe) else (set PY=python)
%PY% -m pip install -q yfinance pandas requests
%PY% stage2_scanner.py --universe nifty200 %* > stage2_run.log 2>&1
type stage2_run.log
pause
