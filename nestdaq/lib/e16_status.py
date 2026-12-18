"""Read trigger-builder metrics and publish one atomic snapshot per second."""
import argparse
from datetime import datetime
import fcntl
import json
import os
from pathlib import Path
import sys
import tempfile
import time

import redis_lite


class SnapshotError(ValueError):
    """A diagnostic safe to display without including credentials or raw replies."""


class PendingSnapshot(SnapshotError):
    """A transition or delayed metric may settle on the next read."""


def _series_uint(value, field):
    """Normalize RESP integer, simple string or bulk string without rounding."""
    if type(value) is bytes:
        if not value.isascii():
            raise PendingSnapshot(f'non-ASCII state series {field}')
        value = value.decode('ascii')
    if type(value) is str and 1 <= len(value) <= 19 and value.isascii() and value.isdecimal():
        if str(int(value)) == value:
            return int(value)
    if type(value) is int and 0 <= value < 10**19:
        return value
    raise PendingSnapshot(f'invalid state series {field} ({type(value).__name__})')


def e16_snapshot(env):
    """Bracket the run-number read with matching trigger-builder samples."""
    def read(source, commands):
        prefix = 'E16_' + source + '_'
        host = env[prefix + 'HOST']
        try:
            port, db = int(env[prefix + 'PORT']), int(env[prefix + 'DB'])
            if not host or not 0 < port <= 65535 or db < 0:
                raise ValueError
        except ValueError:
            raise SnapshotError(f'{source}: invalid host, port or database') from None
        try:
            return redis_lite.commands(port, commands, host=host, db=db, timeout=0.25)
        except ValueError:
            raise SnapshotError(f'{source}: malformed Redis response') from None

    heartbeat_key = env.get('E16_HEARTBEAT_HASH', 'metrics:last-update-ns')

    def metrics():
        return read('METRICS', [('HGET', key, 'TrgBuilder-0') for key in
                                ('metrics:state-id', 'metrics:start_time', heartbeat_key)])

    clock = env.get('E16_RUNNING_CLOCK', 'heartbeat')
    if clock not in ('heartbeat', 'timeseries'):
        raise SnapshotError('invalid E16_RUNNING_CLOCK')
    observed = time.time_ns()
    before = metrics()
    number, = read('RUN', [('GET', 'run_info:latest_run_number')])
    use_series = before[0] == b'12' and clock == 'timeseries'
    if use_series:
        try:
            point, = read('METRICS', [('TS.GET', 'ts:TrgBuilder-0:state-id')])
        except redis_lite.RedisError:
            raise PendingSnapshot('TrgBuilder-0 state series unavailable') from None
    state, start, heartbeat = metrics()
    if before[:2] != [state, start]:
        raise PendingSnapshot('state or start_time changed during sampling')
    if state not in (b'11', b'12'):
        label = state.decode() if state and state.isdigit() and len(state) <= 3 else 'missing or invalid'
        raise PendingSnapshot(f'TrgBuilder-0 state-id {label}, expected 11 or 12')
    if number is None:
        raise SnapshotError('run_info:latest_run_number missing')
    if not number.isdigit() or len(number) > 16 or int(number) >= 2**53:
        raise SnapshotError('run_info:latest_run_number invalid or out of range')
    if heartbeat is None:
        raise SnapshotError('TrgBuilder-0 heartbeat missing')
    try:
        if heartbeat_key == 'metrics:last-update-ns':
            if not heartbeat.isdigit():
                raise ValueError
            stamp = int(heartbeat)
        else:
            stamp = int(float(heartbeat) * 1e9)
    except (ValueError, OverflowError):
        raise SnapshotError('TrgBuilder-0 heartbeat has invalid format') from None
    now = time.time_ns()
    # The socket metrics clock can stop in READY. Only attest the time
    # of this successful, bracketed Redis observation in that case.
    if (state == b'11' and env.get('E16_READY_CLOCK') == 'observation'
            and heartbeat_key == 'metrics:last-update-ns' and 10**18 <= stamp <= now):
        stamp = observed
    if use_series:
        # Use the Redis insertion timestamp, never the local read time.
        if not isinstance(point, list) or len(point) != 2:
            raise PendingSnapshot('TrgBuilder-0 state series missing or malformed')
        series_state = _series_uint(point[1], 'state')
        if series_state != int(state):
            raise PendingSnapshot('TrgBuilder-0 state series disagrees with state-id')
        if not 0 < stamp <= now:
            raise PendingSnapshot('TrgBuilder-0 heartbeat invalid or in the future')
        stamp = _series_uint(point[0], 'timestamp') * 1_000_000
        try:
            began = datetime.strptime((start or b'').decode('ascii'), '%Y-%m-%dT%H:%M:%S')
            first_second = int(began.timestamp())
        except (ValueError, OverflowError, OSError):
            raise PendingSnapshot('TrgBuilder-0 RUNNING start time unavailable') from None
        # The start string has only second precision. Skip the ambiguous second.
        if stamp // 1_000_000_000 <= first_second:
            raise PendingSnapshot('TrgBuilder-0 state series not past run start')
    age = now - stamp
    if not 0 <= age <= 3_000_000_000:
        reason = 'future' if age < 0 else 'stale'
        source = 'state series' if use_series else 'heartbeat'
        raise PendingSnapshot(f'TrgBuilder-0 {source} {reason}: age_ns={age}, updated_ns={stamp}, '
                              f'state_id={state.decode()}, run={int(number)}')
    if state == b'12' and not start:
        raise PendingSnapshot('TrgBuilder-0 start_time missing during RUNNING')
    try:
        start_text = start.decode() if start else None
    except UnicodeDecodeError:
        raise SnapshotError('TrgBuilder-0 start_time is not UTF-8') from None
    return {'updated_ns': stamp, 'state': 'RUNNING' if state == b'12' else 'STOPPED',
            'run': int(number), 'start': start_text}


