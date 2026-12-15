"""One run list entry (YAML) per run, written by the DAQ controller, with a snapshot of the configuration actually used.

Layout under <data-dir>/runlist/:
  run000123.yaml          the run list entry. Created when RUN starts (record.status PARTIAL) and completed when the
                          run stops (COMPLETE). Written to a temporary file and renamed, so a crash never leaves a
                          broken file. An existing entry is never overwritten.
  run000123.snapshot/     the configuration files themselves (setup, E88 parameter files, run settings, HUL trigger
                          parameter files, the session Redis topology and parameters), each with its SHA-256 in the entry.

The fields follow the run list template of the analysis side (schema_version 1: run, beamtime, trigger, daq, file, quality,
record). A value that is not known is the string UNBOUND, never empty and never a guess. Fields that the shift writes
(run type, beam time kind, quality) stay UNBOUND here. Failing to record never stops a run: problems are listed in
record.problems.

The session writes <output>/session-context.json at its start (what the controller knows); the RUN and STOP hooks
read it, so that one process per event can build the entry.
"""
import hashlib
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

import redis_lite

UNBOUND = 'UNBOUND'
SCHEMA_VERSION = 1
JST = timezone(timedelta(hours=9))
CONTEXT = 'session-context.json'
ACTIVE = '.daq-active'          # in the data directory: a run is being taken (see mark_active)
ACTIVE_MAX_AGE = 24 * 3600      # an older mark is taken as left over by a crashed session and ignored


def now_iso():
    return datetime.now(JST).isoformat(timespec='seconds')


def sha256_file(path, chunk=1 << 20, pause=None, every=256):
    """SHA-256 of a file. With pause, call it before the first block and then every `every` blocks (it may sleep)."""
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        n = 0
        while True:
            if pause is not None and n % every == 0:
                pause()
            block = f.read(chunk)
            if not block:
                break
            h.update(block)
            n += 1
    return h.hexdigest()


def write_yaml_atomic(path, data, overwrite=True):
    path = Path(path)
    if not overwrite and path.exists():
        raise FileExistsError(str(path))
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f'.{path.name}.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w') as f:
            yaml.safe_dump(data, f, sort_keys=False, allow_unicode=True, default_flow_style=False)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def runlist_dir(data_dir):
    return Path(data_dir) / 'runlist'


def entry_path(data_dir, run_number):
    return runlist_dir(data_dir) / f'run{int(run_number):06d}.yaml'


def snapshot_dir(data_dir, run_number):
    return runlist_dir(data_dir) / f'run{int(run_number):06d}.snapshot'


def new_record(run_number, series=None):
    """The run list template of the analysis side, every value UNBOUND."""
    u = UNBOUND
    return {
        'schema_version': SCHEMA_VERSION,
        'run_id': f'run-{series}-{int(run_number):06d}' if series else f'run-{int(run_number):06d}',
        'run': {'run_number': int(run_number), 'daq_controller_run_id': u, 'start_time': u, 'stop_time': u, 'stop_reason': u,
                'operator': u, 'run_type': u},
        'beamtime': {'kind': u, 'e16_run_number': u,
                     'beam': {'momentum_gev': u, 'particle': u, 'intensity_per_spill': u, 'spill_cycle_s': u}, 'target': u},
        'trigger': {'e88_trigger_to_e16': u, 'e88_trigger_recorded': u, 'e16_trigger_timing_recorded': u, 'final_coin': u,
                    'logic': u, 'calibration_trigger': u, 'e16_busy_veto': u,
                    'hul_trigger': {'firmware': u, 'software_commit': u, 'param_file': u, 'param_sha256': u, 'nimout': u,
                                    'register_param': {'file': u, 'sha256': u, 'written_at': u, 'result': u}},
                    'hul_mtx': {'used': u, 'firmware': u, 'table_file': u, 'table_sha256': u}},
        'daq': {'nestdaq_config': u, 'max_hbf': u, 'mode': u, 'samplers': [], 'receiver': {'firmware': u, 'b2tt_record_version': u},
                'channel_map_version': u, 'slow_control_snapshot': u, 'side_filter': u, 'software': u},
        'release': u,
        'snapshot': {},
        'file': {'locator': u, 'sha256': u, 'size_bytes': u},
        'file_scan': u,
        'quality': {'status': u, 'online_qa': u, 'problems': [], 'comments': u},
        'record': {'created_by': u, 'created_at': u, 'status': 'PARTIAL', 'session': u, 'problems': [], 'edits': []},
    }


