# Mezzanine scaler monitor

This page explains the monitor that counts the hits on every channel of the HR-TDC mezzanines and serves the counts to Prometheus.
It also explains the board lock, which every tool that accesses the boards should share.

[Back to the AMANEQ README](../README.md).
For words such as *mezzanine*, *RBCP*, *throttling* or *heartbeat*, see the [glossary](../../docs/glossary.md).


## What it does

`monitor/` reads the free-running scalers of the Str-HRTDC mezzanines at a fixed period.
A scaler is a counter on the board.
The scalers count the hits of the 32 channels, the throttling time and the run times.

The monitor keeps every reading and serves counters for Prometheus.
Prometheus is a monitoring server that collects numbers (*metrics*) from programs over HTTP and stores them as time series.
Grafana is a web tool that draws these time series as dashboards.

The monitor has two programs:

- the reader `amq-mzn-scaler`, which reads one board;
- the collector `amaneq-monitor.py`, which runs the readers for all boards and serves the metrics.


## What has been tested

The mezzanine scaler monitor (`amaneq/monitor`) passed loopback tests and a bounded two-snapshot test of fourteen mezzanines.
In a loopback test, the board is replaced by a program on the local host that answers like the board.
Collection took about 0.103 seconds per cycle.

Optional runtime parameter mapping ([detector names](detector-names.md)) and a separate file-based heartbeat observer ([heartbeat-frame records](heartbeat-records.md)) are available.
The heartbeat observer reuses the online analyzer format library.

Continuous operation and its effect on an active DAQ have not been verified.


## The reader: amq-mzn-scaler

`monitor/amq_mzn_scaler.cc` is built by [build-control-tools.sh](control-tools.md).
It is run as `amq-mzn-scaler <board-ip> up,low`, where `<board-ip>` is the address of one board.
It reads the scalers of that board and prints one JSON line per mezzanine.

It writes nothing to the mezzanines.
Unlike amaneq-soft's `read_mzn_scr`, it does not reset a FIFO (a first-in first-out buffer) that is not empty.
Instead it empties the FIFO by reading and reports the mezzanine as not read.

A failed or resent RBCP transaction makes the mezzanine "not read" instead of giving shifted words.

Each 32-bit word takes 4 bus-bridge transactions (24 RBCP packets), about 1,200 packets per mezzanine.
The bus bridge is the path through which the base FPGA of the board reaches the mezzanines.


## Run the collector

The settings template is `../../config/amaneq-monitor.yaml.example`.
Copy it to `config/local/` and fill it in.

```
monitor/amaneq-monitor.py serve --config <file>
monitor/amaneq-monitor.py once --config <file>
```

`serve` reads all HR-TDC boards of the setup in parallel, on a fixed grid of the configured period.
It appends one JSON line per reading to a daily file, `amaneq-scaler-YYYYMMDD.jsonl`.
The monitor never deletes these files.

`once` reads one time and prints the record and the metrics.

### Metrics

`serve` serves these metrics at `/metrics`:

- `e88_amaneq_scaler_hits_total{board,slot,ch}`
- `e88_amaneq_scaler_realtime_seconds_total`
- `e88_amaneq_scaler_daqrun_seconds_total`
- `e88_amaneq_scaler_throttle_seconds_total{kind}`
- `e88_amaneq_scaler_mikumari_errors_total`
- `e88_amaneq_scaler_last_rate_hz{board,slot,ch}`
- `e88_amaneq_scaler_read_ok`
- `e88_amaneq_scaler_reads_total{result}`
- `e88_amaneq_scaler_read_seconds`
- `e88_amaneq_scaler_counter_resets_total`
- `e88_amaneq_monitor_cycles_total{result}`

The labels in braces name the board, the mezzanine slot (`up` or `low`) and the channel (`ch`).


## Choose the period and read the rates

Use a period equal to (a multiple of) the accelerator cycle.

The totals change only at readings.
So in Prometheus this expression gives channel rates normalized by the board clock:

```
rate(e88_amaneq_scaler_hits_total[W]) / on(board,slot) group_left rate(e88_amaneq_scaler_realtime_seconds_total[W])
```

`W` is the averaging window.
Use at least four scrape intervals for W; a scrape is one collection of the metrics by Prometheus.
Sampling jitter, skipped reads and exporter restarts affect the effective averaging window.


## How the counters are added up

The 32-bit counters are free running: a run start does not reset them.
Increases are taken modulo 2^32.

Some intervals are counted as a counter reset and not added:

- an interval whose RealTime increase disagrees with the host time;
- an interval longer than `max_interval_seconds` (a fast channel can wrap in a few minutes).

RealTime is the scaler that counts the time of the board clock.


## Share the boards with other tools

Board access is serialized through an exclusive lock on the configured file.
A reading is skipped while another process holds it.

Pass `--board-lock <same-file>` to `mznctl.py` and `run-control/daqctl.py`.
Both require the lock before board access.
Manual commands fail immediately on contention.
Automatic reconfiguration waits up to 30 seconds for the lock.

daqctl releases the lock after preflight/preparation, so the monitor can read during the session.
Session launchers must forward this option explicitly.

Wrap direct vendor tools with `flock -n <same-file> <command> ...`.
Advisory locking cannot protect against unwrapped tools.

The collector holds both BSD flock and POSIX record locks.
Linux NFS clients translate flock to record locks, whereas local filesystem flock uses a separate lock family.
NFS is the network file system that shares directories between hosts.
Verify exclusion in both directions on the actual mounts before starting collection.

Use a persistent lock outside temporary directories shared by every operator and service.
Do not unlink an active lock.

See also [Sharing board access with the scaler monitor](../../run-control/README.md#sharing-board-access-with-the-scaler-monitor) in run control.


## Detect a failed read or a stopped collector

Failed or skipped reads remove instantaneous rates and report `read_ok=0`.
Counters keep their accumulated values.

To detect a stopped collector, check `time() - e88_amaneq_monitor_last_reading_unixtime` as well.

The JSONL records include the reader, collector configuration, setup manifest and mezzanine configuration hashes.
JSONL is a text file with one JSON record per line.


## Optional parts

- [Board health](board-health.md): temperatures and voltages of the boards.
- [SEM monitor](sem-monitor.md): radiation-induced errors in the FPGAs.
- [Discord alerts](discord-alerts.md): alarms posted to a chat channel.
- [Detector names](detector-names.md): detector labels for board channels.
- [Heartbeat-frame records](heartbeat-records.md): missing and duplicated records in a recorded file.