def publish(path, env):
    write_snapshot(path, e16_snapshot(env))


def write_snapshot(path, snapshot, mode=0o644, *, durable=True):
    raw = json.dumps(snapshot).encode()
    if len(raw) > 4096:
        raise ValueError
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.status-', delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(raw)
            stream.flush()
            os.fchmod(stream.fileno(), mode)
            if durable:
                os.fsync(stream.fileno())
            stream.close()
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def check_mount(directory):
    if not directory.is_absolute() or directory.resolve() != directory:
        raise ValueError('use an absolute directory without symlinks')
    os.chdir(directory)
    # Check the actual working directory, including nested and bind mounts.
    fd = os.open('.', os.O_DIRECTORY)
    try:
        lines = Path(f'/proc/self/fdinfo/{fd}').read_text().splitlines()
        mount_id = next(line.split()[1] for line in lines if line.startswith('mnt_id:'))
    finally:
        os.close(fd)
    for line in Path('/proc/self/mountinfo').read_text().splitlines():
        info, fs = line.split(' - ', 1)
        if info.split()[0] == mount_id and fs.split()[0] in ('nfs', 'nfs4'):
            return
    raise ValueError('output directory is not on NFS')


def receive(directory, stream):
    """Accept only fresh snapshots in a private, administrator-selected directory."""
    info = directory.stat()
    if not directory.is_absolute() or directory.resolve() != directory or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError('expected a private directory owned by this account')
    path = directory / 'status.json'
    with (directory / '.receiver.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        previous = 0
        dropped = 0
        while True:
            line = stream.readline(4098)
            if not line:
                if dropped:
                    raise ValueError('stream ended without a fresh replacement')
                return
            if len(line) > 4097 or not line.endswith(b'\n'):
                raise ValueError('invalid frame')
            data = json.loads(line)
            if not isinstance(data, dict) or set(data) != {'updated_ns', 'state', 'run', 'start'}:
                raise ValueError('unexpected fields')
            stamp, run = data['updated_ns'], data['run']
            state, start = data['state'], data['start']
            if type(stamp) is not int or stamp <= 0:
                raise ValueError('invalid timestamp')
            if type(run) is not int or not 0 <= run < 2**53 or state not in ('RUNNING', 'STOPPED'):
                raise ValueError('invalid state or run')
            if start is not None and not isinstance(start, str) or state == 'RUNNING' and not start:
                raise ValueError('invalid start')
            age = time.time_ns() - stamp
            if not 0 <= age <= 3_000_000_000:
                dropped += 1
                if dropped == 1 or dropped % 60 == 0:
                    reason = 'future' if age < 0 else 'stale'
                    print(f'Skipping {reason} sample: age_ns={age}, dropped={dropped}',
                          file=sys.stderr, flush=True)
                continue
            if stamp < previous:
                raise ValueError('out of order')
            if dropped:
                print(f'Fresh samples resumed after {dropped} skipped', file=sys.stderr, flush=True)
                dropped = 0
            # This local cache expires in seconds. Keep atomic replacement
            # without waiting for disk persistence on the SSH read path.
            write_snapshot(path, data, 0o600, durable=False)
            previous = stamp


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path, nargs='?')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--stream', action='store_true', help='emit newline-delimited JSON to stdout')
    mode.add_argument('--receive', action='store_true', help='read snapshots from stdin')
    parser.add_argument('--once', action='store_true')
    args = parser.parse_args()
    try:
        if args.stream != (args.directory is None):
            parser.error('supply a directory only for NFS or receive mode')
        if args.receive:
            if args.once or os.environ.get('SSH_ORIGINAL_COMMAND') != 'e16-status':
                parser.error('expected the e16-status SSH command')
            receive(args.directory, sys.stdin.buffer)
            return 0
        if not args.stream:
            check_mount(args.directory)
    except (OSError, ValueError, StopIteration, RecursionError) as exc:
        parser.error(str(exc))
    skipped = 0
    last_stamp = 0
    while True:
        began = time.monotonic()
        try:
            if args.stream:
                sample = e16_snapshot(os.environ)
                # READY observations and process metrics use different clocks.
                if sample['updated_ns'] < last_stamp:
                    raise PendingSnapshot('timestamp precedes the last published snapshot')
                print(json.dumps(sample), flush=True)
                last_stamp = sample['updated_ns']
                if skipped:
                    print(f'Publishing resumed after {skipped} skipped', file=sys.stderr, flush=True)
                    skipped = 0
            else:
                publish(Path('status.json'), os.environ)
        except BrokenPipeError:
            return 1
        except (OSError, ValueError, KeyError, TypeError, OverflowError, redis_lite.RedisError) as exc:
            detail = str(exc) if isinstance(exc, SnapshotError) else type(exc).__name__
            if args.stream and not args.once and isinstance(exc, PendingSnapshot):
                skipped += 1
                if skipped == 1 or skipped % 60 == 0:
                    print(f'Skipping snapshot ({skipped}): {detail}', file=sys.stderr, flush=True)
            else:
                print('No snapshot published:', detail, file=sys.stderr)
                if args.once or args.stream:
                    return 1
        if args.once:
            return 0
        time.sleep(max(0.1, began + 1 - time.monotonic()))


if __name__ == '__main__':
    sys.exit(main())
