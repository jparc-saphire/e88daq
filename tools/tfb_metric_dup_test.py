#!/usr/bin/env python3
"""Localhost test: does a TimeFrameBuilder survive a rejected metric write?

Runs the e88daq replay chain (run-timeframe-chain.py --replay,
Redis on 127.0.0.1, no board, no DAQ port) with a given TimeFrameBuilder
binary. As soon as the TimeFrameBuilder has written its first
"SuccessfulRatio" point, future points are written into the same Redis
TimeSeries key so that the TimeFrameBuilder's next writes hit existing
timestamps and are rejected (DUPLICATE_POLICY block), as when two writers share one key:

  --mode second : every whole second (what a second-resolution writer uses)
  --mode ms     : every millisecond (what a millisecond-resolution writer uses)

The binary is copied into a throw-away prefix whose other entries are
symbolic links to the real prefix (nothing in the real prefix is changed).
"""
import argparse, json, os, re, shutil, subprocess, sys, threading, time
from pathlib import Path


def cli(prefix, port, db, *args):
    return subprocess.run([str(prefix / 'bin/redis-cli'), '-h', '127.0.0.1', '-p', str(port), '-n', str(db), *map(str, args)],
                          capture_output=True, text=True).stdout.strip()


def make_prefix(real, tfb, dest):
    dest.mkdir(parents=True)
    for entry in real.iterdir():
        if entry.name != 'bin':
            (dest / entry.name).symlink_to(entry)
    (dest / 'bin').mkdir()
    for entry in (real / 'bin').iterdir():
        if entry.name != 'TimeFrameBuilder':
            (dest / 'bin' / entry.name).symlink_to(entry)
    shutil.copy2(tfb, dest / 'bin/TimeFrameBuilder')


def inject(prefix, chain_out, mode, span, result, stop):
    conf = chain_out / 'redis.conf'
    while not conf.is_file() and not stop.is_set():
        time.sleep(0.1)
    if stop.is_set():
        return
    port = int(re.search(r'^port (\d+)', conf.read_text(), re.M).group(1))
    key = db = None
    t0 = time.time()
    while key is None and not stop.is_set() and time.time() - t0 < 120:
        for d in range(16):
            found = cli(prefix, port, d, '--scan', '--pattern', '*SuccessfulRatio*')
            if found:
                key, db = found.splitlines()[0], d
                break
        time.sleep(0.05)
    if key is None:
        result['error'] = 'no SuccessfulRatio key appeared'
        return
    now_ms = int(time.time() * 1000)
    if mode == 'second':
        stamps = [s * 1000 for s in range(now_ms // 1000 + 1, now_ms // 1000 + 1 + span)]
    else:
        stamps = list(range(now_ms + 200, now_ms + 200 + span * 1000))
    added = 0
    for i in range(0, len(stamps), 1000):
        args = []
        for s in stamps[i:i + 1000]:
            args += [key, s, -1]
        out = cli(prefix, port, db, 'TS.MADD', *args)
        added += sum(1 for line in out.splitlines() if line.strip().lstrip('-').isdigit())
    result.update(key=key, db=db, port=port, first_point_seen_ms=now_ms, injected=len(stamps), accepted=added,
                  injected_from_ms=stamps[0], injected_to_ms=stamps[-1], injected_done_ms=int(time.time() * 1000))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--tfb', type=Path, required=True)
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--mode', choices=['second', 'ms'], required=True)
    p.add_argument('--span', type=int, default=20, help='seconds of future points to write')
    p.add_argument('--seconds', type=int, default=30, help='run length of the chain')
    p.add_argument('--real-prefix', type=Path, default=os.environ.get('NESTDDAQ_PREFIX') or None,
                   help='NestDAQ install prefix to link from (default: $NESTDDAQ_PREFIX)')
    p.add_argument('--e88daq', type=Path, default=Path(__file__).resolve().parents[1], help='e88daq checkout (default: this one)')
    p.add_argument('--inputs', type=Path, required=True, help='replay input directory with receiver.txt and hrtdc.txt (tools/replay_timeframe_inputs.py)')
    p.add_argument('--sources', nargs=2, required=True, metavar=('RECEIVER', 'HRTDC'), help='the receiver and one hrtdc source name of the setup file')
    a = p.parse_args()
    if a.real_prefix is None:
        p.error('--real-prefix or NESTDDAQ_PREFIX is needed')
    a.out, a.tfb = a.out.resolve(), a.tfb.resolve()
    if a.out.exists():
        sys.exit(f'#E: {a.out} exists')
    prefix = a.out / 'prefix'
    make_prefix(a.real_prefix, a.tfb, prefix)
    chain_out = a.out / 'chain'
    (a.out / 'data').mkdir()
    cmd = [sys.executable, str(a.e88daq / 'nestdaq/scripts/run-timeframe-chain.py'),
           '--replay', str(a.inputs / 'receiver.txt'), str(a.inputs / 'hrtdc.txt'), '--sources', *a.sources,
           '--sender', str(a.e88daq / 'build/devices/StfPartSender'), '--seconds', str(a.seconds), '--run-number', '4242',
           '--prefix', str(prefix), '--data-dir', str(a.out / 'data'), str(chain_out)]
    result, stop = {}, threading.Event()
    th = threading.Thread(target=inject, args=(prefix, chain_out, a.mode, a.span, result, stop), daemon=True)
    th.start()
    with open(a.out / 'chain.stdout', 'w') as so:
        rc = subprocess.run(cmd, cwd=a.e88daq, stdout=so, stderr=subprocess.STDOUT).returncode
    stop.set(); th.join(5)
    log = (chain_out / 'TimeFrameBuilder.log').read_text(errors='replace')
    report = json.loads((chain_out / 'report.json').read_text()) if (chain_out / 'report.json').is_file() else {}
    summary = {
        'tfb_sha256': subprocess.check_output(['sha256sum', str(a.tfb)], text=True).split()[0],
        'mode': a.mode, 'chain_rc': rc, 'injection': result,
        'tfb_metric_write_failed_lines': log.count('metric write failed (ignored)'),
        'tfb_uncaught_exception': [l for l in log.splitlines() if 'Uncaught exception' in l],
        'tfb_error_state': 'going to Error state' in log,
        'tfb_ticks': log.count('TimeFrameBuilding Successful'),
        'status': report.get('status'), 'exit_codes': report.get('exit_codes') or report.get('exit'),
        'command': cmd,
    }
    (a.out / 'summary.json').write_text(json.dumps(summary, indent=1))
    print(json.dumps({k: v for k, v in summary.items() if k != 'command'}, indent=1))


if __name__ == '__main__':
    main()
