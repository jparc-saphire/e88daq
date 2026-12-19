#!/usr/bin/env python3
"""Notify a Discord channel while an AMANEQ FPGA reports a SEM uncorrectable error.

Reads the metrics of the scaler collector (amaneq-monitor.py with a `sem` section) and the run mark of the DAQ
(<data dir>/.daq-active). It never accesses a board. While any FPGA reports the uncorrectable alarm, it posts a
message, then repeats it every --running-interval seconds while a run is being taken and every --stopped-interval
seconds otherwise. A newly raised FPGA is posted at once, and one message reports that all alarms are cleared.
An alarm counts as cleared only from a fresh sample (sample_age_seconds within --max-age) that reads 0: an FPGA that is
not read (stopped board, missing or stale sample) stays raised. FPGAs are named board/fpga, with the board kind
(B2TT Receiver, MIKUMARI Primary) when the collector reports it.
With --alarm-dir and --apply, publish SEU edges and relay automatic reconfiguration notices. The monitor never controls boards.

Without --apply the messages are only printed. The webhook file is the one written by
`run-control/run_discord.py --configure` (a private file owned by this user).
"""
import argparse
from datetime import datetime, timedelta, timezone
import importlib.util
from pathlib import Path
import re
import sys
import time
import urllib.request

HERE = Path(__file__).resolve().parent
JST = timezone(timedelta(hours=9))
NAME = 'AMANEQ SEU monitor'   # sender name shown in Discord and title of the messages
ALARM = re.compile(r'^e88_amaneq_sem_alarm\{([^}]*)\} (\S+)$')
AGE = re.compile(r'^e88_amaneq_sem_sample_age_seconds\{([^}]*)\} (\S+)$')
INFO = re.compile(r'^e88_amaneq_sem_target_info\{([^}]*)\} (\S+)$')
LABEL = re.compile(r'(\w+)="([^"]*)"')


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _discord():
    sys.path.insert(0, str(HERE.parent.parent / 'run-control'))
    return _load('run_discord', HERE.parent.parent / 'run-control' / 'run_discord.py')


def _runrecord():
    sys.path.insert(0, str(HERE.parent.parent / 'nestdaq' / 'lib'))
    return _load('runrecord', HERE.parent.parent / 'nestdaq' / 'lib' / 'runrecord.py')


def _rows(pattern, text):
    for line in text.splitlines():
        m = pattern.match(line)
        if m:
            labels = dict(LABEL.findall(m.group(1)))
            yield labels, labels.get('board', '') + '/' + labels.get('fpga', ''), m.group(2)


def uncorrectable(text, max_age=None):
    """({'board/fpga'} with the uncorrectable alarm at 1, {'board/fpga'} whose alarm is known from a fresh sample).

    The collector reports the alarm only for an FPGA it has read; a missing alarm is not a cleared one. With max_age,
    a sample older than max_age seconds (or without an age) does not count as seen, so it cannot clear an alarm;
    an alarm at 1 counts as raised whatever its age.
    """
    ages = {name: float(value) for _, name, value in _rows(AGE, text)}
    raised, seen = set(), set()
    for labels, name, value in _rows(ALARM, text):
        if labels.get('alarm') != 'uncorrectable':
            continue
        if float(value) == 1:
            raised.add(name)
        if max_age is None or ages.get(name, float('inf')) <= max_age:
            seen.add(name)
    return raised, seen | raised


def kinds(text):
    """{'board/fpga': board kind} of the boards that are not Str-HRTDC (receiver, root)."""
    return {name: labels['kind'] for labels, name, _ in _rows(INFO, text)
            if labels.get('role') not in (None, 'hrtdc') and labels.get('kind')}


def clock(t):
    return datetime.fromtimestamp(t, JST).strftime('%m-%d %H:%M:%S JST')


class Notifier:
    """Decides what to post from (time, raised FPGAs, run state). send(text) returns True when the post went out."""

    def __init__(self, send, running_interval=60, stopped_interval=300):
        self.send = send
        self.intervals = {True: running_interval, False: stopped_interval}
        self.since = {}          # FPGA -> first time seen raised
        self.recovered = set()   # FPGAs cleared while others are still raised (named in the final clear message)
        self.last_post = None    # time of the last alarm post that went out
        self.kinds = {}          # FPGA -> board kind shown next to its name

    def label(self, name):
        return f'{name} ({self.kinds[name]})' if name in self.kinds else name

    def step(self, now, raised, running, seen=None, kinds=None):
        if kinds:
            self.kinds.update(kinds)
        if seen is not None:   # an FPGA raised before and not reported now stays raised
            raised = raised | (set(self.since) - seen)
        new = raised - set(self.since)
        for name in new:
            self.since[name] = now
        if not raised:
            if self.since:
                names = sorted(set(self.since) | self.recovered)
                text = (f'**{NAME}**: the SEM uncorrectable alarm is cleared on every FPGA: '
                        + ', '.join(self.label(n) for n in names) + '.')
                if self.send(text):
                    self.since, self.recovered, self.last_post = {}, set(), None
                    return text
            return None
        for name in set(self.since) - raised:
            del self.since[name]
            self.recovered.add(name)
        self.recovered -= raised
        due = self.last_post is None or now - self.last_post >= self.intervals[running]
        if not (new or due):
            return None
        lines = [f'**{NAME}: SEM uncorrectable error** ({"DAQ running" if running else "DAQ stopped"})']
        lines += [f'- {self.label(name)}: since {clock(self.since[name])}' for name in sorted(raised)]
        lines.append('The FPGA needs a reconfiguration. Check the Auto reconfig setting before intervening. '
                     f'Repeats every {self.intervals[running] // 60} min while the alarm stays.')
        text = '\n'.join(lines)
        if self.send(text):
            self.last_post = now
            return text
        return None


