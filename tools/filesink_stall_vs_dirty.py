#!/usr/bin/env python3
"""Per session: FileSink intake stalls (from its per-second log) against the NFS client's dirty memory (Prometheus).

A stall is a run of seconds with no FileSink intake between seconds with intake (the end of a run is not one). The
dirty memory is e88_host_memory_dirty_bytes of the writing host over the seconds with intake. Reads the session logs
over ssh (read only) and Prometheus (for example through a Grafana datasource proxy).

  tools/filesink_stall_vs_dirty.py --host USER@HOST --sessions /opt/e88daq/state/sessions \
      --prometheus-url URL/api/v1/query_range --instance INSTANCE --out OUT.json
"""
import argparse, datetime, json, re, statistics, subprocess, urllib.parse, urllib.request

LINE = re.compile(r'^\[(\d\d):(\d\d):(\d\d)\]\[INFO\] in\[0\]: in: (\d+) \(([\d.e+]+) MB\)')


PROM_URL = None   # --prometheus-url


def seconds(text, day):
    out, prev, base = [], None, day
    for line in text.splitlines():
        m = LINE.match(line)
        if not m:
            continue
        hh, mm, ss, _, mb = m.groups()
        t = base.replace(hour=int(hh), minute=int(mm), second=int(ss))
        if prev is not None and t < prev - datetime.timedelta(hours=1):  # past midnight
            base += datetime.timedelta(days=1)
            t += datetime.timedelta(days=1)
        prev = t
        out.append((t.timestamp(), float(mb)))
    return out


def prom(query, start, end, step=15):
    u = PROM_URL + '?' + urllib.parse.urlencode({'query': query, 'start': int(start), 'end': int(end), 'step': step})
    r = json.load(urllib.request.urlopen(u, timeout=60))['data']['result']
    return [(float(t), float(v)) for t, v in r[0]['values']] if r else []


def main():
    global PROM_URL
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--host', required=True)
    p.add_argument('--sessions', required=True)
    p.add_argument('--instance', required=True, help='Prometheus instance label of the writing host')
    p.add_argument('--prometheus-url', required=True, help='Prometheus query_range URL')
    p.add_argument('--min-active', type=int, default=60, help='skip sessions with fewer seconds of intake')
    p.add_argument('--out', required=True)
    a = p.parse_args()
    PROM_URL = a.prometheus_url
    ls = subprocess.run(['ssh', a.host, f'ls -d {a.sessions}/*/timeframe/FileSink.log'], capture_output=True, text=True).stdout.split()
    rows = []
    for path in ls:
        name = path.split('/')[-3]
        try:
            day = datetime.datetime.strptime(name[:8], '%Y%m%d')
        except ValueError:
            continue
        text = subprocess.run(['ssh', a.host, f'grep -a "in\\[0\\]: in:" {path}'], capture_output=True, text=True).stdout
        secs = seconds(text, day)
        active = [t for t, mb in secs if mb > 0]
        if len(active) < a.min_active:
            continue
        stalls, cur, seen_active = [], 0, False
        for t, mb in secs:
            if mb > 0:
                if cur and seen_active:
                    stalls.append({'end_unix': t, 'seconds': cur})
                cur, seen_active = 0, True
            elif seen_active:
                cur += 1
        stalls = [s for s in stalls if s['seconds'] <= 60]  # longer gaps are pauses between runs, not stalls
        mbs = [mb for _, mb in secs if mb > 0]
        dirty = prom(f'e88_host_memory_dirty_bytes{{instance="{a.instance}"}}/1e9', active[0], active[-1])
        act = set(int(t) // 15 for t in active)
        dvals = [v for t, v in dirty if int(t) // 15 in act]
        rows.append({'session': name, 'active_s': len(active), 'mean_mb_s': round(statistics.mean(mbs), 1),
                     'stalls': len(stalls), 'stall_max_s': max([s['seconds'] for s in stalls] or [0]),
                     'stalls_per_hour': round(len(stalls) / len(active) * 3600, 1),
                     'dirty_median_gb': round(statistics.median(dvals), 2) if dvals else None,
                     'dirty_p90_gb': round(sorted(dvals)[int(len(dvals) * 0.9)], 2) if dvals else None,
                     'stall_list': stalls})
        r = rows[-1]
        print(f"{name} active {r['active_s']:6d}s {r['mean_mb_s']:7.1f} MB/s stalls {r['stalls']:3d} max {r['stall_max_s']:2d}s "
              f"({r['stalls_per_hour']:5.1f}/h) dirty median {r['dirty_median_gb']} p90 {r['dirty_p90_gb']} GB", flush=True)
    json.dump(rows, open(a.out, 'w'), indent=1)


if __name__ == '__main__':
    main()
