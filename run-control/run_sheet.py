"""Mirror selected run-list fields to a dedicated Google Sheets copy, outside the DAQ."""
import argparse
from datetime import datetime, timedelta, timezone
import fcntl
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import secrets
import stat
from pathlib import Path
import re
import sys
import time
from urllib.parse import parse_qs

import yaml


def timestamp(value):
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        raise ValueError("Ambiguous time")
    return dt.astimezone(timezone(timedelta(hours=9))).strftime('%Y-%m-%d %H:%M:%S')


def fields(record):
    run = record['run']
    number = run['run_number']
    status = record['record']['status']
    if type(number) is not int or number < 0 or status not in ('PARTIAL', 'COMPLETE'):
        raise ValueError('Invalid run record')
    result = {1: number, 3: timestamp(run['start_time'])}
    if status == 'COMPLETE':
        result[4] = timestamp(run['stop_time'])
    e16 = record['beamtime']['e16_run_number']
    if type(e16) is int and e16 >= 0:
        result[2] = e16
    comment = record['quality']['comments']
    if isinstance(comment, str) and comment and comment != 'UNBOUND':
        result[6] = comment
    return result


def plan(rows, values, gid):
    """Return single-cell writes. Protect formulas even when they display nothing."""
    def cell(i, j):
        cells = rows[i].get('values', [])
        return cells[j] if j < len(cells) else {}

    def display(i, j):
        return cell(i, j).get('formattedValue', '').strip()

    def occupied(i, j):
        return cell(i, j).get('userEnteredValue') or display(i, j)

    if (len(rows) < 3 or [display(1, j) for j in (0, 1, 2, 6, 7)] !=
            ['ID', 'Run', 'Run (E16)', 'DAQ', 'Hand'] or
            [display(0, j) for j in (3, 4)] != ['start time', 'end time']):
        raise ValueError('Unexpected headers')
    used = [i for i in range(2, len(rows)) if occupied(i, 1)]
    matches = [i for i in used if display(i, 1) == str(values[1])]
    if len(matches) > 1:
        raise ValueError('Duplicate run')
    if matches:
        index = matches[0]
    else:
        index = max(used, default=1) + 1
        if (index >= len(rows) or not display(index, 0).isdigit()
                or any(occupied(index, j) for j in (1, 2, 3, 4, 6, 7))):
            raise ValueError('No free prepared row')
    requests = []
    for col, value in values.items():
        if occupied(index, col):
            continue
        field = 'numberValue' if isinstance(value, int) else 'stringValue'
        requests.append({'updateCells': {
            'start': {'sheetId': gid, 'rowIndex': index, 'columnIndex': col},
            'rows': [{'values': [{'userEnteredValue': {field: value}}]}],
            'fields': 'userEnteredValue'}})
    return index + 1, requests


SCOPES = ['https://www.googleapis.com/auth/spreadsheets']


def forwarded_login(flow, port, timeout=300):
    """Wait for this consent attempt even if unrelated requests arrive first."""
    callback = None
    start = '/start/' + secrets.token_urlsafe(16)

    class Handler(BaseHTTPRequestHandler):
        timeout = 5

        def log_message(self, *args):
            pass  # Never log callback URLs.

        def do_GET(self):
            nonlocal callback
            if self.headers.get('Host') != host:
                self.send_error(400)
                return
            if self.path == start:
                self.send_response(302)
                self.send_header('Location', url)
                self.send_header('Cache-Control', 'no-store')
                self.send_header('Referrer-Policy', 'no-referrer')
                self.end_headers()
                return
            path, _, query = self.path.partition('?')
            args = parse_qs(query, keep_blank_values=True)
            if path != '/' or args.get('state') != [state]:
                self.send_error(400, 'Unrelated request. Use the latest link in the SSH terminal.')
                return
            if 'error' in args:
                callback = False
                self.send_error(403, 'Authorization declined')
                return
            if len(args.get('code', [])) != 1 or not args['code'][0]:
                self.send_error(400, 'Missing or ambiguous code')
                return
            # As in InstalledAppFlow, use HTTPS for oauthlib parsing only.
            # Keep the original query intact for its independent state check.
            callback = 'https://' + host + self.path
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(b'Response received. Check the SSH terminal for the result.')

    with HTTPServer(('localhost', port), Handler) as server:
        host = f'localhost:{server.server_port}'
        flow.redirect_uri = f'http://{host}/'
        url, state = flow.authorization_url(prompt='select_account consent', access_type='offline')
        print(f'Open in your local browser: http://{host}{start}', flush=True)
        deadline = time.monotonic() + timeout
        while callback is None:
            server.timeout = deadline - time.monotonic()
            if server.timeout <= 0:
                raise TimeoutError('No matching Google response. Start a new login.')
            server.handle_request()
    if not callback:
        raise PermissionError('Google authorization declined')
    flow.fetch_token(authorization_response=callback, timeout=30)
    return flow.credentials


