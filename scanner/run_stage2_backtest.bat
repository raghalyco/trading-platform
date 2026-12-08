@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (set PY=.venv\Scripts\python.exe) else (set PY=python)
%PY% stage2_backtest.py --universe nifty200 --months 6 %* > stage2_backtest.log 2>&1
type stage2_backtest.log
pause
