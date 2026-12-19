"""Share the controller's LATEST selection and validation with the session launcher."""
import json
import os
from pathlib import Path

import redis_lite

COMMENT_KEY = 'run_info:run_comment'
COMMENT_BYTES = 255  # FileSink header and trailer field, including a trailing NUL
RECOVERY_BASE = 'E88_RECOVERY_COMMENT_BASE'


def latest_entry(base, name):
    """Newest record (by its time) of the files <base>/*/<name> (one JSON object per line), or None."""
    best = None
    for path in Path(base).glob('*/' + name):
        try:
            lines = path.read_text().splitlines()
        except OSError:
            continue
        for line in reversed(lines):
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict) and (best is None or entry.get('time', 0) > best.get('time', 0)):
                best = entry
            break
    return best


def clean_comment(text):
    """One line of at most 255 bytes (UTF-8); line breaks and tabs become spaces, other control characters are refused."""
    text = ' '.join(text.replace('\t', ' ').splitlines()).strip()
    if any(ord(c) < 32 or ord(c) == 127 for c in text):
        raise ValueError('the comment contains control characters')
    if len(text.encode()) > COMMENT_BYTES:
        raise ValueError(f'the comment is longer than {COMMENT_BYTES} bytes ({len(text.encode())})')
    return text


def session_environment(config, base, recovering):
    # Pass only a locator, never the text in a shell command or process arguments.
    env = {**os.environ, **config}
    env.pop(RECOVERY_BASE, None)
    if recovering:
        env[RECOVERY_BASE] = str(Path(base).resolve())
    return env


def restore_latest(base, port):
    """Seed only a recovered session, before webctl or any device can start."""
    if not base:
        return
    entry = latest_entry(base, 'run-comments.jsonl')
    if entry is None:
        return
    text = entry.get('comment')
    if not isinstance(text, str):
        raise ValueError('Invalid latest run comment')
    value = clean_comment(text).encode()
    if (redis_lite.command(port, 'SET', COMMENT_KEY, value) != 'OK'
            or redis_lite.command(port, 'GET', COMMENT_KEY) != value):
        raise RuntimeError('Cannot confirm restored run comment')
