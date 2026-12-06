"""Expose diagnostics from a separate, explicitly configured unfiltered HBF observer."""
from ipaddress import IPv4Address
import json
import math
from pathlib import Path
import time

COUNTERS = ('observed', 'duplicates', 'missing', 'late', 'recovered', 'discontinuities',
            'abandoned_pending', 'invalid_frames')


def render_heartbeat(path, boards, metric):
    prefix = 'e88_amaneq_heartbeat_'
    enabled = int(bool(path))
    out = [f'# TYPE {prefix}enabled gauge', f'{prefix}enabled {enabled}']
    if not path:
        return '\n'.join(out) + '\n'
    try:
        data = json.loads(Path(path).read_text())
        if data.get('schema') != 1 or data.get('status') not in ('running', 'done', 'error'):
            raise ValueError('unknown heartbeat diagnostics schema/status')
        updated = data['updated_unix']
        if not isinstance(updated, (int, float)) or not math.isfinite(updated) or updated > time.time() + 5:
            raise ValueError('invalid heartbeat update time')
        streams = data['streams']
        if not isinstance(streams, dict):
            raise ValueError('invalid heartbeat stream table')
        names = {str(int(IPv4Address(ip))): board for board, (ip, slots) in boards.items()}
        rows = []
        for fem, counts in streams.items():
            if str(int(fem)) != fem or not 0 <= int(fem) < 2**32:
                raise ValueError('invalid FEM ID')
            board = names.get(fem, 'FEM-' + fem)
            for key in (*COUNTERS, 'pending'):
                value = counts[key]
                if type(value) is not int or value < 0:
                    raise ValueError('invalid counter')
                rows.append((key, value, board))
            last = counts.get('last_seen')
            if last is not None:
                if not isinstance(last, (int, float)) or not math.isfinite(last) or last > time.time() + 5:
                    raise ValueError('invalid observation time')
                rows.append(('last_seen_age_seconds', max(0, time.time() - last), board))
        out += [f'# TYPE {prefix}source_ok gauge', f'{prefix}source_ok 1',
                f'# TYPE {prefix}source_running gauge', f'{prefix}source_running {int(data["status"] == "running")}',
                f'# TYPE {prefix}source_error gauge', f'{prefix}source_error {int(data["status"] == "error")}',
                f'# TYPE {prefix}source_age_seconds gauge', f'{prefix}source_age_seconds {max(0, time.time()-updated)}']
        out.append(f'# TYPE {prefix}stream_seen gauge')
        out.extend(metric(prefix + 'stream_seen', int(streams.get(fem, {}).get('observed', 0) > 0), board=board) for fem, board in names.items())
        for key in (*COUNTERS, 'pending', 'last_seen_age_seconds'):
            name = prefix + key + ('_total' if key in COUNTERS else '')
            out.append(f'# TYPE {name} ' + ('counter' if key in COUNTERS else 'gauge'))
            out.extend(metric(name, value, board=board) for kind, value, board in rows if kind == key)
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        out += [f'# TYPE {prefix}source_ok gauge', f'{prefix}source_ok 0']
    return '\n'.join(out) + '\n'
