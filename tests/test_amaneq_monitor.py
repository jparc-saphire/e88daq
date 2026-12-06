"""Tests of amaneq/monitor: the collector (with a fake reader) and, when built, the C++ reader (with a fake board)."""
import fcntl
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import textwrap
import threading
import unittest
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tests'))
spec = importlib.util.spec_from_file_location('amaneq_monitor', ROOT / 'amaneq' / 'monitor' / 'amaneq-monitor.py')
mon = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mon)

HB = 2 ** 16 / 125e6


def words(realtime, hits=0, throttle=0):
    w = [0] * 50
    w[mon.SYSTEM_OFFSET + mon.REALTIME] = realtime % mon.WRAP
    w[mon.SYSTEM_OFFSET + mon.DAQRUN] = realtime % mon.WRAP
    w[mon.SYSTEM_OFFSET + mon.THROTTLE['out']] = throttle % mon.WRAP
    for ch in range(32):
        w[mon.HIT_OFFSET + ch] = (hits * (ch + 1)) % mon.WRAP
    return w


def reading(t_s, realtime, hits=0, throttle=0):
    return {'ok': True, 'n': 50, 'latch_unix_ns': int(t_s * 1e9), 'words': words(realtime, hits, throttle), 'seconds': 0.1}


class MezzanineTest(unittest.TestCase):
    def test_first_then_increase_with_wrap(self):
        m = mon.Mezzanine()
        period = 4.2401
        ticks = round(period / HB)
        start = mon.WRAP - 100                       # RealTime and hits wrap during the second interval
        self.assertEqual(m.update(reading(0, start, hits=start), HB), 'first')
        self.assertEqual(m.update(reading(period, start + ticks, hits=start + 1000), HB), 'ok')
        self.assertEqual(m.hits[0], 1000)
        self.assertEqual(m.hits[1], 2000)
        self.assertEqual(m.system[mon.REALTIME], ticks)
        self.assertAlmostEqual(m.last_rate[0], 1000 / (ticks * HB))

    def test_reset_is_not_added(self):
        m = mon.Mezzanine()
        m.update(reading(0, 10_000_000, hits=500), HB)
        self.assertEqual(m.update(reading(4.24, 100, hits=5), HB), 'reset')   # counters went back: modulo gives ~2^32
        self.assertEqual(m.hits[0], 0)
        self.assertEqual(m.resets, 1)
        self.assertEqual(m.update(reading(8.48, 100 + round(4.24 / HB), hits=15), HB), 'ok')
        self.assertEqual(m.hits[0], 10)

    def test_gap_is_not_added(self):
        m = mon.Mezzanine()
        m.update(reading(0, 0), HB)
        self.assertEqual(m.update(reading(200, round(200 / HB), hits=7), HB, max_interval=100), 'gap')
        self.assertEqual(m.hits[0], 0)

    def test_errors_keep_previous_reading(self):
        m = mon.Mezzanine()
        m.update(reading(0, 0), HB)
        self.assertEqual(m.update({'ok': False, 'error': 'rbcp_resent', 'seconds': 1.0}, HB), 'rbcp_resent')
        self.assertEqual(m.ok, 0)
        self.assertEqual(m.update({'ok': True, 'n': 49, 'words': [0] * 49, 'latch_unix_ns': 1}, HB), 'bad_word_count')
        self.assertEqual(m.update(reading(8.48, round(8.48 / HB), hits=3), HB), 'ok')
        self.assertEqual(m.hits[0], 3)
        self.assertEqual(m.results, {'first': 1, 'rbcp_resent': 1, 'bad_word_count': 1, 'ok': 1})

    def test_failure_removes_stale_instantaneous_rate(self):
        m = mon.Mezzanine()
        m.update(reading(0, 0), HB)
        m.update(reading(4.24, round(4.24 / HB), hits=10), HB)
        self.assertIsNotNone(m.last_rate)
        m.update({'ok': False, 'error': 'reader_timeout'}, HB)
        self.assertIsNone(m.last_rate)
        self.assertEqual(m.hits[0], 10)

    def test_invalid_words_do_not_replace_baseline(self):
        m = mon.Mezzanine()
        m.update(reading(0, 0), HB)
        row = reading(4.24, round(4.24 / HB), hits=10)
        row['words'][18] = -1
        self.assertEqual(m.update(row, HB), 'bad_reading')
        self.assertEqual(m.update(reading(8.48, round(8.48 / HB), hits=20), HB), 'ok')
        self.assertEqual(m.hits[0], 20)


