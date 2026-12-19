import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'nestdaq/lib'))
import run_settings as m


class RunSettingsTests(unittest.TestCase):
    def test_write_and_read(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'run-settings.txt'
            m.write(p, 'sc-mrpc', 30)
            self.assertEqual(m.read(p), {'kind': 'sc-mrpc', 'prescale': 30})
            m.write(p, 'sc-mrpc-pairs', 30)
            self.assertEqual(m.read(p), {'kind': 'sc-mrpc-pairs', 'prescale': 30})
            m.write(p, 'scmrpcslim', 30)  # the first name is read as the current one
            self.assertEqual(m.read(p), {'kind': 'sc-mrpc-pairs', 'prescale': 30})
            m.write(p, 'e16-sc', 40)
            self.assertEqual(m.read(p), {'kind': 'e16-sc', 'prescale': 40})
            m.write(p, 'b2tt-sc-qa', 100)
            self.assertEqual(m.read(p), {'kind': 'b2tt-sc-qa', 'prescale': 100})
            m.write(p, 'b2tt-sc-win', 100)
            self.assertEqual(m.read(p), {'kind': 'b2tt-sc-win', 'prescale': 100})
            m.write(p, 'b2tt-sc', 40)
            self.assertEqual(m.read(p), {'kind': 'b2tt-sc', 'prescale': 40})
            m.write(p, 'trigger', 20)
            self.assertEqual(m.read(p), {'kind': 'trigger', 'prescale': 20})
            m.write(p, 'prescale', 10)
            self.assertEqual(p.read_text(), 'kind prescale\nprescale 10\n')
            self.assertEqual(m.read(p), {'kind': 'prescale', 'prescale': 10})
            m.write(p, 'off', 10)
            self.assertEqual(m.read(p)['kind'], 'off')
            self.assertEqual(sorted(x.name for x in Path(d).iterdir()), ['run-settings.txt'])  # no temporary left

    def test_parse_initial(self):
        self.assertEqual(m.parse_initial('sc-mrpc:50'), ('sc-mrpc', 50))
        self.assertEqual(m.parse_initial('scmrpc:5'), ('sc-mrpc', 5))  # the first name
        self.assertEqual(m.parse_initial('off:1'), ('off', 1))
        for bad in ('sc', 'sc:', 'sc:0', 'sc:010', 'sc:-1', 'sc:x', 'bogus:3', ':3', 'sc:1000000001'):
            with self.assertRaises(ValueError, msg=bad):
                m.parse_initial(bad)

    def test_starting_settings(self):
        self.assertEqual(m.starting_settings('sc', 100, None, True), ('sc', 100, None))
        self.assertEqual(m.starting_settings('sc', 100, 'sc-mrpc:50', True), ('sc-mrpc', 50, None))
        self.assertEqual(m.starting_settings('prescale', 100, 'off:1', False), ('off', 1, None))
        self.assertEqual(m.starting_settings('prescale', 100, 'prescale:20', False), ('prescale', 20, None))
        kind, prescale, note = m.starting_settings('prescale', 100, 'sc:50', False)  # needs the parameters
        self.assertEqual((kind, prescale), ('prescale', 100)); self.assertIn('needs --e88-param', note)
        kind, prescale, note = m.starting_settings('sc', 100, 'garbage', True)
        self.assertEqual((kind, prescale), ('sc', 100)); self.assertIn('ignored', note)

    def test_rejected_values(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'run-settings.txt'
            for kind, prescale in (('none', 10), ('sc', 0), ('sc', -1), ('sc', True), ('sc', '10'), ('sc', 10**9 + 1)):
                with self.assertRaises(ValueError):
                    m.write(p, kind, prescale)
            self.assertFalse(p.exists())
            for text in ('kind sc\nprescale 010\n', 'kind sc\nprescale x\n', 'kind sc\n', 'kind sc\nwindow 5\nprescale 1\n'):
                p.write_text(text)
                with self.assertRaises(ValueError):
                    m.read(p)


if __name__ == '__main__':
    unittest.main()
