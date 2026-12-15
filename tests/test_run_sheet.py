import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import yaml

root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(root / 'run-control'), str(root / 'nestdaq/lib')]
import run_sheet as sync
import runrecord


def row(*values):
    return {'values': [{'formattedValue': str(v)} if v != '' else {} for v in values]}


class TestSheet(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.rows = [row('', 'Run', '', 'start time', 'end time'),
                     row('ID', 'Run', 'Run (E16)', '', '', '', 'DAQ', 'Hand'),
                     row(1, 10), row(2, '', '', '', '', 'preset', '', '', 'beam'), row(3)]
        self.record = runrecord.new_record(11)
        self.record['run']['start_time'] = '2026-01-01T20:00:00+00:00'
        self.record['record']['status'] = 'PARTIAL'
        self.record['quality']['comments'] = '=literal'
        self.record['beamtime']['e16_run_number'] = 33
        self.sheet = sync.Sheet.__new__(sync.Sheet)
        self.sheet.gid = 0
        self.sheet.post = self.post
        self.writes = []

    def post(self, method, body):
        if method == 'getByDataFilter':
            return {'sheets': [{'data': [{'rowData': self.rows}]}]}
        self.assertEqual(method, 'batchUpdate')
        for req in body['requests']:
            change = req['updateCells']
            start = change['start']
            value = change['rows'][0]['values'][0]['userEnteredValue']
            self.assertNotIn('formulaValue', value)
            col = start['columnIndex']
            self.writes.append(col)
            self.rows[start['rowIndex']]['values'][col] = {'formattedValue': str(next(iter(value.values())))}

    def test_start_stop_replay(self):
        self.sheet.sync(sync.fields(self.record), False)
        self.assertFalse(self.writes)
        self.sheet.sync(sync.fields(self.record), True)
        self.assertEqual(self.writes, [1, 3, 2, 6])
        cells = self.rows[3]['values']
        self.assertEqual(cells[3]['formattedValue'], '2026-01-02 05:00:00')
        cells[6]['formattedValue'] = 'edited'
        cells[7]['formattedValue'] = 'hand'
        self.record['record']['status'] = 'COMPLETE'
        self.record['run']['stop_time'] = '2026-01-01T21:00:00+00:00'
        for _ in range(2):
            self.sheet.sync(sync.fields(self.record), True)
        self.assertEqual(self.writes, [1, 3, 2, 6, 4])
        self.assertEqual([c['formattedValue'] for c in cells[5:]], ['preset', 'edited', 'hand', 'beam'])

    def test_protect_formula_and_missing_data(self):
        self.rows[3] = row(2, 11, '', '', '', '', '')
        self.rows[3]['values'][6]['userEnteredValue'] = {'formulaValue': '=""'}
        self.record['beamtime']['e16_run_number'] = 'UNBOUND'
        self.sheet.sync(sync.fields(self.record), True)
        self.assertEqual(self.writes, [3])

    def test_duplicate_or_bad_layout(self):
        self.rows.extend([row(4, 11), row(5, 11)])
        for rows in (self.rows, self.rows[1:], self.rows[:3], self.rows[:3] + [row(2, '', 'reserved')]):
            with self.assertRaises(ValueError):
                sync.plan(rows, sync.fields(self.record), 0)

    def test_retry_and_idle(self):
        path = self.directory / 'run000011.yaml'
        path.write_text(yaml.safe_dump(self.record))
        (self.directory / 'run000010.yaml').write_text('ignored')
        seen = {}
        sheet = Mock()
        sheet.sync.side_effect = [TimeoutError(), None]
        with self.assertRaises(TimeoutError):
            sync.scan(self.directory, 11, seen, sheet, True)
        for _ in range(2):
            sync.scan(self.directory, 11, seen, sheet, True)
        self.assertEqual(sheet.sync.call_count, 2)

    def test_export_at_start(self):
        path = self.directory / 'snapshot'
        with patch.dict(os.environ, E16_SOURCE='export', E16_STATUS_FILE=str(path)):
            self.assertEqual(runrecord.exported_e16_run(), 'UNBOUND')
            data = dict(state='RUNNING', start='valid', run=33, updated_ns=time.time_ns())
            path.write_text(json.dumps(data))
            self.assertEqual(runrecord.exported_e16_run(), 33)
            for change in [dict(updated_ns=0), dict(state='STOPPED'), dict(run=True), dict(start=None)]:
                path.write_text(json.dumps(dict(data, **change)))
                self.assertEqual(runrecord.exported_e16_run(), 'UNBOUND')

    def test_live_record_lifecycle_without_data_file(self):
        context = dict(data_dir=str(self.directory), no_file=True)
        path = self.directory / 'snapshot'
        path.write_text(json.dumps(dict(state='RUNNING', start='valid', run=33, updated_ns=time.time_ns())))
        seen = {}
        with patch.dict(os.environ, E16_SOURCE='export', E16_STATUS_FILE=str(path)):
            runrecord.start(context, 11, comment='test')
            sync.scan(self.directory / 'runlist', 11, seen, self.sheet, True)
            path.write_text('{}')
            runrecord.finish(context, 11)
            sync.scan(self.directory / 'runlist', 11, seen, self.sheet, True)
        self.assertEqual(self.writes, [1, 3, 2, 6, 4])
        self.assertEqual(self.rows[3]['values'][2]['formattedValue'], '33')


class TestPersonalOAuth(unittest.TestCase):
    def setUp(self):
        try:
            from google_auth_oauthlib.flow import InstalledAppFlow
            from google.oauth2.credentials import Credentials
        except ImportError:
            self.skipTest('Optional Google OAuth libraries unavailable')
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.token = Path(tmp.name) / 'token.json'
        self.client = Path(tmp.name) / 'client.json'
        self.client.write_text(json.dumps({'installed': {
            'client_id': 'mock', 'client_secret': 'dummy',
            'auth_uri': 'https://example.org/auth', 'token_uri': 'https://example.org/token'}}))
        self.creds = Credentials(token='temporary', refresh_token='refresh', client_id='mock',
                                 client_secret='dummy', token_uri='https://oauth2.googleapis.com/token',
                                 scopes=sync.SCOPES)
        local = patch.object(InstalledAppFlow, 'run_local_server', return_value=self.creds)
        self.browser = local.start()
        self.addCleanup(local.stop)

    def test_private_login_and_refresh(self):
        sync.login(self.client, self.token, 'copy', 0)
        self.assertEqual(self.token.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.browser.call_args.kwargs['access_type'], 'offline')
        sheet = sync.Sheet('copy', 0, token=self.token)
        self.addCleanup(sheet.client.close)
        with patch('google.oauth2.reauth.refresh_grant',
                   return_value=('renewed', 'refresh', None, {}, None)) as grant:
            sheet.client.credentials.refresh(Mock())
            self.assertEqual(sheet.client.credentials.token, 'renewed')
            grant.assert_called_once()

    def test_reject_other_sheet_tab_or_public_token(self):
        sync.login(self.client, self.token, 'copy', 0)
        for dest in [('other', 0), ('copy', 1)]:
            with self.assertRaises(ValueError):
                sync.user_credentials(self.token, *dest)
        self.token.chmod(0o644)
        with self.assertRaises(PermissionError):
            sync.user_credentials(self.token, 'copy', 0)
        with self.assertRaises(FileExistsError):
            sync.login(self.client, self.token, 'other', 0)

    def test_no_refresh_no_file(self):
        self.browser.return_value = Mock(refresh_token=None)
        with self.assertRaises(ValueError):
            sync.login(self.client, self.token, 'copy', 0)
        self.assertFalse(self.token.exists())

    def test_forwarded_login(self):
        with self.assertRaises(ValueError):
            sync.login(self.client, self.token, 'copy', 0, login_port=0)
        self.browser.assert_not_called()
        with patch.object(sync, 'forwarded_login', return_value=self.creds) as login:
            sync.login(self.client, self.token, 'copy', 0, login_port=12345)
            self.assertEqual(login.call_args.args[1], 12345)
            self.browser.assert_not_called()

    def test_stray_requests_before_consent(self):
        from concurrent.futures import ThreadPoolExecutor
        from http.client import HTTPConnection
        from queue import Queue
        from urllib.parse import parse_qs, urlsplit
        from google_auth_oauthlib.flow import InstalledAppFlow
        from requests import Response

        flow = InstalledAppFlow.from_client_secrets_file(
            str(self.client), sync.SCOPES, autogenerate_code_verifier=True)
        ready = Queue()
        response = Response()
        response.status_code = 200
        response.request = Mock()
        response._content = json.dumps(dict(access_token='mock', token_type='Bearer',
                                            refresh_token='fresh', expires_in=3600)).encode()
        with patch.object(flow.oauth2session, 'send', return_value=response) as send, \
                patch('builtins.print', side_effect=lambda msg, **kw: ready.put(msg)), \
                ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(sync.forwarded_login, flow, 0, 5)
            start = urlsplit(ready.get(timeout=3).split()[-1])

            def get(path, expected):
                conn = HTTPConnection(start.hostname, start.port, timeout=2)
                try:
                    conn.request('GET', path)
                    reply = conn.getresponse()
                    self.assertEqual(reply.status, expected)
                    return reply.getheader('Location')
                finally:
                    conn.close()

            url = get(start.path, 302)
            args = parse_qs(urlsplit(url).query)
            self.assertEqual(args['code_challenge_method'], ['S256'])
            state = args['state'][0]
            for path in ['/', '/favicon.ico', '/?code=old&state=other', '/?code=no_state',
                         f'/?state={state}&state=no&code=bad', f'/?state={state}']:
                get(path, 400)
                send.assert_not_called()
            get(f'/?code=good&state={state}', 200)
            self.assertEqual(future.result(timeout=2).refresh_token, 'fresh')
            send.assert_called_once()
            body = parse_qs(send.call_args.args[0].body)
            self.assertEqual(body['code'], ['good'])
            self.assertEqual(body['code_verifier'], [flow.code_verifier])
