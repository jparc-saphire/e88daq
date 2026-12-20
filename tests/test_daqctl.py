import fcntl
import importlib.util
import os
import json
import pathlib
import tempfile
import unittest
import unittest.mock
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('daqctl', pathlib.Path(__file__).resolve().parents[1] / 'run-control' / 'daqctl.py')
m = importlib.util.module_from_spec(spec)
SETUP = ['--manifest', str(pathlib.Path(__file__).resolve().parents[1] / 'config' / 'setup.yaml.example')]
spec.loader.exec_module(m)

# The development checkout is not a tag, so the run tests use a release check that passes; ReleaseGuardTests uses the real one.
REAL_CHECK = m.release_info.check
FAKE_RELEASE = {'tag': 'v0-test', 'commit': '0' * 40, 'changes': [], 'submodules': {}, 'submodule_problems': [], 'problems': [], 'allowed_untagged': False}
_patch = patch.object(m.release_info, 'check', return_value=FAKE_RELEASE)
def setUpModule():
    _patch.start()
def tearDownModule():
    _patch.stop()

class ReadinessTests(unittest.TestCase):
    def invoke_case(self, action, rows, extra=()):
        with tempfile.TemporaryDirectory() as d, patch.object(m, 'inspect', side_effect=rows), patch.object(m, 'read', return_value=0), patch.object(m, 'invoke', return_value='') as call:
            opts=['--run-number','42','--data-dir',d] if action=='run' else []
            rc=m.main(SETUP+[action, '--reader', '/fake/reader', '--out', d+'/run']+opts+list(extra))
            return rc,call.call_args_list
    def test_ready_prepare_skips_initialization(self):
        rc,calls=self.invoke_case('prepare',[{'linked':True,'ready':True}]*3,['--initialize','/fake/init'])
        self.assertEqual(rc,0)
        self.assertFalse(calls)
    def test_unready_run_never_starts_capture(self):
        rc,calls=self.invoke_case('run',[{'linked':True,'ready':True}]*2+[{'linked':True,'ready':False}],['--set-hbfstate','/fake/hbf','--writer','/fake/writer'])
        self.assertEqual(rc,2)
        self.assertFalse(calls)
    def test_bad_read_rejected(self):
        with patch.object(m,'invoke',return_value='#D: Read register: 4008636142 (0xeeeeeeee)'):
            with self.assertRaises(RuntimeError):m.read('reader','ip',0,1,[])

class BoardInspectionTests(unittest.TestCase):
    def test_register_checks_do_not_require_neighbor_or_mac(self):
        board = {'endpoint': '192.0.2.5', 'interface': 'daq0', 'source': '192.0.2.1',
                 'identity_address': 0, 'identity_value': 1, 'link_mask': 1,
                 'role': 'root', 'serial': 'S'}
        with patch.object(m, 'invoke', return_value='192.0.2.5 dev daq0 src 192.0.2.1') as invoke, \
                patch.object(m, 'read', return_value=1):
            self.assertTrue(m.inspect(board, 'reader', [])['ready'])
        self.assertEqual([c.args[0] for c in invoke.call_args_list],
                         [['ip', 'route', 'get', board['endpoint']]])

    def test_firmware_identity_still_checked(self):
        board = {'endpoint': '192.0.2.5', 'interface': 'daq0', 'source': '192.0.2.1',
                 'identity_address': 0, 'identity_value': 1}
        with patch.object(m, 'invoke', return_value='dev daq0 src 192.0.2.1'), \
                patch.object(m, 'read', return_value=2):
            with self.assertRaisesRegex(RuntimeError, 'firmware identity mismatch'):
                m.inspect(board, 'reader', [])


