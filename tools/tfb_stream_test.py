#!/usr/bin/env python3
"""Localhost test: does a TimeFrameBuilder recover after a stall?

Runs the e88daq replay chain (run-timeframe-chain.py --replay) with the data
sources given by --sources (those of the setup file), each fed by a streaming test sender
(StfStreamSender, built outside Git) that sends sub time frames at a fixed
rate on a clock shared by all sources. Optionally:
  --stall-at T --stall-for D : SIGSTOP the FileSink at T s for D s (as a disk
                               that stops taking writes would), then SIGCONT;
  --offset NAME=S            : start source NAME S seconds behind the clock.
Redis is on 127.0.0.1; no board and no DAQ port are used. The run file goes
to /dev/shm and is deleted afterwards. The TimeFrameBuilder binary is copied
into a throw-away prefix whose other entries link to the real prefix.

Prints, per second, the STFs the TimeFrameBuilder took in, the time frames it
sent and how many of them were incomplete, and a summary of the last seconds.
"""
import argparse, json, os, re, shutil, signal, subprocess, sys, threading, time
from pathlib import Path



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


def first_line(path):
    with open(path) as f:
        return f.readline().strip()


def parse_tfb(log):
    rows = {}
    for line in log.splitlines():
        m = re.match(r'\[(\d\d:\d\d:\d\d)\]\[INFO\]\s+in\[0\]: in: ([\d.]+)', line)
        if m:
            rows.setdefault(m.group(1), {})['in'] = float(m.group(2))
        m = re.match(r'\[(\d\d:\d\d:\d\d)\]\[INFO\] out\[0\]: in: \S+ \(\S+ MB\) out: ([\d.]+)', line)
        if m:
            rows.setdefault(m.group(1), {})['out'] = float(m.group(2))
        m = re.match(r'\[(\d\d:\d\d:\d\d)\]\[DEBUG\] TimeFrameBuilding Successful: (\d+), Failed: (\d+)', line)
        if m:
            r = rows.setdefault(m.group(1), {})
            r['sent'] = int(m.group(2)); r['failed'] = int(m.group(3))
    return rows


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--tfb', type=Path, required=True)
    p.add_argument('--sender', type=Path, required=True)
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--seconds', type=int, default=60)
    p.add_argument('--rate', type=float, default=1907.0)
    p.add_argument('--pad-hrtdc', type=int, default=0, help='extra bytes per STF of the hrtdc sources')
    p.add_argument('--stall-at', type=float)
    p.add_argument('--stall-for', type=float, default=3.0)
    p.add_argument('--offset', action='append', default=[], metavar='NAME=S')
    p.add_argument('--real-prefix', type=Path, default=os.environ.get('NESTDDAQ_PREFIX') or None,
                   help='NestDAQ install prefix to link from (default: $NESTDDAQ_PREFIX)')
    p.add_argument('--e88daq', type=Path, default=Path(__file__).resolve().parents[1], help='e88daq checkout (default: this one)')
    p.add_argument('--inputs', type=Path, required=True, help='replay input directory with receiver.txt and hrtdc.txt (tools/replay_timeframe_inputs.py)')
    p.add_argument('--sources', nargs='+', required=True, help='data source names of the setup file, as for run-timeframe-chain.py --sources (names starting with hrtdc get hrtdc.txt, the others receiver.txt)')
    a = p.parse_args()
    if a.real_prefix is None:
        p.error('--real-prefix or NESTDDAQ_PREFIX is needed')
    a.out, a.tfb, a.sender = a.out.resolve(), a.tfb.resolve(), a.sender.resolve()
    if a.out.exists():
        sys.exit(f'#E: {a.out} exists')
    offsets = dict((k, float(v)) for k, v in (o.split('=') for o in a.offset))
    a.out.mkdir(parents=True)
    make_prefix(a.real_prefix, a.tfb, a.out / 'prefix')
    epoch = int(time.time() * 1000) - 10_000
    fixtures = []
    for name in a.sources:
        template = first_line(a.inputs / ('hrtdc.txt' if name.startswith('hrtdc') else 'receiver.txt'))
        pad = a.pad_hrtdc if name.startswith('hrtdc') else 0
        f = a.out / f'fixture-{name}.txt'
        f.write_text(f'#stream rate={a.rate} offset={offsets.get(name, 0.0)} pad={pad} epoch={epoch}\n{template}\n')
        fixtures.append(str(f))
    data = Path('/dev/shm') / f'stall-test-{os.getpid()}'
    data.mkdir()
    chain_out = a.out / 'chain'
    cmd = [sys.executable, str(a.e88daq / 'nestdaq/scripts/run-timeframe-chain.py'), '--replay', *fixtures,
           '--sources', *a.sources, '--sender', str(a.sender), '--seconds', str(a.seconds), '--run-number', '4244',
           '--prefix', str(a.out / 'prefix'), '--data-dir', str(data), str(chain_out)]
    events = []

    def staller(proc):
        if a.stall_at is None:
            return
        t0 = None
        while proc.poll() is None:
            log = chain_out / 'TimeFrameBuilder.log'
            if t0 is None and log.is_file() and 'TimeFrameBuilding Successful' in log.read_text(errors='replace'):
                t0 = time.time()
            if t0 is not None and time.time() - t0 >= a.stall_at:
                pid = subprocess.run(['pgrep', '-f', f'FileSink.*{data}'], capture_output=True, text=True).stdout.split()
                if not pid:
                    events.append({'error': 'FileSink not found'}); return
                os.kill(int(pid[0]), signal.SIGSTOP); events.append({'SIGSTOP': time.strftime('%H:%M:%S'), 'pid': int(pid[0])})
                time.sleep(a.stall_for)
                os.kill(int(pid[0]), signal.SIGCONT); events.append({'SIGCONT': time.strftime('%H:%M:%S')})
                return
            time.sleep(0.1)

    with open(a.out / 'chain.stdout', 'w') as so:
        proc = subprocess.Popen(cmd, cwd=a.e88daq, stdout=so, stderr=subprocess.STDOUT)
        th = threading.Thread(target=staller, args=(proc,), daemon=True); th.start()
        rc = proc.wait(); th.join(5)
    size = sum(f.stat().st_size for f in data.glob('*.dat'))
    shutil.rmtree(data)
    rows = parse_tfb((chain_out / 'TimeFrameBuilder.log').read_text(errors='replace'))
    secs = [k for k in sorted(rows) if 'sent' in rows[k] and rows[k]['sent'] + rows[k].get('failed', 0) > 0]
    tail = secs[-10:-1] if len(secs) > 10 else secs
    def frac(keys):
        s = sum(rows[k]['sent'] for k in keys); f = sum(rows[k]['failed'] for k in keys)
        return {'sent': s, 'failed': f, 'stf_in': sum(rows[k].get('in', 0) for k in keys)}
    summary = {'tfb_sha256': subprocess.check_output(['sha256sum', str(a.tfb)], text=True).split()[0],
               'rate': a.rate, 'pad_hrtdc': a.pad_hrtdc, 'stall_at': a.stall_at, 'stall_for': a.stall_for, 'offsets': offsets,
               'chain_rc': rc, 'events': events, 'file_bytes': size, 'last_9s': frac(tail),
               'per_second': {k: rows[k] for k in secs}, 'command': cmd}
    (a.out / 'summary.json').write_text(json.dumps(summary, indent=1))
    for k in secs:
        r = rows[k]
        print(f"{k} in {r.get('in', 0):8.0f}  sent {r['sent']:6d}  failed {r['failed']:6d}")
    print(json.dumps({k: summary[k] for k in ('chain_rc', 'events', 'file_bytes', 'last_9s')}))


if __name__ == '__main__':
    main()
