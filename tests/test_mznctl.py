import importlib.util
import json
import pathlib
import tempfile
import unittest

spec = importlib.util.spec_from_file_location('mznctl', pathlib.Path(__file__).resolve().parents[1] / 'amaneq' / 'mznctl.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

WOTOT, TOT = 0x804d0209, 0x804c0209


class FakeMezzanines:
    """Stands in for read_mzn_register / write_mzn_register: {(ip, slot): {address: value}}."""
    def __init__(self, state):
        self.state, self.calls = state, []
    def __call__(self, command):
        self.calls.append(list(map(str, command)))
        tool, ip, slot, address = command[0], command[1], command[2], int(command[3], 16)
        label = m.SLOT_NAMES[slot]
        regs = self.state[(ip, slot)]
        if tool == 'read':
            value = regs[address]
            return f'#D: Read register ({label}): {value} (0x{value:x})\n'
        regs[address] = int(command[4], 16)
        return f'#D: Write register ({label}): {regs[address]} (0x{regs[address]:x})\n'


def board_state(version=WOTOT, control=0x3):
    return {m.VERSION_ADDRESS: version, m.CONTROL_ADDRESS: control}


def write_files(d, config):
    d = pathlib.Path(d)
    (d / 'setup.yaml').write_text('data_sources:\n  h30: {endpoint: 192.0.2.30}\n  h36: {endpoint: 192.0.2.36}\noperational_control:\n  boards:\n    root: {role: root}\n    h30: {role: hrtdc}\n    h36: {role: hrtdc}\n')
    (d / 'mzn.yaml').write_text(config)
    return str(d / 'setup.yaml'), str(d / 'mzn.yaml')


CONFIG = 'expected_version: 0x804d0209\nboards:\n  h30: {inversion: 1}\n  h36: {slots: [up], inversion: 0}\n'


class ConfigTests(unittest.TestCase):
    def test_load(self):
        with tempfile.TemporaryDirectory() as d:
            _, cfg = write_files(d, CONFIG)
            c = m.load_config(cfg)
        self.assertEqual(c['boards']['h30'], {'up': {'inversion': 1}, 'low': {'inversion': 1}})
        self.assertEqual(c['boards']['h36'], {'up': {'inversion': 0}})
        self.assertEqual(c['expected_version'], WOTOT)

    def test_bad_slot_and_value_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            for text in ('boards:\n  h30: {slots: [middle]}\n', 'boards:\n  h30: {inversion: 2}\n', 'boards:\n  h30: {slots: [up], inversion: {low: 1}}\n'):
                _, cfg = write_files(d, text)
                with self.assertRaises(ValueError):
                    m.load_config(cfg)


class MismatchedTests(unittest.TestCase):
    def test_only_inversions_that_writing_can_set(self):
        config = {'expected_version': None, 'boards': {'a': {'up': {'inversion': 1}, 'low': {'inversion': 0}}, 'b': {'up': {'inversion': 1}, 'low': {'inversion': None}}}}
        row = lambda inv, fw='wotot': {'version': '0x%08x' % (WOTOT if fw == 'wotot' else TOT), 'firmware': fw, 'control': 4 * inv, 'inversion': inv}
        found = {'a': {'up': row(0), 'low': row(1)}, 'b': {'up': row(0, 'tot'), 'low': row(1)}}
        self.assertEqual(m.mismatched(found, config), [('a', 'up'), ('a', 'low')])
        self.assertEqual(len(m.evaluate(found, config)[0]), 3)


class SurveyTests(unittest.TestCase):
    def test_survey_reads_only(self):
        with tempfile.TemporaryDirectory() as d:
            setup, cfg = write_files(d, CONFIG)
            fake = FakeMezzanines({('192.0.2.30', 'up'): board_state(control=0x7), ('192.0.2.30', 'low'): board_state(TOT), ('192.0.2.36', 'up'): board_state()})
            c = m.load_config(cfg)
            found = m.survey(lambda cmd: fake(['read'] + cmd[1:]), 'reader', m.endpoints_of(setup), c)
        self.assertEqual(found['h30']['up'], {'version': '0x804d0209', 'firmware': 'wotot', 'control': 7, 'inversion': 1})
        self.assertEqual(found['h30']['low']['firmware'], 'ToT')
        problems, warnings = m.evaluate(found, c)
        self.assertEqual(len(problems), 1)          # ToT firmware cannot invert
        self.assertIn('h30/low', problems[0])
        self.assertEqual(len(warnings), 1)          # and it is not the expected version
        self.assertTrue(all(call[0] == 'read' for call in fake.calls))

    def test_error_pattern_is_refused(self):
        with self.assertRaises(m.MznError):
            m.read_register(lambda cmd: '#D: Read register (MZN-U): 4008636142 (0xeeeeeeee)\n', 'r', 'ip', 'up', 0x2010, 1)


class ApplyTests(unittest.TestCase):
    def run_main(self, action, state, config=CONFIG, extra=()):
        with tempfile.TemporaryDirectory() as d:
            setup, cfg = write_files(d, config)
            fake = FakeMezzanines(state)
            rc = m.main([action, '--manifest', setup, '--config', cfg, '--reader', 'read', '--writer', 'write', '--out', d + '/out'] + list(extra), run=fake)
            report = json.loads(pathlib.Path(d + '/out/report.json').read_text())
        return rc, report, fake

    def test_set_changes_bit2_only(self):
        state = {('192.0.2.30', 'up'): board_state(control=0x2), ('192.0.2.30', 'low'): board_state(control=0x3), ('192.0.2.36', 'up'): board_state(control=0x0)}
        rc, report, fake = self.run_main('set', state, extra=['--yes'])
        self.assertEqual(rc, 0, report)
        self.assertEqual(state[('192.0.2.30', 'up')][m.CONTROL_ADDRESS], 0x6)
        self.assertEqual(state[('192.0.2.30', 'low')][m.CONTROL_ADDRESS], 0x7)
        self.assertEqual(state[('192.0.2.36', 'up')][m.CONTROL_ADDRESS], 0x0)      # configured 0: read back, nothing to write
        self.assertEqual(len([c for c in fake.calls if c[0] == 'write']), 2)
        self.assertEqual([w['read_back'] for w in report['written']], [0x6, 0x7, 0x0])      # every configured mezzanine, none left out

    def test_set_clears_bit2_and_skips_unchanged(self):
        state = {('192.0.2.30', 'up'): board_state(control=0x7), ('192.0.2.30', 'low'): board_state(control=0x1), ('192.0.2.36', 'up'): board_state()}
        rc, report, fake = self.run_main('set', state, config='boards:\n  h30: {inversion: 0}\n  h36: {slots: [up], inversion: 0}\n', extra=['--yes'])
        self.assertEqual(rc, 0)
        self.assertEqual(state[('192.0.2.30', 'up')][m.CONTROL_ADDRESS], 0x3)
        self.assertEqual(len([c for c in fake.calls if c[0] == 'write']), 1)

    def test_set_refuses_tot_firmware_before_writing(self):
        state = {('192.0.2.30', 'up'): board_state(TOT), ('192.0.2.30', 'low'): board_state(), ('192.0.2.36', 'up'): board_state()}
        rc, report, fake = self.run_main('set', state, extra=['--yes'])
        self.assertEqual(rc, 2)
        self.assertIn('no polarity inversion', report['error'])
        self.assertFalse([c for c in fake.calls if c[0] == 'write'])

    def test_set_checks_every_firmware_before_the_first_write(self):
        state = {('192.0.2.30', 'up'): board_state(), ('192.0.2.30', 'low'): board_state(TOT), ('192.0.2.36', 'up'): board_state()}
        rc, report, fake = self.run_main('set', state, extra=['--yes'])
        self.assertEqual(rc, 2)
        self.assertFalse([c for c in fake.calls if c[0] == 'write'])

    def test_set_refuses_an_incomplete_configuration_before_any_write(self):
        state = {('192.0.2.30', 'up'): board_state(), ('192.0.2.30', 'low'): board_state(), ('192.0.2.36', 'up'): board_state()}
        for config, word in (('boards:\n  h30: {inversion: 1}\n', 'h36: HR-TDC board'),
                             ('boards:\n  h30: {inversion: 1}\n  h36: {slots: [up]}\n', 'h36/up: no inversion value')):
            rc, report, fake = self.run_main('set', state, config=config, extra=['--yes'])
            self.assertEqual(rc, 2)
            self.assertIn(word, report['error'])
            self.assertFalse(fake.calls)

    def test_survey_reports_an_incomplete_configuration_without_failing(self):
        state = {('192.0.2.30', 'up'): board_state(), ('192.0.2.30', 'low'): board_state()}
        rc, report, fake = self.run_main('survey', state, config='boards:\n  h30: {inversion: 1}\n')
        self.assertEqual(rc, 0)
        self.assertEqual(len(report['incomplete']), 1)

    def test_set_needs_confirmation(self):
        with self.assertRaises(SystemExit):
            self.run_main('set', {})

    def test_check_reports_mismatch_without_writing(self):
        state = {('192.0.2.30', 'up'): board_state(control=0x4), ('192.0.2.30', 'low'): board_state(control=0x0), ('192.0.2.36', 'up'): board_state()}
        rc, report, fake = self.run_main('check', state)
        self.assertEqual((rc, report['result']), (1, 'MISMATCH'))
        self.assertIn('h30/low', report['problems'][0])
        self.assertFalse([c for c in fake.calls if c[0] == 'write'])


if __name__ == '__main__':
    unittest.main()
