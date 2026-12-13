"""Manage a single status stream with user cron and a host-local flock."""
import argparse
import contextlib
import fcntl
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
MARKER = '# e16-status-sender'
STATE = Path('/tmp') / f'e16-status-{os.getuid()}'
DISABLED = HERE / '.disabled'


def secure_state():
    STATE.mkdir(mode=0o700, exist_ok=True)
    info = STATE.lstat()
    if STATE.resolve() != STATE or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RuntimeError('unsafe local lock directory')


@contextlib.contextmanager
def lock(name):
    with (STATE / name).open('a') as fp:
        try:
            fcntl.flock(fp, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True


def current():
    proc = subprocess.run(['crontab', '-l'], capture_output=True, env=dict(os.environ, LC_ALL='C'))
    if proc.returncode == 0:
        return proc.stdout
    if proc.returncode == 1 and re.fullmatch(rb'no crontab for [^\n]+\n?', proc.stderr):
        return b''
    raise RuntimeError('cannot read crontab; no changes made')


def edit(enable):
    script = HERE / 'cron_sender.py'
    if not re.fullmatch(r'/[a-zA-Z0-9_./-]+', str(script)):
        raise RuntimeError('unsupported cron path')
    entry = f'* * * * * /usr/bin/python3 -B {script} tick {MARKER}'.encode()
    old = current()
    matches = [line for line in old.splitlines() if line.rstrip().endswith(MARKER.encode())]
    if matches and matches != [entry]:
        raise RuntimeError('another sender entry exists; inspect crontab -l')
    if enable and not matches:
        new = old + (b'\n' if old and not old.endswith(b'\n') else b'') + entry + b'\n'
    elif not enable and matches:
        new = b''.join(line for line in old.splitlines(keepends=True) if line.rstrip() != entry)
    else:
        new = old
    if new != old:
        if current() != old:
            raise RuntimeError('crontab changed; retry')
        subprocess.run(['crontab', '-'], input=new, check=True)
    if enable:
        DISABLED.unlink(missing_ok=True)
    else:
        DISABLED.touch()


def supervise(producer, receiver, env, log):
    children = []
    try:
        src = subprocess.Popen(producer, cwd=HERE, stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=log, env=env)
        children.append(src)
        dst = subprocess.Popen(receiver, cwd=HERE, stdin=src.stdout, stdout=subprocess.DEVNULL,
                               stderr=log)
        children.append(dst)
        src.stdout.close()
        while not DISABLED.exists():
            if any(child.poll() is not None for child in children):
                return 1
            time.sleep(1)
        return 0
    finally:
        for child in children:
            if child.poll() is None:
                child.terminate()
        for child in children:
            try:
                child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


def tick(config):
    with lock('stream.lock') as acquired:
        if not acquired or DISABLED.exists():
            return 0
        path = STATE / 'sender.log'
        if path.exists() and path.stat().st_size > 1024 * 1024:
            path.replace(STATE / 'sender.log.1')
        with path.open('a', buffering=1) as log:
            print(time.strftime('%FT%T%z'), 'starting', file=log)
            env = dict(os.environ, **config['redis'])
            producer = ['/usr/bin/python3', '-B', str(HERE / 'e16_status.py'), '--stream']
            receiver = ['/usr/bin/ssh', '-T', '-oBatchMode=yes', '-oIdentitiesOnly=yes',
                        '-oStrictHostKeyChecking=yes', '-oControlPath=none', '-oClearAllForwardings=yes',
                        '-oConnectTimeout=8', '-oServerAliveInterval=5', '-oServerAliveCountMax=2',
                        '-i', str(Path.home() / '.ssh/e16-status'), '--', config['destination'], 'e16-status']
            rc = supervise(producer, receiver, env, log)
            print(time.strftime('%FT%T%z'), 'stopped', rc, file=log)
            return rc


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['install', 'remove', 'status', 'tick'])
    action = parser.parse_args().action
    config = json.loads((HERE / 'sender.json').read_text())
    if (socket.gethostname().split('.')[0] != config['host'] or os.getuid() != config['uid']):
        parser.error('wrong sender host or account')
    if action in ('install', 'tick'):
        if not all((HERE / item).is_file() for item in ('e16_status.py', 'redis_lite.py')):
            parser.error('incomplete sender directory')
        if not (Path.home() / '.ssh/e16-status').is_file():
            parser.error('missing dedicated SSH key')
        required = {f'E16_{src}_{key}' for src in ('RUN', 'METRICS') for key in ('HOST', 'PORT', 'DB')}
        if not required.issubset(config['redis']) or not all(
                k.startswith('E16_') and isinstance(v, str) for k, v in config['redis'].items()):
            parser.error('invalid Redis settings')
    secure_state()
    if action == 'tick':
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
        return tick(config)
    if action == 'status':
        with lock('stream.lock') as free:
            print('stream:', 'idle' if free else 'locked')
        print('cron:', 'registered' if MARKER.encode() in current() else 'absent')
        print('log:', STATE / 'sender.log')
        return 0
    with lock('edit.lock') as acquired:
        if not acquired:
            parser.error('another cron edit is in progress')
        edit(action == 'install')
    print('Scheduled for the next minute.' if action == 'install' else 'Removed; stopping the managed stream.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
