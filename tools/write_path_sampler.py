#!/usr/bin/env python3
"""1-second sampler of the DAQ write path. Read only.

  --side server : on the NFS server; ZFS txgs of --pool (new lines), nfsd io/thread counters, diskstats totals,
                  ZFS write-throttle counters (/proc/spl/kstat/zfs/dmu_tx).
  --side client : on the writing host; /proc/meminfo Dirty/Writeback/NFS_Unstable and the WRITE/COMMIT counters of
                  the NFS mount holding --dir (from /proc/self/mountstats).
Writes one JSON line per second to --out until --seconds elapse, or (with --until-inactive FILE) until FILE has been
absent for 30 s after it was seen. Never opens or stats the run file being written.
"""
import argparse, json, os, time


def server_sample(pool, state):
    out = {}
    lines = open(f'/proc/spl/kstat/zfs/{pool}/txgs').read().splitlines()[1:]
    new = [l.split() for l in lines]
    seen = state.setdefault('txg', 0)
    out['txgs'] = [r for r in new if int(r[0]) > seen or r[2] != 'C']
    state['txg'] = max([int(r[0]) for r in new if r[2] == 'C'] or [seen])
    for l in open('/proc/net/rpc/nfsd'):
        if l.startswith(('io ', 'th ')):
            out[l.split()[0]] = l.split()[1:]
    rd = wr = 0
    for l in open('/proc/diskstats'):
        f = l.split()
        if f[2].startswith(('sd', 'nvme')) and not f[2][-1].isdigit() or (f[2].startswith('nvme') and 'p' not in f[2]):
            rd += int(f[5]); wr += int(f[9])
    out['disk_sectors'] = [rd, wr]
    for l in open('/proc/spl/kstat/zfs/dmu_tx'):
        f = l.split()
        if f and f[0] in ('dmu_tx_dirty_delay', 'dmu_tx_dirty_over_max', 'dmu_tx_delay', 'dmu_tx_dirty_throttle'):
            out[f[0]] = int(f[2])
    return out


def client_sample(mnt):
    out = {}
    for l in open('/proc/meminfo'):
        k = l.split(':')[0]
        if k in ('Dirty', 'Writeback', 'NFS_Unstable', 'WritebackTmp'):
            out[k] = int(l.split()[1])
    text = open('/proc/self/mountstats').read()
    for chunk in text.split('device ')[1:]:
        if f' mounted on {mnt} with fstype nfs' in chunk:
            for l in chunk.splitlines():
                s = l.split()
                if s and s[0] in ('WRITE:', 'COMMIT:'):
                    out[s[0][:-1]] = [int(x) for x in s[1:]]
                elif s and s[0] == 'bytes:':
                    out['bytes'] = [int(x) for x in s[1:]]
    return out


def mount_of(path):
    path, best = os.path.realpath(path), ''
    for l in open('/proc/self/mounts'):
        m = l.split()[1]
        if (path == m or path.startswith(m.rstrip('/') + '/')) and len(m) > len(best):
            best = m
    return best


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--side', choices=['server', 'client'], required=True)
    p.add_argument('--pool', help='ZFS pool of the data directory (server side)')
    p.add_argument('--dir', help='data directory on the NFS mount (client side)')
    p.add_argument('--seconds', type=int, default=3 * 3600)
    p.add_argument('--until-inactive', help='stop 30 s after this file disappears (once seen)')
    p.add_argument('--out', required=True)
    a = p.parse_args()
    if a.side == 'server' and not a.pool:
        p.error('--side server needs --pool')
    if a.side == 'client' and not a.dir:
        p.error('--side client needs --dir')
    mnt = mount_of(a.dir) if a.side == 'client' else None
    state, t0, seen, gone = {}, time.time(), False, None
    with open(a.out, 'a', buffering=1) as f:
        f.write(json.dumps({'start': t0, 'side': a.side, 'mount': mnt, 'pool': a.pool}) + '\n')
        while time.time() - t0 < a.seconds:
            t = time.time()
            rec = {'t': round(t, 3)}
            rec.update(server_sample(a.pool, state) if a.side == 'server' else client_sample(mnt))
            f.write(json.dumps(rec) + '\n')
            if a.until_inactive:
                if os.path.exists(a.until_inactive):
                    seen, gone = True, None
                elif seen:
                    gone = gone or t
                    if t - gone > 30:
                        break
            time.sleep(max(0, 1 - (time.time() - t)))


if __name__ == '__main__':
    main()
