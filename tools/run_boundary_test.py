#!/usr/bin/env python3
"""Localhost test: do time frames stay in the file of their own run across STOP -> RUN? 

Runs the e88daq replay chain (run-timeframe-chain.py --replay --webctl) with the data sources given by --sources (those of the setup file), each
fed by StfGatedSender (built outside Git), which sends sub time frames on a clock shared by all sources only while a gate
file exists. The script then plays daq-webctl: it publishes the state commands on the session Redis (127.0.0.1) and runs
the hook commands that the chain gave daq-webctl, in daq-webctl's order (pre-run, RUN, post-run ... pre-stop, STOP,
post-stop), adding a fake root HBF switch (--set-hbfstate) that only creates and removes the gate file. No board, no DAQ
port and no DAQ Redis is used; the run files go to /dev/shm and are deleted afterwards.

--stall S SIGSTOPs the FileSink for S seconds ending --resume-after seconds after pre-stop starts, so that time frames are
still queued in front of it when the HBF is switched off (the FileSink waiting for its disk at a high rate).

Every run file is scanned: whole TIMEFRM records, bytes that are not part of one (fragments), the trailer, and the time
frame IDs against the clock window of the run (IDs from before the gate opened for the run were carried over).
"""
import argparse, json, os, re, shutil, signal, socket, struct, subprocess, sys, threading, time
from pathlib import Path

FS_HEAD, FS_TRAIL, TIMEFRM = 0x004b4e53454c4946, 0x004c5254454c4946, 0x004d5246454d4954  # "FILESNK ", "FILETRL ", "TIMEFRM "


def make_prefix(real, binaries, dest):
    dest.mkdir(parents=True)
    for entry in real.iterdir():
        if entry.name != 'bin':
            (dest / entry.name).symlink_to(entry)
    (dest / 'bin').mkdir()
    for entry in (real / 'bin').iterdir():
        if entry.name not in binaries:
            (dest / 'bin' / entry.name).symlink_to(entry)
    for name, path in binaries.items():
        shutil.copy2(path, dest / 'bin' / name)


def scan(path):
    """Records of a run file: whole time frames (id, type, sources, length), fragment bytes, trailer."""
    data = path.read_bytes()
    out = {'bytes': len(data), 'tfs': [], 'fragments': [], 'header': False, 'trailer': False}
    pos = 0
    if len(data) >= 304 and struct.unpack_from('<Q', data, 0)[0] == FS_HEAD:
        out['header'] = True; pos = 304
    while pos < len(data):
        magic = struct.unpack_from('<Q', data, pos)[0] if pos + 8 <= len(data) else None
        if magic == FS_TRAIL and pos + 304 == len(data):
            out['trailer'] = True; break
        if magic == TIMEFRM and pos + 24 <= len(data):
            length, hlen, typ, tfid, nsrc = struct.unpack_from('<IHHII', data, pos + 8)
            if length >= 24 and length % 8 == 0 and pos + length <= len(data):
                out['tfs'].append((tfid, typ, nsrc, length)); pos += length; continue
        # not a whole time frame: skip to the next 8-byte aligned magic
        start = pos; pos += 8
        while pos + 8 <= len(data) and struct.unpack_from('<Q', data, pos)[0] not in (TIMEFRM, FS_TRAIL):
            pos += 8
        if pos + 8 > len(data):
            pos = len(data)
        out['fragments'].append((start, pos - start))
    return out


