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
if exist "%trafficPackageDir%.venv\Scripts\python.exe" goto install
python -m venv "%trafficPackageDir%.venv"
if errorlevel 1 goto failed
:install
"%trafficPackageDir%.venv\Scripts\python.exe" -m pip install -r "%trafficPackageDir%requirements.txt"
if errorlevel 1 goto failed
echo.
echo 安装成功。接下来运行“启动预测接口.cmd”。
pause
exit /b 0
:incomplete
echo.
echo 程序文件不完整，可能正在压缩包的临时目录中运行。
echo 请关闭窗口，右键“交通预测程序.zip”，选择“全部解压”。
echo 在完整解压后的“交通预测程序”文件夹中重新运行本脚本。
pause
exit /b 1
:failed
echo.
echo 安装失败，请检查上方错误信息。请确认已安装 Python 3.12。
pause
exit /b 1
