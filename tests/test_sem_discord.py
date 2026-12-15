"""SEM uncorrectable-alarm notifier: parsing, repeat intervals by run state, new and cleared alarms."""
import importlib.util
import json
from pathlib import Path
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location('sem_discord', ROOT / 'amaneq' / 'monitor' / 'sem_discord.py')
sd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sd)

METRICS = '''# HELP x
e88_amaneq_sem_alarm{alarm="uncorrectable",board="hrtdc30",fpga="base"} 1
e88_amaneq_sem_alarm{alarm="watchdog",board="hrtdc30",fpga="base"} 1
e88_amaneq_sem_alarm{alarm="uncorrectable",board="hrtdc31",fpga="low"} 0
e88_amaneq_sem_alarm{alarm="uncorrectable",board="hrtdc32",fpga="up"} 1
e88_amaneq_sem_correction_count{board="hrtdc30",fpga="base"} 1
'''


class Recorder:
    def __init__(self):
        self.sent, self.ok = [], True

    def __call__(self, text):
        if self.ok:
            self.sent.append(text)
        return self.ok


class SemDiscordTest(unittest.TestCase):
    def test_parses_only_raised_uncorrectable(self):
        raised, seen = sd.uncorrectable(METRICS)
        self.assertEqual(raised, {'hrtdc30/base', 'hrtdc32/up'})
        self.assertEqual(seen, {'hrtdc30/base', 'hrtdc31/low', 'hrtdc32/up'})
        self.assertEqual(sd.uncorrectable(''), (set(), set()))

    def test_missing_alarm_is_not_a_clear(self):
        rec = Recorder()
        n = sd.Notifier(rec)
        n.step(0, {'hrtdc30/base'}, running=False, seen={'hrtdc30/base'})
        n.step(10, set(), running=False, seen=set())             # collector restarted or board not read
        self.assertEqual(len(rec.sent), 1)
        n.step(300, set(), running=False, seen=set())
        self.assertEqual(len(rec.sent), 2)
        self.assertNotIn('cleared', rec.sent[1])
        n.step(310, set(), running=False, seen={'hrtdc30/base'})  # reported again, at 0
        self.assertIn('cleared', rec.sent[2])

    def test_repeats_every_minute_while_running_and_five_while_stopped(self):
        rec = Recorder()
        n = sd.Notifier(rec)
        raised = {'hrtdc30/base'}
        for t in range(0, 301, 10):
            n.step(t, raised, running=True)
        self.assertEqual(len(rec.sent), 6)                     # t = 0, 60, ..., 300
        self.assertIn('DAQ running', rec.sent[0])
        for t in range(310, 1201, 10):
            n.step(t, raised, running=False)
        self.assertEqual(len(rec.sent), 9)                     # stopped: t = 600, 900, 1200
        self.assertIn('DAQ stopped', rec.sent[-1])
        self.assertEqual(rec.sent[0].count('hrtdc30/base'), 1)

    def test_new_fpga_is_posted_at_once_and_clear_once(self):
        rec = Recorder()
        n = sd.Notifier(rec)
        n.step(0, {'hrtdc30/base'}, running=False)
        n.step(20, {'hrtdc30/base', 'hrtdc32/up'}, running=False)
        self.assertEqual(len(rec.sent), 2)
        self.assertIn('hrtdc32/up', rec.sent[1])
        n.step(40, set(), running=False)
        n.step(50, set(), running=False)
        self.assertEqual(len(rec.sent), 3)
        self.assertIn('cleared', rec.sent[2])
        self.assertIn('hrtdc30/base', rec.sent[2])
        n.step(60, set(), running=True)
        self.assertEqual(len(rec.sent), 3)

    def test_failed_post_is_retried_at_the_next_step(self):
        rec = Recorder()
        rec.ok = False
        n = sd.Notifier(rec)
        n.step(0, {'hrtdc30/base'}, running=True)
        rec.ok = True
        n.step(10, {'hrtdc30/base'}, running=True)
        self.assertEqual(len(rec.sent), 1)
        n.step(20, {'hrtdc30/base'}, running=True)
        self.assertEqual(len(rec.sent), 1)                     # next one is due at 70

    def test_once_prints_without_posting(self):
        with tempfile.TemporaryDirectory() as d:
            mpath = Path(d) / 'metrics'
            mpath.write_text(METRICS)
            (Path(d) / '.daq-active').write_text(json.dumps({'time': time.time(), 'token': 't'}))
            import io
            import contextlib
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(sd.main(['--metrics', mpath.as_uri(), '--data-dir', d, '--once']), 0)
            self.assertIn('DAQ running', out.getvalue())
            self.assertIn('hrtdc32/up', out.getvalue())

    def test_test_post_prints_without_apply(self):
        import io
        import contextlib
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(sd.main(['--metrics', 'http://127.0.0.1:9/metrics', '--data-dir', '/nonexistent', '--test-post']), 0)
        self.assertIn('test message', out.getvalue())

    def test_apply_needs_webhook(self):
        with self.assertRaises(SystemExit):
            sd.main(['--metrics', 'http://127.0.0.1:9/metrics', '--data-dir', '/nonexistent', '--once', '--apply'])


if __name__ == '__main__':
    unittest.main()
