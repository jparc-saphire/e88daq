#!/usr/bin/env python3
"""Write probe for the data storage.

Writes --gb GiB of zeros (or incompressible bytes with --random) to one new
file in --dir with write() calls of --chunk MiB, optionally paced to --rate
MB/s, and records:
  * the duration of every write() (stalls show up as long writes),
  * every 0.5 s, the NFS client counters of the mount holding --dir
    (/proc/self/mountstats: WRITE and COMMIT ops and cumulative times).
At the end it closes the file (timed), deletes it (unless --keep), and writes
a JSON summary next to --out. Run it only when the DAQ is not running.

Companion (on the NFS server): --txg POOL samples /proc/spl/kstat/zfs/POOL/txgs
every second instead of writing, until interrupted or --seconds elapse.
"""
import argparse, array, json, os, sys, threading, time
from pathlib import Path


def mount_of(path):
    path = os.path.realpath(path)
    best = ''
    for line in open('/proc/self/mounts'):
        mnt = line.split()[1]
        if (path == mnt or path.startswith(mnt.rstrip('/') + '/')) and len(mnt) > len(best):
            best = mnt
    return best


def nfs_ops(mnt):
    text = open('/proc/self/mountstats').read()
    block = None
    for chunk in text.split('device ')[1:]:
        if f' mounted on {mnt} with fstype nfs' in chunk:
            block = chunk
    if block is None:
        return {}
    ops = {}
    for line in block.splitlines():
        parts = line.split()
        if parts and parts[0].rstrip(':') in ('WRITE', 'COMMIT'):
            v = list(map(int, parts[1:]))
            ops[parts[0].rstrip(':')] = {'ops': v[0], 'queue_ms': v[5], 'rtt_ms': v[6], 'exec_ms': v[7]}
    return ops


