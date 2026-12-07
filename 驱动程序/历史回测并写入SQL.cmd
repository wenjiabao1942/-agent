@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
if not exist ".venv\Scripts\python.exe" call "安装驱动依赖.cmd"
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -B "源代码与说明\driver.py" backtest --origins-per-road 3
:failed
pause
