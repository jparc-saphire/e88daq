"""Mirror selected run-list fields to a dedicated Google Sheets copy, outside the DAQ."""
import argparse
from datetime import datetime, timedelta, timezone
import fcntl
from pathlib import Path
import re
import sys
import time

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


class Sheet:
    def __init__(self, sheet_id, gid, key):
        from google.auth.transport.requests import AuthorizedSession
        from google.oauth2.service_account import Credentials
        if not re.fullmatch(r'[a-zA-Z0-9_-]+', sheet_id):
            raise ValueError('Invalid spreadsheet ID')
        creds = Credentials.from_service_account_file(
            key, scopes=['https://www.googleapis.com/auth/spreadsheets'])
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
    parser.add_argument('runlist', type=Path)
    parser.add_argument('--first', type=int, required=True)
    parser.add_argument('--spreadsheet', required=True)
    parser.add_argument('--gid', type=int, default=0)
    parser.add_argument('--key', required=True)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--watch', action='store_true')
    args = parser.parse_args()
    if not args.runlist.is_dir() or args.first < 0:
        parser.error('Check the runlist directory and first run')
    sheet = Sheet(args.spreadsheet, args.gid, args.key)
    seen = {}
    with open(args.key, 'rb') as lock:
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
