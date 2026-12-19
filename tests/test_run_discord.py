import io
import json
import os
from datetime import datetime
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

    def test_recovery_notices_share_run_webhook(self):
        notice = self.root/'auto-1797650000000000000-42-b2tt-0-started.notice'
        notice.touch()
        args = self.args + ['--alarm-dir', str(self.root)]
        with patch.object(sys, 'argv', args), patch('sys.stdout', new=io.StringIO()):
            discord.main()
        self.assertTrue(notice.exists())
        with patch.object(sys, 'argv', args + ['--apply']), patch.object(discord, 'post', return_value='123') as post:
            discord.main()
            discord.main()
        self.assertEqual(post.call_count, 2)
        start, recovery = post.call_args_list
        self.assertEqual(start.args[0], recovery.args[0])
        self.assertIn('START', start.args[1]['embeds'][0]['title'])
        self.assertIn('Auto reconfigure started', recovery.args[1]['content'])
        self.assertNotIn('counting', str(recovery.args[1]))
        self.assertFalse(notice.exists())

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

    def filtered_run(self):
        self.directory = self.root / 'runlist'
        self.directory.mkdir()
        self.args[1] = str(self.directory)
        self.entry = self.directory / self.entry.name
        self.record['file'] = {'locator': 'none (--no-file)', 'size_bytes': 0}
        self.record['daq'] = {'side_filter': {'kind_at_start': 'b2tt-sc-qa', 'suffix': 'b2tt-sc-qa'}}
        self.stop()
        self.stopped = datetime.fromisoformat(self.record['run']['stop_time']).timestamp()
        clock = patch.object(discord.time, 'time', return_value=self.stopped + 10)
        self.now = clock.start()
        self.addCleanup(clock.stop)

    def output(self, suffix, size):
        path = self.root / f'run000042_{suffix}.dat'
        with path.open('wb') as stream:
            stream.truncate(size)
        os.utime(path, (self.stopped, self.stopped))
        path.with_suffix('.summary.json').write_text('{}')
        return path

    def test_filter_only_total_excludes_main_and_sidecars(self):
        self.filtered_run()
        self.assertNotIn('Data size', str(discord.message(self.record, 'START')))
        for i in range(1, 11):
            self.output(f'b2tt-sc-qa-w{i}', i * 100000000)
        for name in ('run000042.dat', 'run000042_b2tt-sc-qa-w1.marks.tsv.timing.bin',
                     'run000042_b2tt-sc-qa-w1.marks.tsv', 'run000042_sc.dat', 'run000043_b2tt-sc-qa-w1.dat'):
            (self.root / name).write_bytes(b'x' * 1000)
        with patch.object(Path, 'open', side_effect=AssertionError('no file content reads')):
            size = discord.data_size(self.record, self.directory)
        self.assertEqual(size, '5.50 GB')
        stop = discord.message(self.record, 'STOP', size=size)
        self.assertIn('Data size (filtered)', str(stop))
        self.assertNotIn('No main file', str(stop))

    @patch.object(discord, 'post')
    def test_pending_edit_after_last_worker_and_restart(self, post):
        self.filtered_run()
        for i in range(1, 10):
            self.output(f'b2tt-sc-qa-w{i}', 150000)
        post.side_effect = ['10', '11', '11']
        with patch.object(sys, 'argv', self.args + ['--apply']):
            discord.main()
            self.assertEqual(post.call_count, 2)
            self.assertIn('Pending', str(post.call_args.args[1]))
            self.output('b2tt-sc-qa-w10', 150000)
            discord.main()
            self.assertEqual(post.call_args.args[2], '11')
            self.assertIn('1.50 MB', str(post.call_args.args[1]))
            discord.main()
        self.assertEqual(post.call_count, 3)

    def test_filter_size_with_main_and_changed_kind(self):
        self.filtered_run()
        self.record['file'] = {'size_bytes': 99999999}
        settings = self.record['daq']['side_filter']
        settings.update(suffix='sc', kind_at_start='trigger')
        path = self.output('sc', 10000)
        self.assertEqual(discord.data_size(self.record, self.directory), '10.00 kB')
        self.now.return_value = self.stopped + 1
        self.assertEqual(discord.data_size(self.record, self.directory), 'Pending')
        self.now.return_value = self.stopped + 301
        path.with_suffix('.summary.json').unlink()
        self.assertEqual(discord.data_size(self.record, self.directory), 'Incomplete')
        settings['kind_at_start'] = 'off'
        self.assertEqual(discord.data_size(self.record, self.directory), 'Not recorded')

    def test_legacy_workers_and_gaps(self):
        self.filtered_run()
        self.record['file'] = {'size_bytes': 12345}
        self.output('b2tt-sc-qa-w1', 11)
        self.output('b2tt-sc-qa-w3', 12)
        self.assertEqual(discord.data_size(self.record, self.directory), 'Pending')
        self.output('b2tt-sc-qa-w2', 13)
        self.assertEqual(discord.data_size(self.record, self.directory), '36 B')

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