class ReconfigTests(unittest.TestCase):
    """reconfig: root first, then (after the links are back) the other boards, HR-TDC mezzanines one at a time before the
    base; then the HR-TDC boards are prepared. Only identity, link and HBF registers are read."""
    IDENTITY = {'192.0.2.16': 0xf1000209, '192.0.2.18': 0x00020003, '192.0.2.30': 0xc480020a}
    TOOLS = ['--initialize', '/fake/init', '--reconfig-fpga', '/fake/rf', '--reconfig-mzn', '/fake/rm']

    def run_case(self, hbf=0, write=None, identity=None, rows=None, extra=()):
        identity = identity or (lambda ip: self.IDENTITY[ip])
        def read(reader, ip, address, width, events):
            return hbf if address == 0x00b00000 else identity(ip)
        def inspect(board, reader, events):
            ready = rows.pop(0) if rows else True
            return {'linked': True, 'ready': ready}
        writes = []
        def reconfig_write(command, events, timeout=15):
            writes.append(command)
            if write:
                write(command)
            return ''
        with tempfile.TemporaryDirectory() as d, patch.object(m, 'read', side_effect=read), \
                patch.object(m, 'inspect', side_effect=inspect), patch.object(m, 'reconfig_write', side_effect=reconfig_write), \
                patch.object(m, 'invoke', return_value='DDR initialize succeeded (MZN-U) DDR initialize succeeded (MZN-D) '
                             'LUT is ready! (MIF-U) LUT is ready! (MIF-D)') as invoke, \
                patch.object(m.time, 'sleep') as sleep:
            rc = m.main(SETUP + ['reconfig', '--reader', '/fake/reader', '--out', d + '/r'] + self.TOOLS + list(extra))
            report = json.loads((pathlib.Path(d) / 'r' / 'report.json').read_text())
        return rc, writes, invoke.call_args_list, sleep.call_args_list, report

    def test_auto_lock_wait(self):
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, E88_AUTO_RECONFIG='1'):
            lock = pathlib.Path(d) / 'board.lock'
            out = pathlib.Path(d) / 'out'
            marker = out / 'waiting-for-board-lock'
            with lock.open('a+') as held:
                fcntl.flock(held, fcntl.LOCK_EX)
                def release(seconds):
                    self.assertEqual(seconds, 0.5)
                    self.assertTrue(marker.exists())
                    inspect.assert_not_called()
                    fcntl.flock(held, fcntl.LOCK_UN)
                def check_lock(*args):
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return {'ready': True, 'linked': True}
                def configure(*args):
                    args[7]['stuck'] = []
                    return []
                with patch.object(m.time, 'sleep', side_effect=release) as sleep, \
                        patch.object(m, 'inspect', side_effect=check_lock) as inspect, \
                        patch.object(m, 'read', return_value=0), \
                        patch.object(m, 'reconfigure', side_effect=configure) as reconfigure:
                    rc = m.main(SETUP + ['reconfig', '--reader', 'unused', '--out', str(out),
                                    '--board-lock', str(lock)] + self.TOOLS)
                self.assertEqual(rc, 0)
                sleep.assert_called_once_with(0.5)
                reconfigure.assert_called_once()
                self.assertFalse(marker.exists())
                self.assertEqual(json.loads((out / 'report.json').read_text())['board_lock_retries'], 1)
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_lock_timeout_and_manual_refusal(self):
        for automatic in (False, True):
            with self.subTest(automatic=automatic), tempfile.TemporaryDirectory() as d, \
                    patch.dict(os.environ, E88_AUTO_RECONFIG=str(int(automatic))):
                lock = pathlib.Path(d) / 'board.lock'
                out = pathlib.Path(d) / 'out'
                clock = [0.0]
                def advance(seconds):
                    clock[0] += seconds
                    self.assertLessEqual(clock[0], 30)
                with lock.open('a+') as held, patch.object(m.time, 'sleep', side_effect=advance), \
                        patch.object(m.time, 'monotonic', side_effect=lambda: clock[0]), \
                        patch.object(m, 'inspect') as inspect, patch.object(m, 'reconfigure') as reconfigure:
                    fcntl.flock(held, fcntl.LOCK_EX)
                    rc = m.main(SETUP + ['reconfig', '--reader', 'unused', '--out', str(out),
                                         '--board-lock', str(lock)] + self.TOOLS)
                    self.assertEqual(rc, 2)
                    inspect.assert_not_called()
                    reconfigure.assert_not_called()
                report = json.loads((out / 'report.json').read_text())
                self.assertEqual(bool(report.get('board_lock_timeout')), automatic)
                self.assertEqual(clock[0], 30 if automatic else 0)
                self.assertFalse((out / 'waiting-for-board-lock').exists())

    def test_order_and_prepare(self):
        # before: 3 boards; after root: 3; after all: 3; final inspection: hrtdc not ready, then ready after initialize
        rows = [True] * 9 + [True, True, False, True]
        rc, writes, calls, sleeps, report = self.run_case(rows=rows)
        self.assertEqual(rc, 0, report.get('error'))
        self.assertEqual(report['result'], 'READY')
        self.assertEqual(writes, [['/fake/rf', '192.0.2.16'], ['/fake/rf', '192.0.2.18'],
                                  ['/fake/rm', '192.0.2.30', 'up'], ['/fake/rm', '192.0.2.30', 'low'],
                                  ['/fake/rf', '192.0.2.30']])
        self.assertEqual([c.args[0] for c in calls], [['/fake/init', '192.0.2.30', 'both']])
        self.assertIn(unittest.mock.call(5), sleeps)  # the pause after each mezzanine request
        self.assertEqual([r['fpga'] for r in report['reconfig']['requests']], ['base', 'base', 'up', 'low', 'base'])
        for key in ('root_back_seconds', 'links_back_after_root_seconds', 'boards_back_seconds', 'links_back_seconds'):
            self.assertIsNotNone(report['reconfig'][key])

    def test_root_hbf_on_refuses_before_any_request(self):
        rc, writes, calls, _, report = self.run_case(hbf=1)
        self.assertEqual(rc, 2)
        self.assertEqual(writes, [])
        self.assertIn('HBF', report['error'])

    def test_board_that_does_not_answer_refuses_before_any_request(self):
        with tempfile.TemporaryDirectory() as d, patch.object(m, 'inspect', side_effect=RuntimeError('unusable register response')), \
                patch.object(m, 'reconfig_write') as write:
            rc = m.main(SETUP + ['reconfig', '--reader', '/fake/reader', '--out', d + '/r'] + self.TOOLS)
        self.assertEqual(rc, 2)
        write.assert_not_called()

    def test_bus_error_stops(self):
        def write(command):
            if command[-1] == 'low':
                raise RuntimeError('bus error on the reconfiguration request (the bus controller is stuck; a power cycle is needed)')
        rc, writes, calls, _, report = self.run_case(write=write)
        self.assertEqual(rc, 2)
        self.assertIn('power cycle', report['error'])
        self.assertEqual(writes[-1], ['/fake/rm', '192.0.2.30', 'low'])  # nothing after the failing request
        self.assertEqual(calls, [])  # no initialize

    def test_root_not_back_stops(self):
        rc, writes, calls, _, report = self.run_case(identity=lambda ip: 0, extra=['--reconfig-wait', '0'])
        self.assertEqual(rc, 2)
        self.assertEqual(writes, [['/fake/rf', '192.0.2.16']])
        self.assertIn('root firmware identity not back', report['error'])

    def test_base_only_by_default(self):
        tools = ['--initialize', '/fake/init', '--reconfig-fpga', '/fake/rf']
        saved, ReconfigTests.TOOLS = ReconfigTests.TOOLS, tools
        try:
            rc, writes, calls, _, report = self.run_case(rows=[True] * 9 + [True, True, False, True])
        finally:
            ReconfigTests.TOOLS = saved
        self.assertEqual(rc, 0, report.get('error'))
        self.assertEqual(writes, [['/fake/rf', '192.0.2.16'], ['/fake/rf', '192.0.2.18'], ['/fake/rf', '192.0.2.30']])
        self.assertFalse(report['reconfig']['mezzanines'])
        self.assertEqual([c.args[0] for c in calls], [['/fake/init', '192.0.2.30', 'both']])

    def test_skip_needs_mezzanine_reconfig(self):
        with tempfile.TemporaryDirectory() as d:
            rc = m.main(SETUP + ['reconfig', '--reader', '/fake/reader', '--initialize', '/fake/init', '--reconfig-fpga', '/fake/rf',
                                 '--skip-mzn-reconfig', 'hrtdc', '--out', d + '/r'])
            self.assertEqual(rc, 2)

    def test_tools_required(self):
        with tempfile.TemporaryDirectory() as d:
            rc = m.main(SETUP + ['reconfig', '--reader', '/fake/reader', '--initialize', '/fake/init', '--out', d + '/r'])
            self.assertEqual(rc, 2)
            rc = m.main(SETUP + ['prepare', '--reader', '/fake/reader', '--out', d + '/p'] + self.TOOLS)
            self.assertEqual(rc, 2)

    def test_reconfig_write_reports_bus_error(self):
        done = unittest.mock.Mock(returncode=0, stdout='#E UDPRBCP::DoRBCP Detected bus error\n', stderr='')
        with patch.object(m.subprocess, 'run', return_value=done):
            with self.assertRaisesRegex(RuntimeError, 'power cycle'):
                m.reconfig_write(['/fake/rf', '192.0.2.31'], [])
        timeout = unittest.mock.Mock(returncode=0, stdout='***** Timeout ! *****\n#E: [FPGAModule::WriteModule() Write error\n', stderr='')
        with patch.object(m.subprocess, 'run', return_value=timeout):
            self.assertIn('Timeout', m.reconfig_write(['/fake/rf', '192.0.2.30'], []))  # the board is reloading


