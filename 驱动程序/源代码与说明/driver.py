"""Portable frontend/SQLite/frozen-model adapter. Never trains models or calls an LLM."""
from __future__ import annotations
import argparse
import hashlib
import json
import math
import sqlite3
import sys
import threading
import time
import uuid
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, unquote
from wsgiref.simple_server import WSGIServer, make_server
from socketserver import ThreadingMixIn

UTC = timezone.utc
BASE = Path(__file__).resolve().parent
PROJECT_ROOT = next((p for p in BASE.parents if (p/"前端").is_dir() and (p/"后端").is_dir()), BASE.parent)

def stamp(value: str) -> datetime:
    d = datetime.fromisoformat(value.replace('Z','+00:00'))
    if d.tzinfo is None: raise ValueError('时间必须包含时区')
    return d.astimezone(UTC)

def iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec='microseconds')

def finite_speed(value):
    if value is None: return None
    v = float(value)
    return v if math.isfinite(v) and 0 <= v <= 180 else None

def slot(value: datetime) -> int:
    return int(value.timestamp() // 300)

def status(ratio):
    return 'missing' if ratio is None else 'free' if ratio >= .75 else 'slow' if ratio >= .5 else 'congested' if ratio >= .3 else 'severe'

class Driver:
    def __init__(self, root: Path, database: Path | None = None, config: Path | None = None):
        self.root = root.resolve()
        self.config = json.loads(config.read_text(encoding='utf-8')) if config else {}
        map_settings = self.root/'驱动程序/源代码与说明/map_settings.json'
        self.map_settings = json.loads(map_settings.read_text(encoding='utf-8')) if map_settings.is_file() else {}
        def resource(key, default):
            p = Path(self.config.get(key, default)).expanduser()
            return (p if p.is_absolute() else self.root / p).resolve()
        self.database = database.resolve() if database else resource('database','后端/SQL数据库/traffic.sqlite3')
        self.model_package = resource('model_package','后端/交通预测程序/交通预测程序')
        self.models = resource('models','后端/交通预测程序/交通预测程序/models')
        self.frontend = resource('frontend','前端/dist')
        if not self.database.is_file(): raise FileNotFoundError('数据库不存在，不会创建空库')
        active = json.loads((self.models/'active.json').read_text(encoding='utf-8'))
        self.registry = json.loads((self.models/'runs'/active['run_id']/'registry.json').read_text(encoding='utf-8'))
        self.model_by_pair = {(m['road_name'],m['direction']):m for m in self.registry['roads']}
        from display_selection import Display
        self.display = Display(self)
        self._predictor = None
        self._lock = threading.Lock()
        from agent_service import AgentCoordinator
        self.agent = AgentCoordinator(self)
        self._state_lock = threading.RLock()
        self.refresh_roads()

    @property
    def roads(self):
        return self._road_state[0]

    @property
    def road_by_id(self):
        return self._road_state[1]

    @property
    def pairs(self):
        return self._road_state[2]

    def refresh_roads(self, conn=None):
        if conn is None:
            with self.connect() as reader:
                return self.refresh_roads(reader)
        roads = [dict(r) for r in conn.execute('SELECT * FROM roads ORDER BY name,direction,road_id')]
        state = (roads, {r['road_id']: r for r in roads}, Counter((r['name'], r['direction']) for r in roads))
        with self._state_lock:
            self._road_state = state
        return roads

    def close(self):
        self.agent.close()

    @contextmanager
    def connect(self, write=False):
        c = sqlite3.connect(str(self.database) if write else self.database.as_uri()+'?mode=ro',
                            uri=not write, timeout=15, isolation_level=None)
        c.row_factory = sqlite3.Row
        c.execute('PRAGMA foreign_keys=ON')
        if not write: c.execute('PRAGMA query_only=ON')
        try:
            c.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            yield c
            c.commit()
        except BaseException:
            c.rollback(); raise
        finally: c.close()

    def backup(self, target: Path):
        target = target.resolve();target.parent.mkdir(parents=True,exist_ok=True)
        if target.exists(): raise FileExistsError('备份文件已存在，不覆盖')
        with sqlite3.connect(self.database.as_uri()+'?mode=ro',uri=True) as src:
            dest=sqlite3.connect(target)
            try: src.backup(dest)
            finally: dest.close()
        return str(target)

    def initialize(self):
        with self.connect(True) as c:
            c.execute('''CREATE TABLE IF NOT EXISTS driver_forecast_meta (
                road_id TEXT PRIMARY KEY REFERENCES roads(road_id), issued_at TEXT NOT NULL,
                payload_json TEXT NOT NULL, mode TEXT NOT NULL)''')
            c.execute('''CREATE TABLE IF NOT EXISTS driver_runs (
                run_id TEXT PRIMARY KEY, kind TEXT NOT NULL, created_at TEXT NOT NULL, payload_json TEXT NOT NULL)''')
            c.execute('CREATE TABLE IF NOT EXISTS driver_state (key TEXT PRIMARY KEY,value TEXT NOT NULL)')
            c.execute("""CREATE TABLE IF NOT EXISTS driver_replay_forecasts (
                road_id TEXT NOT NULL REFERENCES roads(road_id),
                step INTEGER NOT NULL CHECK(step BETWEEN 1 AND 6),
                horizon_minutes INTEGER NOT NULL CHECK(horizon_minutes=step*5),
                issued_at TEXT NOT NULL, data_cutoff_at TEXT NOT NULL, target_at TEXT NOT NULL,
                generated_at TEXT NOT NULL, model_version TEXT NOT NULL,
                speed_kmh REAL NOT NULL CHECK(speed_kmh>=0), lower_kmh REAL, upper_kmh REAL,
                PRIMARY KEY(road_id,step))""")
            c.execute("""CREATE TABLE IF NOT EXISTS driver_replay_meta (
                road_id TEXT PRIMARY KEY REFERENCES roads(road_id), issued_at TEXT NOT NULL,
                payload_json TEXT NOT NULL, mode TEXT NOT NULL CHECK(mode='replay'))""")
            # Compatibility migration: only move publications explicitly marked historical.
            legacy = c.execute("SELECT * FROM driver_forecast_meta WHERE mode='replay'").fetchall()
            for meta in legacy:
                rows = c.execute('SELECT * FROM latest_forecasts WHERE road_id=? ORDER BY step', (meta['road_id'],)).fetchall()
                if len(rows) != 6 or any(r['issued_at'] != meta['issued_at'] for r in rows):
                    continue
                current = c.execute('SELECT issued_at FROM driver_replay_meta WHERE road_id=?', (meta['road_id'],)).fetchone()
                if current is None or current[0] <= meta['issued_at']:
                    c.execute('DELETE FROM driver_replay_forecasts WHERE road_id=?', (meta['road_id'],))
                    columns = 'road_id,step,horizon_minutes,issued_at,data_cutoff_at,target_at,generated_at,model_version,speed_kmh,lower_kmh,upper_kmh'
                    c.execute(f'INSERT INTO driver_replay_forecasts ({columns}) SELECT {columns} FROM latest_forecasts WHERE road_id=?', (meta['road_id'],))
                    c.execute('INSERT OR REPLACE INTO driver_replay_meta VALUES(?,?,?,?)', tuple(meta))
                c.execute('DELETE FROM latest_forecasts WHERE road_id=?', (meta['road_id'],))
                c.execute('DELETE FROM driver_forecast_meta WHERE road_id=?', (meta['road_id'],))

    def read_publication(self, conn, road_id, mode):
        if mode not in ('live', 'replay'):
            raise ValueError('数据模式错误')
        if mode == 'replay' and conn.execute("SELECT 1 FROM sqlite_master WHERE name='driver_replay_meta'").fetchone():
            meta = conn.execute('SELECT payload_json FROM driver_replay_meta WHERE road_id=?', (road_id,)).fetchone()
            rows = [dict(r) for r in conn.execute('SELECT * FROM driver_replay_forecasts WHERE road_id=? ORDER BY step', (road_id,))]
            if meta or rows:
                return rows, meta
        exists = conn.execute("SELECT 1 FROM sqlite_master WHERE name='driver_forecast_meta'").fetchone()
        meta = conn.execute('SELECT payload_json,mode FROM driver_forecast_meta WHERE road_id=?', (road_id,)).fetchone() if exists else None
        if meta is None or meta['mode'] != mode:
            return [], None
        return [dict(r) for r in conn.execute('SELECT * FROM latest_forecasts WHERE road_id=? ORDER BY step', (road_id,))], meta


    def model(self, road):
        pair=(road['name'],road['direction'])
        if self.pairs[pair] != 1: return None,'ambiguous_identity'
        model=self.model_by_pair.get(pair)
        if not model: return None,'no_matching_model'
        return model, 'ready' if model['status']=='ready' else 'model_unavailable'

    def raw_history(self,c,road_id,start,end):
        return [dict(r) for r in c.execute('''SELECT queried_at,speed_kmh,quality,snapshot_id,source_row
            FROM observations WHERE road_id=? AND queried_at>=? AND queried_at<=?
            ORDER BY queried_at,snapshot_id,source_row''',(road_id,iso(start),iso(end)))]

    def reference(self,mode,at=None):
        if mode not in ('live','replay'): raise ValueError('mode必须为live或replay')
        if mode=='live':
            if at: raise ValueError('实时模式不接受回放时间')
            return datetime.now(UTC)
        if at:
            reference = stamp(at)
            if reference > datetime.now(UTC): raise ValueError('历史回放时间不能在未来')
            return reference
        with self.connect() as c:
            if c.execute("SELECT 1 FROM sqlite_master WHERE name='driver_state'").fetchone():
                row=c.execute("SELECT value FROM driver_state WHERE key='replay_at'").fetchone()
                if row:return stamp(row[0])
            latest=c.execute('SELECT MAX(queried_at) FROM observations').fetchone()[0]
        # Explicit historical mode; leave 30 minutes of later real observations for evaluation.
        if latest is None:
            return None
        last=stamp(latest)-timedelta(minutes=30)
        return datetime.fromtimestamp(slot(last)*300,UTC)+timedelta(seconds=59,microseconds=999999)

    def predictor(self):
        if self._predictor is None:
            sys.path.insert(0,str(self.model_package))
            from traffic_predictor.prediction import Predictor
            self._predictor=Predictor(self.models)
        return self._predictor

    def compute(self,road,at,rows):
        meta,reason=self.model(road)
        if reason!='ready':return None,reason
        records=[{'timestamp':r['queried_at'],'speed_kmh':r['speed_kmh']} for r in rows]
        try:
            with self._lock:
                result=self.predictor().predict_records(meta['road_id'],records,iso(at))
        except Exception as e:
            if hasattr(e,'code'):return None,str(e.code)
            raise
        result['canonical_road_id']=road['road_id']
        result['identity_basis']='unique_exact_name_direction'
        return result,None

    def publish(self,road_id,result,mode):
        if mode not in ('live','replay'): raise ValueError('数据模式错误')
        forecast_table = 'latest_forecasts' if mode == 'live' else 'driver_replay_forecasts'
        meta_table = 'driver_forecast_meta' if mode == 'live' else 'driver_replay_meta'
        points=result['predictions'];origin=stamp(result['forecast_origin'])
        if len(points)!=6 or [p['step'] for p in points]!=list(range(1,7)):
            raise ValueError('模型没有完整六步')
        cutoff=stamp(result['last_snapshot_at'])
        if slot(cutoff)>slot(origin) or cutoff>stamp(result['as_of']):raise ValueError('预测输入时间不一致')
        reference=float(result['v_free_kmh'])
        if not math.isfinite(reference) or reference<=0:raise ValueError('参考速度无效')
        for p in points:
            if stamp(p['target_time'])!=origin+timedelta(minutes=5*p['step']):raise ValueError('目标时间不一致')
            if not math.isfinite(float(p['r'])) or p['r']<0:raise ValueError('预测值无效')
        with self.connect(True) as c:
            old=c.execute(f'SELECT issued_at,data_cutoff_at FROM {forecast_table} WHERE road_id=? LIMIT 1',(road_id,)).fetchone()
            if old and (old['issued_at']>iso(origin) or old['data_cutoff_at']>iso(cutoff)):return False
            # Publish six rows and exact input-quality metadata in ONE transaction.
            c.execute(f'DELETE FROM {forecast_table} WHERE road_id=?',(road_id,))
            c.executemany(f'''INSERT INTO {forecast_table}
                (road_id,step,horizon_minutes,issued_at,data_cutoff_at,target_at,generated_at,model_version,speed_kmh,lower_kmh,upper_kmh)
                VALUES(?,?,?,?,?,?,?,?,?,NULL,NULL)''',[(road_id,p['step'],p['step']*5,iso(origin),iso(cutoff),
                  iso(stamp(p['target_time'])),iso(stamp(result['generated_at'])),result['model_version'],p['r']*reference) for p in points])
            c.execute(f'INSERT OR REPLACE INTO {meta_table} VALUES(?,?,?,?)',
                      (road_id,iso(origin),json.dumps(result,ensure_ascii=False,allow_nan=False),mode))
        return True

    def replay(self,at):
        if at is None: raise ValueError('尚未导入观测，无法运行历史回放')
        self.refresh_roads()
        counts=Counter();errors=[]
        for road in self.roads:
            meta,reason=self.model(road)
            if reason!='ready':counts[reason]+=1;continue
            start=at-timedelta(minutes=5*(meta['window']+3))
            with self.connect() as c:rows=self.raw_history(c,road['road_id'],start,at)
            result,reason=self.compute(road,at,rows)
            if result:
                published=self.publish(road['road_id'],result,'replay')
                counts['published' if published else 'older_than_existing']+=1
            else:
                counts[reason]+=1;errors.append({'road_id':road['road_id'],'reason':reason})
        with self.connect(True) as c:
            c.execute('INSERT OR REPLACE INTO driver_state VALUES(?,?)',('replay_at',iso(at)))
        return {'reference_at':iso(at),'counts':dict(counts),'errors':errors}

    def backtest(self,origins_per_road=3):
        self.refresh_roads()
        stats=defaultdict(lambda:{'n':0,'abs':0.,'sq':0.,'baseline_abs':0.,'baseline_sq':0.})
        counts=Counter();per_road=[]
        for road in self.roads:
            meta,reason=self.model(road)
            if reason!='ready':counts[reason]+=1;continue
            if meta.get('training_mode')!='chronological_split':counts['fit_only_not_independent']+=1;continue
            with self.connect() as c:
                rows=[dict(r) for r in c.execute('SELECT queried_at,speed_kmh,quality FROM observations WHERE road_id=? ORDER BY queried_at,snapshot_id,source_row',(road['road_id'],))]
            if not rows:continue
            buckets={slot(stamp(r['queried_at'])):r for r in rows}
            first,last=min(buckets),max(buckets)
            test_start=first+int((last-first+1)*.85)
            eligible=[s for s in sorted(buckets) if s>=test_start and all(finite_speed(buckets.get(s+h,{}).get('speed_kmh')) is not None for h in range(1,7))]
            selected=[] if not eligible else sorted({eligible[round(i*(len(eligible)-1)/max(origins_per_road-1,1))] for i in range(origins_per_road)})
            success=0
            for s in selected:
                at=stamp(buckets[s]['queried_at'])
                history=[r for r in rows if at-timedelta(minutes=5*(meta['window']+3))<=stamp(r['queried_at'])<=at]
                result,reason=self.compute(road,at,history)
                if result is None:counts['failed_'+str(reason)]+=1;continue
                baseline=next((finite_speed(buckets.get(s-h,{}).get('speed_kmh')) for h in range(3) if finite_speed(buckets.get(s-h,{}).get('speed_kmh')) is not None),None)
                if baseline is None:continue
                if not self.publish(road['road_id'],result,'replay'):counts['older_result_not_published']+=1
                success+=1
                for p in result['predictions']:
                    actual=finite_speed(buckets[s+p['step']]['speed_kmh']);prediction=p['r']*result['v_free_kmh']
                    st=stats[p['step']];st['n']+=1;st['abs']+=abs(prediction-actual);st['sq']+=(prediction-actual)**2
                    st['baseline_abs']+=abs(baseline-actual);st['baseline_sq']+=(baseline-actual)**2
            counts['evaluated_origins']+=success
            per_road.append({'road_id':road['road_id'],'name':road['name'],'direction':road['direction'],
                             'evaluated_origins':success,'model_quality':meta.get('model_quality'),'identity_basis':'unique_exact_name_direction'})
        metrics=[{'minutes':h*5,'n':v['n'],'mae_kmh':v['abs']/v['n'],'rmse_kmh':math.sqrt(v['sq']/v['n']),
                  'baseline_mae_kmh':v['baseline_abs']/v['n'],'baseline_rmse_kmh':math.sqrt(v['baseline_sq']/v['n'])} for h,v in sorted(stats.items()) if v['n']]
        report={'counts':dict(counts),'metrics':metrics,'roads':per_road,
                'scope':'冻结模型，沿用原训练时间跨度末15%，每道路最多等距取若干起点；真实未来标签不填补。非全量精度评估。',
                'model_version':self.registry['run_id'],'created_at':iso(datetime.now(UTC))}
        with self.connect(True) as c:
            c.execute('INSERT INTO driver_runs VALUES(?,?,?,?)',(uuid.uuid4().hex,'backtest',report['created_at'],json.dumps(report,ensure_ascii=False)))
        return report

    def boot(self):
        self.refresh_roads()
        replay_at = self.reference('replay')
        with self.connect() as c:
            span=c.execute('SELECT MIN(queried_at),MAX(queried_at),COUNT(*) FROM observations').fetchone()
        return {'agent_ready':self.agent.status(),'horizons':[0,5,10,15,20,25,30], 'road_count':len(self.roads),
                'observation_count':span[2],'data_start':span[0],'data_end':span[1],
                'replay_at':iso(replay_at) if replay_at is not None else None,'model_version':self.registry['run_id'],
                'coordinate_system':self.config.get('coordinate_system','unverified'),
                'agent_notice':'路见问答已接入DeepSeek；回答依据本轮查询数据。' if self.agent.status() else 'Agent配置或密钥未准备好，请检查agent设置目录。'}

    def listing(self):
        with self.connect() as c:
            records = [dict(r) for r in c.execute('''SELECT r.*, (
                SELECT o.queried_at FROM observations o WHERE o.road_id=r.road_id
                ORDER BY o.queried_at DESC,o.snapshot_id DESC,o.source_row DESC LIMIT 1
                ) AS observation_latest_at FROM roads r ORDER BY r.name,r.direction,r.road_id''')]
            latest = {r['road_id']: r.pop('observation_latest_at') for r in records}
            roads = records
            pairs = Counter((r['name'], r['direction']) for r in roads)
            with self._state_lock:
                self._road_state = (roads, {r['road_id']:r for r in roads}, pairs)
            items = []
            for road in roads:
                meta = self.model_by_pair.get((road['name'], road['direction']))
                reason = ('ambiguous_identity' if pairs[(road['name'], road['direction'])] != 1 else
                          'no_matching_model' if meta is None else
                          'ready' if meta['status'] == 'ready' else 'model_unavailable')
                if reason == 'ambiguous_identity': meta = None
                items.append({'id':road['road_id'],'name':road['name'],'direction':road['direction'] or '方向待补充',
                              'section':road['road_id'][-8:],'model_state':reason,
                              'model_quality':meta.get('model_quality') if meta else None,
                              'window_steps':meta.get('window') if meta else None,
                              'last_seen_at':latest.get(road['road_id']), 'geometry':self.geometry(road)})
        return {'items':items,'total':len(items)}

    @staticmethod
    def valid_publication(rows, meta):
        try:
            if len(rows) != 6 or len(meta['predictions']) != 6:
                return False
            origin = stamp(meta['forecast_origin'])
            reference = float(meta['v_free_kmh'])
            if not math.isfinite(reference) or reference <= 0:
                return False
            first = rows[0]
            for step, (row, prediction) in enumerate(zip(rows, meta['predictions']), 1):
                if row['step'] != step or row['horizon_minutes'] != step * 5 or prediction['step'] != step:
                    return False
                if any(row[k] != first[k] for k in ('issued_at','data_cutoff_at','generated_at','model_version')):
                    return False
                if stamp(row['issued_at']) != origin or row['model_version'] != meta['model_version']:
                    return False
                target = origin + timedelta(minutes=step * 5)
                if stamp(row['target_at']) != target or stamp(prediction['target_time']) != target:
                    return False
                value = float(row['speed_kmh'])
                if not math.isfinite(value) or value < 0 or not math.isclose(value, float(prediction['r']) * reference, abs_tol=1e-8):
                    return False
            return True
        except (KeyError,TypeError,ValueError,OverflowError):
            return False

    def display_detail(self, road_id):
        # Leave explicit live/replay consumers and persisted batches untouched.
        base = self.detail(road_id, 'live')
        road = self.road_by_id[road_id]
        meta, reason = self.model(road)
        now = stamp(base['reference_at'])
        choice = self.display.select(road, meta, now) if reason == 'ready' else None
        if choice is None:
            # Even an unmodelled segment can have useful measured history.
            with self.connect() as conn:
                row = conn.execute('''SELECT queried_at FROM observations
                    WHERE road_id=? AND queried_at<=? AND speed_kmh BETWEEN 0 AND 180
                    ORDER BY queried_at DESC,snapshot_id DESC,source_row DESC LIMIT 1''',
                    (road_id, iso(now))).fetchone()
            if row:
                base = self.detail(road_id, 'replay', row[0])
                if now - stamp(row[0]) < timedelta(minutes=5):
                    base['mode'] = 'live'
            if reason != 'ready':
                base.update(forecast_state=reason, forecast=[])
            return base
        source, records, result = choice
        at, speed = records[-1]
        ref = result['v_free_kmh']
        origin = slot(at)
        values = {slot(t): (iso(t), v) for t, v in records}
        history = []
        for tick in range(origin - 12, origin + 1):
            measured, value = values.get(tick, (None, None))
            history.append(dict(at=iso(datetime.fromtimestamp(tick*300, UTC)),
                                speed=value, source_at=measured))
        points = [dict(minutes=p['step']*5, speed=round(p['r']*ref, 2), r=p['r'],
                       status=status(p['r']), target_at=iso(stamp(p['target_time'])),
                       low=None, high=None) for p in result['predictions']]
        live = (source == 'sqlite' and now - at < timedelta(minutes=5)
                and base['forecast_state'] != 'future_timestamp')
        base.update(mode='live' if live else 'replay', observation_source=source,
                    reference_at=iso(at), observed_at=iso(at), historical_at=iso(at),
                    latest_observed_speed=speed, speed=speed, r=speed/ref,
                    reference_speed=ref, status=status(speed/ref),
                    data_state=result['quality']['status'], imputed_steps=result['quality']['imputed_steps'],
                    forecast_state='available', history=history, forecast=points,
                    model_version=result['model_version'], warnings=result.get('model_warnings', []))
        return base

    def detail(self,road_id,mode,at=None):
        if mode == 'auto':
            if at is not None: raise ValueError('自动展示不接受指定时间')
            return self.display_detail(road_id)
        self.refresh_roads()
        road=self.road_by_id.get(road_id)
        if road is None:raise KeyError('道路区段不存在')
        ref=self.reference(mode,at)
        if ref is None: raise ValueError('尚未导入观测，无法查看历史回放')
        meta,model_state=self.model(road)
        window=(meta.get('window') or 1) if meta else 1
        with self.connect() as c:
            rows=self.raw_history(c,road_id,ref-timedelta(minutes=max(120,5*(window+3))),ref)
            latest=c.execute('SELECT queried_at,speed_kmh,quality FROM observations WHERE road_id=? AND queried_at<=? ORDER BY queried_at DESC,snapshot_id DESC,source_row DESC LIMIT 1',(road_id,iso(ref))).fetchone()
            future_record = mode == 'live' and bool(c.execute('SELECT 1 FROM observations WHERE road_id=? AND queried_at>? LIMIT 1', (road_id,iso(ref))).fetchone())
            predictions,publication=self.read_publication(c,road_id,mode)
            replay_rows,replay_publication=self.read_publication(c,road_id,'replay')
            historical_at=latest['queried_at'] if latest else None
            if replay_publication:
                try:
                    replay_payload=json.loads(replay_publication['payload_json'])
                    if self.valid_publication(replay_rows,replay_payload):
                        historical_at=iso(stamp(replay_payload['as_of']))
                except (KeyError,TypeError,ValueError):
                    pass
        buckets={slot(stamp(r['queried_at'])):r for r in rows}
        current_slot=slot(ref);value=None;gap=0;filled={};imputed=0
        for s in range(current_slot-window-2,current_slot+1):
            raw=finite_speed(buckets.get(s,{}).get('speed_kmh'))
            if raw is not None:value=raw;gap=0
            else:gap+=1
            filled[s]=(value if gap<=2 else None,raw is None and gap<=2 and value is not None)
        needed=[filled[s] for s in range(current_slot-window+1,current_slot+1)]
        input_ready=all(v is not None for v,_ in needed)
        imputed=sum(int(i) for _,i in needed)
        stale=latest is None or (ref-stamp(latest['queried_at'])).total_seconds()>=900
        data_ok=not future_record and not stale and gap<3 and (input_ready or model_state!='ready')
        raw_current=finite_speed(buckets.get(current_slot,{}).get('speed_kmh')) if data_ok else None
        reference=float(meta['v_free_kmh']) if meta and meta.get('v_free_kmh') else None
        forecast=[];forecast_state='no_forecast';quality=meta.get('model_quality') if meta else None;warnings=[]
        try: published=json.loads(publication['payload_json']) if publication else None
        except (ValueError,TypeError): published=None
        if future_record:forecast_state='future_timestamp'
        elif not data_ok:forecast_state='data_unreliable'
        elif model_state!='ready':forecast_state=model_state
        elif len(predictions)!=6 or not published:forecast_state='no_forecast'
        elif not self.valid_publication(predictions,published):forecast_state='invalid_batch'
        elif not 0 <= (ref-stamp(published['as_of'])).total_seconds()<300:forecast_state='different_reference'
        elif published['model_version']!=self.registry['run_id']:forecast_state='different_model_version'
        else:
            forecast_state='available'
            for p in predictions:
                ratio=p['speed_kmh']/published['v_free_kmh']
                forecast.append({'minutes':p['horizon_minutes'],'speed':round(p['speed_kmh'],2),'r':ratio,
                                 'status':status(ratio),'target_at':p['target_at'],'low':None,'high':None})
            warnings.extend(published.get('model_warnings',[]))
        if imputed:warnings.append(f'输入有{imputed}步使用前向补全，不能当作实测。')
        if not data_ok:warnings.append('这段路的数据更新或历史输入出现异常，目前不可靠，暂停路况判断和预测。')
        if model_state=='ambiguous_identity':warnings.append('同名同方向对应多个物理区段，待核验模型映射，暂不提供预测。')
        history=[]
        for s in range(current_slot-12,current_slot+1):
            row=buckets.get(s)
            history.append({'at':iso(datetime.fromtimestamp(s*300,UTC)), 'speed':finite_speed(row['speed_kmh']) if row else None,
                            'source_at':row['queried_at'] if row else None})
        return {'id':road_id,'name':road['name'],'direction':road['direction'],'mode':mode,'reference_at':iso(ref),
                'observed_at':latest['queried_at'] if latest else None,'historical_at':historical_at,
                'latest_observed_speed':finite_speed(latest['speed_kmh']) if latest else None,
                'speed':raw_current,'r':raw_current/reference if raw_current is not None and reference else None,
                'reference_speed':reference,'status':status(raw_current/reference if raw_current is not None and reference else None),
                'data_state':'unreliable' if not data_ok else 'imputed' if imputed else 'complete',
                'model_state':model_state,'model_quality':quality,'window_steps':meta.get('window') if meta else None,
                'forecast_state':forecast_state,'history':history,'forecast':forecast,'warnings':warnings,
                'tti':None,'duration':None,'causes':[],'interval':None,'reason_notice':'没有事故、施工或信号配时证据，暂不作原因判断。',
                'coordinate_system':road['coordinate_system'],'geometry':self.geometry(road)}

    def geometry(self,road):
        from map_geometry import display_geometry
        declared=road['coordinate_system']
        if declared=='unverified':
            declared=self.config.get('coordinate_system','unverified')
            if declared=='unverified' and road.get('first_seen_at'):
                declared=self.map_settings.get('imported_coordinate_system','unverified')
        return display_geometry(road['polyline'],declared)

    def latest_report(self):
        with self.connect() as c:
            exists=c.execute("SELECT 1 FROM sqlite_master WHERE name='driver_runs'").fetchone()
            row=c.execute("SELECT payload_json FROM driver_runs WHERE kind='backtest' ORDER BY created_at DESC LIMIT 1").fetchone() if exists else None
        return json.loads(row[0]) if row else {'metrics':[],'counts':{}}

class ThreadedServer(ThreadingMixIn,WSGIServer):
    daemon_threads=True

class App:
    def __init__(self,driver):self.driver=driver
    def __call__(self,environ,start_response):
        path=environ.get('PATH_INFO','/');method=environ['REQUEST_METHOD']
        code=200;ctype='application/json; charset=utf-8'
        try:
            if method=='POST' and path=='/api/agent/chat':
                from agent_service import AgentError,strict_json
                origin=environ.get('HTTP_ORIGIN')
                port=environ.get('SERVER_PORT','8780')
                allowed={f'http://127.0.0.1:{port}',f'http://localhost:{port}','http://127.0.0.1:5173','http://localhost:5173'}
                if origin and origin not in allowed:raise ValueError('不接受此来源的问答请求')
                if environ.get('CONTENT_TYPE','').split(';')[0].strip()!='application/json':raise ValueError('请求必须使用application/json')
                length=int(environ.get('CONTENT_LENGTH') or 0)
                if not 0<length<=16000:raise ValueError('问答请求体大小无效')
                body=strict_json(environ['wsgi.input'].read(length).decode('utf-8'))
                try:data=self.driver.agent.chat(body)
                except AgentError as exc:code=503;data={'error':str(exc)}
            elif method!='GET':code=405;data={'error':'写入由可信后台命令执行'}
            else:
                parsed=parse_qs(environ.get('QUERY_STRING',''),keep_blank_values=True)
                if any(len(v)!=1 for v in parsed.values()):raise ValueError('参数不能重复')
                q={k:v[0] for k,v in parsed.items()}
                if path=='/api/health':data={'status':'ok','agent_ready':self.driver.agent.status()}
                elif path=='/api/bootstrap':data=self.driver.boot()
                elif path=='/api/roads':data=self.driver.listing()
                elif path.startswith('/api/roads/'):
                    if set(q)-{'mode','at'}:raise ValueError('未知参数')
                    data=self.driver.detail(unquote(path[len('/api/roads/'):]),q.get('mode','live'),q.get('at'))
                elif path=='/api/backtest/latest':data=self.driver.latest_report()
                elif path.startswith('/api/'):
                    code=405 if path.startswith('/api/agent') else 404
                    data={'error':'问答接口须使用POST和application/json' if code==405 else '接口不存在'}
                else:
                    requested=(self.driver.frontend/path.lstrip('/')).resolve()
                    if not requested.is_relative_to(self.driver.frontend):raise ValueError('无效资源路径')
                    if not requested.is_file():requested=self.driver.frontend/'index.html'
                    import mimetypes
                    ctype=mimetypes.guess_type(str(requested))[0] or 'application/octet-stream'
                    payload=requested.read_bytes();data=None
            if data is not None:payload=json.dumps(data,ensure_ascii=False,allow_nan=False).encode('utf-8')
        except KeyError:code=404;payload=json.dumps({'error':'道路区段不存在'}).encode()
        except (ValueError,TypeError) as e:
            code=400
            body={'error':str(e)}
            if str(e).startswith('会话已失效'): body['code']='SESSION_EXPIRED'
            payload=json.dumps(body,ensure_ascii=False).encode('utf-8')
        except FileNotFoundError:code=503;payload=json.dumps({'error':'前端未构建，请运行构建命令'}).encode()
        except Exception:
            import traceback;traceback.print_exc();code=500;payload=b'{"error":"driver_error"}'
        start_response(f'{code} '+{200:'OK',400:'Bad Request',404:'Not Found',405:'Method Not Allowed',500:'Internal Server Error',503:'Service Unavailable'}[code],
                       [('Content-Type',ctype),('Content-Length',str(len(payload))),('Cache-Control','no-store'),('X-Content-Type-Options','nosniff')])
        return [payload]

def watch(driver,stop):
    last=None
    while not stop.is_set():
        try:
            with driver.connect() as c:
                fingerprint=tuple(c.execute('SELECT COUNT(*),MAX(CASE WHEN queried_at<=? THEN queried_at END),MAX(snapshot_id) FROM observations', (iso(datetime.now(UTC)),)).fetchone())
            latest=fingerprint[1]
            if fingerprint!=last and latest and 0<=(datetime.now(UTC)-stamp(latest)).total_seconds()<900:
                driver.refresh_roads()
                for road in driver.roads:
                    meta,reason=driver.model(road)
                    if reason!='ready':continue
                    at=datetime.now(UTC)
                    with driver.connect() as c:rows=driver.raw_history(c,road['road_id'],at-timedelta(minutes=5*(meta['window']+3)),at)
                    result,_=driver.compute(road,at,rows)
                    if result:driver.publish(road['road_id'],result,'live')
                last=fingerprint
        except Exception:
            import traceback;traceback.print_exc()
        stop.wait(10)

def main():
    if hasattr(sys.stdout,'reconfigure'):sys.stdout.reconfigure(encoding='utf-8')
    parser=argparse.ArgumentParser()
    parser.add_argument('--root',type=Path,default=PROJECT_ROOT)
    parser.add_argument('--database',type=Path)
    parser.add_argument('--config',type=Path)
    parser.add_argument('--backup-directory',type=Path)
    sub=parser.add_subparsers(dest='command',required=True)
    backup=sub.add_parser('backup');backup.add_argument('target',type=Path)
    bt=sub.add_parser('backtest');bt.add_argument('--origins-per-road',type=int,default=3)
    replay=sub.add_parser('replay');replay.add_argument('--at')
    server=sub.add_parser('serve');server.add_argument('--port',type=int,default=8780);server.add_argument('--watch',action='store_true')
    args=parser.parse_args()
    driver=Driver(args.root,args.database,args.config)
    if args.command=='backup':print(driver.backup(args.target));return
    if args.command in ('backtest','replay') or getattr(args,'watch',False):
        backup_dir=args.backup_directory or driver.root/'驱动程序/运行数据/备份'
        if not backup_dir.is_absolute():backup_dir=driver.root/backup_dir
        backup_path=backup_dir/('traffic-before-'+datetime.now(UTC).strftime('%Y%m%dT%H%M%S%fZ')+'.sqlite3')
        print('写入前备份：'+driver.backup(backup_path),flush=True)
        driver.initialize()
    if args.command=='backtest':
        if not 1<=args.origins_per_road<=100:parser.error('起点数量须在1至100')
        report=driver.backtest(args.origins_per_road);replay=driver.replay(driver.reference('replay'))
        print(json.dumps({'backtest_counts':report['counts'],'metrics':report['metrics'],'final_replay':replay['counts'],'replay_at':replay['reference_at']},ensure_ascii=False,indent=2));return
    if args.command=='replay':print(json.dumps(driver.replay(driver.reference('replay',args.at)),ensure_ascii=False,indent=2));return
    stop=threading.Event()
    if args.watch:threading.Thread(target=watch,args=(driver,stop),daemon=True).start()
    try:
        with make_server('127.0.0.1',args.port,App(driver),server_class=ThreadedServer) as server:
            print(f'驱动已启动：http://127.0.0.1:{args.port}',flush=True);server.serve_forever()
    finally:
        stop.set()
        driver.close()

if __name__=='__main__':main()
