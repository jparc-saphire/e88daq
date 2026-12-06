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

if __name__ == "__main__":
    unittest.main()
