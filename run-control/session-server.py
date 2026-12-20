#!/usr/bin/env python3
"""Small web page that starts a browser-controlled DAQ session (daqctl.py run --webctl).

Serve it on the loopback address behind the same password-protected proxy as daq-webctl.
The page shows whether a session is running, the result of the last one, and a form to
start a new one with an explicit run number. Before starting it checks that no session or
other board-touching process is running and that the run file does not exist yet.

Configuration (a bash file, see config/session.env.example):
  SESSION_COMMAND   command run through bash; {run_number} and {out} are substituted. When the page asks for
                    no data file, {no_file} becomes --no-file. Filter only uses --filter-only-qa. Missing flags are appended.
  SESSION_OUT_BASE  directory for one evidence directory per session
  SESSION_DATA_DIR  directory of runXXXXXX.dat files
  SESSION_WEBCTL    host:port where the session's daq-webctl listens
  SESSION_PREPARE_COMMAND  (optional) command run through bash by the Prepare boards button; {out} is substituted.
                    Usually daqctl.py prepare, which initializes only the boards that are not READY
  SESSION_RECONFIG_COMMAND (optional) command run through bash by the Reconfigure all AMANEQ boards button; {out} is
                    substituted. Usually daqctl.py reconfig, which reloads every AMANEQ FPGA from flash and then prepares

For the controller page of the running session (nestdaq/webctl/daq-webctl.html, served under the same proxy):
  GET  recording.json         whether the session writes run files, and the run file the FileSink writes now (name, bytes,
                              seconds since data last arrived), read from the FileSink log of the session. The run file
                              itself is not looked at: on a network file system a stat of a file being written makes the
                              client write it out, and the FileSink's next write then waits for the server
  GET  run-settings.json      settings of the side-output filter for the next RUN, and the latest settings set from the
                              page in any session ("latest", from run-settings.jsonl of the session directories)
  POST run-settings           kind (sc, sc-mrpc, sc-mrpc-pairs, e16-sc, b2tt-sc, b2tt-sc-qa, b2tt-sc-win, trigger, prescale, off) and prescale (N) for the next RUN
  GET  run-comment.json       the run comment (run_info:run_comment in the session Redis), and the latest comment set
                              from the page in any session ("latest", from run-comments.jsonl)
  GET  run-comments.json      the comments set from the page in all session directories, newest first
                              ({comments: [{time, comment, session, run}], truncated})
  POST run-comment            set the run comment; the FileSink writes it into the header and trailer of the run file
                              at the next RUN, and the run hook records it in hooks.jsonl
"""
import argparse
import html
import json
import os
import re
import secrets
import shlex
import socket
import stat
import subprocess
import threading
import time
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'nestdaq/lib'))
import auto_reconfig  # noqa: E402
from auto_reconfig import private_directory  # noqa: E402
import redis_lite  # noqa: E402
from e16_status import e16_snapshot  # noqa: E402
import run_settings  # noqa: E402

from run_comments import COMMENT_KEY, clean_comment, latest_entry, session_environment  # noqa: E402
BOARD_JOBS = {'prepare': 'SESSION_PREPARE_COMMAND', 'reconfig': 'SESSION_RECONFIG_COMMAND'}
JOB_TEXT = {'prepare': 'preparing the boards', 'reconfig': 'reconfiguring the AMANEQ boards'}
COMMENT_HISTORY_LIMIT = 500
FILESINK_OPENED = re.compile(r'new file opened : (\S+)')
FILESINK_RATE = re.compile(r'^\[(\d\d):(\d\d):(\d\d)\]\[[A-Z]+\]\s+in\[0\]: in: \d+ \(([0-9.eE+-]+) MB\)')
FILESINK_CLOSED = re.compile(r'file: (\S+), n = \d+, compressed = \d+, raw = (\d+)')


class FileSinkProgress:
    """Follows a FileSink log: the file it opened last, the bytes it received since (the sum of its once-a-second
    'in[0]: in: N (X MB)' lines, MB = 1e6 bytes, or the exact size it reports when it closes the file), and when data
    last arrived. Reads only what was appended since the last call."""

    def __init__(self, path):
        self.path = Path(path)
        self.offset = 0
        self.file = None          # path of the file opened last
        self.mb = 0.0             # MB received since it was opened
        self.closed_bytes = None  # exact size when the FileSink closed it
        self.last_data = None     # unix time of the last second with data

    @staticmethod
    def _unix(hh, mm, ss, now):
        """The log has the time of day only: the latest such time not after now (plus a minute of clock slack)."""
        t = time.localtime(now)
        day = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, int(hh), int(mm), int(ss), 0, 0, -1))
        return day - 86400 if day > now + 60 else day

    def update(self, now=None):
        now = time.time() if now is None else now
        try:
            with open(self.path, 'rb') as f:
                f.seek(self.offset)
                chunk = f.read()
        except OSError:
            return self
        end = chunk.rfind(b'\n') + 1  # a line still being written is read next time
        self.offset += end
        for line in chunk[:end].decode(errors='replace').splitlines():
            if m := FILESINK_RATE.match(line):
                mb = float(m.group(4))
                if self.file and self.closed_bytes is None and mb > 0:
                    self.mb += mb
                    self.last_data = self._unix(*m.group(1, 2, 3), now)
            elif m := FILESINK_OPENED.search(line):
                self.file, self.mb, self.closed_bytes, self.last_data = m.group(1), 0.0, None, None
            elif (m := FILESINK_CLOSED.search(line)) and m.group(1) == self.file:
                self.closed_bytes = int(m.group(2))
        return self


def comment_history(base, limit=COMMENT_HISTORY_LIMIT):
    """Every comment set from the page (run-comments.jsonl of the session directories), newest first."""
    entries = []
    for path in Path(base).glob('*/run-comments.jsonl'):
        session = path.parent.name
        found = re.search(r'-run(\d+)$', session)
        try:
            lines = path.read_text().splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict) and isinstance(entry.get('comment'), str) \
                    and isinstance(entry.get('time'), (int, float)):
                entries.append({'time': entry['time'], 'comment': entry['comment'], 'session': session,
                                'run': int(found.group(1)) if found else None})
    entries.sort(key=lambda e: e['time'], reverse=True)
    return {'comments': entries[:limit], 'truncated': len(entries) > limit}


BUSY = re.compile(r'(daqctl\.py|run-timeframe-chain\.py|run-board-chain\.sh|run-separate-stf\.py|AmQStrTdcSampler|'
                  r'/write_register|/set_hbfstate|/initialize|/reconfig_fpga|/reconfig_mzn|daq-webctl)(\s|$)')


def load_config(path):
    out = subprocess.run(['bash', '-c', 'set -a; . "$1"; env -0', 'bash', str(path)], capture_output=True, check=True)
    env = dict(x.split('=', 1) for x in out.stdout.decode().split('\0') if '=' in x)
    for key in ('SESSION_COMMAND', 'SESSION_OUT_BASE', 'SESSION_DATA_DIR', 'SESSION_WEBCTL'):
        if not env.get(key):
            raise SystemExit(f'{key} missing in {path}')
    return env


def busy_processes(own=()):
    found = []
    for pid in os.listdir('/proc'):
        if not pid.isdigit() or int(pid) in own:
            continue
        try:
            cmd = Path(f'/proc/{pid}/cmdline').read_bytes().replace(b'\0', b' ').decode(errors='replace')
        except OSError:
            continue
        if BUSY.search(cmd) and 'session-server.py' not in cmd:
            found.append(f'{pid}: {cmd[:160]}')
    return found


