"""Exercise the server with no browser, local inputs and no hardware hooks."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
from unittest.mock import Mock

from test_session_server import m
from server_sync import Driver, Tracker, summary


def sample(run=1, start='a', state='RUNNING', fresh=False):
    return dict(run=run, state=state, start=start, fresh=fresh, generation='owner')


class TrackingTests(unittest.TestCase):
    def setUp(self):
        self.t = Tracker()
        self.now = 0

    def pair(self, data, state='READY', run=7):
        self.now += 2
        self.assertIsNone(self.t.observe(data, state, run, self.now-1))
        return self.t.observe(data, state, run, self.now)

    def test_join_stop_and_rollover(self):
        self.assertIsNone(self.pair(sample(state='STOPPED'), 'RUNNING'))
        self.assertIsNone(self.pair(sample(), 'RUNNING'))
        self.assertIsNone(self.pair(sample(2), 'RUNNING'))
        self.assertEqual(self.pair(sample(2, 'b'), 'RUNNING'), 'STOP')
        self.assertEqual(self.pair(sample(2, 'b'), 'READY', 8), 'RUN')
        self.assertIsNone(self.pair(sample(2, 'b'), 'RUNNING', 8))
        self.assertEqual(self.pair(sample(2, 'b', 'STOPPED'), 'RUNNING', 8), 'STOP')
        self.assertIsNone(self.pair(sample(2, 'b'), 'READY', 9))

    def test_recheck_after_gap_or_invalid_input(self):
        self.assertEqual(self.pair(sample()), 'RUN')
        self.assertIsNone(self.pair(sample(), 'RUNNING'))
        self.assertIsNone(self.t.observe({'error':'stale'}, 'RUNNING', 7, 5))
        self.assertIsNone(self.t.observe(sample(2, 'b', fresh=True), 'RUNNING', 7, 6))
        self.assertIsNone(self.t.observe(sample(2, 'b'), 'RUNNING', 7, 12))
        self.assertIsNone(self.t.observe(sample(2, 'b'), 'RUNNING', 8, 13))
        self.assertIsNone(self.t.observe(sample(1), 'RUNNING', 8, 14))
        self.now = 14
        self.assertEqual(self.pair(sample(2, 'b'), 'RUNNING', 8), 'STOP')

    def test_manual_stop_without_timestamp(self):
        self.assertIsNone(self.pair(sample(3, None), 'RUNNING'))
        self.t.manual = True
        self.assertIsNone(self.pair(sample(3, None)))
        self.assertEqual(self.pair(sample(4, None)), 'RUN')

    def test_partial_or_replaced_devices(self):
        expected = {'A':'A-1', 'B':'B-1'}
        def row(k):
            return dict(service=k, instances=[dict(instance=k+'-1', state='READY')])
        msg = dict(services=[row('A')])
        self.assertIsNone(summary(msg, expected))
        msg['services'].append(row('B'))
        self.assertEqual(summary(msg, expected), 'READY')
        msg['services'][1]['instances'][0]['instance'] = 'B-2'
        self.assertIsNone(summary(msg, expected))


class DriverTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.s = s = m.Sessions(dict(SESSION_OUT_BASE=tmp.name, SESSION_DATA_DIR=tmp.name), None)
        s.state = lambda: dict(out=tmp.name, running=True, controller_up=True)
        s.end_id = lambda state: 'session'
        s.sync.reset(True, True)
        s.sync.change(True, s.sync.version, 'a'*32)
        self.d = d = Driver(s, tmp.name, s.sync.token, s.sync.version, True, '')
        s.driver = d
        d.end_id = 'session'
        d.link = Mock()
        d.number, d.latest, d.devices = 42, 41, 'devices'
        s.advance_recovery = Mock(return_value={})
        self.sent = lambda: [c.args[1] for c in d.link.send.call_args_list if c.args[0]=='redis-publish']

    def step(self, state, data=None):
        self.d.updated = time.monotonic()
        self.d.state = state
        self.d.tick(sample() if data is None else data, self.d.updated)

    def test_restart_without_browser(self):
        for state in [None, 'IDLE', 'IDLE', 'DEVICE READY', 'DEVICE READY', 'READY', 'READY', 'READY']:
            self.step(state)
        self.assertEqual(self.sent(), ['CONNECT', 'INIT TASK', 'RUN'])
        self.step('READY', sample(state='STOPPED'))
        self.step('RUNNING')
        self.step('RUNNING')
        self.assertEqual(self.sent()[-1], 'STOP')
        self.assertEqual(sum(c.args[0]=='redis-incr' for c in self.d.link.send.call_args_list), 1)

    def test_ready_waits_for_e16_and_new_summary(self):
        for state in ['IDLE', 'DEVICE READY', 'READY', 'READY']:
            self.step(state, sample(state='STOPPED'))
        self.step('READY')
        self.d.tick(sample(), self.d.updated)
        self.assertEqual(self.sent(), ['CONNECT', 'INIT TASK'])
        self.step('READY')
        self.assertEqual(self.sent()[-1], 'RUN')

    def test_stop_reset_and_authorized_end(self):
        self.d.initializing = False
        self.s.advance_recovery.side_effect = lambda *a: dict(recovery='stop', end_authorized=a[3])
        for state in ['RUNNING','RUNNING',None,'READY','DEVICE READY','IDLE']:
            self.step(state)
        self.assertEqual(self.sent(), ['STOP','RESET TASK','RESET DEVICE','END'])
        self.assertTrue(self.d.done)

    def test_off_fences_inflight_command(self):
        self.d.initializing = False
        self.step('READY')
        self.s.change_sync('session', False, self.s.sync.version, '')
        with self.assertRaises(ValueError):
            self.d.dispatch('RUN')
        self.assertFalse(self.sent())

    def test_manual_race(self):
        self.d.initializing = False
        self.step('RUNNING')
        self.s.manual_command('session', self.s.sync.version, 'STOP')
        with self.assertRaises(ValueError):
            self.s.manual_command('session', self.s.sync.version, 'STOP')
        self.assertEqual(self.sent(), ['STOP'])

    def test_no_replay_during_controller_disconnect(self):
        self.step('IDLE')
        self.d.link, link = None, self.d.link
        self.step('IDLE')
        self.d.link = link
        self.step('IDLE')
        self.assertEqual(self.sent(), ['CONNECT'])
        with self.assertRaisesRegex(ValueError, 'timed out'):
            self.d.tick(sample(), self.d.deadline+1)

    def test_alarm_to_authorized_end_with_no_page(self):
        s = self.s
        s.start_recovery_worker = Mock()
        del s.advance_recovery
        s.env['SESSION_ALARM_DIR'] = str(s.base)
        self.d.folder.mkdir()
        hook = dict(event='post-run', status='OK', run_number=41, time=time.time()-1)
        (self.d.folder/'hooks.jsonl').write_text(json.dumps(hook)+'\n')
        self.d.initializing = False
        self.step('RUNNING')
        self.step('RUNNING')
        m.auto_reconfig.publish(s.base, 'seu', time.time())
        for state in ('RUNNING', None, 'READY', 'DEVICE READY', 'IDLE'):
            self.step(state)
        self.assertEqual(self.sent(), ['STOP', 'RESET TASK', 'RESET DEVICE', 'END'])
        self.assertTrue(s.recovery.handoff)
        s.start_recovery_worker.assert_called_once()

    def test_late_manual_request_rejected(self):
        self.d.initializing = False
        self.step('READY')
        for end, version in [('old', self.s.sync.version), ('session', 'old')]:
            with self.assertRaises(ValueError):
                self.s.manual_command(end, version, 'RUN')
        self.assertFalse(self.sent())

    @unittest.skipUnless(shutil.which('gjs'), 'requires GJS')
    def test_controller_observes_without_claiming(self):
        page = (m.ROOT/'nestdaq/webctl/daq-webctl.html').read_text()
        script = page[page.index('const syncBox'):page.index('        async function PressTransition')]
        subprocess.run(['gjs', '-c', """
