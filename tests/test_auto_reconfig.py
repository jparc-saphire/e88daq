"""Offline controller, session and alarm tests. No board, webhook or DAQ connection."""
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from test_session_server import m
from test_sem_discord import sd, TWO
from test_run_discord import discord
import auto_reconfig as recovery


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / 'run' / 'timeframe'
        self.folder.mkdir(parents=True)
        self.end = 'd' * 32
        (self.folder / 'force-end.id').write_text(self.end)
        self.sessions = m.Sessions(dict(SESSION_ALARM_DIR=temp.name, SESSION_OUT_BASE=temp.name,
                                        SESSION_DATA_DIR=temp.name, SESSION_RECONFIG_COMMAND='unused',
                                        SESSION_WEBCTL='unused'), None)
        self.now = time.time()
        self.sessions.armed_at = self.now - 20
        self.sessions.sync.reset(True, True)
        self.owner = 'a' * 32
        self.version = self.sessions.sync.change(True, self.sessions.sync.status()['version'],
                                                 self.owner)['mode']['version']
        self.hooks = [dict(event='post-run', status='OK', run_number=50, time=self.now - 10)]
        self.write_hooks()
        self.old = dict(out=str(self.folder.parent), running=True, no_file=True, filter_only=True)
        self.sessions.state = lambda: self.old
        self.sessions.start_recovery_worker = Mock()
        self.sessions.run_job = Mock(return_value=Mock(pid=9))
        self.sessions.start = Mock()
        self.sample = dict(state='RUNNING', run=700)

    def write_hooks(self):
        (self.folder / 'hooks.jsonl').write_text(''.join(json.dumps(h)+'\n' for h in self.hooks))

    def advance(self, end=False):
        return self.sessions.advance_recovery(self.owner, self.version, '50', end, self.sample, 'counts')

    def stop(self):
        recovery.publish(self.root, 'seu', self.now)
        self.assertEqual(self.advance()['recovery'], 'stop')
        self.assertTrue(self.advance(True)['end_authorized'])
        self.hooks.extend([dict(event=e, status='OK') for e in ['pre-stop', 'post-stop']])
        self.write_hooks()
        self.old.update(running=False, returncode=0, report=dict(root_hbf_post=0, result='FILTER_ONLY'))

    def fake_job(self, source, ready=True):
        self.old['running'] = False
        del self.sessions.run_job
        if source:
            self.sessions.recovery = recovery.Recovery(self.old, 50, source, self.end)
        report = dict(result='READY', boards=dict(root=dict(ready=ready)), reconfig=dict(requests=[{}]))
        self.sessions.env['SESSION_RECONFIG_COMMAND'] = (
            "mkdir {out}; echo $E88_AUTO_RECONFIG > {out}/automatic; echo '" + json.dumps(report) + "' > {out}/report.json")
        with patch.object(m, 'busy_processes', return_value=[]), patch.object(m.threading, 'Thread') as thread:
            self.sessions.run_job('reconfig', automatic=bool(source))
            args = thread.call_args.kwargs['args']
        self.sessions._watch(*args)
        out = Path(self.sessions.reconfig_state()['out'])
        self.assertEqual((out / 'automatic').read_text().strip(), '1' if source else '0')

    def test_notices_in_order_and_retry(self):
        self.fake_job('b2tt')
        send = Mock(side_effect=[False, True, True])
        discord.relay_notices(self.root, send)
        self.assertEqual(send.call_count, 1)
        discord.relay_notices(self.root, send)
        discord.relay_notices(self.root, send)
        first, retry, done = [c.args[0]['content'] for c in send.call_args_list]
        self.assertEqual(send.call_args.args[0]['allowed_mentions'], {'parse': []})
        self.assertEqual(first, retry)
        self.assertIn('started', first)
        self.assertIn('B2TT', first)
        self.assertIn('000050', done)
        self.assertIn('completed successfully', done)

    def test_no_success_for_unready_board(self):
        self.fake_job('seu', ready=False)
        send = Mock(return_value=True)
        discord.relay_notices(self.root, send)
        send.assert_called_once()
        self.assertIn('SEU', send.call_args.args[0]['content'])
        self.assertIn('started', send.call_args.args[0]['content'])

    def test_sem_alarm_sender_leaves_daq_notices_alone(self):
        self.fake_job('seu')
        hook = Mock()
        with patch.object(sd, '_discord', return_value=hook), patch.object(
                sd.urllib.request, 'urlopen', return_value=io.BytesIO((TWO % (1, 0, 1, 0)).encode())):
            sd.main(['--once', '--apply', '--webhook', 'fake', '--metrics', 'fake',
                     '--data-dir', str(self.root), '--alarm-dir', str(self.root)])
        hook.post.assert_called_once()
        self.assertNotIn('Auto reconfigure started', str(hook.post.call_args))
        self.assertTrue((self.root/'seu.json').exists())
        self.assertEqual(len(list(self.root.glob('auto-*.notice'))), 2)

    def test_no_manual_notice(self):
        self.fake_job(None)
        self.assertEqual(self.sessions.last_attempt, 0)
        send = Mock()
        discord.relay_notices(self.root, send)
        send.assert_not_called()

    def test_start_form(self):
        with patch.object(self.sessions, 'state', return_value={}):
            page = m.render(self.sessions)
        self.assertLess(page.index('Recording mode'), page.index('id="start-sync"'))
        self.assertLess(page.index('id="start-reconfig"'), page.index('Start session</button>'))
        self.assertIn('data-available="yes"', page)
        body = b'run_number=50&recording=filter&auto_sync=1&auto_reconfig=1'
        handler = Mock(path='/start', rfile=io.BytesIO(body),
                       headers={'Host':'test', 'Origin':'http://test', 'Content-Length':str(len(body))})
        m.Handler.do_POST(handler)
        handler.sessions.start.assert_called_once_with(50, True, None, filter_only=True,
                                                        auto_sync=True, auto_reconfig=True)
        with self.assertRaises(ValueError):
            m.Sessions.start(self.sessions, 50, auto_reconfig=True)

    def test_disarm_and_wrong_owner(self):
        recovery.publish(self.root, 'seu', self.now)
        self.assertTrue(self.sessions.advance_recovery('wrong', self.version, '50', False, self.sample, 'counts')['disarmed'])
        self.assertIsNone(self.sessions.recovery)
        self.stop()
        result = self.sessions.change_sync(self.end, False, self.version, '')
        self.assertFalse(result['mode']['enabled'] or result['mode']['reconfig'])
        self.assertTrue(self.advance(True)['disarmed'])
        self.sessions.run_job.assert_not_called()

    def test_reload_rotates_ownership_and_preserves_stop_deadline(self):
        recovery.publish(self.root, 'seu', self.now)
        key = self.advance()['reload_key']
        s = self.sessions
        deadline = s.recovery.deadline
        token = 'b' * 32
        for end, version, secret in [('wrong', self.version, key), (self.end, 'old', key),
                                     (self.end, self.version, 'c' * 32)]:
            with self.assertRaises(ValueError):
                s.resume_stop(end, version, secret, token)
        result = s.resume_stop(self.end, self.version, key, token)
        version = result['mode']['version']
        self.assertNotEqual(result['reload_key'], key)
        self.assertNotIn(key, str(s.sync.status()))
        self.assertEqual(result['devices'], 'counts')
        self.assertEqual(s.recovery.deadline, deadline)
        self.assertTrue(self.advance()['disarmed'])
        with self.assertRaises(ValueError):
            s.resume_stop(self.end, version, key, self.owner)
        self.assertFalse(s.change_sync(self.end, False, self.version, '')['changed'])
        sample = s.advance_recovery(token, version, '', False, self.sample, '', '1')
        self.assertEqual(sample['recovery'], 'stop')
        self.assertTrue(s.change_sync(self.end, False, version, '')['changed'])
        with self.assertRaises(ValueError):
            s.resume_stop(self.end, version, result['reload_key'], self.owner)

    def test_reload_cannot_extend_timeout_or_resume_after_end_authorization(self):
        recovery.publish(self.root, 'seu', self.now)
        key = self.advance()['reload_key']
        self.assertTrue(self.advance(True)['end_authorized'])
        with self.assertRaises(ValueError):
            self.sessions.resume_stop(self.end, self.version, key, 'b' * 32)
        self.sessions.recovery.deadline = 0
        with self.assertRaises(ValueError):
            self.sessions.resume_stop(self.end, self.version, key, 'b' * 32)
        self.assertIsNone(self.sessions.recovery)
        self.assertFalse(self.sessions.sync.status()['enabled'])

    def test_cancel_before_launch_allows_next_fresh_alarm(self):
        recovery.publish(self.root, 'seu', self.now)
        self.advance()
        s = self.sessions
        mode = s.change_sync(self.end, False, self.version, '')['mode']
        self.assertEqual(s.last_attempt, 0)
        self.version = s.change_sync(self.end, True, mode['version'], self.owner)['mode']['version']
        recovery.publish(self.root, 'b2tt', time.time())
        self.assertEqual(self.advance()['source'], 'b2tt')
        s.run_job.assert_not_called()

    def test_cooldown_after_automatic_launch(self):
        self.fake_job('b2tt')
        s = self.sessions
        self.assertGreater(s.last_attempt, 0)
        s.recovery = None
        self.old['running'] = True
        recovery.publish(self.root, 'seu', time.time())
        with patch.object(m.time, 'monotonic', return_value=s.last_attempt + 599):
            self.assertIn('Repeated alarm', self.advance()['error'])

    def test_reenable_ignores_alarm_while_off(self):
        mode = self.sessions.change_sync(self.end, False, self.version, '')['mode']
        recovery.publish(self.root, 'seu', self.now)
        mode = self.sessions.change_sync(self.end, True, mode['version'], self.owner)['mode']
        self.assertTrue(mode['reconfig'])
        self.version = mode['version']
        self.assertEqual(self.advance(), self.sample)

    def test_untrusted_directory(self):
        recovery.publish(self.root, 'seu', self.now)
        self.root.chmod(0o770)
        self.assertEqual(self.advance(), self.sample)

    def test_fresh_edges_only(self):
        for stamp in [self.now-11, self.now+60, self.now-40]:
            recovery.publish(self.root, 'b2tt', stamp)
            self.assertEqual(self.advance(), self.sample)
        recovery.publish(self.root, 'b2tt', self.now)
        self.assertIsNone(recovery.alarm(self.root, self.old, 51, 0, self.now))
        self.assertEqual(self.advance()['source'], 'b2tt')

    def test_background_job_to_session_without_browser(self):
        s = self.sessions
        del s.run_job, s.start, s.start_recovery_worker
        report = dict(result='READY', boards=dict(root=dict(ready=True)), reconfig=dict(requests=[{}]))
        s.env.update(SESSION_RECONFIG_COMMAND="mkdir {out}; echo '" + json.dumps(report) + "' > {out}/report.json",
                     SESSION_COMMAND='sleep 1 # {no_file}')
        with patch.object(m, 'busy_processes', return_value=[]), patch.object(m, 'listening', return_value=False):
            self.stop()
            # The owner has sent END. No more browser requests are made.
            until = time.monotonic() + 5
            while time.monotonic() < until:
                with s.lock:
                    if not s.recovery:
                        break
                time.sleep(0.02)
            self.assertIsNotNone(s.proc, s.sync.status())
            mode = s.sync.status()
            self.assertTrue(mode['pending'] and mode['resume'] and mode['reconfig'])
            self.assertEqual(mode['devices'], 'counts')
            info = json.loads(s.current.read_text())
            self.assertEqual(info['run_number'], 51)
            self.assertTrue(info['filter_only'])
            self.assertEqual(len(list(self.root.glob('auto-*.notice'))), 2)
            s.proc.wait(timeout=3)
            while s.sync.status()['enabled'] and time.monotonic() < until:
                time.sleep(0.02)
            self.assertFalse(s.sync.status()['enabled'])

    def test_worker_restarts_without_another_owner_poll(self):
        self.stop()
        plan = self.sessions.recovery
        self.sessions.start_recovery_worker.assert_called_once_with(plan)
        self.sessions.reconfig_state = Mock(side_effect=[
            dict(pid=9, running=True),
            dict(pid=9, running=False, returncode=0, report=dict(result='READY', boards=3, requests=3))])
        with patch.object(m.time, 'sleep', side_effect=[None] * 3):
            self.sessions.recovery_worker(plan)
        self.sessions.run_job.assert_called_once_with('reconfig', automatic=True)
        self.sessions.start.assert_called_once_with(51, True, proposed=51, filter_only=True,
                                                    auto_sync=True, auto_reconfig=True, recovering=True)
        phases = [json.loads(line)['reason'] for line in (self.root/'sessions.jsonl').read_text().splitlines()]
        self.assertEqual(phases[-3:], ['stop', 'reconfiguring', 'restarting'])

    def test_cancel_from_session_page_during_job(self):
        self.stop()
        plan = self.sessions.recovery
        self.advance()
        form = f'end_id={self.end}&version={self.version}'.encode()
        handler = Mock(path='/cancel-recovery', sessions=self.sessions, rfile=io.BytesIO(form),
                       headers={'Host':'test', 'Origin':'http://test', 'Content-Length':str(len(form))})
        m.Handler.do_POST(handler)
        self.assertEqual(handler.send.call_args.args[0], 303)
        self.assertIsNone(self.sessions.recovery)
        with patch.object(m.time, 'sleep', return_value=None):
            self.sessions.recovery_worker(plan)
        self.sessions.start.assert_not_called()

    def test_timeout_during_reset(self):
        recovery.publish(self.root, 'seu', self.now)
        self.advance()
        self.sessions.advance_recovery(self.owner, self.version, '', False, self.sample, 'counts', '2')
        plan = self.sessions.recovery
        with patch.object(m.time, 'monotonic', return_value=plan.deadline+1):
            self.sessions.expire_recovery()
        self.assertIn('RESET TASK completion', self.sessions.sync.status()['note'])
        self.sessions.run_job.assert_not_called()

    def test_timeout_during_board_job(self):
        self.stop()
        self.advance()
        plan = self.sessions.recovery
        with patch.object(m.time, 'monotonic', return_value=plan.deadline+1):
            self.sessions.expire_recovery()
        self.assertIn('AMANEQ reconfiguration process exit', self.sessions.sync.status()['note'])
        self.sessions.start.assert_not_called()

    def test_timeout_records_wait_and_poll_age(self):
        self.stop()
        self.old.pop('returncode')
        plan = self.sessions.recovery
        self.assertEqual(self.advance()['recovery'], 'closing')
        with patch.object(m.time, 'sleep'), patch.object(m.time, 'monotonic', return_value=plan.deadline+1):
            self.sessions.recovery_worker(plan)
        event = json.loads((self.root/'sessions.jsonl').read_text().splitlines()[-1])
        self.assertEqual(event['waiting'], 'session exit code')
        self.assertGreater(event['last_poll_age_s'], 170)
        self.assertIn('session exit code', self.sessions.sync.status()['note'])
        self.sessions.run_job.assert_not_called()

    def test_launch_requires_handoff(self):
        recovery.publish(self.root, 'seu', self.now)
        self.assertFalse(self.advance(True)['end_authorized'])
        plan = self.sessions.recovery
        self.old.update(running=False, returncode=0)
        with patch.object(m.time, 'sleep'), patch.object(m.time, 'monotonic', return_value=plan.deadline+1):
            self.sessions.recovery_worker(plan)
        self.assertIn('END authorization', self.sessions.sync.status()['note'])
        self.sessions.run_job.assert_not_called()

    def test_backfill_cannot_overwrite_exit_status(self):
        # Pause a status reader right before its write and let the watcher contend.
        del self.sessions.state
        for path, read in [(self.sessions.current, self.sessions.state),
                           (self.sessions.job_files['reconfig'], self.sessions.reconfig_state)]:
            path.write_text(json.dumps(dict(pid=99999999, ended=None, out=str(self.root))))
            waiting = threading.Event()
            release = threading.Event()
            original = Path.write_text
            def delayed(target, text):
                if 'returncode' not in json.loads(text):
                    waiting.set()
                    release.wait(3)
                return original(target, text)
            with patch.object(Path, 'write_text', delayed):
                reader = threading.Thread(target=read)
                reader.start()
                self.assertTrue(waiting.wait(2))
                watcher = threading.Thread(target=self.sessions._watch,
                                           args=(Mock(pid=99999999, returncode=0), io.StringIO(), path))
                watcher.start()
                watcher.join(0.1)
                blocked = watcher.is_alive()
                release.set()
                reader.join(2)
                watcher.join(2)
            self.assertTrue(blocked)
            self.assertEqual(read()['returncode'], 0)

    def test_complete(self):
        self.stop()
        self.assertEqual(self.advance(True)['recovery'], 'reconfiguring')
        job = dict(pid=9, running=True)
        self.sessions.reconfig_state = lambda: job
        self.assertEqual(self.advance(True)['recovery'], 'reconfiguring')
        self.sessions.run_job.assert_called_once_with('reconfig', automatic=True)
        job.update(running=False, returncode=0, report=dict(result='READY', boards=3, requests=3))
        self.assertEqual(self.advance(True)['recovery'], 'restarting')
        self.sessions.start.assert_called_once_with(51, True, proposed=51, filter_only=True,
                                                    auto_sync=True, auto_reconfig=True, recovering=True)

    def test_board_lock_progress_and_timeout(self):
        self.stop()
        self.advance(True)
        s = self.sessions
        s.recovery.job.pid = m.os.getpid()
        row = dict(pid=m.os.getpid(), out=str(self.root), auto_notice='test')
        path = s.job_files['reconfig']
        path.write_text(json.dumps(row))
        marker = self.root / 'waiting-for-board-lock'
        marker.touch()
        self.advance()
        self.assertIn('board access lock', s.recovery.waiting)
        marker.unlink()
        self.advance()
        self.assertIn('process exit', s.recovery.waiting)
        row.update(ended=time.time(), returncode=2)
        path.write_text(json.dumps(row))
        (self.root / 'report.json').write_text(json.dumps(dict(result='FAIL_STOP', board_lock_timeout=True)))
        self.assertTrue(self.advance()['disarmed'])
        self.assertIn('lock still busy after 30 seconds', s.sync.status()['note'])
        s.run_job.assert_called_once()
        s.start.assert_not_called()

    def test_failed_board(self):
        self.stop()
        self.advance(True)
        self.sessions.reconfig_state = lambda: dict(pid=9, running=False, returncode=0,
                                                     report=dict(result='READY', boards=3, requests=3, stuck=['board']))
        self.assertTrue(self.advance(True)['disarmed'])
        self.sessions.start.assert_not_called()

    def test_stop_warning(self):
        self.stop()
        self.hooks[1]['warning'] = 'still receiving'
        self.write_hooks()
        self.assertTrue(self.advance(True)['disarmed'])
        self.sessions.run_job.assert_not_called()

    def test_seu_edges(self):
        edges = sd.RecoveryEdges(self.root)
        path = self.root / 'seu.json'
        edges.observe(TWO % (60, 0, 1, 0), 100, 300)
        self.assertFalse(path.exists())
        edges.observe(TWO % (1, 0, 1, 0), 101, 300)
        edges.observe(TWO % (1, 0, 1, 0), 110, 300)
        self.assertEqual(json.loads(path.read_text())['observed'], 100)
        edges.observe(TWO % (1, 0, 0, 0), 120, 300)
        edges.observe(TWO % (1, 0, 1, 0), 130, 300)
        self.assertEqual(json.loads(path.read_text())['observed'], 129)

    def test_live_root_fields(self):
        responses = [dict(fTitle='gen'), dict(fArray=[0, 80, 40]), dict(fEntries=12), dict(fTitle='gen')]
        with patch.object(recovery.urllib.request, 'urlopen',
                          side_effect=[io.StringIO(json.dumps(row)) for row in responses]) as get:
            self.assertEqual(recovery.monitor_sample('monitor/'), ('gen', 40, 12))
        self.assertEqual(get.call_args_list[2].args[0], 'monitor/DAQ/B2TT/record_types/root.json')

    def test_live_monitor_without_alarm_files(self):
        self.sessions.env.pop('SESSION_ALARM_DIR')
        self.sessions.monitor = recovery.LiveMonitor('monitor', 30)
        self.hooks[0]['time'] = self.now - 60
        self.write_hooks()
        self.sessions.armed_at = self.now - 50
        def immediate(target, args, daemon):
            return Mock(start=lambda: target(*args))
        with patch('threading.Thread', side_effect=immediate), patch.object(recovery.time, 'monotonic') as clock, \
                patch.object(recovery, 'monitor_sample') as sample:
            for second in range(31):
                clock.return_value = second
                sample.return_value = ('gen', 100 + second, 12)
                result = self.advance()
                if second < 30:
                    self.assertEqual(result, self.sample)
            self.assertEqual(sample.call_count, 7)
            self.assertEqual(result['source'], 'b2tt')
            self.assertEqual(result['recovery'], 'stop')

    def test_monitor_only_during_running(self):
        monitor = self.sessions.monitor = recovery.LiveMonitor('monitor', 30)
        with patch('threading.Thread') as thread:
            self.advance()
            pending = thread.call_args.kwargs['args']
            self.sessions.advance_recovery(self.owner, self.version, '', False, self.sample, '')
            self.assertIsNone(monitor.watch)
            with patch.object(recovery, 'monitor_sample', return_value=('gen', 100, 20)):
                monitor.read(*pending)
            self.assertIsNone(monitor.edge)
            self.assertIsNone(monitor.watch)
            self.sample['state'] = 'STOPPED'
            self.advance()
            self.sample['state'] = 'RUNNING'
            self.hooks.append(dict(event='pre-stop', status='OK'))
            self.write_hooks()
            self.advance()
            self.old['running'] = False
            self.advance()
            thread.assert_called_once()
            self.assertIsNone(self.sessions.recovery)

    def test_monitor_failure_and_run_change(self):
        monitor = recovery.LiveMonitor('monitor', 30)
        with patch('threading.Thread') as thread, patch.object(recovery, 'monitor_sample', side_effect=OSError):
            monitor.poll('old', self.sessions.lock)
            old = thread.call_args.kwargs['args']
            monitor.poll('new', self.sessions.lock)
            monitor.read(*old)
            self.assertEqual(monitor.note, 'waiting for counters')
            monitor.poll('new', self.sessions.lock)
            monitor.read(*thread.call_args.kwargs['args'])
            self.assertIn('unavailable', monitor.note)
            self.assertIsNone(monitor.edge)
        with self.assertRaises(ValueError):
            recovery.LiveMonitor('monitor', 1)

    def test_histogram_watch(self):
        watch = recovery.HistogramWatch(20)
        self.assertIsNone(watch.observe(0, 'a', 100, 5))
        self.assertIsNone(watch.observe(20, 'a', 100, 5))
        self.assertIsNone(watch.observe(25, 'a', 101, 6))
        self.assertIsNone(watch.observe(35, 'b', 102, 6))
        self.assertIsNone(watch.observe(45, 'b', 103, 6))
        self.assertEqual(watch.observe(55, 'b', 104, 6), 35)
        self.assertIsNone(watch.observe(80, 'b', 105, 6))

    @unittest.skipUnless(shutil.which('gjs'), 'requires GJS')
    def test_browser_reload_during_stop(self):
        page = (m.ROOT / 'nestdaq/webctl/daq-webctl.html').read_text()
        script = page[page.index('let syncClient'):page.index('        function PressTransition')]
        subprocess.run(['gjs', '-c', """
let stored, requests=[], commands=[], allowed=['STOP'], navigation='reload';
const sessionStorage={getItem:()=>stored, removeItem:()=>stored=null, setItem:(k,v)=>stored=v};
const performance={getEntriesByType:()=>[{type:navigation}]};
const crypto={getRandomValues:x=>x}, URLSearchParams=class {constructor(x){Object.assign(this,x);}};
const pageSession='old', forcePending=false, latestRunNumber=50;
const mode={enabled:true,reconfig:true,version:'first'};
const info={end_id:pageSession, recovering:'b2tt', sync:mode};
const sample={source:'b2tt',recovery:'stop',run:50,reload_key:'once'};
const socketClosed=false, socket={readyState:1}, WebSocket={OPEN:1};
const lastServices=[{service:'input',instances:[{}]}];
function SelectedTexts(){ return ['all']; }
function UpdateTransitionButtons(){ return {allowed}; }
function PressTransition(s){ commands.push(s.split('"')[1]); }
function check(x){ if (!x) throw Error(JSON.stringify({commands,requests,stored})); }
function openPage() {
    let hide;
    const window={addEventListener:(n,f)=>hide=f};
    const document={getElementById:()=>({}),querySelector:s=>s};
    async function fetch(url,{body}) {
        requests.push(body.action);
        check(body.reload_key==='once' && body.version==='first');
        return {ok:true,json:async()=>({mode:{...mode,version:'second'},changed:true,
            devices:DeviceCounts(),reload_key:'next'})};
    }
""" + script + """
    summaryTime=Date.now();
    PollSync=client=>RecoverSession(client,{...sample,reload_key:'next'});
    return {hide, observe:()=>ObserveSync(info),
        start:()=>{syncMode=mode;syncClient={version:'first',token:'private'};RecoverSession(syncClient,sample);},
        advance:()=>PollSync(syncClient)};
}
async function test(){
    const old=openPage();
    old.start();
    old.hide();
    check(stored && !stored.includes('private') && commands.join()==='STOP' && !requests.length);
    const copy=stored;
    navigation='navigate';
    openPage().observe();
    check(!requests.length && !stored);
    navigation='reload';
    stored=copy;
    const fresh=openPage();
    fresh.observe();
    await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
    check(requests.join()==='resume-stop' && commands.join()==='STOP' && !stored);
    allowed=['RESET TASK'];
    lastServices[0].instances.push({});
    fresh.advance();
    check(commands.join()==='STOP');
    lastServices[0].instances.pop();
    fresh.advance();
    fresh.advance();
    check(commands.join()==='STOP,RESET TASK');
}
const loop=imports.mainloop;
test().then(()=>loop.quit('test'),e=>{logError(e);imports.system.exit(1);});
loop.run('test');
"""], check=True, timeout=5)

    @unittest.skipUnless(shutil.which('gjs'), 'requires GJS')
    def test_browser_sequence(self):
        page = (m.ROOT/'nestdaq/webctl/daq-webctl.html').read_text()
        script = page[page.index('function FollowE16'):page.index('async function PollSync')]
        subprocess.run(['gjs','-c', script + """
const socketClosed=false, socket={readyState:1}, WebSocket={OPEN:1}, latestRunNumber=50;
let summaryTime=Date.now()-100;
const nextRunNumber=51, syncNote={}, document={querySelector:s=>s,getElementById:()=>({checked:true})};
const lastServices=[{service:'input',instances:[{}]}];
let allowed=[], sent=[], client={}, endPressed=false;
function SelectedTexts(){return ['all'];}
function UpdateTransitionButtons(){return {allowed};}
function PressTransition(s){sent.push(s.split('"')[1]);}
for (const cmd of ['STOP','STOP','RESET TASK','RESET DEVICE','END','END']) {
    allowed=[cmd];
    const authorized=!!client.endReady;
    RecoverSession(client,{source:'seu', recovery:'stop', run:50, end_authorized:authorized});
    if (cmd==='END' && !authorized && client.sentEnd) throw Error('premature END');
}
if (!client.sentEnd || endPressed || sent.join()!=='STOP,RESET TASK,RESET DEVICE,END') throw Error(sent);
client={initializing:true, recheck:true, devices:DeviceCounts()};
allowed=['CONNECT'];
lastServices[0].instances.push({});
DriveSequence(client,['CONNECT','INIT TASK'],'RUN');
if (sent.length!==4) throw Error('partial registration');
lastServices[0].instances.pop();
for (const cmd of ['CONNECT','CONNECT','INIT TASK','RUN']) {
    allowed=[cmd];
    const ready=DriveSequence(client,['CONNECT','INIT TASK'],'RUN');
    if (ready !== (cmd==='RUN')) throw Error(cmd);
}
client.initializing=false;
const sample={state:'STOPPED',run:701,generation:'a',fresh:false};
FollowE16(client,sample);
summaryTime++;
FollowE16(client,sample);
if (sent.slice(4).join()!=='CONNECT,INIT TASK') throw Error(sent);
FollowE16(client,{...sample,state:'RUNNING',run:702});
if (sent.slice(6).join()!=='RUN') throw Error(sent);
"""],check=True,timeout=5)
