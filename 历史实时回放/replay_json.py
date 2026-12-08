"""Replay one original snapshot every five minutes using actual arrival timestamps.

No frontend/backend source edits, model training, synthetic observations or future prefill.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import sqlite3
import sys
import time
import uuid
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INTERVAL_SECONDS = 300
TABLES = {'roads','source_snapshots','observations','latest_forecasts','road_identities',
          'driver_forecast_meta','driver_runs','driver_state','driver_replay_forecasts',
          'driver_replay_meta','json_replay_state'}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def parse_time(value: str) -> datetime:
    result = datetime.fromisoformat(value.replace('Z','+00:00'))
    if result.tzinfo is None:
        raise ValueError('原始query_time必须包含时区')
    return result.astimezone(timezone.utc)


def load_snapshot(path: Path) -> dict:
    result = json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(result,dict) or not isinstance(result.get('response'),dict) or not result.get('region'):
        raise ValueError(f'不是交通快照：{path.name}')
    parse_time(result['query_time'])
    return result


def source_index(source: Path) -> tuple[list[dict], str]:
    """Read timestamps, sort chronologically and pin exact source content for resume."""
    entries = []
    for path in source.rglob('*.json'):
        raw = path.read_bytes()
        payload = json.loads(raw.decode('utf-8-sig'))
        if not isinstance(payload,dict) or 'query_time' not in payload:
            raise ValueError(f'缺少原采集时间：{path}')
        # Validate the envelope before altering any database.
        if not isinstance(payload.get('response'),dict) or not payload.get('region'):
            raise ValueError(f'不是交通快照：{path}')
        entries.append({'path':path.relative_to(source).as_posix(),
                        'original_time':payload['query_time'],
                        'sha256':hashlib.sha256(raw).hexdigest()})
        if len(entries)%1000==0:print(f'已校验{len(entries)}份原始JSON…',flush=True)
    entries.sort(key=lambda item:(parse_time(item['original_time']),item['path']))
    if not entries:
        raise ValueError('原始数据目录没有JSON快照；未清空数据库')
    digest=hashlib.sha256(json.dumps(entries,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
    return entries,digest


@contextmanager
def exclusive_runner(database: Path):
    """Prevent two replay/reset processes from advancing the same stream concurrently."""
    lock=database.with_name(database.name+'.replay.lock')
    with lock.open('a+b') as handle:
        handle.seek(0,os.SEEK_END)
        if handle.tell()==0:
            handle.write(b'0');handle.flush()
        handle.seek(0)
        if os.name=='nt':
            import msvcrt
            try:msvcrt.locking(handle.fileno(),msvcrt.LK_NBLCK,1)
            except OSError:raise RuntimeError('已有回放/清空程序运行，请先关闭它') from None
        else:
            import fcntl
            fcntl.flock(handle.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        try:yield
        finally:
            handle.seek(0)
            if os.name=='nt':msvcrt.locking(handle.fileno(),msvcrt.LK_UNLCK,1)
            else:fcntl.flock(handle.fileno(),fcntl.LOCK_UN)


def reset_database(database: Path, backup_dir: Path) -> Path:
    if not database.is_file():
        raise FileNotFoundError('目标数据库不存在，不创建或猜测目标')
    backup_dir.mkdir(parents=True,exist_ok=True)
    backup=backup_dir/f'traffic-before-live-replay-{datetime.now(timezone.utc):%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:8]}.sqlite3'
    with closing(sqlite3.connect(database,timeout=30,isolation_level=None)) as conn:
        conn.execute('PRAGMA foreign_keys=ON')
        conn.execute('BEGIN IMMEDIATE')
        try:
            names={r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
            if names-TABLES:
                raise RuntimeError('发现未识别业务表，未清空：'+', '.join(sorted(names-TABLES)))
            # Separate read connection includes committed WAL data; the write lock excludes competing writers.
            with closing(sqlite3.connect(database.as_uri()+'?mode=ro',uri=True,timeout=30)) as source:
                with closing(sqlite3.connect(backup)) as dest:
                    source.backup(dest)
                    if dest.execute('PRAGMA integrity_check').fetchone()[0]!='ok':
                        raise RuntimeError('备份校验失败，未清空')
            order=[];remaining=set(names)
            parents={name:{r[2] for r in conn.execute(f'PRAGMA foreign_key_list("{name}")')} for name in names}
            while remaining:
                leaves=sorted(name for name in remaining if not any(name in parents[child] for child in remaining if child!=name))
                if not leaves:raise RuntimeError('发现循环外键，未清空')
                order.extend(leaves);remaining.difference_update(leaves)
            triggers=list(conn.execute("SELECT name,sql FROM sqlite_master WHERE type='trigger'"))
            # Identity tables forbid ordinary deletion. Disable/recreate their original triggers only in this reset transaction.
            for name,_ in triggers:conn.execute('DROP TRIGGER "'+name.replace('"','""')+'"')
            for name in order:conn.execute(f'DELETE FROM "{name}"')
            for _,sql in triggers:conn.execute(sql)
            if conn.execute('PRAGMA foreign_key_check').fetchall():raise RuntimeError('清空后外键检查失败')
            conn.commit()
        except BaseException:
            conn.rollback();raise
    return backup


def open_repository(root: Path,database: Path):
    sys.path.insert(0,str(root/'后端/SQL数据库'))
    from traffic_db import TrafficDB
    return TrafficDB(database)


class Replay:
    def __init__(self,root: Path,database: Path,source: Path,indexed: tuple | None=None):
        self.source=source.resolve();self.database=database.resolve()
        if not self.database.is_file():raise FileNotFoundError('目标数据库不存在，请先提供已初始化的数据库')
        self.entries,self.digest=indexed if indexed is not None else source_index(self.source)
        self.repo=open_repository(root,database)
        with self.repo.transaction(write=True) as c:
            c.execute('''CREATE TABLE IF NOT EXISTS json_replay_state (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1),session_id TEXT NOT NULL,
                source_digest TEXT NOT NULL,next_index INTEGER NOT NULL,last_arrival_at TEXT)''')
            row=c.execute('SELECT * FROM json_replay_state').fetchone()
            if row:
                if row['source_digest']!=self.digest:
                    raise RuntimeError('原始文件集合改变，拒绝继续旧进度；核对数据后显式清空重新开始')
                self.session=row['session_id']
            else:
                if c.execute('SELECT COUNT(*) FROM source_snapshots').fetchone()[0] or c.execute('SELECT COUNT(*) FROM observations').fetchone()[0]:
                    raise RuntimeError('数据库有非本次回放数据；请先运行清空并备份.cmd')
                self.session=uuid.uuid4().hex
                c.execute('INSERT INTO json_replay_state VALUES(1,?,?,0,NULL)',(self.session,self.digest))

    def next_snapshot(self,arrival: str | None=None) -> dict | None:
        with self.repo.transaction() as c:
            state=c.execute('SELECT * FROM json_replay_state WHERE singleton=1').fetchone()
            index=state['next_index']
            if index>=len(self.entries):return None
            entry=self.entries[index]
            key=f'replay:{self.session}:{index}'
            old=c.execute('SELECT queried_at,road_count FROM source_snapshots WHERE source_key=?',(key,)).fetchone()
        when=arrival or utc_now()
        parse_time(when)
        if old:
            # An interruption between import and checkpoint must not create a duplicate or rewrite its arrival timestamp.
            when=old['queried_at'];result={'status':'recovered','roads':old['road_count']}
        else:
            raw=(self.source/entry['path']).read_bytes()
            if hashlib.sha256(raw).hexdigest()!=entry['sha256']:
                raise RuntimeError('源文件发生变化，停止回放：'+entry['path'])
            payload=copy.deepcopy(json.loads(raw.decode('utf-8-sig')))
            original_time=payload['query_time'];payload['query_time']=when
            payload['replay_provenance']={'original_query_time':original_time,'original_file':entry['path'],
                'original_sha256':entry['sha256'],'session_id':self.session,'simulated_live':True}
            result=self.repo.ingest_snapshot(payload,source_key=key)
        with self.repo.transaction(write=True) as c:
            c.execute('UPDATE json_replay_state SET next_index=?,last_arrival_at=? WHERE singleton=1',(index+1,when))
        return {'index':index+1,'total':len(self.entries),'source':entry['path'],'arrival':when,**result}

    def seconds_until_next(self) -> float:
        with self.repo.transaction() as c:
            last=c.execute('SELECT last_arrival_at FROM json_replay_state WHERE singleton=1').fetchone()[0]
        return max(0,INTERVAL_SECONDS-(datetime.now(timezone.utc)-parse_time(last)).total_seconds()) if last else 0


def main() -> None:
    if hasattr(sys.stdout,'reconfigure'):sys.stdout.reconfigure(encoding='utf-8')
    parser=argparse.ArgumentParser(description='历史快照模拟实时到达；只运行时每300秒导入一份，原文件不修改')
    parser.add_argument('--root',type=Path,default=ROOT)
    parser.add_argument('--database',type=Path)
    parser.add_argument('--source',type=Path)
    parser.add_argument('command',choices=('prepare','run','status'))
    args=parser.parse_args();root=args.root.resolve()
    database=(args.database or root/'后端/SQL数据库/traffic.sqlite3').resolve()
    source=(args.source or root/'Data/Data').resolve()
    if args.command=='status':
        with closing(sqlite3.connect(database.as_uri()+'?mode=ro',uri=True)) as c:
            for name in ('roads','source_snapshots','observations','latest_forecasts'):
                print(f'{name}: {c.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]}')
        return
    with exclusive_runner(database):
        if args.command=='prepare':
            entries,_=source_index(source)
            backup=reset_database(database,root/'历史实时回放/备份')
            print(f'已备份到：{backup}\n已清空业务记录，表结构与触发器保留。原文件{len(entries)}份未修改，未启动回放。',flush=True)
            return
        replay=Replay(root,database,source)
        print('每300秒导入一份JSON。首先等待上次到达后的剩余间隔；不会补发停机期间的数据。Ctrl+C停止，重启续播。',flush=True)
        delay=replay.seconds_until_next()
        try:
            while True:
                deadline=time.monotonic()+delay
                while True:
                    remaining=deadline-time.monotonic()
                    if remaining<=0:break
                    time.sleep(min(1,remaining))
                result=replay.next_snapshot()
                if result is None:print('全部快照回放完毕。',flush=True);break
                print(json.dumps(result,ensure_ascii=False),flush=True)
                # Late wakes do not fast-forward: always wait another five minutes after each arrival.
                delay=INTERVAL_SECONDS
        except KeyboardInterrupt:print('\n回放已停止，进度已保存；不会继续写入。',flush=True)


if __name__=='__main__':
    try:main()
    except Exception as exc:
        print(f'停止：{exc}',file=sys.stderr);raise SystemExit(1)
