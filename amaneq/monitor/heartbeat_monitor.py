#!/usr/bin/env python3
"""Observe HBF record IDs from a format-library reader and publish atomic diagnostics.

Only use an unfiltered file or side stream whose HBF records have not been deliberately
removed. This never connects to a DAQ socket. Input files must be selected explicitly.
"""
import argparse
import heapq
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time


class Tracker:
    MOD = 1 << 24

    def __init__(self, window=512, max_step=65536):
        if not 0 < window < max_step < self.MOD // 2:
            raise ValueError('require 0 < reorder window < maximum step < 2^23')
        self.window, self.max_step = window, max_step
        self.high = None
        self.seen, self.pending = set(), set()
        self.seen_heap, self.pending_heap = [], []
        self.counts = dict(observed=0, duplicates=0, missing=0, late=0, recovered=0,
                           discontinuities=0, abandoned_pending=0)
        self.last_seen = None

    def _restart(self, number):
        self.counts['abandoned_pending'] += len(self.pending)
        self.high = number
        self.seen, self.pending = {number}, set()
        self.seen_heap, self.pending_heap = [number], []

    def observe(self, number):
        if type(number) is not int or not 0 <= number < self.MOD:
            raise ValueError('HBF number must be an unsigned 24-bit integer')
        self.counts['observed'] += 1
        self.last_seen = time.time()
        if self.high is None:
            self._restart(number)
            return
        forward = (number - self.high) % self.MOD
        if forward == 0:
            self.counts['duplicates'] += 1
            return
        if forward < self.MOD // 2:
            if forward > self.max_step:
                self.counts['discontinuities'] += 1
                self._restart(number)
                return
            previous = self.high
            self.high += forward
            cutoff = self.high - self.window
            while self.seen_heap and self.seen_heap[0] < cutoff:
                self.seen.discard(heapq.heappop(self.seen_heap))
            while self.pending_heap and self.pending_heap[0] < cutoff:
                old = heapq.heappop(self.pending_heap)
                if old in self.pending:
                    self.pending.remove(old)
                    self.counts['missing'] += 1
            # Bound memory even for large forward gaps.
            self.counts['missing'] += max(0, cutoff - (previous + 1))
            for missing in range(max(previous + 1, cutoff), self.high):
                self.pending.add(missing)
                heapq.heappush(self.pending_heap, missing)
            self.seen.add(self.high)
            heapq.heappush(self.seen_heap, self.high)
            return
        backward = (self.high - number) % self.MOD
        if backward > self.window:
            self.counts['discontinuities'] += 1
            self._restart(number)
            return
        extended = self.high - backward
        if extended in self.seen:
            self.counts['duplicates'] += 1
        else:
            self.counts['late'] += 1
            if extended in self.pending:
                self.pending.remove(extended)
                self.counts['recovered'] += 1
            self.seen.add(extended)
            heapq.heappush(self.seen_heap, extended)

    def snapshot(self):
        return {**self.counts, 'pending': len(self.pending), 'last_seen': self.last_seen}


def write_snapshot(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as output:
        scratch = Path(output.name)
        try:
            json.dump(payload, output)
            output.write('\n')
            output.close()
            scratch.replace(path)
        finally:
            scratch.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reader', required=True, help='built amq-heartbeat-ids (uses NestdaqAnalyzer core/format)')
    parser.add_argument('--input', required=True, help='explicit unfiltered FileSink input; never auto-discovered')
    parser.add_argument('--output', required=True, help='JSON snapshot consumed by amaneq-monitor.py')
    parser.add_argument('--unfiltered-input', action='store_true', required=True,
                        help='confirm this input has no deliberate HBF prescale/filtering')
    parser.add_argument('--follow', action='store_true')
    parser.add_argument('--reorder-window', type=int, default=512)
    args = parser.parse_args()
    Tracker(args.reorder_window)  # fail before launching the reader
    if Path(args.output).resolve() == Path(args.input).resolve():
        parser.error('output must differ from input')
    command = [args.reader, args.input] + (['--follow'] if args.follow else [])
    streams, invalid = {}, {}
    status, last_write = 'running', 0.0
    def publish():
        write_snapshot(args.output, {'schema': 1, 'updated_unix': time.time(), 'status': status,
                                     'input': str(Path(args.input).resolve()), 'reorder_window': args.reorder_window,
                                     'streams': {str(fem): {**tracker.snapshot(), 'invalid_frames': invalid.get(fem, 0)}
                                                 for fem, tracker in streams.items()}})
    proc = subprocess.Popen(command, stdout=subprocess.PIPE, text=True)
    try:
        publish()
        for line in proc.stdout:
            row = json.loads(line)
            if 'fem_id' in row:
                fem = row['fem_id']
                tracker = streams.setdefault(fem, Tracker(args.reorder_window))
                invalid[fem] = invalid.get(fem, 0) + row.get('invalid_frames', 0)
                for number in row.get('ids', []):
                    tracker.observe(number)
            if time.monotonic() - last_write >= 1:
                publish()
                last_write = time.monotonic()
        status = 'done' if proc.wait() == 0 else 'error'
    except (KeyboardInterrupt, ValueError):
        status = 'error'
        proc.terminate()
    finally:
        proc.stdout.close()
        if proc.poll() is None:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        publish()
    return 0 if status == 'done' else 1


if __name__ == '__main__':
    raise SystemExit(main())
