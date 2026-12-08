@echo off
cd /d "%~dp0"
echo %date% %time% launching >> run_stage2_app.log
rem stop any copy already listening on port 5002
for /f "tokens=5" %%a in ('netstat -ano ^| findstr ":5002 " ^| findstr LISTENING') do taskkill /F /PID %%a >nul 2>&1
timeout /t 2 /nobreak >nul
start "Stage2App" /min cmd /c ".venv\Scripts\python.exe stage2_app.py >> stage2_app.log 2>&1"
timeout /t 4 /nobreak >nul
start http://127.0.0.1:5002
