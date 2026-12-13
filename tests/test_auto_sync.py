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
            os.utime(path, (1, 1))
            self.assertIn('error', sync.poll(token))

    @unittest.skipUnless(shutil.which('gjs'), 'requires GJS')
    def test_controller_edges(self):
        page = (m.ROOT / 'nestdaq/webctl/daq-webctl.html').read_text()
        follow = page[page.index('function FollowE16'):page.index('async function PollSync')]
        subprocess.run(['gjs', '-c', follow + """
const socket = {readyState: 1}, WebSocket = {OPEN: 1}, socketClosed = false;
const summaryTime = Date.now(), syncNote = {}, client = {}, sent = [];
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
reject(() => poll('RUNNING'));
poll('STOPPED');
poll('RUNNING');
poll('RUNNING');
allowed = ['STOP'];
poll('RUNNING');
reject(() => poll('RUNNING', 4));
reject(() => poll('UNKNOWN'));
poll('STOPPED');
poll('STOPPED');
allowed = ['RUN'];
poll('STOPPED');
if (sent.join() !== 'RUN,STOP') throw Error('unexpected commands: ' + sent);
"""], check=True)
