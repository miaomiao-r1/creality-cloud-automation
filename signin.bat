@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PY="
if exist "%~dp0runtime\python.exe" (
    set "PY=%~dp0runtime\python.exe"
) else if exist "%~dp0venv\Scripts\python.exe" (
    set "PY=%~dp0venv\Scripts\python.exe"
) else if exist "%~dp0.venv\Scripts\python.exe" (
    set "PY=%~dp0.venv\Scripts\python.exe"
) else (
    where python >nul 2>&1
    if not errorlevel 1 set "PY=python"
)

if not defined PY (
    echo [错误] 未检测到可用的 Python 运行时（runtime\python.exe、venv 或系统 python）。
    echo 请下载 GitHub Releases 提供的 Windows 免安装便携版，或安装 Python 3.8+ 后重试。
    pause
    exit /b 1
)

"%PY%" "%~dp0creality_checkin.py"
