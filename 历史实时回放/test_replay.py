"""Temporary databases and JSON only; no live waiting or production writes."""
import importlib.util
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

spec=importlib.util.spec_from_file_location('replay_json',Path(__file__).with_name('replay_json.py'))
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.folder=Path(self.tmp.name)
        self.db=self.folder/'test.sqlite3';self.source=self.folder/'json';self.source.mkdir()
        repo=module.open_repository(module.ROOT,self.db);repo.initialize()
        self.payload={'query_time':'2026-01-01T00:00:00+08:00','region':'fixture','response':{'status':'1','trafficinfo':{'roads':[
            {'name':'测试路','direction':'N','polyline':'121,31;121.01,31.01','speed':'30'}]}}}
        (self.source/'z-first.json').write_text(json.dumps(self.payload),encoding='utf-8')
        later=dict(self.payload,query_time='2026-01-01T00:05:00+08:00')
        (self.source/'a-later.json').write_text(json.dumps(later),encoding='utf-8')

    def tearDown(self):self.tmp.cleanup()

    def scalar(self,sql):
        with closing(sqlite3.connect(self.db)) as c:return c.execute(sql).fetchone()[0]

    def test_one_snapshot_arrival_and_source_unchanged(self):
        original=(self.source/'z-first.json').read_bytes()
        player=module.Replay(module.ROOT,self.db,self.source)
        first=player.next_snapshot('2026-12-08T10:00:00+00:00')
        self.assertEqual(first['source'],'z-first.json')
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM source_snapshots'),1)
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM observations'),1)
        self.assertEqual(self.scalar('SELECT speed_kmh FROM observations'),30)
        self.assertEqual(self.scalar('SELECT queried_at FROM observations'),'2026-12-08T10:00:00.000000+00:00')
        self.assertEqual((self.source/'z-first.json').read_bytes(),original)
        restarted=module.Replay(module.ROOT,self.db,self.source)
        self.assertEqual(restarted.next_snapshot('2026-12-08T10:05:00Z')['source'],'a-later.json')
        self.assertIsNone(restarted.next_snapshot())

    def test_crash_after_ingestion_before_checkpoint_does_not_duplicate(self):
        player=module.Replay(module.ROOT,self.db,self.source)
        player.next_snapshot('2026-12-08T10:00:00Z')
        with closing(sqlite3.connect(self.db)) as c:
            c.execute('UPDATE json_replay_state SET next_index=0');c.commit()
        restarted=module.Replay(module.ROOT,self.db,self.source)
        self.assertEqual(restarted.next_snapshot('2026-12-08T10:10:00Z')['status'],'recovered')
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM observations'),1)
        self.assertEqual(self.scalar('SELECT queried_at FROM observations'),'2026-12-08T10:00:00.000000+00:00')

    def test_reset_backup_and_constraints_restored(self):
        module.Replay(module.ROOT,self.db,self.source).next_snapshot('2026-12-08T10:00:00Z')
        backup=module.reset_database(self.db,self.folder/'backups')
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM observations'),0)
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM roads'),0)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM sqlite_master WHERE type='trigger' AND name='identity_no_delete'"),1)
        with closing(sqlite3.connect(backup)) as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM observations').fetchone()[0],1)
            self.assertEqual(c.execute('PRAGMA integrity_check').fetchone()[0],'ok')
        player=module.Replay(module.ROOT,self.db,self.source)
        player.next_snapshot('2026-12-08T11:00:00Z')
        with closing(sqlite3.connect(self.db)) as c:
            with self.assertRaises(sqlite3.IntegrityError):c.execute('DELETE FROM road_identities')

    def test_non_replay_data_and_changed_sources_are_rejected(self):
        module.open_repository(module.ROOT,self.db).ingest_snapshot(self.payload)
        with self.assertRaises(RuntimeError):module.Replay(module.ROOT,self.db,self.source)
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM observations'),1)
        module.reset_database(self.db,self.folder/'backups')
        module.Replay(module.ROOT,self.db,self.source)
        (self.source/'z-first.json').write_text(json.dumps(dict(self.payload,region='changed')),encoding='utf-8')
        with self.assertRaises(RuntimeError):module.Replay(module.ROOT,self.db,self.source)

    def test_five_minute_interval_and_wait_on_resume(self):
        self.assertEqual(module.INTERVAL_SECONDS,300)
        player=module.Replay(module.ROOT,self.db,self.source)
        self.assertEqual(player.seconds_until_next(),0)
        player.next_snapshot()
        self.assertGreater(player.seconds_until_next(),295)


if __name__=='__main__':unittest.main()
