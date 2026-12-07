import json
import pathlib
import subprocess
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from fake_redis import FakeRedis  # noqa: E402

HOOK = pathlib.Path(__file__).resolve().parents[1] / 'nestdaq' / 'scripts' / 'webctl-hook.py'

def hook(out, event, *extra):
    return subprocess.run([sys.executable, str(HOOK), event, '--output', str(out), *extra], capture_output=True, text=True)

class WebctlHookTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.out = pathlib.Path(self.tmp.name)
        self.hbf = self.out / 'hbf.sh'; self.calls = self.out / 'calls'
        self.hbf.write_text(f'#!/bin/sh\necho "$@" >> {self.calls}\necho "#D: ok"\n'); self.hbf.chmod(0o755)
        (self.out / 'AInput.log').write_text('TCP connected\n')
    def tearDown(self):self.tmp.cleanup()
    def live(self, event, timeout='0.5', *extra):
        return hook(self.out, event, '--inputs', 'AInput', '--set-hbfstate', str(self.hbf), '--root', 'root', '--tcp-timeout', timeout, *extra)
    def records(self):return [json.loads(x) for x in (self.out / 'hooks.jsonl').read_text().splitlines()]
    def test_hbf_on_only_after_new_tcp_connection(self):
        self.live('pre-run')
        self.assertEqual(self.live('post-run').returncode, 1)          # no new connection yet
        self.assertFalse(self.calls.exists())
        self.live('pre-run')
        with open(self.out / 'AInput.log', 'a') as f:f.write('TCP connected\n')
        self.assertEqual(self.live('post-run').returncode, 0)
        self.assertEqual(self.calls.read_text().split(), ['root', 'on'])
    def test_failed_connection_keeps_hbf_off(self):
        self.live('pre-run')
        with open(self.out / 'AInput.log', 'a') as f:f.write('TCP connection error\n')
        self.assertEqual(self.live('post-run').returncode, 1)
        self.assertFalse(self.calls.exists())
        self.assertEqual(self.records()[-1]['status'], 'FAILED')
    def test_pre_stop_switches_off(self):
        self.assertEqual(self.live('pre-stop', '0.5', '--drain-min', '0.2').returncode, 0)
        self.assertEqual(self.calls.read_text().split(), ['root', 'off'])
        self.assertTrue(self.records()[-1]['drain']['drained'])
    def rate(self, sink, n):
        with open(self.out / f'{sink}.log', 'a') as f:f.write(f'[00:00:00][INFO] in[0]: in: {n} (0.5 MB) out: 0 (0 MB)\n')
    def test_pre_stop_waits_until_the_sinks_stop_receiving(self):
        (self.out / 'FileSink.log').write_text('[00:00:00][INFO] in[0]: in: 0 (0 MB) out: 0 (0 MB)\n' * 5)  # before the switch-off
        def feed():
            while not self.calls.exists():time.sleep(0.02)  # the hook has switched the HBF off
            time.sleep(0.1)
            for n in [9, 9, 0, 9, 0, 0]:   # still receiving after the minimum wait, then quiet
                time.sleep(0.3); self.rate('FileSink', n)
        th = threading.Thread(target=feed); th.start()
        t0 = time.monotonic()
        r = self.live('pre-stop', '0.5', '--drain-logs', 'FileSink', '--drain-min', '0.5', '--drain-timeout', '10')
        th.join()
        self.assertEqual(r.returncode, 0)
        self.assertGreaterEqual(time.monotonic() - t0, 1.8)         # held until the last two quiet lines
        d = self.records()[-1]['drain']
        self.assertTrue(d['drained']); self.assertEqual(d['received_after_off'], {'FileSink': 27.0})
    def test_pre_stop_publishes_stop_after_the_timeout(self):
        def feed():
            for _ in range(8):
                time.sleep(0.2); self.rate('FileSink', 5)
        (self.out / 'FileSink.log').write_text('')
        th = threading.Thread(target=feed); th.start()
        r = self.live('pre-stop', '0.5', '--drain-logs', 'FileSink', '--drain-min', '0.2', '--drain-timeout', '1')
        th.join()
        self.assertEqual(r.returncode, 0)
        self.assertIn('#W:', r.stdout)
        rec = self.records()[-1]
        self.assertEqual(rec['status'], 'OK'); self.assertFalse(rec['drain']['drained']); self.assertIn('warning', rec)
    def test_pre_stop_leaves_out_a_sink_without_a_log(self):
        r = self.live('pre-stop', '0.5', '--drain-logs', 'FilterSink', '--drain-min', '0.2', '--drain-timeout', '5')
        self.assertEqual(r.returncode, 0)
        d = self.records()[-1]['drain']
        self.assertEqual((d['missing_logs'], d['drained']), (['FilterSink'], True))
    def test_replay_pre_stop_does_not_wait(self):
        t0 = time.monotonic()
        self.assertEqual(hook(self.out, 'pre-stop', '--drain-logs', 'FileSink', '--drain-min', '5').returncode, 0)
        self.assertLess(time.monotonic() - t0, 3)
    def test_replay_records_only(self):
        self.assertEqual(hook(self.out, 'post-run').returncode, 0)
        self.assertFalse(self.calls.exists())


