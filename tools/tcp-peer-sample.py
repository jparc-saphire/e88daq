#!/usr/bin/env python3
"""Sample the TCP connections to the front-end boards, read-only.

Per connection (one per board) it records the receive rate, the receive queue,
out-of-order and duplicate-ACK counters and the RTT, from `ss -tin`.
Run it on the receiving host (the one the boards connect to) during a run.

usage: tcp-peer-sample.py <peer-prefix> [seconds=30] [interval_ms=100] [out.csv]
  peer-prefix: start of the board addresses (for example the first three octets and a dot)
Packet loss on the board's side shows up as out-of-order packets (rcv_ooopack)
and a rate that stalls then catches up; the retransmissions themselves are only
visible in a packet capture (see the tcpdump line printed at the end).
"""
import re, subprocess, sys, time

prefix = sys.argv[1]
seconds = float(sys.argv[2]) if len(sys.argv) > 2 else 30
interval = float(sys.argv[3]) / 1000 if len(sys.argv) > 3 else 0.1
out = open(sys.argv[4], "w") if len(sys.argv) > 4 else sys.stdout
FIELDS = ("bytes_received", "rcv_ooopack", "dsack_dups", "segs_in")


def sample():
    text = subprocess.run(["ss", "-tin"], capture_output=True, text=True).stdout.splitlines()
    rows = {}
    for head, detail in zip(text[1::2], text[2::2]):
        parts = head.split()
        if len(parts) < 5 or not parts[4].startswith(prefix) or parts[0] != "ESTAB":
            continue
        d = {k: int(m.group(1)) if (m := re.search(rf"\b{k}:(\d+)", detail)) else 0 for k in FIELDS}
        d["recvq"] = int(parts[1])
        d["rtt"] = float(m.group(1)) if (m := re.search(r"\brtt:([\d.]+)", detail)) else 0.0
        d["retrans"] = int(m.group(1)) if (m := re.search(r"\bretrans:\d+/(\d+)", detail)) else 0
        rows[parts[4]] = d
    return rows


print("t_s,peer,Mbps,recvq,ooo_total,dsack_total,retrans_total,rtt_ms", file=out)
t0 = prev_t = time.monotonic()
prev = sample()
peak = {}
while time.monotonic() - t0 < seconds:
    time.sleep(interval)
    now, cur = time.monotonic(), sample()
    for peer, d in cur.items():
        if peer in prev:
            mbps = (d["bytes_received"] - prev[peer]["bytes_received"]) * 8 / (now - prev_t) / 1e6
            peak[peer] = max(peak.get(peer, 0), mbps)
            print(f"{now-t0:.3f},{peer},{mbps:.1f},{d['recvq']},{d['rcv_ooopack']},{d['dsack_dups']},{d['retrans']},{d['rtt']}", file=out)
    prev, prev_t = cur, now
last = prev
print(f"# {len(last)} connections; peak Mbps per peer: " +
      ", ".join(f"{p} {v:.0f}" for p, v in sorted(peak.items())), file=sys.stderr)
print("# for retransmissions per board, capture headers only and count them:\n"
      "#   tcpdump -i <if> -s 96 -w x.pcap 'tcp and net <prefix>0/24'   (needs privilege)\n"
      "#   tshark -r x.pcap -Y tcp.analysis.retransmission -T fields -e ip.src | sort | uniq -c",
      file=sys.stderr)
