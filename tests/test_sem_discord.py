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

    def test_ignored_fpgas_are_left_out(self):
        raised, seen = sd.uncorrectable(METRICS, ignore={'up', 'low'})
        self.assertEqual((raised, seen), ({'hrtdc30/base'}, {'hrtdc30/base'}))
        self.assertEqual(sd.main(['--metrics', 'http://127.0.0.1:1/metrics', '--data-dir', '.', '--once',
                                  '--ignore-fpga', 'up', '--ignore-fpga', 'low']), 0)
        with tempfile.TemporaryDirectory() as d:
            edges = sd.RecoveryEdges(Path(d))
            text = METRICS + 'e88_amaneq_sem_sample_age_seconds{board="hrtdc32",fpga="up"} 1\n'
            edges.observe(text, 100, 300, {'up'})
            self.assertFalse((Path(d) / 'seu.json').exists())
            edges.observe(text, 101, 300)
            self.assertTrue((Path(d) / 'seu.json').exists())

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


TWO = """e88_amaneq_sem_target_info{board="receiver",fpga="base",kind="B2TT Receiver",role="receiver"} 1
e88_amaneq_sem_target_info{board="root",fpga="base",kind="MIKUMARI Primary",role="root"} 1
e88_amaneq_sem_target_info{board="hrtdc30",fpga="base",kind="Str-HRTDC",role="hrtdc"} 1
e88_amaneq_sem_sample_age_seconds{board="receiver",fpga="base"} %s
e88_amaneq_sem_sample_age_seconds{board="root",fpga="base"} %s
e88_amaneq_sem_alarm{alarm="uncorrectable",board="receiver",fpga="base"} %s
e88_amaneq_sem_alarm{alarm="uncorrectable",board="root",fpga="base"} %s
"""


