"""Notify one Discord channel from the same run list as the Sheets workers."""
import argparse
from datetime import datetime, timedelta, timezone
import fcntl
import getpass
import http.client
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import time
from urllib.parse import urlsplit
import warnings

import yaml

from run_sheet import fields


def webhook_path(url):
    parsed = urlsplit(url)
    if (parsed.scheme != 'https' or parsed.netloc != 'discord.com' or parsed.query or parsed.fragment
            or not re.fullmatch(r'/api(?:/v[0-9]+)?/webhooks/[0-9]+/[a-zA-Z0-9_.-]+', parsed.path)):
        raise ValueError('Expected a Discord webhook URL')
    return parsed.path


def configure(path):
    if not sys.stdin.isatty():
        raise ValueError('Use a private interactive terminal')
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        url = getpass.getpass('Discord webhook URL (hidden): ').strip()
    webhook_path(url)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as stream:
        stream.write(url + '\n')
    print('Webhook saved. No message sent.')


def read_webhook(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError('Use a private webhook file owned by this user')
    return webhook_path(path.read_text().strip())


class RateLimit(Exception):
    pass


def post(path, payload, receipt=None):
    # No redirects, URL logging or automatic retries of POST.
    conn = http.client.HTTPSConnection('discord.com', timeout=12)
    try:
        if receipt is not None and not re.fullmatch('[0-9]+', receipt):
            raise ValueError('Invalid Discord receipt')
        method, target = ('POST', '?wait=true') if receipt is None else ('PATCH', '/messages/' + receipt)
        conn.request(method, path + target, json.dumps(payload),
                     {'Content-Type': 'application/json', 'User-Agent': 'E88RunStatus/1.0'})
        response = conn.getresponse()
        body = response.read(65536)
        if response.status == 429:
            delay = response.getheader('Retry-After') or json.loads(body)['retry_after']
            raise RateLimit(max(1, math.ceil(float(delay))))
        if response.status != 200:
            raise RuntimeError('HTTP', response.status)
        return json.loads(body)['id']
    finally:
        conn.close()


def data_size(record, directory=None):
    """Sum only completed filter .dat outputs, without reading their contents."""
    settings = record.get('daq', {}).get('side_filter')
    if not isinstance(settings, dict) or settings.get('kind_at_start') == 'off':
        return 'Not recorded'
    suffix = settings.get('suffix')
    if not isinstance(suffix, str) or not re.fullmatch('[a-z0-9-]+', suffix):
        return 'Unknown'
    if directory is None or record['record']['status'] != 'COMPLETE':
        return 'Pending'
    now = time.time()
    age = now - datetime.fromisoformat(record['run']['stop_time']).timestamp()
    # The filter writes its summary before FileSink finishes the trailer.
    if age < 2:
        return 'Pending'
    waiting = 'Pending' if age < 300 else 'Incomplete'
    stem = f"run{record['run']['run_number']:06d}_{suffix}"
    workers = settings.get('workers')
    # Existing run lists omit the count. The filter-only QA preset uses ten.
    if (workers is None and suffix == 'b2tt-sc-qa'
            and record.get('file', {}).get('locator') == 'none (--no-file)'):
        workers = 10
    if workers is not None and (type(workers) is not int or not 1 <= workers <= 16):
        return 'Unknown'
    root = directory.parent
    if workers is None:
        # Other legacy sessions can use a single sink or numbered workers.
        try:
            indices = [i for i in range(1, 17)
                       if any((root / f'{stem}-w{i}.{ext}').exists() for ext in ('summary.json', 'dat'))]
        except OSError:
            return waiting
        workers = max(indices, default=1)
        if indices and workers == 1:
            return waiting
    stems = [stem] if workers == 1 else [f'{stem}-w{i}' for i in range(1, workers + 1)]
    size = 0
    for name in stems:
        try:
            summary = (root / (name + '.summary.json')).lstat()
            meta = (root / (name + '.dat')).lstat()
        except OSError:
            return waiting
        if not stat.S_ISREG(summary.st_mode) or not stat.S_ISREG(meta.st_mode):
            return 'Unknown'
        if summary.st_size == 0 or now - meta.st_mtime < 2:
            return waiting
        size += meta.st_size
    for unit, divisor in (('TB', 10**12), ('GB', 10**9), ('MB', 10**6), ('kB', 1000)):
        if size >= divisor:
            return f'{size / divisor:.2f} {unit}'
    return f'{size} B'


def filter_label(record):
    """Use the run snapshot, even if the operator has since changed the filter."""
    settings = record.get('daq', {}).get('side_filter')
    if not isinstance(settings, dict):
        return 'Unknown'
    kind = settings.get('kind_at_start')
    if kind == 'off':
        return 'Off'
    names = {'b2tt-sc-qa': 'B2TT-E16 and SC-OR', 'b2tt-sc-win': 'B2TT-E16 and SC-OR, time windows', 'b2tt-sc': 'B2TT-E16 and SC',
             'sc': 'SC', 'sc-mrpc': 'SC and MRPC', 'sc-mrpc-pairs': 'SC and MRPC pairs',
             'e16-sc': 'E16 and SC', 'trigger': 'E88 trigger', 'prescale': 'Prescale only'}
    if not isinstance(kind, str) or kind not in names:
        return 'Unknown'
    factor = str(settings.get('prescale_at_start'))
    if not re.fullmatch(r'[1-9][0-9]{0,8}|1000000000', factor):
        return names[kind] + ' (prescale unknown)'
    sample = f'unbias 1/{factor}'
    return sample if kind == 'prescale' else names[kind] + ' + ' + sample


def message(record, event, comments=False, size=None):
    values = fields(record)
    run = record['run']
    stopped = event == 'STOP'
    reason = run.get('stop_reason')
    if reason not in ('normal', 'manual', 'error'):
        reason = 'unknown'
    color = 0x2BA471 if not stopped else (0x4285D4 if reason == 'normal' else 0xD76528)
    items = []

    def add(label, text, inline=True):
        items.append({'name': label, 'value': str(text), 'inline': inline})

    add('E16 run', values.get(2, 'Unknown'))
    add('Start (JST)', values[3])
    if stopped:
        add('Stop (JST)', values[4])
        duration = run.get('duration_s')
        if duration is None:
            duration = (datetime.fromisoformat(run['stop_time']) - datetime.fromisoformat(run['start_time'])).total_seconds()
        if type(duration) in (int, float) and math.isfinite(duration) and duration >= 0:
            minutes, seconds = divmod(round(duration), 60)
            hours, minutes = divmod(minutes, 60)
            add('Elapsed', f'{hours:02d}:{minutes:02d}:{seconds:02d}')
        else:
            add('Elapsed', 'Unknown')
        add('Stop reason', reason)
        add('Data size (filtered)', size if size is not None else data_size(record))
    add('Filter', filter_label(record), False)
    if comments:
        comment = values.get(6, '').strip() or '—'
        add('DAQ comment', comment if len(comment) <= 1024 else comment[:1023] + '…', False)
    embed = {'title': f'E88 run {values[1]}  •  {event}', 'color': color, 'fields': items}
    return {'embeds': [embed], 'allowed_mentions': {'parse': []}}


def scan(directory, first, seen, db, send, comments):
    for path in sorted(directory.glob('run*.yaml')):
        match = re.fullmatch(r'run([0-9]{6,})\.yaml', path.name)
        if not match or int(match[1]) < first:
            continue
        info = path.stat()
        version = (info.st_ino, info.st_mtime_ns)
        if seen.get(path) == version:
            continue
        record = yaml.safe_load(path.read_text())
        number = fields(record)[1]
        if number != int(match[1]):
            raise ValueError('Run number mismatch')
        events = ['START', 'STOP'] if record['record']['status'] == 'COMPLETE' else ['START']
        for event in events:
            key = (number, event)
            if db.execute('SELECT 1 FROM sent WHERE run=? AND event=?', key).fetchone():
                continue
            size = data_size(record, directory) if event == 'STOP' else None
            payload = message(record, event, comments, size)
            receipt = send(payload)
            if not receipt:
                raise ValueError('Missing confirmation')
            with db:
                db.execute('INSERT INTO sent VALUES (?, ?, ?)', (*key, receipt))
                if size == 'Pending' and receipt != 'preview':
                    db.execute('INSERT INTO pending_size VALUES (?)', (number,))
            print('run', number, event, 'confirmed' if receipt != 'preview' else 'preview', flush=True)
        seen[path] = version


def update_sizes(directory, db, path, comments):
    # Process edits after new notifications. Only edit messages posted as pending.
    pending = db.execute("SELECT run, receipt FROM pending_size JOIN sent USING(run) WHERE event='STOP'").fetchall()
    for number, receipt in pending:
        entry = directory / f'run{number:06d}.yaml'
        try:
            record = yaml.safe_load(entry.read_text())
            if fields(record)[1] != number or record['record']['status'] != 'COMPLETE':
                continue
            size = data_size(record, directory)
            if size == 'Pending':
                continue
            if post(path, message(record, 'STOP', comments, size), receipt) != receipt:
                raise ValueError('Unexpected edit receipt')
        except RuntimeError as exc:
            if exc.args != ('HTTP', 404):
                raise
            print('run', number, 'STOP no longer available', file=sys.stderr)
        except FileNotFoundError:
            continue
        with db:
            db.execute('DELETE FROM pending_size WHERE run=?', (number,))


def relay_notices(directory, send):
    """Deliver in job order. Keep pending files across outages and restarts."""
    for path in sorted(directory.glob('auto-*.notice')):
        match = re.fullmatch(r'auto-([0-9]{19})-([0-9]{1,6})-(seu|b2tt)-(0-started|1-ready)\.notice', path.name)
        if not match:
            continue
        stamp, run, source, phase = match.groups()
        reason = 'SEU uncorrectable' if source == 'seu' else 'B2TT histogram stalled'
        status = ('started' if phase == '0-started'
                  else 'completed successfully — all boards READY')
        start = datetime.fromtimestamp(int(stamp) / 1e9, timezone(timedelta(hours=9))).strftime('%Y-%m-%d %H:%M:%S JST')
        message = (f'**AMANEQ Auto reconfigure {status}**\n'
                   f'E88 run {int(run):06d} | {reason} | Started {start}')
        if not send({'content': message, 'allowed_mentions': {'parse': []}}):
            return
        path.unlink()


def run(args):
    if args.configure:
        configure(args.configure)
        return
    if not args.runlist or not args.runlist.is_dir() or args.first is None or args.first < 1:
        raise ValueError('Specify a run list and first run')
    if args.apply:
        if not args.webhook or not args.state:
            raise ValueError('Live notification requires a webhook and state file')
        path = read_webhook(args.webhook)

        def send(payload):
            return post(path, payload)
    else:
        def send(payload):
            print(json.dumps(payload, ensure_ascii=False))
            return 'preview'

    seen = {}
    db = sqlite3.connect(args.state if args.apply else ':memory:')
    try:
        db.execute('CREATE TABLE IF NOT EXISTS sent(run INTEGER, event TEXT, receipt TEXT, PRIMARY KEY(run,event))')
        db.execute('CREATE TABLE IF NOT EXISTS pending_size(run INTEGER PRIMARY KEY)')
        while True:
            try:
                scan(args.runlist, args.first, seen, db, send, args.comments)
                if args.apply:
                    update_sizes(args.runlist, db, path, args.comments)
                    if args.alarm_dir:
                        relay_notices(args.alarm_dir, send)
                delay = 5
            except Exception as exc:
                if not args.watch:
                    raise
                delay = exc.args[0] if isinstance(exc, RateLimit) else 60
                status = exc.args[1] if isinstance(exc, RuntimeError) and exc.args[:1] == ('HTTP',) else ''
                print('Delivery failed', type(exc).__name__, status, 'retry in', delay, 's', file=sys.stderr)
            if not args.watch:
                return
            time.sleep(delay)
    finally:
        db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('runlist', type=Path, nargs='?')
    parser.add_argument('--first', type=int)
    parser.add_argument('--configure', type=Path, help='Save a new webhook file interactively and exit')
    parser.add_argument('--webhook', type=Path, help='Private file containing the Discord webhook URL')
    parser.add_argument('--state', type=Path, help='Local delivery ledger')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--alarm-dir', type=Path,
                        help='Forward automatic reconfiguration notices to the run channel with --apply')
    parser.add_argument('--watch', action='store_true')
    parser.add_argument('--comments', action='store_true', help='Include DAQ comments in messages')
    args = parser.parse_args()
    try:
        if args.apply and args.state and not args.configure:
            with open(str(args.state) + '.lock', 'a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                run(args)
        else:
            run(args)
    except Exception as exc:
        # Exceptions can contain the webhook token or a full run record.
        sys.exit('Discord setup or delivery failed: ' + type(exc).__name__)


if __name__ == '__main__':
    os.umask(0o077)
    main()
