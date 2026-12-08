"""Tests for source migration and SQL ingestion; temporary files only."""
import importlib.util
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
SQL=ROOT/'后端/SQL数据库'
spec=importlib.util.spec_from_file_location('traffic_storage_for_checks',SQL/'traffic_db.py')
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)

class StorageChecks(unittest.TestCase):
    def test_version_one_upgrade_preserves_id_and_observation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'old.sqlite3'
            schema=(SQL/'schema.sql').read_text(encoding='utf-8').replace('    registered_at TEXT NOT NULL,\n','')
            with closing(sqlite3.connect(path)) as c:
                c.executescript(schema)
                c.execute('INSERT INTO roads VALUES(?,?,?,?,?,?,?,?,?)',('old-road','r','Test','north','1','1,1;2,2','unverified','2026-01-01','2026-01-01'))
                c.execute('INSERT INTO source_snapshots(snapshot_id,source_key,content_sha256,queried_at,imported_at,region,evaluation_json,road_count,raw_gzip) VALUES(?,?,?,?,?,?,?,?,?)', (1,'fixture','hash','2026-01-01T00:00:00+00:00','2026-01-01T00:00:00+00:00','r','{}',1,b'fixture'))
                c.execute('INSERT INTO observations VALUES(?,?,?,?,?,?,?,?)',(1,0,'old-road','2026-01-01T00:00:00+00:00',10,'2',None,'present'))
                c.execute('PRAGMA user_version=1');c.commit()
            db=module.TrafficDB(path);db.initialize();db.initialize()
            with closing(sqlite3.connect(path)) as c:
                self.assertEqual(c.execute('select road_id from roads').fetchone()[0],'old-road')
                self.assertTrue(c.execute('select registered_at from roads').fetchone()[0])
                self.assertEqual(c.execute('pragma user_version').fetchone()[0],2)
                self.assertEqual(c.execute('select road_id,speed_kmh from observations').fetchone(),('old-road',10))
                self.assertEqual(c.execute('pragma foreign_key_check').fetchall(),[])

    def test_bad_rectangle_rejected_without_partial_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=module.TrafficDB(Path(tmp)/'test.sqlite3');db.initialize()
            payload={'query_time':'2026-12-03T08:30:00+08:00','region':'test','rectangle':{},'response':{'status':'1'}}
            with self.assertRaises(module.DataError):db.ingest_snapshot(payload)
            self.assertEqual(db.stats()['source_snapshots'],0)

    def test_nonfinite_geometry_returns_null_not_server_failure(self):
        sys.path.insert(0,str(SQL))
        import api_server
        with tempfile.TemporaryDirectory() as tmp:
            db=api_server.TrafficDB(Path(tmp)/'map.sqlite3');db.initialize()
            db.register_road({'region':'fixture','name':'Test','direction':'N','polyline':'NaN,31;121,32'})
            statuses=[]
            body=b''.join(api_server.TrafficAPI(db)({'REQUEST_METHOD':'GET','PATH_INFO':'/api/map/features','QUERY_STRING':''},lambda status,headers:statuses.append(status)))
            self.assertTrue(statuses[0].startswith('200'))
            self.assertIsNone(json.loads(body)['features'][0]['geometry'])

if __name__=='__main__':unittest.main()