def login(client, token, sheet_id, gid, login_port=None):
    """Run interactive setup locally or through a forwarded loopback port."""
    from google_auth_oauthlib.flow import InstalledAppFlow
    if token.exists():
        raise FileExistsError('Choose a new token path')
    config = json.loads(client.read_text())
    if 'installed' not in config:
        raise ValueError('Use a desktop OAuth client')
    flow = InstalledAppFlow.from_client_config(config, SCOPES, autogenerate_code_verifier=True)
    if login_port is not None and not 1 <= login_port <= 65535:
        raise ValueError('Invalid login port')
    if login_port is not None:
        creds = forwarded_login(flow, login_port)
    else:
        creds = flow.run_local_server(port=0, prompt='select_account consent', access_type='offline',
                                      timeout_seconds=300, authorization_prompt_message=None)
    if not creds.refresh_token or not creds.has_scopes(SCOPES):
        raise ValueError('Missing offline access or Sheets permission')
    # Keep the destination binding alongside the refresh credential. Never replace an existing file.
    payload = dict(spreadsheet=sheet_id, gid=gid, credentials=json.loads(creds.to_json()))
    with os.fdopen(os.open(token, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'w') as stream:
        json.dump(payload, stream)


def user_credentials(token, sheet_id, gid):
    from google.oauth2.credentials import Credentials
    info = token.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError('Use a private token file owned by the current user (chmod 600)')
    payload = json.loads(token.read_text())
    if (payload['spreadsheet'], payload['gid']) != (sheet_id, gid):
        raise ValueError('The authorized spreadsheet or tab does not match')
    return Credentials.from_authorized_user_info(payload['credentials'], scopes=SCOPES)


class Sheet:
    def __init__(self, sheet_id, gid, key=None, token=None):
        from google.auth.transport.requests import AuthorizedSession
        if token is not None:
            creds = user_credentials(token, sheet_id, gid)
        else:
            from google.oauth2.service_account import Credentials
            creds = Credentials.from_service_account_file(key, scopes=SCOPES)
        self.client = AuthorizedSession(creds)
        self.url = 'https://sheets.googleapis.com/v4/spreadsheets/' + sheet_id
        self.gid = gid

    def post(self, method, body):
        response = self.client.post(self.url + ':' + method, json=body, timeout=15)
        response.raise_for_status()
        return response.json()

    def sync(self, values, apply):
        data = self.post('getByDataFilter', {
            'dataFilters': [{'gridRange': {'sheetId': self.gid, 'endColumnIndex': 8}}],
            'includeGridData': True})
        sheet, = data['sheets']
        grid, = sheet['data']
        row, changes = plan(grid['rowData'], values, self.gid)
        if apply and changes:
            self.post('batchUpdate', {'requests': changes})
        print('apply' if apply else 'preview', 'run', values[1], 'row', row,
              'cells', len(changes), flush=True)


def scan(directory, first, seen, sheet, apply):
    for path in sorted(directory.glob('run*.yaml')):
        match = re.fullmatch(r'run([0-9]{6,})\.yaml', path.name)
        if not match or int(match[1]) < first:
            continue
        stat = path.stat()
        version = (stat.st_ino, stat.st_mtime_ns)
        if seen.get(path) == version:
            continue
        values = fields(yaml.safe_load(path.read_text()))
        if values[1] != int(match[1]):
            raise ValueError('Run number mismatch')
        sheet.sync(values, apply)
        seen[path] = version


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('runlist', type=Path, nargs='?')
    parser.add_argument('--first', type=int)
    parser.add_argument('--spreadsheet', required=True)
    parser.add_argument('--gid', type=int, default=0)
    auth = parser.add_mutually_exclusive_group(required=True)
    auth.add_argument('--key', type=Path, help='Service account key')
    auth.add_argument('--token', type=Path, help='Private user token bound to this spreadsheet and tab')
    parser.add_argument('--login', type=Path, metavar='CLIENT_JSON', help='Authorize a new token and exit')
    parser.add_argument('--login-port', type=int, help='Use a forwarded localhost port and print the login URL')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--watch', action='store_true')
    args = parser.parse_args()
    if not re.fullmatch(r'[a-zA-Z0-9_-]+', args.spreadsheet) or args.gid < 0:
        parser.error('Invalid spreadsheet ID or tab')
    if args.login_port is not None and not args.login:
        parser.error('--login-port requires --login')
    if args.login:
        if not args.token or args.apply or args.watch or args.runlist or args.first is not None:
            parser.error('Login needs --token and no run or write options')
        login(args.login, args.token, args.spreadsheet, args.gid, args.login_port)
        print('Authorization saved. No sheet data sent.')
        return
    if not args.runlist or not args.runlist.is_dir() or args.first is None or args.first < 0:
        parser.error('Check the runlist directory and first run')
    sheet = Sheet(args.spreadsheet, args.gid, args.key, args.token)
    seen = {}
    with open(args.key or args.token, 'rb') as lock:
        if args.apply:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        while True:
            try:
                scan(args.runlist, args.first, seen, sheet, args.apply)
                delay = 5
            except Exception as exc:
                if not args.watch:
                    raise
                print('Sync failed:', type(exc).__name__, 'retry in 60 s', file=sys.stderr)
                delay = 60
            if not args.watch:
                return
            time.sleep(delay)


if __name__ == '__main__':
    main()
