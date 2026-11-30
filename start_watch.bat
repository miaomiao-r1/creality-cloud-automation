@echo off
cd /d "%~dp0"
set "PYW="
if exist "%~dp0runtime\pythonw.exe" (
    set "PYW=%~dp0runtime\pythonw.exe"
) else if exist "%~dp0venv\Scripts\pythonw.exe" (
    set "PYW=%~dp0venv\Scripts\pythonw.exe"
) else if exist "%~dp0.venv\Scripts\pythonw.exe" (
    set "PYW=%~dp0.venv\Scripts\pythonw.exe"
) else (
    set "PYW=pythonw"
)
rem 创想云到货监控 - 登录后静默启动
rem 停用：删除启动文件夹中的本文件，并结束 pythonw.exe 进程
start "" "%PYW%" "%~dp0watch_goods.py" --once
