#!/usr/bin/env python3
"""Run-control hook called by daq-webctl around RUN and STOP (see run-timeframe-chain.py --webctl).

pre-run   mark in the data directory that a run is being taken (<data dir>/.daq-active, see runrecord.mark_active),
          and remember how many TCP connections every sampler has logged so far
post-run  wait until every sampler logs a new TCP connection, then switch the root HBF on
pre-stop  switch the root HBF off, then wait until the data path is empty before STOP is published (wait_drained):
          at least --drain-min seconds (longer than the TimeFrameBuilder's buffer timeout, so that its last incomplete time
          frames have been sent), and until every sink of --drain-logs has logged --drain-quiet once-a-second rate lines with
          no message received; at most --drain-timeout seconds. STOP in the middle of the flow would leave time frames in
          the queues, and a FileSink receives what is left there at the next RUN of the session, into the next run's file.
post-stop record only

With <output>/session-context.json (written by run-timeframe-chain.py) post-run also creates the run list entry of the run
(nestdaq/lib/runrecord.py: PARTIAL, with the configuration snapshot) and post-stop completes it (COMPLETE, with the file
and the filter summary). A failure to record is written to the hook record (runrecord) and never stops the run.

Without --set-hbfstate (replay) the hook only records. Every call appends one JSON line
to <output>/hooks.jsonl. A failed HBF switch is recorded and never retried.
With --redis-port (the session Redis) the post-run record also holds the run number and the run comment
(run_info:run_number, run_info:run_comment), so every RUN of the session is listed with its comment.
"""
import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'lib'))
import redis_lite  # noqa: E402
import runrecord  # noqa: E402


def run_info(port, record):
    """Run number and comment of the session Redis; a failure is recorded, never raised."""
    try:
        number = redis_lite.command(port, 'GET', 'run_info:run_number')
        comment = redis_lite.command(port, 'GET', 'run_info:run_comment')
        record['run_number'] = int(number) if number is not None else None
        record['run_comment'] = comment.decode(errors='replace') if comment is not None else ''
    except Exception as exc:  # noqa: BLE001 - the run must go on
        record['run_info_error'] = str(exc)


def run_record(event, output, port, record):
    """Create (post-run) or complete (post-stop) the run list entry; recorded in the hook record, never raised."""
    ctx_file = output / runrecord.CONTEXT
    if not ctx_file.is_file():
        return
    info = record.setdefault('runrecord', {})
    try:
        context = runrecord.load_context(output)
        state_file = output / 'hook-state.json'
        if event == 'post-run':
            number = record.get('run_number')
            if number is None:
                raise RuntimeError('run number unknown (no session Redis)')
            path, problems = runrecord.start(context, number, redis_port=port)
            state = json.loads(state_file.read_text()) if state_file.exists() else {}
            state['current_run'] = number
            state_file.write_text(json.dumps(state))
        else:
            state = json.loads(state_file.read_text()) if state_file.exists() else {}
            number = state.get('current_run')
            if number is None:
                raise RuntimeError('no run was started by this session')
            path, problems = runrecord.finish(context, number, reason='normal' if record.get('status') == 'OK' else 'error')
        info.update(run_number=number, path=str(path) if path else None, problems=problems)
    except Exception as exc:  # noqa: BLE001 - recording must not stop the run
        info['error'] = str(exc)


def mark_run(output, record):
    """Write the run mark in the data directory (runrecord.mark_active) before the data flow starts, so that the run
    file hasher and other readers of the data disk give way. Only for sessions that write run files; a failure is
    recorded, never raised."""
    if not (output / runrecord.CONTEXT).is_file():
        return
    try:
        context = runrecord.load_context(output)
        if context.get('no_file'):
            return
        info = runrecord.mark_active(context['data_dir'], context.get('session'))
        record['daq_active'] = {'token': info['token']}
    except Exception as exc:  # noqa: BLE001 - the run must go on
        record['daq_active'] = {'error': str(exc)}


def tcp_counts(output, inputs):
    counts = {}
    for name in inputs:
        log = output / f'{name}.log'
        text = log.read_text(errors='replace') if log.exists() else ''
        counts[name] = {'connected': text.count('TCP connected'),
                        'failed': text.count('TCP connection error') + text.count('Socket close')}
    return counts


# FairMQ's once-a-second rate line of the input channel of a sink: '[hh:mm:ss][INFO] in[0]: in: <messages> (<MB> MB) ...'
SINK_RATE = re.compile(r'^\[\d\d:\d\d:\d\d\]\[[A-Z]+\]\s+in\[0\]: in: ([0-9.eE+-]+) \(')