class ReconfigTwoBoardsTests(unittest.TestCase):
    """A board whose bus controller is stuck is left out and the others go on; mezzanines can be left out per board."""
    IDENTITY = {'192.0.2.16': 0xf1000209, '192.0.2.18': 0x00020003, '192.0.2.30': 0xc480020a, '192.0.2.31': 0xc480020a}

    def manifest(self, d):
        import yaml
        doc = yaml.safe_load((pathlib.Path(SETUP[1])).read_text())
        doc['data_sources']['hrtdc2'] = dict(doc['data_sources']['hrtdc'], endpoint='192.0.2.31', serial='HRTDC2')
        doc['operational_control']['boards']['hrtdc2'] = dict(doc['operational_control']['boards']['hrtdc'], mac='02:00:00:00:00:31')
        path = pathlib.Path(d) / 'setup.yaml'
        path.write_text(yaml.safe_dump(doc))
        return ['--manifest', str(path)]

    def run_case(self, write=None, extra=(), identity=None):
        identity = identity or (lambda ip: self.IDENTITY[ip])
        def read(reader, ip, address, width, events):
            return 0 if address == 0x00b00000 else identity(ip)
        ready = {}
        def inspect(board, reader, events):
            row = {'linked': True, 'ready': ready.get(board['endpoint'], board['role'] != 'hrtdc')}
            return row
        def invoke(command, events, timeout=10):
            ready[command[1]] = True  # initialized
            return 'DDR initialize succeeded (MZN-U) DDR initialize succeeded (MZN-D) LUT is ready! (MIF-U) LUT is ready! (MIF-D)'
        writes = []
        def reconfig_write(command, events, timeout=15):
            writes.append(command)
            if write:
                write(command)
            return ''
        with tempfile.TemporaryDirectory() as d, patch.object(m, 'read', side_effect=read), \
                patch.object(m, 'inspect', side_effect=inspect), patch.object(m, 'reconfig_write', side_effect=reconfig_write), \
                patch.object(m, 'invoke', side_effect=invoke) as inv, patch.object(m.time, 'sleep'):
            rc = m.main(self.manifest(d) + ['reconfig', '--reader', '/fake/reader', '--out', d + '/r'] + ReconfigTests.TOOLS + list(extra))
            report = json.loads((pathlib.Path(d) / 'r' / 'report.json').read_text())
        return rc, writes, [c.args[0] for c in inv.call_args_list], report

    def test_stuck_board_is_left_out_and_the_others_go_on(self):
        def write(command):
            if command[1:] == ['192.0.2.30', 'low']:
                raise RuntimeError('bus error on the reconfiguration request (the bus controller is stuck; a power cycle is needed)')
        rc, writes, inits, report = self.run_case(write=write)
        self.assertEqual(rc, 2)
        self.assertIn('power cycle is needed for hrtdc', report['error'])
        self.assertEqual(report['reconfig']['stuck'], ['hrtdc'])
        self.assertNotIn(['/fake/rf', '192.0.2.30'], writes)  # no more requests to the stuck board
        self.assertIn(['/fake/rf', '192.0.2.31'], writes)    # the next board still goes
        self.assertEqual(inits, [['/fake/init', '192.0.2.31', 'both']])
        self.assertTrue(report['boards']['hrtdc2']['ready'])
        self.assertNotIn('hrtdc', report['boards'])
        failed = [r for r in report['reconfig']['requests'] if 'error' in r]
        self.assertEqual([(r['board'], r['fpga']) for r in failed], [('hrtdc', 'low')])

    def test_stuck_root_stops_everything(self):
        def write(command):
            if command[1] == '192.0.2.16':
                raise RuntimeError('bus error on the reconfiguration request (the bus controller is stuck; a power cycle is needed)')
        rc, writes, inits, report = self.run_case(write=write)
        self.assertEqual(rc, 2)
        self.assertEqual(writes, [['/fake/rf', '192.0.2.16']])
        self.assertEqual(inits, [])

    def test_skip_mezzanines_of_one_board(self):
        rc, writes, inits, report = self.run_case(extra=['--skip-mzn-reconfig', 'hrtdc'])
        self.assertEqual(rc, 0, report.get('error'))
        self.assertFalse([w for w in writes if w[0] == '/fake/rm' and w[1] == '192.0.2.30'])
        self.assertIn(['/fake/rf', '192.0.2.30'], writes)  # its base is still reloaded
        self.assertIn(['/fake/rm', '192.0.2.31', 'up'], writes)
        self.assertEqual(report['reconfig']['skipped_mezzanines'], ['hrtdc'])

    def test_skip_names_an_hrtdc_board(self):
        rc, writes, inits, report = self.run_case(extra=['--skip-mzn-reconfig', 'receiver'])
        self.assertEqual(rc, 2)
        self.assertEqual(writes, [])

    def test_progress_is_kept_when_it_stops(self):
        rc, writes, inits, report = self.run_case(identity=lambda ip: 0, extra=['--reconfig-wait', '0'])
        self.assertEqual(rc, 2)
        self.assertEqual([(r['board'], r['fpga']) for r in report['reconfig']['requests']], [('root', 'base')])
        self.assertIsNone(report['reconfig']['root_back_seconds'])