let forcePending=false, pageSession='one', reloads=0;
const location={reload(){reloads++;}};
const elements={};
const document={getElementById:id=>elements[id]||(elements[id]={form:{querySelectorAll:()=>[]}})};
""" + script + """
const sync={enabled:true,reconfig:true,resume:true,note:'tracking'};
const info={sync,session_running:true,controller_up:true,end_id:'one'};
ObserveSync(info);
if (!syncBox.checked || reloads || !syncNote.textContent.includes('tracking')) throw Error('owner');
ObserveSync({...info,sync:{enabled:false}});
if (syncBox.checked) throw Error('off');
ObserveSync({...info,end_id:'two'});
ObserveSync({...info,end_id:'two'});
if (reloads!==1 || !syncBox.disabled) throw Error('reload');
"""], check=True, timeout=5)

    def test_no_browser_poll_or_unload_disarm(self):
        text = (m.ROOT/'nestdaq/webctl/daq-webctl.html').read_text()
        for part in ('pagehide', 'sessionStorage', 'PollSync(', 'FollowE16(', 'resume-stop'):
            self.assertNotIn(part, text)
        handler = object.__new__(m.Handler)
        handler.path = '/auto-sync'
        body = b'action=track'
        handler.headers = {'Origin':'http://test','Host':'test','Content-Length':str(len(body))}
        handler.rfile = io.BytesIO(body)
        handler.sessions = self.s
        handler.send = Mock()
        handler.do_POST()
        self.assertEqual(handler.send.call_args.args[0], 409)


@unittest.skipUnless(os.getenv('E88_WEBCTL_TEST_PREFIX'), 'requires local NestDAQ tools')
class LocalControllerTests(unittest.TestCase):
    def test_server_starts_and_stops_without_page(self):
        prefix = Path(os.environ['E88_WEBCTL_TEST_PREFIX'])/'bin'
        def port():
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', 0))
                return sock.getsockname()[1]

        with tempfile.TemporaryDirectory() as root, contextlib.ExitStack() as stack:
            def launch(tool, *args):
                p = subprocess.Popen([str(prefix/tool), *args], cwd=root, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
                def cleanup():
                    p.terminate()
                    try:
                        p.wait(timeout=4)
                    except subprocess.TimeoutExpired:
                        p.kill()
                        p.wait()
                stack.callback(cleanup)
                time.sleep(0.4)
                self.assertIsNone(p.poll())

            r = port()
            launch('redis-server', '--bind', '127.0.0.1', '--port', str(r), '--save', '', '--appendonly', 'no')
            address = '127.0.0.1:' + str(port())
            key = 'daq_service:Example:Example-0:'
            def put(k, value):
                m.redis_lite.command(r, 'SET', k, value)
            put(key+'presence', '1')
            put(key+'fair-mq-state', 'IDLE')
            subscriber = stack.enter_context(socket.create_connection(('127.0.0.1', r), timeout=12))
            messages = stack.enter_context(subscriber.makefile('rb'))
            subscriber.sendall(m.redis_lite.encode('SUBSCRIBE', 'daqctl'))
            m.redis_lite.decode(messages)
            # daq-webctl can repeat CONNECT until it observes DEVICE READY.
            # Count transitions at its input separately from Redis delivery.
            sent = []
            original = m.server_sync.Webctl.send
            def trace(client, cmd, value, **fields):
                if cmd == 'redis-publish':
                    sent.append(value)
                return original(client, cmd, value, **fields)
            from unittest.mock import patch
            stack.enter_context(patch.object(m.server_sync.Webctl, 'send', trace))
            previous = []
            def transition(state):
                for _ in range(30):
                    message = m.redis_lite.decode(messages)
                    command = json.loads(message[2])['value']
                    if command in previous and command in ('CONNECT', 'INIT TASK'):
                        continue
                    previous.append(command)
                    put(key+'fair-mq-state', state)
                    return command
                self.fail(str(previous))
            put('run_info:run_number', 42)
            launch('daq-webctl', '--http-uri', 'http://'+address, '--redis-uri', f'tcp://127.0.0.1:{r}/0',
                   '--doc-root', str(m.ROOT/'nestdaq/webctl'))
            folder = Path(root)/'timeframe'
            folder.mkdir()
            (folder/'force-end.id').write_text('d'*32)
            (folder/'controller-devices.json').write_text(json.dumps({'Example':'Example-0'}))
            (folder/'redis.conf').write_text(f'port {r}\n')
            s = m.Sessions(dict(SESSION_OUT_BASE=root, SESSION_DATA_DIR=root, SESSION_WEBCTL=address), None)
            s.current.write_text(json.dumps(dict(out=root, pid=os.getpid())))
            s.sync.reader.poll = Mock(return_value=sample())
            s.sync.reset(True, True, True)
            s.sync.devices = '[["Example",1]]'
            s.sync.change(True, s.sync.version, 'b'*32)
            s.start_driver(s.state(), s.sync.token)
            stack.callback(s.sync.reset)
            def wait_for(k, expected):
                for _ in range(80):
                    if m.redis_lite.command(r, 'GET', 'run_info:'+k) == expected:
                        return
                    time.sleep(0.15)
                self.fail(str(s.sync.status()))
            for command, state in [('CONNECT', 'DEVICE READY'), ('INIT TASK', 'READY'), ('RUN', 'RUNNING')]:
                self.assertEqual(transition(state), command)
            wait_for('latest_run_number', b'42')
            s.sync.reader.poll.return_value = sample(state='STOPPED')
            self.assertEqual(transition('READY'), 'STOP')
            wait_for('run_number', b'43')
            self.assertEqual(sent, ['CONNECT','INIT TASK','RUN','STOP'])
            s.change_sync('d'*32, False, s.sync.version, '')
            self.assertFalse(s.sync.status()['enabled'])
