import csv
import io
import json
import math
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.history import HistoryRecorder, HistoryStore, iso, observation
from app.server import ViewerServer

BASE = 1700000000


def row(ts, count, source='live'):
    return (ts, iso(ts), count, float(count) if count is not None else None,
            90.0 if count is not None else None, 'ok' if count is not None else 'offline', source)


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'history.sqlite3'
        self.store = HistoryStore(self.path)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_committed_data_survives_reopen_without_retention_loss(self):
        self.store.append(row(BASE, 0))
        self.store.append(row(BASE + 1, None))
        self.store.close()
        self.store = HistoryStore(self.path)
        result = self.store.query(BASE, BASE + 4)
        self.assertEqual(result['summary']['valid_seconds'], 1)
        self.assertEqual(result['summary']['mean'], 0)
        self.assertEqual(result['summary']['unknown_seconds'], 3)
        self.assertEqual(result['points'][0]['mean'], 0)
        self.assertIsNone(result['points'][1]['mean'])
        self.assertIsNone(result['points'][2]['mean'])
        self.assertEqual(self.store.db.execute('PRAGMA journal_mode').fetchone()[0], 'delete')
        self.assertEqual(self.store.db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')

    def test_one_writer_and_duplicate_seconds_are_rejected(self):
        with self.assertRaises(BlockingIOError):
            HistoryStore(self.path)
        self.assertTrue(self.store.append(row(BASE, 2)))
        self.assertFalse(self.store.append(row(BASE, 5)))
        self.assertEqual(self.store.meta()['sample_count'], 1)
        self.assertEqual(self.store.query(BASE, BASE + 1)['summary']['mean'], 2)

    def test_live_overrides_import_and_rebuilds_every_aggregate(self):
        self.store.append(row(BASE, 7, 'monitor'))
        self.store.append(row(BASE + 1, 4, 'monitor'))
        self.store.append(row(BASE, 0))
        self.store.append(row(BASE + 1, None))
        result = self.store.query(BASE - 100, BASE + 86401, 50)
        self.assertEqual(result['summary']['mean'], 0)
        self.assertEqual(result['summary']['min'], 0)
        self.assertEqual(result['summary']['max'], 0)
        self.assertEqual(result['summary']['occupied_seconds'], 0)
        self.assertEqual(result['distribution'], [{'count': 0, 'seconds': 1}])
        self.assertEqual(result['meta']['sample_count'], 2)
        self.assertEqual(result['meta']['valid_count'], 1)

    def test_rollups_and_partial_boundaries_match_original_samples(self):
        samples = {}
        with self.store.lock, self.store.db:
            for offset in range(8000):
                if offset % 17 == 0:
                    continue
                count = None if offset % 19 == 0 else offset % 5
                samples[BASE + offset] = count
                self.store._insert(row(BASE + offset, count))
        for left, right, points in [(13, 7887, 1000), (61, 7991, 50), (-1000, 90000, 50), (-86400, 864000, 50)]:
            with self.subTest(left=left, right=right):
                result = self.store.query(BASE + left, BASE + right, points)
                all_rows = [count for ts, count in samples.items() if BASE + left <= ts < BASE + right]
                valid = [count for count in all_rows if count is not None]
                summary = result['summary']
                self.assertEqual(summary['recorded_seconds'], len(all_rows))
                self.assertEqual(summary['valid_seconds'], len(valid))
                self.assertEqual(summary['expected_seconds'], right - left)
                self.assertAlmostEqual(summary['coverage'], len(valid) / (right - left))
                self.assertAlmostEqual(summary['mean'], sum(valid) / len(valid))
                self.assertAlmostEqual(summary['person_minutes'], sum(valid) / 60)
                self.assertEqual(summary['occupied_seconds'], sum(count > 0 for count in valid))
                self.assertLessEqual(len(result['points']), points)
                self.assertEqual(sum(item['seconds'] for item in result['distribution']), len(valid))
                self.assertEqual(sum(item['valid_seconds'] for item in result['hourly_profile']), len(valid))
                self.assertEqual(sum(item['valid_seconds'] for item in result['heatmap']), len(valid))
                self.assertEqual(sum(item['expected'] for item in result['points']), right - left)
                json.dumps(result, allow_nan=False)

    def test_hour_and_weekday_use_vietnam_timezone(self):
        # 2023-11-14 22:13 UTC = Wednesday 05:13 in Vietnam.
        self.store.append(row(BASE, 3))
        result = self.store.query(BASE, BASE + 1)
        cell = next(item for item in result['heatmap'] if item['valid_seconds'])
        self.assertEqual((cell['weekday'], cell['hour']), (2, 5))
        self.assertEqual(cell['mean'], 3)

    def test_csv_and_keyset_pagination_include_missing_and_real_zero(self):
        for index, count in enumerate([0, None, 3, 1, None]):
            self.store.append(row(BASE + index, count))
        first = self.store.rows(BASE, BASE + 5, limit=2)
        second = self.store.rows(BASE, BASE + 5, before=first['next_before'], limit=2)
        third = self.store.rows(BASE, BASE + 5, before=second['next_before'], limit=2)
        rows = first['rows'] + second['rows'] + third['rows']
        self.assertEqual([item['ts'] for item in rows], list(range(BASE + 4, BASE - 1, -1)))
        self.assertIsNone(third['next_before'])
        exported = b''.join(self.store.csv_chunks(BASE, BASE + 5)).decode('utf-8-sig')
        data = list(csv.DictReader(io.StringIO(exported)))
        self.assertEqual([item['raw_count'] for item in data], ['0', '', '3', '1', ''])
        self.assertEqual(data[0]['sampled_at_utc'], iso(BASE))

    def test_observation_rejects_stale_and_invalid_numeric_counts(self):
        status = {'online':True,'camera_online':True,'inference_state':'running','raw_count':0,'smoothed_count':0.,'inference_ms':90}
        self.assertEqual(observation(BASE,status)[2], 0)
        for change in [{'online':False},{'inference_state':'error'},{'raw_count':True},{'raw_count':-1},{'raw_count':float('nan')}]:
            value = observation(BASE, status | change)
            self.assertIsNone(value[2])
            self.assertIsNone(value[3])
        before = self.store.meta()['sample_count']
        with self.assertRaises(ValueError):
            self.store.append((BASE,iso(BASE),2,float('nan'),90,'ok','live'))
        with self.assertRaises(ValueError):
            self.store.append((BASE,iso(BASE),2,2.,90,'ok','invalid'))
        self.assertEqual(self.store.meta()['sample_count'], before)

    def test_multi_year_history_keeps_bounded_points_and_exact_daily_totals(self):
        start, end = BASE + 13, BASE + 86400 * 800 + 29
        samples = [(BASE + 86400 * day + 31, None if day % 7 == 0 else day % 11) for day in range(801)]
        with self.store.lock, self.store.db:
            for ts, count in samples:
                self.store._insert(row(ts, count))
        result = self.store.query(start, end, max_points=50)
        valid = [count for ts,count in samples if start <= ts < end and count is not None]
        self.assertLessEqual(len(result['points']), 50)
        self.assertGreaterEqual(result['step_seconds'], 86400)
        self.assertEqual(result['summary']['valid_seconds'], len(valid))
        self.assertAlmostEqual(result['summary']['mean'], sum(valid)/len(valid))
        self.assertEqual(result['summary']['max'], max(valid))
        self.assertEqual(result['summary']['unknown_seconds'], end-start-len(valid))
        self.assertEqual(sum(item['valid_seconds'] for item in result['hourly_profile']),len(valid))
        self.assertEqual(sum(item['seconds'] for item in result['distribution']),len(valid))

    def test_invalid_ranges_and_empty_history(self):
        for start,end in [(1,1),(2,1),(-1,1)]:
            with self.assertRaises(ValueError): self.store.query(start,end)
        with self.assertRaises(ValueError): self.store.query(BASE,BASE+2,100000)
        result = self.store.query(BASE, BASE + 10)
        self.assertIsNone(result['summary']['mean'])
        self.assertEqual(result['summary']['coverage'], 0)
        self.assertEqual(result['meta']['sample_count'], 0)
        self.assertTrue(all(item['mean'] is None for item in result['points']))

    def test_slow_commit_does_not_block_sampling_or_shutdown_flush(self):
        entered = threading.Event()
        release = threading.Event()
        three_samples = threading.Event()
        sampled = []
        original = self.store.append_many

        def status():
            sampled.append(len(sampled))
            if len(sampled) == 3:
                three_samples.set()
            return dict(camera_online=True, online=True, inference_state="running",
                        raw_count=sampled[-1])

        def delayed_commit(batch):
            entered.set()
            release.wait(6)
            return original(batch)

        recorder = HistoryRecorder(self.store, status)
        with patch.object(self.store, 'append_many', delayed_commit):
            recorder.start()
            try:
                self.assertTrue(entered.wait(1))
                self.assertTrue(three_samples.wait(4))
                self.assertEqual(self.store.meta()['sample_count'], 0)
            finally:
                release.set()
                recorder.close()
        rows = self.store.db.execute('SELECT ts,raw_count FROM observations ORDER BY ts').fetchall()
        self.assertEqual([r['raw_count'] for r in rows], sampled)
        self.assertEqual(self.store.pending_samples, 0)
        self.assertFalse(recorder.writer.is_alive())

    def test_batch_rollback_and_retry_do_not_duplicate_rollups(self):
        with self.assertRaises(ValueError):
            self.store.append_many([row(BASE, 2), row(BASE+1, -1)])
        self.assertEqual(self.store.meta()['sample_count'], 0)
        batch = [row(BASE, 2), row(BASE+1, None)]
        self.assertEqual(self.store.append_many(batch), 2)
        self.assertEqual(self.store.append_many(batch), 0)
        self.assertEqual(self.store.meta()['valid_count'], 1)

    def test_queue_overflow_and_transient_failure_keep_original_sample(self):
        recorder = HistoryRecorder(self.store, lambda: dict(
            camera_online=True, online=True, raw_count=0, inference_state="running"))
        recorder.MAX_PENDING = 1
        recorder._sample(BASE)
        with self.assertRaises(BufferError):
            recorder._sample(BASE+1)
        attempts = []
        original = self.store.append_many

        def fail_once(batch):
            attempts.append(batch)
            if len(attempts) == 1:
                raise OSError('temporary failure')
            result = original(batch)
            recorder.finished = True
            return result

        with patch.object(self.store, 'append_many', fail_once):
            recorder.stop.set()
            recorder._write()
        self.assertEqual(attempts[0], attempts[1])
        self.assertEqual(self.store.rows(BASE, BASE+2)['rows'][0]['raw_count'], 0)
        self.assertIsNone(self.store.last_error)
        self.assertEqual(self.store.pending_samples, 0)

    def test_recorder_runs_without_any_browser_and_stops_cleanly(self):
        status = lambda: {'online':True,'camera_online':True,'inference_state':'running','raw_count':2,'smoothed_count':2.,'inference_ms':90}
        recorder = HistoryRecorder(self.store,status)
        recorder.start()
        try:
            deadline = time.monotonic()+3
            while self.store.meta()['sample_count'] < 2 and time.monotonic()<deadline:
                time.sleep(.05)
            self.assertGreaterEqual(self.store.meta()['sample_count'],2)
            self.assertEqual(self.store.writer_status,'recording')
        finally:
            recorder.close()
        self.assertFalse(recorder.thread.is_alive())


class HistoryHTTPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = HistoryStore(Path(self.temp.name)/'history.sqlite3')
        self.store.append(row(BASE,0))
        self.store.append(row(BASE+1,None))
        self.server = ViewerServer(('127.0.0.1',0),SimpleNamespace(status=lambda: {'online': True}),self.store)
        self.thread = threading.Thread(target=self.server.serve_forever,kwargs={'poll_interval':.01},daemon=True)
        self.thread.start()
        self.url = f'http://127.0.0.1:{self.server.server_port}'

    def tearDown(self):
        self.server.shutdown(); self.server.server_close(); self.thread.join(timeout=2)
        self.store.close(); self.temp.cleanup()

    def test_history_meta_query_rows_and_full_export(self):
        for route in ['/api/history/meta',f'/api/history?start={BASE}&end={BASE+2}',f'/api/history/rows?start={BASE}&end={BASE+2}']:
            with urllib.request.urlopen(self.url+route,timeout=3) as response:
                self.assertEqual(response.status,200)
                self.assertEqual(response.headers['Cache-Control'],'no-store')
                data=response.read()
                json.loads(data)
                self.assertNotIn(str(self.store.path).encode(),data)
        with urllib.request.urlopen(self.url+f'/api/history/export.csv?start={BASE}&end={BASE+2}',timeout=3) as response:
            self.assertIn('attachment',response.headers['Content-Disposition'])
            rows=list(csv.DictReader(io.StringIO(response.read().decode('utf-8-sig'))))
            self.assertEqual([item['raw_count'] for item in rows],['0',''])

    def test_invalid_parameters_return_400(self):
        for query in ['start=x','start=2&end=1','max_points=999999','start=1&start=2','limit=9999']:
            route='/api/history/rows' if query.startswith('limit') else '/api/history'
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(self.url+route+'?'+query,timeout=3)
            self.assertEqual(caught.exception.code,400)
            caught.exception.close()


if __name__ == '__main__':
    unittest.main()
