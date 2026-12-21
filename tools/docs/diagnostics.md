# Network and write-path diagnostics

This page describes the read-only tools that look at the network and the write path of the DAQ hosts.

[Back to the tools README](../README.md)

Run them on the DAQ hosts during or around a run. They read counters and logs and do not change any setting.

- `rx-loss-snapshot.sh <interface> [seconds] [interval_ms]` — the loss-related counters of a receive interface (link, ring, `ethtool -S`,
  softnet, `nstat`, socket buffer sysctls) and the peak receive rate at a short interval. Take it before and after a run and compare.
- `tcp-peer-sample.py <peer-prefix> [seconds] [interval_ms] [out.csv]` — per board connection (`ss -tin`): receive rate, receive queue,
  out-of-order and duplicate-ACK counters, RTT. Board-side loss shows up as out-of-order packets and a rate that stalls and catches up.
- `write_path_sampler.py --side server|client` — one JSON line per second: on the NFS server the ZFS transaction groups and write throttle
  of `--pool`, the nfsd counters and disk totals; on the writing host the dirty/writeback memory and the WRITE/COMMIT counters of the mount
  holding `--dir`. `--until-inactive FILE` stops 30 s after the run mark has gone. It never opens the run file being written.
- `filesink_stall_vs_dirty.py` — per session, the seconds in which the FileSink took in nothing (from its per-second log, read over ssh)
  against the dirty memory of the writing host from Prometheus (`--prometheus-url`, `--instance`).
- `nfs_write_probe.py` — writes a test file to the data storage (zeros, random bytes or bytes of a run file, optionally paced) and records
  the time of every `write()` and the NFS client counters. Use it only while no DAQ session is running. `--txg POOL` samples the ZFS
  transaction groups on the server side instead.
- `run_guarded.sh DATA_DIR LOG -- command ...` — runs a command (for example an offline analysis on a DAQ host) only while no run is
  being taken, and kills it if the run mark `DATA_DIR/.daq-active` appears (exit status 99).
