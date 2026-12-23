import io
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import datetime,timedelta,timezone
from pathlib import Path

_home=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(_home/"源代码与说明" if (_home/"源代码与说明").is_dir() else _home))
from driver import Driver,App,iso
UTC=timezone.utc
AT=datetime(2026,12,3,6,30,30,tzinfo=UTC)
RID='r_test'

class DriverChecks(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        models=self.root/'后端/交通预测程序/交通预测程序/models';run=models/'runs'/'test';run.mkdir(parents=True)
        (models/'active.json').write_text('{"run_id":"test"}')
        (run/'registry.json').write_text(json.dumps({'run_id':'test','roads':[{'road_id':'model_test','road_name':'Test Road','direction':'A to B','status':'ready','window':6,'v_free_kmh':40,'model_quality':'held_out_evaluated'}]}))
        self.db=self.root/'traffic.sqlite3'
        with closing(sqlite3.connect(self.db)) as c:
            c.executescript('''CREATE TABLE roads(road_id TEXT PRIMARY KEY,name TEXT,direction TEXT,coordinate_system TEXT,polyline TEXT);
            CREATE TABLE observations(road_id TEXT,queried_at TEXT,speed_kmh REAL,quality TEXT,snapshot_id INTEGER,source_row INTEGER);
            CREATE TABLE latest_forecasts(road_id TEXT,step INTEGER,horizon_minutes INTEGER,issued_at TEXT,data_cutoff_at TEXT,target_at TEXT,generated_at TEXT,model_version TEXT,speed_kmh REAL,lower_kmh REAL,upper_kmh REAL,PRIMARY KEY(road_id,step));''')
            c.execute('INSERT INTO roads VALUES(?,?,?,?,?)',(RID,'Test Road','A to B','unverified','121,31;122,32'))
            for i in range(12):c.execute('INSERT INTO observations VALUES(?,?,?,?,?,?)',(RID,iso(AT-timedelta(minutes=5*i)),30,'present',12-i,0))
            c.commit()
        self.driver=Driver(self.root,self.db);self.driver.initialize()

    def tearDown(self):
        self.driver.close()
        self.temp.cleanup()

    def prediction(self,at=AT):
        origin=at.replace(second=0,microsecond=0)
        return {'predictions':[{'step':i,'target_time':iso(origin+timedelta(minutes=5*i)),'r':.8} for i in range(1,7)],
                'forecast_origin':iso(origin),'last_snapshot_at':iso(at),'as_of':iso(at),'generated_at':iso(datetime.now(UTC)),
                'v_free_kmh':40,'model_version':'test','model_quality':'held_out_evaluated','model_warnings':[],
                'quality':{'status':'complete','imputed_steps':0}}

    def test_seconds_cutoff_and_six_step_publication(self):
        self.assertTrue(self.driver.publish(RID,self.prediction(),'replay'))
        d=self.driver.detail(RID,'replay',iso(AT))
        self.assertEqual(d['forecast_state'],'available');self.assertEqual(len(d['forecast']),6)
        self.assertEqual(d['forecast'][0]['speed'],32);self.assertIsNone(d['forecast'][0]['low'])

    def test_missing_one_two_three_and_recovery_gap(self):
        self.driver.publish(RID,self.prediction(),'replay')
        for n in (1,2):
            d=self.driver.detail(RID,'replay',iso(AT+timedelta(minutes=5*n)))
            self.assertNotEqual(d['data_state'],'unreliable');self.assertIsNone(d['speed'])
        d=self.driver.detail(RID,'replay',iso(AT+timedelta(minutes=15)))
        self.assertEqual(d['data_state'],'unreliable');self.assertEqual(d['forecast'],[])
        with self.driver.connect(True) as c:
            c.execute('INSERT INTO observations VALUES(?,?,?,?,?,?)',(RID,iso(AT+timedelta(minutes=20)),31,'present',20,0))
        self.assertEqual(self.driver.detail(RID,'replay',iso(AT+timedelta(minutes=20)))['data_state'],'unreliable')

    def test_no_fake_geometry_or_metrics(self):
        d=self.driver.detail(RID,'replay',iso(AT));self.assertIsNone(d['geometry']);self.assertIsNone(d['tti']);self.assertIsNone(d['duration'])

    def test_latest_observation_survives_incomplete_prediction_window(self):
        with self.driver.connect(True) as c:
            c.execute('DELETE FROM observations WHERE road_id=? AND queried_at<?', (RID,iso(AT)))
        d=self.driver.detail(RID,'replay',iso(AT+timedelta(minutes=5)))
        self.assertEqual(d['latest_observed_speed'],30)
        self.assertEqual(d['observed_at'],iso(AT))
        self.assertIsNone(d['speed'])
        self.assertEqual(d['data_state'],'unreliable')
        self.assertEqual(d['forecast'],[])

    def test_latest_observation_is_not_forward_filled_or_fabricated(self):
        d=self.driver.detail(RID,'replay',iso(AT+timedelta(minutes=20)))
        self.assertEqual(d['latest_observed_speed'],30)
        self.assertIsNone(d['speed'])
        with self.driver.connect(True) as c:
            c.execute('DELETE FROM observations')
        d=self.driver.detail(RID,'replay',iso(AT))
        self.assertIsNone(d['latest_observed_speed'])

    def test_failed_metadata_insert_rolls_back_six_rows(self):
        self.driver.publish(RID,self.prediction(),'replay')
        with self.driver.connect(True) as c:
            c.execute("CREATE TRIGGER fail_meta BEFORE INSERT ON driver_replay_meta BEGIN SELECT RAISE(ABORT,'failure'); END")
        with self.assertRaises(sqlite3.IntegrityError):self.driver.publish(RID,self.prediction(AT+timedelta(minutes=5)),'replay')
        with self.driver.connect() as c:
            rows=list(c.execute('SELECT issued_at FROM driver_replay_forecasts'));self.assertEqual(len(rows),6)
            self.assertTrue(all(r[0]==iso(AT.replace(second=0)) for r in rows))

    def test_older_task_cannot_overwrite(self):
        self.driver.publish(RID,self.prediction(),'replay')
        self.assertFalse(self.driver.publish(RID,self.prediction(AT-timedelta(minutes=5)),'replay'))

    def test_older_input_same_origin_cannot_overwrite(self):
        self.driver.publish(RID,self.prediction(),'replay')
        older=self.prediction();older['last_snapshot_at']=iso(AT-timedelta(seconds=20))
        self.assertFalse(self.driver.publish(RID,older,'replay'))

    def test_ambiguous_identity_is_not_inferred(self):
        self.driver.pairs[('Test Road','A to B')]=2
        self.assertEqual(self.driver.model(self.driver.roads[0])[1],'ambiguous_identity')

    def test_http_read_contracts_and_write_disabled(self):
        app=App(self.driver)
        for path,method,query,expected in [('/api/bootstrap','GET','',200),('/api/roads','GET','',200),
            ('/api/roads/'+RID,'GET','mode=replay&at='+iso(AT).replace('+','%2B'),200),
            ('/api/roads/'+RID,'GET','mode=wrong',400),('/api/agent/chat','POST','',400),('/api/agent/chat','GET','',405)]:
            output=[];body=b''.join(app({'REQUEST_METHOD':method,'PATH_INFO':path,'QUERY_STRING':query,'wsgi.input':io.BytesIO()},lambda s,h:output.append(s)))
            self.assertEqual(int(output[0].split()[0]),expected);json.loads(body)

    def test_invalid_forecast_never_deletes_old(self):
        self.driver.publish(RID,self.prediction(),'replay');bad=self.prediction();bad['predictions'].pop()
        with self.assertRaises(ValueError):self.driver.publish(RID,bad,'replay')
        self.assertEqual(len(self.driver.detail(RID,'replay',iso(AT))['forecast']),6)


    def test_empty_database_bootstrap_is_valid(self):
        with self.driver.connect(True) as c:
            c.execute('DELETE FROM observations')
        boot = self.driver.boot()
        self.assertEqual(boot['observation_count'], 0)
        self.assertIsNone(boot['replay_at'])
        with self.assertRaises(ValueError): self.driver.detail(RID, 'replay')

    def test_new_road_appears_without_restart(self):
        with self.driver.connect(True) as c:
            c.execute('INSERT INTO roads VALUES(?,?,?,?,?)', ('new_road','New Road','North','unverified',None))
        listing = self.driver.listing()
        self.assertEqual(listing['total'], 2)
        self.assertIn('new_road', self.driver.road_by_id)

    def test_new_ambiguity_is_detected_on_refresh(self):
        with self.driver.connect(True) as c:
            c.execute('INSERT INTO roads VALUES(?,?,?,?,?)', ('another','Test Road','A to B','unverified',None))
        self.assertTrue(all(r['model_state'] == 'ambiguous_identity' for r in self.driver.listing()['items']))

    def test_replay_never_overwrites_live(self):
        self.driver.publish(RID, self.prediction(), 'live')
        self.driver.publish(RID, self.prediction(AT-timedelta(minutes=5)), 'replay')
        with self.driver.connect() as c:
            live, live_meta = self.driver.read_publication(c, RID, 'live')
            replay, _ = self.driver.read_publication(c, RID, 'replay')
        self.assertEqual(len(live), 6); self.assertEqual(len(replay), 6)
        self.assertEqual(live[0]['issued_at'], iso(AT.replace(second=0)))
        self.assertEqual(json.loads(live_meta['payload_json'])['forecast_origin'], iso(AT.replace(second=0)))

    def test_legacy_replay_is_migrated_without_losing_rows(self):
        self.driver.publish(RID, self.prediction(), 'live')
        with self.driver.connect(True) as c:
            c.execute("UPDATE driver_forecast_meta SET mode='replay'")
        self.driver.initialize(); self.driver.initialize()
        with self.driver.connect() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM latest_forecasts').fetchone()[0], 0)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM driver_replay_forecasts').fetchone()[0], 6)
        self.assertEqual(self.driver.detail(RID,'replay',iso(AT))['forecast_state'],'available')

    def test_corrupted_prediction_batch_is_not_rendered(self):
        self.driver.publish(RID, self.prediction(), 'replay')
        with self.driver.connect(True) as c:
            c.execute('UPDATE driver_replay_forecasts SET speed_kmh=99 WHERE step=3')
        d=self.driver.detail(RID,'replay',iso(AT))
        self.assertEqual(d['forecast_state'],'invalid_batch'); self.assertEqual(d['forecast'],[])

    def test_future_record_is_not_hidden_in_live_view(self):
        with self.driver.connect(True) as c:
            c.execute('INSERT INTO observations VALUES(?,?,?,?,?,?)', (RID,iso(datetime.now(UTC)+timedelta(days=1)),40,'present',99,0))
        d=self.driver.detail(RID,'live')
        self.assertEqual(d['forecast_state'],'future_timestamp'); self.assertIsNone(d['speed'])

    def test_same_timestamp_new_batch_triggers_watch(self):
        from unittest.mock import patch
        from driver import watch
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None): return AT
        outer=self
        class Stop:
            count=0
            def is_set(self): return self.count >= 2
            def wait(self, seconds):
                if self.count == 0:
                    with outer.driver.connect(True) as c:
                        c.execute('INSERT INTO observations VALUES(?,?,?,?,?,?)',(RID,iso(AT),31,'present',99,0))
                self.count += 1
        with patch('driver.datetime',Clock), patch.object(self.driver,'compute',return_value=(None,'test')) as compute:
            watch(self.driver,Stop())
        self.assertEqual(compute.call_count,2)

    def test_listing_uses_one_select_statement(self):
        from contextlib import contextmanager
        original=self.driver.connect;queries=[]
        @contextmanager
        def traced(write=False):
            with original(write) as c:
                c.set_trace_callback(queries.append)
                yield c
        self.driver.connect=traced
        self.driver.listing()
        self.assertEqual(len([q for q in queries if q.lstrip().upper().startswith('SELECT')]),1)

    def test_map_geometry_listing_and_detail_share_identity(self):
        with self.driver.connect(True) as c:
            c.execute("UPDATE roads SET coordinate_system='GCJ-02' WHERE road_id=?",(RID,))
        listing=self.driver.listing()['items'][0]
        detail=self.driver.detail(RID,'replay',iso(AT))
        self.assertEqual(listing['id'],detail['id'])
        self.assertEqual(listing['geometry'],detail['geometry'])
        self.assertIsNotNone(listing['geometry'])
        with self.driver.connect() as c:
            self.assertEqual(c.execute('SELECT polyline FROM roads WHERE road_id=?',(RID,)).fetchone()[0],'121,31;122,32')

    def test_history_link_uses_segment_publication_not_global_replay(self):
        self.driver.publish(RID,self.prediction(),'replay')
        with self.driver.connect(True) as c:
            c.execute('INSERT OR REPLACE INTO driver_state VALUES(?,?)',('replay_at',iso(AT+timedelta(hours=2))))
        live=self.driver.detail(RID,'live')
        self.assertEqual(live['historical_at'],iso(AT))
        historic=self.driver.detail(RID,'replay',live['historical_at'])
        self.assertEqual(historic['forecast_state'],'available')
        self.assertEqual(historic['speed'],30)

    def test_history_link_without_prediction_uses_latest_observation(self):
        live=self.driver.detail(RID,'live')
        self.assertEqual(live['historical_at'],iso(AT))
        historic=self.driver.detail(RID,'replay',live['historical_at'])
        self.assertEqual(historic['speed'],30)
        self.assertEqual(historic['forecast'],[])

    def test_auto_fallback_and_recovery_without_publishing(self):
        def predict(road, at, rows):
            self.assertTrue(all(datetime.fromisoformat(r['queried_at']) <= at for r in rows))
            return self.prediction(at), None
        self.driver.compute = predict
        now = datetime.now(UTC) - timedelta(seconds=1)
        with self.driver.connect(True) as c:
            c.execute('INSERT INTO observations VALUES(?,?,?,?,?,?)',(RID,iso(now),42,'present',30,0))
        old = self.driver.detail(RID,'auto')
        self.assertEqual((old['mode'],old['observed_at'],old['speed']),('replay',iso(AT),30))
        self.assertEqual(len(old['forecast']),6)
        with self.driver.connect(True) as c:
            for i in range(1,6):
                c.execute('INSERT INTO observations VALUES(?,?,?,?,?,?)',
                          (RID,iso(now-timedelta(minutes=i*5)),41,'present',30-i,0))
        live = self.driver.detail(RID,'auto')
        self.assertEqual((live['mode'],live['speed'],len(live['forecast'])),('live',42,6))
        with self.driver.connect() as c:
            for table in ('latest_forecasts','driver_replay_forecasts'):
                self.assertEqual(c.execute('SELECT COUNT(*) FROM '+table).fetchone()[0],0)

    def test_auto_archive_only_exact_identity(self):
        with self.driver.connect(True) as c:
            c.execute('DELETE FROM observations')
        directory = self.root/'traffic_training_data'
        directory.mkdir()
        archive = directory/'traffic_observations.csv'
        rows = ['road_name,direction,timestamp,speed_kmh']
        rows.extend(f'Test Road,A to B,{iso(AT-timedelta(minutes=i*5))},29' for i in range(6))
        rows.append(f'Test Road,B to A,{iso(AT)},99')
        archive.write_text(chr(10).join(rows), encoding='utf8')
        self.driver.compute = lambda road,at,rows: (self.prediction(at),None)
        result = self.driver.detail(RID,'auto')
        self.assertEqual((result['observation_source'],result['speed']),('archive',29))
        self.assertEqual(len(result['forecast']),6)
        self.assertEqual(self.driver.detail(RID,'live')['forecast'],[])

    def test_auto_window_never_bridges_three_missing_slots(self):
        from display_selection import latest_window
        rows = [(AT-timedelta(minutes=5*i),30) for i in (0,1,5,6,7,8,9,10)]
        self.assertEqual(latest_window(rows,6,AT)[-1],rows[2])
        self.assertFalse(latest_window(rows[:5],6,AT))
        self.assertEqual(latest_window(rows,1,AT)[-1],rows[0])

if __name__=='__main__':unittest.main()
