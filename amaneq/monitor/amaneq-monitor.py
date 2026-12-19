#!/usr/bin/env python3
"""Read the free-running scalers of the Str-HRTDC mezzanines at a fixed period, keep every reading in a daily JSON-lines
file, and serve counters for Prometheus.

  amaneq-monitor.py serve --config amaneq-monitor.yaml      run until stopped
  amaneq-monitor.py once  --config amaneq-monitor.yaml      read once, print the record and the metrics (reads the boards)

The boards are the HR-TDC boards of the setup (manifest) with the slots named in the mezzanine configuration
(the same files as mznctl.py). Every board is read by its own `amq-mzn-scaler` process, all boards in parallel.

Period: readings are taken on a fixed grid of the monotonic clock with the configured period. With the period equal to
(a multiple of) the accelerator cycle, the beam in the interval between two readings does not depend on the phase.
The counters exported here only change at readings, so the ratio of the increases of any two of them over any window
covers a whole number of periods.

Mezzanine scaler words (utility-src defFreeRunScaler.vhd): [0] heartbeat count, [1] heartbeat frame number,
[2..17] system scalers (0 RealTime, 1 DaqRun, 2 TotalThrot, 3 InThrot1, 4 InThrot2, 5 OutThrot, 6 HbfThrot, 7 MikuError,
...), [18..49] hit scalers of channels 0..31. The time scalers count heartbeats; heartbeat_seconds converts them.
All words are 32 bits and free running; increases are taken modulo 2^32 and summed into 64-bit totals here.
A reading whose RealTime increase does not agree with the host time between the two latches (factor 2) is taken as a
counter reset and is not added. Neither is a reading more than max_interval_seconds after the previous one ("gap"):
a channel at 18 MHz wraps in about 240 s, so a longer interval may hide a wrap.

No mezzanine settings or counters are written or reset. The reader uses base bus-bridge TX/execute writes to read
the mezzanines. Board access is serialized with other tools through an exclusive lock on a file
(`lock`): when the lock is held, the reading is skipped.

With the optional `sem` settings, the SEM state of the base FPGAs and the mezzanines (and, with `sem.base_only`, of
the base FPGA of the B2TT receiver and the MIKUMARI primary) is read inside the same lock every `every_cycles` cycles
(sem_monitor.py, read only, no retransmission). A board at which the SEM reader stopped is
not accessed by any reader of the collector until its stop file is removed and the collector restarted.
"""
import argparse
import concurrent.futures
import datetime
import hashlib
import http.server
import json
import math
import os
import pathlib
import subprocess
import sys
import threading
import time

import yaml

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from parameter_map import ParameterMap
from heartbeat_metrics import render_heartbeat
from board_health import BoardHealth
from sem_monitor import SemMonitor
from board_lock import board_access_lock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import mznctl  # noqa: E402  (amaneq/mznctl.py: mezzanine configuration and manifest readers)

N_WORDS = 50
SYSTEM_OFFSET = 2
HIT_OFFSET = 18
N_HIT = 32
REALTIME, DAQRUN, MIKUERR = 0, 1, 7
THROTTLE = {'total': 2, 'in1': 3, 'in2': 4, 'out': 5, 'hbf': 6}
WRAP = 1 << 32
METRIC_PATHS = ('/metrics', '/metrics/e88-amaneq-monitor/')