def listening(hostport):
    host, port = hostport.rsplit(':', 1)
    try:
        with socket.create_connection((host, int(port)), timeout=0.5):
            return True
    except OSError:
        return False


def recording_mode(form):
    if 'save_main' in form:
        if form['save_main'] != ['1'] or form.get('recording') != ['filter'] or 'no_file' in form:
            raise ValueError('select file recording before enabling the main file')
        return 'main'
    if 'recording' not in form:
        return 'none' if form.get('no_file') == ['1'] else 'filter'
    modes = form['recording']
    if 'no_file' in form or len(modes) != 1 or modes[0] not in ('main', 'filter', 'none'):
        raise ValueError('select one recording mode')
    return modes[0]


def session_command(template, run_number, out, no_file=False, filter_settings=None, filter_only=False):
    """{run_number}, {out}, {no_file} and {filter_settings} are filled in. Without the placeholders, the mode flag and
    --initial-filter-settings (the filter settings of the previous session, 'KIND:N') are appended."""
    command = template.replace('{run_number}', str(run_number)).replace('{out}', shlex.quote(str(out)))
    if filter_only:
        no_file = True
    mode = '--filter-only-qa' if filter_only else '--no-file' if no_file else ''
    flags = {'{no_file}': mode,
             '{filter_settings}': f'--initial-filter-settings {shlex.quote(filter_settings)}' if filter_settings and not no_file else ''}
    for placeholder, flag in flags.items():
        if placeholder in command:
            command = command.replace(placeholder, flag)
        elif flag:
            command += ' ' + flag
    return command


class AutoSync:
    """One polling controller per session server. Never replay a missed edge."""

    def __init__(self, path, env=None):
        self.env = env or {}
        self.path = path
        self.lock = threading.Lock()
        self.owner = None
        self.until = 0

    def poll(self, token):
        source = self.env.get('E16_SOURCE', 'file')
        redis = source == 'redis'
        if source not in ('file', 'redis', 'export') or (redis and self.path):
            return {'error': 'Select one E16 source'}
        if not redis and not self.path:
            return {'error': 'No E16 source configured'}
        if not re.fullmatch('[0-9a-f]{32}', token):
            return {'error': 'Invalid client'}
        with self.lock:
            now = time.monotonic()
            if now < self.until and token != self.owner:
                return {'error': 'Another controller is following E16'}
            try:
                if redis:
                    data = e16_snapshot(self.env)
                else:
                    def open_snapshot(path, flags):
                        return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)

                    with open(self.path, 'rb', opener=open_snapshot) as stream:
                        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                            raise ValueError
                        raw = stream.read(4097)
                        age = time.time() - os.fstat(stream.fileno()).st_mtime
                    if len(raw) > 4096 or not 0 <= age <= 3:
                        raise ValueError
                    data = json.loads(raw)
                state, run = data['state'], data['run']
                if source == 'export':
                    stamp = data['updated_ns']
                    if type(stamp) is not int or not 0 <= time.time_ns() - stamp <= 3_000_000_000:
                        raise ValueError
                    start = data['start']
                    if start is not None and not isinstance(start, str):
                        raise ValueError
                    if state == 'RUNNING' and not start:
                        raise ValueError
                if state not in ('RUNNING', 'STOPPED') or type(run) is not int or not 0 <= run < 2**53:
                    raise ValueError
            except (OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError, redis_lite.RedisError):
                return {'error': 'Missing, stale or invalid E16 status'}
            fresh = now >= self.until
            # Keep the generation across short gaps only for the same controller.
            # A takeover or server restart must invalidate even a lost response.
            if token != self.owner:
                self.generation = secrets.token_hex(16)
            self.owner, self.until = token, now + 5
            return {'state': state, 'run': run, 'fresh': fresh, 'generation': self.generation,
                    'start': data.get('start') if source != 'file' else None}


class SyncMode:
    """Shared intent and private command ownership for one DAQ session."""

    def __init__(self, reader):
        self.reader = reader
        self.lock = threading.Lock()
        self.reset()

    def reset(self, armed=False, reconfig=False, resume=False, note=''):
        with self.lock:
            self.pending = armed
            self.preference = self.reconfig = armed and reconfig
            self.resume = armed and resume
            self.devices = ''
            self.token = None
            self.version = secrets.token_hex(16)
            self.seen = 0
            self.note = note

    def _status(self):
        return dict(version=self.version, enabled=self.pending or self.token is not None,
                    pending=self.pending, devices=self.devices, preference=self.preference, reconfig=self.reconfig, resume=self.resume,
                    waiting=self.token is not None and time.monotonic() - self.seen >= 5,
                    note=self.note)

    def status(self):
        with self.lock:
            return self._status()

    def change(self, enable, version, token):
        with self.lock:
            # Compare and set: a delayed click or unload must not change a newer owner.
            if version != self.version or (not self.pending and enable == (self.token is not None)):
                return {'mode': self._status(), 'changed': False}
            if enable and not re.fullmatch('[0-9a-f]{32}', token):
                raise ValueError('Invalid controller')
            self.pending = False
            self.reconfig = enable and self.preference
            if not enable:
                self.resume = False
            self.token = token if enable else None
            self.version = secrets.token_hex(16)
            self.seen = time.monotonic()
            self.note = 'Checking E16...' if enable else ''
            return {'mode': self._status(), 'changed': True}

    def poll(self, token, version, note):
        with self.lock:
            if not token or token != self.token or version != self.version:
                return {'disarmed': True, 'mode': self._status()}
            self.seen = time.monotonic()
            self.note = note[:300]
        # Do not hold the mode lock across a slow status read. A remote
        # disarm during the read invalidates the response before dispatch.
        sample = self.reader.poll(token)
        with self.lock:
            if version != self.version:
                return {'disarmed': True, 'mode': self._status()}
            return sample