def wait_drained(output, sinks, minimum, quiet, timeout, record):
    """Wait after the HBF switch-off until the sinks have stopped receiving (see the module text). Reads only the sink logs
    in the session directory, never the run files. A sink without a log is left out. Recorded in record['drain']."""
    start = time.monotonic()
    logs = {s: output / f'{s}.log' for s in sinks}
    missing = sorted(s for s, path in logs.items() if not path.is_file())
    watch = {s: path for s, path in logs.items() if s not in missing}
    offsets = {s: path.stat().st_size for s, path in watch.items()}
    zeros = dict.fromkeys(watch, 0)      # rate lines with no message in a row, read after the minimum wait
    received = dict.fromkeys(watch, 0.0)  # messages received since the switch-off
    info = record['drain'] = {'sinks': sorted(watch), 'missing_logs': missing, 'minimum_s': minimum, 'quiet_lines': quiet,
                              'timeout_s': timeout}
    while True:
        elapsed = time.monotonic() - start
        for s, path in watch.items():
            with open(path, 'rb') as f:
                f.seek(offsets[s])
                chunk = f.read()
            end = chunk.rfind(b'\n') + 1  # a line still being written is read next time
            offsets[s] += end
            for line in chunk[:end].decode(errors='replace').splitlines():
                m = SINK_RATE.match(line)
                if not m:
                    continue
                n = float(m.group(1))
                received[s] += n
                zeros[s] = 0 if n > 0 else zeros[s] + (elapsed >= minimum)
        if elapsed >= minimum and all(z >= quiet for z in zeros.values()):
            info.update(waited_s=round(elapsed, 2), drained=True, received_after_off=received)
            return True
        if elapsed >= timeout:
            info.update(waited_s=round(elapsed, 2), drained=False, received_after_off=received)
            return False
        time.sleep(0.2)


def set_hbf(tool, root, state, record):
    result = subprocess.run([tool, root, state], capture_output=True, text=True, timeout=10)
    record.setdefault('hbf', []).append({'state': state, 'rc': result.returncode, 'output': result.stdout + result.stderr})
    if result.returncode or '#E' in result.stdout + result.stderr:
        raise RuntimeError(f'HBF {state} failed; not retried')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('event', choices=['pre-run', 'post-run', 'pre-stop', 'post-stop'])
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--inputs', nargs='*', default=[], help='sampler service names (log file stems)')
    p.add_argument('--set-hbfstate')
    p.add_argument('--root')
    p.add_argument('--tcp-timeout', type=float, default=15)
    p.add_argument('--redis-port', type=int, help='session Redis on 127.0.0.1: record the run number and comment at post-run')
    p.add_argument('--drain-logs', nargs='*', default=[], help='sink service names (log file stems) that must stop receiving before STOP')
    p.add_argument('--drain-min', type=float, default=3.0, help='seconds to wait at least after the HBF switch-off (default 3)')
    p.add_argument('--drain-quiet', type=int, default=2, help='rate lines with no message, in a row, that mean a sink has stopped receiving (default 2)')
    p.add_argument('--drain-timeout', type=float, default=60.0, help='seconds after which STOP is published anyway (default 60)')
    a = p.parse_args()
    state_file = a.output / 'hook-state.json'
    record = {'event': a.event, 'time': time.time()}
    try:
        if a.event == 'pre-run':
            mark_run(a.output, record)
            record['tcp_before'] = tcp_counts(a.output, a.inputs)
            state_file.write_text(json.dumps(record['tcp_before']))
        elif a.event == 'post-run' and a.set_hbfstate:
            before = json.loads(state_file.read_text()) if state_file.exists() else {}
            deadline = time.monotonic() + a.tcp_timeout
            while True:
                now = tcp_counts(a.output, a.inputs)
                failed = [n for n in a.inputs if now[n]['failed'] > before.get(n, {}).get('failed', 0)]
                if failed:
                    raise RuntimeError(f'sampler TCP failed: {failed}; HBF stays off')
                waiting = [n for n in a.inputs if now[n]['connected'] <= before.get(n, {}).get('connected', 0)]
                if not waiting:
                    break
                if time.monotonic() >= deadline:
                    raise RuntimeError(f'sampler TCP not connected: {waiting}; HBF stays off')
                time.sleep(0.1)
            set_hbf(a.set_hbfstate, a.root, 'on', record)
        elif a.event == 'pre-stop' and a.set_hbfstate:
            set_hbf(a.set_hbfstate, a.root, 'off', record)
            if not wait_drained(a.output, a.drain_logs, a.drain_min, a.drain_quiet, a.drain_timeout, record):
                record['warning'] = f'sinks still receiving after {a.drain_timeout:g} s; STOP published anyway'
        record['status'] = 'OK'
    except Exception as exc:
        record['status'] = 'FAILED'
        record['error'] = str(exc)
    if a.event == 'post-run' and a.redis_port:
        run_info(a.redis_port, record)
    if a.event in ('post-run', 'post-stop'):
        run_record(a.event, a.output, a.redis_port, record)
    with open(a.output / 'hooks.jsonl', 'a') as f:
        f.write(json.dumps(record) + '\n')
    level = 'E' if record['status'] != 'OK' else 'W' if 'warning' in record else 'D'
    print(f"#{level}: webctl hook {a.event}: {record.get('error', record.get('warning', 'ok'))}", flush=True)
    return 0 if record['status'] == 'OK' else 1


if __name__ == '__main__':
    raise SystemExit(main())
