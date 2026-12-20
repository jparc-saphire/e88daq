"""Run-scoped AMANEQ recovery. No commands or executable paths come from an alarm."""
import json
import math
import urllib.request
import os
from pathlib import Path
import secrets
import stat
import tempfile
import time

SOURCES = ('seu', 'b2tt')


def publish(directory, source, observed, *, since=None):
    """Publish once at the rising edge, never on reminders or test posts."""
    if source not in SOURCES:
        raise ValueError('unknown alarm')
    with tempfile.NamedTemporaryFile(mode='w', dir=directory, delete=False) as f:
        json.dump({'source': source, 'observed': observed, 'since': observed if since is None else since},
                  f, allow_nan=False)
    os.replace(f.name, Path(directory) / (source + '.json'))


def hooks(out):
    path = Path(out) / 'timeframe' / 'hooks.jsonl'
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def private_directory(directory):
    if not directory:
        return False
    try:
        meta = Path(directory).lstat()
        return stat.S_ISDIR(meta.st_mode) and meta.st_uid == os.geteuid() and not meta.st_mode & 0o022
    except OSError:
        return False


def alarm(directory, state, run, since, now, live=None):
    if live and since < live[1] <= now and now - live[1] <= 10:
        history = hooks(state['out'])
        if not history:
            return None
        last = history[-1]
        if (last['event'] == 'post-run' and last['status'] == 'OK'
                and last['run_number'] == run and last['time'] <= live[0] <= live[1]):
            return 'b2tt'
    if not private_directory(directory):
        return None
    for source in SOURCES:
        try:
            path = Path(directory) / (source + '.json')
            meta = path.lstat()
            if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.geteuid()
                    or meta.st_mode & 0o022 or meta.st_size > 1024):
                continue
            event = json.loads(path.read_text())
            stamp = event['observed']
            if (event['source'] != source or type(stamp) not in (int, float)
                    or not (since < stamp <= now and now - stamp <= 30)):
                continue
            last = hooks(state['out'])[-1]
            if (last['event'] == 'post-run' and last['status'] == 'OK' and
                    last['run_number'] == run and last['time'] <= event.get('since', stamp) <= stamp):
                return source
        except (OSError, ValueError, TypeError, KeyError, IndexError):
            continue
    return None


def board_job_ready(job):
    report = job.get('report') or {}
    return (job.get('returncode') == 0 and report.get('result') == 'READY'
            and bool(report.get('boards')) and bool(report.get('requests'))
            and not (report.get('stuck') or report.get('not_ready') or report.get('error')))


class Recovery:
    """The controller authorizes END before the server takes over under the session lock."""

    def __init__(self, state, run, source, end_id):
        self.state = state
        self.run = run
        self.source = source
        self.end_id = end_id
        self.reload_key = secrets.token_hex(16)
        self.deadline = time.monotonic() + 180
        self.job = None
        self.handoff = False
        self.last_poll = time.monotonic()
        self.waiting = 'controller STOP, resets and END authorization'

    def timeout_message(self):
        age = max(0, int(time.monotonic() - self.last_poll))
        return f'Auto reconfig timed out waiting for {self.waiting} (run {self.run}, last owner poll {age}s ago)'

    def step(self, sessions):
        if time.monotonic() > self.deadline:
            raise ValueError(self.timeout_message())
        old = sessions.state()
        if old.get('out') != self.state['out']:
            raise ValueError('Session changed')
        if self.job is None:
            if old.get('running'):
                if self.handoff:
                    self.waiting = 'session process exit after END authorization'
                return 'stop'
            if not self.handoff:
                raise ValueError('Session ended independently')
            if 'returncode' not in old:
                self.waiting = 'session exit code'
                return 'closing'
            report = old.get('report') or {}
            expected = ('FILTER_ONLY' if old.get('filter_only') else
                        'NO_FILE' if old.get('no_file') else 'CAPTURE_COMPLETED_REQUIRES_DECODE')
            if (old['returncode'] != 0 or report.get('root_hbf_post') != 0
                    or report.get('result') != expected or report.get('error')):
                raise ValueError('Check session report and HBF')
            tail = hooks(old['out'])[-3:]
            if ([h.get('event') for h in tail] != ['post-run', 'pre-stop', 'post-stop']
                    or tail[0].get('run_number') != self.run
                    or any(h.get('status') != 'OK' or h.get('warning') or
                           (h.get('runrecord') or {}).get('error') for h in tail)):
                raise ValueError('Check STOP and file drain')
            self.job = sessions.run_job('reconfig', automatic=True)
            self.waiting = 'AMANEQ reconfiguration process exit'
            self.deadline = time.monotonic() + 600
            return 'reconfiguring'
        job = sessions.reconfig_state()
        if job.get('pid') != self.job.pid:
            raise ValueError('Reconfiguration job changed')
        if job.get('running') or 'returncode' not in job:
            if not job.get('running'):
                self.waiting = 'AMANEQ reconfiguration exit code'
            elif job.get('waiting_for_lock'):
                self.waiting = 'AMANEQ board access lock (up to 30 seconds)'
            else:
                self.waiting = 'AMANEQ reconfiguration process exit'
            return 'reconfiguring'
        if (job.get('report') or {}).get('board_lock_timeout'):
            raise ValueError('AMANEQ board access lock still busy after 30 seconds')
        if not board_job_ready(job):
            raise ValueError('AMANEQ reconfiguration did not reach READY')
        number = sessions.next_run_number()
        if not self.run < number <= 999999:
            raise ValueError('Check next run number')
        sessions.start(number, old['no_file'], proposed=number, filter_only=old.get('filter_only', False),
                       auto_sync=True, auto_reconfig=True, recovering=True)
        return 'restarting'