class RecoveryEdges:
    """Use the collector observation time, not a Discord delivery or reminder time."""

    def __init__(self, directory):
        self.directory = directory
        self.latched = set()
        self.publish = _load('auto_reconfig', HERE.parent.parent / 'nestdaq/lib/auto_reconfig.py').publish

    def observe(self, text, now, max_age):
        ages = {name: float(value) for _, name, value in _rows(AGE, text)}
        raised, seen = uncorrectable(text, max_age)
        self.latched -= seen - raised
        fresh = {name for name in raised if 0 <= ages.get(name, -1) <= min(max_age, 30)}
        new = fresh - self.latched
        if new:
            self.publish(self.directory, 'seu', now - min(ages[name] for name in new))
            self.latched.update(fresh)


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
        start = datetime.fromtimestamp(int(stamp) / 1e9, JST).strftime('%Y-%m-%d %H:%M:%S JST')
        message = (f'**AMANEQ Auto reconfigure {status}**\n'
                   f'E88 run {int(run):06d} | {reason} | Started {start}')
        if not send(message):
            return
        path.unlink()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--alarm-dir', type=Path, help='publish fresh SEU edges to the private session alarm directory')
    ap.add_argument('--metrics', required=True, help='metrics URL of the collector (http://<listen>/metrics)')
    ap.add_argument('--data-dir', required=True, help='DAQ data directory holding the .daq-active run mark')
    ap.add_argument('--webhook', help='private webhook file (needed with --apply)')
    ap.add_argument('--running-interval', type=int, default=60)
    ap.add_argument('--stopped-interval', type=int, default=300)
    ap.add_argument('--poll', type=float, default=10)
    ap.add_argument('--max-age', type=float, default=300,
                    help='a sample older than this (seconds) cannot clear an alarm (default 300)')
    ap.add_argument('--once', action='store_true', help='check once and exit')
    ap.add_argument('--apply', action='store_true', help='post to Discord (otherwise print only)')
    ap.add_argument('--test-post', action='store_true', help='post one test message and exit (with --apply)')
    a = ap.parse_args(argv)
    runrecord = _runrecord()
    if a.apply:
        if not a.webhook:
            ap.error('--apply needs --webhook')
        discord = _discord()
        path = discord.read_webhook(Path(a.webhook))
    hold = [0.0]

    def send(text):
        if not a.apply:
            print(text, flush=True)
            return True
        if time.time() < hold[0]:
            return False
        try:
            discord.post(path, {'content': text, 'username': NAME, 'allowed_mentions': {'parse': []}})
            return True
        except discord.RateLimit as wait:
            hold[0] = time.time() + wait.args[0]
        except Exception as error:   # keep watching; the next step retries
            print(f'#W: sem-discord: post failed: {type(error).__name__}', file=sys.stderr, flush=True)
        return False

    if a.test_post:
        return 0 if send(f'**{NAME}**: test message. SEM uncorrectable alarms will be posted here.') else 1
    edges = RecoveryEdges(a.alarm_dir) if a.apply and a.alarm_dir else None
    notifier = Notifier(send, a.running_interval, a.stopped_interval)
    failing = False
    while True:
        try:
            text = urllib.request.urlopen(a.metrics, timeout=5).read().decode()
            if failing:
                print('#I: sem-discord: metrics readable again', file=sys.stderr, flush=True)
            failing = False
            if edges:
                try:
                    edges.observe(text, time.time(), a.max_age)
                except OSError as error:
                    print(f'#W: SEU alarm file unavailable: {error}', file=sys.stderr, flush=True)
            raised, seen = uncorrectable(text, a.max_age)
            notifier.step(time.time(), raised, runrecord.daq_active(a.data_dir) is not None, seen, kinds(text))
        except OSError as error:
            if not failing:
                print(f'#W: sem-discord: metrics unreadable: {error}', file=sys.stderr, flush=True)
            failing = True
        if edges:
            try:
                relay_notices(a.alarm_dir, send)
            except OSError as error:
                print(f'#W: auto reconfig notices unavailable: {error}', file=sys.stderr, flush=True)
        if a.once:
            return 0
        time.sleep(a.poll)


if __name__ == '__main__':
    raise SystemExit(main())
