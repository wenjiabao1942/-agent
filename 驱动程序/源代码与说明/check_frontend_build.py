"""Check the shipped frontend against source hashes, independent of cwd or file mtimes."""
import argparse
import hashlib
import json
from pathlib import Path

def verify(frontend: Path) -> tuple[bool,str]:
    frontend=frontend.resolve()
    manifest=frontend/'dist/build-manifest.json'
    if not (frontend/'dist/index.html').is_file():return False,'前端尚未构建，请在前端目录运行 npm run build。'
    if not manifest.is_file():return False,'前端缺少构建指纹，请在前端目录重新运行 npm run build。'
    try:
        data=json.loads(manifest.read_text(encoding='utf-8'))
        if data.get('schema_version')!=1 or not isinstance(data.get('files'),dict):raise ValueError('format')
        expected=data['files']
        # Source-less deployments can use an already-built dist; do not require Node on that machine.
        if not (frontend/'src').is_dir():return True,'前端成品部署，可直接运行。'
        current={}
        names=[p.relative_to(frontend).as_posix() for directory in ('src','public') for p in (frontend/directory).rglob('*') if p.is_file()]
        names+=['index.html','package.json','package-lock.json','tsconfig.json','vite.config.ts','scripts/build-manifest.mjs']
        for name in names:
            target=(frontend/name).resolve()
            if not target.is_relative_to(frontend) or not target.is_file():return False,'前端构建输入缺失，请重新构建。'
            current[name]=hashlib.sha256(target.read_bytes()).hexdigest()
        if current!=expected:return False,'前端源码与 dist 不一致，请在前端目录运行 npm run build。'
    except (OSError,ValueError,TypeError):return False,'前端构建指纹无效，请重新构建。'
    return True,'前端源码与构建结果一致。'

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('frontend',type=Path);args=parser.parse_args()
    ok,message=verify(args.frontend)
    if hasattr(__import__('sys').stdout,'reconfigure'):__import__('sys').stdout.reconfigure(encoding='utf-8')
    print(message);raise SystemExit(0 if ok else 1)
