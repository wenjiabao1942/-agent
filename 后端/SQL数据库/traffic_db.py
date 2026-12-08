"""Local traffic repository. Only Python standard library; parameterized SQL throughout."""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
import sqlite3
import sys
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

BASE = Path(__file__).resolve().parent
DEFAULT_DB = BASE / 'traffic.sqlite3'
UTC = timezone.utc
LOCAL = timezone(timedelta(hours=8))


class DataError(ValueError):
    """Invalid caller data; no partial publication is allowed."""


class ConflictError(DataError):
    """Older or conflicting publication/import; existing data is retained."""


def timestamp(value: str) -> str:
    if not isinstance(value, str):
        raise DataError('时间必须是带时区的 ISO-8601 字符串')
    try:
        dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError as exc:
        raise DataError('无效时间') from exc
    if dt.tzinfo is None:
        raise DataError('时间必须带时区，例如 +08:00')
    return dt.astimezone(UTC).isoformat(timespec='microseconds')


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec='microseconds')


def number(value: Any) -> float | None:
    if value is None or value == '' or isinstance(value, (bool, list, dict)):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def required_number(value: Any) -> float:
    result = number(value)
    if result is None or result < 0:
        raise DataError('速度必须是非负有限数值')
    return result


def json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def identity_text(value: Any, field: str, maximum: int = 500) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise DataError(f'{field} 必须为非空字符串，最长{maximum}字符')
    return value.strip()