def load_config(path):
    cfg = yaml.safe_load(pathlib.Path(path).read_text()) or {}
    base = pathlib.Path(path).resolve().parent
    for key in ('manifest', 'mezzanines', 'reader', 'archive_dir', 'lock'):
        if key not in cfg:
            raise ValueError(f'{path}: {key} is missing')
        cfg[key] = str((base / cfg[key]) if not os.path.isabs(cfg[key]) else cfg[key])
    cfg['period_seconds'] = float(cfg.get('period_seconds', 0))
    if cfg['period_seconds'] <= 0:
        raise ValueError(f'{path}: period_seconds must be positive')
    cfg['heartbeat_seconds'] = float(cfg.get('heartbeat_seconds', 2 ** 16 / 125e6))
    cfg['reader_timeout_seconds'] = float(cfg.get('reader_timeout_seconds', 0.8 * cfg['period_seconds']))
    cfg['max_interval_seconds'] = float(cfg.get('max_interval_seconds', 100))
    for key in ('period_seconds', 'heartbeat_seconds', 'reader_timeout_seconds', 'max_interval_seconds'):
        if not math.isfinite(cfg[key]) or cfg[key] <= 0:
            raise ValueError(f'{path}: {key} must be finite and positive')
    if cfg.get('param_index'):
        cfg['param_index'] = str(base / cfg['param_index'])
        if type(cfg.get('allow_unassigned', False)) is not bool:
            raise ValueError('allow_unassigned must be boolean')
        if 'param_run' not in cfg or 'slot_channel_offsets' not in cfg:
            raise ValueError('param_index requires param_run and explicit slot_channel_offsets')
    if cfg.get('heartbeat_diagnostics'):
        cfg['heartbeat_diagnostics'] = str(base / cfg['heartbeat_diagnostics'])
    if cfg.get('board_health'):
        cfg['board_health']['reader'] = str(base / cfg['board_health']['reader'])
    cfg.setdefault('listen', '127.0.0.1:0')
    if cfg['listen'].rsplit(':', 1)[0] != '127.0.0.1':
        raise ValueError(f'{path}: listen must use 127.0.0.1')
    return cfg


def boards_of(cfg):
    """{board: (ip, [slots])} for the HR-TDC boards of the manifest that the mezzanine configuration lists."""
    endpoints = mznctl.endpoints_of(cfg['manifest'])
    hrtdc = set(mznctl.hrtdc_boards_of(cfg['manifest']))
    mzn = mznctl.load_config(cfg['mezzanines'])['boards']
    unknown = sorted(set(mzn) - set(endpoints))
    if unknown:
        raise ValueError(f'boards not in the manifest: {", ".join(unknown)}')
    return {name: (endpoints[name], list(slots)) for name, slots in sorted(mzn.items()) if name in hrtdc}


def sha256_of(path):
    try:
        return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


class Mezzanine:
    """64-bit totals of one mezzanine, built from successive readings."""

    def __init__(self):
        self.prev = None          # (latch_unix_ns, words)
        self.hits = [0] * N_HIT
        self.system = [0] * 16
        self.last_rate = None     # per channel, Hz, over the last interval
        self.resets = 0
        self.results = {}         # result -> count
        self.ok = 0
        self.read_seconds = None

    def update(self, reading, heartbeat_seconds, max_interval=100.0):
        """Adds one reader result. Returns 'ok', 'first', 'reset', 'gap' or the error."""
        result = self._update(reading, heartbeat_seconds, max_interval)
        self.results[result] = self.results.get(result, 0) + 1
        self.ok = 1 if result in ('ok', 'first', 'reset', 'gap') else 0
        return result

    def _update(self, reading, heartbeat_seconds, max_interval):
        self.read_seconds = reading.get('seconds')
        if not reading.get('ok'):
            self.last_rate = None
            return reading.get('error') or 'error'
        words = reading.get('words') or []
        if reading.get('n') != N_WORDS or len(words) != N_WORDS:
            self.last_rate = None
            return 'bad_word_count'
        if any(type(w) is not int or not 0 <= w < WRAP for w in words) or type(reading.get('latch_unix_ns')) is not int:
            self.last_rate = None
            return 'bad_reading'
        now = (reading['latch_unix_ns'], words)
        prev, self.prev = self.prev, now
        if prev is None:
            return 'first'
        delta = [(b - a) % WRAP for a, b in zip(prev[1], words)]
        host = (now[0] - prev[0]) * 1e-9
        board = delta[SYSTEM_OFFSET + REALTIME] * heartbeat_seconds
        if host > max_interval:
            self.last_rate = None
            return 'gap'
        if host <= 0 or board <= 0 or not 0.5 < board / host < 2.0:
            self.resets += 1
            self.last_rate = None
            return 'reset'
        for i in range(16):
            self.system[i] += delta[SYSTEM_OFFSET + i]
        hits = delta[HIT_OFFSET:HIT_OFFSET + N_HIT]
        for ch, d in enumerate(hits):
            self.hits[ch] += d
        self.last_rate = [d / board for d in hits]
        return 'ok'