class OutputTests(unittest.TestCase):
    def test_enable_and_restore(self):
        with patch.object(m,'read',side_effect=[0,4,0,0]), patch.object(m,'invoke') as call:
            m.capture_with_receiver_output('r','w','receiver','root',['capture'],[])
            self.assertEqual([c.args[0] for c in call.call_args_list], [['w','receiver','30100000','04','1'],['capture'],['w','receiver','30100000','00','1']])
    def test_wrong_source_stops_before_write(self):
        with patch.object(m,'read',return_value=7),patch.object(m,'invoke') as call:
            with self.assertRaises(RuntimeError):m.capture_with_receiver_output('r','w','receiver','root',['capture'],[])
            call.assert_not_called()
    def test_uncertain_hbf_stops_restore(self):
        with patch.object(m,'read',side_effect=[0,4,1]),patch.object(m,'invoke') as call:
            with self.assertRaises(RuntimeError):m.capture_with_receiver_output('r','w','receiver','root',['capture'],[])
            self.assertEqual(len(call.call_args_list),2)

class BuilderSelectionTests(unittest.TestCase):
    def run_mode(self, extra):
        with tempfile.TemporaryDirectory() as d, patch.object(m,'inspect',return_value={'linked':True,'ready':True}), patch.object(m,'read',return_value=0), patch.object(m,'capture_with_receiver_output') as capture:
            opts=[] if extra else ['--run-number','42','--data-dir',d]
            rc=m.main(SETUP+['run','--reader','/fake/read','--writer','/fake/write','--set-hbfstate','/fake/hbf','--out',d+'/run']+opts+extra)
            self.assertEqual(rc,0)
            return capture.call_args.args[4]
    def test_default_two_source_timeframe(self):
        cmd=self.run_mode([])
        self.assertTrue(cmd[1].endswith('run-timeframe-chain.py'))
        self.assertIn('--live',cmd);self.assertIn('--set-hbfstate',cmd)
        self.assertEqual(cmd[cmd.index('--run-number')+1],'42')
    def test_explicit_legacy_stf_topology(self):
        cmd=self.run_mode(['--builder','separate-stf'])
        self.assertTrue(cmd[1].endswith('run-separate-stf.py'))
        self.assertEqual(cmd.count('--source'),2)

class RunStoragePreflightTests(unittest.TestCase):
    def test_missing_run_number_stops_before_contact(self):
        with tempfile.TemporaryDirectory() as d,patch.object(m,'inspect') as inspect:
            rc=m.main(SETUP+['run','--reader','/fake/read','--writer','/fake/write','--set-hbfstate','/fake/hbf','--out',d+'/run'])
            self.assertEqual(rc,2);inspect.assert_not_called()
    def test_existing_run_stops_before_contact(self):
        with tempfile.TemporaryDirectory() as d,patch.object(m,'inspect') as inspect:
            pathlib.Path(d,'run000042.dat').write_bytes(b'keep')
            rc=m.main(SETUP+['run','--reader','/fake/read','--writer','/fake/write','--set-hbfstate','/fake/hbf','--run-number','42','--data-dir',d,'--out',d+'/run'])
            self.assertEqual(rc,2);inspect.assert_not_called()
            self.assertEqual(pathlib.Path(d,'run000042.dat').read_bytes(),b'keep')

class MultiSourceTests(unittest.TestCase):
    def manifest(self, d, with_board=True):
        import yaml
        data = yaml.safe_load(pathlib.Path(SETUP[1]).read_text())
        data['data_sources']['hrtdc2'] = dict(data['data_sources']['hrtdc'], endpoint='192.0.2.31')
        if with_board:
            data['operational_control']['boards']['hrtdc2'] = dict(data['operational_control']['boards']['hrtdc'])
        path = pathlib.Path(d, 'setup.yaml'); path.write_text(yaml.safe_dump(data)); return str(path)
    def run_with(self, with_board):
        with tempfile.TemporaryDirectory() as d, patch.object(m,'inspect',return_value={'linked':True,'ready':True}), patch.object(m,'read',return_value=0), patch.object(m,'capture_with_receiver_output') as capture:
            rc=m.main(['--manifest',self.manifest(d,with_board),'run','--reader','/r','--writer','/w','--set-hbfstate','/h','--run-number','42','--data-dir',d,'--out',d+'/run'])
            return rc,capture
    def test_three_sources_start_timeframe_chain(self):
        rc,capture=self.run_with(True)
        self.assertEqual(rc,0);capture.assert_called_once()
    def test_source_without_board_check_never_starts(self):
        rc,capture=self.run_with(False)
        self.assertEqual(rc,2);capture.assert_not_called()
    def test_unknown_link_mask_is_not_linked(self):
        board={'endpoint':'ip','serial':'s','interface':'d','source':'src','mac':'aa','identity_address':0,'identity_value':1,'link_mask':None,'role':'root'}
        with patch.object(m,'invoke',side_effect=['dev d src src','ip lladdr aa REACHABLE']), patch.object(m,'read',side_effect=[1,7,7,7]):
            self.assertFalse(m.inspect(board,'r',[])['linked'])

