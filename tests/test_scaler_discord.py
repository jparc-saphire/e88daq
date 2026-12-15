"""Scaler rate-jump notifier: plane sums, typical value, jump rule, run gate, grouping, re-arm and state."""
import contextlib
import importlib.util
import io
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'amaneq' / 'monitor'))
spec = importlib.util.spec_from_file_location('scaler_discord', ROOT / 'amaneq' / 'monitor' / 'scaler_discord.py')
sc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sc)

METRICS = '''e88_amaneq_monitor_last_reading_unixtime 1797300000.5
e88_amaneq_channel_info{board="a",slot="up",ch="0",mapped="1",plane="SC/M0/L0",name="SC-1"} 1
e88_amaneq_channel_info{board="a",slot="up",ch="1",mapped="1",plane="SC/M0/L0",name="SC-2"} 1
e88_amaneq_channel_info{board="a",slot="up",ch="2",mapped="0",plane="UNMAPPED",name="UNMAPPED"} 1
e88_amaneq_channel_info{board="a",slot="low",ch="0",mapped="1",plane="AC/M0/L0",name="AC-1"} 1
e88_amaneq_scaler_last_rate_hz{board="a",slot="up",ch="0"} 1000
e88_amaneq_scaler_last_rate_hz{board="a",slot="up",ch="1"} 2500.5
e88_amaneq_scaler_last_rate_hz{board="a",slot="up",ch="2"} 9e6
e88_amaneq_scaler_last_rate_hz{board="a",slot="low",ch="0"} 7
'''


class Recorder:
    def __init__(self):
        self.sent, self.ok = [], True

    def __call__(self, text):
        if self.ok:
            self.sent.append(text)
        return self.ok


def watch(rec, **kw):
    kw.setdefault('min_typical_minutes', 30)
    return sc.Watch(rec, **kw)


def feed(w, start, minutes, means, running=True):
    for m in range(start, start + minutes):
        w.step(m, dict(means), running, m * 60.0)


class ScalerDiscordTest(unittest.TestCase):
    def test_plane_sums_use_mapped_channels_only(self):
        reading, sums = sc.plane_rates(METRICS)
        self.assertEqual(reading, 1797300000.5)
        self.assertEqual(sums, {'SC/M0/L0': 3500.5, 'AC/M0/L0': 7.0})

    def test_no_alarm_before_a_typical_value_exists(self):
        rec = Recorder()
        w = watch(rec)
        feed(w, 0, 10, {'SC': 1e4})
        feed(w, 10, 5, {'SC': 1e6})
        self.assertEqual(rec.sent, [])

    def test_high_against_typical_needs_two_minutes_and_is_grouped(self):
        rec = Recorder()
        w = watch(rec)
        feed(w, 0, 40, {'SC': 1e4, 'AC': 2e4, 'TRIG': 5e4})
        w.step(40, {'SC': 5e4, 'AC': 9e4, 'TRIG': 5e4}, True, 2400)
        self.assertEqual(rec.sent, [])
        w.step(41, {'SC': 5e4, 'AC': 9e4, 'TRIG': 5e4}, True, 2460)
        self.assertEqual(len(rec.sent), 1)
        self.assertIn('SC: 50.00 kHz (5.0x typical 10.00 kHz', rec.sent[0])
        self.assertIn('AC: 90.00 kHz', rec.sent[0])
        self.assertNotIn('TRIG', rec.sent[0])
        self.assertIn('DAQ running', rec.sent[0])
        feed(w, 42, 5, {'SC': 5e4, 'AC': 9e4, 'TRIG': 5e4})
        self.assertEqual(len(rec.sent), 1)                       # held alarms are not repeated

    def test_back_to_normal_after_rearm_minutes(self):
        rec = Recorder()
        w = watch(rec, rearm=3)
        feed(w, 0, 40, {'SC': 1e4})
        feed(w, 40, 2, {'SC': 5e4})
        feed(w, 42, 3, {'SC': 1e4})
        self.assertEqual(len(rec.sent), 2)
        self.assertIn('back to normal', rec.sent[1])
        feed(w, 45, 2, {'SC': 5e4})
        self.assertEqual(len(rec.sent), 3)                       # posted again after the re-arm

    def test_jump_against_ten_minutes_only_when_beam_was_on(self):
        rec = Recorder()
        w = watch(rec, typical_factor=100)
        feed(w, 0, 40, {'SC': 1e4})
        feed(w, 40, 2, {'SC': 2.5e4})                            # 2.5x the previous ten minutes
        self.assertEqual(len(rec.sent), 1)
        self.assertIn('x the previous 10 min', rec.sent[0])
        rec2 = Recorder()
        w2 = watch(rec2, typical_factor=100)
        feed(w2, 0, 40, {'SC': 1e4})
        feed(w2, 40, 12, {'SC': 1e3})                            # beam off: below half the typical value
        feed(w2, 52, 3, {'SC': 1e4})                             # beam back: not a jump
        self.assertEqual(rec2.sent, [])

    def test_floor_and_run_gate(self):
        rec = Recorder()
        w = watch(rec)
        feed(w, 0, 40, {'AC': 10})
        feed(w, 40, 3, {'AC': 500})                              # 50x but below the 1 kHz floor
        self.assertEqual(rec.sent, [])
        rec = Recorder()
        w = watch(rec)
        feed(w, 0, 40, {'SC': 1e4})
        w.step(40, {'SC': 1e4}, False, 40 * 60.0)                # run stopped at minute 39
        feed(w, 90, 2, {'SC': 5e4}, running=False)               # within the hour: posted
        self.assertEqual(len(rec.sent), 1)
        self.assertIn('ran within the hour', rec.sent[0])
        feed(w, 93, 10, {'SC': 1e4}, running=False)
        feed(w, 200, 2, {'SC': 5e4}, running=False)              # more than an hour after: not posted
        self.assertEqual(len(rec.sent), 2)                       # the second is the back-to-normal message
        self.assertIn('back to normal', rec.sent[1])

    def test_failed_post_is_retried(self):
        rec = Recorder()
        w = watch(rec)
        feed(w, 0, 40, {'SC': 1e4})
        rec.ok = False
        feed(w, 40, 2, {'SC': 5e4})
        rec.ok = True
        feed(w, 42, 1, {'SC': 5e4})
        self.assertEqual(len(rec.sent), 1)

    def test_typical_values_survive_a_restart(self):
        with tempfile.TemporaryDirectory() as d:
            state = Path(d) / 'state.json'
            rec = Recorder()
            w = watch(rec, state=state)
            feed(w, 0, 40, {'SC': 1e4})
            rec2 = Recorder()
            w2 = watch(rec2, state=state)
            self.assertEqual(w2.typical('SC', 40), 1e4)
            feed(w2, 40, 2, {'SC': 5e4})
            self.assertEqual(len(rec2.sent), 1)

    def test_test_post_prints_without_apply(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(sc.main(['--metrics', 'http://127.0.0.1:9/m', '--data-dir', '/x', '--state', '/x/s',
                                      '--test-post']), 0)
        self.assertIn('test message', out.getvalue())


if __name__ == '__main__':
    unittest.main()
