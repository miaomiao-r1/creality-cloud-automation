@echo off
cd /d "%~dp0"
set "PYW=%~dp0venv\Scripts\pythonw.exe"
if not exist "%PYW%" set "PYW=pythonw"

rem 仅清理占用面板端口 8765 的残留 Python 进程，避免误杀其他无关服务
for /f "tokens=5" %%p in ('netstat -ano ^| findstr ":8765 " ^| findstr "LISTENING"') do (
    tasklist /FI "PID eq %%p" /FO CSV /NH | findstr /I "python" >nul && taskkill /f /pid %%p >nul 2>&1
)

start "" "%PYW%" "%~dp0ui_server.py"
exit
