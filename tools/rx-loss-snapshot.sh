#!/bin/bash
# Read-only snapshot of the counters that show packet loss on a receive interface,
# plus the peak rate seen at a short sampling interval.
# usage: rx-loss-snapshot.sh <interface> [seconds=10] [interval_ms=100]
# Run it before and after a run (or during one) and compare the counters.
set -u
IF=${1:?usage: $0 <interface> [seconds] [interval_ms]}
SEC=${2:-10}
MS=${3:-100}
echo "== $(date -Is) $(hostname) $IF"
echo "-- link"; ip -s link show "$IF" 2>&1 | head -8
echo "-- ethtool -g (ring)"; ethtool -g "$IF" 2>&1 | head -12
echo "-- ethtool -S (drop/error related)"
ethtool -S "$IF" 2>&1 | grep -i -E 'drop|miss|err|fifo|no_buf|discard|pause|over' | grep -v -E ': 0$' || echo "(all zero or not available)"
echo "-- softnet_stat (per CPU: processed dropped time_squeeze)"
awk '{printf "cpu%d %d %d %d\n", NR-1, strtonum("0x"$1), strtonum("0x"$2), strtonum("0x"$3)}' /proc/net/softnet_stat | awk '$3>0||$4>0'
echo "-- nstat (Tcp/Udp loss related, since boot)"
nstat -az 2>/dev/null | grep -E 'TcpRetransSegs|TcpExtTCPLostRetransmit|TcpExtTCPTimeouts|TcpExtTCPRcvQDrop|TcpExtTCPBacklogDrop|TcpExtListenDrops|TcpExtTCPRcvCollapsed|TcpExtPruneCalled|UdpInErrors|UdpRcvbufErrors|IpInDiscards' 
echo "-- sysctl"; sysctl net.core.rmem_max net.core.rmem_default net.core.netdev_max_backlog 2>&1
echo "-- peak rate over ${SEC}s at ${MS} ms"
python3 - "$IF" "$SEC" "$MS" <<'PY'
import sys, time
i, sec, ms = sys.argv[1], float(sys.argv[2]), float(sys.argv[3]) / 1000
p = f"/sys/class/net/{i}/statistics/rx_bytes"
rd = lambda: int(open(p).read())
rates = []
t0 = time.monotonic(); b0 = rd(); t_prev, b_prev = t0, b0
while time.monotonic() - t0 < sec:
    time.sleep(ms)
    t, b = time.monotonic(), rd()
    rates.append((b - b_prev) * 8 / (t - t_prev) / 1e9)
    t_prev, b_prev = t, b
rates.sort()
n = len(rates)
print(f"mean {(b_prev-b0)*8/(t_prev-t0)/1e9:.2f} Gbps  p50 {rates[n//2]:.2f}  p99 {rates[int(n*.99)]:.2f}  max {rates[-1]:.2f}  ({n} samples)")
PY