class WebctlTests(unittest.TestCase):
    def test_webctl_passed_to_timeframe_chain(self):
        with tempfile.TemporaryDirectory() as d, patch.object(m,'inspect',return_value={'linked':True,'ready':True}), patch.object(m,'read',return_value=0), patch.object(m,'capture_with_receiver_output') as capture:
            rc=m.main(SETUP+['run','--reader','/r','--writer','/w','--set-hbfstate','/h','--run-number','42','--data-dir',d,'--out',d+'/run','--webctl','127.0.0.1:8080'])
            self.assertEqual(rc,0)
            cmd=capture.call_args.args[4]
            self.assertEqual(cmd[cmd.index('--webctl')+1],'127.0.0.1:8080')
    def outcome(self, webctl, hooks=None, data=b''):
        with tempfile.TemporaryDirectory() as d:
            out=pathlib.Path(d)/'run';(out/'timeframe').mkdir(parents=True)
            if hooks:(out/'timeframe'/'hooks.jsonl').write_text(''.join(m.json.dumps(h)+'\n' for h in hooks))
            data_file=pathlib.Path(d)/'run000042.dat'
            if data:data_file.write_bytes(data)
            return m.capture_outcome(out,data_file,webctl)
    def test_session_without_run_has_no_data(self):
        r=self.outcome('127.0.0.1:8080',hooks=[])
        self.assertEqual(r['result'],'NO_DATA');self.assertEqual(r['runs_started'],0);self.assertFalse(r['data_file_exists'])
    def test_failed_run_hook_does_not_count(self):
        r=self.outcome('127.0.0.1:8080',hooks=[{'event':'pre-run','status':'OK'},{'event':'post-run','status':'FAILED'}])
        self.assertEqual(r['result'],'NO_DATA')
    def test_data_file_means_capture(self):
        r=self.outcome('127.0.0.1:8080',hooks=[{'event':'post-run','status':'OK'}],data=b'x'*16)
        self.assertEqual(r['result'],'CAPTURE_COMPLETED_REQUIRES_DECODE');self.assertEqual(r['data_file_bytes'],16)
    def test_run_under_another_number_is_noted(self):
        r=self.outcome('127.0.0.1:8080',hooks=[{'event':'post-run','status':'OK'}]*2)
        self.assertEqual(r['result'],'CAPTURE_COMPLETED_REQUIRES_DECODE');self.assertEqual(r['runs_started'],2);self.assertIn('note',r)
    def test_fixed_capture_without_file_has_no_data(self):
        self.assertEqual(self.outcome(None)['result'],'NO_DATA')
        self.assertEqual(self.outcome(None,data=b'x')['result'],'CAPTURE_COMPLETED_REQUIRES_DECODE')
    def test_report_of_run_17(self):
        """Session of run 17 (2026-11-24): devices stayed IDLE, no hook, no file -> NO_DATA."""
        self.assertEqual(self.outcome('127.0.0.1:18080',hooks=[])['result'],'NO_DATA')
    def test_sc_filter_passed_to_timeframe_chain(self):
        with tempfile.TemporaryDirectory() as d, patch.object(m,'inspect',return_value={'linked':True,'ready':True}), patch.object(m,'read',return_value=0), patch.object(m,'capture_with_receiver_output') as capture:
            rc=m.main(SETUP+['run','--reader','/r','--writer','/w','--set-hbfstate','/h','--run-number','42','--data-dir',d,'--out',d+'/run','--sc-filter-prescale','100','--e88-param','/p/index.txt'])
            self.assertEqual(rc,0)
            cmd=capture.call_args.args[4]
            self.assertEqual(cmd[cmd.index('--sc-filter-prescale')+1],'100');self.assertEqual(cmd[cmd.index('--e88-param')+1],'/p/index.txt')
    def test_sc_filter_needs_prescale_and_param(self):
        for extra in (['--sc-filter-prescale','0','--e88-param','/p'],['--sc-filter-prescale','10']):
            with tempfile.TemporaryDirectory() as d, patch.object(m,'inspect') as inspect, patch.object(m,'capture_with_receiver_output') as capture:
                rc=m.main(SETUP+['run','--reader','/r','--writer','/w','--set-hbfstate','/h','--run-number','42','--data-dir',d,'--out',d+'/run']+extra)
                self.assertEqual(rc,2);inspect.assert_not_called();capture.assert_not_called()
    def test_prescale_filter_passed_to_timeframe_chain(self):
        with tempfile.TemporaryDirectory() as d, patch.object(m,'inspect',return_value={'linked':True,'ready':True}), patch.object(m,'read',return_value=0), patch.object(m,'capture_with_receiver_output') as capture:
            rc=m.main(SETUP+['run','--reader','/r','--writer','/w','--set-hbfstate','/h','--run-number','42','--data-dir',d,'--out',d+'/run','--prescale-filter','100'])
            self.assertEqual(rc,0)
            cmd=capture.call_args.args[4]
            self.assertEqual(cmd[cmd.index('--prescale-filter')+1],'100');self.assertNotIn('--sc-filter-prescale',cmd)
    def test_run_without_side_filter_warns_but_runs(self):
        for extra, warns in (([], True), (['--prescale-filter', '100'], False), (['--no-file'], False)):
            with self.subTest(extra=extra), tempfile.TemporaryDirectory() as d, patch.object(m,'inspect',return_value={'linked':True,'ready':True}), patch.object(m,'read',return_value=0), patch.object(m,'capture_with_receiver_output'), patch('sys.stderr') as err:
                rc=m.main(SETUP+['run','--reader','/r','--writer','/w','--set-hbfstate','/h','--run-number','42','--data-dir',d,'--out',d+'/run']+extra)
                self.assertEqual(rc,0)
                report=json.loads(pathlib.Path(d,'run','report.json').read_text())
                self.assertEqual(bool(report.get('warnings')), warns)
                self.assertEqual(any('no side-output filter' in str(c) for c in err.write.call_args_list), warns)
    def mezzanine_run(self, action, control, extra=()):
        row = lambda v: {'version': '0x804d0209', 'firmware': 'wotot', 'control': control, 'inversion': 1 if control & 4 else 0}
        with tempfile.TemporaryDirectory() as d, patch.object(m,'inspect',return_value={'linked':True,'ready':True}), patch.object(m,'read',return_value=0), patch.object(m,'capture_with_receiver_output') as capture:
            cfg=pathlib.Path(d,'mzn.yaml');cfg.write_text('boards:\n  hrtdc: {slots: [up], inversion: 1}\n')
            found={'hrtdc':{'up':row(0)}}
            with patch.object(m.mznctl,'survey',return_value=found):
                opts=['--run-number','42','--data-dir',d,'--set-hbfstate','/h','--writer','/w','--prescale-filter','100'] if action=='run' else []
                rc=m.main(SETUP+[action,'--reader','/r','--mezzanines',str(cfg),'--mzn-reader','/mr','--out',d+'/run']+opts+list(extra))
            report=json.loads(pathlib.Path(d,'run','report.json').read_text())
            return rc,report,capture
    def test_run_refuses_a_mezzanine_that_differs_from_the_configuration(self):
        rc,report,capture=self.mezzanine_run('run',0)
        self.assertEqual(rc,2);capture.assert_not_called()
        self.assertIn('polarity inversion is 0, configured 1',report['error'])
    def test_run_refuses_an_hrtdc_board_missing_from_the_mezzanine_configuration(self):
        with tempfile.TemporaryDirectory() as d, patch.object(m,'inspect',return_value={'linked':True,'ready':True}), patch.object(m,'read',return_value=0), patch.object(m,'capture_with_receiver_output') as capture:
            cfg=pathlib.Path(d,'mzn.yaml');cfg.write_text('boards: {}\n')
            with patch.object(m.mznctl,'survey',return_value={}):
                rc=m.main(SETUP+['run','--reader','/r','--mezzanines',str(cfg),'--mzn-reader','/mr','--out',d+'/run','--run-number','42','--data-dir',d,'--set-hbfstate','/h','--writer','/w','--prescale-filter','100'])
            capture.assert_not_called();self.assertEqual(rc,2)
    def mzn_writer_run(self, rows, cfg_text='boards:\n  hrtdc: {slots: [up], inversion: 1}\n', extra=()):
        with tempfile.TemporaryDirectory() as d, patch.object(m,'inspect',return_value={'linked':True,'ready':True}), patch.object(m,'read',return_value=0), patch.object(m,'capture_with_receiver_output',side_effect=RuntimeError('stop after preflight')) as capture:
            cfg=pathlib.Path(d,'mzn.yaml');cfg.write_text(cfg_text)
            with patch.object(m.mznctl,'survey',side_effect=rows) as survey, patch.object(m.mznctl,'apply',return_value=[{'board':'hrtdc','slot':'up','old':0,'new':4,'written':True,'read_back':4}]) as apply:
                rc=m.main(SETUP+['run','--reader','/r','--mezzanines',str(cfg),'--mzn-reader','/mr','--mzn-writer','/mw','--out',d+'/run','--run-number','42','--data-dir',d,'--set-hbfstate','/h','--writer','/w','--prescale-filter','100']+list(extra))
            report=json.loads(pathlib.Path(d,'run','report.json').read_text())
            return rc,report,capture,survey,apply
    def test_run_with_mzn_writer_sets_a_cleared_inversion_and_goes_on(self):
        row = lambda c, fw='wotot': {'version': '0x804d0209', 'firmware': fw, 'control': c, 'inversion': 1 if c & 4 else 0}
        rc,report,capture,survey,apply=self.mzn_writer_run([{'hrtdc':{'up':row(0)}},{'hrtdc':{'up':row(4)}}])
        apply.assert_called_once();self.assertEqual(survey.call_count,2);capture.assert_called_once()
        self.assertEqual(report['mezzanines_set'][0]['read_back'],4)
        self.assertEqual(report['mezzanines']['hrtdc']['up']['inversion'],1)
        self.assertNotIn('mezzanine settings differ',report.get('error',''))
    def test_run_with_mzn_writer_still_refuses_what_writing_cannot_fix(self):
        row = {'version': '0x804d0208', 'firmware': 'tot', 'control': 0, 'inversion': 0}
        rc,report,capture,survey,apply=self.mzn_writer_run([{'hrtdc':{'up':row}}])
        self.assertEqual(rc,2);apply.assert_not_called();capture.assert_not_called()
        self.assertIn('firmware is tot',report['error'])
    def test_run_with_mzn_writer_does_not_write_when_the_configuration_is_incomplete(self):
        row = {'version': '0x804d0209', 'firmware': 'wotot', 'control': 0, 'inversion': 0}
        rc,report,capture,survey,apply=self.mzn_writer_run([{'hrtdc':{'up':row,'low':row}}],cfg_text='boards:\n  hrtdc: {slots: [up, low], inversion: {up: 1}}\n')
        self.assertEqual(rc,2);apply.assert_not_called();capture.assert_not_called()
    def test_mzn_writer_needs_run_and_mezzanines(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(m.main(SETUP+['status','--reader','/r','--mzn-writer','/mw','--out',d+'/run']),2)
    def test_status_reports_the_mezzanine_mismatch_without_failing(self):
        rc,report,_=self.mezzanine_run('status',0)
        self.assertEqual(rc,0)
        self.assertEqual(report['mezzanines']['hrtdc']['up']['version'],'0x804d0209')
        self.assertTrue(any('polarity inversion' in w for w in report['warnings']))
    def test_mezzanine_options_go_together(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(m.main(SETUP+['status','--reader','/r','--mezzanines','/x','--out',d+'/run']),2)
    def test_one_side_filter_per_session(self):
        with tempfile.TemporaryDirectory() as d, patch.object(m,'inspect') as inspect, patch.object(m,'capture_with_receiver_output') as capture:
            rc=m.main(SETUP+['run','--reader','/r','--writer','/w','--set-hbfstate','/h','--run-number','42','--data-dir',d,'--out',d+'/run','--prescale-filter','100','--sc-filter-prescale','100','--e88-param','/p'])
            self.assertEqual(rc,2);inspect.assert_not_called();capture.assert_not_called()
    def run_with(self, extra):
        with tempfile.TemporaryDirectory() as d, patch.object(m,'inspect',return_value={'linked':True,'ready':True}), patch.object(m,'read',return_value=0), patch.object(m,'capture_with_receiver_output') as capture:
            rc=m.main(SETUP+['run','--reader','/r','--writer','/w','--set-hbfstate','/h','--run-number','42','--data-dir',d,'--out',d+'/run']+extra)
            self.assertEqual(rc,0)
            return capture.call_args.args[4]
    def test_analyzer_passed_to_timeframe_chain(self):
        cmd=self.run_with(['--webctl','127.0.0.1:8080','--analyzer-http','127.0.0.1:18090','--e88-param','/p/index.txt'])
        self.assertEqual(cmd[cmd.index('--analyzer-http')+1],'127.0.0.1:18090')
        self.assertEqual(cmd[cmd.index('--e88-param')+1],'/p/index.txt')
    def test_analyzer_with_sc_filter_shares_the_parameters(self):
        cmd=self.run_with(['--analyzer-http','127.0.0.1:18090','--sc-filter-prescale','100','--e88-param','/p/index.txt'])
        self.assertEqual(cmd.count('--e88-param'),1);self.assertIn('--analyzer-http',cmd)
    def test_analyzer_without_parameters(self):
        cmd=self.run_with(['--analyzer-http','127.0.0.1:18090'])
        self.assertIn('--analyzer-http',cmd);self.assertNotIn('--e88-param',cmd)
    def test_analyzer_rejected_outside_timeframe_run(self):
        with tempfile.TemporaryDirectory() as d, patch.object(m,'inspect') as inspect, patch.object(m,'capture_with_receiver_output') as capture:
            rc=m.main(SETUP+['run','--reader','/r','--writer','/w','--set-hbfstate','/h','--out',d+'/run','--builder','separate-stf','--analyzer-http','127.0.0.1:18090'])
            self.assertEqual(rc,2);inspect.assert_not_called();capture.assert_not_called()
    def test_filter_only_outcome(self):
        with tempfile.TemporaryDirectory() as d:
            out = pathlib.Path(d)
            (out / 'timeframe').mkdir()
            self.assertEqual(m.filter_only_outcome(out, 2, 1)['result'], 'NO_DATA')
            summaries = {'first': {'bytes_out': 1}, 'second': {'bytes_out': 2}}
            for fail, expected in ((0, 'FILTER_ONLY'), (1, 'FILTER_INCOMPLETE')):
                summaries['second']['send_failed'] = fail
                (out / 'timeframe/report.json').write_text(json.dumps({'side_filter_summaries': summaries}))
                self.assertEqual(m.filter_only_outcome(out, 2, 1)['result'], expected)
                self.assertEqual(m.filter_only_outcome(out, 2, 2)['result'], 'FILTER_INCOMPLETE')

    def test_filter_only_qa_preset(self):
        with tempfile.NamedTemporaryFile() as index:
            cmd = self.run_with(['--filter-only-qa', '--e88-param', index.name,
                                 '--initial-filter-settings', 'off:1', '--prescale-filter', '5',
                                 '--filter-b2tt-sc-gate=-1250,-950'])
        for flag in ('--no-file', '--filter-without-file', '--filter-b2tt-sc-gate=-1150,-1000',
                     '--filter-b2tt-slope=8.0003242', '--filter-b2tt-records=500'):
            self.assertIn(flag, cmd)
        for flag, value in [('--filter-kind', 'b2tt-sc-qa'), ('--sc-filter-prescale', '100'), ('--filter-workers', '10')]:
            self.assertEqual(cmd[cmd.index(flag)+1], value)
        self.assertNotIn('--initial-filter-settings', cmd)
        self.assertNotIn('--prescale-filter', cmd)
        with tempfile.TemporaryDirectory() as d, patch.object(m, 'inspect') as inspect:
            rc = m.main(SETUP + ['run', '--reader', '/r', '--filter-only-qa', '--out', d+'/run'])
            self.assertEqual(rc, 2)
            inspect.assert_not_called()
            self.assertIn('--e88-param', json.loads(pathlib.Path(d, 'run/report.json').read_text())['error'])

    def test_no_file_passed_to_timeframe_chain(self):
        cmd=self.run_with(['--webctl','127.0.0.1:8080','--no-file','--analyzer-http','127.0.0.1:18090','--sc-filter-prescale','100','--e88-param','/p/index.txt'])
        self.assertIn('--no-file',cmd);self.assertIn('--analyzer-http',cmd)
        # the chain decides to skip the filter; daqctl passes the options unchanged
        self.assertIn('--sc-filter-prescale',cmd)
    def test_filter_options_passed_to_timeframe_chain(self):
        cmd=self.run_with(['--webctl','127.0.0.1:8080','--no-file','--filter-without-file','--sc-filter-prescale','3000','--e88-param','/p/index.txt','--filter-kind','sc-mrpc-pairs','--filter-workers','6'])
        self.assertEqual(cmd[cmd.index('--filter-kind')+1],'sc-mrpc-pairs');self.assertEqual(cmd[cmd.index('--filter-workers')+1],'6');self.assertIn('--filter-without-file',cmd)
    def test_filter_windows_passed_to_timeframe_chain(self):
        cmd=self.run_with(['--webctl','127.0.0.1:8080','--sc-filter-prescale','100','--e88-param','/p/index.txt','--filter-kind','sc-mrpc-pairs',
                           '--filter-sc-pair-window','10','--filter-mrpc-pair-window','16','--filter-sc-mrpc-window=-5,20'])
        self.assertIn('--filter-sc-pair-window=10.0',cmd);self.assertIn('--filter-mrpc-pair-window=16.0',cmd);self.assertIn('--filter-sc-mrpc-window=-5,20',cmd)
        cmd=self.run_with(['--webctl','127.0.0.1:8080','--sc-filter-prescale','100','--e88-param','/p/index.txt'])
        self.assertFalse([c for c in cmd if str(c).startswith('--filter-sc')])
    def test_initial_filter_settings_passed_to_timeframe_chain(self):
        cmd=self.run_with(['--webctl','127.0.0.1:8080','--sc-filter-prescale','100','--e88-param','/p/index.txt','--initial-filter-settings','sc-mrpc:50'])
        self.assertEqual(cmd[cmd.index('--initial-filter-settings')+1],'sc-mrpc:50')
        self.assertNotIn('--initial-filter-settings',self.run_with(['--webctl','127.0.0.1:8080','--prescale-filter','100']))
    def test_initial_filter_settings_rejected_outside_timeframe_run(self):
        with tempfile.TemporaryDirectory() as d, patch.object(m,'inspect') as inspect:
            rc=m.main(SETUP+['run','--reader','/r','--writer','/w','--set-hbfstate','/h','--out',d+'/run','--builder','separate-stf','--initial-filter-settings','off:1'])
            self.assertEqual(rc,2);inspect.assert_not_called()
    def test_filter_options_rejected_outside_timeframe_run(self):
        with tempfile.TemporaryDirectory() as d, patch.object(m,'inspect') as inspect:
            rc=m.main(SETUP+['run','--reader','/r','--writer','/w','--set-hbfstate','/h','--out',d+'/run','--builder','separate-stf','--filter-workers','4'])
            self.assertEqual(rc,2);inspect.assert_not_called()
    def test_dqm_bind_passed_to_timeframe_chain(self):
        cmd=self.run_with(['--webctl','127.0.0.1:8080','--no-file','--dqm-bind','192.0.2.5:5601'])
        self.assertEqual(cmd[cmd.index('--dqm-bind')+1],'192.0.2.5:5601');self.assertIn('--no-file',cmd)
    def test_sampled_monitor_with_recording_and_filter(self):
        cmd=self.run_with(['--dqm-bind','192.0.2.5:5601','--monitor-prescale','17','--prescale-filter','10'])
        self.assertNotIn('--no-file',cmd)
        for key,value in [('--monitor-prescale','17'),('--prescale-filter','10'),('--dqm-bind','192.0.2.5:5601')]:
            self.assertEqual(cmd[cmd.index(key)+1],value)

    def test_dqm_bind_rejected_with_analyzer_or_outside_timeframe_run(self):
        for extra,builder in ((['--analyzer-http','127.0.0.1:18090'],'timeframe'),([],'separate-stf')):
            with tempfile.TemporaryDirectory() as d, patch.object(m,'inspect') as inspect:
                rc=m.main(SETUP+['run','--reader','/r','--writer','/w','--set-hbfstate','/h','--out',d+'/run','--builder',builder,'--no-file','--dqm-bind','192.0.2.5:5601']+extra)
                self.assertEqual(rc,2);inspect.assert_not_called()
    def test_no_file_outcome(self):
        with tempfile.TemporaryDirectory() as d:
            out=pathlib.Path(d)/'run';(out/'timeframe').mkdir(parents=True)
            (out/'timeframe'/'hooks.jsonl').write_text(m.json.dumps({'event':'post-run','status':'OK'})+'\n')
            r=m.capture_outcome(out,pathlib.Path(d)/'run000042.dat','127.0.0.1:8080',no_file=True)
        self.assertEqual(r['result'],'NO_FILE');self.assertEqual(r['runs_started'],1)
    def test_no_file_rejected_outside_timeframe_run(self):
        with tempfile.TemporaryDirectory() as d, patch.object(m,'inspect') as inspect:
            rc=m.main(SETUP+['run','--reader','/r','--writer','/w','--set-hbfstate','/h','--out',d+'/run','--builder','separate-stf','--no-file'])
            self.assertEqual(rc,2);inspect.assert_not_called()
    def test_webctl_rejected_outside_timeframe_run(self):
        with tempfile.TemporaryDirectory() as d, patch.object(m,'inspect') as inspect:
            rc=m.main(SETUP+['status','--reader','/r','--out',d+'/s','--webctl','127.0.0.1:8080'])
            self.assertEqual(rc,2);inspect.assert_not_called()


class ReleaseGuardTests(unittest.TestCase):
    """A run needs a clean tagged checkout; --allow-untagged is for tests and is recorded."""
    def setUp(self):
        import subprocess
        self.tmp = tempfile.TemporaryDirectory(); self.repo = pathlib.Path(self.tmp.name, 'repo'); self.repo.mkdir()
        git = lambda *a: subprocess.run(['git', '-C', str(self.repo), '-c', 'user.name=t', '-c', 'user.email=t@example.com', *a], check=True, capture_output=True)
        git('init', '-q'); (self.repo / 'f').write_text('x'); git('add', '.'); git('commit', '-qm', 'c'); self.git = git
        self.real = patch.object(m.release_info, 'check', side_effect=REAL_CHECK); self.real.start()
        self.root = patch.object(m, 'ROOT', self.repo); self.root.start()
    def tearDown(self):
        self.root.stop(); self.real.stop(); self.tmp.cleanup()
    def run_case(self, *extra):
        d = self.tmp.name
        with patch.object(m, 'inspect', return_value={'linked': True, 'ready': True}) as inspect, patch.object(m, 'read', return_value=0), \
                patch.object(m, 'capture_with_receiver_output') as capture:
            rc = m.main(SETUP + ['run', '--reader', '/r', '--writer', '/w', '--set-hbfstate', '/h', '--run-number', '42', '--data-dir', d, '--out', d + '/run', *extra])
            return rc, inspect, capture, json.loads(pathlib.Path(d, 'run/report.json').read_text())
    def test_untagged_checkout_is_refused_before_any_board_is_touched(self):
        rc, inspect, capture, report = self.run_case()
        self.assertEqual(rc, 2); inspect.assert_not_called(); capture.assert_not_called()
        self.assertIn('not a clean tagged release', report['error']); self.assertFalse(pathlib.Path(self.tmp.name, 'run/preflight.json').exists())
    def test_allow_untagged_runs_and_records_it(self):
        rc, inspect, capture, report = self.run_case('--allow-untagged')
        self.assertEqual(rc, 0); self.assertTrue(report['release']['allowed_untagged']); self.assertIn('HEAD is not exactly on a tag', report['release']['problems'])
        cmd = capture.call_args.args[4]
        self.assertIn('--allow-untagged', cmd); self.assertEqual(cmd[cmd.index('--preflight') + 1], str(pathlib.Path(self.tmp.name, 'run/preflight.json').resolve()))
        pre = json.loads(pathlib.Path(self.tmp.name, 'run/preflight.json').read_text())
        self.assertTrue(pre['release']['allowed_untagged']); self.assertEqual(set(pre['boards']), set(report['boards']))
        self.assertEqual(pre['roles']['receiver'], 'receiver'); self.assertEqual(set(pre['roles']), set(pre['boards']))
    def test_clean_tag_runs_without_the_option(self):
        self.git('tag', 'v1')
        rc, inspect, capture, report = self.run_case()
        self.assertEqual(rc, 0); self.assertEqual(report['release']['tag'], 'v1'); self.assertFalse(report['release']['allowed_untagged'])
        self.assertNotIn('--allow-untagged', capture.call_args.args[4])
    def test_a_change_in_a_tagged_checkout_is_refused(self):
        self.git('tag', 'v1'); (self.repo / 'f').write_text('changed')
        rc, inspect, capture, report = self.run_case()
        self.assertEqual(rc, 2); self.assertIn('local change', report['error']); inspect.assert_not_called()
    def test_status_and_prepare_are_not_refused(self):
        d = self.tmp.name
        with patch.object(m, 'inspect', return_value={'linked': True, 'ready': True}), patch.object(m, 'read', return_value=0):
            self.assertEqual(m.main(SETUP + ['status', '--reader', '/r', '--out', d + '/st']), 0)
    def test_hul_version_is_read_and_passed_on(self):
        d = pathlib.Path(self.tmp.name)
        def fake_invoke(command, events, timeout=10):
            out = pathlib.Path(command[command.index('--out') + 1]); out.mkdir(parents=True)
            (out / 'report.json').write_text(json.dumps({'version': '0x4c310201'})); return 'ok'
        with patch.object(m, 'invoke', side_effect=fake_invoke) as invoke, patch.object(m, 'inspect', return_value={'linked': True, 'ready': True}), \
                patch.object(m, 'read', return_value=0), patch.object(m, 'capture_with_receiver_output') as capture:
            rc = m.main(SETUP + ['run', '--reader', '/r', '--writer', '/w', '--set-hbfstate', '/h', '--run-number', '42', '--data-dir', str(d), '--out', str(d / 'run'),
                                 '--allow-untagged', '--hul-trgctl', '/x/trgctl.py', '--hul-state', '/x/state'])
        self.assertEqual(rc, 0); pre = json.loads((d / 'run/preflight.json').read_text())
        self.assertEqual(pre['hul_trigger']['version'], '0x4c310201')
        cmd = capture.call_args.args[4]; self.assertEqual(cmd[cmd.index('--hul-state') + 1], '/x/state')
        self.assertEqual(invoke.call_args.args[0][1:3], ['/x/trgctl.py', 'version'])

if __name__=='__main__':unittest.main()