class IdentityMixin:
    def bind_source_identity(self, payload: dict) -> dict:
        required = {'road_id','source','evidence','reviewed_by'}
        if not isinstance(payload,dict) or set(payload) != required or not isinstance(payload['source'],dict):
            raise DataError('需要 road_id/source/evidence/reviewed_by')
        source=payload['source']
        keys=('region','name','direction','lcodes','polyline')
        if set(source) != set(keys):
            raise DataError('source需要完整 region/name/direction/lcodes/polyline，不能仅按名称绑定')
        fields=[identity_text(source[k],k,100000) for k in keys]
        evidence=identity_text(payload['evidence'],'evidence',4000)
        reviewer=identity_text(payload['reviewed_by'],'reviewed_by',200)
        external='r_'+hashlib.sha256(json_text(fields).encode('utf-8')).hexdigest()[:24]
        with self.transaction(write=True) as conn:
            road=self._road(conn,payload['road_id'])
            for k,v in zip(keys,fields):
                if road[k] not in (None,'',v):
                    raise ConflictError('来源区域、名称、方向或线形与区段资料不一致')
            old=conn.execute("SELECT * FROM road_identities WHERE namespace='source:json-v1' AND external_id=?",(external,)).fetchone()
            if old:
                if old['road_id'] != road['road_id']:
                    raise ConflictError('来源已属于另一区段，禁止自动合并历史记录')
                return dict(old)
            conn.execute('UPDATE roads SET direction=?,lcodes=?,polyline=? WHERE road_id=?',(*fields[2:],road['road_id']))
            conn.execute("INSERT INTO road_identities VALUES ('source:json-v1',?,?,?,?,?)",
                         (external,road['road_id'],evidence,reviewer,now_iso()))
            return {'namespace':'source:json-v1','external_id':external,'road_id':road['road_id']}

    def register_road(self, payload: dict) -> dict:
        allowed = {'region', 'name', 'direction', 'lcodes', 'polyline', 'coordinate_system'}
        if not isinstance(payload, dict) or set(payload) - allowed:
            raise DataError('道路登记参数无效')
        region, name = identity_text(payload.get('region'), 'region'), identity_text(payload.get('name'), 'name')
        optional = {k: identity_text(payload[k], k, 100000) if payload.get(k) is not None else None
                    for k in ('direction', 'lcodes', 'polyline')}
        coordinate = identity_text(payload.get('coordinate_system', 'unverified'), 'coordinate_system')
        road_id = 'r_' + uuid.uuid4().hex
        with self.transaction(write=True) as conn:
            conn.execute('''INSERT INTO roads
                (road_id,region,name,direction,lcodes,polyline,coordinate_system,registered_at)
                VALUES (?,?,?,?,?,?,?,?)''',
                (road_id,region,name,optional['direction'],optional['lcodes'],optional['polyline'],coordinate,now_iso()))
            return self._road(conn, road_id)

    def complete_road(self, road_id: str, payload: dict) -> dict:
        # Fill unknown identity metadata only. A changed physical extent is a new road_id.
        allowed = {'direction', 'lcodes', 'polyline', 'coordinate_system'}
        if not isinstance(payload, dict) or not payload or set(payload) - allowed:
            raise DataError('仅允许补充 direction/lcodes/polyline/coordinate_system')
        values = {k: identity_text(v, k, 100000) for k,v in payload.items()}
        with self.transaction(write=True) as conn:
            road = self._road(conn,road_id)
            for key,value in values.items():
                if road[key] not in (None, '', value) and not (key == 'coordinate_system' and road[key] == 'unverified'):
                    raise ConflictError('已有区段身份不可覆盖；范围改变须登记新区段')
            conn.execute('UPDATE roads SET '+','.join(k+'=?' for k in values)+' WHERE road_id=?',
                         (*values.values(),road_id))
            return self._road(conn,road_id)

    def bind_identity(self, payload: dict) -> dict:
        required = {'namespace','external_id','road_id','evidence','reviewed_by'}
        if not isinstance(payload, dict) or set(payload) != required:
            raise DataError('映射需要 namespace/external_id/road_id/evidence/reviewed_by')
        p = {k: identity_text(v,k,4000 if k=='evidence' else 200) for k,v in payload.items()}
        if ':' not in p['namespace'] or p['namespace'].startswith('source:'):
            raise DataError('使用含版本的命名空间，如 model:20261204；source: 为采集内部保留')
        with self.transaction(write=True) as conn:
            self._road(conn,p['road_id'])
            old = conn.execute('SELECT * FROM road_identities WHERE namespace=? AND external_id=?',
                               (p['namespace'],p['external_id'])).fetchone()
            if old:
                if old['road_id'] != p['road_id']:
                    raise ConflictError('外部编号已绑定其他区段；禁止静默改绑，须发布新的命名空间版本')
                return dict(old)
            conn.execute('''INSERT INTO road_identities
                (namespace,external_id,road_id,evidence,reviewed_by,created_at) VALUES (?,?,?,?,?,?)''',
                (p['namespace'],p['external_id'],p['road_id'],p['evidence'],p['reviewed_by'],now_iso()))
            return dict(conn.execute('SELECT * FROM road_identities WHERE namespace=? AND external_id=?',
                                    (p['namespace'],p['external_id'])).fetchone())

    def resolve_identity(self, namespace: str, external_id: str) -> dict:
        namespace,external_id = identity_text(namespace,'namespace',200),identity_text(external_id,'external_id',200)
        with self.transaction() as conn:
            row = conn.execute('SELECT * FROM road_identities WHERE namespace=? AND external_id=?',
                               (namespace,external_id)).fetchone()
            if row is None:
                return {'status':'unmapped','namespace':namespace,'external_id':external_id,'road_id':None}
            return {'status':'resolved',**dict(row),'road':self._road(conn,row['road_id'])}

    def publish_mapped_forecast(self, namespace: str, external_id: str, payload: dict) -> dict:
        if namespace != 'model:' + str(payload.get('model_version','')):
            raise DataError('模型映射 namespace 必须等于 model:<model_version>')
        match = self.resolve_identity(namespace,external_id)
        if match['status'] != 'resolved':
            raise ConflictError('模型编号未核验映射，拒绝发布预测')
        if 'road_id' in payload and payload['road_id'] != match['road_id']:
            raise ConflictError('预测结果 road_id 与核验映射不一致')
        return self.replace_forecast(match['road_id'],payload)


