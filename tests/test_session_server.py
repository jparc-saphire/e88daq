import importlib.util
import json
import os
import pathlib
import tempfile
import time
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('session_server', pathlib.Path(__file__).resolve().parents[1] / 'run-control' / 'session-server.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
import sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from fake_redis import FakeRedis  # noqa: E402


class SessionCommandTests(unittest.TestCase):
    T = 'exec python3 run-control/daqctl.py run --run-number {run_number} --out {out}'

    def test_substitution(self):
        self.assertEqual(m.session_command(self.T, 18, '/s/a b'), "exec python3 run-control/daqctl.py run --run-number 18 --out '/s/a b'")

    def test_recording_modes(self):
        for mode in ('main', 'filter', 'none'):
            self.assertEqual(m.recording_mode({'recording': [mode]}), mode)
        self.assertEqual(m.recording_mode({'no_file': ['1']}), 'none')
        self.assertEqual(m.recording_mode({}), 'filter')
        self.assertEqual(m.recording_mode({'recording': ['filter'], 'save_main': ['1']}), 'main')
        for bad in ({'recording': ['none'], 'save_main': ['1']}, {'save_main': ['1']},
                    {'recording': ['filter'], 'save_main': ['1', '1']}, {'recording': ['main', 'none']}, {'recording': ['unknown']},
                    {'recording': ['filter'], 'no_file': ['1']}):
            with self.assertRaises(ValueError):
                m.recording_mode(bad)
        for template in (self.T, self.T + ' {no_file} {filter_settings}'):
            cmd = m.session_command(template, 18, '/o', filter_settings='off:1', filter_only=True)
            self.assertEqual(cmd.split().count('--filter-only-qa'), 1)
            self.assertNotIn('--initial-filter-settings', cmd)

    def test_filter_only_form_submission(self):
        from io import BytesIO
        from unittest.mock import Mock
        body = b'run_number=18&proposed=18&recording=filter'
        handler = Mock(path='/start', rfile=BytesIO(body),
                       headers={'Content-Length': str(len(body)), 'Host': 'localhost', 'Origin': 'http://localhost'})
        m.Handler.do_POST(handler)
        handler.sessions.start.assert_called_once_with(18, True, 18, filter_only=True, auto_sync=False, auto_reconfig=False)
        self.assertEqual(handler.send.call_args.args[0], 303)

    def test_main_checkbox_submission(self):
        from io import BytesIO
        from unittest.mock import Mock
        body = b'run_number=18&proposed=18&recording=filter&save_main=1'
        handler = Mock(path='/start', rfile=BytesIO(body),
                       headers={'Content-Length': str(len(body)), 'Host': 'localhost', 'Origin': 'http://localhost'})
        m.Handler.do_POST(handler)
        handler.sessions.start.assert_called_once_with(18, False, 18, filter_only=False, auto_sync=False, auto_reconfig=False)
        self.assertEqual(handler.send.call_args.args[0], 303)

    def test_no_file_appended(self):
        self.assertTrue(m.session_command(self.T, 18, '/s/x', True).endswith("--out /s/x --no-file"))

    def test_no_file_placeholder(self):
        t = 'exec python3 daqctl.py run {no_file} --run-number {run_number} --out {out}; echo done'
        self.assertEqual(m.session_command(t, 18, '/o', True), 'exec python3 daqctl.py run --no-file --run-number 18 --out /o; echo done')
        self.assertNotIn('no_file', m.session_command(t, 18, '/o', False))
        self.assertNotIn('--no-file', m.session_command(t, 18, '/o', False))


class StartTests(unittest.TestCase):
    def test_checkbox_reaches_the_command(self):
        with tempfile.TemporaryDirectory() as d, patch.object(m, 'busy_processes', return_value=[]), patch.object(m, 'listening', return_value=False):
            env = {'SESSION_OUT_BASE': f'{d}/out', 'SESSION_DATA_DIR': d, 'SESSION_WEBCTL': '127.0.0.1:1',
                   'SESSION_COMMAND': 'echo run {run_number} out {out}'}
            s = m.Sessions(env, None)
            s.start(7, no_file=True)
            s.proc.wait()
            time.sleep(0.2)
            s.start(8)
            s.proc.wait()
            rows = [json.loads(x) for x in (pathlib.Path(d) / 'out' / 'sessions.jsonl').read_text().splitlines()]
            self.assertEqual([r['no_file'] for r in rows], [True, False])
            self.assertTrue(rows[0]['command'].endswith(' --no-file'))
            self.assertNotIn('--no-file', rows[1]['command'])
            log = pathlib.Path(rows[0]['out'] + '.log').read_text()
            self.assertTrue(log.strip().endswith('--no-file'))


class PrepareTests(unittest.TestCase):
    REPORT = {'action': 'prepare', 'result': 'FAIL_STOP', 'error': 'hrtdc2 initialize failed',
              'boards': {'root': {'ready': True}, 'hrtdc30': {'ready': True}, 'hrtdc2': {'ready': False}}}

    def sessions(self, d, command):
        env = {'SESSION_OUT_BASE': f'{d}/out', 'SESSION_DATA_DIR': d, 'SESSION_WEBCTL': '127.0.0.1:1',
               'SESSION_COMMAND': 'sleep 30'}
        if command is not None:
            env['SESSION_PREPARE_COMMAND'] = command
        return m.Sessions(env, None)

    def test_prepare_runs_and_reports(self):
        with tempfile.TemporaryDirectory() as d, patch.object(m, 'busy_processes', return_value=[]), \
                patch.object(m, 'listening', return_value=False):
            report = json.dumps(self.REPORT).replace("'", "'\\''")
            s = self.sessions(d, f"sleep 0.3; mkdir -p {{out}}; echo '{report}' > {{out}}/report.json")
            proc = s.prepare()
            self.assertTrue(s.prepare_state()['running'])
            self.assertIn('Preparing the boards', m.render(s))
            with self.assertRaises(ValueError):
                s.prepare()  # already running
            with self.assertRaises(ValueError):
                s.start(5)  # no session while the boards are prepared
            proc.wait()
            time.sleep(0.2)
            st = s.prepare_state()
            self.assertFalse(st['running'])
            self.assertEqual(st['report'], {'result': 'FAIL_STOP', 'error': 'hrtdc2 initialize failed',
                                            'not_ready': ['hrtdc2'], 'boards': 3})
            page = m.render(s)
            self.assertIn('Prepare boards', page)
            self.assertIn('Not READY: hrtdc2', page)
            rows = [json.loads(x) for x in (pathlib.Path(d) / 'out' / 'sessions.jsonl').read_text().splitlines()]
            self.assertEqual(rows[-1]['action'], 'prepare')
            self.assertTrue(st['out'].endswith('-prepare'))

    def test_refused_while_a_session_runs(self):
        with tempfile.TemporaryDirectory() as d, patch.object(m, 'busy_processes', return_value=[]), \
                patch.object(m, 'listening', return_value=False):
            s = self.sessions(d, 'true')
            s.start(7)
            try:
                with self.assertRaises(ValueError):
                    s.prepare()
                self.assertNotIn('action="prepare"', m.render(s))
            finally:
                s.proc.kill(); s.proc.wait()

    def test_no_button_without_command(self):
        with tempfile.TemporaryDirectory() as d, patch.object(m, 'listening', return_value=False):
            s = self.sessions(d, None)
            self.assertNotIn('action="prepare"', m.render(s))
            with self.assertRaises(ValueError):
                s.prepare()


class ReconfigTests(unittest.TestCase):
    REPORT = {'action': 'reconfig', 'result': 'READY', 'reconfig': {'requests': [{}] * 5},
              'boards': {'root': {'ready': True}, 'receiver': {'ready': True}, 'hrtdc30': {'ready': True}}}

    def sessions(self, d, reconfig, prepare='true'):
        env = {'SESSION_OUT_BASE': f'{d}/out', 'SESSION_DATA_DIR': d, 'SESSION_WEBCTL': '127.0.0.1:1',
               'SESSION_COMMAND': 'sleep 30', 'SESSION_PREPARE_COMMAND': prepare}
        if reconfig is not None:
            env['SESSION_RECONFIG_COMMAND'] = reconfig
        return m.Sessions(env, None)

    def test_reconfig_runs_and_excludes_everything_else(self):
        with tempfile.TemporaryDirectory() as d, patch.object(m, 'busy_processes', return_value=[]), \
                patch.object(m, 'listening', return_value=False):
            report = json.dumps(self.REPORT).replace("'", "'\\''")
            s = self.sessions(d, f"sleep 0.3; mkdir -p {{out}}; echo '{report}' > {{out}}/report.json")
            before = s.page_state()['signature']
            proc = s.reconfig()
            self.assertNotEqual(s.page_state()['signature'], before)  # the page reloads
            self.assertTrue(s.reconfig_state()['running'])
            self.assertIn('Reconfiguring the AMANEQ boards', m.render(s))
            for action in (s.reconfig, s.prepare, lambda: s.start(5)):
                with self.assertRaisesRegex(ValueError, 'reconfiguring'):
                    action()
            proc.wait()
            time.sleep(0.2)
            st = s.reconfig_state()
            self.assertFalse(st['running'])
            self.assertEqual(st['report'], {'result': 'READY', 'error': None, 'not_ready': [], 'boards': 3, 'requests': 5, 'stuck': []})
            self.assertTrue(st['out'].endswith('-reconfig'))
            page = m.render(s)
            self.assertIn('action="reconfig"', page)
            self.assertIn('onsubmit="return confirm(', page)
            self.assertIn('Last reconfiguration', page)
            self.assertLess(page.index('action="start"'), page.index('action="reconfig"'))
            self.assertLess(page.index('action="prepare"'), page.index('action="start"'))
            rows = [json.loads(x) for x in (pathlib.Path(d) / 'out' / 'sessions.jsonl').read_text().splitlines()]
            self.assertEqual(rows[-1]['action'], 'reconfig')

    def test_stuck_board_is_shown(self):
        with tempfile.TemporaryDirectory() as d, patch.object(m, 'busy_processes', return_value=[]), \
                patch.object(m, 'listening', return_value=False):
            report = dict(self.REPORT, result='FAIL_STOP', error='a power cycle is needed for hrtdc2',
                          reconfig={'requests': [{}] * 3, 'stuck': ['hrtdc2']})
            report = json.dumps(report).replace("'", "'\\''")
            s = self.sessions(d, f"mkdir -p {{out}}; echo '{report}' > {{out}}/report.json")
            s.reconfig().wait()
            time.sleep(0.2)
            self.assertEqual(s.reconfig_state()['report']['stuck'], ['hrtdc2'])
            self.assertIn('Power cycle needed: hrtdc2', m.render(s))

    def test_refused_while_preparing(self):
        with tempfile.TemporaryDirectory() as d, patch.object(m, 'busy_processes', return_value=[]), \
                patch.object(m, 'listening', return_value=False):
            s = self.sessions(d, 'true', prepare='sleep 0.5')
            proc = s.prepare()
            with self.assertRaisesRegex(ValueError, 'preparing'):
                s.reconfig()
            proc.wait()

    def test_no_button_without_command(self):
        with tempfile.TemporaryDirectory() as d, patch.object(m, 'listening', return_value=False):
            s = self.sessions(d, None)
            self.assertNotIn('action="reconfig"', m.render(s))
            with self.assertRaisesRegex(ValueError, 'SESSION_RECONFIG_COMMAND'):
                s.reconfig()

    def test_reconfig_tools_count_as_board_processes(self):
        self.assertTrue(m.BUSY.search('/opt/hul-common-lib/install/bin/reconfig_fpga 192.0.2.16'))
        self.assertTrue(m.BUSY.search('/opt/amaneq-soft/install/StrHRTDC/bin/reconfig_mzn 192.0.2.30 up'))


class ControllerApiTests(unittest.TestCase):
    def session(self, d, no_file=False, with_settings=True, filter_only=False):
        env = {'SESSION_OUT_BASE': f'{d}/out', 'SESSION_DATA_DIR': f'{d}/data', 'SESSION_WEBCTL': '127.0.0.1:1',
               'SESSION_COMMAND': 'sleep 30 # {filter_settings}'}
        pathlib.Path(f'{d}/data').mkdir()
        s = m.Sessions(env, None)
        with patch.object(m, 'busy_processes', return_value=[]), patch.object(m, 'listening', return_value=False):
            s.start(18, no_file=no_file, filter_only=filter_only)
        out = pathlib.Path(json.loads(s.current.read_text())['out'])
        (out / 'timeframe').mkdir(parents=True)
        if with_settings:
            (out / 'timeframe' / 'run-settings.txt').write_text('kind sc\nprescale 100\n')
        return s, out

    @staticmethod
    def stamp(t):
        return time.strftime('[%H:%M:%S]', time.localtime(t))

    def test_recording(self):
        """Name, bytes and freshness come from the FileSink log; the run file itself is never looked at."""
        with tempfile.TemporaryDirectory() as d:
            s, out = self.session(d)
            try:
                log = out / 'timeframe' / 'FileSink.log'
                r = s.recording()                                   # no FileSink log yet
                self.assertTrue(r['session_running']); self.assertFalse(r['no_file']); self.assertFalse(r['exists'])
                now = time.time()
                with open(log, 'w') as f:
                    f.write(f'{self.stamp(now - 5)}[INFO]  in[0]: in: 0 (0 MB) out: 0 (0 MB)\n'   # before RUN: not counted
                            f' new file opened : {d}/data/run000018.dat\n')
                r = s.recording()
                self.assertEqual((r['file'], r['run_number'], r['bytes']), ('run000018.dat', 18, 0))
                self.assertIsNone(r['seconds_since_write']); self.assertFalse(r['closed'])
                with open(log, 'a') as f:
                    f.write(f'{self.stamp(now - 3)}[INFO]  in[0]: in: 43738 (1248.62 MB) out: 0 (0 MB)\n'
                            f'{self.stamp(now - 2)}[INFO]  in[0]: in: 0 (0 MB) out: 0 (0 MB)\n'
                            f'{self.stamp(now - 1)}[INFO]  in[0]: in: 100 (1.5 MB) out')   # line not finished yet
                r = s.recording()
                self.assertEqual(r['bytes'], 1248620000)
                self.assertGreaterEqual(r['seconds_since_write'], 2); self.assertLess(r['seconds_since_write'], 5)
                with open(log, 'a') as f:
                    f.write(': 0 (0 MB)\n')
                self.assertEqual(s.recording()['bytes'], 1250120000)
                with open(log, 'a') as f:
                    f.write(f'{self.stamp(now)}[INFO]  run : 18 stopped. nwrite = 9\n'
                            f' file: {d}/data/run000018.dat, n = 11, compressed = 0, raw = 1250123456\n')
                r = s.recording()
                self.assertTrue(r['closed']); self.assertEqual(r['bytes'], 1250123456)       # the exact size at close
                with open(log, 'a') as f:
                    f.write(f' new file opened : {d}/data/run000019.dat\n'            # the next run of the session
                            f'{self.stamp(now)}[INFO]  in[0]: in: 7 (0.25 MB) out: 0 (0 MB)\n')
                r = s.recording()
                self.assertEqual((r['file'], r['run_number'], r['bytes'], r['closed']), ('run000019.dat', 19, 250000, False))
            finally:
                s.proc.kill(); s.proc.wait()
            time.sleep(0.2)
            self.assertFalse(s.recording()['session_running'])

    def test_recording_does_not_touch_the_run_files(self):
        """A stat of a run file being written on a network file system makes the FileSink's writes wait."""
        with tempfile.TemporaryDirectory() as d:
            s, out = self.session(d)
            try:
                (out / 'timeframe' / 'FileSink.log').write_text(
                    f' new file opened : {d}/data/run000018.dat\n{self.stamp(time.time())}[INFO]  in[0]: in: 1 (2 MB)\n')
                (pathlib.Path(d) / 'data' / 'run000018.dat').write_bytes(b'x')
                data = str(pathlib.Path(d) / 'data')
                real_stat, real_listdir = os.stat, os.listdir
                def stat(path, *a, **k):
                    if str(path).startswith(data):
                        raise AssertionError(f'run file looked at: {path}')
                    return real_stat(path, *a, **k)
                def listdir(path='.'):
                    if str(path).startswith(data):
                        raise AssertionError(f'data directory listed: {path}')
                    return real_listdir(path)
                real_path_stat = pathlib.Path.stat
                def path_stat(self_, *a, **k):  # pathlib keeps its own reference to os.stat
                    if str(self_).startswith(data):
                        raise AssertionError(f'run file looked at: {self_}')
                    return real_path_stat(self_, *a, **k)
                with patch.object(os, 'stat', stat), patch.object(os, 'listdir', listdir), \
                        patch.object(pathlib.Path, 'stat', path_stat):
                    r = s.recording()
                self.assertEqual((r['file'], r['bytes']), ('run000018.dat', 2000000))
            finally:
                s.proc.kill(); s.proc.wait()

    def test_log_time_of_day_before_midnight(self):
        now = time.mktime((2026, 12, 8, 0, 0, 30, 0, 0, -1))
        self.assertEqual(m.FileSinkProgress._unix('23', '59', '50', now), now - 40)
        self.assertEqual(m.FileSinkProgress._unix('00', '00', '20', now), now - 10)

    def test_filter_only_recording(self):
        with tempfile.TemporaryDirectory() as d:
            s, out = self.session(d, filter_only=True)
            try:
                self.assertTrue(s.state()['no_file'])
                self.assertTrue(s.get_settings()['filter_only'])
                s.set_settings('b2tt-sc-qa', 100)
                with self.assertRaises(ValueError):
                    s.set_settings('off', 1)
                self.assertEqual(s.get_settings()['kind'], 'b2tt-sc-qa')
                self.assertEqual(s.recording()['active'], 0)
                for i in range(1, 11):
                    log = out / 'timeframe' / f'FilterSink{i}.log'
                    log.write_text(f' new file opened : run000018_b2tt-sc-qa-w{i}.dat\n'
                                   f'{self.stamp(time.time())}[INFO]  in[0]: in: 1 (1.5 MB)\n')
                r = s.recording()
                self.assertTrue(r['filter_only'])
                self.assertEqual((r['opened'], r['active'], r['bytes'], r['run_number']), (10, 10, 15000000, 18))
                with log.open('a') as f:
                    f.write(' new file opened : run000019_b2tt-sc-qa-w10.dat\n')
                self.assertTrue(s.recording()['mixed'])
                self.assertIsNone(s.recording()['bytes'])
            finally:
                s.proc.kill(); s.proc.wait()

    def test_recording_no_file(self):
        with tempfile.TemporaryDirectory() as d:
            s, out = self.session(d, no_file=True, with_settings=False)  # the launcher skips the filter
            try:
                r = s.recording()
                self.assertTrue(r['no_file']); self.assertNotIn('file', r)
                g = s.get_settings()
                self.assertFalse(g['available']); self.assertIn('writes no run files', g['reason'])
            finally:
                s.proc.kill(); s.proc.wait()

    def test_settings(self):
        with tempfile.TemporaryDirectory() as d:
            s, out = self.session(d)
            try:
                self.assertEqual(s.get_settings(), {'available': True, 'kind': 'sc', 'prescale': 100, 'latest': None})
                self.assertEqual(s.set_settings('prescale', 10)['kind'], 'prescale')
                self.assertEqual((out / 'timeframe' / 'run-settings.txt').read_text(), 'kind prescale\nprescale 10\n')
                with self.assertRaises(ValueError):
                    s.set_settings('none', 10)
                self.assertEqual(len((out / 'run-settings.jsonl').read_text().splitlines()), 1)
            finally:
                s.proc.kill(); s.proc.wait()
            time.sleep(0.2)
            self.assertEqual(s.get_settings(), {'available': False, 'reason': 'no session is running'})
            with self.assertRaises(ValueError):
                s.set_settings('sc', 10)

    def test_no_filter_no_settings(self):
        with tempfile.TemporaryDirectory() as d:
            s, out = self.session(d, with_settings=False)
            try:
                r = s.get_settings()
                self.assertFalse(r['available']); self.assertIn('runs no side-output filter', r['reason'])
            finally:
                s.proc.kill(); s.proc.wait()


class LatestTests(unittest.TestCase):
    def test_latest_entry(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(m.latest_entry(d, 'run-comments.jsonl'))
            for name, rows in (('a', [{'time': 1, 'comment': 'one'}, {'time': 5, 'comment': 'five'}]),
                               ('b', [{'time': 3, 'comment': 'three'}]), ('c', [])):
                pathlib.Path(d, name).mkdir()
                pathlib.Path(d, name, 'run-comments.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows))
            self.assertEqual(m.latest_entry(d, 'run-comments.jsonl')['comment'], 'five')
            with open(pathlib.Path(d, 'b', 'run-comments.jsonl'), 'a') as f:
                f.write(json.dumps({'time': 9, 'comment': ''}) + '\n' + 'not json\n')  # a broken last line is skipped
            self.assertEqual(m.latest_entry(d, 'run-comments.jsonl'), {'time': 9, 'comment': ''})

    def test_latest_settings_from_an_earlier_session(self):
        with tempfile.TemporaryDirectory() as d:
            old = pathlib.Path(d, 'out', '20260101-000000-run000001')
            old.mkdir(parents=True)
            (old / 'run-settings.jsonl').write_text(json.dumps({'time': 1, 'kind': 'prescale', 'prescale': 7}) + '\n')
            s, out = ControllerApiTests.session(None, d)
            try:
                self.assertEqual(s.get_settings()['latest'], {'time': 1, 'kind': 'prescale', 'prescale': 7})
                s.set_settings('sc', 50)
                self.assertEqual({k: v for k, v in s.get_settings()['latest'].items() if k != 'time'}, {'kind': 'sc', 'prescale': 50})
            finally:
                s.proc.kill(); s.proc.wait()


class RunCommentTests(unittest.TestCase):
    def test_latest_only_on_recovery(self):
        import run_comments as comments
        with tempfile.TemporaryDirectory() as d:
            base = pathlib.Path(d)
            stale = {comments.RECOVERY_BASE: 'unwanted'}
            self.assertNotIn(comments.RECOVERY_BASE, m.session_environment(stale, base, False))
            env = m.session_environment(stale, base, True)
            r = FakeRedis()
            self.addCleanup(r.close)
            key = comments.COMMENT_KEY.encode()
            def restore():
                comments.restore_latest(env[comments.RECOVERY_BASE], r.port)
            restore()
            self.assertNotIn(key, r.data)
            for folder, stamp, value in [('new', 5, 'run Δ \u8a08\u6e2c $X "quoted"'), ('old', 3, 'old')]:
                (base/folder).mkdir()
                (base/folder/'run-comments.jsonl').write_text(json.dumps(dict(time=stamp, comment=value)))
            restore()
            self.assertEqual(r.data[key], 'run Δ \u8a08\u6e2c $X "quoted"'.encode())
            (base/'new'/'run-comments.jsonl').write_text(json.dumps(dict(time=6, comment='')))
            restore()
            self.assertEqual(r.data[key], b'')
            with patch.object(comments.redis_lite, 'command', side_effect=['OK', b'wrong']):
                with self.assertRaisesRegex(RuntimeError, 'confirm'):
                    restore()

    def test_clean(self):
        self.assertEqual(m.clean_comment('  SC HV 1500 V\r\nthreshold 30 mV\t '), 'SC HV 1500 V threshold 30 mV')
        self.assertEqual(m.clean_comment('é' * 127), 'é' * 127)  # 254 bytes
        with self.assertRaises(ValueError):
            m.clean_comment('é' * 128)  # 256 bytes
        with self.assertRaises(ValueError):
            m.clean_comment('bell\x07')

    def test_comment_in_session_redis(self):
        r = FakeRedis()
        with tempfile.TemporaryDirectory() as d:
            s, out = ControllerApiTests.session(None, d, with_settings=False)
            try:
                (out / 'timeframe' / 'redis.conf').write_text(f'bind 127.0.0.1\nport {r.port}\n')
                self.assertEqual(s.get_comment(), {'available': True, 'comment': '', 'latest': None})
                self.assertEqual(s.set_comment('beam on, SC HV 1500 V')['comment'], 'beam on, SC HV 1500 V')
                self.assertEqual(s.get_comment()['latest']['comment'], 'beam on, SC HV 1500 V')
                self.assertEqual(r.data[b'run_info:run_comment'], b'beam on, SC HV 1500 V')
                with self.assertRaises(ValueError):
                    s.set_comment('x' * 256)
                self.assertEqual(len((out / 'run-comments.jsonl').read_text().splitlines()), 1)
            finally:
                s.proc.kill(); s.proc.wait(); r.close()
            time.sleep(0.2)
            self.assertFalse(s.get_comment()['available'])


class NextRunNumberTests(unittest.TestCase):
    @staticmethod
    def sessions(d):
        env = {'SESSION_OUT_BASE': f'{d}/out', 'SESSION_DATA_DIR': f'{d}/data', 'SESSION_WEBCTL': '127.0.0.1:1',
               'SESSION_COMMAND': 'true'}
        pathlib.Path(f'{d}/data').mkdir()
        return m.Sessions(env, None)

    @staticmethod
    def hooks(d, name, rows):
        path = pathlib.Path(d, 'out', name, 'timeframe')
        path.mkdir(parents=True)
        (path / 'hooks.jsonl').write_text(''.join((r if isinstance(r, str) else json.dumps(r)) + '\n' for r in rows))

    def test_nothing_used(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(self.sessions(d).next_run_number(), 1)

    def test_run_files(self):
        with tempfile.TemporaryDirectory() as d:
            s = self.sessions(d)
            for name in ('run000003.dat', 'run000007_sc.dat', 'run000002.dat', 'notes.txt'):
                pathlib.Path(d, 'data', name).write_bytes(b'x')  # the side output does not count
            self.assertEqual(s.next_run_number(), 4)

    def test_run_without_a_data_file(self):
        with tempfile.TemporaryDirectory() as d:
            s = self.sessions(d)
            pathlib.Path(d, 'data', 'run000024.dat').write_bytes(b'x')
            (pathlib.Path(d, 'data') / 'runlist').mkdir()
            (pathlib.Path(d, 'data') / 'runlist' / 'run000025.yaml').write_text('run: {}\n')
            self.assertEqual(s.next_run_number(), 26)  # run 25 saved no data file

    def test_post_run_records_of_the_sessions(self):
        with tempfile.TemporaryDirectory() as d:
            s = self.sessions(d)
            pathlib.Path(d, 'data', 'run000010.dat').write_bytes(b'x')
            self.hooks(d, '20260101-000000-run000010', [
                {'event': 'pre-run', 'run_number': 99},   # nothing ran yet: not counted
                {'event': 'post-run', 'run_number': 11},
                {'event': 'post-run', 'run_number': 12, 'run_info_error': 'x'},
                {'event': 'post-run', 'run_number': None},
                {'event': 'post-run', 'run_number': True},
                'not json "post-run"',
            ])
            self.assertEqual(s.next_run_number(), 13)

    def test_session_started_without_run_uses_no_number(self):
        with tempfile.TemporaryDirectory() as d:
            s = self.sessions(d)
            pathlib.Path(d, 'data', 'run000010.dat').write_bytes(b'x')
            with open(s.base / 'sessions.jsonl', 'w') as f:
                f.write(json.dumps({'run_number': 50, 'out': 'x', 'started': 1}) + '\n')
            self.assertEqual(s.next_run_number(), 11)

    def test_page_proposes_it(self):
        with tempfile.TemporaryDirectory() as d:
            s = self.sessions(d)
            (pathlib.Path(d, 'data') / 'runlist').mkdir()
            (pathlib.Path(d, 'data') / 'runlist' / 'run000031.yaml').write_text('run: {}\n')
            self.assertIn('value="32"', m.render(s))


class AutoRefreshTests(unittest.TestCase):
    def test_page_state_changes_with_the_session(self):
        with tempfile.TemporaryDirectory() as d:
            s, out = ControllerApiTests.session(None, d)
            try:
                first = s.page_state()
                self.assertEqual(s.page_state()['signature'], first['signature'])  # nothing happened: same page
                self.assertEqual(first['next_run_number'], 1)  # a started session without RUN uses no number
                (pathlib.Path(d, 'data', 'runlist')).mkdir()
                (pathlib.Path(d, 'data', 'runlist', 'run000040.yaml')).write_text('run: {}\n')
                after = s.page_state()
                self.assertEqual(after['signature'], first['signature'])  # a new run alone does not redraw the page
                self.assertEqual(after['next_run_number'], 41)
            finally:
                s.proc.kill(); s.proc.wait()
            time.sleep(0.2)
            self.assertNotEqual(s.page_state()['signature'], first['signature'])  # the session ended

    def test_page_carries_the_signature_and_the_script(self):
        with tempfile.TemporaryDirectory() as d:
            s = NextRunNumberTests.sessions(d)
            page = m.render(s)
            self.assertIn('page-state.json', page)
            self.assertIn(json.dumps(s.page_state()['signature']), page)
            self.assertIn('name="proposed" value="1"', page)
            self.assertEqual(page.count('</body>'), 1)

    def test_stale_proposal_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            s = NextRunNumberTests.sessions(d)
            pathlib.Path(d, 'data', 'run000005.dat').write_bytes(b'x')  # another session ran after the page was drawn
            with patch.object(m, 'busy_processes', return_value=[]), patch.object(m, 'listening', return_value=False):
                with self.assertRaises(ValueError) as e:
                    s.start(5 + 0, proposed=5)  # accepted the proposal 5, now 6
                self.assertIn('now propose 6', str(e.exception))
                s.start(9, proposed=5)  # a number typed by hand is the operator's decision
            s.proc.kill(); s.proc.wait()


class InheritedFilterSettingsTests(unittest.TestCase):
    T = 'exec python3 daqctl.py run --run-number {run_number} --out {out}'

    def test_command_appends_the_settings(self):
        c = m.session_command(self.T, 5, '/o', filter_settings='sc-mrpc:50')
        self.assertTrue(c.endswith(' --initial-filter-settings sc-mrpc:50'))
        self.assertNotIn('--no-file', c)

    def test_command_placeholder(self):
        t = 'daqctl.py {filter_settings} {no_file} --out {out}'
        self.assertEqual(m.session_command(t, 5, '/o', filter_settings='off:1'), 'daqctl.py --initial-filter-settings off:1  --out /o')
        self.assertEqual(m.session_command(t, 5, '/o'), 'daqctl.py   --out /o')

    def test_no_file_session_gets_no_settings(self):
        self.assertNotIn('initial-filter', m.session_command(self.T, 5, '/o', no_file=True, filter_settings='sc:10'))

    def test_previous_settings_of_the_latest_session(self):
        with tempfile.TemporaryDirectory() as d:
            s = NextRunNumberTests.sessions(d)
            self.assertIsNone(s.previous_filter_settings())
            page = m.render(s)
            self.assertIn('as given by the session command', page)
            self.assertEqual(page.count('name="recording"'), 2)
            self.assertNotIn('value="main"', page)
            self.assertIn('value="filter" autocomplete="off" checked', page)
            self.assertIn('name="save_main" value="1" autocomplete="off">', page)
            self.assertIn('B2TT-E16 and SC-OR + unbias 1/100', page)
            for name, rows in (('a', [{'time': 1, 'kind': 'sc', 'prescale': 100}]),
                               ('b', [{'time': 5, 'kind': 'scmrpc', 'prescale': 20}])):  # the first name of sc-mrpc
                pathlib.Path(d, 'out', name).mkdir(parents=True)
                pathlib.Path(d, 'out', name, 'run-settings.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows))
            self.assertEqual(s.previous_filter_settings(), 'sc-mrpc:20')
            self.assertIn('<code>sc-mrpc</code>, prescale <code>20</code>', m.render(s))

    def test_invalid_record_is_ignored_and_off_is_flagged(self):
        with tempfile.TemporaryDirectory() as d:
            s = NextRunNumberTests.sessions(d)
            pathlib.Path(d, 'out', 'a').mkdir(parents=True)
            pathlib.Path(d, 'out', 'a', 'run-settings.jsonl').write_text(json.dumps({'time': 1, 'kind': 'bogus', 'prescale': 3}) + '\n')
            self.assertIsNone(s.previous_filter_settings())
            pathlib.Path(d, 'out', 'a', 'run-settings.jsonl').write_text(json.dumps({'time': 2, 'kind': 'off', 'prescale': 1}) + '\n')
            self.assertEqual(s.previous_filter_settings(), 'off:1')
            self.assertIn('The filter is off', m.render(s))

    def test_start_records_it(self):
        with tempfile.TemporaryDirectory() as d:
            s = NextRunNumberTests.sessions(d)
            s.env['SESSION_COMMAND'] = 'sleep 30 # {filter_settings}'
            pathlib.Path(d, 'out', 'a').mkdir(parents=True)
            pathlib.Path(d, 'out', 'a', 'run-settings.jsonl').write_text(json.dumps({'time': 1, 'kind': 'prescale', 'prescale': 7}) + '\n')
            with patch.object(m, 'busy_processes', return_value=[]), patch.object(m, 'listening', return_value=False):
                s.start(3)
            try:
                info = json.loads(s.current.read_text())
                self.assertEqual(info['filter_settings'], 'prescale:7')
                self.assertIn('--initial-filter-settings prescale:7', info['command'])
            finally:
                s.proc.kill(); s.proc.wait()


if __name__ == '__main__':
    unittest.main()
