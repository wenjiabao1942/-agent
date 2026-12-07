"""Offline deterministic contract/SQL/policy evaluation. Only disposable databases."""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from jsonschema import Draft202012Validator
from runtime import TrafficTools, iso, resolve_resource
from protocol_bridge import deepseek_tool_result,anthropic_tool_result

SID='r_'+'a'*24
OTHER='r_'+'b'*24
NOW=datetime(2026,12,1,9,tzinfo=timezone.utc)
CONTEXT='traffic_get_segment_context'
HISTORY='traffic_get_segment_history'
SEARCH='traffic_search_road_segments'
OVERVIEW='traffic_get_network_overview'


@contextlib.contextmanager
def connection(path):
    with contextlib.closing(sqlite3.connect(path)) as conn:
        with conn:
            yield conn


class OfflineEvaluation(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.db=Path(self.temp.name)/'traffic.sqlite3'
        with connection(self.db) as c:
            c.executescript('''
            CREATE TABLE roads(road_id TEXT PRIMARY KEY,name TEXT,direction TEXT);
            CREATE TABLE observations(road_id TEXT,queried_at TEXT,speed_kmh REAL,quality TEXT,snapshot_id INTEGER,source_row INTEGER);
            CREATE TABLE latest_forecasts(road_id TEXT,step INTEGER,horizon_minutes INTEGER,issued_at TEXT,data_cutoff_at TEXT,
             target_at TEXT,generated_at TEXT,model_version TEXT,speed_kmh REAL);
            ''')
            c.executemany('INSERT INTO roads VALUES(?,?,?)',[(SID,'Example Road','A to B'),(OTHER,'Example Road','B to A')])
            for i in range(12):
                c.execute('INSERT INTO observations VALUES(?,?,?,?,?,?)',
                          (SID,iso(NOW-timedelta(minutes=5*(11-i))),30,'present',i+1,0))
        self.mapping={SID:{'verified':True,'enabled':True,'model':{'status':'ready','window':6,
                      'v_free_kmh':40,'model_version':'test-v1','model_quality':'experimental_minimal_samples',
                      'warnings':['test fixture: not a validated real model']}}}
        self.tools=TrafficTools(self.db,self.mapping,clock=lambda:NOW)

    def tearDown(self):
        self.temp.cleanup()

    def call(self,name=CONTEXT,args=None):
        return self.tools.execute(name,{'segment_id':SID} if args is None else args)

    def cut_tail(self,n):
        with connection(self.db) as c:
            c.execute('DELETE FROM observations WHERE queried_at>?',(iso(NOW-timedelta(minutes=5*n)),))

    def publish(self,origin=NOW):
        with connection(self.db) as c:
            c.execute('DELETE FROM latest_forecasts')
            for i in range(1,7):
                c.execute('INSERT INTO latest_forecasts VALUES(?,?,?,?,?,?,?,?,?)',
                          (SID,i,5*i,iso(origin),iso(origin),iso(origin+timedelta(minutes=5*i)),iso(origin),'test-v1',32+i))

    def test_01_all_four_response_contracts(self):
        for name,args in [(SEARCH,{'road_name':'Example'}),(CONTEXT,{'segment_id':SID}),
                          (HISTORY,{'segment_id':SID,'start_time':iso(NOW-timedelta(hours=1)),'end_time':iso(NOW)}),
                          (OVERVIEW,{})]:
            with self.subTest(tool=name):self.assertEqual(self.call(name,args)['status'],'ok')

    def test_02_reject_extra_fields(self):
        self.assertEqual(self.call(args={'segment_id':SID,'url':'http://invalid'})['error']['code'],'INVALID_ARGUMENT')

    def test_03_reject_bool_integer(self):
        self.assertEqual(self.call(SEARCH,{'road_name':'Example','page_size':True})['status'],'error')

    def test_04_time_must_have_timezone(self):
        self.assertEqual(self.call(HISTORY,{'segment_id':SID,'start_time':'2026-12-01T08:00:00','end_time':iso(NOW)})['status'],'error')

    def test_05_reverse_and_overlong_ranges(self):
        for start,end in [(NOW,NOW-timedelta(minutes=1)),(NOW-timedelta(days=32),NOW)]:
            with self.subTest(start=start):
                self.assertEqual(self.call(HISTORY,{'segment_id':SID,'start_time':iso(start),'end_time':iso(end)})['status'],'error')

    def test_06_future_query_end(self):
        self.assertEqual(self.call(HISTORY,{'segment_id':SID,'start_time':iso(NOW),'end_time':iso(NOW+timedelta(hours=1))})['status'],'error')

    def test_07_defaults_applied(self):
        self.assertEqual(self.call()['data']['view'],'analysis')

    def test_08_missing_one_or_two_steps(self):
        for n in (1,2):
            self.cut_tail(n)
            h=self.call()['data']['health']
            self.assertTrue(h['input_ready']);self.assertEqual(h['missing_steps'],n)
            self.assertEqual(h['state'],'delayed');self.assertFalse(h['can_give_departure_advice'])
            self.assertIsNone(self.call()['data']['current']['speed_kmh'])

    def test_09_third_missing_step_blocks_all_current_answers(self):
        self.cut_tail(3)
        data=self.call()['data'];h=data['health']
        self.assertEqual(h['state'],'unreliable');self.assertFalse(h['input_ready'])
        self.assertFalse(h['can_answer_current']);self.assertFalse(h['can_show_forecast'])
        self.assertIsNone(data['current']['speed_kmh']);self.assertIsNone(data['history'])

    def test_10_recovery_with_old_gap_still_blocks(self):
        with connection(self.db) as c:
            for ago in (10,15,20):c.execute('DELETE FROM observations WHERE queried_at=?',(iso(NOW-timedelta(minutes=ago)),))
        self.assertEqual(self.call()['data']['health']['reason'],'input_window_incomplete')

    def test_11_recovery_when_window_is_good(self):
        with connection(self.db) as c:c.execute('DELETE FROM observations WHERE queried_at<?',(iso(NOW-timedelta(minutes=35)),))
        self.assertEqual(self.call()['data']['health']['state'],'normal')

    def test_12_zero_is_not_missing(self):
        with connection(self.db) as c:c.execute('UPDATE observations SET speed_kmh=0 WHERE queried_at=?',(iso(NOW),))
        self.assertEqual(self.call()['data']['current']['speed_kmh'],0)
        self.assertTrue(self.call()['data']['health']['input_ready'])

    def test_13_null_and_missing_row_same_policy(self):
        with connection(self.db) as c:c.execute("UPDATE observations SET speed_kmh=NULL,quality='missing_speed' WHERE queried_at>=?",(iso(NOW-timedelta(minutes=10)),))
        self.assertEqual(self.call()['data']['health']['state'],'unreliable')

    def test_14_future_observation_rejected(self):
        with connection(self.db) as c:c.execute('UPDATE observations SET queried_at=? WHERE queried_at=?',(iso(NOW+timedelta(minutes=5)),iso(NOW)))
        self.assertEqual(self.call()['data']['health']['reason'],'future_timestamp')

    def test_15_six_predictions_and_experimental_warning(self):
        self.publish();result=self.call();f=result['data']['forecast']
        self.assertEqual(f['availability'],'available');self.assertEqual(len(f['points']),6)
        self.assertFalse(result['data']['health']['can_give_departure_advice'])
        self.assertTrue(any('试验' in w for w in result['warnings']))

    def test_16_old_prediction_is_not_new(self):
        self.publish(NOW-timedelta(minutes=5))
        self.assertEqual(self.call()['data']['forecast']['availability'],'stale')

    def test_17_unknown_mapping_not_guessed(self):
        self.tools.mappings={}
        self.assertEqual(self.call()['data']['forecast']['availability'],'mapping_unverified')

    def test_18_no_forecast_is_successful_query(self):
        self.assertEqual(self.call()['data']['forecast']['availability'],'no_forecast')
        self.assertEqual(self.call()['status'],'ok')

    def test_19_multiple_roads_search_without_auto_selection(self):
        data=self.call(SEARCH,{'road_name':'Example'})['data']
        self.assertEqual(len(data['items']),2);self.assertNotIn('selected_segment_id',data)

    def test_20_name_direction_AND_and_paging(self):
        data=self.call(SEARCH,{'road_name':'Example','direction_hint':'A to B'})['data']
        self.assertEqual(data['total_matching'],1)
        data=self.call(SEARCH,{'road_name':'Example','page_size':1})['data']
        self.assertTrue(data['has_more']);self.assertEqual(data['next_offset'],1)

    def test_21_literal_search_injection(self):
        self.assertEqual(self.call(SEARCH,{'road_name':"' OR 1=1 --"})['data']['total_matching'],0)

    def test_22_return_schema_rejects_extra_fields(self):
        result=self.call();result['invented_speed']=99
        self.assertFalse(Draft202012Validator(self.tools.output_schema).is_valid(result))

    def test_23_unknown_tool_and_unknown_road(self):
        self.assertEqual(self.call('execute_sql',{})['error']['code'],'TOOL_NOT_ALLOWED')
        self.assertEqual(self.call(args={'segment_id':'r_'+'c'*24})['error']['code'],'ROAD_NOT_FOUND')

    def test_24_move_folder_and_unrelated_cwd(self):
        saved=Path.cwd()
        try:
            os.chdir(Path(self.temp.name).parent)
            for dirname in ('deployment_A','deployment_B'):
                root=Path(self.temp.name)/dirname;root.mkdir()
                self.assertTrue(resolve_resource(root,'SQL数据库/traffic.sqlite3').is_absolute())
                self.assertEqual(resolve_resource(root,'SQL数据库/traffic.sqlite3').parent.parent,root)
        finally:os.chdir(saved)

    def test_25_missing_database_does_not_create_file(self):
        absent=Path(self.temp.name)/'absent.db'
        with self.assertRaises(FileNotFoundError):TrafficTools(absent)
        self.assertFalse(absent.exists())

    def test_26_history_truncation_and_half_open_range(self):
        data=self.call(HISTORY,{'segment_id':SID,'start_time':iso(NOW-timedelta(hours=1)),
                               'end_time':iso(NOW),'max_points':2})['data']
        self.assertEqual(data['returned_count'],2);self.assertTrue(data['truncated'])
        self.assertLess(data['items'][-1]['queried_at'],iso(NOW))

    def test_27_database_unchanged(self):
        before=hashlib.sha256(self.db.read_bytes()).hexdigest()
        self.call();self.call(SEARCH,{'road_name':'Example'})
        self.assertEqual(before,hashlib.sha256(self.db.read_bytes()).hexdigest())

    def test_28_protocol_pairing_and_malformed_arguments(self):
        call={'id':'call-test','function':{'name':SEARCH,'arguments':json.dumps({'road_name':'Example'})}}
        response=deepseek_tool_result(self.tools,call)
        self.assertEqual(response['tool_call_id'],'call-test')
        self.assertEqual(json.loads(response['content'])['status'],'ok')
        for raw in ('{','[]','{"road_name":"Example","page_size":NaN}','{"road_name":"Example","road_name":"Other"}'):
            call['function']['arguments']=raw
            self.assertEqual(json.loads(deepseek_tool_result(self.tools,call)['content'])['status'],'error')
        response=anthropic_tool_result(self.tools,{'id':'toolu-test','name':SEARCH,'input':{}})
        self.assertTrue(response['is_error']);self.assertEqual(response['tool_use_id'],'toolu-test')


def main():
    if hasattr(sys.stdout,'reconfigure'):sys.stdout.reconfigure(encoding='utf-8')
    parser=argparse.ArgumentParser();parser.add_argument('--report',type=Path)
    args=parser.parse_args()
    stream=io.StringIO()
    result=unittest.TextTestRunner(stream=stream,verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(OfflineEvaluation))
    report={'scope':'offline tools, temporary SQLite fixtures; no model accuracy or LLM behavior evaluation',
            'tests_run':result.testsRun,'failures':len(result.failures),'errors':len(result.errors),'passed':result.wasSuccessful(),
            'details':stream.getvalue(),'deepseek_called':False,'user_database_written':False}
    if args.report:args.report.resolve().write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(stream.getvalue())
    raise SystemExit(0 if result.wasSuccessful() else 1)


if __name__=='__main__':main()
