"""Four read-only traffic tools. No LLM calls, database writes or model execution."""
from __future__ import annotations

import argparse
import copy
import json
import math
import re
import sqlite3
import sys
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

BASE = Path(__file__).resolve().parent
UTC = timezone.utc
STEP = 300


class ToolError(Exception):
    def __init__(self, code: str, message: str, next_action: str, retryable: bool = False):
        super().__init__(message)
        self.code, self.message = code, message
        self.next_action, self.retryable = next_action, retryable


def moment(value: str) -> datetime:
    result = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if result.tzinfo is None:
        raise ValueError('timezone required')
    return result.astimezone(UTC)


def iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec='microseconds')


def slot(value: datetime) -> int:
    return int(value.timestamp() // STEP)


def speed(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and 0 <= value <= 180 else None


def resolve_resource(root: Path, value: str) -> Path:
    path = Path(value).expanduser()
    if path.drive and not path.is_absolute():
        raise ValueError('不接受带盘符但不绝对的路径')
    return (path if path.is_absolute() else root / path).resolve()


class TrafficTools:
    def __init__(self, database: Path, mappings: dict | None = None, clock=None):
        self.database = Path(database).resolve()
        if not self.database.is_file():
            raise FileNotFoundError('数据库不存在；不会创建空库')
        self.mappings = mappings or {}
        self.clock = clock or (lambda: datetime.now(UTC))
        self.catalog = json.loads((BASE / 'tool_catalog.json').read_text(encoding='utf-8'))['tools']
        self.schemas = {t['name']: t['input_schema'] for t in self.catalog}
        self.output_schema = json.loads((BASE / 'responses.schema.json').read_text(encoding='utf-8'))
        Draft202012Validator.check_schema(self.output_schema)

    def validate_input(self, name: str, arguments: dict, now: datetime) -> dict:
        if name not in self.schemas:
            raise ToolError('TOOL_NOT_ALLOWED', '工具不在允许列表', '使用已注册的四个traffic_工具')
        schema = self.schemas[name]
        error = next(Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(arguments), None)
        if error:
            field = '.'.join(map(str, error.absolute_path)) or 'arguments'
            raise ToolError('INVALID_ARGUMENT', f'{field}不符合参数格式', '核对工具参数说明；时间须带时区，不能传额外字段')
        args = copy.deepcopy(arguments)
        for key, spec in schema['properties'].items():
            if key not in args and 'default' in spec:
                args[key] = copy.deepcopy(spec['default'])
        for key in ('road_name', 'direction_hint'):
            if key in args and not args[key].strip():
                raise ToolError('INVALID_ARGUMENT', f'{key}不能为空白', '提供道路名或明确方向文字')
        if name == 'traffic_get_segment_history':
            try:
                for key in ('start_time','end_time'):
                    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[Zz]|[+-]\d{2}:\d{2})',args[key]):
                        raise ValueError('invalid RFC3339 time')
                start, end = moment(args['start_time'].upper()), moment(args['end_time'].upper())
            except (ValueError,OverflowError):
                raise ToolError('INVALID_ARGUMENT','时间无效或缺少时区','使用带时区的ISO8601时间，例如2026-12-03T08:00:00+08:00')
            if not timedelta(0) < end - start <= timedelta(days=31):
                raise ToolError('INVALID_ARGUMENT', '起止时间倒置或范围超过31天', '使结束时间晚于开始时间，且范围不超过31天')
            if end > now:
                raise ToolError('INVALID_ARGUMENT', '结束时间晚于本轮查询时间', '缩小历史范围至本轮时间之前')
            args['start_time'], args['end_time'] = iso(start), iso(end)
        return args

    def execute(self, name: str, arguments: dict) -> dict:
        now = self.clock()
        if now.tzinfo is None:
            raise ValueError('服务端时钟必须带时区')
        now = now.astimezone(UTC)
        result = {'schema_version': '3.0', 'tool': name, 'request_id': str(uuid.uuid4()),
                  'evidence_id': str(uuid.uuid4()), 'retrieved_at': iso(now),
                  'status': 'ok', 'data': None, 'warnings': [], 'error': None}
        args = {}
        try:
            args = self.validate_input(name, arguments, now)
            with closing(sqlite3.connect(self.database.as_uri() + '?mode=ro', uri=True, timeout=5)) as conn:
                conn.row_factory = sqlite3.Row
                conn.execute('PRAGMA query_only=ON')
                conn.execute('BEGIN')
                # This tool result is one fixed read snapshot; no transaction survives the call.
                if name == 'traffic_search_road_segments':
                    data = self.search(conn, args)
                elif name == 'traffic_get_network_overview':
                    data = self.overview(conn, args, now)
                elif name == 'traffic_get_segment_history':
                    data = self.history(conn, args)
                else:
                    data = self.context(conn, args, now)
                result['data'] = data
            result['warnings'] = self.warnings(data)
        except ToolError as exc:
            result.update(status='error', data=None, error={'code': exc.code, 'message': exc.message,
                          'retryable': exc.retryable, 'next_action': exc.next_action})
        except (sqlite3.Error, OSError):
            result.update(status='error', data=None, error={'code': 'DATA_SOURCE_UNAVAILABLE',
                          'message': '暂时无法读取路况数据库', 'retryable': True,
                          'next_action': '稍后重试一次，仍失败则提示数据服务异常'})
        limit = 24000 if args.get('response_format','concise') == 'concise' else 64000
        if len(json.dumps(result,ensure_ascii=False,allow_nan=False).encode('utf-8')) > limit:
            result.update(status='error',data=None,warnings=[],error={'code':'RESULT_TOO_LARGE',
                          'message':'结果超过本次工具大小限制','retryable':False,
                          'next_action':'缩小道路、时间范围或页面条数后重试'})
        # Validate return shape and finite JSON even for errors; contract errors are programming failures.
        Draft202012Validator(self.output_schema, format_checker=FormatChecker()).validate(result)
        json.dumps(result, allow_nan=False)
        return result

    def road(self, conn, segment_id: str) -> dict:
        row = conn.execute('SELECT road_id,name,direction FROM roads WHERE road_id=?', (segment_id,)).fetchone()
        if row is None:
            raise ToolError('ROAD_NOT_FOUND', '没有这个道路区段', '重新搜索道路并复制返回的segment_id')
        return {'segment_id': row['road_id'], 'name': row['name'], 'direction': row['direction']}

    def search(self, conn, args) -> dict:
        where = 'instr(name,?)>0 AND instr(direction,?)>0'
        values = (args['road_name'].strip(), args.get('direction_hint', '').strip())
        total = conn.execute('SELECT COUNT(*) FROM roads WHERE ' + where, values).fetchone()[0]
        rows = conn.execute('SELECT road_id FROM roads WHERE ' + where +
                            ' ORDER BY name,direction,road_id LIMIT ? OFFSET ?',
                            (*values, args['page_size'], args['page_offset'])).fetchall()
        items = [self.road(conn, r['road_id']) for r in rows]
        return self.page(items, total, args)

    @staticmethod
    def page(items: list, total: int, args: dict) -> dict:
        end = args['page_offset'] + len(items)
        return {'items': items, 'total_matching': total, 'returned_count': len(items),
                'has_more': end < total, 'next_offset': end if end < total else None}

    def health(self, conn, segment_id: str, now: datetime) -> tuple[dict, dict]:
        mapping = self.mappings.get(segment_id, {})
        verified = mapping.get('verified') is True and mapping.get('enabled') is True
        model = mapping.get('model', {}) if verified else {}
        window = model.get('window')
        if type(window) is not int or not 1 <= window <= 200:
            window = None
        rows = conn.execute('SELECT queried_at,speed_kmh,quality,snapshot_id,source_row FROM observations '
                            'WHERE road_id=? ORDER BY queried_at DESC,snapshot_id DESC,source_row DESC LIMIT 1',
                            (segment_id,)).fetchall()
        latest = dict(rows[0]) if rows else None
        slots = {}
        n = window or 1
        lower = iso(datetime.fromtimestamp((slot(now) - n - 2) * STEP, UTC))
        history = conn.execute('SELECT queried_at,speed_kmh FROM observations WHERE road_id=? '
                               'AND queried_at>=? AND queried_at<=? ORDER BY queried_at,snapshot_id,source_row',
                               (segment_id, lower, iso(now))).fetchall()
        for row in history:
            slots[slot(moment(row['queried_at']))] = speed(row['speed_kmh'])
        trailing = 0
        for i in range(slot(now), slot(now) - n - 4, -1):
            if slots.get(i) is not None:
                break
            trailing += 1
        filled = {}; run = 0; previous = None
        for i in range(slot(now) - n - 2, slot(now) + 1):
            value = slots.get(i)
            if value is not None:
                previous, run = value, 0
                filled[i] = (value, False)
            else:
                run += 1
                filled[i] = (previous if run <= 2 else None, previous is not None and run <= 2)
        needed = [filled[i] for i in range(slot(now) - n + 1, slot(now) + 1)]
        input_ready = window is not None and all(v is not None for v, _ in needed)
        imputed = sum(flag for _, flag in needed)
        last_value = speed(latest['speed_kmh']) if latest else None
        future = bool(latest and moment(latest['queried_at']) > now)
        age = (now - moment(latest['queried_at'])).total_seconds() if latest else None
        reason = None
        if latest is None:
            reason = 'no_observation'
        elif future:
            reason = 'future_timestamp'
        elif age >= 900 or trailing >= 3:
            reason = 'three_missing_steps'
        elif window is not None and not input_ready:
            reason = 'input_window_incomplete'
        state = 'unreliable' if reason else 'delayed' if trailing or imputed else 'normal'
        current = {'speed_kmh': last_value if state != 'unreliable' and trailing == 0 else None,
                   'queried_at': latest['queried_at'] if latest else None,
                   'is_current_observation': bool(latest and state != 'unreliable' and trailing == 0 and last_value is not None)}
        health = {'state': state, 'reason': reason, 'missing_steps': min(trailing,3),
                  'input_window_steps': window, 'input_ready': input_ready, 'imputed_steps': imputed,
                  'can_answer_current': current['is_current_observation'], 'can_show_forecast': False,
                  'can_give_departure_advice': False,
                  'notice': '该路段数据更新或历史输入异常，目前信息不可靠，暂时无法判断路况。' if state == 'unreliable'
                  else '输入含缺失补全，预测只能作为有限参考。' if state == 'delayed' else None}
        return health, current

    def forecast(self, conn, segment_id: str, health: dict, now: datetime) -> dict:
        out = {'availability': 'no_forecast', 'points': [], 'model_quality': None,
               'model_warnings': [], 'model_version': None, 'publication_input_quality': 'unknown'}
        if health['state'] == 'unreliable':
            out['availability'] = 'data_unreliable'; return out
        mapping = self.mappings.get(segment_id, {})
        if not (mapping.get('verified') is True and mapping.get('enabled') is True):
            out['availability'] = 'mapping_unverified'; return out
        model = mapping.get('model', {})
        if model.get('status') != 'ready':
            out['availability'] = 'model_unavailable'; return out
        rows = [dict(r) for r in conn.execute('SELECT * FROM latest_forecasts WHERE road_id=? ORDER BY step', (segment_id,))]
        out.update(model_quality=model.get('model_quality'), model_warnings=model.get('warnings', []))
        if not rows:
            return out
        first = rows[0]
        if len(rows) != 6 or [r['step'] for r in rows] != list(range(1,7)) or any(
            any(r[k] != first[k] for k in ('issued_at','data_cutoff_at','generated_at','model_version')) or
            r['horizon_minutes'] != r['step'] * 5 or
            moment(r['target_at']) != moment(r['issued_at']) + timedelta(minutes=r['step'] * 5) or
            speed(r['speed_kmh']) is None for r in rows):
            out['availability'] = 'invalid_batch'; return out
        ref = speed(model.get('v_free_kmh'))
        if not ref or first['model_version'] != model.get('model_version'):
            out['availability'] = 'metadata_missing'; return out
        if any(moment(first[k]) > now for k in ('issued_at','data_cutoff_at','generated_at')):
            out['availability'] = 'future_timestamp'; return out
        if (now - moment(first['issued_at'])).total_seconds() >= 300 or (now - moment(first['data_cutoff_at'])).total_seconds() >= 900:
            out['availability'] = 'stale'; return out
        if not health['input_ready']:
            out['availability'] = 'input_window_incomplete'; return out
        out.update(availability='available', model_version=first['model_version'])
        for row in rows:
            r = row['speed_kmh'] / ref
            status = 'free' if r >= .75 else 'slow' if r >= .5 else 'congested' if r >= .3 else 'severe'
            out['points'].append({'step': row['step'], 'target_at': row['target_at'], 'speed_kmh': row['speed_kmh'],
                                  'r': r, 'status': status, 'interval': None})
        health['can_show_forecast'] = True
        # Publication-time imputation is not in existing SQL schema. Unknown is never treated as complete.
        return out

    def history(self, conn, args) -> dict:
        road = self.road(conn, args['segment_id'])
        where = 'road_id=? AND queried_at>=? AND queried_at<?'
        vals = (args['segment_id'], args['start_time'], args['end_time'])
        total = conn.execute('SELECT COUNT(*) FROM observations WHERE ' + where, vals).fetchone()[0]
        # Conservative record cap keeps the serialized tool result bounded, with explicit truncation.
        cap = min(args['max_points'], 12 if args['response_format'] == 'concise' else 50)
        rows = conn.execute('SELECT queried_at,speed_kmh,quality FROM observations WHERE ' + where +
                            ' ORDER BY queried_at DESC,snapshot_id DESC,source_row DESC LIMIT ?', (*vals,cap)).fetchall()
        items = [{'queried_at': r['queried_at'], 'speed_kmh': speed(r['speed_kmh']), 'quality': r['quality']} for r in reversed(rows)]
        truncated = total > len(items)
        return {'road': road, 'start_time': args['start_time'], 'end_time': args['end_time'],
                'items': items, 'total_matching': total, 'returned_count': len(items), 'truncated': truncated,
                'next_end_time': items[0]['queried_at'] if truncated and items else None}

    def context(self, conn, args, now) -> dict:
        sid = args['segment_id']; road = self.road(conn, sid)
        health, current = self.health(conn, sid, now)
        forecast = self.forecast(conn, sid, health, now) if args['view'] != 'current' else None
        history = None
        if args['view'] == 'analysis' and health['state'] != 'unreliable':
            history = self.history(conn, {'segment_id':sid, 'start_time':iso(now-timedelta(minutes=60)),
                                         'end_time':iso(now), 'max_points':100, 'response_format':args['response_format']})
        return {'road':road, 'view':args['view'], 'current':current, 'forecast':forecast,
                'history':history, 'health':health, 'reason_assessment':'not_determined'}

    def overview(self, conn, args, now) -> dict:
        term = args['road_name_filter']
        total = conn.execute('SELECT COUNT(*) FROM roads WHERE instr(name,?)>0', (term,)).fetchone()[0]
        # Enforce a bounded response instead of dumping all 209 segments into the LLM context.
        cap = min(args['page_size'], 3 if args['response_format']=='concise' else 10)
        ids = conn.execute('SELECT road_id FROM roads WHERE instr(name,?)>0 ORDER BY name,direction,road_id LIMIT ? OFFSET ?',
                           (term, cap, args['page_offset'])).fetchall()
        items = []
        for row in ids:
            h, c = self.health(conn,row['road_id'],now)
            items.append({'road':self.road(conn,row['road_id']), 'current':c, 'health':h})
        return self.page(items,total,args)

    @staticmethod
    def warnings(data: dict) -> list[str]:
        result = []
        if data.get('health',{}).get('notice'):
            result.append(data['health']['notice'])
        if data.get('forecast',{}):
            forecast = data['forecast']
            if forecast.get('model_quality') in ('experimental_minimal_samples','unvalidated'):
                result.append('该预测来自试验或未验证模型，不用于确定出发时机。')
            if forecast['availability'] == 'available':
                result.append('预测发布时的补全信息尚未保存，不据此给出确定的出发时机建议。')
        if data.get('truncated') or data.get('has_more'):
            result.append('本次只返回部分记录，不可概括未返回的数据。')
        return result


def main() -> None:
    if hasattr(sys.stdout,'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser()
    parser.add_argument('--app-root', type=Path, required=True)
    parser.add_argument('--database', default='SQL数据库/traffic.sqlite3')
    parser.add_argument('--mapping', type=Path)
    parser.add_argument('--request', type=Path, required=True)
    args = parser.parse_args()
    if not args.app_root.is_absolute():
        parser.error('--app-root必须为绝对路径')
    root = args.app_root.resolve()
    mapping = json.loads(resolve_resource(root,str(args.mapping)).read_text(encoding='utf-8')) if args.mapping else {}
    request = json.loads(resolve_resource(root,str(args.request)).read_text(encoding='utf-8'))
    tools = TrafficTools(resolve_resource(root,args.database), mapping)
    print(json.dumps(tools.execute(request['name'],request['arguments']),ensure_ascii=False,allow_nan=False,indent=2))


if __name__ == '__main__':
    main()