def txg_mode(a):
    path = f'/proc/spl/kstat/zfs/{a.txg}/txgs'
    seen, rows, t0 = set(), [], time.time()
    try:
        while time.time() - t0 < a.seconds:
            for line in open(path).read().splitlines()[2:]:
                f = line.split()
                if len(f) >= 12 and f[0] not in seen and f[2] == 'C':
                    seen.add(f[0])
                    rows.append({'txg': int(f[0]), 'birth_ns': int(f[1]), 'ndirty': int(f[3]), 'nwritten': int(f[5]),
                                 'otime_ns': int(f[8]), 'qtime_ns': int(f[9]), 'wtime_ns': int(f[10]), 'stime_ns': int(f[11]),
                                 'seen_unix': time.time()})
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    Path(a.out).write_text(json.dumps(rows, indent=0))
    big = sorted(rows, key=lambda r: -r['stime_ns'])[:5]
    print(json.dumps({'txgs': len(rows), 'longest_sync_s': [round(r['stime_ns'] / 1e9, 2) for r in big]}))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--dir', help='directory on the storage to write into (a new file is created)')
    p.add_argument('--gb', type=float, default=50)
    p.add_argument('--chunk', type=float, default=8, help='MiB per write()')
    p.add_argument('--chunk-bytes', type=int, default=0,
                   help='bytes per write(), overrides --chunk (use a size that is not a multiple of 4096 to append into partly written pages)')
    p.add_argument('--rate', type=float, default=0, help='MB/s pacing, 0 = as fast as possible')
    p.add_argument('--random', action='store_true', help='incompressible data (one random buffer reused)')
    p.add_argument('--source', help='take the bytes from this file (e.g. a run file) instead: --source-mb MB are read once '
                   'and written in order, chunk after chunk, wrapping around (realistic compressibility)')
    p.add_argument('--source-mb', type=float, default=1024)
    p.add_argument('--keep', action='store_true')
    p.add_argument('--stat-every', type=float, default=0,
                   help='seconds between stat() calls on the file being written (from another thread), 0 = none')
    p.add_argument('--out', required=True, help='JSON output path')
    p.add_argument('--txg', metavar='POOL', help='server side: sample the txg history of POOL instead of writing')
    p.add_argument('--seconds', type=float, default=600)
    a = p.parse_args()
    if a.txg:
        return txg_mode(a)
    d = Path(a.dir)
    if not d.is_dir():
        sys.exit(f'#E: {d} is not a directory')
    mnt = mount_of(d)
    target = d / f'nfs-write-probe-{os.getpid()}.bin'
    chunk = a.chunk_bytes or int(a.chunk * 1024 * 1024)
    if a.source:
        with open(a.source, 'rb') as f:
            src = f.read(int(a.source_mb * 1e6))
        src = src[:len(src) // chunk * chunk]
        views = [memoryview(src)[i:i + chunk] for i in range(0, len(src), chunk)]
        buf = None
    else:
        buf = os.urandom(chunk) if a.random else bytes(chunk)
        views = [buf]
    n = int(a.gb * 1024 ** 3 // chunk)
    samples, stop = [], threading.Event()

    def sampler():
        while not stop.is_set():
            mem = {}
            for line in open('/proc/meminfo'):
                k, v = line.split(':', 1)
                if k in ('Dirty', 'Writeback', 'NFS_Unstable'):
                    mem[k + '_mb'] = int(v.split()[0]) // 1024
            samples.append({'t': time.time(), **nfs_ops(mnt), **mem})
            time.sleep(0.5)

    th = threading.Thread(target=sampler, daemon=True); th.start()
    writes, durs_all, stats = [], array.array('f'), []  # writes: only those over 50 ms (all of them up to 20000 writes)
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    t0 = time.time()

    def statter():
        while not stop.wait(a.stat_every):
            s = time.time()
            st = os.stat(target)
            stats.append((s - t0, time.time() - s, st.st_size))

    if a.stat_every > 0:
        threading.Thread(target=statter, daemon=True).start()
    try:
        for i in range(n):
            if a.rate > 0:
                due = t0 + (i * chunk) / (a.rate * 1e6)
                ahead = due - time.time()
                if ahead > 0.002:  # sleep only when ahead by more than 2 ms (small writes)
                    time.sleep(ahead)
            s = time.time()
            os.write(fd, views[i % len(views)])
            dt = time.time() - s
            durs_all.append(dt)
            if dt > 0.05 or n <= 20000:
                writes.append((s - t0, dt))
    finally:
        stop.set()
        s = time.time()
        close_error = None
        try:
            os.close(fd)
        except OSError as e:  # NFS reports write errors (for example a quota) only here
            close_error = str(e)
        close_s = time.time() - s
        th.join(2)
        if not a.keep:
            target.unlink()
    total_s = time.time() - t0
    durs = sorted(durs_all)
    long = [{'at_s': round(w[0], 3), 'dur_s': round(w[1], 3)} for w in writes if w[1] > 0.5]
    summary = {'dir': str(d), 'mount': mnt, 'gb': a.gb, 'chunk_mib': a.chunk, 'rate_mb_s': a.rate, 'random': a.random, 'source': a.source, 'source_mb': a.source_mb if a.source else None,
               'chunk_bytes': chunk, 'writes': len(durs), 'seconds': round(total_s, 2), 'mb_per_s': round(n * chunk / 1e6 / total_s, 1),
               'close_s': round(close_s, 3), 'write_p50_ms': round(durs[len(durs) // 2] * 1e3, 2),
               'write_p99_ms': round(durs[int(len(durs) * 0.99)] * 1e3, 2), 'write_max_s': round(durs[-1], 3),
               'writes_over_0.5s': long, 'start_unix': t0, 'close_error': close_error}
    if samples:
        summary['dirty_max_mb'] = max(x.get('Dirty_mb', 0) for x in samples)
        summary['writeback_max_mb'] = max(x.get('Writeback_mb', 0) for x in samples)
    if a.stat_every > 0:
        sd = sorted(x[1] for x in stats) or [0.0]
        summary.update(stat_every_s=a.stat_every, stats=len(stats), stat_max_s=round(sd[-1], 3),
                       stat_p50_ms=round(sd[len(sd) // 2] * 1e3, 2))
        summary['stats_over_0.5s'] = [{'at_s': round(x[0], 3), 'dur_s': round(x[1], 3)} for x in stats if x[1] > 0.5]
    Path(a.out).write_text(json.dumps({'summary': summary, 'writes': writes, 'stats': stats, 'nfs_samples': samples}))
    print(json.dumps(summary))


if __name__ == '__main__':
    main()