class TrafficDB(IdentityMixin):
    def __init__(self, path: str | Path = DEFAULT_DB, stale_after_seconds: int = 900):
        self.path = Path(path).resolve()
        if not 60 <= stale_after_seconds <= 86400:
            raise DataError('过期阈值应在60至86400秒之间')
        self.stale_after_seconds = stale_after_seconds

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA foreign_keys=ON')
        conn.execute('PRAGMA busy_timeout=30000')
        return conn

    @contextmanager
    def transaction(self, write: bool = False) -> Iterator[sqlite3.Connection]:
        conn = self.connect()
        try:
            conn.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = self.connect()
        try:
            version = conn.execute('PRAGMA user_version').fetchone()[0]
            if version not in (0, 1, 2):
                raise DataError(f'不支持数据库版本 {version}')
            conn.execute('PRAGMA journal_mode=WAL')
            if version == 1:
                # Rebuild only the parent table, preserving IDs and all child records.
                conn.execute('PRAGMA foreign_keys=OFF')
                try:
                    conn.execute('BEGIN IMMEDIATE')
                    conn.execute((BASE / 'migrations' / '001_roads_v2.sql').read_text(encoding='utf-8'))
                    conn.execute("""INSERT INTO roads_v2 SELECT road_id,region,name,direction,lcodes,
                        polyline,coordinate_system,?,first_seen_at,last_seen_at FROM roads""",(now_iso(),))
                    conn.execute('DROP TABLE roads')
                    conn.execute('ALTER TABLE roads_v2 RENAME TO roads')
                    if conn.execute('PRAGMA foreign_key_check').fetchall():
                        raise DataError('迁移外键检查失败')
                    conn.commit()
                except BaseException:
                    conn.rollback()
                    raise
                finally:
                    conn.execute('PRAGMA foreign_keys=ON')
            conn.executescript((BASE / 'schema.sql').read_text(encoding='utf-8'))
            conn.execute("""INSERT OR IGNORE INTO road_identities
                SELECT 'source:json-v1',road_id,road_id,'原采集完整区段键；保留原ID',
                       'migration',? FROM roads WHERE first_seen_at IS NOT NULL""",(now_iso(),))
        finally:
            conn.close()

    def ingest_snapshot(self, payload: dict[str, Any], source_key: str | None = None) -> dict:
        """Accept the original JSON envelope. A file/snapshot is an atomic import unit."""
        if not isinstance(payload, dict):
            raise DataError('快照必须是 JSON 对象')
        queried_at = timestamp(payload.get('query_time'))
        region = payload.get('region')
        response = payload.get('response')
        if not isinstance(region, str) or not region.strip() or not isinstance(response, dict):
            raise DataError('需要 region 和 response 对象')
        if payload.get('rectangle') is not None and not isinstance(payload['rectangle'],str):
            raise DataError('rectangle必须是字符串或null')
        raw = json_text(payload).encode('utf-8')
        digest = hashlib.sha256(raw).hexdigest()
        key = source_key or f'sha256:{digest}'
        if not isinstance(key, str) or not key or len(key) > 2048:
            raise DataError('source_key 无效')
        api_status = str(response.get('status', ''))
        info = response.get('trafficinfo', {})
        if not isinstance(info, dict):
            info = {}
        if info.get('description') is not None and not isinstance(info['description'],str):
            raise DataError('trafficinfo.description必须是字符串或null')
        items = info.get('roads', []) if api_status == '1' else []
        if not isinstance(items, list):
            raise DataError('trafficinfo.roads 必须是数组')
        prepared = []
        for index, road in enumerate(items):
            if not isinstance(road, dict) or not isinstance(road.get('name'), str) or not road['name'].strip():
                raise DataError(f'第{index}条道路缺少名称或不是对象')
            fields = [region, road['name'].strip()]
            for field in ('direction', 'lcodes', 'polyline'):
                value = road.get(field, '')
                if not isinstance(value, str):
                    raise DataError(f'{field} 必须是字符串')
                fields.append(value.strip())
            # Exact source segment identity. Never merge variable extents by road name alone.
            road_id = 'r_' + hashlib.sha256(json_text(fields).encode('utf-8')).hexdigest()[:24]
            raw_speed = road.get('speed')
            speed = number(raw_speed)
            quality = 'present'
            if raw_speed is None or raw_speed == '' or raw_speed == []:
                quality, speed = 'missing_speed', None
            elif speed is None or speed < 0:
                quality, speed = 'invalid_speed', None
            prepared.append((road_id, fields, index, speed, str(road.get('status', '')), number(road.get('angle')), quality))
        with self.transaction(write=True) as conn:
            existing = conn.execute('SELECT content_sha256 FROM source_snapshots WHERE source_key=?', (key,)).fetchone()
            if existing:
                if existing[0] != digest:
                    raise ConflictError('相同 source_key 内容发生变化；请使用新的来源版本编号')
                return {'status': 'skipped', 'source_key': key, 'reason': 'already_imported'}
            cursor = conn.execute('''INSERT INTO source_snapshots
                (source_key,content_sha256,queried_at,imported_at,region,rectangle,api_status,api_info,
                 api_infocode,traffic_description,evaluation_json,road_count,raw_gzip)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (key,digest,queried_at,now_iso(),region,payload.get('rectangle'),api_status,
                 str(response.get('info', '')),str(response.get('infocode', '')),
                 info.get('description'),json_text(info.get('evaluation', {})),len(items),gzip.compress(raw)))
            snapshot_id = cursor.lastrowid
            for road_id, fields, index, speed, status, angle, quality in prepared:
                external_id = road_id
                alias = conn.execute("SELECT road_id FROM road_identities WHERE namespace='source:json-v1' AND external_id=?",(external_id,)).fetchone()
                if alias:
                    road_id = alias['road_id']
                conn.execute('''INSERT INTO roads
                    (road_id,region,name,direction,lcodes,polyline,first_seen_at,last_seen_at,registered_at)
                    VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(road_id) DO UPDATE SET
                    first_seen_at=MIN(COALESCE(first_seen_at,excluded.first_seen_at),excluded.first_seen_at),
                    last_seen_at=MAX(COALESCE(last_seen_at,excluded.last_seen_at),excluded.last_seen_at)''',
                    (road_id,*fields,queried_at,queried_at,now_iso()))
                conn.execute("""INSERT OR IGNORE INTO road_identities VALUES
                    ('source:json-v1',?,?,?, 'ingest',?)""",
                    (external_id,road_id,'原采集完整区段键；不按名称合并',now_iso()))
                conn.execute('''INSERT INTO observations
                    (snapshot_id,source_row,road_id,queried_at,speed_kmh,source_status,angle,quality)
                    VALUES (?,?,?,?,?,?,?,?)''', (snapshot_id,index,road_id,queried_at,speed,status,angle,quality))
        return {'status': 'imported', 'snapshot_id': snapshot_id, 'roads': len(items), 'api_status': api_status}

    def import_directory(self, source: str | Path) -> dict:
        root = Path(source).resolve()
        if not root.is_dir():
            raise DataError('数据目录不存在')
        files = sorted(root.rglob('*.json'))
        report: dict[str, Any] = {'files': len(files), 'imported': 0, 'skipped': 0, 'errors': []}
        for index, path in enumerate(files, 1):
            try:
                payload = json.loads(path.read_text(encoding='utf-8-sig'))
                result = self.ingest_snapshot(payload)
                report[result['status']] += 1
            except (OSError, ValueError, sqlite3.Error) as exc:
                report['errors'].append({'file': str(path.relative_to(root)), 'error': str(exc)})
            if index % 500 == 0:
                print(f'已处理 {index}/{len(files)}', file=sys.stderr, flush=True)
        return report

    def _road(self, conn: sqlite3.Connection, road_id: str) -> dict:
        row = conn.execute('SELECT * FROM roads WHERE road_id=?', (road_id,)).fetchone()
        if row is None:
            raise KeyError('道路区段不存在')
        return dict(row)

    def _freshness(self, value: str) -> dict:
        age = (datetime.now(UTC) - datetime.fromisoformat(value)).total_seconds()
        return {'age_seconds': round(age, 1), 'stale': age > self.stale_after_seconds,
                'future_timestamp': age < -60, 'stale_after_seconds': self.stale_after_seconds}

    def list_roads(self, query: str = '', limit: int = 100, offset: int = 0) -> dict:
        if not isinstance(query, str) or len(query) > 200 or not 1 <= limit <= 1000 or offset < 0:
            raise DataError('query/limit/offset 超出范围')
        with self.transaction() as conn:
            # instr gives literal substring matching rather than treating % or _ as SQL wildcards.
            where = 'WHERE instr(name,?)>0 OR instr(direction,?)>0'
            total = conn.execute(f'SELECT COUNT(*) FROM roads {where}', (query,query)).fetchone()[0]
            rows = conn.execute(f'''SELECT road_id,region,name,direction,lcodes,coordinate_system,
                registered_at,first_seen_at,last_seen_at FROM roads {where} ORDER BY name,direction,road_id LIMIT ? OFFSET ?''',
                (query,query,limit,offset)).fetchall()
            return {'items': [dict(r) for r in rows], 'total': total, 'limit': limit, 'offset': offset}

    def _current(self, conn: sqlite3.Connection, road_id: str) -> dict:
        road = self._road(conn, road_id)
        row = conn.execute('''SELECT * FROM observations WHERE road_id=?
            ORDER BY queried_at DESC,snapshot_id DESC,source_row DESC LIMIT 1''', (road_id,)).fetchone()
        snapshot = conn.execute('''SELECT snapshot_id,queried_at FROM source_snapshots
            WHERE region=? AND api_status='1' ORDER BY queried_at DESC,snapshot_id DESC LIMIT 1''',
            (road['region'],)).fetchone()
        observation = dict(row) if row else None
        if observation:
            observation.update(self._freshness(observation['queried_at']))
            observation['time_basis'] = 'collector_query_time'
            observation['present_in_latest_successful_snapshot'] = bool(snapshot and row['snapshot_id'] == snapshot['snapshot_id'])
        return {'road': road, 'observation': observation,
                'latest_successful_region_query_at': snapshot['queried_at'] if snapshot else None}

    def current(self, road_id: str) -> dict:
        with self.transaction() as conn:
            return self._current(conn, road_id)

    def history(self, road_id: str, start: str, end: str, limit: int = 5000) -> dict:
        start, end = timestamp(start), timestamp(end)
        duration = datetime.fromisoformat(end) - datetime.fromisoformat(start)
        if not timedelta(0) < duration <= timedelta(days=31) or not 1 <= limit <= 10000:
            raise DataError('历史查询须为正时间范围且不超过31天，limit为1至10000')
        with self.transaction() as conn:
            self._road(conn, road_id)
            rows = conn.execute('''SELECT queried_at,speed_kmh,source_status,angle,quality,snapshot_id,source_row
                FROM observations WHERE road_id=? AND queried_at>=? AND queried_at<?
                ORDER BY queried_at DESC,snapshot_id DESC,source_row DESC LIMIT ?''',
                (road_id,start,end,limit+1)).fetchall()
            return {'road_id': road_id, 'start': start, 'end': end, 'end_exclusive': True,
                    'time_basis': 'collector_query_time', 'truncated': len(rows)>limit,
                    'items': [dict(r) for r in reversed(rows[:limit])]}

    def _forecast(self, conn: sqlite3.Connection, road_id: str) -> dict:
        self._road(conn, road_id)
        rows = [dict(r) for r in conn.execute('SELECT * FROM latest_forecasts WHERE road_id=? ORDER BY step', (road_id,))]
        if not rows:
            return {'road_id': road_id, 'status': 'no_forecast', 'points': []}
        if len(rows) != 6:
            return {'road_id': road_id, 'status': 'invalid_batch', 'points': []}
        first = rows[0]
        freshness = self._freshness(first['data_cutoff_at'])
        due = datetime.fromisoformat(first['issued_at']) + timedelta(minutes=5)
        overdue = datetime.now(UTC) >= due
        for row in rows:
            row['target_expired'] = datetime.fromisoformat(row['target_at']) <= datetime.now(UTC)
        return {'road_id': road_id, 'status': 'stale' if freshness['stale'] or overdue else 'available',
                **freshness, 'update_overdue': overdue, 'points': rows}

    def forecast(self, road_id: str) -> dict:
        with self.transaction() as conn:
            return self._forecast(conn, road_id)

    def detail(self, road_id: str) -> dict:
        # Both sections are read in the same SQLite snapshot.
        with self.transaction() as conn:
            return {**self._current(conn, road_id), 'forecast': self._forecast(conn, road_id)}

    def overview(self, query: str = '', limit: int = 100, offset: int = 0) -> dict:
        listing = self.list_roads(query, limit, offset)
        with self.transaction() as conn:
            listing['items'] = [self._current(conn,r['road_id']) for r in listing['items']]
        return listing

    def replace_forecast(self, road_id: str, payload: dict[str, Any]) -> dict:
        """Validate ALL six points before deleting; transaction locks out concurrent writers."""
        issued = timestamp(payload.get('issued_at'))
        cutoff = timestamp(payload.get('data_cutoff_at'))
        if cutoff > issued:
            raise DataError('数据截止时间不能晚于预测起点')
        model = payload.get('model_version')
        if not isinstance(model, str) or not model.strip() or len(model) > 200:
            raise DataError('需要非空 model_version')
        points = payload.get('points')
        if not isinstance(points, list) or len(points) != 6:
            raise DataError('必须一次提交完整六步预测')
        normalized = []
        for i, point in enumerate(points, 1):
            if not isinstance(point, dict) or type(point.get('step')) is not int or point['step'] != i:
                raise DataError('points 必须按 step=1..6 排列，不能缺步或重复')
            horizon = i * 5
            if point.get('horizon_minutes', horizon) != horizon:
                raise DataError('每一步必须为5分钟')
            target = (datetime.fromisoformat(issued) + timedelta(minutes=horizon)).isoformat(timespec='microseconds')
            if 'target_at' in point and timestamp(point['target_at']) != target:
                raise DataError('target_at 与预测起点和步数不一致')
            speed = required_number(point.get('speed_kmh'))
            lower, upper = point.get('lower_kmh'), point.get('upper_kmh')
            if (lower is None) != (upper is None):
                raise DataError('预测区间上下界必须同时提供或同时为空')
            if lower is not None:
                lower, upper = required_number(lower), required_number(upper)
                if not lower <= speed <= upper:
                    raise DataError('预测速度必须在上下界内')
            normalized.append((road_id,i,horizon,issued,cutoff,target,model,speed,lower,upper))
        with self.transaction(write=True) as conn:
            self._road(conn, road_id)
            existing = conn.execute('SELECT * FROM latest_forecasts WHERE road_id=? ORDER BY step', (road_id,)).fetchall()
            if existing:
                if issued < existing[0]['issued_at'] or cutoff < existing[0]['data_cutoff_at']:
                    raise ConflictError('拒绝旧预测或较旧数据覆盖新结果')
                if issued == existing[0]['issued_at']:
                    old = [(r['road_id'],r['step'],r['horizon_minutes'],r['issued_at'],r['data_cutoff_at'],
                            r['target_at'],r['model_version'],r['speed_kmh'],r['lower_kmh'],r['upper_kmh']) for r in existing]
                    if old == normalized:
                        return {'status': 'unchanged', 'road_id': road_id, 'issued_at': issued, 'steps': 6}
                    raise ConflictError('相同预测起点已有不同结果，请使用新的预测起点')
            generated = now_iso()
            conn.execute('DELETE FROM latest_forecasts WHERE road_id=?', (road_id,))
            conn.executemany('''INSERT INTO latest_forecasts
                (road_id,step,horizon_minutes,issued_at,data_cutoff_at,target_at,model_version,
                 speed_kmh,lower_kmh,upper_kmh,generated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)''',
                [(*row,generated) for row in normalized])
        return {'status': 'replaced', 'road_id': road_id, 'issued_at': issued, 'steps': 6}

    def stats(self) -> dict:
        with self.transaction() as conn:
            counts = {t: conn.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0]
                      for t in ('roads','source_snapshots','observations','latest_forecasts')}
            span = conn.execute('SELECT MIN(queried_at),MAX(queried_at) FROM source_snapshots').fetchone()
            counts.update({'query_time_min_utc': span[0], 'query_time_max_utc': span[1],
                           'time_basis': 'collector_query_time', 'forecast_steps_minutes': [5,10,15,20,25,30]})
            return counts


def main() -> None:
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description='交通数据库：初始化、导入、统计')
    parser.add_argument('--db', default=str(DEFAULT_DB))
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('init')
    imp = sub.add_parser('import')
    imp.add_argument('source')
    sub.add_parser('stats')
    args = parser.parse_args()
    db = TrafficDB(args.db)
    if args.command == 'init':
        db.initialize()
        result = {'database': str(db.path), 'status': 'initialized'}
    elif args.command == 'import':
        db.initialize()
        result = db.import_directory(args.source)
    else:
        result = db.stats()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result.get('errors'):
        raise SystemExit(1)


if __name__ == '__main__':
    main()
