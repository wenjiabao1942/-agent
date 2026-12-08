@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
set "PYTHONIOENCODING=utf-8"
set "REPLAY_PY=%~dp0..\驱动程序\.venv\Scripts\python.exe"
if not exist "%REPLAY_PY%" goto missing
if /i "%~1"=="--check" goto check
echo 将备份并清空现有业务数据，请先关闭回放和驱动窗口。
choice /c YN /m "确定重新清空吗"
if errorlevel 2 exit /b 0
"%REPLAY_PY%" -B "%~dp0replay_json.py" prepare
set "REPLAY_EXIT=%ERRORLEVEL%"
pause
exit /b %REPLAY_EXIT%
:check
"%REPLAY_PY%" -B "%~dp0replay_json.py" --help
exit /b %ERRORLEVEL%
:missing
echo 找不到回放运行环境，请确认本目录与驱动程序位于同一个项目目录中。
echo "%REPLAY_PY%"
pause
exit /b 1
