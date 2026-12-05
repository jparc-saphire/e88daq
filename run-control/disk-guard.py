#!/usr/bin/env python3
"""Report the processes that use the data disk while a run is being written (report only: nothing is stopped).

A run is written at the full speed of the data disk only when nothing else reads it: on hard disks a concurrent
reader cuts the write speed to a fraction. Run this on the host that holds the data disk. While a run is being taken it
lists the processes of this user that have files open under the watched directories, with how much they read and
write, and logs them, so that the readers can be found and kept off the disk during runs.

A run is being taken when
  - the run mark <data dir>/.daq-active is there (written by the RUN hook, see nestdaq/lib/runrecord.py), or
  - the newest runNNNNNN.dat of the data directory was modified within --recent seconds (the run file is still being
    written, for example while the FileSink writes out after STOP, or when the mark cannot be seen).

Only processes of the user running this are seen (/proc of other users cannot be read). Processes of other hosts that
read the disk through a network file system are not seen. No process is signalled.

Output:
  stdout                 one line per event
  --log FILE             one JSON object per event (run-start, reader, readers, run-end)
  --status FILE          the current state as JSON (rewritten every check), for a status page

Events:
  run-start   a run began to be taken (why: mark or recent run file)
  reader      a process uses the watched directories during the run, first seen (pid, command, files)
  readers     every --summary seconds during the run: the processes with their read and write rates (bytes per second
              through system calls, /proc/<pid>/io rchar and wchar; reads served from the cache are included)
  run-end     the run ended: every process seen with the bytes it read and wrote during the run
"""
import argparse
import json
import os
import re
import socket
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'nestdaq/lib'))
import runrecord  # noqa: E402

RUN_FILE = re.compile(r'run\d{6}\.dat')


def newest_run_file(data_dir):
    """(name, mtime) of the newest runNNNNNN.dat of the directory, or None."""
    newest = None
    try:
        names = os.listdir(data_dir)
    except OSError:
        return None
    for name in names:
        if not RUN_FILE.fullmatch(name):
            continue
        try:
            mtime = os.stat(os.path.join(data_dir, name)).st_mtime
        except OSError:
            continue
        if newest is None or mtime > newest[1]:
            newest = (name, mtime)
    return newest


def run_state(data_dir, recent, now=None):
    """Whether a run is being taken, and why: {'active': bool, 'mark': {...} or None, 'run_file': name or None}."""
    now = time.time() if now is None else now
    mark = runrecord.daq_active(data_dir)
    newest = newest_run_file(data_dir)
    writing = newest is not None and now - newest[1] <= recent
    return {'active': bool(mark) or writing, 'mark': mark, 'run_file': newest[0] if writing else None}


def under(path, prefixes):
    return any(path == p or path.startswith(p.rstrip('/') + '/') for p in prefixes)


def processes_using(prefixes, own=()):
    """{pid: {'cmd', 'files'}} of the processes of this user with a file open under one of the prefixes."""
    uid = os.getuid()
    found = {}
    for entry in os.scandir('/proc'):
        if not entry.name.isdigit() or int(entry.name) in own:
            continue
        pid = int(entry.name)
        try:
            if entry.stat().st_uid != uid:
                continue
            files = set()
            for fd in os.scandir(f'/proc/{pid}/fd'):
                try:
                    target = os.readlink(fd.path)
                except OSError:
                    continue
                if target.startswith('/') and under(target, prefixes):
                    files.add(target)
            if not files:
                continue
            cmd = Path(f'/proc/{pid}/cmdline').read_bytes().replace(b'\0', b' ').decode(errors='replace').strip()
        except OSError:
            continue  # the process ended or cannot be read
        found[pid] = {'cmd': cmd, 'files': sorted(files)}
    return found


def io_counters(pid):
    """(rchar, wchar) of /proc/<pid>/io, or None."""
    try:
        fields = dict(line.split(':', 1) for line in Path(f'/proc/{pid}/io').read_text().splitlines())
        return int(fields['rchar']), int(fields['wchar'])
    except (OSError, KeyError, ValueError):
        return None


def write_json_atomic(path, data):
    path = Path(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + '.', suffix='.tmp')
    with os.fdopen(fd, 'w') as f:
        json.dump(data, f, indent=1)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


