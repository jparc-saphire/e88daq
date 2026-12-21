# Mezzanine scaler monitor

This page explains the monitor that reads the scalers of the HR-TDC mezzanines and serves them to Prometheus.

[Back to the AMANEQ README](../README.md)

`monitor/` reads the free-running scalers of the Str-HRTDC mezzanines (hit counts of the 32 channels, throttling and
run times) at a fixed period, keeps every reading, and serves counters for Prometheus.

The mezzanine scaler monitor (amaneq/monitor) passed loopback tests and a bounded two-snapshot test of fourteen mezzanines.
Collection took about 0.103 seconds per cycle. Optional runtime parameter mapping and a separate file-based heartbeat
observer are available; the latter reuses the online analyzer format library. Continuous operation and its effect on an active DAQ have not been verified.

- `monitor/amq_mzn_scaler.cc` (`amq-mzn-scaler <board-ip> up,low`, built by `build-control-tools.sh`) reads the scalers
  of one board and prints one JSON line per mezzanine. It writes nothing to the mezzanines: unlike amaneq-soft's
  `read_mzn_scr`, it does not reset a FIFO that is not empty (it empties it by reading and reports the mezzanine as not
  read), and a failed or resent RBCP transaction makes the mezzanine "not read" instead of giving shifted words.
  Each 32-bit word takes 4 bus-bridge transactions (24 RBCP packets), about 1,200 packets per mezzanine.
- `monitor/amaneq-monitor.py serve --config <file>` (settings: `../config/amaneq-monitor.yaml.example`) reads all HR-TDC
  boards of the setup in parallel on a fixed grid of the configured period, appends one JSON line per reading to a
  daily file (`amaneq-scaler-YYYYMMDD.jsonl`; never deleted by the monitor), and serves at `/metrics`:
  `e88_amaneq_scaler_hits_total{board,slot,ch}`, `..._realtime_seconds_total`, `..._daqrun_seconds_total`,
  `..._throttle_seconds_total{kind}`, `..._mikumari_errors_total`, `..._last_rate_hz{board,slot,ch}`, `..._read_ok`,
  `..._reads_total{result}`, `..._read_seconds`, `..._counter_resets_total`, `e88_amaneq_monitor_cycles_total{result}`.
  `once` reads one time and prints the record and the metrics.
- Use a period equal to (a multiple of) the accelerator cycle. The totals change only at readings, so in Prometheus
  `rate(e88_amaneq_scaler_hits_total[W]) / on(board,slot) group_left rate(e88_amaneq_scaler_realtime_seconds_total[W])`
  gives channel rates normalized by the board clock. Use at least four scrape intervals for W. Sampling jitter,
  skipped reads and exporter restarts affect the effective averaging window.
- The 32-bit counters are free running (a run start does not reset them). Increases are taken modulo 2^32; an interval
  whose RealTime increase disagrees with the host time is counted as a counter reset and not added, and so is an
  interval longer than `max_interval_seconds` (a fast channel can wrap in a few minutes).
- Board access is serialized through an exclusive lock on the configured file: a reading is skipped while another
  process holds it. Pass `--board-lock <same-file>` to `mznctl.py` and `run-control/daqctl.py`; both require the
  lock before board access. Manual commands fail immediately on contention. Automatic reconfiguration waits
  up to 30 seconds for the lock. daqctl releases it after preflight/preparation so the monitor can read during
  the session. Session launchers must forward this option explicitly. Wrap direct vendor tools with
  `flock -n <same-file> <command> ...`; advisory locking cannot protect against unwrapped tools.
  The collector holds both BSD flock and POSIX record locks: Linux NFS clients translate flock to record locks,
  whereas local filesystem flock uses a separate lock family. Verify exclusion in both directions on the actual mounts
  before starting collection. Use a persistent lock outside temporary directories shared by every operator and service.
  Do not unlink an active lock.
- Failed or skipped reads remove instantaneous rates and report `read_ok=0`. Counters keep their accumulated values;
  check `time() - e88_amaneq_monitor_last_reading_unixtime` as well to detect a stopped collector.
  JSONL records include the reader, collector configuration, setup manifest and mezzanine configuration hashes.
