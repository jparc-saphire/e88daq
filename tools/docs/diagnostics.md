# Network and write-path diagnostics

This page describes the tools that look for the cause of data loss on the DAQ hosts, and what their output means.

[Back to the tools README](../README.md)

If a word on this page is new to you, look it up in the [glossary](../../docs/glossary.md).


## Before you start

These tools look for the cause of data loss on the DAQ hosts.
The loss can happen in the network from the boards, or on the write path to the data storage.

Run these tools on the DAQ hosts during or around a run.

They read counters and logs and do not change any setting.
The one exception is `nfs_write_probe.py`, which writes a test file to the data storage.

Two words are used often below:

- The *write path* is the way from the FileSink to the disk of the data storage.
  Here the data storage is a file server that the writing host reaches over NFS (Network File System).
  The file server keeps the data on ZFS, a file system that collects writes into *transaction groups* and writes each group to disk at once.

- *Dirty memory* is data that a program has written but that the host has not yet sent to the storage.
  *Writeback* is the part of it being sent at the moment.


## Check a network interface for lost packets

```bash
tools/rx-loss-snapshot.sh <interface> [seconds] [interval_ms]
```

It shows the loss-related counters of a receive interface: link, ring (the receive buffer of the network card), `ethtool -S`, softnet, `nstat`, and the socket buffer sysctls.
Softnet and `nstat` are network counters of the Linux kernel, and sysctls are kernel settings.
It also measures the peak receive rate at a short interval.

`<interface>` is the network interface that receives the board data.
Take it before and after a run and compare.

The defaults are 10 seconds at an interval of 100 ms.


## Watch the connection to each board

```bash
tools/tcp-peer-sample.py <peer-prefix> [seconds] [interval_ms] [out.csv]
```

It samples each board connection with `ss -tin`.
For each connection it records the receive rate, the receive queue, the out-of-order and duplicate-ACK counters, and the RTT (round-trip time).

`<peer-prefix>` is the start of the board addresses.
The defaults are 30 seconds at an interval of 100 ms; without `out.csv` it prints to the screen.

Loss on the board side shows up as out-of-order packets, and as a rate that stalls and then catches up.


## Watch the write path once per second

```bash
tools/write_path_sampler.py --side server --pool <pool> --out <file.jsonl>
tools/write_path_sampler.py --side client --dir <data-dir> --out <file.jsonl>
```

Use `--side server` on the file server, with `<pool>` the ZFS pool (the storage volume) of the data directory.
Use `--side client` on the host that writes the run files, with `<data-dir>` the data directory.

It writes one JSON line per second.

- On the NFS server (`--side server`), it records the ZFS transaction groups and the write throttle of `--pool`, the nfsd counters, and the disk totals.
  The write throttle is the way ZFS slows down writers when it cannot keep up; nfsd is the NFS server process.

- On the writing host (`--side client`), it records the dirty and writeback memory, and the WRITE and COMMIT counters of the mount that holds `--dir`.
  WRITE and COMMIT are the two NFS requests that send data to the server and make it permanent.

`--until-inactive FILE` stops 30 s after the run mark has gone.
The run mark is the file `.daq-active` in the data directory, which exists while a run is being taken.

It never opens the run file being written.


## Compare FileSink stalls with the dirty memory

```bash
tools/filesink_stall_vs_dirty.py --host <user@host> --sessions <sessions-dir> --prometheus-url <url> --instance <instance> --out <out.json>
```

For each session, it finds the seconds in which the FileSink took in nothing.
It takes them from the per-second log of the FileSink, read over ssh from `<host>`.

It sets them against the dirty memory of the writing host from Prometheus (`--prometheus-url`, `--instance`).
Prometheus is a server that stores monitoring values over time.


## Measure how fast the storage takes writes

```bash
tools/nfs_write_probe.py --dir <dir-on-storage> --out <out.json>
```

It writes a test file to the data storage and records the time of every `write()` and the NFS client counters.
The bytes can be zeros, random bytes, or bytes of a run file, and the writing can optionally be paced.

**Use it only while no DAQ session is running.**

`--txg POOL` samples the ZFS transaction groups on the server side instead.


## Run a command only while no run is taken

```bash
tools/run_guarded.sh DATA_DIR LOG -- command ...
```

It runs a command, for example an offline analysis on a DAQ host, only while no run is being taken.
It changes nothing by itself.

`DATA_DIR` is the data directory, and `LOG` the file for the output of the command.

It kills the command if the run mark `DATA_DIR/.daq-active` appears.
In that case the exit status is 99.
