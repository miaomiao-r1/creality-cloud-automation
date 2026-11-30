@echo off
cd /d "%~dp0"
set "PYW=%~dp0venv\Scripts\pythonw.exe"
if not exist "%PYW%" set "PYW=pythonw"
rem 创想云到货监控 - 登录后静默启动
rem 停用：删除启动文件夹中的本文件，并结束 pythonw.exe 进程
start "" "%PYW%" "%~dp0watch_goods.py" --once
