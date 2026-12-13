"""Optional slow XADC polling, sharing the scaler's advisory board lock."""
import concurrent.futures
import datetime
import hashlib
import json
import math
from pathlib import Path
import subprocess
import threading
import time

from board_lock import board_access_lock


class BoardHealth:
    def __init__(self, cfg, mezzanines):
        self.cfg = cfg
        self.options = cfg['board_health']
        self.period = float(self.options.get('period_seconds', 60))
        self.timeout = float(self.options.get('reader_timeout_seconds', 2))
        if not all(math.isfinite(v) and v > 0 for v in (self.period, self.timeout)) or self.timeout >= self.period:
            raise ValueError('Board health requires finite positive period and smaller reader timeout')
        import yaml
        manifest = yaml.safe_load(Path(cfg['manifest']).read_text())
        endpoints = {name: row['endpoint'] for name, row in manifest['data_sources'].items()}
        if 'timing_root' in manifest:
            endpoints['root'] = manifest['timing_root']['endpoint']
        names = self.options['boards']
        if not isinstance(names, list) or not names or len(set(names)) != len(names) or set(names) - set(endpoints):
            raise ValueError('Board health needs explicit unique boards from the manifest')
        self.boards = {name: (endpoints[name], ['base'] + list(mezzanines.get(name, ('', []))[1])) for name in names}
        self.reader = str(self.options['reader'])
        self.reader_sha256 = hashlib.sha256(Path(self.reader).read_bytes()).hexdigest()
        self.lock = threading.Lock()
        self.rows = {(board, fpga): {'ok': False, 'error': 'not_sampled'}
                     for board, (_, fpgas) in self.boards.items() for fpga in fpgas}
        self.last_success = {}
        self.skip = set   # callable returning board names that must not be accessed (set by the collector)

    def read(self, endpoint, fpgas):
        command = [self.reader, endpoint, ','.join(fpgas)]
        if self.cfg.get('rbcp_port'):
            command.append(str(self.cfg['rbcp_port']))
        try:
            proc = subprocess.run(command, capture_output=True, text=True, timeout=self.timeout)
            if proc.returncode not in (0, 1):
                raise ValueError('reader_exit_' + str(proc.returncode))
            rows = [json.loads(line) for line in proc.stdout.splitlines()]
            result = {row['fpga']: row for row in rows}
            if len(result) != len(rows) or set(result) != set(fpgas):
                raise ValueError('reader_fpga_mismatch')
            for row in rows:
                if type(row['ok']) is not bool:
                    raise ValueError('invalid_read_status')
                if not row['ok']:
                    continue
                temp = row['temperature_celsius']
                if type(temp) not in (int, float) or not math.isfinite(temp):
                    raise ValueError('invalid_temperature')
                expected = {'vccint', 'vccaux'} if row['fpga'] == 'base' else set()
                if set(row['voltages']) != expected:
                    raise ValueError('invalid_voltage_rails')
                for value in row['voltages'].values():
                    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 3:
                        raise ValueError('invalid_voltage')
                if type(row['status']) is not int or not 0 <= row['status'] <= 255:
                    raise ValueError('invalid_status')
            return result
        except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as error:
            return {fpga: {'ok': False, 'error': type(error).__name__} for fpga in fpgas}

    def cycle(self):
        now = time.time()
        try:
            with board_access_lock(self.cfg['lock']):
                start = time.monotonic()
                skipped = self.skip()
                with concurrent.futures.ThreadPoolExecutor(max_workers=len(self.boards)) as pool:
                    jobs = {name: pool.submit(self.read, endpoint, fpgas) for name, (endpoint, fpgas) in self.boards.items()
                            if name not in skipped}
                    readings = {name: job.result() for name, job in jobs.items()}
                for name in skipped & set(self.boards):
                    readings[name] = {fpga: {'ok': False, 'error': 'board_stopped'} for fpga in self.boards[name][1]}
                elapsed = time.monotonic() - start
            result = 'read'
        except BlockingIOError:
            readings = {board: {fpga: {'ok': False, 'error': 'lock_busy'} for fpga in fpgas}
                        for board, (_, fpgas) in self.boards.items()}
            result, elapsed = 'lock_busy', 0
        with self.lock:
            for board, rows in readings.items():
                for fpga, row in rows.items():
                    self.rows[board, fpga] = row
                    if row['ok']:
                        self.last_success[board, fpga] = time.time()
        record = {'unix': now, 'result': result, 'seconds': elapsed, 'boards': readings,
                  'reader_sha256': self.reader_sha256}
        path = Path(self.cfg['archive_dir']) / ('amaneq-board-' + datetime.datetime.fromtimestamp(now).strftime('%Y%m%d') + '.jsonl')
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('a') as output:
            output.write(json.dumps(record, separators=(',', ':')) + '\n')
        return record

    def run(self, stop):
        while not stop.is_set():
            started = time.monotonic()
            self.cycle()
            stop.wait(max(0, self.period - (time.monotonic() - started)))

    def metrics(self, metric):
        prefix = 'e88_amaneq_board_'
        out = [prefix + 'enabled 1']
        with self.lock:
            for (board, fpga), row in sorted(self.rows.items()):
                labels = {'board': board, 'fpga': fpga}
                out.append(metric(prefix + 'read_ok', int(row['ok']), **labels))
                out.append(metric(prefix + 'voltage_supported', int(fpga == 'base'), **labels))
                if (board, fpga) in self.last_success:
                    out.append(metric(prefix + 'sample_age_seconds', max(0, time.time() - self.last_success[board, fpga]), **labels))
                if not row['ok']:
                    continue
                out.append(metric(prefix + 'temperature_celsius', row['temperature_celsius'], **labels))
                for rail, value in row['voltages'].items():
                    out.append(metric(prefix + 'voltage_volts', value, rail=rail, **labels))
                for alarm, bit in [('over_temperature', 0), ('temperature', 1)]:
                    out.append(metric(prefix + 'alarm', (row['status'] >> bit) & 1, alarm=alarm, **labels))
                if fpga == 'base':
                    out.append(metric(prefix + 'alarm', (row['status'] >> 2) & 1, alarm='vccint', **labels))
        return '\n'.join(out) + '\n'
