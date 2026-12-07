"""Allowlisted, read-only tools for the future DeepSeek coordinator."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from traffic_db import DataError, TrafficDB

TOOLS = json.loads((Path(__file__).parent / 'tools.json').read_text(encoding='utf-8'))


def execute_tool(db: TrafficDB, name: str, arguments: dict[str, Any]) -> dict:
    definitions = {t['function']['name']: t['function']['parameters'] for t in TOOLS}
    if name not in definitions or not isinstance(arguments, dict):
        raise DataError('未知工具或 arguments 不是对象')
    schema = definitions[name]
    properties = schema['properties']
    if set(arguments) - set(properties) or set(schema.get('required', [])) - set(arguments):
        raise DataError('工具参数缺失或含有未声明字段')
    for key, value in arguments.items():
        spec = properties[key]
        if spec['type'] == 'string' and (not isinstance(value, str) or len(value) > spec.get('maxLength', 200)):
            raise DataError(f'{key} 字符串无效')
        if spec['type'] == 'integer':
            if type(value) is not int or not spec.get('minimum', 0) <= value <= spec.get('maximum', 10000):
                raise DataError(f'{key} 整数超出范围')
    if name == 'resolve_road_identity':
        return db.resolve_identity(**arguments)
    if name == 'resolve_road':
        return db.list_roads(query=arguments['query'], limit=arguments.get('limit', 30), offset=arguments.get('offset', 0))
    if name == 'get_current_traffic':
        return db.current(arguments['road_id'])
    if name == 'get_traffic_history':
        return db.history(**arguments)
    if name == 'get_traffic_forecast':
        return db.forecast(arguments['road_id'])
    return db.overview(**arguments)
