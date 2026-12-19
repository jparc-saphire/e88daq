"""Offline controller, session and alarm tests. No board, webhook or DAQ connection."""
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from test_session_server import m
from test_sem_discord import sd, TWO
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
        self.hooks.extend([dict(event=e, status='OK') for e in ['pre-stop', 'post-stop']])
        self.write_hooks()
        self.old.update(running=False, returncode=0, report=dict(root_hbf_post=0, result='FILTER_ONLY'))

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
    RecoverSession(client,{source:'seu', recovery:'stop', run:50});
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
