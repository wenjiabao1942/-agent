@echo off
chcp 65001 >nul
setlocal
set "trafficPackageDir=%~dp0"
set "PYTHONIOENCODING=utf-8"
set "PIP_DISABLE_PIP_VERSION_CHECK=1"
if not exist "%trafficPackageDir%requirements.txt" goto incomplete
if not exist "%trafficPackageDir%traffic_predictor\__main__.py" goto incomplete
if not exist "%trafficPackageDir%models\active.json" goto incomplete
cd /d "%trafficPackageDir%"
if errorlevel 1 goto failed
if not exist "%trafficPackageDir%.venv\Scripts\python.exe" goto setupenv
"%trafficPackageDir%.venv\Scripts\python.exe" -c "import pandas,numpy,xgboost,fastapi,uvicorn,sqlalchemy" >nul 2>&1
if errorlevel 1 goto installdeps
goto serve
:setupenv
python -m venv "%trafficPackageDir%.venv"
if errorlevel 1 goto failed
:installdeps
echo 正在安装或补齐运行依赖，请等待完成。
"%trafficPackageDir%.venv\Scripts\python.exe" -m pip install -r "%trafficPackageDir%requirements.txt"
if errorlevel 1 goto failed
:serve
"%trafficPackageDir%.venv\Scripts\python.exe" -m traffic_predictor serve
if errorlevel 1 goto failed
pause
exit /b 0
:missing
echo 请先运行同一文件夹内的“安装依赖.cmd”。
pause
exit /b 1
:incomplete
echo 程序文件不完整，请先右键压缩包选择“全部解压”，再运行脚本。
pause
exit /b 1
:failed
echo 启动失败，请查看上方错误信息。
pause
exit /b 1
