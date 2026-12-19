import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from test_session_server import m


class SyncTests(unittest.TestCase):
    def test_status_and_client_exclusion(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'status'
            sync = m.AutoSync(path)
            token = 'a' * 32
            self.assertIn('error', sync.poll(token))
            for raw in ('{', '{}', '{"state":"UNKNOWN","run":2}', '{"state":"RUNNING","run":true}'):
                path.write_text(raw)
                self.assertIn('error', sync.poll(token))
            path.write_text('{"state":"STOPPED","run":2}')
            self.assertTrue(sync.poll(token)['fresh'])
            self.assertFalse(sync.poll(token)['fresh'])
            self.assertIn('error', sync.poll('b' * 32))
            generation = sync.poll(token)['generation']
            sync.until = 0
            renewed = sync.poll(token)
            self.assertTrue(renewed['fresh'])
            self.assertEqual(renewed['generation'], generation)
            sync.until = 0
            other = sync.poll('b' * 32)['generation']
            self.assertNotEqual(other, generation)
            sync.until = 0
            self.assertNotIn(sync.poll(token)['generation'], (generation, other))
            os.utime(path, (1, 1))
            self.assertIn('error', sync.poll(token))

    @unittest.skipUnless(shutil.which('gjs'), 'requires GJS')
    def test_controller_edges(self):
        page = (m.ROOT / 'nestdaq/webctl/daq-webctl.html').read_text()
        follow = page[page.index('function FollowE16'):page.index('async function PollSync')]
        subprocess.run(['gjs', '-c', follow + """
const socket = {readyState: 1}, WebSocket = {OPEN: 1}, socketClosed = false;
let now = 100000, summaryTime = now, latestRunNumber = 42, nextRunNumber = 43;
Date.now = () => now;
const syncNote = {}, sent = [];
let client = {};
const document = {getElementById: () => ({checked:true}), querySelector: s => s};
function SelectedTexts() { return ['all']; }
let allowed = ['RUN'];
function UpdateTransitionButtons() { return {allowed}; }
function PressTransition(s) { sent.push(s.match(/"(.*?)"/)[1]); }
function poll(state, run=3) { FollowE16(client, {state, run, fresh:false}); }
function reject(fn) {
    try { fn(); } catch (e) { return; }
    throw Error('expected rejection');
}
function check(expected) {
    if (sent.join() !== expected) throw Error('unexpected commands: ' + sent);
}
function running(run, start) { FollowE16(client, {state:'RUNNING', run, start, fresh:false}); }
const stale = {error:'Missing, stale or invalid E16 status'};
reject(() => poll('RUNNING'));
reject(() => FollowE16(client, stale));
poll('STOPPED');
running(3, 'new');
check('');
running(4, 'new');
allowed = [];
poll('STOPPED', 4);
running(5, 'next');
check('RUN');
allowed = ['STOP'];
running(5, 'next');
running(5, 'next');
check('RUN,STOP');
allowed = ['RUN'];
running(5, 'next');
allowed = ['STOP'];
running(5, 'next');
reject(() => FollowE16(client, stale));
running(6, 'next');
check('RUN,STOP,RUN');
running(6, 'third');
running(6, 'third');
check('RUN,STOP,RUN,STOP');
allowed = ['RUN'];
running(6, 'third');
allowed = ['STOP'];
reject(() => FollowE16(client, stale));
poll('STOPPED', 6);
poll('STOPPED', 6);
allowed = ['RUN'];
poll('STOPPED', 6);
check('RUN,STOP,RUN,STOP,RUN,STOP');
reject(() => running(5, 'old'));
reject(() => poll('UNKNOWN'));
reject(() => FollowE16(client, {state:'STOPPED', run:6, fresh:true}));
client.validAt -= 3000;
reject(() => FollowE16(client, stale));
check('RUN,STOP,RUN,STOP,RUN,STOP');

// Join a manually started run. Arming and repeated samples send nothing.
client = {};
sent.length = 0;
allowed = [];
running(7, 'manual');
allowed = ['STOP'];
poll('STOPPED', 7);
FollowE16(client, {state:'RUNNING', run:7, start:'manual', fresh:true});
running(7, 'manual');
check('');
poll('STOPPED', 7);
poll('STOPPED', 7);
check('STOP');
allowed = ['RUN'];
poll('STOPPED', 7);
running(8, 'next');
check('STOP,RUN');

// No intervening STOPPED sample. Wait for READY before the next run.
client = {};
sent.length = 0;
allowed = ['STOP'];
running(8, 'next');
running(9, 'following');
running(9, 'following');
check('STOP');
allowed = ['RUN'];
running(9, 'following');
check('STOP,RUN');

// Renew an expired lease without replaying a transition.
const base = {state:'RUNNING', run:10, start:'ten', generation:'owner', fresh:false};
function gap(age=5000, sample=base) {
    client = {};
    sent.length = 0;
    latestRunNumber = 42;
    allowed = [sample.state === 'RUNNING' ? 'STOP' : 'RUN'];
    FollowE16(client, sample);
    now += age;
    summaryTime = now;
}
gap();
FollowE16(client, {...base, fresh:true});
if (!client.check) throw Error('expected hold');
now += 1000;
FollowE16(client, base);
if (!client.check) throw Error('old E88 summary');
summaryTime = ++now;
FollowE16(client, base);
if (client.check || client.validAt !== now) throw Error('failed recovery');
check('');
FollowE16(client, {...base, state:'STOPPED'});
check('STOP');
const stopped = {...base, state:'STOPPED'};
gap(6000, stopped);
FollowE16(client, stopped);
summaryTime = now += 1000;
FollowE16(client, stopped);
check('');
FollowE16(client, {...base, run:11, start:'eleven'});
check('RUN');
for (const change of [{run:11}, {start:'changed'}, {state:'STOPPED'}, {generation:'other'}]) {
    gap();
    FollowE16(client, {...base, ...change});
    if (!client.check) throw Error('unconfirmed change');
    check('');
}
gap();
FollowE16(client, base);
latestRunNumber++;
summaryTime = ++now;
FollowE16(client, base);
if (!client.check || client.check.e88 !== latestRunNumber) throw Error('changed E88 identity');
check('');
gap();
allowed = ['RUN'];
FollowE16(client, base);
check('');
gap();
client.pending = 'STOP';
client.deadline = now + 90000;
allowed = [];
FollowE16(client, base);
if (!client.pending) throw Error('pending transition lost');
check('');
gap(5000, {...base, generation:undefined});
reject(() => FollowE16(client, {...base, generation:undefined}));
gap();
FollowE16(client, base);
summaryTime = now += 5000;
FollowE16(client, base);
if (!client.check) throw Error('reused old confirmation');
check('');

// An outage across STOP must not permanently disarm the next RUN.
gap(60000);
FollowE16(client, {...stopped, fresh:true});
check('');
summaryTime = ++now;
FollowE16(client, stopped);
check('STOP');
allowed = ['RUN'];
FollowE16(client, stopped);
FollowE16(client, {...base, run:11, start:'eleven'});
check('STOP,RUN');

// Arm during setup, before the first E88 run, while E16 is already running.
client = {};
sent.length = 0;
latestRunNumber = NaN;
allowed = ['CONNECT'];
FollowE16(client, base);
allowed = ['INIT TASK'];
FollowE16(client, base);
allowed = ['RUN'];
FollowE16(client, base);
FollowE16(client, base);
check('');
nextRunNumber++;
summaryTime = ++now;
FollowE16(client, base);
check('');
summaryTime = ++now;
FollowE16(client, base);
FollowE16(client, base);
check('RUN');
allowed = ['STOP'];
latestRunNumber = nextRunNumber;
FollowE16(client, stopped);
FollowE16(client, stopped);
check('RUN,STOP');
allowed = ['RUN'];
FollowE16(client, stopped);
FollowE16(client, {...base, run:11, start:'eleven'});
check('RUN,STOP,RUN');
"""], check=True)

    @unittest.skipUnless(shutil.which('gjs'), 'requires GJS')
    def test_controller_timeout(self):
        page = (m.ROOT / 'nestdaq/webctl/daq-webctl.html').read_text()
        poll = page[page.index('async function PollSync'):page.index('syncBox.checked = false;', page.index('async function PollSync'))]
        subprocess.run(['gjs', '-c', poll + """
const document = {visibilityState:'visible'};
let now = 1000, timer, queued, syncClient, calls = 0;
const syncNote = {}, URLSearchParams = class {};
const AbortController = class {
    constructor() { this.signal = {aborted:false}; }
    abort() { this.signal.aborted = true; }
};
Date.now = () => now;
function setTimeout(fn, ms) { if (ms === 2000) timer = fn; else queued = fn; }
function clearTimeout() { timer = null; }
function DisableSync() { throw Error('unexpected disarm'); }
function FollowE16(client, sample) { calls++; }
let timeout = true;
async function fetch(url) {
    check(url === 'session/auto-sync?poll=' + now);
    if (timeout) { now += 2000; timer(); throw Error('The operation was aborted.'); }
    return {ok:true, json:async () => ({})};
}
function check(ok) { if (!ok) throw Error('unexpected polling result'); }
async function test() {
    syncClient = {last:{}, validAt:0};
    await PollSync(syncClient);
    check(syncClient && !calls && queued);
    timeout = false;
    await queued();
    check(calls === 1 && syncClient);
    timeout = true;
    syncClient = {last:{}, validAt:now};
    await PollSync(syncClient);
    await queued();
    check(syncClient.recheck && syncNote.textContent.includes('timed out') && calls === 1);
    check(syncNote.textContent.includes('retry, waiting for headers, 2000 ms') && syncNote.textContent.includes('previous poll=3000'));
    syncClient = {};
    await PollSync(syncClient);
    check(syncClient.recheck && syncNote.textContent.includes('initial') && syncNote.textContent.includes('visible, poll=7000'));
    timeout = true;
    syncClient = {last:{}, validAt:now};
    await PollSync(syncClient);
    syncClient = null;
    timeout = false;
    await queued();
    check(calls === 1);
}
const loop = imports.mainloop;
test().then(() => loop.quit('test'), e => {logError(e); imports.system.exit(1);});
loop.run('test');
"""], check=True, timeout=10)

    @unittest.skipUnless(shutil.which('gjs'), 'requires GJS')
    def test_recovery_reload_after_local_owner_loss(self):
        page = (m.ROOT / 'nestdaq/webctl/daq-webctl.html').read_text()
        script = page[page.index('let syncClient'):page.index('function ShowSync')]
        subprocess.run(['gjs', '-c', """
const document = {getElementById: () => ({})};
let pageSession = 'old', reloads = 0, claims = 0;
const location = {reload() { reloads++; }};
function ShowSync() {}
function ChangeSync() { claims++; }
const forcePending = false;
""" + script + """
const sync = {enabled:true, pending:true, resume:true, reconfig:true};
const next = {session_running:true, controller_up:true, end_id:'new', sync};
for (const change of [{controller_up:false}, {end_id:null}, {ending:true},
                      {session_running:false}, {sync:null}, ...Object.keys(sync).map(
                          key => ({sync:{...sync, [key]:false}}))]) {
    ObserveSync({...next, ...change});
}
if (reloads) throw Error('unexpected reload');
ObserveSync(next);
ObserveSync(next);
if (reloads !== 1 || claims) throw Error('expected one reload, got ' + reloads);
// Another tab retained its owner across the controller restart.
reloadRequested = false;
syncClient = {recovering:true};
ObserveSync({...next, controller_up:false});
if (reloads !== 1 || !syncClient) throw Error('lost owner before startup');
ObserveSync(next);
if (reloads !== 2 || syncClient || claims) throw Error('owner reload failed');
// A fresh page binds to the new session and claims without reloading.
reloadRequested = false;
pageSession = next.end_id;
ObserveSync(next);
if (reloads !== 2 || claims !== 1) throw Error('fresh page failed to claim');
"""], check=True, timeout=10)

    @unittest.skipUnless(shutil.which('gjs'), 'requires GJS')
    def test_checked_controller_survives_stops_and_errors(self):
        page = (m.ROOT / 'nestdaq/webctl/daq-webctl.html').read_text()
        script = page[page.index('let syncClient'):page.index("        ['serviceSelector', 'instanceSelector'].forEach", page.index('let syncClient'))]
        subprocess.run(['gjs', '-c', """
const elements = {}, document = {
    getElementById: id => elements[id] || (elements[id] = {checked:true}),
    querySelector: selector => ({dataset:{command:selector.split('"')[1]}})
};
const socket = {readyState:1}, WebSocket = {OPEN:1}, socketClosed = false;
const window = {addEventListener(){}}, crypto = {getRandomValues:x => x};
const pageSession='session', forcePending=false;
const URLSearchParams = class {constructor(data){Object.assign(this,data);}}, AbortController = class {constructor(){this.signal={};}};
const PRESS_HOLD_MS = 5000, sent = [];
let now=10000, nextRunNumber=42, latestRunNumber=NaN, pressed, allowed=[], queued, sample;
Date.now = () => now;
function setTimeout(fn, ms) { if (ms !== 2000) queued = fn; }
function clearTimeout() {}
function confirm() { return true; }
function SelectedTexts() { return ['all']; }
function UpdateTransitionButtons() { return {allowed}; }
function TargetStates() { return []; }
function redis_publish(cmd) { sent.push(cmd); }
async function fetch(url, options) {
    const action = options.body.action;
    if (action) {
        const enabled = action === 'on';
        return {ok:true, json:async () => ({changed:true, mode:{enabled, version:action}})};
    }
    if (options.body.version !== 'on') throw Error('missing mode version');
    return {ok:true, json:async () => sample};
}
""" + script + """
function check(ok) { if (!ok) throw Error(syncNote.textContent + ' / ' + sent); }
async function step(value, commands) {
    sample = value;
    summaryTime = now += 1000;
    const poll = queued;
    queued = null;
    await poll();
    check(syncBox.checked && syncClient && queued && sent.join() === commands);
}
async function test() {
    const first = {run:8, state:'RUNNING', start:'eight', generation:'a', fresh:false};
    const stop = {...first, state:'STOPPED'};
    const next = {...first, run:9, start:'nine', generation:'b'};
    sample = {error:'Another controller is following E16'};
    summaryTime = now;
    ObserveSync({end_id:pageSession, sync:{enabled:false, version:'off'}});
    syncBox.checked = true;
    await syncBox.onchange();
    await Promise.resolve();
    await Promise.resolve();
    await step(first, '');
    allowed = ['RUN'];
    await step(first, '');
    await step(first, 'RUN');
    latestRunNumber = 42;
    allowed = ['STOP'];
    await step(first, 'RUN');
    await step(stop, 'RUN,STOP');
    allowed = [];
    await step(stop, 'RUN,STOP');
    allowed = ['RUN'];
    for (let i=0; i<20; i++) await step({error:'Missing, stale or invalid E16 status'}, 'RUN,STOP');
    await step({...next, fresh:true}, 'RUN,STOP');
    await step(next, 'RUN,STOP,RUN');
    await step(next, 'RUN,STOP,RUN');
    allowed = ['STOP'];
    await step(next, 'RUN,STOP,RUN');
    PressTransition({dataset:{command:'STOP'}});
    allowed = ['RUN'];
    await step(next, 'RUN,STOP,RUN,STOP');
    await step(next, 'RUN,STOP,RUN,STOP');
    await step({...next,run:10,start:'ten'}, 'RUN,STOP,RUN,STOP,RUN');
    syncBox.checked = false;
    await syncBox.onchange();
    await queued();
    check(!syncClient && !syncBox.checked && sent.length === 5);
}
const loop = imports.mainloop;
test().then(() => loop.quit('test'), e => {logError(e); imports.system.exit(1);});
loop.run('test');
"""], check=True, timeout=10)

    @unittest.skipUnless(shutil.which('gjs'), 'requires GJS')
    def test_two_controller_pages(self):
        page = (m.ROOT / 'nestdaq/webctl/daq-webctl.html').read_text()
        script = page[page.index('let syncClient'):page.index('        function PressTransition')]
        subprocess.run(['gjs', '-c', """
let mode = {enabled:false, version:'0'}, changes = 0, polls = 0;
const pageSession = 'session', forcePending = false;
const crypto = {getRandomValues:x=>x}, URLSearchParams = class {constructor(x){Object.assign(this,x);}};
const AbortController = class { constructor(){this.signal={};} };
function setTimeout() {}
function clearTimeout() {}
function confirm(){return true;}
function check(ok){if(!ok) throw Error('unexpected shared state');}
async function fetch(url, options) {
    const body = options.body;
    if (body.action) {
        const changed = body.version === mode.version;
        if (changed) mode = {enabled:body.action === 'on', version:String(++changes), note:'Checking'};
        const result = {changed, mode};
        return {ok:true,json:async()=>result};
    }
    polls++;
    return {ok:true,json:async()=>({error:'Waiting'})};
}
function openPage() {
    const document = {getElementById: () => ({})};
    let hide;
    const window = {addEventListener:(name,fn)=>{if(name==='pagehide') hide=fn;}};
""" + script + """
    return {box:syncBox, note:syncNote, owner:()=>!!syncClient, hide,
            refresh:()=>ObserveSync({session_running:true, end_id:pageSession, sync:mode}),
            toggle:on=>{syncBox.checked=on;return syncBox.onchange();}};
}
async function test(){
    const a=openPage(), b=openPage();
    a.refresh(); b.refresh();
    await Promise.all([a.toggle(true), b.toggle(true)]);
    a.refresh(); b.refresh();
    check(a.owner() && !b.owner() && a.box.checked && b.box.checked && polls===1);
    const third=openPage();
    third.refresh();
    check(third.box.checked && !third.owner());
    third.hide();
    check(mode.enabled);
    mode.waiting=true;
    b.refresh();
    check(b.note.textContent.includes('not responding'));
    await b.toggle(false);
    a.refresh(); third.refresh();
    check(!a.owner() && !a.box.checked && !b.box.checked && !third.box.checked);
    await b.toggle(true);
    a.refresh();
    check(b.owner() && a.box.checked && polls===2);
    b.hide();
    a.refresh();
    check(!mode.enabled && !a.box.checked);
}
const loop=imports.mainloop;
test().then(()=>loop.quit('test'),e=>{logError(e);imports.system.exit(1);});
loop.run('test');
"""], check=True, timeout=10)

    def test_shared_mode_and_racing_pages(self):
        from unittest.mock import Mock
        reader = Mock()
        sync = m.SyncMode(reader)
        first, second = 'a' * 32, 'b' * 32
        initial = sync.status()
        self.assertFalse(initial['enabled'])
        owned = sync.change(True, initial['version'], first)['mode']
        self.assertTrue(owned['enabled'])
        self.assertNotIn(first, str(owned))
        lost = sync.change(True, initial['version'], second)
        self.assertFalse(lost['changed'])
        self.assertEqual(lost['mode'], owned)
        version = owned['version']
        self.assertTrue(sync.poll(second, version, '')['disarmed'])
        reader.poll.assert_not_called()
        reader.poll.return_value = {'error': 'Missing, stale or invalid E16 status'}
        self.assertIn('error', sync.poll(first, version, 'Waiting'))
        self.assertTrue(sync.status()['enabled'])
        self.assertEqual(sync.status()['note'], 'Waiting')
        sync.seen -= 6
        self.assertTrue(sync.status()['waiting'])

        def cancel_during_lookup(token):
            self.assertTrue(sync.change(False, version, '')['changed'])
            return {'state': 'RUNNING'}

        reader.poll.side_effect = cancel_during_lookup
        result = sync.poll(first, version, '')
        self.assertTrue(result['disarmed'])
        self.assertNotIn('state', result)
        off = sync.status()
        self.assertFalse(off['enabled'])
        self.assertTrue(sync.change(True, off['version'], second)['changed'])
        self.assertFalse(sync.change(False, version, '')['changed'])
        self.assertTrue(sync.status()['enabled'])
        self.assertTrue(sync.poll(first, version, '')['disarmed'])
        sync.reset()
        self.assertFalse(sync.status()['enabled'])

    def test_shared_recording_status(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'timeframe'
            path.mkdir()
            (path / 'force-end.id').write_text('c' * 32)
            sessions = m.Sessions({'SESSION_OUT_BASE': root, 'SESSION_DATA_DIR': root}, None)
            sessions.state = lambda: dict(out=root, running=True, no_file=True)
            initial = sessions.recording()
            with self.assertRaises(ValueError):
                sessions.change_sync('wrong', True, initial['sync']['version'], 'a' * 32)
            sessions.change_sync(initial['end_id'], True, initial['sync']['version'], 'a' * 32)
            observer = sessions.recording()
            self.assertTrue(observer['sync']['enabled'])
            self.assertNotIn('a' * 32, str(observer))
            sessions.change_sync(observer['end_id'], False, observer['sync']['version'], '')
            self.assertFalse(sessions.recording()['sync']['enabled'])
            sessions.force_end(initial['end_id'])
            with self.assertRaises(ValueError):
                sessions.change_sync(initial['end_id'], True, sessions.sync.status()['version'], 'a' * 32)

    def test_status_request_timing(self):
        import io
        from unittest.mock import Mock, patch
        for duration in (0.125, 0.75):
            handler = object.__new__(m.Handler)
            handler.path = '/auto-sync?poll=12345'
            body = b'token=' + b'a' * 32
            handler.headers = {'Origin': 'http://test', 'Host': 'test', 'Content-Length': str(len(body))}
            handler.rfile = io.BytesIO(body)
            handler.sessions = Mock()
            handler.sessions.sync.poll.return_value = {'state': 'STOPPED'}
            handler.send = Mock()
            handler.log_message = Mock()
            with patch.object(m.time, 'monotonic', side_effect=[1, 1 + duration]):
                handler.do_POST()
            handler.sessions.sync.poll.assert_called_once_with('a' * 32, '', '')
            self.assertEqual(handler.send.call_args.kwargs['headers'],
                             [('Server-Timing', f'e16;dur={duration * 1000:.1f}')])
            if duration >= 0.5:
                self.assertEqual(handler.log_message.call_args.args[1:], (750, '12345'))
            else:
                handler.log_message.assert_not_called()

    def test_redis_sources(self):
        from fake_redis import FakeRedis
        server = FakeRedis()
        self.addCleanup(server.close)
        env = {'E16_SOURCE': 'redis', 'E16_HEARTBEAT_HASH': 'beat'}
        for source, db in [('METRICS', 1), ('RUN', 2)]:
            env.update({'E16_' + source + '_' + key: str(value) for key, value in
                        [('HOST', '127.0.0.1'), ('PORT', server.port), ('DB', db)]})
        sync = m.AutoSync(None, env)
        token = 'a' * 32
        field = b'TrgBuilder-0'
        metrics = server.dbs[1]
        metrics[b'metrics:state-id'] = {field: b'11'}
        server.dbs[2][b'run_info:latest_run_number'] = b'41'
        self.assertIn('error', sync.poll(token))
        metrics[b'beat'] = {field: str(m.time.time()).encode()}
        self.assertEqual(sync.poll(token)['state'], 'STOPPED')
        metrics[b'metrics:state-id'][field] = b'12'
        metrics[b'metrics:start_time'] = {field: b'new'}
        server.dbs[2][b'run_info:latest_run_number'] = b'42'
        self.assertEqual(sync.poll(token), dict(state='RUNNING', run=42, start='new', fresh=False,
                                                generation=sync.generation))
        del env['E16_HEARTBEAT_HASH']
        key = b'metrics:last-update-ns'
        for invalid in (b'bad', b'1', str(m.time.time_ns() + 10**10).encode(), str(int(m.time.time())).encode()):
            metrics[key] = {field: invalid}
            self.assertIn('error', sync.poll(token))
        metrics[key] = {field: str(m.time.time_ns()).encode()}
        self.assertEqual(sync.poll(token)['run'], 42)
        import e16_status
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'status.json'
            e16_status.publish(path, env)
            reader = m.AutoSync(path, {'E16_SOURCE': 'export'})
            self.assertEqual(reader.poll(token)['run'], 42)
            metrics[b'metrics:state-id'][field] = b'11'
            e16_status.publish(path, env)
            self.assertEqual(reader.poll(token)['state'], 'STOPPED')
        env['E16_HEARTBEAT_HASH'] = 'beat'
        for state in (b'2', b'3', b'13', b'99'):
            metrics[b'metrics:state-id'][field] = state
            self.assertIn('error', sync.poll(token))
        metrics[b'metrics:state-id'][field] = b'11'
        metrics[b'beat'][field] = b'1'
        self.assertIn('error', sync.poll(token))

    def test_export_to_controller(self):
        import e16_status
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'status.json'
            token = 'b' * 32
            sync = m.AutoSync(path, {'E16_SOURCE': 'export'})
            item = dict(state='RUNNING', run=7, updated_ns=m.time.time_ns(), start='now')
            with patch.object(e16_status, 'e16_snapshot', return_value=item):
                e16_status.publish(path, {})
                self.assertEqual(sync.poll(token)['start'], 'now')
                self.assertEqual(path.stat().st_mode & 0o777, 0o644)
                old = path.read_bytes()
                with patch.object(e16_status.os, 'replace', side_effect=OSError):
                    with self.assertRaises(OSError):
                        e16_status.publish(path, {})
                self.assertEqual(path.read_bytes(), old)
                self.assertEqual(list(Path(root).iterdir()), [path])
                item['updated_ns'] = 1
                e16_status.publish(path, {})
                self.assertIn('error', sync.poll(token))
            path.unlink()
            os.mkfifo(path)
            self.assertIn('error', sync.poll(token))
            path.unlink()
            path.symlink_to('/dev/null')
            self.assertIn('error', sync.poll(token))

    def test_no_local_fallback(self):
        import e16_status
        import sys
        with tempfile.TemporaryDirectory() as root:
            result = subprocess.run([sys.executable, e16_status.__file__, '--once', root],
                                    capture_output=True, text=True)
            self.assertIn('not on NFS', result.stderr)
            self.assertEqual(list(Path(root).iterdir()), [])

    def test_ssh_receiver(self):
        import e16_status
        import io
        import json
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            path = directory / 'status.json'
            sample = dict(updated_ns=m.time.time_ns(), state='RUNNING', run=42, start='new')
            def frame(**changes):
                return (json.dumps({**sample, **changes}) + '\n').encode()
            e16_status.receive(directory, io.BytesIO(frame() + frame(state='STOPPED')))
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            sync = m.AutoSync(path, {'E16_SOURCE': 'export'})
            self.assertEqual(sync.poll('c' * 32)['state'], 'STOPPED')
            old = path.read_bytes()
            for bad in (frame(updated_ns=1), frame(run=True), frame(start=None), frame(state='ERROR'),
                        frame(extra='x'), frame()[:-1], b'x' * 4097 + b'\n', b'[]\n'):
                with self.assertRaises(ValueError):
                    e16_status.receive(directory, io.BytesIO(bad))
                self.assertEqual(path.read_bytes(), old)
            with self.assertRaises(ValueError):
                e16_status.receive(directory, io.BytesIO(frame() + frame(updated_ns=sample['updated_ns']-1)))

    def test_ssh_cli(self):
        import e16_status
        import sys
        from fake_redis import FakeRedis
        server = FakeRedis()
        self.addCleanup(server.close)
        field = b'TrgBuilder-0'
        server.dbs[1].update({b'metrics:state-id': {field: b'12'}, b'metrics:start_time': {field: b'new'},
                              b'metrics:last-update-ns': {field: str(m.time.time_ns()).encode()}})
        server.data[b'run_info:latest_run_number'] = b'42'
        env = {}
        for source, db in [('METRICS', 1), ('RUN', 0)]:
            for key, value in [('HOST', '127.0.0.1'), ('PORT', server.port), ('DB', db)]:
                env['E16_' + source + '_' + key] = str(value)
        cli = [sys.executable, e16_status.__file__]
        raw = subprocess.check_output(cli + ['--stream', '--once'], env=env)
        with tempfile.TemporaryDirectory() as root:
            receiver = cli + ['--receive', root]
            refused = subprocess.run(receiver, input=raw, env={'SSH_ORIGINAL_COMMAND': 'other'}, capture_output=True)
            self.assertNotEqual(refused.returncode, 0)
            self.assertFalse((Path(root) / 'status.json').exists())
            subprocess.run(receiver, input=raw, env={'SSH_ORIGINAL_COMMAND': 'e16-status'}, check=True)
            sync = m.AutoSync(Path(root) / 'status.json', {'E16_SOURCE': 'export'})
            self.assertEqual(sync.poll('a' * 32)['run'], 42)

    def test_sender_reports_rejection_without_emitting_a_frame(self):
        import e16_status
        import io
        import sys
        from contextlib import redirect_stdout, redirect_stderr
        from unittest.mock import patch
        env = {f'E16_{group}_{name}': value for group in ('METRICS', 'RUN')
               for name, value in [('HOST', 'localhost'), ('PORT', '1'), ('DB', '0')]}
        now = m.time.time_ns()
        good = [b'12', b'new', str(now).encode()]
        for reason, run, after in [
                ('latest_run_number missing', None, good),
                ('latest_run_number invalid', b'not-a-run', good),
                ('heartbeat missing', b'42', [b'12', b'new', None]),
                ('heartbeat has invalid format', b'42', [b'12', b'new', b'bad']),
                ('heartbeat stale: age_ns=', b'42', [b'12', b'new', b'1']),
                ('heartbeat future: age_ns=', b'42', [b'12', b'new', str(now+10**10).encode()]),
                ('start_time missing', b'42', [b'12', None, good[2]]),
                ('state-id 2', b'42', [b'2', None, good[2]]),
                ('changed during sampling', b'42', [b'11', None, good[2]])]:
            before = good if reason == 'changed during sampling' else after
            out, err = io.StringIO(), io.StringIO()
            with patch.dict(os.environ, env, clear=True), patch.object(sys, 'argv', ['sender', '--once', '--stream']), \
                    patch.object(e16_status.redis_lite, 'commands', side_effect=[before, [run], after]), \
                    redirect_stdout(out), redirect_stderr(err):
                self.assertEqual(e16_status.main(), 1)
            self.assertEqual(out.getvalue(), '')
            self.assertIn(reason, err.getvalue())

    def test_ready_observation_clock(self):
        from unittest.mock import patch
        import e16_status
        env = {f'E16_{group}_{name}': value for group in ('METRICS', 'RUN')
               for name, value in [('HOST', 'localhost'), ('PORT', '1'), ('DB', '0')]}
        now = 1797134429103828046
        old = b'1797107579601016977'

        def sample(state=b'11', beat=old, elapsed=0, changed=False):
            before = [state, b'old', beat]
            after = [state, b'new', beat] if changed else before
            with patch.object(e16_status.time, 'time_ns', side_effect=[now, now+elapsed]), \
                    patch.object(e16_status.redis_lite, 'commands', side_effect=[before, [b'42'], after]):
                return e16_status.e16_snapshot(env)

        with self.assertRaisesRegex(ValueError, 'stale'):
            sample()
        env['E16_READY_CLOCK'] = 'observation'
        self.assertEqual(sample(), dict(state='STOPPED', start='old', run=42, updated_ns=now))
        for invalid in (None, b'bad', b'1', b'1797107579', str(now+1).encode()):
            with self.assertRaises(ValueError):
                sample(beat=invalid)
        for state in (b'12', b'3', b'2'):
            with self.assertRaises(ValueError):
                sample(state)
        with self.assertRaisesRegex(ValueError, 'changed'):
            sample(changed=True)
        with self.assertRaisesRegex(ValueError, 'stale'):
            sample(elapsed=3_000_000_001)
        self.assertEqual(sample(b'12', str(now-100).encode())['updated_ns'], now-100)

    def test_receiver_skips_expired_and_future_without_refreshing(self):
        import e16_status
        import io
        import json
        from contextlib import redirect_stderr
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            path = directory / 'status.json'
            now = m.time.time_ns()
            def frame(stamp, state):
                return (json.dumps(dict(updated_ns=stamp, state=state, run=42, start='new'))+'\n').encode()
            events = [frame(now-3_000_000_000, 'RUNNING'), frame(now-3_000_000_001, 'STOPPED'),
                      frame(now+1, 'STOPPED'), frame(now, 'RUNNING'), b'']
            history = []
            class Stream:
                def readline(self, size):
                    if path.exists():
                        history.append((path.stat().st_ino, json.loads(path.read_bytes())))
                    return events.pop(0)
            err = io.StringIO()
            with patch.object(e16_status.time, 'time_ns', return_value=now), \
                    patch.object(e16_status.os, 'fsync') as sync, redirect_stderr(err):
                e16_status.receive(directory, Stream())
                sync.assert_not_called()
            self.assertEqual(history[:3], [history[0]]*3)
            self.assertEqual(history[-1][1]['updated_ns'], now)
            self.assertTrue(all(x[1]['state'] == 'RUNNING' for x in history))
            self.assertIn('age_ns=3000000001', err.getvalue())
            self.assertIn('resumed after 2', err.getvalue())

    def test_stream_waits_for_fresh_running_metrics(self):
        import e16_status
        import io
        import json
        import sys
        from contextlib import redirect_stderr, redirect_stdout
        from unittest.mock import patch
        env = {f'E16_{group}_{name}': value for group in ('METRICS', 'RUN')
               for name, value in [('HOST', 'localhost'), ('PORT', '1'), ('DB', '0')]}
        env['E16_READY_CLOCK'] = 'observation'
        now = 1797172431628095390
        old = b'1797172412872818288'
        ready = [b'11', b'old', old]
        stale = [b'12', b'new', old]
        behind = [b'12', b'new', str(now-1).encode()]
        fresh = [b'12', b'new', str(now+1_000_000_000).encode()]
        replies = [ready, [b'42'], ready, ready, [b'43'], stale,
                   stale, [b'43'], stale, behind, [b'43'], behind,
                   fresh, [b'43'], fresh, BrokenPipeError()]
        out, err = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, env, clear=True), patch.object(sys, 'argv', ['sender', '--stream']), \
                patch.object(e16_status.redis_lite, 'commands', side_effect=replies), \
                patch.object(e16_status.time, 'time_ns', side_effect=[now, now, now, now, now, now, now,
                                                                    now+10**9, now+10**9, now+10**9]), \
                patch.object(e16_status.time, 'sleep') as sleep, redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(e16_status.main(), 1)
        self.assertEqual(sleep.call_count, 5)
        samples = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([(s['state'], s['run']) for s in samples], [('STOPPED', 42), ('RUNNING', 43)])
        self.assertEqual(samples[-1]['updated_ns'], int(fresh[2]))
        self.assertIn('Publishing resumed after 3 skipped', err.getvalue())

    def test_stream_survives_unavailable_trigger_builder_states(self):
        import e16_status
        import io
        import json
        import sys
        from contextlib import redirect_stderr, redirect_stdout
        from unittest.mock import patch
        env = {f'E16_{group}_{name}': value for group in ('METRICS', 'RUN')
               for name, value in [('HOST', 'localhost'), ('PORT', '1'), ('DB', '0')]}
        now = 1700000000000000000
        stamp = str(now).encode()
        replies = []

        def sample(state, run, start=None, heartbeat=None):
            metrics = [state, start, heartbeat]
            replies.extend([metrics, [run], metrics])

        sample(b'11', b'41', heartbeat=stamp)
        sample(b'15', b'41')
        sample(None, None)
        sample(b'invalid', b'42')
        sample(b'3', b'42')
        sample(b'12', b'43', b'new', str(now-5_000_000_000).encode())
        sample(b'12', b'43', b'new', stamp)
        replies.append(BrokenPipeError())
        out, err = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, env, clear=True), patch.object(sys, 'argv', ['sender', '--stream']), \
                patch.object(e16_status.redis_lite, 'commands', side_effect=replies), \
                patch.object(e16_status.time, 'time_ns', return_value=now), \
                patch.object(e16_status.time, 'monotonic', return_value=1.0), \
                patch.object(e16_status.time, 'sleep') as sleep, redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(e16_status.main(), 1)
        self.assertEqual([call.args for call in sleep.call_args_list], [(1.0,)] * 7)
        samples = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([(s['state'], s['run']) for s in samples], [('STOPPED', 41), ('RUNNING', 43)])
        self.assertIn('state-id 15', err.getvalue())
        self.assertIn('Publishing resumed after 5 skipped', err.getvalue())

    def test_running_timeseries_clock(self):
        import e16_status
        from unittest.mock import patch
        env = {f'E16_{group}_{name}': value for group in ('METRICS', 'RUN')
               for name, value in [('HOST', 'localhost'), ('PORT', '1'), ('DB', '0')]}
        env.update(E16_RUNNING_CLOCK='timeseries', E16_READY_CLOCK='observation')
        now = 1800000000000000000
        ms = now // 1000000
        def start(seconds):
            return e16_status.time.strftime('%Y-%m-%dT%H:%M:%S',
                e16_status.time.localtime(now//10**9-seconds)).encode()
        run = [b'12', start(60), str(now-5648000000).encode()]
        ready = [b'11', start(60), run[2]]
        def sample(ts, before=run, after=run):
            replies = [before, [b'42']]
            if before[0] == b'12':
                replies.append([ts] if not isinstance(ts, Exception) else ts)
            replies.append(after)
            with patch.object(e16_status.redis_lite, 'commands', side_effect=replies) as commands, \
                    patch.object(e16_status.time, 'time_ns', return_value=now):
                result = e16_status.e16_snapshot(env)
                if before[0] == b'12':
                    self.assertEqual(commands.call_args_list[2].args[1], [('TS.GET', 'ts:TrgBuilder-0:state-id')])
                return result
        # Exercise RESP wire types rather than assuming only bulk replies.
        import io
        for ts in (b':1799999999381', b'+1799999999381', b'$13\r\n1799999999381'):
            for value in (b'+12', b'$2\r\n12', b':12'):
                with self.subTest(timestamp=ts, value=value):
                    wire = b'*2\r\n' + ts + b'\r\n' + value + b'\r\n'
                    point = e16_status.redis_lite.decode(io.BytesIO(wire))
                    self.assertEqual(sample(point)['updated_ns'], now-619000000)
        fresh = [ms-619, b'12']
        self.assertEqual(sample(fresh), dict(state='RUNNING', run=42,
                         updated_ns=now-619000000, start=run[1].decode()))
        self.assertEqual(sample([ms-3000, b'12'])['updated_ns'], now-3000000000)
        self.assertEqual(sample(None, ready, ready)['updated_ns'], now)
        for ts in (None, [], [ms], [ms,b'11'], [ms,b'bad'], [ms, '11'], [ms, 11],
                   [ms, '12.0'], [ms, b'12 '], [ms, 12.0], [ms, True], [ms, None],
                   [str(ms)+' ', '12'], [b'+123', b'12'], [float(ms), b'12'], [None, '12'],
                   [ms-3001,b'12'], [ms+1,b'12'], e16_status.redis_lite.RedisError('missing key')):
            with self.subTest(ts=ts), self.assertRaises(e16_status.PendingSnapshot):
                sample(ts)
        with self.assertRaises(e16_status.PendingSnapshot):
            sample(fresh, after=ready)
        recent = [b'12', start(1), run[2]]
        with self.assertRaises(e16_status.PendingSnapshot):
            sample([ms-1500,b'12'], recent, recent)
        with self.assertRaises(e16_status.PendingSnapshot):
            sample([ms-3001,b'12'], run[:2]+[str(now).encode()], run[:2]+[str(now).encode()])