class Sessions:
    def __init__(self, env, config_path):
        self.env, self.config_path = env, config_path
        self.sync = SyncMode(AutoSync(env.get('E16_STATUS_FILE'), env))
        self.base = Path(env['SESSION_OUT_BASE'])
        self.data = Path(env['SESSION_DATA_DIR'])
        self.base.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.recovery = None
        url = env.get('SESSION_ANALYZER_URL')
        self.monitor = auto_reconfig.LiveMonitor(url, env.get('SESSION_B2TT_STALL_SECONDS', 30)) if url else None
        self.armed_at = 0
        self.last_attempt = 0
        self.proc = None
        self.current = self.base / 'current.json'
        self.prepare_file = self.base / 'prepare.json'
        self.job_files = {'prepare': self.prepare_file, 'reconfig': self.base / 'reconfig.json'}
        self.recording_lock = threading.Lock()
        self.filter_logs = {}
        self.recording_log = None     # FileSinkProgress of the running session's FileSink log

    def state(self):
        # Readers can backfill ended/report. Serialize that entire operation
        # with the process watcher so stale snapshots cannot lose returncode.
        with self.lock:
            return self._state_locked()

    def _state_locked(self):
        info = json.loads(self.current.read_text()) if self.current.exists() else {}
        alive = bool(info.get('pid')) and info.get('ended') is None and Path(f"/proc/{info['pid']}").exists()
        if info and not alive and info.get('ended') is None:
            info['ended'] = time.time()  # ended while the server was not watching
            self.current.write_text(json.dumps(info))
        if info.get('ended') is not None and 'report' not in info:
            report = Path(info['out']) / 'report.json'
            if report.exists():
                r = json.loads(report.read_text())
                info['report'] = {k: r.get(k) for k in ('result', 'error', 'root_hbf_post', 'run_number', 'data_file', 'runs_started', 'note', 'no_file')}
                self.current.write_text(json.dumps(info))
        info['running'] = alive
        info['controller_up'] = alive and listening(self.env['SESSION_WEBCTL'])
        return info

    def job_command(self, kind):
        return self.env.get(BOARD_JOBS[kind], '')

    def prepare_command(self):
        return self.job_command('prepare')

    def reconfig_command(self):
        return self.job_command('reconfig')

    def job_state(self, kind):
        with self.lock:
            return self._job_state_locked(kind)

    def _job_state_locked(self, kind):
        """The last run of a board job (prepare or reconfig): running, result, and the boards that are not READY."""
        path = self.job_files[kind]
        info = json.loads(path.read_text()) if path.exists() else {}
        alive = bool(info.get('pid')) and info.get('ended') is None and Path(f"/proc/{info['pid']}").exists()
        if info and not alive and info.get('ended') is None:
            info['ended'] = time.time()
            path.write_text(json.dumps(info))
        if info.get('ended') is not None and 'report' not in info:
            report = Path(info['out']) / 'report.json'
            if report.exists():
                r = json.loads(report.read_text())
                boards = r.get('boards') or {}
                info['report'] = {'result': r.get('result'), 'error': r.get('error'),
                                  'not_ready': [name for name, b in boards.items() if not b.get('ready')],
                                  'boards': len(boards)}
                if kind == 'reconfig':
                    if r.get('board_lock_timeout'):
                        info['report']['board_lock_timeout'] = True
                    info['report']['requests'] = len((r.get('reconfig') or {}).get('requests') or [])
                    info['report']['stuck'] = (r.get('reconfig') or {}).get('stuck') or []
                path.write_text(json.dumps(info))
        if alive and kind == 'reconfig' and info.get('auto_notice'):
            info['waiting_for_lock'] = (Path(info['out']) / 'waiting-for-board-lock').is_file()
        info['running'] = alive
        return info

    def prepare_state(self):
        return self.job_state('prepare')

    def reconfig_state(self):
        return self.job_state('reconfig')

    def expire_recovery(self):
        with self.lock:
            if self.recovery and time.monotonic() > self.recovery.deadline:
                self.fail_recovery(self.recovery.timeout_message())

    def fail_recovery(self, reason):
        plan, self.recovery = self.recovery, None
        self.sync.reset(note=f'Off / {reason}. Check E88 manually.')
        if plan:
            self.record_phase(plan, reason)

    def record_phase(self, plan, reason):
        try:
            self.log_recovery(reason, plan.state['out'], plan)
        except OSError as exc:
            print(f'Cannot log recovery phase: {exc}', file=sys.stderr, flush=True)

    def start_recovery_worker(self, plan):
        threading.Thread(target=self.recovery_worker, args=(plan,), daemon=True).start()

    def recovery_worker(self, plan):
        # Never follow a replacement plan or reissue a command after cancellation.
        while True:
            time.sleep(0.5)
            with self.lock:
                if self.recovery is not plan:
                    return
                self.expire_recovery()
                if self.recovery is not plan:
                    return
                if not plan.handoff:
                    continue
                try:
                    if self.step_recovery(plan) == 'restarting':
                        return
                except Exception as exc:
                    self.fail_recovery('Auto reconfig failed: ' + str(exc))
                    return

    def step_recovery(self, plan):
        previous = plan.waiting
        phase = plan.step(self)
        if phase == 'restarting':
            plan.waiting = 'new controller and E16 confirmation'
        if plan.waiting != previous:
            self.record_phase(plan, phase)
        return phase

    def job_running(self):
        """The board job that is running now, or None."""
        return next((kind for kind in BOARD_JOBS if self.job_state(kind).get('running')), None)

    def run_job(self, kind, automatic=False):
        with self.lock:
            if not automatic:
                self.expire_recovery()
            if self.recovery and not automatic:
                raise ValueError('Auto reconfig in progress')
            if not self.job_command(kind):
                raise ValueError(f'{BOARD_JOBS[kind]} is not set')
            if self.state().get('running'):
                raise ValueError('a session is running; end it first')
            running = self.job_running()
            if running:
                raise ValueError(f'the boards are busy ({JOB_TEXT[running]}); wait until it finishes')
            busy = busy_processes()
            if busy:
                raise ValueError('other DAQ or board processes are running: ' + '; '.join(busy))
            out = self.base / time.strftime(f'%Y%m%d-%H%M%S-{kind}')
            command = self.job_command(kind).replace('{out}', shlex.quote(str(out)))
            log = open(self.base / f'{out.name}.log', 'w')
            proc = subprocess.Popen(['bash', '-c', command], cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                                    start_new_session=True, env={**os.environ, **self.env,
                                        'E88_AUTO_RECONFIG': '1' if automatic and kind == 'reconfig' else '0'})
            info = {'pid': proc.pid, 'out': str(out), 'log': log.name, 'command': command, 'started': time.time(),
                    'ended': None}
            if automatic and kind == 'reconfig' and self.recovery:
                self.last_attempt = time.monotonic()
                info['auto_notice'] = f"{time.time_ns()}-{self.recovery.run}-{self.recovery.source}"
                self.queue_notice(info, 'started')
            self.job_files[kind].write_text(json.dumps(info))
            threading.Thread(target=self._watch, args=(proc, log, self.job_files[kind]), daemon=True).start()
            with open(self.base / 'sessions.jsonl', 'a') as f:
                f.write(json.dumps({'action': kind, 'out': str(out), 'started': info['started'],
                                    'command': command}) + '\n')
        return proc

    def prepare(self):
        return self.run_job('prepare')

    def reconfig(self):
        return self.run_job('reconfig')

    def used_run_numbers(self):
        """Run numbers that were actually run, whether or not a data file was written.

        Sources: run files (runNNNNNN.dat), run list entries (runlist/runNNNNNN.yaml, written at every RUN, also
        without a data file), and the post-run records of the session directories (hooks.jsonl). A session that
        was started but never pressed RUN uses no number.
        """
        used = set()
        for path, pattern in ((self.data, r'run(\d{6})\.dat'), (self.data / 'runlist', r'run(\d{6})\.yaml')):
            try:
                names = os.listdir(path)
            except OSError:
                continue
            used.update(int(m.group(1)) for name in names if (m := re.fullmatch(pattern, name)))
        for path in self.base.glob('*/timeframe/hooks.jsonl'):
            try:
                lines = path.read_text(errors='replace').splitlines()
            except OSError:
                continue
            for line in lines:
                if '"post-run"' not in line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                number = entry.get('run_number') if isinstance(entry, dict) and entry.get('event') == 'post-run' else None
                if isinstance(number, int) and not isinstance(number, bool) and number > 0:
                    used.add(number)
        return used

    def next_run_number(self):
        """The run number to propose when a session starts: the latest used run number plus one."""
        return max(self.used_run_numbers(), default=0) + 1

    def page_state(self):
        """What the session page polls: a signature that changes when the page itself must be redrawn (a session or
        a prepare starts, becomes ready, or ends), and the run number to propose now."""
        self.expire_recovery()
        s, p, r = self.state(), self.prepare_state(), self.reconfig_state()
        signature = json.dumps([bool(s.get('running')), bool(s.get('controller_up')), s.get('pid'), s.get('ended'),
                                bool(p.get('running')), p.get('pid'), p.get('ended'),
                                bool(r.get('running')), r.get('pid'), r.get('ended'),
                                getattr(self.recovery, 'waiting', None), self.sync.status()['version']])
        return {'signature': signature, 'next_run_number': self.next_run_number()}

    def previous_filter_settings(self):
        """The filter settings last set from the page in any session, as 'KIND:N', or None when none was set (or the
        record is not valid): the settings a new session starts with."""
        latest = latest_entry(self.base, 'run-settings.jsonl')
        if not latest:
            return None
        try:
            kind, prescale = run_settings.parse_initial(f"{latest.get('kind')}:{latest.get('prescale')}")
        except ValueError:
            return None
        return f'{kind}:{prescale}'

    def start(self, run_number, no_file=False, proposed=None, filter_only=False,
              auto_sync=False, auto_reconfig=False, recovering=False):
        if auto_reconfig and not (auto_sync and self.reconfig_command() and
                                  (self.monitor or private_directory(self.env.get('SESSION_ALARM_DIR')))):
            raise ValueError('Auto reconfig needs Auto sync, alarm source and reconfiguration command')
        if filter_only:
            no_file = True
        with self.lock:
            if not recovering:
                self.expire_recovery()
            if self.recovery and not recovering:
                raise ValueError('Auto reconfig in progress')
            if proposed is not None and run_number == proposed and self.next_run_number() != proposed:
                raise ValueError(f'run {proposed} was proposed but the latest used run number changed (now propose '
                                 f'{self.next_run_number()}); check the run number and start again')
            if self.state().get('running'):
                raise ValueError('a session is already running')
            running = self.job_running()
            if running:
                raise ValueError(f'the boards are busy ({JOB_TEXT[running]}); wait until it finishes')
            if not 0 < run_number <= 999999:
                raise ValueError('run number must be 1..999999')
            if (self.data / f'run{run_number:06d}.dat').exists():
                raise ValueError(f'run{run_number:06d}.dat already exists')
            if listening(self.env['SESSION_WEBCTL']):
                raise ValueError(f"{self.env['SESSION_WEBCTL']} is already in use")
            busy = busy_processes()
            if busy:
                raise ValueError('other DAQ or board processes are running: ' + '; '.join(busy))
            out = self.base / time.strftime(f'%Y%m%d-%H%M%S-run{run_number:06d}')
            settings = None if no_file else self.previous_filter_settings()
            command = session_command(self.env['SESSION_COMMAND'], run_number, out, no_file, settings, filter_only)
            log = open(self.base / f'{out.name}.log', 'w')
            self.proc = subprocess.Popen(['bash', '-c', command], cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                                         start_new_session=True,
                                         env=session_environment(self.env, self.base, recovering))
            self.sync.reset(auto_sync, auto_reconfig, recovering)
            if recovering:
                self.sync.devices = self.recovery.devices
            self.armed_at = time.time()
            self.recovery = None
            info = {'pid': self.proc.pid, 'run_number': run_number, 'out': str(out), 'log': log.name,
                    'command': command, 'started': time.time(), 'ended': None, 'no_file': no_file,
                    'auto_sync': auto_sync, 'auto_reconfig': auto_reconfig,
                    'filter_only': filter_only, 'filter_settings': 'b2tt-sc-qa:100' if filter_only else settings}
            self.current.write_text(json.dumps(info))
            threading.Thread(target=self._watch, args=(self.proc, log, self.current), daemon=True).start()
            with open(self.base / 'sessions.jsonl', 'a') as f:
                f.write(json.dumps({k: info[k] for k in ('run_number', 'out', 'started', 'command', 'no_file', 'filter_only')}) + '\n')

    @staticmethod
    def end_id(state):
        if not state.get('running') or not state.get('out'):
            return None
        try:
            value = (Path(state['out']) / 'timeframe' / 'force-end.id').read_text()
        except OSError:
            return None
        return value if re.fullmatch('[0-9a-f]{32}', value) else None

    def advance_recovery(self, token, version, run, end_ready, sample, devices, stop_step=''):
        with self.lock:
            if not token or self.sync.token != token or self.sync.version != version:
                return {'disarmed': True, 'mode': self.sync.status()}
            if not self.sync.reconfig:
                return sample
            try:
                if not self.recovery:
                    # Only the owner sends a run for a fresh, settled RUNNING summary.
                    if (not re.fullmatch('[0-9]{1,6}', run) or 'error' in sample
                            or sample.get('state') != 'RUNNING'):
                        if self.monitor:
                            self.monitor.pause()
                        return sample
                    state = self.state()
                    end_id = self.end_id(state)
                    live = None
                    if self.monitor:
                        try:
                            last = auto_reconfig.hooks(state['out'])[-1] if end_id else {}
                        except (OSError, ValueError, IndexError, KeyError):
                            last = {}
                        if (not isinstance(last, dict) or last.get('event') != 'post-run'
                                or last.get('status') != 'OK' or last.get('run_number') != int(run)):
                            self.monitor.pause()
                            return sample
                        live = self.monitor.poll((version, end_id, run, last.get('time')), self.lock)
                    if not end_id:
                        return sample
                    source = auto_reconfig.alarm(self.env.get('SESSION_ALARM_DIR'), state, int(run),
                                                  self.armed_at, time.time(), live)
                    if not source:
                        return sample
                    if self.last_attempt and time.monotonic() - self.last_attempt < 600:
                        raise ValueError('Repeated alarm within ten minutes. Check boards manually')
                    if not devices or len(devices) > 4096:
                        raise ValueError('Missing device summary')
                    self.recovery = auto_reconfig.Recovery(state, int(run), source, end_id)
                    self.recovery.devices = devices
                    if self.monitor:
                        self.monitor.pause()
                    self.log_recovery(source + ' alarm', state['out'])
                    self.record_phase(self.recovery, 'stop')
                    self.start_recovery_worker(self.recovery)
                    end_ready = False
                plan = self.recovery
                plan.last_poll = time.monotonic()
                if not plan.handoff and stop_step in ('0', '1', '2', '3'):
                    waiting = ('STOP', 'STOP completion before RESET TASK',
                               'RESET TASK completion before RESET DEVICE',
                               'RESET DEVICE completion before END')[int(stop_step)]
                    if waiting != plan.waiting:
                        plan.waiting = waiting
                        self.record_phase(plan, 'stop')
                if end_ready and not plan.handoff:
                    if self.end_id(self.state()) != plan.end_id:
                        raise ValueError('Session ended before END authorization')
                    plan.handoff = True
                phase = self.step_recovery(plan)
                return {'recovery': phase, 'source': plan.source, 'run': plan.run,
                        'end_authorized': plan.handoff, 'reload_key': plan.reload_key}
            except (ValueError, OSError, KeyError, TypeError, RuntimeError) as exc:
                self.fail_recovery('Auto reconfig failed: ' + str(exc))
                return {'disarmed': True, 'mode': self.sync.status(), 'error': str(exc)}

    def log_recovery(self, reason, out, plan=None):
        event = dict(action='auto-reconfig', reason=reason, out=out, time=time.time())
        if plan:
            event.update(action='auto-reconfig-phase', run=plan.run, source=plan.source,
                         waiting=plan.waiting, end_authorized=plan.handoff,
                         last_poll_age_s=round(time.monotonic() - plan.last_poll, 2))
        with (self.base / 'sessions.jsonl').open('a') as log:
            log.write(json.dumps(event) + '\n')

    def resume_stop(self, end_id, version, key, token):
        """Exchange the previous owner's single-use key without restarting the deadline."""
        with self.lock:
            self.expire_recovery()
            plan = self.recovery
            if (not plan or plan.handoff or plan.end_id != end_id or not key
                    or not re.fullmatch('[0-9a-f]{32}', key) or not secrets.compare_digest(key, plan.reload_key)
                    or not re.fullmatch('[0-9a-f]{32}', token)):
                raise ValueError('Recovery changed')
            with self.sync.lock:
                if version != self.sync.version or not self.sync.token or not self.sync.reconfig:
                    raise ValueError('Controller changed')
                self.sync.token = token
                self.sync.version = secrets.token_hex(16)
                self.sync.seen = time.monotonic()
                plan.reload_key = secrets.token_hex(16)
                mode = self.sync._status()
            self.record_phase(plan, 'controller reloaded')
            return {'mode': mode, 'changed': True, 'devices': plan.devices, 'reload_key': plan.reload_key}

    def change_sync(self, end_id, enable, version, token):
        with self.lock:
            state = self.state()
            if self.recovery and not enable and end_id == self.recovery.end_id:
                result = self.sync.change(False, version, token)
                if result['changed']:
                    self.record_phase(self.recovery, 'cancelled')
                    self.recovery = None
                return result
            if not end_id or end_id != self.end_id(state):
                raise ValueError('Session changed. Reload the controller.')
            if (Path(state['out']) / 'timeframe' / f'force-end-{end_id}.request').exists():
                raise ValueError('Session ending')
            result = self.sync.change(enable, version, token)
            if not enable and result['changed'] and self.monitor:
                self.monitor.pause()
            if enable and result['changed']:
                self.armed_at = time.time()
            return result

    def force_end(self, candidate):
        with self.lock:
            state = self.state()
            if not candidate or candidate != self.end_id(state):
                raise ValueError('Session changed or unavailable. Reload the controller.')
            # The owning launcher checks only its own request, even after a restart.
            request = Path(state['out']) / 'timeframe' / f'force-end-{candidate}.request'
            request.touch(exist_ok=False)
            if self.recovery:
                self.record_phase(self.recovery, 'force end')
            self.recovery = None
            self.sync.reset()

    def recording(self):
        """Whether the running session writes run files, and the run file its FileSink writes now.

        Taken from the FileSink log of the session (<out>/timeframe/FileSink.log, on the local disk), never from the
        run file: a stat of the file being written on a network file system makes the client write it out, and the
        FileSink's next write then waits for the server (seconds when the server is busy), which stops the data flow."""
        with self.lock:
            s = self.state()
            info = {'session_running': bool(s.get('running')), 'no_file': bool(s.get('no_file'))}
            self.expire_recovery()
            plan = self.recovery
            end_id = plan.end_id if plan else self.end_id(s)
            if plan:
                info['recovering'] = plan.source
                info['recovery_wait'] = plan.waiting
            if end_id:
                info['end_id'] = end_id
                info['sync'] = self.sync.status()
                if self.monitor and info['sync']['reconfig']:
                    info['sync']['monitor'] = self.monitor.note
                info['controller_up'] = s.get('controller_up', False)
                info['ending'] = (Path(s['out']) / 'timeframe' / f'force-end-{end_id}.request').is_file()
        if s.get('filter_only'):
            info['filter_only'] = True
            if info['session_running']:
                # Use only the local log files. Do not stat the data files during a run.
                directory = Path(s['out']) / 'timeframe'
                with self.recording_lock:
                    paths = [directory / f'FilterSink{i}.log' for i in range(1, 11)]
                    self.filter_logs = {p: self.filter_logs.get(p) or FileSinkProgress(p) for p in paths}
                    sinks = [log.update() for log in self.filter_logs.values()]
                    runs = [re.fullmatch(r'run(\d{6})_.+\.dat', Path(log.file).name) if log.file else None for log in sinks]
                    ids = {int(m.group(1)) for m in runs if m}
                    now = time.time()
                    active = sum(log.closed_bytes is None and log.last_data is not None and now - log.last_data <= 10
                                 for log in sinks)
                    info.update(workers=len(sinks), active=active, opened=sum(bool(m) for m in runs),
                                mixed=len(ids) > 1, run_number=next(iter(ids)) if len(ids) == 1 else None,
                                bytes=sum(log.closed_bytes if log.closed_bytes is not None else round(log.mb * 1e6)
                                          for log in sinks) if len(ids) == 1 else None)
            return info
        if not info['session_running'] or info['no_file']:
            return info
        path = Path(s.get('out') or '.') / 'timeframe' / 'FileSink.log'
        with self.recording_lock:
            if self.recording_log is None or self.recording_log.path != path:
                self.recording_log = FileSinkProgress(path)
            p = self.recording_log.update()
            info['exists'] = p.file is not None
            if p.file is not None:
                name = Path(p.file).name
                m = re.fullmatch(r'run(\d{6})\.dat', name)
                info.update(file=name, run_number=int(m.group(1)) if m else None, closed=p.closed_bytes is not None,
                            bytes=p.closed_bytes if p.closed_bytes is not None else int(round(p.mb * 1e6)),
                            seconds_since_write=None if p.last_data is None else max(0.0, time.time() - p.last_data))
        return info

    def settings_path(self):
        s = self.state()
        if not s.get('running') or not s.get('out'):
            return None
        path = Path(s['out']) / 'timeframe' / 'run-settings.txt'
        return path if path.exists() else None

    def get_settings(self):
        path = self.settings_path()
        if path is None:
            s = self.state()
            if not s.get('running'):
                reason = 'no session is running'
            elif s.get('filter_only'):
                reason = 'waiting for filter settings'
            elif s.get('no_file'):
                reason = 'the side-output filters do not run in a session that writes no run files'
            else:
                reason = 'this session runs no side-output filter (it starts with --sc-filter-prescale or --prescale-filter)'
            return {'available': False, 'reason': reason}
        latest = latest_entry(self.base, 'run-settings.jsonl')
        latest = {k: latest[k] for k in ('time', 'kind', 'prescale') if k in latest} if latest else None
        try:
            info = {'available': True, **run_settings.read(path), 'latest': latest}
            if self.state().get('filter_only'):
                info['filter_only'] = True
            return info
        except (OSError, ValueError) as exc:
            return {'available': True, 'error': str(exc), 'latest': latest}

    def set_settings(self, kind, prescale):
        with self.lock:
            path = self.settings_path()
            if path is None:
                raise ValueError('no running session with a side-output filter')
            if self.state().get('filter_only') and kind == 'off':
                raise ValueError('Filter only requires an active filter. Start a new session to disable recording.')
            run_settings.write(path, kind, prescale)
            with open(Path(self.state()['out']) / 'run-settings.jsonl', 'a') as f:
                f.write(json.dumps({'time': time.time(), 'kind': kind, 'prescale': prescale}) + '\n')
        return self.get_settings()

    def redis_port(self):
        s = self.state()
        if not s.get('running') or not s.get('out'):
            return None
        try:
            return redis_lite.chain_port(Path(s['out']) / 'timeframe')
        except (OSError, redis_lite.RedisError):
            return None  # the chain has not started its Redis yet

    def get_comment(self):
        port = self.redis_port()
        if port is None:
            return {'available': False, 'reason': 'no session with a running DAQ chain'}
        try:
            value = redis_lite.command(port, 'GET', COMMENT_KEY)
        except (OSError, redis_lite.RedisError) as exc:
            return {'available': False, 'reason': f'session Redis not reachable: {exc}'}
        latest = latest_entry(self.base, 'run-comments.jsonl')
        latest = {k: latest[k] for k in ('time', 'comment') if k in latest} if latest else None
        return {'available': True, 'comment': value.decode(errors='replace') if value is not None else '', 'latest': latest}

    def set_comment(self, text):
        text = clean_comment(text)
        with self.lock:
            port = self.redis_port()
            if port is None:
                raise ValueError('no session with a running DAQ chain')
            reply = redis_lite.command(port, 'SET', COMMENT_KEY, text.encode())
            if reply != 'OK':
                raise ValueError(f'unexpected reply from the session Redis: {reply!r}')
            with open(Path(self.state()['out']) / 'run-comments.jsonl', 'a') as f:
                f.write(json.dumps({'time': time.time(), 'comment': text}) + '\n')
        return self.get_comment()

    def queue_notice(self, info, phase):
        # The private directory is shared with a single Discord publisher.
        # An empty file carries only structured metadata, never webhook content.
        directory = self.env.get('SESSION_ALARM_DIR')
        if not directory:
            return
        try:
            if not private_directory(directory):
                raise OSError('private alarm directory unavailable')
            order = 0 if phase == 'started' else 1
            name = f"auto-{info['auto_notice']}-{order}-{phase}.notice"
            (Path(directory) / name).touch(mode=0o600, exist_ok=False)
        except OSError as exc:
            print(f'Cannot queue auto reconfig notice: {exc}', file=sys.stderr, flush=True)

    def _watch(self, proc, log, path):
        proc.wait()
        log.close()
        with self.lock:
            info = json.loads(path.read_text())
            if info.get('pid') == proc.pid:
                if path == self.current and not self.recovery:
                    self.sync.reset()
                info.update(ended=time.time(), returncode=proc.returncode)
                path.write_text(json.dumps(info))
                if path == self.job_files['reconfig'] and info.get('auto_notice'):
                    job = self.reconfig_state()
                    if job.get('pid') == proc.pid and auto_reconfig.board_job_ready(job):
                        self.queue_notice(info, 'ready')


PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
{refresh}<title>E88 DAQ session</title>
<style>
body{{font-family:system-ui,sans-serif;margin:2rem auto;max-width:44rem;padding:0 1rem;color:#1a1a1a;background:#fff}}
h1{{font-size:1.4rem}} .box{{border:1px solid #ccc;border-radius:6px;padding:1rem;margin:1rem 0}}
.ok{{color:#176c2b}} .bad{{color:#a11}} .muted{{color:#666;font-size:.9rem}} code{{font-size:.85rem}}
fieldset{{margin:1rem 0;border:1px solid #ccd7e2;border-radius:6px;padding:.5rem}}
legend{{font-weight:600}} .mode{{display:block;padding:.65rem;border-radius:4px;cursor:pointer}}
.mode:has(:checked){{background:#e8f2ff;outline:1px solid #3269a8}}
.mode span{{display:block;margin:.25rem 0 0 1.65rem}}
.mode label{{cursor:pointer}} .save-main{{margin-left:1rem;font-size:.88rem;white-space:nowrap}}
.mode:has(#save-main:checked) .filter-note,.mode:not(:has(#save-main:checked)) .main-note{{display:none}}
input[type=number]{{width:8rem;font-size:1rem}} button{{font-size:1rem;padding:.3rem 1rem}}
</style></head><body>
<h1>E88 DAQ session</h1>
{body}
<p class="muted">A session reads every board in the setup file, enables the Receiver output, and hands RUN/STOP to the
controller page. The root HBF is switched on after RUN and off before STOP and when the session ends.
Press END PROCESS in the controller to finish a session.</p>
</body></html>"""


SCRIPT = '''<script>
(function () {
  var signature = __SIGNATURE__, edited = false;
  var input = document.getElementById('run_number'), proposed = document.getElementById('proposed');
  var hint = document.getElementById('run-hint');
  if (input) input.addEventListener('input', function () { edited = true; });
  var main = document.getElementById('save-main');
  if (main) {
    var files = document.getElementById('record-files');
    function updateMode() {
      if (!files.checked) main.checked = false;
      main.disabled = !files.checked;
      document.getElementById('file-label').textContent = main.checked ? 'Main file' : 'Filter only';
    }
    document.getElementById('recording-mode').addEventListener('change', updateMode);
    updateMode();
  }
  var sync = document.getElementById('start-sync'), recovery = document.getElementById('start-reconfig');
  if (sync && recovery) {
    function updateRecovery() {
      if (!sync.checked) recovery.checked = false;
      recovery.disabled = !sync.checked || recovery.dataset.available !== 'yes';
    }
    sync.addEventListener('change', updateRecovery);
    updateRecovery();
  }
  function tick() {
    fetch('page-state.json', {cache: 'no-store'}).then(function (r) { return r.ok ? r.json() : null; }).then(function (j) {
      if (!j) return;
      if (j.signature !== signature) { location.reload(); return; }
      if (!input) return;
      if (!edited) { input.value = j.next_run_number; proposed.value = j.next_run_number; hint.textContent = ''; }
      else if (String(j.next_run_number) !== input.value) hint.textContent = 'Latest proposal: ' + j.next_run_number;
      else hint.textContent = '';
    }).catch(function () {});  // keep the page as it is while the server cannot be reached
  }
  setInterval(tick, 3000);
})();
</script>'''


def with_script(sessions, page):
    signature = json.dumps(sessions.page_state()['signature'])
    return page.replace('</body>', SCRIPT.replace('__SIGNATURE__', signature) + '\n</body>')


def render(sessions, message=''):
    return with_script(sessions, render_page(sessions, message))


def render_page(sessions, message=''):
    s = sessions.state()
    esc = html.escape
    parts = []
    if message:
        parts.append(f'<div class="box bad">{esc(message)}</div>')
    refresh = ''
    mode = sessions.sync.status()
    if not mode['enabled'] and mode['note']:
        parts.append(f'<div class="box bad">{esc(mode["note"])}</div>')
    plan = sessions.recovery
    if plan:
        parts.append(f'''<form class="box" method="post" action="cancel-recovery">
Auto reconfig ({esc(plan.source)}, run {plan.run}) waiting for {esc(plan.waiting)}.
<input type="hidden" name="end_id" value="{esc(plan.end_id)}">
<input type="hidden" name="version" value="{esc(mode['version'])}">
<button type="submit">Turn off Auto sync and cancel remaining steps</button>
A board job already started will finish.</form>''')
    if s.get('running'):
        if s['controller_up']:
            nofile = (' <b>Filter only. No main file.</b>' if s.get('filter_only') else
                      ' <b>No data file is written.</b>' if s.get('no_file') else '')
            parts.append(f'<div class="box ok">Session running (run {s["run_number"]}).{nofile} '
                         f'<a href="../daq-webctl.html">Open the controller</a></div>')
        else:
            refresh = '<meta http-equiv="refresh" content="2">'
            parts.append(f'<div class="box">Starting session for run {s["run_number"]}: checking the boards and '
                         f'starting the devices…</div>')
    else:
        last = ''
        if s.get('report'):
            r = s['report']
            cls = 'bad' if r.get('result') in ('FAIL_STOP', 'NO_DATA', 'FILTER_INCOMPLETE') else 'ok'
            last = (f'<div class="box"><b>Last session</b> (run {s.get("run_number")}): '
                    f'<span class="{cls}">{esc(str(r.get("result")))}</span>'
                    f'{"<br>" + esc(str(r.get("error"))) if r.get("error") else ""}'
                    f'{"<br>" + esc(str(r.get("note"))) if r.get("note") else ""}'
                    f'{"<br>RUN pressed: " + esc(str(r.get("runs_started"))) if r.get("runs_started") is not None else ""}'
                    f'<br>Root HBF after the session: {esc(str(r.get("root_hbf_post")))}'
                    f'<br><span class="muted">{esc(s.get("out", ""))}</span></div>')
        elif s.get('ended'):
            last = f'<div class="box bad">The last session (run {s.get("run_number")}) ended without a report; see {esc(s.get("log", ""))}.</div>'
        parts.append('<div class="box">No session is running.</div>' + last)
        p = sessions.prepare_state()
        if p.get('running'):
            refresh = '<meta http-equiv="refresh" content="2">'
            parts.append('<div class="box">Preparing the boards (initializing the HR-TDC boards that are not READY)…</div>')
            return PAGE.format(refresh=refresh, body='\n'.join(parts))
        rc = sessions.reconfig_state()
        if rc.get('running'):
            refresh = '<meta http-equiv="refresh" content="2">'
            parts.append('<div class="box">Reconfiguring the AMANEQ boards (root first, then the other boards, then '
                         'preparing the HR-TDC boards); this takes a few minutes…</div>')
            return PAGE.format(refresh=refresh, body='\n'.join(parts))
        if sessions.prepare_command():
            done = ''
            if p.get('report'):
                r = p['report']
                cls = 'ok' if r.get('result') == 'READY' else 'bad'
                when = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(p.get('started', 0)))
                done = (f'<br>Last prepare ({esc(when)}): <span class="{cls}">{esc(str(r.get("result")))}</span>'
                        f'{"<br>" + esc(str(r.get("error"))) if r.get("error") else ""}'
                        f'{"<br>Not READY: " + esc(", ".join(r["not_ready"])) if r.get("not_ready") else ""}'
                        f'<br><span class="muted">{esc(p.get("out", ""))}</span>')
            elif p.get('ended'):
                done = f'<br><span class="bad">The last prepare ended without a report; see {esc(p.get("log", ""))}.</span>'
            parts.append(f'''<form class="box" method="post" action="prepare">
<button type="submit">Prepare boards</button>
<span class="muted">Initializes the HR-TDC boards that are not READY (needed after a power cycle or when a session
says "prepare required"). Boards that are READY are not touched.</span>{done}</form>''')
        proposed = sessions.next_run_number()
        previous = sessions.previous_filter_settings()
        if previous:
            kind, _, factor = previous.partition(':')
            off = ' <b class="bad">The filter is off: no side-output file is written.</b>' if kind == 'off' else ''
            settings_note = (f'<span class="muted main-note">Keep all frames. Previous filter settings: '
                             f'<code>{esc(kind)}</code>, prescale <code>{esc(factor)}</code>. Change them in the controller.{off}</span>')
        else:
            settings_note = '<span class="muted main-note">Keep every time frame. The filter starts as given by the session command.</span>'
        available = bool(sessions.reconfig_command() and (sessions.monitor or private_directory(sessions.env.get('SESSION_ALARM_DIR'))))
        parts.append(f'''<form class="box" method="post" action="start">
<label>Run number <input type="number" id="run_number" name="run_number" min="1" max="999999" required value="{proposed}"></label>
<input type="hidden" id="proposed" name="proposed" value="{proposed}"> <span id="run-hint" class="muted"></span>
<fieldset id="recording-mode"><legend>Recording mode</legend>
<div class="mode">
<label><input type="radio" id="record-files" name="recording" value="filter" autocomplete="off" checked> <b id="file-label">Filter only</b></label>
<label class="save-main"><input type="checkbox" id="save-main" name="save_main" value="1" autocomplete="off"> Save main file</label>
<span class="muted filter-note">B2TT-E16 and SC-OR + unbias 1/100 &middot; 10 workers &middot; timing records</span>
<span class="bad filter-note">No main file. Rejected hits cannot be recovered.</span>
{settings_note}
</div>
<label class="mode"><input type="radio" name="recording" value="none" autocomplete="off"> <b>Do not write data files</b>
<span class="muted">Monitoring only. No main file or filter output.</span></label>
</fieldset>
<fieldset><legend>Automation</legend>
<label><input type="checkbox" id="start-sync" name="auto_sync" value="1" autocomplete="off"> Auto sync mode (E16)</label>
<div style="margin-left:1.5em"><label><input type="checkbox" id="start-reconfig" name="auto_reconfig" value="1"
 data-available="{'yes' if available else 'no'}" autocomplete="off" disabled> Auto reconfig (AMANEQ)</label>
<div class="muted">{'SEU or B2TT stall: stop, reconfigure all AMANEQ boards and resume with E16. Keep the controller open.' if available else 'Alarm input or reconfiguration command not configured.'}</div></div>
</fieldset>
<button type="submit">Start session</button></form>''')
        if sessions.reconfig_command():
            # Not part of the normal start: below the session form, so it is not pressed on the way.
            parts.append(render_reconfig(sessions.reconfig_state(), esc))
    return PAGE.format(refresh=refresh, body='\n'.join(parts))


RECONFIG_CONFIRM = ('Reconfigure every AMANEQ board? The root is reloaded first, so every link drops for a moment; '
                    'then the other boards are reloaded and the HR-TDC boards prepared. This takes a few minutes.')


def render_reconfig(r, esc):
    """The Reconfigure all AMANEQ boards form and the result of the last reconfiguration."""
    done = ''
    if r.get('report'):
        rep = r['report']
        cls = 'ok' if rep.get('result') == 'READY' else 'bad'
        when = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(r.get('started', 0)))
        done = (f'<br>Last reconfiguration ({esc(when)}): <span class="{cls}">{esc(str(rep.get("result")))}</span>'
                f'{"<br>" + esc(str(rep.get("error"))) if rep.get("error") else ""}'
                f'{"<br>Not READY: " + esc(", ".join(rep["not_ready"])) if rep.get("not_ready") else ""}'
                f'{"<br><b>Power cycle needed: " + esc(", ".join(rep["stuck"])) + "</b>" if rep.get("stuck") else ""}'
                f'<br><span class="muted">{esc(r.get("out", ""))}</span>')
    elif r.get('ended'):
        done = f'<br><span class="bad">The last reconfiguration ended without a report; see {esc(r.get("log", ""))}.</span>'
    return f'''<form class="box" method="post" action="reconfig" onsubmit="return confirm({esc(json.dumps(RECONFIG_CONFIRM))})">
<button type="submit">Reconfigure all AMANEQ boards</button>
<span class="muted">Reloads the firmware of every AMANEQ board from flash: the root first (every link drops for a moment),
then the Receiver, the other boards and the HR-TDC boards (the base; this resets the logic of its mezzanines), and
prepares the HR-TDC boards. Use it when the data of an HR-TDC mezzanine is shifted by whole heartbeat frames. A board that reports a bus
error needs a power cycle.</span>{done}</form>'''


class Handler(BaseHTTPRequestHandler):
    sessions = None

    def send(self, code, body, ctype='text/html; charset=utf-8', headers=()):
        data = body.encode()
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(data)))
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        if path in ('/', ''):
            self.send(200, render(self.sessions))
        elif path == '/status.json':
            self.send(200, json.dumps(self.sessions.state()), 'application/json')
        elif path == '/page-state.json':
            self.send(200, json.dumps(self.sessions.page_state()), 'application/json')
        elif path == '/prepare.json':
            self.send(200, json.dumps(self.sessions.prepare_state()), 'application/json')
        elif path == '/reconfig.json':
            self.send(200, json.dumps(self.sessions.reconfig_state()), 'application/json')
        elif path == '/recording.json':
            self.send(200, json.dumps(self.sessions.recording()), 'application/json')
        elif path == '/run-settings.json':
            self.send(200, json.dumps(self.sessions.get_settings()), 'application/json')
        elif path == '/run-comments.json':
            self.send(200, json.dumps(comment_history(self.sessions.base)), 'application/json')
        elif path == '/run-comment.json':
            self.send(200, json.dumps(self.sessions.get_comment()), 'application/json')
        else:
            self.send(404, 'not found', 'text/plain')

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        if path not in ('/start', '/prepare', '/reconfig', '/run-settings', '/run-comment', '/auto-sync', '/force-end', '/cancel-recovery'):
            return self.send(404, 'not found', 'text/plain')
        # Only accept requests from these pages (same host), not from other sites.
        origin = self.headers.get('Origin') or self.headers.get('Referer') or ''
        host = self.headers.get('X-Forwarded-Host') or self.headers.get('Host') or ''
        if urllib.parse.urlsplit(origin).netloc != host:
            if path in ('/run-settings', '/run-comment', '/auto-sync', '/force-end', '/cancel-recovery'):
                return self.send(403, json.dumps({'error': 'the request did not come from this page'}), 'application/json')
            return self.send(403, render(self.sessions, 'Refused: the request did not come from this page.'))
        if path in ('/prepare', '/reconfig'):
            try:
                self.sessions.run_job(path[1:])
            except (ValueError, OSError) as exc:
                what = 'Not prepared' if path == '/prepare' else 'Not reconfigured'
                return self.send(409, render(self.sessions, f'{what}: {exc}'))
            return self.send(303, '', headers=[('Location', './')])
        length = int(self.headers.get('Content-Length') or 0)
        form = urllib.parse.parse_qs(self.rfile.read(min(length, 4096)).decode(), keep_blank_values=True)
        if path == '/cancel-recovery':
            with self.sessions.lock:
                plan = self.sessions.recovery
                if not plan or plan.end_id != form.get('end_id', [''])[0]:
                    return self.send(409, 'Recovery changed. Reload.', 'text/plain')
                result = self.sessions.change_sync(plan.end_id, False, form.get('version', [''])[0], '')
            if not result['changed']:
                return self.send(409, 'Recovery changed. Reload.', 'text/plain')
            return self.send(303, '', headers=[('Location', './')])
        if path == '/force-end':
            if not host or self.headers.get('X-Confirm-Force-End') != 'yes':
                return self.send(403, json.dumps({'error': 'Confirmation required'}), 'application/json')
            try:
                self.sessions.force_end(form.get('end_id', [''])[0])
            except FileExistsError:
                pass  # A second click for this session is harmless.
            except (OSError, ValueError) as exc:
                return self.send(409, json.dumps({'error': str(exc)}), 'application/json')
            return self.send(202, json.dumps({'ending': True}), 'application/json')
        if path == '/auto-sync':
            started = time.monotonic()
            action = form.get('action', ['poll'])[0]
            token = form.get('token', [''])[0]
            version = form.get('version', [''])[0]
            if action == 'resume-stop':
                try:
                    result = self.sessions.resume_stop(form.get('end_id', [''])[0], version,
                                                       form.get('reload_key', [''])[0], token)
                except ValueError as exc:
                    return self.send(409, json.dumps({'error': str(exc)}), 'application/json')
                return self.send(200, json.dumps(result), 'application/json')
            if action in ('on', 'off'):
                try:
                    result = self.sessions.change_sync(form.get('end_id', [''])[0], action == 'on',
                                                       version, token)
                except (ValueError, OSError) as exc:
                    return self.send(409, json.dumps({'error': str(exc)}), 'application/json')
                return self.send(200, json.dumps(result), 'application/json')
            result = self.sessions.sync.poll(token, version, form.get('note', [''])[0])
            if action == 'track' and not result.get('disarmed'):
                result = self.sessions.advance_recovery(token, version, form.get('run', [''])[0],
                                                        form.get('end_ready', [''])[0] == '1', result,
                                                        form.get('devices', [''])[0], form.get('stop_step', [''])[0])
            elapsed_ms = (time.monotonic() - started) * 1000
            if elapsed_ms >= 500:
                poll_id = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get('poll', [''])[0]
                self.log_message('Slow E16 status poll %.0f ms poll=%s', elapsed_ms,
                                 poll_id if re.fullmatch('[0-9]{1,16}', poll_id) else '-')
            return self.send(200, json.dumps(result), 'application/json',
                             headers=[('Server-Timing', f'e16;dur={elapsed_ms:.1f}')])
        if path == '/run-comment':
            try:
                result = self.sessions.set_comment(form.get('comment', [''])[0])
            except (ValueError, OSError, redis_lite.RedisError) as exc:
                return self.send(409, json.dumps({'error': str(exc)}), 'application/json')
            return self.send(200, json.dumps(result), 'application/json')
        if path == '/run-settings':
            try:
                kind = form.get('kind', [''])[0]
                prescale = int(form.get('prescale', [''])[0])
                result = self.sessions.set_settings(kind, prescale)
            except (ValueError, OSError) as exc:
                return self.send(409, json.dumps({'error': str(exc)}), 'application/json')
            return self.send(200, json.dumps(result), 'application/json')
        try:
            run_number = int(form.get('run_number', [''])[0])
            proposed = form.get('proposed', [''])[0]
            mode = recording_mode(form)
            self.sessions.start(run_number, mode != 'main', int(proposed) if proposed.isdigit() else None,
                                filter_only=mode == 'filter', auto_sync=form.get('auto_sync') == ['1'],
                                auto_reconfig=form.get('auto_reconfig') == ['1'])
        except (ValueError, OSError) as exc:
            return self.send(409, render(self.sessions, f'Not started: {exc}'))
        self.send(303, '', headers=[('Location', './')])

    def log_message(self, fmt, *args):
        print('%s - %s' % (self.address_string(), fmt % args), flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--listen', default='127.0.0.1:18079')
    p.add_argument('--config', type=Path, default=ROOT / 'config/local/session.env')
    a = p.parse_args()
    Handler.sessions = Sessions(load_config(a.config), a.config)
    host, port = a.listen.rsplit(':', 1)
    ThreadingHTTPServer((host, int(port)), Handler).serve_forever()


if __name__ == '__main__':
    main()
