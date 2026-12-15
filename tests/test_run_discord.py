import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'run-control'))
import run_discord as discord


class TestDiscord(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.record = {'run': {'run_number': 42, 'start_time': '2026-01-02T01:00:00+00:00'},
                       'record': {'status': 'PARTIAL'}, 'beamtime': {'e16_run_number': 123},
                       'quality': {'comments': '@everyone counting'}, 'file': {'locator': 'private'}}
        self.entry = self.root / 'run000042.yaml'
        self.entry.write_text(yaml.safe_dump(self.record))
        self.hook = self.root / 'hook'
        self.url = 'https://discord.com/api/webhooks/123/mock-token'
        self.hook.write_text(self.url)
        self.hook.chmod(0o600)
        self.state = self.root / 'sent.sqlite'
        self.args = ['notify', str(self.root), '--first', '42', '--webhook', str(self.hook),
                     '--state', str(self.state), '--comments']

    def stop(self):
        self.record['run'].update(stop_time='2026-01-02T02:02:03+00:00', stop_reason='manual')
        self.record['record']['status'] = 'COMPLETE'
        self.entry.write_text(yaml.safe_dump(self.record))

    def test_fields_and_privacy(self):
        payload = discord.message(self.record, 'START', True)
        self.assertEqual(payload['allowed_mentions'], {'parse': []})
        self.assertNotIn('private', json.dumps(payload))
        self.assertNotIn('counting', json.dumps(discord.message(self.record, 'START')))
        self.assertIn('counting', json.dumps(payload))
        self.assertIn('10:00:00', json.dumps(payload))
        self.assertIn('123', json.dumps(payload))
        self.record['beamtime']['e16_run_number'] = 'UNBOUND'
        self.record['quality']['comments'] = 'x' * 3000
        self.stop()
        msg = discord.message(self.record, 'STOP', True)['embeds'][0]
        items = {f['name']: f['value'] for f in msg['fields']}
        self.assertEqual(items['Elapsed'], '01:02:03')
        self.assertEqual(items['Stop reason'], 'manual')
        self.assertEqual(items['E16 run'], 'Unknown')
        self.assertEqual(len(items['DAQ comment']), 1024)

    @patch.object(discord, 'post', return_value='1')
    def test_restart_rewrite_and_cutoff(self, post):
        (self.root / 'run000041.yaml').write_text('ignore')
        with patch.object(sys, 'argv', self.args + ['--apply']):
            discord.main()
            discord.main()
            self.stop()
            discord.main()
            self.record['file']['sha256'] = 'late'
            self.entry.write_text(yaml.safe_dump(self.record))
            discord.main()
        self.assertEqual([c.args[1]['embeds'][0]['title'].split()[-1] for c in post.call_args_list],
                         ['START', 'STOP'])

    @patch.object(discord, 'post')
    def test_completed_run_and_retry(self, post):
        self.stop()
        post.side_effect = ['start-id', TimeoutError('mock-token'), 'stop-id']
        with patch.object(sys, 'argv', self.args + ['--apply']):
            with self.assertRaises(SystemExit) as error:
                discord.main()
            self.assertNotIn('mock-token', str(error.exception))
            discord.main()
        self.assertEqual([c.args[1]['embeds'][0]['title'].split()[-1] for c in post.call_args_list],
                         ['START', 'STOP', 'STOP'])
        db = sqlite3.connect(self.state)
        self.addCleanup(db.close)
        self.assertEqual(db.execute('SELECT count(*) FROM sent').fetchone(), (2,))

    @patch.object(discord, 'post')
    def test_preview(self, post):
        with patch.object(sys, 'argv', self.args), patch('sys.stdout', new_callable=io.StringIO) as output:
            discord.main()
        post.assert_not_called()
        self.assertIn('START', output.getvalue())
        self.assertFalse(self.state.exists())

    def test_private_configuration(self):
        target = self.root / 'new'
        with patch('sys.stdin.isatty', return_value=True), patch('getpass.getpass', return_value=self.url):
            discord.configure(target)
            with self.assertRaises(FileExistsError):
                discord.configure(target)
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        self.assertEqual(discord.read_webhook(target), '/api/webhooks/123/mock-token')
        target.chmod(0o644)
        with self.assertRaises(PermissionError):
            discord.read_webhook(target)
        for bad in [self.url.replace('https:', 'http:'), self.url.replace('discord.com', 'discord.com.example'),
                    self.url + '?query', self.url + '/extra']:
            with self.assertRaises(ValueError):
                discord.webhook_path(bad)

    @patch('http.client.HTTPSConnection')
    def test_delivery_and_rate_limit(self, connect):
        conn = connect.return_value
        response = conn.getresponse.return_value
        response.status = 429
        response.getheader.return_value = None
        response.read.return_value = b'{"retry_after": 6.2}'
        with self.assertRaises(discord.RateLimit) as error:
            discord.post('/mock', {})
        self.assertEqual(error.exception.args[0], 7)
        response.status = 200
        response.read.return_value = b'{"id":"accepted"}'
        self.assertEqual(discord.post('/mock', {}), 'accepted')
        self.assertEqual(conn.request.call_args.args[1], '/mock?wait=true')
        response.status = 302
        with self.assertRaises(RuntimeError):
            discord.post('/mock', {})
