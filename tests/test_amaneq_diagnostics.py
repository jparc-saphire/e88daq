"""Parameter mapping and HBF continuity tests use synthetic wiring and synthetic FileSink frames."""
import importlib.util
from ipaddress import IPv4Address
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'amaneq/monitor'))
from parameter_map import ParameterMap
from heartbeat_monitor import Tracker
from heartbeat_metrics import render_heartbeat
spec = importlib.util.spec_from_file_location('diagnostic_monitor', ROOT / 'amaneq/monitor/amaneq-monitor.py')
mon = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mon)


class ParameterMapTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)
        self.index = self.d / 'index.txt'
        self.index.write_text('#! format param_index v1\n#! run_series test\ndetector_def 0 99 yes detectors.txt\nchannel_map 0 99 yes channels.txt\n')
        (self.d / 'detectors.txt').write_text('#! format detector_def v1\nSC 0 0 2 2 LT test\n')
        self.map = '#! format channel_map v1\n#! valid_runs 0 99\n192.0.2.1 0 SC 0 0 0 0 TEST-U\n192.0.2.1 32 SC 0 0 0 1 TEST-D\n'
        (self.d / 'channels.txt').write_text(self.map)

    def test_bind_explicit_offsets_and_keep_unmapped_channels(self):
        p = ParameterMap(self.index, 10)
        labels = p.bind({'a': ('192.0.2.1', ['up', 'low'])}, {'up': 0, 'low': 32})
        self.assertEqual(labels['a', 'up', 0]['name'], 'TEST-U')
        self.assertEqual(labels['a', 'low', 0]['name'], 'TEST-D')
        self.assertIsNone(labels['a', 'up', 1])
        swapped = p.bind({'a': ('192.0.2.1', ['up'])}, {'up': 32, 'low': 0})
        self.assertEqual(swapped['a', 'up', 0]['name'], 'TEST-D')
        self.assertEqual(len(p.info['sha256']), 3)

    def test_run_and_overlapping_index_ranges(self):
        with self.assertRaisesRegex(ValueError, 'not covered'):
            ParameterMap(self.index, 100)
        with open(self.index, 'a') as out:
            out.write('channel_map 99 100 yes channels.txt\n')
        with self.assertRaisesRegex(ValueError, 'overlapping'):
            ParameterMap(self.index, 10)

    def test_duplicate_physical_or_logical_channels_rejected(self):
        for text in [self.map.replace('192.0.2.1 32', '192.0.2.1 0'), self.map.replace('0 1 TEST-D', '0 0 OTHER')]:
            (self.d / 'channels.txt').write_text(text)
            with self.assertRaises(ValueError):
                ParameterMap(self.index, 10)

    def test_unassigned_is_explicit_and_half_unassigned_rejected(self):
        (self.d / 'channels.txt').write_text(self.map.replace('192.0.2.1 32', '- -'))
        with self.assertRaises(ValueError):
            ParameterMap(self.index, 10)
        self.assertEqual(ParameterMap(self.index, 10, allow_unassigned=True).unassigned, 1)
        (self.d / 'channels.txt').write_text(self.map.replace('192.0.2.1 32', '- 32'))
        with self.assertRaises(ValueError):
            ParameterMap(self.index, 10, allow_unassigned=True)

    def test_bad_numbers_geometry_and_offsets_rejected(self):
        for text in [self.map.replace(' 32 ', ' 032 '), self.map.replace(' 32 ', ' 64 '), self.map.replace('0 1 TEST-D', '2 1 TEST-D')]:
            (self.d / 'channels.txt').write_text(text)
            with self.assertRaises(ValueError):
                ParameterMap(self.index, 10)
        (self.d / 'channels.txt').write_text(self.map)
        with self.assertRaises(ValueError):
            ParameterMap(self.index, 10).bind({'a': ('192.0.2.1', ['up'])}, {'up': 0, 'low': 0})

    def test_parameter_identity_exported_without_changing_raw_metrics(self):
        labels = ParameterMap(self.index, 10).bind({'a': ('192.0.2.1', ['up', 'low'])}, {'up': 0, 'low': 32})
        state = {('a', 'up'): mon.Mezzanine(), ('a', 'low'): mon.Mezzanine()}
        rendered = mon.render(state, {'heartbeat_seconds': 0.000524288, 'period_seconds': 4.24}, {'cycles': {}}, labels)
        self.assertIn('name="TEST-U"', rendered)
        self.assertEqual(sum(line.startswith('e88_amaneq_channel_info{') for line in rendered.splitlines()), 64)
        self.assertEqual(sum('mapped="0"' in line for line in rendered.splitlines()), 62)
        self.assertIn('e88_amaneq_scaler_hits_total{board="a",slot="up",ch="0"} 0', rendered)


