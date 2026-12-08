"""Explicit opt-in warm-up: rebuild the first twelve arrivals ending now, then stop."""
import sys
from datetime import datetime,timedelta,timezone
from pathlib import Path

from replay_json import ROOT, Replay, exclusive_runner, reset_database, source_index


def prefill(root: Path,database: Path,source: Path) -> Path:
    with exclusive_runner(database):
        indexed=source_index(source)
        if len(indexed[0])<12:raise ValueError('不足十二份原始快照，不修改数据库')
        # Only reset a stream created by this replay program, not unrelated imported data.
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(database.as_uri()+'?mode=ro',uri=True)) as c:
            state=c.execute('SELECT source_digest FROM json_replay_state WHERE singleton=1').fetchone()
            if not state or state[0]!=indexed[1]:raise RuntimeError('数据库不是当前原始文件的回放会话，未预填')
            if c.execute('SELECT next_index FROM json_replay_state').fetchone()[0]>12:
                raise RuntimeError('已超过十二步，不倒退回放进度')
        backup=reset_database(database,root/'历史实时回放/备份')
        player=Replay(root,database,source,indexed=indexed)
        end=datetime.now(timezone.utc)
        for step in range(12):
            player.next_snapshot((end-timedelta(minutes=5*(11-step))).isoformat(timespec='microseconds'))
        print('已预填前十二份原始快照，覆盖过去55分钟，最后一份为当前时间。',flush=True)
        print('回放进度为12；启动回放.cmd会从第13份继续。',flush=True)
        print('预填前备份：'+str(backup),flush=True)
        return backup


if __name__=='__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    prefill(ROOT,(ROOT/'后端/SQL数据库/traffic.sqlite3').resolve(),(ROOT/'Data/Data').resolve())
