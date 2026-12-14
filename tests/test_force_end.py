"""Exercise forced shutdown without a DAQ, a live controller or a board."""
import io
from pathlib import Path
import shutil
import signal
import sys
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from test_session_server import m as server
from test_timeframe_chain_sources import m as chain


class ForceEndTests(unittest.TestCase):
    def post(self, token, origin='http://test', confirm='yes'):
        handler = object.__new__(server.Handler)
        handler.path = '/force-end'
        body = ('end_id=' + token).encode()
        handler.headers = {'Origin': origin, 'Host': 'test', 'Content-Length': str(len(body)),
                           'X-Confirm-Force-End': confirm}
        handler.rfile = io.BytesIO(body)
        handler.sessions = self.sessions
        handler.send = Mock()
        handler.do_POST()
        return handler.send.call_args.args[0]

    def test_stuck_device_and_missing_peer(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / 'timeframe'
            folder.mkdir()
            env = {'SESSION_OUT_BASE': root, 'SESSION_DATA_DIR': root}
            self.sessions = server.Sessions(env, None)
            state = dict(running=True, out=root, no_file=True)
            self.sessions.state = lambda: state
            self.assertEqual(self.post('invalid'), 409)
            args = SimpleNamespace(output=folder, replay=False, set_hbfstate=None,
                                   prefix=folder, webctl='unused')
            procs = {'input': Mock(), 'stf': Mock(), 'webctl': Mock()}
            procs['input'].poll.return_value = None
            procs['input'].wait.side_effect = [subprocess.TimeoutExpired('input', 5), -9]
            procs['stf'].poll.return_value = 1
            procs['webctl'].poll.return_value = None
            report = {}

            def launch(*unused):
                token = self.sessions.recording()['end_id']
                self.assertEqual(self.post(token, origin='http://other'), 403)
                self.assertEqual(self.post(token, confirm=''), 403)
                self.assertEqual(self.post('../invalid'), 409)
                self.assertEqual(self.post('wrong'), 409)
                self.assertFalse(self.sessions.recording()['ending'])
                self.assertEqual(self.post(token), 202)
                self.assertEqual(self.post(token), 202)
                self.assertTrue(self.sessions.recording()['ending'])
                state['running'] = False
                self.assertEqual(self.post(token), 409)

            with patch.object(chain.signal, 'signal'), patch.object(chain.time, 'sleep',
                    side_effect=AssertionError('launcher ignored request')):
                chain.run_webctl(args, launch, procs, {}, {}, ['input', 'stf'], [], {},
                                 0, report, Mock())
            self.assertEqual(report['status'], 'WEBCTL_SESSION_INTERRUPTED')
            self.assertIn('Force end', report['interrupt'])
            chain.stop_children(procs)
            procs['input'].terminate.assert_called_once()
            procs['input'].wait.assert_any_call(timeout=5)
            procs['input'].kill.assert_called_once()
            procs['stf'].terminate.assert_not_called()
            procs['webctl'].kill.assert_not_called()

    def test_only_stuck_child_is_killed(self):
        code = "import signal; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('ready', flush=True); signal.pause()"
        with subprocess.Popen([sys.executable, '-c', code], stdout=subprocess.PIPE) as stuck, \
             subprocess.Popen([sys.executable, '-c', 'import signal; signal.pause()']) as unrelated:
            try:
                self.assertEqual(stuck.stdout.readline(), b'ready\n')
                chain.stop_children({'input': stuck})
                self.assertEqual(stuck.returncode, -signal.SIGKILL)
                self.assertIsNone(unrelated.poll())
            finally:
                for child in (stuck, unrelated):
                    if child.poll() is None:
                        child.kill()

    @unittest.skipUnless(shutil.which('gjs'), 'requires GJS')
    def test_controller(self):
        page = (server.ROOT / 'nestdaq/webctl/daq-webctl.html').read_text()
        script = page[page.index('const forceBox'):page.index('let syncClient')]
        subprocess.run(['gjs', '-c', """
const elements = {}, document = {
    getElementById: id => elements[id] || (elements[id] = {dataset:{command:'END'}, classList:{toggle(){}}}),
    querySelectorAll: () => [endButton]
};
let endPressed = false, syncClient = {}, syncBox = {}, confirmed = false, normal = 0, posts = 0;
function TransitionMode() { return {allowed:[], text:''}; }
function DisableSync() { syncClient = null; }
function PressTransition() { normal++; }
function confirm() { return confirmed; }
const URLSearchParams = class { constructor(data) { this.id = data.end_id; } };
function check(ok) { if (!ok) throw Error('unexpected force state'); }
async function fetch(url, options) {
    posts++;
    check(options.body.id === 'first' && url === 'session/force-end' && options.method === 'POST');
    return {ok:true, json:async () => ({ending:true})};
}
""" + script + """
async function test() {
    ObserveSession({end_id:'first'});
    check(!forceBox.checked && endButton.disabled);
    await EndSession(endButton);
    check(normal === 1 && !posts);
    forceBox.checked = true;
    forceBox.onchange();
    check(!endButton.disabled);
    await EndSession(endButton);
    check(!posts && !forceBox.checked && syncClient);
    confirmed = true;
    forceBox.checked = true;
    ObserveSession({end_id:'later'});
    await EndSession(endButton);
    check(!posts && forceBox.disabled && endButton.disabled);
    ObserveSession({end_id:'first'});
    await EndSession(endButton);
    await EndSession(endButton);
    check(posts === 1 && endPressed && !syncClient && endButton.disabled);
}
const loop = imports.mainloop;
test().then(() => loop.quit('test'), e => {logError(e); imports.system.exit(1);});
loop.run('test');
"""], check=True, timeout=10)