def fem_id(ip):
    try:
        a, b, c, d = (int(x) for x in str(ip).split('.'))
        return (a << 24) | (b << 16) | (c << 8) | d
    except ValueError:
        return UNBOUND


def compact_release(release):
    """The release information without repeating every changed file in the problems."""
    out = dict(release)
    changes = [p for p in release.get('problems', []) if p.startswith('local change:')]
    out['problems'] = [p for p in release.get('problems', []) if not p.startswith('local change:')]
    if changes:
        out['problems'].append(f'{len(changes)} local change(s), listed in changes')
    return out


def no_nulls(obj):
    """None becomes UNBOUND everywhere (the run list has no empty values)."""
    if isinstance(obj, dict):
        return {k: no_nulls(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [no_nulls(v) for v in obj]
    return UNBOUND if obj is None else obj


def e88param_selection(index, run_number):
    """(series, [(kind, file)]) of the rows of an E88 parameter index that cover the run number (the index itself first)."""
    index = Path(index)
    series, files = UNBOUND, [('index', index)]
    for line in index.read_text().splitlines():
        m = re.match(r'#!\s*run_series\s+(\S+)', line)
        if m:
            series = m.group(1)
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        fields = line.split()
        if len(fields) >= 5 and fields[1].isdigit() and fields[2].isdigit() and int(fields[1]) <= run_number <= int(fields[2]):
            files.append((fields[0], index.parent / fields[4]))
    return series, files


def snapshot(dest, files):
    """Copy {label: path} into dest. Returns {label: {file, sha256, bytes, source}} and a list of problems."""
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    out, problems = {}, []
    for label, path in files.items():
        try:
            path = Path(path)
            name = re.sub(r'[^A-Za-z0-9._-]', '_', label)
            target = dest / (name if name.endswith(path.suffix) else name + path.suffix)
            shutil.copyfile(path, target)
            out[label] = {'file': target.name, 'sha256': sha256_file(target), 'bytes': target.stat().st_size, 'source': str(path)}
        except OSError as exc:
            problems.append(f'snapshot {label}: {exc}')
    return out, problems


def redis_snapshot(port):
    """Topology and parameters of the session Redis (db 0 daq_service:topology:* and run_info:*, db 2 parameters:*) as JSON-able data."""
    def dump(db, pattern):
        keys = sorted(k.decode() for k in redis_lite.commands(port, [['KEYS', pattern]], db=db)[0])
        queries = []
        for k in keys:
            queries.append(['TYPE', k])
        types = redis_lite.commands(port, queries, db=db) if queries else []
        data = {}
        for k, t in zip(keys, types):
            if t == 'string':
                v = redis_lite.commands(port, [['GET', k]], db=db)[0]
                data[k] = v.decode(errors='replace') if v is not None else None
            elif t == 'hash':
                flat = redis_lite.commands(port, [['HGETALL', k]], db=db)[0]
                data[k] = {flat[i].decode(): flat[i + 1].decode(errors='replace') for i in range(0, len(flat), 2)}
            else:
                data[k] = f'<{t}>'
        return data
    return {'db0': {**dump(0, 'daq_service:topology:*'), **dump(0, 'run_info:*')}, 'db2': dump(2, 'parameters:*')}


def nimout(path):
    """{1: signal, ...} from a NIM output parameter file."""
    out = {}
    for line in Path(path).read_text(errors='replace').splitlines():
        m = re.match(r'\s*IOM::NIMOUT(\d+)\s+(\d+)', line)
        if m and not line.lstrip().startswith('#'):
            out[int(m.group(1))] = int(m.group(2))
    return out or UNBOUND


def hul_state(state_dir):
    """Latest trgctl.py write of each kind: {kind: state dict} (see trgctl.py --state-dir)."""
    states = {}
    for kind in ('register', 'nimio'):
        p = Path(state_dir) / f'last-{kind}.json'
        if p.is_file():
            try:
                states[kind] = json.loads(p.read_text())
            except ValueError:
                pass
    return states


def mark_active(data_dir, session):
    """Mark in the data directory that a run is being taken (written by the RUN hook before the data flow starts).

    Processes that read the data disk (the run file hasher of this module, and anything else that looks at the mark)
    pause while it is there, so that the run is written at the full speed of the disk. It is removed when the run file
    of the run is closed (by the hasher), when a run ends without a run file, and when the session ends."""
    data_dir = Path(data_dir)
    info = {'token': os.urandom(8).hex(), 'session': str(session), 'host': socket.gethostname(), 'time': time.time(),
            'time_iso': now_iso()}
    fd, tmp = tempfile.mkstemp(dir=data_dir, prefix='.daq-active.', suffix='.tmp')
    with os.fdopen(fd, 'w') as f:
        json.dump(info, f)
    os.chmod(tmp, 0o644)
    os.replace(tmp, data_dir / ACTIVE)
    return info


def daq_active(data_dir, max_age=ACTIVE_MAX_AGE):
    """The mark of mark_active, or None (no mark, unreadable, or older than max_age)."""
    try:
        info = json.loads((Path(data_dir) / ACTIVE).read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(info, dict) or time.time() - info.get('time', 0) > max_age:
        return None
    return info


def clear_active(data_dir, token=None, session=None):
    """Remove the mark if it is the one given (by token or session); a newer mark (the next run) is left. Returns
    whether it was removed."""
    info = daq_active(data_dir, max_age=float('inf'))
    if info is None or (token is not None and info.get('token') != token) \
            or (session is not None and info.get('session') != str(session)):
        return False
    try:
        (Path(data_dir) / ACTIVE).unlink()
    except FileNotFoundError:
        return False
    return True


def load_context(output):
    return json.loads((Path(output) / CONTEXT).read_text())


def write_context(output, context):
    Path(output, CONTEXT).write_text(json.dumps(context, indent=2) + '\n')


def _read_redis_text(port, key):
    try:
        v = redis_lite.command(port, 'GET', key)
        return v.decode(errors='replace') if v is not None else None
    except Exception:  # noqa: BLE001 - a missing value must not stop the run
        return None


def exported_e16_run():
    """Sample the local export at RUN only. Never contact the status sender."""
    path = os.environ.get('E16_STATUS_FILE')
    if os.environ.get('E16_SOURCE') != 'export' or not path:
        return UNBOUND
    try:
        def opener(name, flags):
            return os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK)

        with open(path, 'rb', opener=opener) as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > 4096:
                return UNBOUND
            data = json.loads(stream.read(4097))
        now = time.time_ns()
        run, stamp = data['run'], data['updated_ns']
        if (type(stamp) is int and all(0 <= now - t <= 3_000_000_000 for t in (stamp, info.st_mtime_ns))
                and data['state'] == 'RUNNING' and isinstance(data['start'], str) and data['start']
                and type(run) is int and 0 <= run < 2**53):
            return run
    except (OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
        pass
    return UNBOUND


def start(context, run_number, redis_port=None, comment=None):
    """Create the entry of a run (PARTIAL) and its snapshot. Returns (path, problems). Never raises for recording problems."""
    data_dir = Path(context['data_dir'])
    path = entry_path(data_dir, run_number)
    problems = []
    series, e88files = (UNBOUND, [])
    if context.get('e88_param'):
        try:
            series, e88files = e88param_selection(context['e88_param'], int(run_number))
        except OSError as exc:
            problems.append(f'e88 parameter index: {exc}')
    rec = new_record(run_number, None if series == UNBOUND else series)
    rec['run']['start_time'] = now_iso()
    rec['run']['_started_epoch'] = time.time()
    rec['beamtime']['e16_run_number'] = exported_e16_run()
    release = context.get('release') or UNBOUND
    rec['release'] = compact_release(release) if isinstance(release, dict) else release
    boards, preflight = {}, {}
    if context.get('preflight'):
        try:
            preflight = json.loads(Path(context['preflight']).read_text())
            boards = preflight.get('boards', {})
        except (OSError, ValueError) as exc:
            problems.append(f'preflight: {exc}')
    for svc, src in (context.get('sources') or {}).items():
        board = boards.get(src.get('key'), {})
        role = (preflight.get('roles') or {}).get(src.get('key')) or UNBOUND
        rec['daq']['samplers'].append({
            'service': svc, 'fem_id': fem_id(src.get('endpoint')), 'ip': src.get('endpoint', UNBOUND), 'role': role,
            'tdc_type': src.get('tdc_type', UNBOUND),
            'firmware': f"0x{board['identity']:08x}" if isinstance(board.get('identity'), int) else UNBOUND,
            'link_ready': board.get('ready', UNBOUND),
            'mezzanines': (preflight.get('mezzanines') or {}).get(src.get('key')) or UNBOUND})  # version and control register; bypass and ToT filter registers are not read back yet
    rec['daq']['max_hbf'] = context.get('max_hbf', UNBOUND)
    rec['daq']['mode'] = context.get('mode', UNBOUND)
    rec['daq']['software'] = context.get('software') or UNBOUND
    rel = release if isinstance(release, dict) else {}
    rec['record']['created_by'] = f"{context.get('tool', 'runrecord')} ({rel.get('tag') or rel.get('commit') or UNBOUND})"
    rec['record']['created_at'] = now_iso()
    rec['record']['session'] = context.get('session', UNBOUND)
    files = {}
    if context.get('manifest'):
        files['setup'] = context['manifest']
    for kind, p in e88files:
        files[f'e88param-{kind}' if kind != 'index' else 'e88param-index'] = p
        if kind == 'channel_map':
            rec['daq']['channel_map_version'] = Path(p).name
    settings = context.get('side_filter', {}) or {}
    if settings.get('run_settings') and Path(settings['run_settings']).is_file():
        files['run-settings'] = settings['run_settings']
        rec['daq']['side_filter'] = {'kind_at_start': UNBOUND, 'suffix': settings.get('suffix', UNBOUND)}
        try:
            for line in Path(settings['run_settings']).read_text().splitlines():
                k, _, v = line.partition(' ')
                if k in ('kind', 'prescale'):
                    rec['daq']['side_filter'][f'{k}_at_start' if k == 'kind' else 'prescale_at_start'] = v.strip()
        except OSError:
            pass
    hul = hul_state(context['hul_state']) if context.get('hul_state') else {}
    for kind, st in hul.items():
        if st.get('param_copy') and Path(st['param_copy']).is_file():
            files[f'hul-{kind}-param'] = st['param_copy']
    snap_dir = snapshot_dir(data_dir, run_number)
    snap, snap_problems = snapshot(snap_dir, files)
    problems += snap_problems
    if redis_port:
        try:
            blob = json.dumps(redis_snapshot(redis_port), indent=2, sort_keys=True).encode()
            (snap_dir / 'redis.json').write_bytes(blob)
            snap['redis'] = {'file': 'redis.json', 'sha256': hashlib.sha256(blob).hexdigest(), 'bytes': len(blob),
                             'source': 'session Redis (topology, run_info, parameters)'}
            rec['daq']['nestdaq_config'] = {'snapshot': 'redis', 'sha256': snap['redis']['sha256']}
        except Exception as exc:  # noqa: BLE001
            problems.append(f'redis snapshot: {exc}')
    if preflight:
        blob = json.dumps(preflight, indent=2, sort_keys=True).encode()
        (snap_dir / 'preflight.json').write_bytes(blob)
        snap['preflight'] = {'file': 'preflight.json', 'sha256': hashlib.sha256(blob).hexdigest(), 'bytes': len(blob),
                             'source': context['preflight']}
    rec['snapshot'] = snap
    h = rec['trigger']['hul_trigger']
    h['firmware'] = (preflight.get('hul_trigger') or {}).get('version', UNBOUND)
    h['software_commit'] = rel.get('submodules', {}).get('hul/trigger/hul-trigger', UNBOUND)
    if 'register' in hul:
        st = hul['register']
        h['register_param'] = {'file': Path(st.get('param_source', UNBOUND)).name, 'sha256': st.get('param_sha256', UNBOUND),
                               'written_at': st.get('time_iso', UNBOUND), 'result': st.get('result', UNBOUND)}
    if 'nimio' in hul:
        st = hul['nimio']
        h['param_file'] = Path(st.get('param_source', UNBOUND)).name
        h['param_sha256'] = st.get('param_sha256', UNBOUND)
        if st.get('param_copy') and Path(st['param_copy']).is_file():
            h['nimout'] = nimout(st['param_copy'])
    if comment is None and redis_port:
        comment = _read_redis_text(redis_port, 'run_info:run_comment')
    if comment:
        rec['quality']['comments'] = comment
    rec['record']['problems'] = problems
    runlist_dir(data_dir).mkdir(parents=True, exist_ok=True)
    try:
        write_yaml_atomic(path, no_nulls(rec), overwrite=False)
    except FileExistsError:
        problems.append(f'{path.name} already exists; not overwritten')
        return None, problems
    return path, problems


REQUIRED_DAQ = [('run', 'start_time'), ('run', 'stop_time'), ('run', 'stop_reason'), ('file', 'locator')]


def missing_required(rec):
    """Required fields still UNBOUND (DC-06): a warning list, not an error."""
    out = [f'{a}.{b}' for a, b in REQUIRED_DAQ if rec.get(a, {}).get(b) in (UNBOUND, None)]
    if not rec['daq']['samplers']:
        out.append('daq.samplers')
    if not isinstance(rec.get('release'), dict):
        out.append('release')
    return out


def finish(context, run_number, reason='normal', hash_inline=False):
    """Complete the entry of a run (COMPLETE). Returns (path, problems). The SHA-256 of a large run file is computed
    by a detached process (lowest priority) that rewrites the entry when the file is closed, reading it only while no
    other run is written."""
    data_dir = Path(context['data_dir'])
    path = entry_path(data_dir, run_number)
    problems = []
    if not path.is_file():
        return None, [f'{path.name} not found']
    rec = yaml.safe_load(path.read_text())
    if rec['record'].get('status') == 'COMPLETE':
        return path, []
    active = daq_active(data_dir)
    token = active.get('token') if active and active.get('session') == str(context.get('session')) else None
    rec['run']['stop_time'] = now_iso()
    rec['run']['stop_reason'] = reason
    started = rec['run'].pop('_started_epoch', None)
    if started:
        rec['run']['duration_s'] = round(time.time() - started, 1)
    run_file = data_dir / f'run{int(run_number):06d}.dat'
    if run_file.is_file():
        # The FileSink writes the trailer and closes the file a moment after STOP: size and SHA-256 are filled in when it has.
        rec['file'] = {'locator': f'{socket.gethostname()}:{run_file}', 'sha256': UNBOUND, 'size_bytes': UNBOUND, 'sha256_state': 'pending'}
    elif context.get('no_file'):
        rec['file'] = {'locator': 'none (--no-file)', 'sha256': 'none', 'size_bytes': 0}
    else:
        problems.append(f'run file {run_file.name} not found')
    sc = (context.get('side_filter') or {}).get('suffix')
    if sc:
        summary = data_dir / f'run{int(run_number):06d}_{sc}.summary.json'
        if summary.is_file():
            try:
                s = json.loads(summary.read_text())
                keep = {k: s[k] for k in ('filter', 'prescale_factor', 'received', 'kept', 'prescaled', 'sc_pass', 'sc_mrpc_pass',
                                          'trigger_pass', 'malformed_kept', 'send_failed') if k in s}
                rec['daq']['side_filter'] = {**(rec['daq']['side_filter'] if isinstance(rec['daq']['side_filter'], dict) else {}),
                                             'summary': keep, 'summary_file': summary.name}
            except ValueError as exc:
                problems.append(f'filter summary: {exc}')
    rec['record']['problems'] = list(rec['record'].get('problems', [])) + problems
    missing = missing_required(rec)
    rec['record']['missing_required'] = missing
    rec['record']['status'] = 'COMPLETE'
    write_yaml_atomic(path, no_nulls(rec))
    if not run_file.is_file():
        if token:
            clear_active(data_dir, token=token)
    else:
        if hash_inline:
            hash_run_file(path, active_token=token)
        else:
            # Lowest CPU and disk priority: the hasher reads the whole run file again while the DAQ may be writing.
            # It also removes the run mark once the FileSink has closed the file (the end of the writing of this run).
            command = [sys.executable, str(Path(__file__).resolve()), 'hash', str(path)] + (['--active-token', token] if token else [])
            if shutil.which('ionice'):
                command = ['ionice', '-c3'] + command
            subprocess.Popen(command, start_new_session=True, preexec_fn=lambda: os.nice(19),
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return path, problems + [f'missing: {x}' for x in missing]


def fd_writes(fd):
    """Whether the open file /proc/PID/fd/N was opened for writing (O_WRONLY or O_RDWR in /proc/PID/fdinfo/N)."""
    fd = Path(fd)
    for line in (fd.parent.parent / 'fdinfo' / fd.name).read_text().splitlines():
        if line.startswith('flags:'):
            return int(line.split()[1], 8) & (os.O_WRONLY | os.O_RDWR) != 0
    return False


def open_files(match, writing=False):
    """Paths that a process of this user has open (with writing, open for writing) and for which match(path) is true
    (a process of another user cannot be looked at)."""
    found = set()
    for fd_dir in Path('/proc').glob('[0-9]*/fd'):
        try:
            for fd in fd_dir.iterdir():
                try:
                    target = os.readlink(fd)
                    if match(target) and (not writing or fd_writes(fd)):
                        found.add(target)
                except OSError:
                    continue  # the file was closed meanwhile
        except OSError:
            continue
    return found


def is_open(path, writing=False):
    """Whether any process of this user has the file open (with writing, open for writing)."""
    path = str(path)
    return bool(open_files(lambda target: target == path, writing=writing))


def other_run_open(run_file):
    """Whether a process of this user writes a run file (runNNNNNN*.dat) of another run in the same directory:
    a run is in progress. Only files open for writing count: the hashers of other runs read their run files, and
    counting those made the hashers of two runs wait for each other for ever."""
    run_file = Path(run_file)
    prefix, own = str(run_file.parent) + os.sep, run_file.name[:9]
    def match(target):
        name = target[len(prefix):]
        return target.startswith(prefix) and re.fullmatch(r'run\d{6}.*\.dat', name) is not None and name[:9] != own
    return bool(open_files(match, writing=True))


def hash_run_file(entry, poll=1.0, timeout=1800, run_poll=2.0, active_token=None, chunk=1 << 20):
    """Fill file.size_bytes and file.sha256 of an entry once no process has the run file open for writing (the FileSink
    has closed it).

    With active_token, the run mark of that run (mark_active) is removed once the file is closed. The file is read again
    in full, through the same disk (and network file system) that the next run writes to, so the reading gives way to
    the DAQ: it pauses while a run mark is there (checked every 32 blocks of 1 MiB; the RUN hook writes the mark before
    the data flow starts) or a run file of another run is open (checked every 256 blocks), and resumes after."""
    entry = Path(entry)
    rec = yaml.safe_load(entry.read_text())
    run_file = Path(rec['file']['locator'].split(':', 1)[-1])
    data_dir = run_file.parent
    end = time.time() + timeout
    # Only a writer counts: a reader of the run file (an online analyzer following it) must not hold the hash back.
    while is_open(run_file, writing=True) and time.time() < end:
        time.sleep(poll)
    still_open = is_open(run_file, writing=True)
    if active_token:
        clear_active(data_dir, token=active_token)
    if still_open:
        rec = yaml.safe_load(entry.read_text())
        rec['file']['sha256_state'] = 'timeout: the run file was still open'
        write_yaml_atomic(entry, no_nulls(rec))
        return
    blocks = [0]
    def busy():
        n = blocks[0]
        return daq_active(data_dir) is not None or (n % 256 == 0 and other_run_open(run_file))
    def pause():
        while busy():
            time.sleep(run_poll)
        blocks[0] += 32
    digest = sha256_file(run_file, chunk=chunk, pause=pause, every=32)
    rec = yaml.safe_load(entry.read_text())  # re-read: the entry may have been edited meanwhile
    rec['file'].update(sha256=digest, size_bytes=run_file.stat().st_size, sha256_state='done')
    rec['record']['missing_required'] = missing_required(rec)
    write_yaml_atomic(entry, no_nulls(rec))


def finish_open(context, reason='error'):
    """Complete every entry of this session that is still PARTIAL (the session ended or failed before STOP)."""
    done = []
    for p in sorted(runlist_dir(context['data_dir']).glob('run??????.yaml')) if runlist_dir(context['data_dir']).is_dir() else []:
        try:
            rec = yaml.safe_load(p.read_text())
        except (OSError, ValueError):
            continue
        if rec['record'].get('status') == 'PARTIAL' and rec['record'].get('session') == context.get('session'):
            finish(context, rec['run']['run_number'], reason=reason, hash_inline=True)
            done.append(p.name)
    clear_active(context['data_dir'], session=context.get('session'))  # the session has ended: no run is being taken
    return done


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == 'hash':
        hash_run_file(sys.argv[2])
    elif len(sys.argv) == 5 and sys.argv[1] == 'hash' and sys.argv[3] == '--active-token':
        hash_run_file(sys.argv[2], active_token=sys.argv[4])
    else:
        sys.exit('usage: runrecord.py hash <run list entry> [--active-token TOKEN]')