class Guard:
    def __init__(self, data_dir, watch, recent=10.0, summary=60.0, log=None, status=None, out=sys.stdout):
        self.data_dir, self.watch, self.recent, self.summary = str(data_dir), [str(p) for p in watch], recent, summary
        self.log, self.status, self.out = log, status, out
        self.run = None   # while a run is taken: {'start', 'why', 'seen': {pid: {...}}, 'last_summary'}

    def emit(self, event, **fields):
        record = {'event': event, 'time': time.time(), 'time_iso': runrecord.now_iso(), 'host': socket.gethostname(), **fields}
        if self.log:
            with open(self.log, 'a') as f:
                f.write(json.dumps(record) + '\n')
        if event == 'reader':
            text = f"pid {fields['pid']} {fields['cmd'][:160]} ({', '.join(fields['files'][:3])})"
        elif event == 'readers':
            text = '; '.join(f"pid {r['pid']} read {r['read_bps'] / 1e6:.1f} MB/s write {r['write_bps'] / 1e6:.1f} MB/s"
                             for r in fields['processes']) or 'none'
        elif event == 'run-end':
            text = f"{fields['seconds']:.0f} s, {len(fields['processes'])} processes used the disk"
        else:
            text = json.dumps({k: v for k, v in fields.items()})
        print(f"{record['time_iso']} disk-guard {event}: {text}", file=self.out, flush=True)
        return record

    def check(self, now=None):
        """One look: returns the state written to --status."""
        now = time.time() if now is None else now
        state = run_state(self.data_dir, self.recent, now)
        if state['active'] and self.run is None:
            why = 'mark' if state['mark'] else 'recent run file'
            self.run = {'start': now, 'why': why, 'seen': {}, 'last_summary': now}
            self.emit('run-start', why=why, mark=state['mark'], run_file=state['run_file'])
        processes = []
        if self.run is not None:
            using = processes_using(self.watch, own=(os.getpid(),))
            for pid, p in using.items():
                io = io_counters(pid)
                seen = self.run['seen'].get(pid)
                if seen is None or seen['cmd'] != p['cmd']:   # new, or the pid was reused
                    seen = self.run['seen'][pid] = {'cmd': p['cmd'], 'files': p['files'], 'first': now, 'io_first': io,
                                                    'io_last': io, 'io_summary': io, 'last': now}
                    self.emit('reader', pid=pid, cmd=p['cmd'], files=p['files'])
                seen.update(files=p['files'], io_last=io or seen['io_last'], last=now)
                processes.append({'pid': pid, 'cmd': p['cmd'], 'files': p['files'][:10]})
            if now - self.run['last_summary'] >= self.summary:
                self.emit('readers', processes=self.rates(now, using))
                self.run['last_summary'] = now
        if not state['active'] and self.run is not None:
            self.emit('run-end', seconds=now - self.run['start'], why=self.run['why'], processes=[
                {'pid': pid, 'cmd': s['cmd'], 'files': s['files'][:10], 'first_seen': s['first'], 'last_seen': s['last'],
                 'read_bytes': delta(s['io_first'], s['io_last'], 0), 'write_bytes': delta(s['io_first'], s['io_last'], 1)}
                for pid, s in sorted(self.run['seen'].items())])
            self.run = None
        status = {'time': now, 'time_iso': runrecord.now_iso(), 'host': socket.gethostname(), 'data_dir': self.data_dir,
                  'watch': self.watch, 'run_active': state['active'], 'mark': state['mark'], 'run_file': state['run_file'],
                  'run_since': self.run['start'] if self.run else None, 'processes': processes, 'mode': 'report only'}
        if self.status:
            write_json_atomic(self.status, status)
        return status

    def rates(self, now, using):
        """Read and write rates since the last summary of the processes using the disk now."""
        out = []
        span = max(1e-6, now - self.run['last_summary'])
        for pid in sorted(using):
            s = self.run['seen'][pid]
            base = s['io_summary'] if s['first'] <= self.run['last_summary'] else s['io_first']
            seconds = span if s['first'] <= self.run['last_summary'] else max(1e-6, now - s['first'])
            out.append({'pid': pid, 'cmd': s['cmd'][:200], 'read_bps': delta(base, s['io_last'], 0) / seconds,
                        'write_bps': delta(base, s['io_last'], 1) / seconds})
            s['io_summary'] = s['io_last']
        return out


def delta(first, last, i):
    return max(0, last[i] - first[i]) if first and last else 0


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--data-dir', type=Path, required=True, help='directory of the run files and the run mark')
    p.add_argument('--watch', action='append', type=Path,
                   help='directory whose open files count as using the data disk (repeat; default: --data-dir). '
                        'Give every directory on the same disks, for example the whole pool')
    p.add_argument('--interval', type=float, default=2.0, help='seconds between looks (default 2)')
    p.add_argument('--recent', type=float, default=10.0,
                   help='a run file modified within this many seconds counts as being written (default 10)')
    p.add_argument('--summary', type=float, default=60.0, help='seconds between the rate summaries during a run (default 60)')
    p.add_argument('--log', type=Path, help='append one JSON object per event to this file')
    p.add_argument('--status', type=Path, help='write the current state as JSON to this file at every look')
    p.add_argument('--once', action='store_true', help='look once, print the state and exit')
    p.add_argument('--assume-active', action='store_true',
                   help='with --once: list the processes as if a run were being taken (to see what would be reported)')
    a = p.parse_args()
    watch = [str(w.resolve()) for w in (a.watch or [a.data_dir])]
    guard = Guard(a.data_dir.resolve(), watch, a.recent, a.summary, a.log, a.status)
    if a.once:
        state = run_state(guard.data_dir, a.recent)
        procs = processes_using(watch, own=(os.getpid(),)) if state['active'] or a.assume_active else {}
        print(json.dumps({**state, 'watch': watch, 'processes': [{'pid': k, **v} for k, v in sorted(procs.items())]}, indent=1))
        return 0
    while True:
        try:
            guard.check()
        except Exception as exc:  # noqa: BLE001 - keep watching; a failed look is reported
            print(f'disk-guard: look failed: {exc}', file=sys.stderr, flush=True)
        time.sleep(a.interval)


if __name__ == '__main__':
    raise SystemExit(main())
