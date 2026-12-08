"""Local integration API. No third-party packages, no DeepSeek/model execution."""
from __future__ import annotations

import argparse
import hmac
import json
import logging
import math
import os
from socketserver import ThreadingMixIn
from typing import Any
from urllib.parse import parse_qs, unquote
from wsgiref.simple_server import WSGIServer, make_server

from traffic_db import ConflictError, DataError, TrafficDB, DEFAULT_DB
from tool_dispatch import TOOLS, execute_tool

LOG = logging.getLogger('traffic_api')


class TrafficAPI:
    def __init__(self, db: TrafficDB, write_token: str = '', allowed_origins: set[str] | None = None):
        self.db = db
        self.write_token = write_token
        self.allowed_origins = allowed_origins or {'http://127.0.0.1:5173', 'http://localhost:5173'}

    def _body(self, environ: dict) -> dict[str, Any]:
        if environ.get('CONTENT_TYPE', '').split(';')[0].strip() != 'application/json':
            raise DataError('需要 Content-Type: application/json')
        try:
            size = int(environ.get('CONTENT_LENGTH') or 0)
        except ValueError as exc:
            raise DataError('无效 Content-Length') from exc
        if not 0 < size <= 5_000_000:
            raise DataError('请求体必须在1至5000000字节之间')
        try:
            payload = json.loads(environ['wsgi.input'].read(size).decode('utf-8-sig'))
        except (ValueError, UnicodeError) as exc:
            raise DataError('无效JSON') from exc
        if not isinstance(payload, dict):
            raise DataError('请求体必须是JSON对象')
        return payload

    def _write_allowed(self, environ: dict) -> bool:
        expected = 'Bearer ' + self.write_token
        return bool(self.write_token) and hmac.compare_digest(environ.get('HTTP_AUTHORIZATION', ''), expected)

    @staticmethod
    def _paging(query: dict) -> dict:
        if set(query) - {'query', 'limit', 'offset'}:
            raise DataError('不支持的查询参数')
        result = {'query': query.get('query', ''), 'limit': int(query.get('limit', 100)), 'offset': int(query.get('offset', 0))}
        if not 0 <= result['offset'] <= 1_000_000:
            raise DataError('offset超出范围')
        return result

    def route(self, environ: dict) -> tuple[int, dict]:
        method = environ['REQUEST_METHOD']
        path = environ.get('PATH_INFO', '/')
        parsed = parse_qs(environ.get('QUERY_STRING', ''), keep_blank_values=True)
        if any(len(values) != 1 for values in parsed.values()):
            raise DataError('查询参数不能重复')
        query = {k:v[0] for k,v in parsed.items()}
        if method == 'OPTIONS':
            return 200, {'status': 'ok'}
        if method == 'GET':
            if path == '/api/health':
                return 200, {'status': 'ok', 'database': self.db.stats()}
            if path == '/api/tools':
                return 200, {'tools': TOOLS}
            if path == '/api/identities/resolve':
                if set(query) != {'namespace','external_id'}:
                    raise DataError('需要 namespace 和 external_id')
                return 200,self.db.resolve_identity(**query)
            if path == '/api/roads':
                return 200, self.db.list_roads(**self._paging(query))
            if path == '/api/traffic/overview':
                return 200, self.db.overview(**self._paging(query))
            if path == '/api/map/features':
                overview = self.db.overview(**self._paging(query))
                features = []
                for item in overview['items']:
                    road = item['road']
                    try:
                        coords = [[float(c) for c in pair.split(',')] for pair in (road['polyline'] or '').split(';')]
                        if len(coords) < 2 or any(len(c) != 2 or not all(math.isfinite(v) for v in c) or not(-180 <= c[0] <= 180 and -90 <= c[1] <= 90) for c in coords):
                            raise ValueError('invalid geometry')
                    except ValueError:
                        coords = []
                    features.append({'type': 'Feature', 'id': road['road_id'],
                        'geometry': {'type': 'LineString', 'coordinates': coords} if coords else None,
                        'properties': {k:v for k,v in road.items() if k != 'polyline'} | {'observation': item['observation']}})
                return 200, {'type': 'FeatureCollection', 'features': features, 'total': overview['total'],
                             'offset': overview['offset'], 'limit': overview['limit'],
                             'coordinate_system': 'unverified', 'geometry_usage': 'verify_or_convert_before_WGS84_rendering'}
            parts = path.strip('/').split('/')
            if len(parts) in (3, 4) and parts[:2] == ['api', 'roads']:
                road_id = unquote(parts[2])
                if len(parts) == 3:
                    if query:
                        raise DataError('详情接口不接受查询参数')
                    return 200, self.db.detail(road_id)
                kind = parts[3]
                if kind in ('current','forecast'):
                    if query:
                        raise DataError('不支持的查询参数')
                    return 200, self.db.current(road_id) if kind == 'current' else self.db.forecast(road_id)
                if kind == 'history':
                    if set(query) - {'start','end','limit'} or not {'start','end'} <= set(query):
                        raise DataError('history需要start/end，可选limit')
                    return 200, self.db.history(road_id,query['start'],query['end'],int(query.get('limit',5000)))
        if method == 'POST':
            if path == '/api/tools/call':
                body = self._body(environ)
                if set(body) != {'name','arguments'} or not isinstance(body['name'], str):
                    raise DataError('需要 name 和 arguments')
                return 200, execute_tool(self.db, body['name'], body['arguments'])
            if path in ('/api/roads/register','/api/roads/complete','/api/identities/bind','/api/identities/bind-source','/api/forecasts/publish'):
                if not self._write_allowed(environ):
                    return 403, {'error': {'code':'write_forbidden','message':'需要写入凭证'}}
                body = self._body(environ)
                if path == '/api/roads/register':
                    return 200,self.db.register_road(body)
                if path == '/api/identities/bind':
                    return 200,self.db.bind_identity(body)
                if path == '/api/identities/bind-source':
                    return 200,self.db.bind_source_identity(body)
                if path == '/api/roads/complete':
                    if set(body) != {'road_id','fields'}:
                        raise DataError('需要 road_id 和 fields')
                    return 200,self.db.complete_road(body['road_id'],body['fields'])
                if set(body) != {'namespace','external_id','forecast'}:
                    raise DataError('需要 namespace/external_id/forecast')
                return 200,self.db.publish_mapped_forecast(body['namespace'],body['external_id'],body['forecast'])
            if path == '/api/ingest' or path.startswith('/api/forecasts/'):
                if not self._write_allowed(environ):
                    return 403, {'error': {'code':'write_forbidden','message':'写入接口需要配置 TRAFFIC_WRITE_TOKEN 并提供 Bearer token'}}
                body = self._body(environ)
                if path == '/api/ingest':
                    if not {'snapshot'} <= set(body) or set(body) - {'snapshot','source_key'}:
                        raise DataError('需要snapshot，可选source_key')
                    return 200, self.db.ingest_snapshot(body['snapshot'], body.get('source_key'))
                road_id = unquote(path.removeprefix('/api/forecasts/'))
                if not road_id or '/' in road_id:
                    raise DataError('无效道路ID')
                return 200, self.db.replace_forecast(road_id,body)
        return 404, {'error': {'code':'not_found','message':'接口不存在'}}

    def __call__(self, environ: dict, start_response: Any) -> list[bytes]:
        try:
            status, data = self.route(environ)
        except ConflictError as exc:
            status, data = 409, {'error': {'code':'conflict','message':str(exc)}}
        except KeyError:
            status, data = 404, {'error': {'code':'road_not_found','message':'道路区段不存在'}}
        except (DataError, ValueError, TypeError, OverflowError) as exc:
            status, data = 400, {'error': {'code':'invalid_request','message':str(exc)}}
        except Exception:
            LOG.exception('traffic request failed')
            status, data = 500, {'error': {'code':'internal_error','message':'服务异常，请稍后重试'}}
        encoded = json.dumps(data,ensure_ascii=False,allow_nan=False).encode('utf-8')
        headers = [('Content-Type','application/json; charset=utf-8'),('Content-Length',str(len(encoded))),
                   ('Cache-Control','no-store'),('X-Content-Type-Options','nosniff')]
        origin = environ.get('HTTP_ORIGIN')
        if origin in self.allowed_origins:
            headers.extend([('Access-Control-Allow-Origin',origin),('Vary','Origin'),
                ('Access-Control-Allow-Methods','GET, POST, OPTIONS'),
                ('Access-Control-Allow-Headers','Content-Type, Authorization')])
        labels = {200:'OK',400:'Bad Request',403:'Forbidden',404:'Not Found',409:'Conflict',500:'Internal Server Error'}
        start_response(f'{status} {labels[status]}', headers)
        return [encoded]


class LocalThreadedServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True


def main() -> None:
    parser = argparse.ArgumentParser(description='交通数据本地API，默认仅监听127.0.0.1')
    parser.add_argument('--db', default=str(DEFAULT_DB))
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--stale-seconds', type=int, default=900)
    args = parser.parse_args()
    db = TrafficDB(args.db, args.stale_seconds)
    if not db.path.is_file():
        parser.error('数据库不存在，请先运行 traffic_db.py init / import')
    db.initialize()
    app = TrafficAPI(db, os.environ.get('TRAFFIC_WRITE_TOKEN', ''))
    with make_server('127.0.0.1',args.port,app,server_class=LocalThreadedServer) as server:
        print(f'Traffic API: http://127.0.0.1:{args.port}/api/health', flush=True)
        server.serve_forever()


if __name__ == '__main__':
    main()
