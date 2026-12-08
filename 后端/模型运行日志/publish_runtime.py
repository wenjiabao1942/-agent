"""Check/sync the independent runtime from the training workspace, without training."""
import argparse
import hashlib
import json
import shutil
from pathlib import Path

BASE=Path(__file__).resolve().parent
ROOT=next((p for p in BASE.parents if (p/'前端').is_dir() and (p/'后端').is_dir()),None)
COMMON=('data.py','prediction.py','repositories.py','paths.py')
FIELDS=('road_id','road_name','direction','status','reason','window','v_free_kmh','model_file','model_sha256','model_quality','warnings','training_mode','train_samples','feature_names')

def runtime_contract(registry):
    return {'run_id':registry['run_id'],'roads':[{k:r.get(k) for k in FIELDS} for r in sorted(registry['roads'],key=lambda r:r['road_id'])]}


def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--sync',action='store_true');args=parser.parse_args()
    if ROOT is None:parser.error('找不到项目根目录')
    source=ROOT/'后端/模型运行日志';target=ROOT/'后端/交通预测程序/交通预测程序'
    active=json.loads((source/'artifacts/active.json').read_text(encoding='utf-8'))
    run=source/'artifacts/runs'/active['run_id']
    registry=json.loads((run/'registry.json').read_text(encoding='utf-8'))
    for road in registry['roads']:
        if road['status']=='ready':
            if sha(run/road['model_file'])!=road['model_sha256']:raise RuntimeError('训练工作区的模型校验失败，未发布')
    if args.sync:
        # api.py and __main__.py intentionally differ: standalone runtime uses models/, not artifacts/.
        for name in COMMON:shutil.copy2(source/'traffic_predictor'/name,target/'traffic_predictor'/name)
        dest=target/'models/runs'/active['run_id']
        if not dest.exists():shutil.copytree(run,dest)
        for name in (r['model_file'] for r in registry['roads'] if r['status']=='ready'):
            if sha(run/name)!=sha(dest/name):raise RuntimeError('运行模型目录同版本内容不一致，拒绝切换active')
        registry_temp=dest/'registry.next.json'
        registry_temp.write_text(json.dumps(runtime_contract(registry),ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        registry_temp.replace(dest/'registry.json')
        temporary=target/'models/active.next.json'
        temporary.write_text(json.dumps(active,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        temporary.replace(target/'models/active.json')
    mismatches=[name for name in COMMON if not (target/'traffic_predictor'/name).is_file() or sha(source/'traffic_predictor'/name)!=sha(target/'traffic_predictor'/name)]
    runtime_active=json.loads((target/'models/active.json').read_text(encoding='utf-8'))
    if runtime_active['run_id']!=active['run_id']:mismatches.append('active.json')
    else:
        runtime_registry=json.loads((target/'models/runs'/active['run_id']/'registry.json').read_text(encoding='utf-8'))
        if runtime_contract(runtime_registry)!=runtime_contract(registry):mismatches.append('registry runtime fields')
        for name in (r['model_file'] for r in registry['roads'] if r['status']=='ready'):
            dest=target/'models/runs'/active['run_id']/name
            if not dest.is_file() or sha(dest)!=sha(run/name):mismatches.append(name)
    print(json.dumps({'model_version':active['run_id'],'common_files':len(COMMON),'mismatches':mismatches},ensure_ascii=False))
    raise SystemExit(1 if mismatches else 0)

if __name__=='__main__':main()