class HistogramWatch:
    """Raise one edge while processed frames advance but B2TT records do not."""

    def __init__(self, seconds):
        if not math.isfinite(seconds) or seconds <= 0:
            raise ValueError('positive stall interval required')
        self.seconds = seconds
        self.previous = None
        self.latched = False

    def observe(self, now, generation, frames, records):
        if (not generation or not all(type(v) in (float, int) and math.isfinite(v) and v >= 0
                                      for v in (frames, records))):
            raise ValueError('invalid monitor counters')
        prev = self.previous
        self.previous = (generation, frames, records)
        if not prev or generation != prev[0] or records != prev[2] or frames <= prev[1]:
            self.since = now
            if prev and records > prev[2]:
                self.latched = False
        elif not self.latched and now - self.since >= self.seconds:
            self.latched = True
            return self.since
        return None


def monitor_sample(url):
    def read(name):
        with urllib.request.urlopen(url.rstrip('/') + '/' + name + '/root.json', timeout=2) as response:
            return json.load(response)
    generation = read('Control/generation')['fTitle']
    frames = read('Summary/analyzer_frames')['fArray'][2]
    records = read('DAQ/B2TT/record_types')['fEntries']
    if generation != read('Control/generation')['fTitle']:
        raise ValueError('histograms reset')
    return generation, frames, records


class LiveMonitor:
    """Schedule at most one HTTP read at a time, outside the E16 polling path."""

    def __init__(self, url, seconds):
        self.url = url
        self.seconds = float(seconds)
        if self.seconds < 15 or not math.isfinite(self.seconds):
            raise ValueError('B2TT stall interval must be at least 15 seconds')
        self.scope = None
        self.last_poll = float('-inf')
        self.busy = False
        self.note = 'waiting for tracked run'

    def pause(self):
        self.watch = self.scope = self.edge = None
        self.note = 'waiting for tracked run'

    def poll(self, scope, lock):
        import threading
        now = time.monotonic()
        if scope != self.scope or now - self.last_poll >= 5:
            self.scope = scope
            self.watch = HistogramWatch(self.seconds)
            self.edge = None
            self.next_read = 0
            self.note = 'waiting for counters'
        self.last_poll = now
        if not self.busy and now >= self.next_read:
            self.busy = True
            self.next_read = now + 5
            threading.Thread(target=self.read, args=(self.watch, lock, now), daemon=True).start()
        edge, self.edge = self.edge, None
        return edge

    def read(self, watch, lock, started):
        try:
            sample = monitor_sample(self.url)
            with lock:
                if self.watch is not watch:
                    return
                now = time.monotonic()
                if now - started >= 5:
                    raise ValueError('slow monitor')
                if watch.previous and now - self.last_read >= 12:
                    watch.previous = None
                self.last_read = now
                since = watch.observe(now, *sample)
                stamp = time.time()
                self.note = 'observing'
                if since is not None:
                    self.edge = (stamp - (now - since), stamp)
                    self.note = 'stalled'
        except (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError) as exc:
            with lock:
                if self.watch is watch:
                    watch.previous = None
                    self.note = 'unavailable (' + type(exc).__name__ + ')'
        finally:
            with lock:
                self.busy = False


def main():
    import argparse
    import sys
    parser = argparse.ArgumentParser(description='Publish B2TT stall edges for automatic recovery')
    parser.add_argument('directory', type=Path)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--observed', type=float, help='original alarm UNIX time in seconds')
    source.add_argument('--monitor', help='live monitor base URL, never a replay')
    parser.add_argument('--stall-seconds', type=float)
    args = parser.parse_args()
    if args.observed is not None:
        publish(args.directory, 'b2tt', args.observed)
        return
    if not args.stall_seconds or args.stall_seconds < 15:
        parser.error('set --stall-seconds to at least 15 for the five-second poll')
    watch = HistogramWatch(args.stall_seconds)
    last = 0
    while True:
        try:
            sample = monitor_sample(args.monitor)
            now = time.time()
            if not 0 < now - last < 15:
                watch.previous = None
            last = now
            since = watch.observe(now, *sample)
            if since is not None:
                publish(args.directory, 'b2tt', now, since=since)
        except (OSError, ValueError, TypeError, KeyError, IndexError) as exc:
            watch.previous = None
            print('B2TT observation unavailable:', type(exc).__name__, file=sys.stderr, flush=True)
        time.sleep(5)


if __name__ == '__main__':
    main()