def _metric(metric_name, value, **labels):
    def escape(v):
        return str(v).replace('\\', '\\\\').replace('\n', '\\n').replace('"', '\\"')
    text = ','.join(f'{k}="{escape(v)}"' for k, v in labels.items())
    return f'{metric_name}{{{text}}} {value}' if text else f'{metric_name} {value}'


def render(state, cfg, monitor, channel_labels=None):
    hb = cfg['heartbeat_seconds']
    out = []

    def family(name, kind, rows):
        out.append(f'# TYPE {name} {kind}')
        out.extend(rows)

    items = sorted(state.items())
    family('e88_amaneq_scaler_read_ok', 'gauge', [_metric('e88_amaneq_scaler_read_ok', m.ok, board=b, slot=s) for (b, s), m in items])
    family('e88_amaneq_scaler_reads_total', 'counter',
           [_metric('e88_amaneq_scaler_reads_total', n, board=b, slot=s, result=r) for (b, s), m in items for r, n in sorted(m.results.items())])
    family('e88_amaneq_scaler_read_seconds', 'gauge',
           [_metric('e88_amaneq_scaler_read_seconds', m.read_seconds, board=b, slot=s) for (b, s), m in items if m.read_seconds is not None])
    family('e88_amaneq_scaler_counter_resets_total', 'counter',
           [_metric('e88_amaneq_scaler_counter_resets_total', m.resets, board=b, slot=s) for (b, s), m in items])
    family('e88_amaneq_scaler_realtime_seconds_total', 'counter',
           [_metric('e88_amaneq_scaler_realtime_seconds_total', m.system[REALTIME] * hb, board=b, slot=s) for (b, s), m in items])
    family('e88_amaneq_scaler_daqrun_seconds_total', 'counter',
           [_metric('e88_amaneq_scaler_daqrun_seconds_total', m.system[DAQRUN] * hb, board=b, slot=s) for (b, s), m in items])
    family('e88_amaneq_scaler_throttle_seconds_total', 'counter',
           [_metric('e88_amaneq_scaler_throttle_seconds_total', m.system[i] * hb, board=b, slot=s, kind=k)
            for (b, s), m in items for k, i in THROTTLE.items()])
    family('e88_amaneq_scaler_mikumari_errors_total', 'counter',
           [_metric('e88_amaneq_scaler_mikumari_errors_total', m.system[MIKUERR], board=b, slot=s) for (b, s), m in items])
    family('e88_amaneq_scaler_hits_total', 'counter',
           [_metric('e88_amaneq_scaler_hits_total', n, board=b, slot=s, ch=ch) for (b, s), m in items for ch, n in enumerate(m.hits)])
    family('e88_amaneq_scaler_last_rate_hz', 'gauge',
           [_metric('e88_amaneq_scaler_last_rate_hz', '%.6g' % r, board=b, slot=s, ch=ch)
            for (b, s), m in items if m.last_rate is not None for ch, r in enumerate(m.last_rate)])
    family('e88_amaneq_monitor_cycles_total', 'counter',
           [_metric('e88_amaneq_monitor_cycles_total', n, result=r) for r, n in sorted(monitor['cycles'].items())])
    family('e88_amaneq_monitor_period_seconds', 'gauge', [_metric('e88_amaneq_monitor_period_seconds', cfg['period_seconds'])])
    family('e88_amaneq_monitor_last_reading_unixtime', 'gauge',
           [_metric('e88_amaneq_monitor_last_reading_unixtime', monitor['last_reading'])] if monitor.get('last_reading') else [])
    family('e88_amaneq_monitor_last_cycle_seconds', 'gauge',
           [_metric('e88_amaneq_monitor_last_cycle_seconds', '%.4f' % monitor['last_cycle_seconds'])] if monitor.get('last_cycle_seconds') is not None else [])
    family('e88_amaneq_channel_map_enabled', 'gauge',
           [_metric('e88_amaneq_channel_map_enabled', int(channel_labels is not None))])
    if channel_labels is not None:
        family('e88_amaneq_channel_info', 'gauge',
               [_metric('e88_amaneq_channel_info', 1, board=b, slot=s, ch=ch,
                        mapped='1' if labels else '0', **(labels or dict(detector='UNMAPPED', module='', layer='', segment='', side='', name='UNMAPPED', plane='UNMAPPED')))
                for (b, s, ch), labels in sorted(channel_labels.items())])
    return '\n'.join(out) + '\n'