class HeartbeatTrackerTest(unittest.TestCase):
    def test_late_recovery_and_duplicate(self):
        t = Tracker(2, 100)
        for n in [0, 2, 1, 1, 3]:
            t.observe(n)
        self.assertEqual(t.counts['missing'], 0)
        self.assertEqual(t.counts['recovered'], 1)
        self.assertEqual(t.counts['duplicates'], 1)
        self.assertEqual(len(t.pending), 0)

    def test_missing_is_only_finalized_after_window(self):
        t = Tracker(2, 100)
        t.observe(10)
        t.observe(12)
        self.assertEqual((t.counts['missing'], len(t.pending)), (0, 1))
        t.observe(14)
        self.assertEqual((t.counts['missing'], len(t.pending)), (1, 1))

    def test_counter_wrap_is_consecutive(self):
        t = Tracker(2, 100)
        for n in [(1 << 24) - 2, (1 << 24) - 1, 0, 1]:
            t.observe(n)
        self.assertEqual(t.counts['missing'] + t.counts['discontinuities'], 0)

    def test_large_jump_or_restart_is_not_millions_of_missing_frames(self):
        for sequence in [[1000, 0], [0, 1000]]:
            t = Tracker(2, 100)
            for n in sequence:
                t.observe(n)
            self.assertEqual(t.counts['discontinuities'], 1)
            self.assertEqual(t.counts['missing'], 0)

    def test_memory_stays_bounded_across_large_gap(self):
        t = Tracker(4, 100)
        t.observe(0)
        t.observe(90)
        self.assertEqual(t.counts['missing'], 85)
        self.assertEqual(len(t.pending), 4)
        for n in range(91, 200):
            t.observe(n)
        self.assertLessEqual(len(t.seen), 5)
        self.assertEqual(t.counts['missing'], 89)

    def test_missing_or_invalid_diagnostics_is_not_zero_loss(self):
        metric = lambda name, value, **labels: name + ' ' + str(value)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'state.json'
            text = render_heartbeat(path, {}, metric)
            self.assertIn('e88_amaneq_heartbeat_source_ok 0', text)
            self.assertNotIn('e88_amaneq_heartbeat_missing_total', text)
            path.write_text('{"schema":1,"status":"running","updated_unix":0,"streams":{}}')
            self.assertIn('e88_amaneq_heartbeat_source_ok 1', render_heartbeat(path, {}, metric))


READER = os.environ.get('AMQ_HEARTBEAT_IDS')


@unittest.skipUnless(READER, 'set AMQ_HEARTBEAT_IDS to the built format-library reader')
class FormatReaderTest(unittest.TestCase):
    def test_unfiltered_synthetic_file_to_atomic_snapshot(self):
        with tempfile.TemporaryDirectory() as d:
            path, output = Path(d) / 'input.dat', Path(d) / 'diagnostics.json'
            hbf = lambda ids: struct.pack('<QIHH', 0x0054414542545248, 16 + len(ids) * 8, 16, 0) + b''.join(struct.pack('<Q', (0x1C << 58) | n) for n in ids)
            parts = [hbf([10]), hbf([12, 12]), hbf([12]), hbf([13])]
            body = b''.join(parts)
            fem = int(IPv4Address('192.0.2.1'))
            stf = struct.pack('<QIHHIIIIQQ', 0x00454D4954425553, 48 + len(body), 48, 0, 7, 2, fem, 4, 0, 0) + body
            path.write_bytes(struct.pack('<QIHHII', 0x004D5246454D4954, 24 + len(stf), 24, 0, 7, 1) + stf)
            command = [sys.executable, str(ROOT / 'amaneq/monitor/heartbeat_monitor.py'), '--reader', READER,
                       '--input', str(path), '--output', str(output), '--reorder-window', '1', '--unfiltered-input']
            subprocess.run(command, check=True, capture_output=True, text=True, timeout=10)
            result = json.loads(output.read_text())
            counts = result['streams'][str(fem)]
            self.assertEqual(result['status'], 'done')
            self.assertEqual(counts['observed'], 4)  # repeated delimiters inside one HBF are one record
            self.assertEqual(counts['duplicates'], 1)
            self.assertEqual(counts['missing'], 1)
            self.assertEqual(counts['invalid_frames'], 0)
            text = render_heartbeat(output, {'a': ('192.0.2.1', ['up'])}, mon._metric)
            self.assertIn('e88_amaneq_heartbeat_missing_total{board="a"} 1', text)
            self.assertIn('e88_amaneq_heartbeat_source_running 0', text)


if __name__ == '__main__':
    unittest.main()
