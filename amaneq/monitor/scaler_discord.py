#!/usr/bin/env python3
"""Notify a Discord channel when the scaler rate of a detector plane jumps, while the DAQ runs or ran recently.

Reads only the metrics of the scaler collector (amaneq-monitor.py) and the run mark of the DAQ
(<data dir>/.daq-active). It never accesses a board. Per detector plane it sums the rates of the mapped channels
(e88_amaneq_channel_info{mapped="1"}) and keeps one-minute means.

  typical  median of the one-minute means taken while a run was being taken, over the last --typical-hours
           (needs --min-typical-minutes of them; kept in --state across restarts)
  alarm    for --persist consecutive minutes, the one-minute mean is above --floor-hz and either
             - more than --typical-factor times the typical value, or
             - more than --jump-factor times the mean of the previous ten minutes, when that mean was at least half
               the typical value (a plane coming back with the beam is not a jump).

Alarms are posted only while a run is being taken or within --after-run seconds after one. Planes that start an
alarm in the same minute share one message; a plane is posted again only after --rearm minutes without an alarm, and
one message reports that it is back. Without --apply the messages are only printed.
"""
import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import statistics
import sys
import tempfile
import time
import urllib.request
import importlib.util

_spec = importlib.util.spec_from_file_location('sem_discord', Path(__file__).resolve().parent / 'sem_discord.py')
sem_discord = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sem_discord)

NAME = 'AMANEQ scaler monitor'
JST = timezone(timedelta(hours=9))
SAMPLE = re.compile(r'^(e88_amaneq_scaler_last_rate_hz|e88_amaneq_channel_info|e88_amaneq_monitor_last_reading_unixtime)'
                    r'(?:\{([^}]*)\})? (\S+)$')
LABEL = re.compile(r'(\w+)="([^"]*)"')


def plane_rates(text):
    """(reading time or None, {plane: summed rate in Hz of its mapped channels}) from a metrics text."""
    rates, planes, reading = {}, {}, None
    for line in text.splitlines():
        m = SAMPLE.match(line)
        if not m:
            continue
        name, labels, value = m.group(1), dict(LABEL.findall(m.group(2) or '')), m.group(3)
        if name == 'e88_amaneq_monitor_last_reading_unixtime':
            reading = float(value)
            continue
        key = (labels.get('board'), labels.get('slot'), labels.get('ch'))
        if name == 'e88_amaneq_channel_info':
            if labels.get('mapped') == '1' and labels.get('plane'):
                planes[key] = labels['plane']
        else:
            rates[key] = float(value)
    sums = {}
    for key, plane in planes.items():
        if key in rates:
            sums[plane] = sums.get(plane, 0.0) + rates[key]
    return reading, sums


def hz(value):
    for unit, scale in (('MHz', 1e6), ('kHz', 1e3)):
        if value >= scale:
            return f'{value / scale:.2f} {unit}'
    return f'{value:.0f} Hz'


