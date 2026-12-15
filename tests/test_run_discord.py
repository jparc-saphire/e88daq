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

    def test_main_size_only_at_stop(self):
        self.record['file'] = {'locator': 'none (--no-file)', 'size_bytes': 0}
        self.assertNotIn('Data size', str(discord.message(self.record, 'START')))
        self.stop()
        self.assertIn('No main file', str(discord.message(self.record, 'STOP')))
        for size, expected in [(0, '0 B'), (1234567, '1.23 MB'), (2500000000, '2.50 GB'),
                               (1260000000000, '1.26 TB'), ('UNBOUND', 'Unknown')]:
            self.record['file'] = {'size_bytes': size}
            self.assertEqual(discord.data_size(self.record), expected)

    @patch.object(discord, 'post')
    def test_pending_edit_after_close_and_restart(self, post):
        directory = self.root / 'runlist'
        directory.mkdir()
        self.args[1] = str(directory)
        self.entry = directory / self.entry.name
        self.record['file'] = {'locator': 'source:/data/run000042.dat', 'sha256_state': 'pending'}
        self.stop()
        marker = self.root / '.daq-active'
        marker.touch()
        main = self.root / 'run000042.dat'
        with main.open('wb') as stream:
            stream.truncate(1500000)
        post.side_effect = ['10', '11', '11']
        with patch.object(sys, 'argv', self.args + ['--apply']):
            discord.main()
            self.assertEqual(post.call_count, 2)
            self.assertIn('Pending', str(post.call_args.args[1]))
            marker.unlink()
            discord.main()
            self.assertEqual(post.call_args.args[2], '11')
            self.assertIn('1.50 MB', str(post.call_args.args[1]))
            self.record['file'].update(sha256_state='done', size_bytes=1500000)
            self.stop()
            discord.main()
        self.assertEqual(post.call_count, 3)

    @patch.object(discord, 'post')
    def test_late_runlist_size_without_main_file(self, post):
        self.record['file'] = {'locator': 'source:/data/run000042.dat', 'sha256_state': 'pending'}
        self.stop()
        post.side_effect = ['10', '11', '11']
        with patch.object(sys, 'argv', self.args + ['--apply']):
            discord.main()
            self.record['file'].update(sha256_state='done', size_bytes=12000000000)
            self.stop()
            discord.main()
        self.assertEqual(post.call_count, 3)
        self.assertEqual(post.call_args.args[2], '11')
        self.assertIn('12.00 GB', str(post.call_args.args[1]))

    @patch('http.client.HTTPSConnection')
    def test_edit_request(self, connect):
        conn = connect.return_value
        response = conn.getresponse.return_value
        response.status = 200
        response.read.return_value = b'{"id":"11"}'
        self.assertEqual(discord.post('/mock', {}, '11'), '11')
        self.assertEqual(conn.request.call_args.args[:2], ('PATCH', '/mock/messages/11'))

    def test_filter_at_start_on_both_events(self):
        self.assertEqual(discord.filter_label(self.record), 'Unknown')
        settings = {'kind_at_start': 'b2tt-sc-qa', 'prescale_at_start': '100'}
        self.record['daq'] = {'side_filter': settings}
        for event in ('START', 'STOP'):
            if event == 'STOP':
                self.stop()
            items = discord.message(self.record, event)['embeds'][0]['fields']
            self.assertEqual([item['value'] for item in items if item['name'] == 'Filter'],
                             ['B2TT-E16 and SC-OR + unbias 1/100'])
        settings['prescale_at_start'] = 1000
        self.assertEqual(discord.filter_label(self.record), 'B2TT-E16 and SC-OR + unbias 1/1000')
        settings['kind_at_start'] = 'off'
        self.assertEqual(discord.filter_label(self.record), 'Off')
        settings.update(kind_at_start='sc', prescale_at_start='UNBOUND')
        self.assertEqual(discord.filter_label(self.record), 'SC (prescale unknown)')