FAKE_READER = textwrap.dedent('''\
    #!/usr/bin/env python3
    import json, os, sys, time
    state = os.environ["FAKE_READER_STATE"]
    ip, slots = sys.argv[1], sys.argv[2].split(",")
    path = state + "." + ip
    k = int(open(path).read()) if os.path.exists(path) else 0
    open(path, "w").write(str(k + 1))
    for s in slots:
        if ip == "10.0.0.2" and s == "low":
            print(json.dumps({"slot": s, "ok": False, "error": "rbcp_read_failed", "rbcp": 7, "seconds": 0.5}))
            continue
        rt = k * 8088
        w = [0] * 50; w[2] = rt; w[3] = rt; w[9] = k * 10   # [2 + 7] MikuError
        for ch in range(32): w[18 + ch] = k * 100 * (ch + 1)
        print(json.dumps({"slot": s, "ok": True, "latch_unix_ns": int(1e18) + int(k * 8088 * 2 ** 16 / 125e6 * 1e9),
                          "latch_reply": 0, "n": 50, "words": w, "rbcp": 1224, "seconds": 0.2}))
''')


class CollectorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = pathlib.Path(self.tmp.name)
        (d / 'setup.yaml').write_text(textwrap.dedent('''\
            data_sources:
              hrtdc-a: {endpoint: 10.0.0.1}
              hrtdc-b: {endpoint: 10.0.0.2}
              receiver: {endpoint: 10.0.0.9}
            operational_control:
              boards:
                hrtdc-a: {role: hrtdc}
                hrtdc-b: {role: hrtdc}
                receiver: {role: receiver}
            '''))
        (d / 'mezzanines.yaml').write_text(textwrap.dedent('''\
            boards:
              hrtdc-a: {slots: [up, low], inversion: 0}
              hrtdc-b: {slots: [up, low], inversion: 0}
            '''))
        reader = d / 'reader.py'
        reader.write_text(FAKE_READER)
        reader.chmod(0o755)
        (d / 'monitor.yaml').write_text(textwrap.dedent(f'''\
            manifest: setup.yaml
            mezzanines: mezzanines.yaml
            reader: reader.py
            period_seconds: 4.24
            archive_dir: archive
            lock: board.lock
            listen: 127.0.0.1:0
            '''))
        os.environ['FAKE_READER_STATE'] = str(d / 'state')
        self.d = d
        self.cfg = mon.load_config(d / 'monitor.yaml')
        self.boards = mon.boards_of(self.cfg)

    def tearDown(self):
        self.tmp.cleanup()

    def test_boards_from_manifest_and_mezzanines(self):
        self.assertEqual(self.boards, {'hrtdc-a': ('10.0.0.1', ['up', 'low']), 'hrtdc-b': ('10.0.0.2', ['up', 'low'])})

    def test_cycles_archive_and_metrics(self):
        m = mon.Monitor(self.cfg, self.boards)
        for k in range(3):
            path = m.archive(m.cycle(k))
        lines = [json.loads(x) for x in path.read_text().splitlines()]
        self.assertEqual(len(lines), 3)
        self.assertEqual(lines[2]['results'], {'hrtdc-a/up': 'ok', 'hrtdc-a/low': 'ok', 'hrtdc-b/up': 'ok', 'hrtdc-b/low': 'rbcp_read_failed'})
        self.assertEqual(lines[0]['boards']['hrtdc-a']['up']['words'][18], 0)
        text = m.metrics()
        self.assertIn('e88_amaneq_scaler_hits_total{board="hrtdc-a",slot="up",ch="0"} 200', text)
        self.assertIn('e88_amaneq_scaler_hits_total{board="hrtdc-a",slot="low",ch="31"} 6400', text)
        self.assertIn('e88_amaneq_scaler_read_ok{board="hrtdc-b",slot="low"} 0', text)
        self.assertIn('e88_amaneq_scaler_reads_total{board="hrtdc-b",slot="low",result="rbcp_read_failed"} 3', text)
        self.assertIn('e88_amaneq_scaler_mikumari_errors_total{board="hrtdc-a",slot="up"} 20', text)
        self.assertIn('e88_amaneq_monitor_cycles_total{result="read"} 3', text)
        rate = [x for x in text.splitlines() if x.startswith('e88_amaneq_scaler_last_rate_hz{board="hrtdc-a",slot="up",ch="0"}')]
        self.assertAlmostEqual(float(rate[0].split()[-1]), 100 / (8088 * HB), places=3)
        realtime = [x for x in text.splitlines() if x.startswith('e88_amaneq_scaler_realtime_seconds_total{board="hrtdc-a",slot="up"}')]
        self.assertAlmostEqual(float(realtime[0].split()[-1]), 2 * 8088 * HB, places=6)

    def test_lock_held_skips_without_reading(self):
        m = mon.Monitor(self.cfg, self.boards)
        with open(self.cfg['lock'], 'a+') as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            record = m.cycle(0)
        self.assertEqual(record['skipped'], 'lock_busy')
        self.assertFalse(list(self.d.glob('state.*')))          # the reader was not started
        self.assertIn('e88_amaneq_monitor_cycles_total{result="lock_busy"} 1', m.metrics())


    def test_posix_lock_held_skips_and_releases_partial_flock(self):
        m = mon.Monitor(self.cfg, self.boards)
        code = ('import fcntl,sys; f=open(sys.argv[1], "a+"); '
                'fcntl.lockf(f,fcntl.LOCK_EX); print("HELD",flush=True); input()')
        proc = subprocess.Popen([sys.executable, '-c', code, self.cfg['lock']],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(proc.stdout.readline().strip(), 'HELD')
            self.assertEqual(m.cycle(0)['skipped'], 'lock_busy')
            self.assertFalse(list(self.d.glob('state.*')))
            with open(self.cfg['lock'], 'a+') as probe:
                fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            proc.communicate('\n', timeout=5)
        self.assertNotIn('skipped', m.cycle(1))

    def test_config_rejects_unsafe_numbers_and_nonlocal_listener(self):
        for key, value in [('heartbeat_seconds', 0), ('period_seconds', '.nan'),
                           ('reader_timeout_seconds', '.inf'), ('max_interval_seconds', -1),
                           ('listen', '0.0.0.0:0')]:
            with self.subTest(key=key):
                path = self.d / 'bad.yaml'
                path.write_text((self.d / 'monitor.yaml').read_text() + f'\n{key}: {value}\n')
                with self.assertRaises(ValueError):
                    mon.load_config(path)

    def test_control_tools_refuse_the_monitors_lock_before_board_access(self):
        import importlib.util
        from unittest.mock import patch
        spec = importlib.util.spec_from_file_location('daqctl_lock_test', ROOT / 'run-control/daqctl.py')
        daq = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(daq)
        with open(self.cfg['lock'], 'a+') as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            with patch.object(daq, 'inspect') as inspect:
                rc = daq.main(['status', '--manifest', str(ROOT / 'config/setup.yaml.example'),
                               '--reader', 'unused', '--out', str(self.d / 'daq-out'),
                               '--board-lock', self.cfg['lock']])
                self.assertEqual(rc, 2)
                inspect.assert_not_called()
            with patch.object(mon.mznctl, 'survey') as survey:
                rc = mon.mznctl.main(['survey', '--manifest', self.cfg['manifest'],
                                     '--config', self.cfg['mezzanines'], '--reader', 'unused',
                                     '--out', str(self.d / 'mzn-out'), '--board-lock', self.cfg['lock']])
                self.assertEqual(rc, 2)
                survey.assert_not_called()
        with mon.mznctl.board_access_lock(self.cfg['lock']):
            pass  # Both failing commands released their descriptors.

    def test_reader_missing_and_timeout(self):
        self.assertEqual(mon.read_board(str(self.d / 'none'), '10.0.0.1', ['up'], 1)['up']['error'][:19], 'reader_not_started:')
        slow = self.d / 'slow.sh'
        slow.write_text('#!/bin/sh\nsleep 5\n')
        slow.chmod(0o755)
        self.assertEqual(mon.read_board(str(slow), '10.0.0.1', ['up', 'low'], 0.2)['low']['error'], 'reader_timeout')

    def test_grid_and_overrun(self):
        now = [0.0]
        m = mon.Monitor(self.cfg, self.boards, clock=lambda: now[0])
        starts = []
        stop = threading.Event()

        def cycle(k):
            starts.append((k, now[0]))
            now[0] += 0.3 if k != 1 else 9.0        # cycle 1 runs long: cycles 2 and 3 are missed
            if k >= 4:
                stop.set()
            return {'unix': 0, 'cycle': k}
        m.cycle = cycle
        m.archive = lambda record: None
        m.run(stop, sleep=lambda s: now.__setitem__(0, now[0] + s))
        self.assertEqual([k for k, _ in starts], [0, 1, 4])
        for k, t in starts:
            self.assertAlmostEqual(t, k * 4.24)
        self.assertEqual(m.info['cycles'], {'overrun': 2})

    def test_http(self):
        m = mon.Monitor(self.cfg, self.boards)
        m.cycle(0)
        server = mon.serve_metrics(m, '127.0.0.1:0')
        try:
            url = f'http://127.0.0.1:{server.server_address[1]}/metrics'
            with urllib.request.urlopen(url, timeout=5) as response:
                body = response.read().decode()
            self.assertIn('# TYPE e88_amaneq_scaler_hits_total counter', body)
        finally:
            server.shutdown()
            server.server_close()
            m.pool.shutdown()


READER = os.environ.get('AMQ_MZN_SCALER')


@unittest.skipUnless(READER, 'set AMQ_MZN_SCALER to a built amq-mzn-scaler to test the reader')
class ReaderTest(unittest.TestCase):
    def setUp(self):
        from fake_busbridge import FakeBusBridgeBoard
        self.board = FakeBusBridgeBoard()
        self.up, self.low = self.board.mezzanines[3], self.board.mezzanines[4]
        self.up.counters = [0x01020304 + i for i in range(50)]
        self.low.counters = [0xfffffff0 - i for i in range(50)]

    def tearDown(self):
        self.board.close()

    def read(self, slots='up,low'):
        p = subprocess.run([READER, '127.0.0.1', slots, str(self.board.port)], capture_output=True, text=True, timeout=30)
        return p.returncode, {r['slot']: r for r in map(json.loads, p.stdout.splitlines())}

    def test_reads_both_slots_without_writing(self):
        rc, rows = self.read()
        self.assertEqual(rc, 0)
        self.assertEqual(rows['up']['words'], self.up.counters)
        self.assertEqual(rows['low']['words'], self.low.counters)
        self.assertEqual(rows['up']['rbcp'], 6 * (2 + 1 + 50 * 4 + 1))
        self.assertEqual((self.up.latches, self.low.latches), (1, 1))
        self.assertEqual(self.up.writes + self.low.writes, [])
        self.assertEqual(self.up.fifo + self.low.fifo, [])

    def test_fifo_not_empty_is_emptied_by_reading_and_not_latched(self):
        self.low.fifo = [7, 8, 9]
        rc, rows = self.read()
        self.assertEqual(rc, 1)
        self.assertEqual(rows['low']['error'], 'fifo_not_empty')
        self.assertTrue(rows['up']['ok'])
        self.assertEqual((self.low.latches, self.low.fifo, self.low.writes), (0, [], []))


    def test_wrong_word_count_never_latches(self):
        self.up.counters = [0] * 49
        rc, rows = self.read('up')
        self.assertEqual(rc, 1)
        self.assertEqual(rows['up']['error'], 'bad_word_count')
        self.assertEqual(self.up.latches, 0)
        self.assertEqual(self.up.writes, [])

    def test_duplicate_slots_rejected_before_access(self):
        rc, rows = self.read('up,up')
        self.assertEqual(rc, 2)
        self.assertFalse(rows)
        self.assertEqual(self.board.packets, 0)

    def test_resent_packet_fails_the_slot(self):
        self.board.drop = {50}          # in the first slot's FIFO reading; the library resends after 1 s
        rc, rows = self.read('up')
        self.assertEqual(rc, 1)
        self.assertEqual(rows['up']['error'], 'rbcp_resent')
        self.assertEqual(self.up.writes, [])


if __name__ == '__main__':
    unittest.main()
