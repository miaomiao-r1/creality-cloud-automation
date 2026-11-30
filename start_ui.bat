@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PYW="
if exist "%~dp0runtime\pythonw.exe" (
    set "PYW=%~dp0runtime\pythonw.exe"
) else if exist "%~dp0venv\Scripts\pythonw.exe" (
    set "PYW=%~dp0venv\Scripts\pythonw.exe"
) else if exist "%~dp0.venv\Scripts\pythonw.exe" (
    set "PYW=%~dp0.venv\Scripts\pythonw.exe"
) else (
    where pythonw >nul 2>&1
    if not errorlevel 1 set "PYW=pythonw"
)

if not defined PYW (
    echo [错误] 未检测到可用的 Python 运行时（runtime\pythonw.exe、venv 或系统 pythonw）。
    echo 请下载 GitHub Releases 提供的 Windows 免安装便携版，或安装 Python 3.8+ 后重试。
    pause
    exit /b 1
)

rem 仅清理占用面板端口 8765 的残留 Python 进程，避免误杀其他无关服务
for /f "tokens=5" %%p in ('netstat -ano ^| findstr ":8765 " ^| findstr "LISTENING"') do (
    tasklist /FI "PID eq %%p" /FO CSV /NH | findstr /I "python" >nul && taskkill /f /pid %%p >nul 2>&1
)

start "" "%PYW%" "%~dp0ui_server.py"
exit