class RunInfoTests(unittest.TestCase):
    def test_post_run_records_run_number_and_comment(self):
        r = FakeRedis()
        try:
            r.data[b'run_info:run_number'] = b'18'
            r.data[b'run_info:run_comment'] = b'SC HV 1500 V'
            with tempfile.TemporaryDirectory() as d:
                self.assertEqual(hook(d, 'post-run', '--redis-port', str(r.port)).returncode, 0)  # replay: no HBF
                self.assertEqual(hook(d, 'pre-stop', '--redis-port', str(r.port)).returncode, 0)
                rows = [json.loads(x) for x in (pathlib.Path(d) / 'hooks.jsonl').read_text().splitlines()]
                self.assertEqual((rows[0]['run_number'], rows[0]['run_comment']), (18, 'SC HV 1500 V'))
                self.assertNotIn('run_comment', rows[1])  # only at post-run
        finally:
            r.close()

    def test_unreachable_redis_is_recorded_not_fatal(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(hook(d, 'post-run', '--redis-port', '1').returncode, 0)
            row = json.loads((pathlib.Path(d) / 'hooks.jsonl').read_text())
            self.assertEqual(row['status'], 'OK')
            self.assertIn('run_info_error', row)

class RunRecordHookTests(unittest.TestCase):
    """The hook creates the run list entry at RUN and completes it at STOP when the session left a context."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.d = pathlib.Path(self.tmp.name)
        (self.d / 'out').mkdir(); (self.d / 'data').mkdir()
        self.redis = FakeRedis(); self.redis.data[b'run_info:run_number'] = b'31'; self.redis.data[b'run_info:run_comment'] = b'hook test'
        self.ctx = {'session': str(self.d / 'out'), 'data_dir': str(self.d / 'data'), 'mode': 'replay', 'sources': {},
                    'release': {'tag': 'v0', 'commit': 'c' * 40, 'problems': [], 'allowed_untagged': False, 'submodules': {}}}
    def tearDown(self):
        self.redis.close(); self.tmp.cleanup()
    def entry(self):
        import yaml
        return yaml.safe_load((self.d / 'data/runlist/run000031.yaml').read_text())
    def test_run_and_stop_write_and_complete_the_entry(self):
        (self.d / 'out/session-context.json').write_text(json.dumps(self.ctx))
        port = str(self.redis.port)
        self.assertEqual(hook(self.d / 'out', 'post-run', '--redis-port', port).returncode, 0)
        rec = self.entry(); self.assertEqual((rec['record']['status'], rec['quality']['comments']), ('PARTIAL', 'hook test'))
        (self.d / 'data/run000031.dat').write_bytes(b'data')
        self.redis.data[b'run_info:run_number'] = b'32'  # the page may already have changed the number for the next run
        self.assertEqual(hook(self.d / 'out', 'post-stop', '--redis-port', port).returncode, 0)
        rec = self.entry(); self.assertEqual((rec['record']['status'], rec['run']['stop_reason']), ('COMPLETE', 'normal'))
        import time
        for _ in range(50):  # the size and the SHA-256 are filled in by a detached process once the file is closed
            if self.entry()['file'].get('sha256_state') == 'done':
                break
            time.sleep(0.2)
        self.assertEqual(self.entry()['file']['size_bytes'], 4)
        rows = [json.loads(x) for x in (self.d / 'out/hooks.jsonl').read_text().splitlines()]
        self.assertEqual(rows[0]['runrecord']['run_number'], 31); self.assertEqual(rows[1]['runrecord']['run_number'], 31)
    def test_run_mark_from_pre_run_until_the_run_file_is_closed(self):
        import time
        (self.d / 'out/session-context.json').write_text(json.dumps(self.ctx)); port = str(self.redis.port)
        mark = self.d / 'data/.daq-active'
        self.assertEqual(hook(self.d / 'out', 'pre-run', '--redis-port', port).returncode, 0)
        token = json.loads(mark.read_text())['token']
        self.assertEqual(json.loads((self.d / 'out/hooks.jsonl').read_text().splitlines()[0])['daq_active'], {'token': token})
        hook(self.d / 'out', 'post-run', '--redis-port', port)
        (self.d / 'data/run000031.dat').write_bytes(b'data')
        hook(self.d / 'out', 'post-stop', '--redis-port', port)
        for _ in range(50):  # the hasher removes the mark once the file is closed, then hashes
            if self.entry()['file'].get('sha256_state') == 'done':
                break
            time.sleep(0.2)
        self.assertFalse(mark.exists()); self.assertEqual(self.entry()['file']['size_bytes'], 4)
    def test_no_run_mark_without_run_files(self):
        (self.d / 'out/session-context.json').write_text(json.dumps(dict(self.ctx, no_file=True)))
        self.assertEqual(hook(self.d / 'out', 'pre-run').returncode, 0)
        self.assertFalse((self.d / 'data/.daq-active').exists())
    def test_without_a_context_nothing_is_recorded(self):
        self.assertEqual(hook(self.d / 'out', 'post-run', '--redis-port', str(self.redis.port)).returncode, 0)
        row = json.loads((self.d / 'out/hooks.jsonl').read_text())
        self.assertNotIn('runrecord', row); self.assertFalse((self.d / 'data/runlist').exists())
    def test_a_recording_failure_is_recorded_and_the_hook_still_succeeds(self):
        (self.d / 'out/session-context.json').write_text('not json')
        self.assertEqual(hook(self.d / 'out', 'post-run', '--redis-port', str(self.redis.port)).returncode, 0)
        row = json.loads((self.d / 'out/hooks.jsonl').read_text())
        self.assertEqual(row['status'], 'OK'); self.assertIn('error', row['runrecord'])
    def test_a_second_run_with_the_same_number_does_not_overwrite(self):
        (self.d / 'out/session-context.json').write_text(json.dumps(self.ctx)); port = str(self.redis.port)
        hook(self.d / 'out', 'post-run', '--redis-port', port); before = (self.d / 'data/runlist/run000031.yaml').read_bytes()
        hook(self.d / 'out', 'post-run', '--redis-port', port)
        rows = [json.loads(x) for x in (self.d / 'out/hooks.jsonl').read_text().splitlines()]
        self.assertTrue(any('already exists' in p for p in rows[1]['runrecord']['problems']))
        self.assertEqual((self.d / 'data/runlist/run000031.yaml').read_bytes(), before)

if __name__ == '__main__':unittest.main()