def read_board(reader, ip, slots, timeout, port=None):
    """Runs the reader for one board. Returns {slot: reader result}."""
    command = [reader, ip, ','.join(slots)] + ([str(port)] if port else [])
    try:
        proc = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {s: {'slot': s, 'ok': False, 'error': 'reader_timeout'} for s in slots}
    except OSError as e:
        return {s: {'slot': s, 'ok': False, 'error': f'reader_not_started: {e.strerror}'} for s in slots}
    found = {}
    for line in proc.stdout.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get('slot') in slots:
            found[row['slot']] = row
    for s in slots:
        found.setdefault(s, {'slot': s, 'ok': False, 'error': f'reader_exit_{proc.returncode}'})
    return found


class Monitor:
    def __init__(self, cfg, boards, clock=time.monotonic):
        self.cfg, self.boards, self.clock = cfg, boards, clock
        self.state = {(b, s): Mezzanine() for b, (_, slots) in boards.items() for s in slots}
        self.info = {'cycles': {}, 'last_reading': None, 'last_cycle_seconds': None}
        self.lock = threading.Lock()
        self.manifest_sha256 = sha256_of(cfg['manifest'])
        self.mezzanines_sha256 = sha256_of(cfg['mezzanines'])
        self.parameter_map = ParameterMap(cfg['param_index'], cfg['param_run'], cfg.get('allow_unassigned', False)) if cfg.get('param_index') else None
        self.channel_labels = self.parameter_map.bind(boards, cfg['slot_channel_offsets']) if self.parameter_map else None
        self.reader_sha256 = sha256_of(cfg['reader'])
        self.config_sha256 = sha256_of(cfg['_path']) if cfg.get('_path') else None
        self.board_health = BoardHealth(cfg, boards) if cfg.get('board_health') else None
        self.sem = SemMonitor(cfg, boards) if cfg.get('sem') else None
        if self.sem and self.board_health:
            self.board_health.skip = self.sem.stopped_boards
        self.pool = concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(boards)))

    def _count(self, result):
        self.info['cycles'][result] = self.info['cycles'].get(result, 0) + 1

    def cycle(self, index):
        """One reading of all boards. Returns the archive record (None when skipped)."""
        try:
            with board_access_lock(self.cfg['lock']):
                t0 = self.clock()
                stopped = self.sem.stopped_boards() if self.sem else set()
                futures = {b: self.pool.submit(read_board, self.cfg['reader'], ip, slots, self.cfg['reader_timeout_seconds'],
                                               self.cfg.get('rbcp_port'))
                           for b, (ip, slots) in self.boards.items() if b not in stopped}
                readings = {b: f.result() for b, f in futures.items()}
                for b in stopped & set(self.boards):
                    readings[b] = {s: {'slot': s, 'ok': False, 'error': 'board_stopped'} for s in self.boards[b][1]}
                elapsed = self.clock() - t0
                sem = self.sem.read_all(self.pool) if self.sem and self.sem.due(index) else None
        except BlockingIOError:
            with self.lock:
                self._count('lock_busy')
                for m in self.state.values():
                    m.update({'ok': False, 'error': 'lock_busy'}, self.cfg['heartbeat_seconds'])
            return {'unix': time.time(), 'cycle': index, 'skipped': 'lock_busy'}
        if sem:
            sem['cycle'] = index
            self.sem.archive(sem)
        results = {}
        with self.lock:
            for b, slots in readings.items():
                for s, reading in slots.items():
                    results[f'{b}/{s}'] = self.state[(b, s)].update(reading, self.cfg['heartbeat_seconds'], self.cfg['max_interval_seconds'])
            self._count('read')
            self.info['last_reading'] = time.time()
            self.info['last_cycle_seconds'] = elapsed
        return {'unix': time.time(), 'cycle': index, 'cycle_seconds': round(elapsed, 4), 'results': results,
                'reader_sha256': self.reader_sha256, 'config_sha256': self.config_sha256,
                'manifest_sha256': self.manifest_sha256,
                'mezzanines_sha256': self.mezzanines_sha256,
                'parameter_mapping': self.parameter_map.info if self.parameter_map else None, 'boards': readings,
                'sem': sem}

    def metrics(self):
        with self.lock:
            return (render(self.state, self.cfg, self.info, self.channel_labels)
                    + render_heartbeat(self.cfg.get('heartbeat_diagnostics'), self.boards, _metric)
                    + (self.board_health.metrics(_metric) if self.board_health else 'e88_amaneq_board_enabled 0\n')
                    + (self.sem.metrics(_metric) if self.sem else 'e88_amaneq_sem_enabled 0\n'))

    def archive(self, record):
        day = datetime.datetime.fromtimestamp(record['unix']).strftime('%Y%m%d')
        path = pathlib.Path(self.cfg['archive_dir']) / f'amaneq-scaler-{day}.jsonl'
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, 'a') as f:
            f.write(json.dumps(record, separators=(',', ':')) + '\n')
        return path

    def run(self, stop, sleep=time.sleep):
        """Reads on the grid t0 + k * period until stop is set. A cycle that would start late is skipped and counted."""
        period = self.cfg['period_seconds']
        t0 = self.clock()
        k = 0
        while not stop.is_set():
            target = t0 + k * period
            now = self.clock()
            if now - target > 0.1 * period:
                missed = int((now - target) // period) + 1
                with self.lock:
                    for _ in range(missed):
                        self._count('overrun')
                k += missed
                continue
            if target > now:
                sleep(target - now)
            if stop.is_set():
                break
            self.archive(self.cycle(k))
            k += 1


def serve_metrics(monitor, listen):
    host, port = listen.rsplit(':', 1)

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path not in METRIC_PATHS:
                self.send_error(404)
                return
            body = monitor.metrics().encode()
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain; version=0.0.4; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer((host, int(port)), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('mode', choices=('serve', 'once'))
    ap.add_argument('--config', required=True)
    a = ap.parse_args(argv)
    cfg = load_config(a.config)
    cfg['_path'] = a.config
    boards = boards_of(cfg)
    if not boards:
        print('#E: no HR-TDC board with mezzanines in the configuration', file=sys.stderr)
        return 2
    monitor = Monitor(cfg, boards)
    if a.mode == 'once':
        record = monitor.cycle(0)
        print(json.dumps(record, indent=1))
        print(monitor.metrics(), end='')
        return 0
    server = serve_metrics(monitor, cfg['listen'])
    print(f'#D: {len(monitor.state)} mezzanines on {len(boards)} boards, period {cfg["period_seconds"]} s, '
          f'metrics on {server.server_address[0]}:{server.server_address[1]}', file=sys.stderr, flush=True)
    stop = threading.Event()
    if monitor.board_health:
        threading.Thread(target=monitor.board_health.run, args=(stop,), daemon=True).start()
    try:
        monitor.run(stop)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        server.shutdown()
    return 0


if __name__ == '__main__':
    sys.exit(main())
