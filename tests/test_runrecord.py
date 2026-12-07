import hashlib, json, sys, tempfile, unittest
from pathlib import Path
import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE.parent / 'nestdaq/lib'))
import runrecord  # noqa: E402
from fake_redis import FakeRedis  # noqa: E402

INDEX = """#! format param_index v1
#! run_series 2026nov
# kind first last required file
detector_def    0   16   yes   det-v1.txt
detector_def    17  999999 yes det-v2.txt
channel_map     0   16   yes   map-v1.txt
channel_map     17  999999 yes map-v2.txt
settings        0   999999 yes settings.txt
"""
NIMIO = "IOM::NIMOUT1 120\nIOM::NIMOUT2 121\n# IOM::NIMOUT3 5\nIOM::NIMOUT4 114\n"
sha = lambda b: hashlib.sha256(b).hexdigest()


class RunRecordTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); d = self.d = Path(self.tmp.name)
        (d / 'data').mkdir(); (d / 'out').mkdir(); (d / 'param').mkdir(); (d / 'hul').mkdir()
        for name in ('det-v1.txt', 'det-v2.txt', 'map-v1.txt', 'map-v2.txt', 'settings.txt'):
            (d / 'param' / name).write_text(f'content of {name}\n')
        (d / 'param/index.txt').write_text(INDEX)
        (d / 'setup.yaml').write_text('data_sources: {}\n')
        (d / 'out/run-settings.txt').write_text('kind prescale\nprescale 10\n')
        (d / 'hul/nimio-copy.txt').write_text(NIMIO); (d / 'hul/register-copy.txt').write_text('RGN4::GATE 3\n')
        (d / 'hul/last-nimio.json').write_text(json.dumps({'result': 'OK', 'param_source': '/x/nimio-clock10k.txt', 'param_sha256': sha(NIMIO.encode()),
                                                           'param_copy': str(d / 'hul/nimio-copy.txt'), 'time_iso': '2026-11-30T10:00:00+0900'}))
        (d / 'hul/last-register.json').write_text(json.dumps({'result': 'OK', 'param_source': '/x/clock.txt', 'param_sha256': 'r' * 64,
                                                              'param_copy': str(d / 'hul/register-copy.txt'), 'time_iso': '2026-11-30T10:00:05+0900'}))
        (d / 'preflight.json').write_text(json.dumps({'boards': {'receiver': {'identity': 0x1234abcd, 'ready': True},
                                                                  'hrtdc30': {'identity': 0x20, 'ready': True}},
                                                      'mezzanines': {'hrtdc30': {'up': {'version': '0x804d0209', 'firmware': 'wotot', 'control': 7, 'inversion': 1}}},
                                                      'hul_trigger': {'version': '0x4c310201'}, 'roles': {'receiver': 'receiver', 'hrtdc30': 'hrtdc'}}))
        self.redis = FakeRedis()
        self.redis.data[b'run_info:run_number'] = b'123'; self.redis.data[b'run_info:run_comment'] = b'first run'
        self.redis.data[b'daq_service:topology:link:A:out,B:in'] = b'none'
        self.redis.dbs[2][b'parameters:TimeFrameBuilder'] = {b'metrics-uri': b'tcp://127.0.0.1:1/0'}
        self.ctx = {'session': str(d / 'out'), 'data_dir': str(d / 'data'), 'mode': 'live', 'manifest': str(d / 'setup.yaml'),
                    'e88_param': str(d / 'param/index.txt'), 'preflight': str(d / 'preflight.json'), 'hul_state': str(d / 'hul'),
                    'side_filter': {'kind': 'sc', 'suffix': 'sc', 'run_settings': str(d / 'out/run-settings.txt')},
                    'sources': {'ReceiverSTF': {'key': 'receiver', 'endpoint': '192.0.2.18', 'tdc_type': 'receiver'},
                                'Hrtdc30STF': {'key': 'hrtdc30', 'endpoint': '192.0.2.30', 'tdc_type': 'hrtdc'}},
                    'max_hbf': 1, 'tool': 'run-timeframe-chain.py', 'software': {'prefix': '/opt/x'},
                    'release': {'tag': 'v0.1.0', 'commit': 'c' * 40, 'problems': [], 'allowed_untagged': False,
                                'submodules': {'hul/trigger/hul-trigger': 'd733c58'}}}

    def tearDown(self):
        self.redis.close(); self.tmp.cleanup()

    def entry(self, n=123):
        return yaml.safe_load(runrecord.entry_path(self.d / 'data', n).read_text())

    def test_start_writes_a_partial_entry_with_a_snapshot(self):
        path, problems = runrecord.start(self.ctx, 123, redis_port=self.redis.port)
        self.assertEqual(problems, []); self.assertEqual(path, self.d / 'data/runlist/run000123.yaml')
        rec = self.entry()
        self.assertEqual((rec['schema_version'], rec['run_id'], rec['record']['status']), (1, 'run-2026nov-000123', 'PARTIAL'))
        self.assertEqual(rec['run']['run_number'], 123); self.assertNotEqual(rec['run']['start_time'], runrecord.UNBOUND)
        self.assertEqual(rec['run']['stop_time'], runrecord.UNBOUND); self.assertEqual(rec['run']['operator'], runrecord.UNBOUND)
        self.assertEqual(rec['quality']['comments'], 'first run'); self.assertEqual(rec['release']['tag'], 'v0.1.0')
        self.assertEqual(rec['daq']['channel_map_version'], 'map-v2.txt')
        snap = rec['snapshot']
        self.assertEqual(set(snap), {'setup', 'e88param-index', 'e88param-detector_def', 'e88param-channel_map', 'e88param-settings',
                                     'run-settings', 'hul-register-param', 'hul-nimio-param', 'redis', 'preflight'})
        for label, item in snap.items():
            data = (runrecord.snapshot_dir(self.d / 'data', 123) / item['file']).read_bytes()
            self.assertEqual(sha(data), item['sha256'], label); self.assertEqual(len(data), item['bytes'])
        self.assertEqual(snap['e88param-detector_def']['source'], str(self.d / 'param/det-v2.txt'))  # run 123 selects the v2 row
        redis = json.loads((runrecord.snapshot_dir(self.d / 'data', 123) / 'redis.json').read_text())
        self.assertEqual(redis['db0']['daq_service:topology:link:A:out,B:in'], 'none'); self.assertEqual(redis['db0']['run_info:run_comment'], 'first run')
        self.assertEqual(redis['db2']['parameters:TimeFrameBuilder'], {'metrics-uri': 'tcp://127.0.0.1:1/0'})
        self.assertEqual(rec['daq']['nestdaq_config']['sha256'], snap['redis']['sha256'])
        self.assertEqual([s['fem_id'] for s in rec['daq']['samplers']], [(192 << 24) | (0 << 16) | (2 << 8) | 18, (192 << 24) | (0 << 16) | (2 << 8) | 30])
        self.assertEqual([(s['role'], s['firmware']) for s in rec['daq']['samplers']], [('receiver', '0x1234abcd'), ('hrtdc', '0x00000020')])
        h = rec['trigger']['hul_trigger']
        self.assertEqual((h['firmware'], h['software_commit'], h['param_file']), ('0x4c310201', 'd733c58', 'nimio-clock10k.txt'))
        self.assertEqual(h['nimout'], {1: 120, 2: 121, 4: 114}); self.assertEqual(h['param_sha256'], sha(NIMIO.encode()))
        self.assertEqual(h['register_param']['file'], 'clock.txt')
        self.assertEqual(rec['daq']['side_filter']['prescale_at_start'], '10')
        self.assertEqual([p.name for p in (self.d / 'data/runlist').iterdir() if p.name.endswith('.tmp') or p.name.startswith('.')], [])

    def test_mezzanine_readings_are_recorded_per_sampler(self):
        runrecord.start(self.ctx, 123, redis_port=self.redis.port)
        samplers = {x['service']: x for x in self.entry()['daq']['samplers']}
        self.assertEqual(samplers['Hrtdc30STF']['mezzanines']['up'], {'version': '0x804d0209', 'firmware': 'wotot', 'control': 7, 'inversion': 1})
        self.assertEqual(samplers['ReceiverSTF']['mezzanines'], runrecord.UNBOUND)

    def test_an_existing_entry_is_never_overwritten(self):
        runrecord.start(self.ctx, 123, redis_port=self.redis.port); before = runrecord.entry_path(self.d / 'data', 123).read_bytes()
        path, problems = runrecord.start(self.ctx, 123, redis_port=self.redis.port)
        self.assertIsNone(path); self.assertTrue(any('already exists' in p for p in problems))
        self.assertEqual(runrecord.entry_path(self.d / 'data', 123).read_bytes(), before)

    def test_recording_problems_are_listed_and_never_raise(self):
        ctx = dict(self.ctx, manifest=str(self.d / 'missing.yaml'), preflight=str(self.d / 'nope.json'), e88_param=str(self.d / 'param/none.txt'))
        path, problems = runrecord.start(ctx, 7, redis_port=1)  # nothing listens on port 1
        self.assertTrue(path.is_file()); text = ' '.join(problems)
        for word in ('setup', 'preflight', 'e88 parameter index', 'redis snapshot'):
            self.assertIn(word, text)
        rec = self.entry(7); self.assertEqual(rec['record']['problems'], problems); self.assertEqual(rec['run_id'], 'run-000007')
        self.assertEqual(rec['daq']['samplers'][0]['firmware'], runrecord.UNBOUND)

    def test_finish_completes_the_entry_with_the_file_and_the_filter_summary(self):
        runrecord.start(self.ctx, 123, redis_port=self.redis.port)
        run_file = self.d / 'data/run000123.dat'; run_file.write_bytes(b'x' * 1000)
        (self.d / 'data/run000123_sc.summary.json').write_text(json.dumps({'filter': 'prescale', 'prescale_factor': 10, 'received': 200, 'kept': 20, 'secret': 1}))
        path, problems = runrecord.finish(self.ctx, 123, reason='normal', hash_inline=True)
        rec = self.entry()
        self.assertEqual(rec['record']['status'], 'COMPLETE'); self.assertEqual(rec['run']['stop_reason'], 'normal')
        self.assertNotIn('_started_epoch', rec['run']); self.assertGreaterEqual(rec['run']['duration_s'], 0)
        self.assertEqual((rec['file']['size_bytes'], rec['file']['sha256'], rec['file']['sha256_state']), (1000, sha(b'x' * 1000), 'done'))
        self.assertTrue(rec['file']['locator'].endswith(str(run_file)))
        self.assertEqual(rec['daq']['side_filter']['summary'], {'filter': 'prescale', 'prescale_factor': 10, 'received': 200, 'kept': 20})
        self.assertEqual(rec['record']['missing_required'], [])
        again, _ = runrecord.finish(self.ctx, 123, reason='error')  # a second finish changes nothing
        self.assertEqual(self.entry()['run']['stop_reason'], 'normal')

    def test_missing_run_file_is_a_problem_and_no_file_is_not(self):
        runrecord.start(self.ctx, 123); path, problems = runrecord.finish(self.ctx, 123, hash_inline=True)
        self.assertTrue(any('run file run000123.dat not found' in p for p in problems)); self.assertIn('file.locator', self.entry()['record']['missing_required'])
        ctx = dict(self.ctx, no_file=True); runrecord.start(ctx, 124); runrecord.finish(ctx, 124, hash_inline=True)
        self.assertEqual(self.entry(124)['file']['locator'], 'none (--no-file)'); self.assertNotIn('file.locator', self.entry(124)['record']['missing_required'])

    def test_untagged_release_is_visible_in_the_entry(self):
        ctx = dict(self.ctx, release={'tag': None, 'commit': 'a' * 40, 'problems': ['HEAD is not exactly on a tag'], 'allowed_untagged': True, 'submodules': {}})
        runrecord.start(ctx, 5); rec = self.entry(5)
        self.assertTrue(rec['release']['allowed_untagged']); self.assertIn('aaaaaaaa', rec['record']['created_by'])
        runrecord.finish(ctx, 5, hash_inline=True); self.assertNotIn('release', self.entry(5)['record']['missing_required'])
        ctx = dict(self.ctx); del ctx['release']; runrecord.start(ctx, 6); runrecord.finish(ctx, 6, hash_inline=True)
        self.assertIn('release', self.entry(6)['record']['missing_required'])

    def test_finish_open_completes_only_this_sessions_partial_entries(self):
        runrecord.start(self.ctx, 10); runrecord.start(dict(self.ctx, session='/other/session'), 11)
        runrecord.start(self.ctx, 12); runrecord.finish(self.ctx, 12, reason='normal', hash_inline=True)
        self.assertEqual(runrecord.finish_open(self.ctx, reason='error'), ['run000010.yaml'])
        self.assertEqual((self.entry(10)['record']['status'], self.entry(10)['run']['stop_reason']), ('COMPLETE', 'error'))
        self.assertEqual(self.entry(11)['record']['status'], 'PARTIAL'); self.assertEqual(self.entry(12)['run']['stop_reason'], 'normal')

    def test_hash_waits_until_the_run_file_is_closed(self):
        """The FileSink appends the trailer after STOP; a file that has been idle for seconds is not necessarily complete."""
        import time
        runrecord.start(self.ctx, 123); run_file = self.d / 'data/run000123.dat'
        sink = open(run_file, 'wb'); sink.write(b'abc'); sink.flush()   # the sink still has the file open
        runrecord.finish(self.ctx, 123)                                 # detached hasher
        time.sleep(2.5)
        f = self.entry()['file']
        self.assertEqual((f['sha256'], f['size_bytes'], f['sha256_state']), (runrecord.UNBOUND, runrecord.UNBOUND, 'pending'))
        sink.write(b'-trailer'); sink.close()
        for _ in range(100):
            if self.entry()['file'].get('sha256_state') == 'done':
                break
            time.sleep(0.2)
        f = self.entry()['file']
        self.assertEqual((f['sha256'], f['size_bytes']), (sha(b'abc-trailer'), 11))
        self.assertEqual(self.entry()['record']['status'], 'COMPLETE'); self.assertEqual(self.entry()['record']['missing_required'], [])

    def test_is_open_sees_this_processes_files(self):
        p = self.d / 'x.bin'; p.write_bytes(b'1')
        self.assertFalse(runrecord.is_open(p))
        with open(p, 'rb'):
            self.assertTrue(runrecord.is_open(p))
        self.assertFalse(runrecord.is_open(p))

    def test_other_run_open_sees_only_files_of_other_runs(self):
        data = self.d / 'data'
        mine = data / 'run000123.dat'; mine.write_bytes(b'1')
        with open(data / 'run000123_sc.dat', 'wb'), open(self.d / 'run000124.dat', 'wb'):
            self.assertFalse(runrecord.other_run_open(mine))   # this run's side output, or another directory
        with open(data / 'run000124_sc.dat', 'wb'):
            self.assertTrue(runrecord.other_run_open(mine))
        with open(data / 'run000124.dat', 'wb'):
            self.assertTrue(runrecord.other_run_open(mine))
        self.assertFalse(runrecord.other_run_open(mine))
        with open(data / 'run000124.dat', 'rb'):             # read (by the hasher of that run): no run in progress
            self.assertFalse(runrecord.other_run_open(mine))
        with open(data / 'run000124.dat', 'r+b'):
            self.assertTrue(runrecord.other_run_open(mine))

    def test_is_open_for_writing(self):
        p = self.d / 'x.bin'; p.write_bytes(b'1')
        with open(p, 'rb'):
            self.assertFalse(runrecord.is_open(p, writing=True))
        with open(p, 'ab'):
            self.assertTrue(runrecord.is_open(p, writing=True))

    def pending(self, n, run_file):
        """The entry as finish() leaves it for the hasher (without starting the detached one)."""
        path = runrecord.entry_path(self.d / 'data', n)
        rec = yaml.safe_load(path.read_text())
        rec['file'] = {'locator': f'host:{run_file}', 'sha256': runrecord.UNBOUND, 'size_bytes': runrecord.UNBOUND,
                       'sha256_state': 'pending'}
        runrecord.write_yaml_atomic(path, rec)
        return path

    def test_hashers_of_two_runs_do_not_wait_for_each_other(self):
        """Each hasher keeps its run file open for reading; that is not a run in progress for the other one."""
        import threading
        files, paths = {}, {}
        for n, body in ((123, b'a' * (3 << 20)), (124, b'b' * (3 << 20))):
            runrecord.start(self.ctx, n)
            files[n] = self.d / f'data/run{n:06d}.dat'; files[n].write_bytes(body)
            paths[n] = self.pending(n, files[n])
        hold = open(files[124], 'rb')  # the other hasher, reading
        t = threading.Thread(target=runrecord.hash_run_file, args=(paths[123],),
                             kwargs={'poll': 0.05, 'run_poll': 0.05, 'chunk': 1 << 16})
        t.start(); t.join(10); hold.close()
        self.assertFalse(t.is_alive())
        f = yaml.safe_load(paths[123].read_text())['file']
        self.assertEqual((f['sha256'], f['sha256_state']), (sha(b'a' * (3 << 20)), 'done'))

    def test_hash_does_not_wait_for_a_reader(self):
        runrecord.start(self.ctx, 123); run_file = self.d / 'data/run000123.dat'; run_file.write_bytes(b'abc')
        path = self.pending(123, run_file)
        with open(run_file, 'rb'):                                   # an online analyzer following the file
            runrecord.hash_run_file(path, poll=0.05, timeout=2)
        self.assertEqual(yaml.safe_load(path.read_text())['file']['sha256_state'], 'done')

    def test_hash_pauses_while_another_run_is_written(self):
        import threading, time
        runrecord.start(self.ctx, 123); run_file = self.d / 'data/run000123.dat'
        run_file.write_bytes(b'abc')
        runrecord.finish(self.ctx, 123, hash_inline=False)
        # finish() started the detached hasher: wait until it is done, then hash again inline under a running "next run".
        for _ in range(100):
            if self.entry()['file'].get('sha256_state') == 'done':
                break
            time.sleep(0.2)
        path = runrecord.entry_path(self.d / 'data', 123)
        rec = self.entry(); rec['file'].update(sha256=runrecord.UNBOUND, sha256_state='pending')
        runrecord.write_yaml_atomic(path, rec)
        nxt = open(self.d / 'data/run000124.dat', 'wb')
        t = threading.Thread(target=runrecord.hash_run_file, args=(path,), kwargs={'poll': 0.05, 'run_poll': 0.05})
        t.start(); time.sleep(0.5)
        self.assertTrue(t.is_alive()); self.assertEqual(self.entry()['file']['sha256_state'], 'pending')
        nxt.close(); t.join(5)
        self.assertFalse(t.is_alive())
        self.assertEqual((self.entry()['file']['sha256'], self.entry()['file']['sha256_state']), (sha(b'abc'), 'done'))

    def test_sha256_file_calls_pause_per_blocks(self):
        p = self.d / 'x.bin'; p.write_bytes(b'z' * 10)
        calls = []
        self.assertEqual(runrecord.sha256_file(p, chunk=2, pause=lambda: calls.append(1), every=2), sha(b'z' * 10))
        self.assertEqual(len(calls), 3)   # before blocks 0, 2, 4 (5 blocks)

    def test_run_mark_is_removed_only_by_its_own_run_or_session(self):
        data = self.d / 'data'
        first = runrecord.mark_active(data, 's1')
        self.assertEqual(runrecord.daq_active(data)['token'], first['token'])
        second = runrecord.mark_active(data, 's1')                      # the next run of the session
        self.assertFalse(runrecord.clear_active(data, token=first['token']))
        self.assertFalse(runrecord.clear_active(data, session='s2'))
        self.assertTrue(runrecord.clear_active(data, token=second['token']))
        self.assertIsNone(runrecord.daq_active(data))
        runrecord.mark_active(data, 's1')
        self.assertIsNone(runrecord.daq_active(data, max_age=-1))      # a mark left by a crash expires
        self.assertTrue(runrecord.clear_active(data, session='s1'))

    def test_hash_gives_way_to_the_run_mark(self):
        import threading, time
        runrecord.start(self.ctx, 123); run_file = self.d / 'data/run000123.dat'; run_file.write_bytes(b'q' * 5000)
        path = runrecord.entry_path(self.d / 'data', 123)
        rec = self.entry(); rec['file'] = {'locator': f'h:{run_file}', 'sha256': runrecord.UNBOUND, 'size_bytes': runrecord.UNBOUND,
                                           'sha256_state': 'pending'}
        runrecord.write_yaml_atomic(path, rec)
        nxt = runrecord.mark_active(self.d / 'data', 'next session')   # the next run starts
        t = threading.Thread(target=runrecord.hash_run_file, args=(path,), kwargs={'poll': 0.05, 'run_poll': 0.05, 'chunk': 100})
        t.start(); time.sleep(0.5)
        self.assertTrue(t.is_alive()); self.assertEqual(self.entry()['file']['sha256_state'], 'pending')
        runrecord.clear_active(self.d / 'data', token=nxt['token']); t.join(5)
        self.assertFalse(t.is_alive()); self.assertEqual(self.entry()['file']['sha256'], sha(b'q' * 5000))

    def test_finish_without_a_run_file_and_finish_open_remove_the_mark(self):
        data = self.d / 'data'
        runrecord.start(self.ctx, 10); runrecord.mark_active(data, self.ctx['session'])
        runrecord.finish(dict(self.ctx, no_file=True), 10)
        self.assertIsNone(runrecord.daq_active(data))
        runrecord.start(self.ctx, 11); runrecord.mark_active(data, self.ctx['session'])
        (data / 'run000011.dat').write_bytes(b'x')
        runrecord.finish_open(self.ctx)
        self.assertIsNone(runrecord.daq_active(data)); self.assertEqual(self.entry(11)['file']['sha256_state'], 'done')

    def test_no_empty_values_and_a_compact_release(self):
        ctx = dict(self.ctx, software={'e88daq_tag': None, 'binaries_sha256': {'X': None}},
                   release={'tag': None, 'commit': 'a' * 40, 'changes': [' M a.py', '?? b.py'], 'submodules': {}, 'submodule_problems': [],
                            'problems': ['HEAD is not exactly on a tag', 'local change:  M a.py', 'local change: ?? b.py'], 'allowed_untagged': True})
        runrecord.start(ctx, 9)
        text = runrecord.entry_path(self.d / 'data', 9).read_text()
        self.assertNotIn('null', text); self.assertNotIn(': None', text)
        rel = self.entry(9)['release']
        self.assertEqual(rel['problems'], ['HEAD is not exactly on a tag', '2 local change(s), listed in changes']); self.assertEqual(rel['changes'], [' M a.py', '?? b.py'])

    def test_param_selection_by_run_number(self):
        series, files = runrecord.e88param_selection(self.d / 'param/index.txt', 3)
        self.assertEqual(series, '2026nov'); self.assertEqual([p.name for _, p in files], ['index.txt', 'det-v1.txt', 'map-v1.txt', 'settings.txt'])


if __name__ == '__main__':
    unittest.main()