class Watch:
    """Minute-by-minute decisions. step(minute, means, running, now) returns the message posted (or None)."""

    def __init__(self, send, typical_factor=3.0, jump_factor=2.0, floor_hz=1e3, persist=2, rearm=10,
                 typical_hours=24, min_typical_minutes=60, after_run=3600, state=None):
        self.send = send
        self.typical_factor, self.jump_factor, self.floor_hz = typical_factor, jump_factor, floor_hz
        self.persist, self.rearm, self.after_run = persist, rearm, after_run
        self.typical_minutes, self.min_typical = int(typical_hours * 60), min_typical_minutes
        self.history = {}        # plane -> [[minute, mean], ...] of minutes while running (for the typical value)
        self.recent = {}         # plane -> {minute: mean} of the last minutes (for the ten-minute mean)
        self.streak, self.alarmed, self.quiet = {}, {}, {}
        self.last_running = None
        self.state = Path(state) if state else None
        if self.state and self.state.exists():
            saved = json.loads(self.state.read_text())
            self.history = {p: [list(x) for x in v] for p, v in saved.get('history', {}).items()}
            self.last_running = saved.get('last_running')

    def save(self):
        if not self.state:
            return
        fd, tmp = tempfile.mkstemp(dir=self.state.parent, prefix=self.state.name + '.', suffix='.tmp')
        with os.fdopen(fd, 'w') as out:
            json.dump({'history': self.history, 'last_running': self.last_running}, out)
        os.replace(tmp, self.state)

    def typical(self, plane, minute):
        values = [v for m, v in self.history.get(plane, []) if minute - self.typical_minutes <= m < minute]
        return statistics.median(values) if len(values) >= self.min_typical else None

    def step(self, minute, means, running, now):
        if running:
            self.last_running = now
        gate = self.last_running is not None and now - self.last_running <= self.after_run
        started, ended = [], []
        for plane, mean in sorted(means.items()):
            typical = self.typical(plane, minute)
            prev = [v for m, v in self.recent.get(plane, {}).items() if minute - 10 <= m < minute]
            m10 = sum(prev) / len(prev) if len(prev) >= 8 else None
            reasons = []
            if typical and mean > self.floor_hz:
                if mean > self.typical_factor * typical:
                    reasons.append(f'{mean / typical:.1f}x typical {hz(typical)}')
                if m10 and m10 >= 0.5 * typical and mean > self.jump_factor * m10:
                    reasons.append(f'{mean / m10:.1f}x the previous 10 min {hz(m10)}')
            self.streak[plane] = self.streak.get(plane, 0) + 1 if reasons else 0
            if self.streak[plane] >= self.persist and gate:
                if plane not in self.alarmed:
                    started.append((plane, f'- {plane}: {hz(mean)} ({"; ".join(reasons)})'))
                self.quiet[plane] = 0
            elif plane in self.alarmed:
                self.quiet[plane] = self.quiet.get(plane, 0) + 1
                if self.quiet[plane] >= self.rearm:
                    ended.append((plane, f'- {plane}: {hz(mean)}' + (f' (typical {hz(typical)})' if typical else '')))
            self.recent.setdefault(plane, {})[minute] = mean
            self.recent[plane] = {m: v for m, v in self.recent[plane].items() if m > minute - 11}
            if running:
                self.history.setdefault(plane, []).append([minute, mean])
                self.history[plane] = [x for x in self.history[plane] if x[0] > minute - self.typical_minutes]
        self.save()
        clock = datetime.fromtimestamp(minute * 60, JST).strftime('%m-%d %H:%M JST')
        state = 'DAQ running' if running else 'DAQ stopped, ran within the hour'
        posted = []
        if started:   # a plane counts as reported only once the post went out; otherwise the next minute retries
            text = '\n'.join([f'**{NAME}: scaler rate jump** ({state}, {clock})'] + [line for _, line in started])
            if self.send(text):
                posted.append(text)
                for plane, _ in started:
                    self.alarmed[plane] = minute
        if ended:
            text = '\n'.join([f'**{NAME}**: back to normal for {self.rearm} min ({clock})'] + [line for _, line in ended])
            if self.send(text):
                posted.append(text)
                for plane, _ in ended:
                    del self.alarmed[plane]
        return '\n\n'.join(posted) or None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--metrics', required=True, help='metrics URL of the collector (http://<listen>/metrics)')
    ap.add_argument('--data-dir', required=True, help='DAQ data directory holding the .daq-active run mark')
    ap.add_argument('--state', required=True, help='file keeping the typical values across restarts')
    ap.add_argument('--webhook', help='private webhook file (needed with --apply)')
    ap.add_argument('--typical-factor', type=float, default=3.0)
    ap.add_argument('--jump-factor', type=float, default=2.0)
    ap.add_argument('--floor-hz', type=float, default=1e3)
    ap.add_argument('--persist', type=int, default=2, help='consecutive minutes')
    ap.add_argument('--rearm', type=int, default=10, help='minutes without an alarm before a plane is reported back')
    ap.add_argument('--typical-hours', type=float, default=24)
    ap.add_argument('--min-typical-minutes', type=int, default=60)
    ap.add_argument('--after-run', type=float, default=3600, help='seconds after a run during which alarms are posted')
    ap.add_argument('--poll', type=float, default=5)
    ap.add_argument('--apply', action='store_true', help='post to Discord (otherwise print only)')
    ap.add_argument('--test-post', action='store_true', help='post one test message and exit')
    a = ap.parse_args(argv)
    if a.apply and not a.webhook:
        ap.error('--apply needs --webhook')
    runrecord = sem_discord._runrecord()
    send = sender(a)
    if a.test_post:
        return 0 if send(f'**{NAME}**: test message. Scaler rate jumps of detector planes will be posted here.') else 1
    watch = Watch(send, a.typical_factor, a.jump_factor, a.floor_hz, a.persist, a.rearm, a.typical_hours,
                  a.min_typical_minutes, a.after_run, a.state)
    minute, samples, last_reading, failing = None, {}, None, False
    while True:
        try:
            reading, sums = plane_rates(urllib.request.urlopen(a.metrics, timeout=5).read().decode())
            if failing:
                print('#I: scaler-discord: metrics readable again', file=sys.stderr, flush=True)
            failing = False
            if reading is not None and reading != last_reading and sums:
                last_reading = reading
                m = int(reading // 60)
                if minute is not None and m != minute and samples:
                    means = {p: sum(v) / len(v) for p, v in samples.items()}
                    watch.step(minute, means, runrecord.daq_active(a.data_dir) is not None, time.time())
                    samples = {}
                minute = m
                for plane, rate in sums.items():
                    samples.setdefault(plane, []).append(rate)
        except OSError as error:
            if not failing:
                print(f'#W: scaler-discord: metrics unreadable: {error}', file=sys.stderr, flush=True)
            failing = True
        time.sleep(a.poll)


def sender(a):
    if not a.apply:
        def show(text):
            print(text, flush=True)
            return True
        return show
    discord = sem_discord._discord()
    path = discord.read_webhook(Path(a.webhook))
    hold = [0.0]

    def send(text):
        if time.time() < hold[0]:
            return False
        try:
            discord.post(path, {'content': text, 'username': NAME, 'allowed_mentions': {'parse': []}})
            return True
        except discord.RateLimit as wait:
            hold[0] = time.time() + wait.args[0]
        except Exception as error:
            print(f'#W: scaler-discord: post failed: {type(error).__name__}', file=sys.stderr, flush=True)
        return False
    return send


if __name__ == '__main__':
    raise SystemExit(main())
