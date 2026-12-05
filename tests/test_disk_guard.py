import importlib.util
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest

spec = importlib.util.spec_from_file_location('disk_guard', pathlib.Path(__file__).resolve().parents[1] / 'run-control' / 'disk-guard.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
runrecord = m.runrecord

READER = 'import sys, time\nf = open(sys.argv[1], "rb"); f.read(); print("open", flush=True); time.sleep(30)\n'


class DiskGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); d = self.d = pathlib.Path(self.tmp.name).resolve()
        (d / 'data').mkdir(); (d / 'other').mkdir(); (d / 'elsewhere').mkdir()
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            p.kill(); p.wait(); p.stdout.close()
        self.tmp.cleanup()

    def reader(self, path):
        path.write_bytes(b'x' * 1000)
        p = subprocess.Popen([sys.executable, '-c', READER, str(path)], stdout=subprocess.PIPE, text=True)
        self.procs.append(p)
        self.assertEqual(p.stdout.readline().strip(), 'open')
        return p

    def guard(self, **kw):
        self.out = io.StringIO()
        return m.Guard(self.d / 'data', [str(self.d / 'data'), str(self.d / 'other')], log=self.d / 'log.jsonl',
                       status=self.d / 'status.json', out=self.out, **kw)

    def events(self):
        p = self.d / 'log.jsonl'
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []

    def test_run_state_from_the_mark_and_from_a_run_file_being_written(self):
        data = self.d / 'data'
        self.assertFalse(m.run_state(data, 10)['active'])
        old = data / 'run000005.dat'; old.write_bytes(b'1'); os.utime(old, (1, 1))
        (data / 'run000006_sc.dat').write_bytes(b'1')        # a side output does not count
        self.assertFalse(m.run_state(data, 10)['active'])
        info = runrecord.mark_active(data, 's')
        s = m.run_state(data, 10); self.assertTrue(s['active']); self.assertEqual(s['mark']['token'], info['token'])
        runrecord.clear_active(data, token=info['token'])
        (data / 'run000006.dat').write_bytes(b'1')
        s = m.run_state(data, 10); self.assertTrue(s['active']); self.assertEqual(s['run_file'], 'run000006.dat')
        self.assertFalse(m.run_state(data, 10, now=time.time() + 60)['active'])

    def test_processes_using_sees_only_the_watched_directories(self):
        a = self.reader(self.d / 'other' / 'a.bin')
        b = self.reader(self.d / 'elsewhere' / 'b.bin')
        found = m.processes_using([str(self.d / 'data'), str(self.d / 'other')])
        self.assertIn(a.pid, found); self.assertNotIn(b.pid, found)
        self.assertEqual(found[a.pid]['files'], [str(self.d / 'other' / 'a.bin')])

    def test_nothing_is_reported_without_a_run(self):
        self.reader(self.d / 'other' / 'a.bin')
        g = self.guard()
        status = g.check()
        self.assertFalse(status['run_active']); self.assertEqual(status['processes'], []); self.assertEqual(self.events(), [])
        self.assertEqual(json.loads((self.d / 'status.json').read_text())['mode'], 'report only')

    def test_a_run_reports_readers_and_ends_with_a_summary_without_stopping_them(self):
        data = self.d / 'data'
        g = self.guard(summary=0)
        info = runrecord.mark_active(data, 's')
        g.check()
        a = self.reader(self.d / 'other' / 'a.bin')
        status = g.check()
        self.assertTrue(status['run_active']); self.assertEqual([p['pid'] for p in status['processes']], [a.pid])
        g.check()
        runrecord.clear_active(data, token=info['token'])
        g.check()
        events = self.events()
        self.assertEqual([e['event'] for e in events][:2], ['run-start', 'readers'])
        self.assertEqual(events[0]['why'], 'mark')
        readers = [e for e in events if e['event'] == 'reader']
        self.assertEqual([(e['pid'], e['files']) for e in readers], [(a.pid, [str(self.d / 'other' / 'a.bin')])])  # once
        end = events[-1]; self.assertEqual(end['event'], 'run-end')
        self.assertEqual([p['pid'] for p in end['processes']], [a.pid])
        self.assertIsNone(a.poll())                                                     # report only: still running
        self.assertIn('disk-guard reader: pid', self.out.getvalue())

    def test_once_lists_what_would_be_reported(self):
        a = self.reader(self.d / 'other' / 'a.bin')
        script = pathlib.Path(spec.origin)
        r = subprocess.run([sys.executable, str(script), '--data-dir', str(self.d / 'data'), '--watch', str(self.d / 'other'),
                            '--once', '--assume-active'], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertFalse(out['active']); self.assertEqual([p['pid'] for p in out['processes']], [a.pid])


if __name__ == '__main__':
    unittest.main()
