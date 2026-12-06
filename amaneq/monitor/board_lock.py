"""One nonblocking lock for collector threads and cooperating local/NFS processes."""
from contextlib import contextmanager
import fcntl
import os
import threading

_LOCAL = {}


@contextmanager
def board_access_lock(path):
    # POSIX locks are process-wide: closing ANY descriptor for this inode releases
    # them. Serialize our own threads before opening it, including busy attempts.
    guard = _LOCAL.setdefault(os.path.realpath(path), threading.Lock())
    if not guard.acquire(blocking=False):
        raise BlockingIOError('board lock busy in another collector thread')
    try:
        with open(path, 'a+') as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.lockf(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
    finally:
        guard.release()