def device_state(log):
    text = log.read_text(errors='replace') if log.is_file() else ''
    found = re.findall(r'\] ([A-Z ]+)---> ([A-Z ]+)', text)
    return found[-1][1].strip() if found else ''


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--e88daq', type=Path, required=True, help='checkout whose chain and hook are tested (with config/local)')
    p.add_argument('--filesink', type=Path, required=True)
    p.add_argument('--tfb', type=Path, required=True)
    p.add_argument('--sender', type=Path, required=True)
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--runs', type=int, default=3)
    p.add_argument('--run-seconds', type=float, default=8)
    p.add_argument('--pause', type=float, default=3, help='seconds between STOP and the next RUN')
    p.add_argument('--rate', type=float, default=1907.0)
    p.add_argument('--pad-hrtdc', type=int, default=0)
    p.add_argument('--stall', type=float, default=0)
    p.add_argument('--resume-after', type=float, default=0.5)
    p.add_argument('--late-source', metavar='NAME=S', help='source NAME keeps sending S seconds after the switch-off (its own gate), '
                   'so the last time frames are incomplete and leave the TimeFrameBuilder only after its buffer timeout')
    p.add_argument('--keep', action='store_true', help='keep the run files (in /dev/shm)')
    p.add_argument('--real-prefix', type=Path, default=os.environ.get('NESTDDAQ_PREFIX') or None,
                   help='NestDAQ install prefix to link from (default: $NESTDDAQ_PREFIX)')
    p.add_argument('--inputs', type=Path, required=True, help='replay input directory with receiver.txt and hrtdc.txt (tools/replay_timeframe_inputs.py)')
    p.add_argument('--sources', nargs='+', required=True, help='data source names of the setup file, as for run-timeframe-chain.py --sources (names starting with hrtdc get hrtdc.txt, the others receiver.txt)')
    a = p.parse_args()
    if a.real_prefix is None:
        p.error('--real-prefix or NESTDDAQ_PREFIX is needed')
    a.out, a.e88daq = a.out.resolve(), a.e88daq.resolve()
    if a.out.exists():
        sys.exit(f'#E: {a.out} exists')
    a.out.mkdir(parents=True)
    sys.path.insert(0, str(a.e88daq / 'nestdaq/lib'))
    import redis_lite
    make_prefix(a.real_prefix, {'FileSink': a.filesink.resolve(), 'TimeFrameBuilder': a.tfb.resolve()}, a.out / 'prefix')
    gate = a.out / 'gate'
    late_name, late_s = (a.late_source.split('=')[0], float(a.late_source.split('=')[1])) if a.late_source else (None, 0.0)
    late = a.out / 'gate-late'
    hbf = a.out / 'fake-hbf.sh'
    hbf.write_text('#!/bin/sh\n# Fake root HBF switch of the run boundary test: creates and removes the gate files only.\n'
                   f'case "$2" in on) touch {gate} {late};; off) rm -f {gate}; (sleep {late_s}; rm -f {late}) >/dev/null 2>&1 & ;; *) echo "#E: $2"; exit 2;; esac\n'
                   f'echo "$(date +%s.%N) $2" >> {a.out}/fake-hbf.calls\necho "#D: fake HBF $2"\n')
    hbf.chmod(0o755)
    epoch = int(time.time() * 1000) - 10_000
    fixtures = []
    for name in a.sources:
        template = (a.inputs / ('hrtdc.txt' if name.startswith('hrtdc') else 'receiver.txt')).read_text().splitlines()[0]
        pad = a.pad_hrtdc if name.startswith('hrtdc') else 0
        f = a.out / f'fixture-{name}.txt'
        f.write_text(f'#stream rate={a.rate} offset=0 pad={pad} epoch={epoch} gate={late if name == late_name else gate}\n{template}\n')
        fixtures.append(str(f))
    data = Path('/dev/shm') / f'runboundary-test-{os.getpid()}'
    data.mkdir()
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0)); http = s.getsockname()[1]
    chain_out = a.out / 'chain'
    first_run = 6000
    cmd = [sys.executable, str(a.e88daq / 'nestdaq/scripts/run-timeframe-chain.py'), '--replay', *fixtures,
           '--sources', *a.sources, '--sender', str(a.sender.resolve()), '--run-number', str(first_run),
           '--prefix', str(a.out / 'prefix'), '--data-dir', str(data), '--webctl', f'127.0.0.1:{http}', str(chain_out)]
    summary = {'command': cmd, 'rate': a.rate, 'stall': a.stall, 'late_source': a.late_source, 'resume_after': a.resume_after, 'runs': []}
    so = open(a.out / 'chain.stdout', 'w')
    proc = subprocess.Popen(cmd, cwd=a.e88daq, stdout=so, stderr=subprocess.STDOUT)
    try:
        # the hook commands and the Redis port that the chain gave daq-webctl
        deadline = time.monotonic() + 60
        webctl = None
        while webctl is None and time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(f'chain exited ({proc.returncode})')
            for pid in subprocess.run(['pgrep', '-f', f'daq-webctl.*127.0.0.1:{http}'], capture_output=True, text=True).stdout.split():
                try:
                    argv = Path(f'/proc/{pid}/cmdline').read_bytes().split(b'\0')
                except OSError:
                    continue
                argv = [x.decode() for x in argv if x]
                if argv and argv[0].endswith('daq-webctl'):
                    webctl = argv
            time.sleep(0.2)
        if webctl is None:
            raise RuntimeError('daq-webctl not found')
        port = int(re.search(r'tcp://127.0.0.1:(\d+)/', ' '.join(webctl)).group(1))
        hooks = {k[2:]: webctl[i + 1] for i, k in enumerate(webctl) if k in ('--pre-run', '--post-run', '--pre-stop', '--post-stop')}
        fake = f' --set-hbfstate {hbf} --root test-only'
        summary.update(redis_port=port, hooks=hooks)

        def run_hook(event):
            t0 = time.time()
            r = subprocess.run(hooks[event] + fake, shell=True, capture_output=True, text=True, cwd=a.e88daq)
            return {'event': event, 'start': t0, 'seconds': round(time.time() - t0, 2), 'rc': r.returncode, 'out': (r.stdout + r.stderr).strip()}

        def publish(value):
            redis_lite.command(port, 'PUBLISH', 'daqctl', json.dumps({'command': 'change_state', 'value': value, 'services': ['all'], 'instances': ['all']}))

        def wait(target, keys=('FileSink', 'TimeFrameBuilder'), command=None, timeout=60):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if command:
                    publish(command)
                for _ in range(10):
                    if all(device_state(chain_out / f'{k}.log') == target for k in keys):
                        return
                    time.sleep(0.2)
            raise RuntimeError(f'{target} timeout: ' + str({k: device_state(chain_out / f'{k}.log') for k in keys}))

        for c, target in [('INIT DEVICE', 'INITIALIZED'), ('BIND', 'BOUND'), ('CONNECT', 'DEVICE READY'), ('INIT TASK', 'READY')]:
            wait(target, command=c)
        # as the chain does in replay mode: every source must be an input peer of the TimeFrameBuilder
        found = re.findall(r'number of source = (\d+)', (chain_out / 'TimeFrameBuilder.log').read_text(errors='replace'))
        if not found or int(found[-1]) != len(a.sources):
            raise RuntimeError(f'TimeFrameBuilder has {found[-1] if found else "?"} input peers, not {len(a.sources)}')
        for k in range(a.runs):
            run = first_run + k
            rec = {'run': run, 'hooks': []}
            redis_lite.command(port, 'SET', 'run_info:run_number', str(run))
            rec['hooks'].append(run_hook('pre-run'))
            publish('RUN')
            wait('RUNNING')
            rec['hooks'].append(run_hook('post-run'))
            rec['gate_open'] = time.time()
            fs_pid = None
            if a.stall > 0:
                pid = subprocess.run(['pgrep', '-f', f'FileSink.*{data}'], capture_output=True, text=True).stdout.split()
                fs_pid = int(pid[0])
                time.sleep(max(0.0, a.run_seconds - (a.stall - a.resume_after)))
                os.kill(fs_pid, signal.SIGSTOP); rec['sigstop'] = time.time()
                time.sleep(a.stall - a.resume_after)
            else:
                time.sleep(a.run_seconds)
            resume = None
            if fs_pid:
                def cont(pid=fs_pid):
                    time.sleep(a.resume_after); os.kill(pid, signal.SIGCONT); rec['sigcont'] = time.time()
                resume = threading.Thread(target=cont); resume.start()
            rec['hooks'].append(run_hook('pre-stop'))
            rec['gate_close'] = float((a.out / 'fake-hbf.calls').read_text().split()[-2])
            if resume:
                resume.join()
            publish('STOP')
            wait('READY', timeout=120)
            rec['hooks'].append(run_hook('post-stop'))
            summary['runs'].append(rec)
            time.sleep(a.pause)
        publish('END')
        proc.wait(timeout=60)
        summary['chain_rc'] = proc.returncode
    finally:
        if proc.poll() is None:
            proc.send_signal(signal.SIGINT)
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
        so.close()
        # scan, then delete the run files
        margin = a.rate * 0.5
        files = []
        for rec in summary['runs']:
            f = data / f"run{rec['run']:06d}.dat"
            if not f.is_file():
                files.append({'run': rec['run'], 'missing': True}); continue
            s = scan(f)
            lo = (rec['gate_open'] * 1000 - epoch) * a.rate / 1000 - margin
            hi = ((rec['gate_close'] + late_s) * 1000 - epoch) * a.rate / 1000 + margin
            ids = [t[0] for t in s['tfs']]
            own = [i for i in ids if lo <= i <= hi]
            files.append({'run': rec['run'], 'bytes': s['bytes'], 'header': s['header'], 'trailer': s['trailer'],
                          'time_frames': len(ids), 'incomplete': sum(1 for t in s['tfs'] if t[1] & 0x8000),
                          'fragments': len(s['fragments']), 'fragment_bytes': sum(n for _, n in s['fragments']),
                          'first_fragment_at': s['fragments'][0][0] if s['fragments'] else None,
                          'carried_over_from_earlier': sum(1 for i in ids if i < lo), 'later_than_window': sum(1 for i in ids if i > hi),
                          'own_first_last': [min(own), max(own)] if own else None,
                          'own_missing_ids': (max(own) - min(own) + 1 - len(set(own))) if own else None,
                          'duplicate_ids': len(ids) - len(set(ids)),
                          'sources_per_tf': {str(n): sum(1 for t in s['tfs'] if t[2] == n) for n in sorted({t[2] for t in s['tfs']})}})
        summary['files'] = files
        for log in ['FileSink.log']:
            text = (chain_out / log).read_text(errors='replace') if (chain_out / log).is_file() else ''
            summary['filesink_postrun_lines'] = [l for l in text.splitlines() if 'drained' in l or 'stopped. nwrite' in l or 'draining stopped' in l]
        if a.keep:
            summary['data_dir'] = str(data)
        else:
            shutil.rmtree(data, ignore_errors=True)
        (a.out / 'summary.json').write_text(json.dumps(summary, indent=1))
    for rec in summary['runs']:
        print(rec['run'], [(h['event'], h['seconds'], h['rc']) for h in rec['hooks']])
    for f in summary['files']:
        print(json.dumps(f))
    for l in summary.get('filesink_postrun_lines', []):
        print(l)
    print('chain_rc', summary.get('chain_rc'))


if __name__ == '__main__':
    main()