class BaseOnlyBoardsTest(unittest.TestCase):
    """Receiver and primary in the same notifier: names, simultaneous alarms, stale samples, partial and full clears."""

    def step(self, n, t, ages, values, running=False):
        text = TWO % (ages + values)
        raised, seen = sd.uncorrectable(text, max_age=300)
        return n.step(t, raised, running, seen, sd.kinds(text))

    def test_kinds_name_only_the_new_boards(self):
        self.assertEqual(sd.kinds(TWO % (1, 1, 0, 0)),
                         {'receiver/base': 'B2TT Receiver', 'root/base': 'MIKUMARI Primary'})

    def test_simultaneous_alarms_name_the_board_kind(self):
        rec = Recorder()
        n = sd.Notifier(rec)
        self.step(n, 0, (5, 5), (1, 1))
        self.assertEqual(len(rec.sent), 1)
        self.assertIn('- receiver/base (B2TT Receiver): since', rec.sent[0])
        self.assertIn('- root/base (MIKUMARI Primary): since', rec.sent[0])

    def test_stale_or_partial_recovery_does_not_clear(self):
        rec = Recorder()
        n = sd.Notifier(rec)
        self.step(n, 0, (5, 5), (1, 1))
        self.step(n, 10, (400, 400), (0, 0))                   # stale samples at 0: not a clear
        self.step(n, 20, (5, 'NaN'), (0, 1))                   # only the receiver recovered
        self.assertEqual(len(rec.sent), 1)
        self.step(n, 300, (5, 5), (0, 1))                      # stopped: the repeat names the root only
        self.assertEqual(len(rec.sent), 2)
        self.assertNotIn('receiver', rec.sent[1])
        self.assertIn('root/base (MIKUMARI Primary)', rec.sent[1])
        self.step(n, 310, (5, 5), (0, 0))                      # every FPGA fresh at 0: one clear naming both
        self.step(n, 320, (5, 5), (0, 0))
        self.assertEqual(len(rec.sent), 3)
        self.assertIn('cleared on every FPGA: receiver/base (B2TT Receiver), root/base (MIKUMARI Primary)', rec.sent[2])

    def test_added_board_is_posted_at_once_and_interval_follows_the_run(self):
        rec = Recorder()
        n = sd.Notifier(rec)
        self.step(n, 0, (5, 5), (0, 1))                        # stopped: root raised
        self.step(n, 30, (5, 5), (1, 1), running=False)        # receiver added: posted at once
        self.assertEqual(len(rec.sent), 2)
        self.step(n, 60, (5, 5), (1, 1), running=True)         # run started: 60 s after the last post
        self.step(n, 89, (5, 5), (1, 1), running=True)
        self.assertEqual(len(rec.sent), 2)
        self.step(n, 90, (5, 5), (1, 1), running=True)
        self.step(n, 300, (5, 5), (1, 1), running=False)       # stopped again: 300 s after the last post
        self.assertEqual(len(rec.sent), 3)
        self.step(n, 390, (5, 5), (1, 1), running=False)
        self.assertEqual(len(rec.sent), 4)

    def test_failed_clear_is_retried(self):
        rec = Recorder()
        n = sd.Notifier(rec)
        self.step(n, 0, (5, 5), (1, 0))
        rec.ok = False
        self.step(n, 10, (5, 5), (0, 0))
        rec.ok = True
        self.step(n, 20, (5, 5), (0, 0))
        self.assertEqual(len(rec.sent), 2)
        self.assertIn('cleared', rec.sent[1])

    def test_metrics_of_the_collector(self):
        """The metrics the SEM reader writes for 23 FPGAs (fake boards) feed the notifier."""
        import io as _io
        import sys as _sys
        _sys.path.insert(0, str(ROOT / 'tests'))
        _sys.path.insert(0, str(ROOT / 'amaneq' / 'monitor'))
        import sem_monitor as sm
        from fake_busbridge import FakeBusBridgeBoard, FakeBaseOnlyBoard
        hrtdc = {f'hrtdc{i}': FakeBusBridgeBoard() for i in range(30, 37)}
        receiver, root = FakeBaseOnlyBoard(identity=0x00020006, version=0x60c4020a), FakeBaseOnlyBoard()
        for b in [*hrtdc.values(), receiver, root]:
            self.addCleanup(b.close)
        with tempfile.TemporaryDirectory() as d:
            manifest = Path(d) / 'setup.yaml'
            manifest.write_text('data_sources:\n  receiver: {endpoint: 127.0.0.1}\ntiming_root: {endpoint: 127.0.0.1}\n'
                                'operational_control:\n  boards:\n'
                                '    root: {role: root, identity_address: 0xe0100000, identity_value: 0xf1000209}\n'
                                '    receiver: {role: receiver, identity_address: 0x31600000, identity_value: 0x00020006}\n')
            cfg = {'archive_dir': d, 'manifest': str(manifest),
                   'sem': {'boards': {b: ['up', 'low'] for b in hrtdc}, 'expected_base_version': 0xc480020a,
                           'expected_mezzanine_version': 0x804c0209, 'rbcp_timeout_seconds': 0.3,
                           'base_only': {'receiver': {'role': 'receiver', 'expected_identity': 0x00020006},
                                         'root': {'role': 'root', 'expected_identity': 0xf1000209}}}}
            ports = {b: f.port for b, f in hrtdc.items()}
            ports.update(receiver=receiver.port, root=root.port)
            m = sm.SemMonitor(cfg, {b: ('127.0.0.1', ['up', 'low']) for b in hrtdc}, log=_io.StringIO(), ports=ports)

            def metric(name, value, **labels):
                return name + '{' + ','.join(f'{k}="{v}"' for k, v in sorted(labels.items())) + '} ' + str(value)
            receiver.status = 0x20
            m.read_all()
            text = m.metrics(metric)
            raised, seen = sd.uncorrectable(text, max_age=300)
            self.assertEqual((raised, len(seen)), ({'receiver/base'}, 23))
            rec = Recorder()
            n = sd.Notifier(rec)
            n.step(0, raised, False, seen, sd.kinds(text))
            self.assertIn('receiver/base (B2TT Receiver)', rec.sent[0])
            receiver.status = 0
            m.read_all()
            text = m.metrics(metric)
            n.step(10, *sd.uncorrectable(text, max_age=300)[:1], False, sd.uncorrectable(text, max_age=300)[1], sd.kinds(text))
            self.assertIn('cleared on every FPGA: receiver/base (B2TT Receiver)', rec.sent[1])


if __name__ == '__main__':
    unittest.main()
