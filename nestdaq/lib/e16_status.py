"""Read trigger-builder metrics and publish one atomic snapshot per second."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import sys
import tempfile
import time

import redis_lite


def e16_snapshot(env):
    """Bracket the run-number read with matching trigger-builder samples."""
    def read(source, commands):
        prefix = 'E16_' + source + '_'
        host = env[prefix + 'HOST']
        port, db = int(env[prefix + 'PORT']), int(env[prefix + 'DB'])
        if not host or not 0 < port <= 65535 or db < 0:
            raise ValueError
        return redis_lite.commands(port, commands, host=host, db=db, timeout=0.25)

    heartbeat_key = env.get('E16_HEARTBEAT_HASH', 'metrics:last-update-ns')

    def metrics():
        return read('METRICS', [('HGET', key, 'TrgBuilder-0') for key in
                                ('metrics:state-id', 'metrics:start_time', heartbeat_key)])

    before = metrics()
    number, = read('RUN', [('GET', 'run_info:latest_run_number')])
    state, start, heartbeat = metrics()
    if before[:2] != [state, start] or not number or not number.isdigit():
        raise ValueError
    if heartbeat_key == 'metrics:last-update-ns':
        if not heartbeat or not heartbeat.isdigit() or not 0 <= time.time_ns() - int(heartbeat) <= 3_000_000_000:
            raise ValueError
    elif not 0 <= time.time() - float(heartbeat) <= 3:
        raise ValueError
    if state == b'12' and not start:
        raise ValueError
    if int(number) >= 2**53:
        raise ValueError
    return {'updated_ns': int(heartbeat) if heartbeat_key == 'metrics:last-update-ns' else int(float(heartbeat) * 1e9),
            'state': {b'11': 'STOPPED', b'12': 'RUNNING'}[state],
            'run': int(number), 'start': start.decode() if start else None}


def publish(path, env):
    write_snapshot(path, e16_snapshot(env))


def write_snapshot(path, snapshot, mode=0o644):
    raw = json.dumps(snapshot).encode()
    if len(raw) > 4096:
        raise ValueError
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.status-', delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(raw)
            stream.flush()
            os.fchmod(stream.fileno(), mode)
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
        while True:
            line = stream.readline(4098)
            if not line:
                return
            if len(line) > 4097 or not line.endswith(b'\n'):
                raise ValueError('invalid frame')
            data = json.loads(line)
            if not isinstance(data, dict) or set(data) != {'updated_ns', 'state', 'run', 'start'}:
                raise ValueError('unexpected fields')
            stamp, run = data['updated_ns'], data['run']
            state, start = data['state'], data['start']
            if type(stamp) is not int or not 0 <= time.time_ns() - stamp <= 3_000_000_000:
                raise ValueError('stale sample')
            if type(run) is not int or not 0 <= run < 2**53 or state not in ('RUNNING', 'STOPPED'):
                raise ValueError('invalid state or run')
            if start is not None and not isinstance(start, str) or state == 'RUNNING' and not start:
                raise ValueError('invalid start')
            if stamp < previous:
                raise ValueError('out of order')
            write_snapshot(path, data, 0o600)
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
    while True:
        began = time.monotonic()
        try:
            if args.stream:
                print(json.dumps(e16_snapshot(os.environ)), flush=True)
            else:
                publish(Path('status.json'), os.environ)
        except BrokenPipeError:
            return 1
        except (OSError, ValueError, KeyError, TypeError, OverflowError, redis_lite.RedisError) as exc:
            print('No snapshot published:', type(exc).__name__, file=sys.stderr)
            if args.once or args.stream:
                return 1
        if args.once:
            return 0
        time.sleep(max(0.1, began + 1 - time.monotonic()))


if __name__ == '__main__':
    sys.exit(main())
