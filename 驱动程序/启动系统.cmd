@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
if not exist ".venv\Scripts\python.exe" call "安装驱动依赖.cmd"
if errorlevel 1 goto failed
if not exist "..\前端\dist\index.html" (
  echo 请先在前端目录运行 npm install 和 npm run build。
  goto failed
)
".venv\Scripts\python.exe" -B "源代码与说明\check_frontend_build.py" "..\前端"
if errorlevel 1 goto failed
echo 页面地址：http://127.0.0.1:8780
".venv\Scripts\python.exe" -B "源代码与说明\driver.py" serve --watch
:failed
pause
