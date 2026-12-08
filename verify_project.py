"""Single verification entry. Uses isolated UI fixtures and never calls DeepSeek."""
import argparse
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import urlopen

ROOT=Path(__file__).resolve().parent

def python_in(folder):
    return folder/('.venv/Scripts/python.exe' if os.name=='nt' else '.venv/bin/python')

def npm(*args):
    return ['cmd.exe','/d','/c','npm.cmd',*args] if os.name=='nt' else ['npm',*args]

def run(command,cwd):
    subprocess.run([str(x) for x in command],cwd=cwd,check=True,env=dict(os.environ,PYTHONDONTWRITEBYTECODE='1'))

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--ui',action='store_true');parser.add_argument('--models',action='store_true');args=parser.parse_args()
    driver=ROOT/'驱动程序';py=python_in(driver)
    if not py.is_file():parser.error('请先运行驱动程序/安装驱动依赖.cmd')
    run([py,'-B','-m','unittest','discover','-s','tests','-v'],driver)
    run([py,'-B','publish_runtime.py'],ROOT/'后端/模型运行日志')
    run(npm('test'),ROOT/'前端');run(npm('run','build'),ROOT/'前端')
    run([py,'-B','源代码与说明/check_frontend_build.py',ROOT/'前端'],driver)
    if args.models:
        folder=ROOT/'后端/模型运行日志';model_py=python_in(folder)
        if not model_py.is_file():parser.error('建模工作区的测试环境不存在，请先安装其开发依赖')
        # All model tests use synthetic observations and temporary artifacts.
        # Do not silently skip the inference, SQL round-trip and gap-handling checks.
        run([model_py,'-B','-m','pytest','-q','-p','no:cacheprovider','tests'],folder)
    if args.ui:
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
        process=subprocess.Popen(npm('run','dev','--','--port',str(port),'--strictPort'),cwd=ROOT/'前端',stdout=subprocess.DEVNULL,stderr=subprocess.STDOUT,
                                 creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        try:
            deadline=time.monotonic()+25
            while True:
                if process.poll() is not None:raise RuntimeError('UI测试服务启动失败')
                try:
                    with urlopen(f'http://127.0.0.1:{port}/',timeout=1) as response:
                        if response.status==200:break
                except OSError:pass
                if time.monotonic()>deadline:raise TimeoutError('UI测试服务未就绪')
                time.sleep(.2)
            subprocess.run(npm('run','test:ui'),cwd=ROOT/'前端',check=True,env=dict(os.environ,APP_URL=f'http://127.0.0.1:{port}/'))
        finally:
            if process.poll() is None:
                if os.name=='nt':subprocess.run(['taskkill','/PID',str(process.pid),'/T','/F'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                else:process.terminate()
                process.wait(timeout=10)
    print('PASS：所选检查全部通过。未运行生产训练，未调用DeepSeek，未写入生产库。')

if __name__=='__main__':
    if hasattr(sys.stdout,'reconfigure'):sys.stdout.reconfigure(encoding='utf-8')
    main()
