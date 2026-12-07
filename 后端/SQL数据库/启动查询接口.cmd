@echo off
pushd "%~dp0"
python -B api_server.py
popd
pause
