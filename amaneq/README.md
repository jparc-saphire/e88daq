# amaneq

Tools and settings for the AMANEQ boards (MIKUMARI root, Str-HRTDC, B2TT trigger receiver).

## Control tools

`build-control-tools.sh <work-dir>` builds, at the commits pinned in `../manifests/upstream.yaml`:

- [hul-common-lib](https://github.com/spadi-alliance/hul-common-lib): `read_register`, `write_register`, `set_hbfstate`, ...
  (`<work-dir>/hul-common-lib/install/bin/`)
- [amaneq-soft](https://github.com/spadi-alliance/amaneq-soft): Str-HRTDC tools, including `initialize`
  (DDR alignment and LUT calibration of both mezzanines; `<work-dir>/amaneq-soft/install/StrHRTDC/bin/`)

The script prints the SHA-256 of every installed tool. Builds are host-specific, so record the hashes of the build that is used on the DAQ host.

## Mezzanine settings

`mznctl.py` reads, for the mezzanines named in a configuration file (`../config/mezzanines.yaml.example`), the firmware
version (0xE010) and the control register (0x2010), using amaneq-soft's `read_mzn_register` and `write_mzn_register`.

```bash
mznctl.py survey --manifest <setup.yaml> --config <mezzanines.yaml> --reader <read_mzn_register> --out <new-dir>   # read only
mznctl.py check  ... same options                                                                                    # read only; exit 1 if it differs from the configuration
mznctl.py set    ... --writer <write_mzn_register> --yes                                                             # writes
```

- With the firmware without ToT, bit 2 of the control register (value 0x4) swaps leading and trailing edges of the 32 channels
  of one mezzanine. It returns to 0 when the mezzanine FPGA is reloaded and at every `sync_reset`, so run `set` (or `check`) before every run.
- `set` changes bit 2 only (read-modify-write; bit 0 and 1 keep their values), reads back, and refuses before the first write if
  an inversion is requested on a mezzanine whose firmware is not the one without ToT. The configuration has to be complete: every HR-TDC board of the setup is listed and every listed mezzanine has an explicit `inversion` (0 or 1), otherwise `check`, `set` and `daqctl run` refuse (`survey` only reports it).
- Every command leaves `<new-dir>/report.json` (readings, written values, problems).
- `daqctl.py status|run --mezzanines <config> --mzn-reader <read_mzn_register>` reads the same registers (read only), puts them in the report,
  and `run` refuses when a configured inversion differs. The readings go to the run list entry (`daq.samplers[].mezzanines`).
  With `--mzn-writer <write_mzn_register>`, `run` sets the inversions itself when they are the only difference (see `../run-control/README.md`).

## Mezzanine scaler monitor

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
- The optional `board_health` configuration adds slow XADC polling with `amq-board-health`, built by
  `build-control-tools.sh`. Explicit manifest board names select base FPGAs and their configured mezzanines.
  The collector shares its board lock across both polling threads and cooperating local/NFS processes.
  Base temperature, VCCINT and VCCAUX and mezzanine temperature are exported as `e88_amaneq_board_*`.
  The reader selects DRP read mode/address and executes reads, but never writes DRP data or changes alarm thresholds.
  Coordinate this separate hardware operation before enabling it. Mezzanine voltage rails are unverified and
  omitted; `voltage_supported=0` identifies them. Failed/blocked reads remove values, while `sample_age_seconds`
  tracks the last successful sample. Raw readings use separate daily `amaneq-board-*.jsonl` files.
  Board health appears on its own Grafana dashboard. UI labels Mezzanine up/down correspond to the stable
  internal slot identifiers `up`/`low`, respectively.
- The optional `sem` configuration adds the SEM (single-event upset mitigation) state of the base FPGA and the
  mezzanines, read by `monitor/sem_monitor.py` (pure Python, no vendor library) inside the scaler cycle, under the
  same lock, every `every_cycles` cycles. Per FPGA it reads the SDS status byte (bit 4: SEM watchdog alarm, bit 5:
  uncorrectable error, sticky) and the 16-bit correction count. The count is read byte by byte, so it is read twice
  (three times when the two differ) and a value is taken only when two readings agree. Exported as
  `e88_amaneq_sem_corrections_total{board,fpga}` (corrections since the collector started),
  `..._correction_count` (the register: corrections since the FPGA was last configured or reset),
  `..._count_clears_total` (times the register fell back to a lower value, i.e. the FPGA was reconfigured or reset;
  a fall from 2^15 or more is taken as a wrap past 2^16 instead), `..._alarm{alarm=watchdog|uncorrectable}`,
  `..._read_ok`, `..._sample_age_seconds`,
  `..._board_stopped{board}`, `..._targets` (the number of FPGAs configured) and
  `..._target_info{board,fpga,role,kind}` (role `hrtdc`, `receiver` or `root`); raw readings go to daily
  `amaneq-sem-*.jsonl` files, with the local time and its offset, the role of each board and, per FPGA, the seconds
  since its previous good sample (a change of the count happened within that interval, not at the reading). A raised alarm is also printed
  on standard error. Nothing is done to the board: an uncorrectable error needs a reconfiguration (`../run-control/daqctl.py reconfig`), which is an
  operator decision.
- `sem.base_only` adds the base FPGA of boards without mezzanines: the B2TT receiver (role `receiver`) and the
  MIKUMARI primary (role `root`). Each entry names a board of the manifest's `operational_control` with that role
  and gives `expected_identity`, which must equal the manifest's `identity_value` for it. The identity register is
  fixed by the role: the receiver's build-flavor word `0x31600000` (its BCT version is shared with other images) and
  the root's BCT version `0xE0100000`. The receiver is reached at its data-source endpoint and the root at
  `timing_root`. Only these identity registers and the SDS registers (status `0xC0000000`, count `0xC1000000` and
  `0xC1010000`) can be read; no write, bus-bridge transaction or scaler read can be sent to these boards. A stop of
  one of them also stops board health for it, and the other boards go on. The SEM metrics carry `board=receiver`
  or `board=root` with `fpga=base`.
- `monitor/sem_discord.py` (posting as "AMANEQ SEU monitor") posts the SEM uncorrectable alarm to a Discord channel. It reads only the collector's
  metrics and the DAQ run mark `<data dir>/.daq-active`, and never accesses a board. While an FPGA reports the
  alarm it posts a message, repeated every minute while a run is being taken and every five minutes otherwise
  (`--running-interval`, `--stopped-interval`); a newly raised FPGA is posted at once, and one message reports the
  clear only when every alarmed FPGA reads 0 in a fresh sample (`--max-age`, 300 s by default); an FPGA the
  collector did not report, or reported from an older sample, is kept as raised, and FPGAs that recover while
  others stay raised are named in that final message. The receiver and the primary are named with their kind, for
  example `receiver/base (B2TT Receiver)`. Mentions are disabled. The webhook file is the one
  written by `../run-control/run_discord.py --configure`. Without `--apply` the messages are only printed:

  ```sh
  python3 amaneq/monitor/sem_discord.py --metrics http://<listen>/metrics --data-dir <data dir> --once
  python3 amaneq/monitor/sem_discord.py --metrics http://<listen>/metrics --data-dir <data dir> --webhook <file> --apply --test-post
  python3 amaneq/monitor/sem_discord.py --metrics http://<listen>/metrics --data-dir <data dir> --webhook <file> --apply
  ```
  With `--apply`, the optional `--alarm-dir` publishes new uncorrectable alarms
  for [automatic recovery](../run-control/README.md#alarm-recovery). This can
  trigger board reconfiguration in opted-in sessions. The DAQ status worker
  forwards job start and completion notices to the run channel. The SEM
  worker continues to report FPGA alarms and clears to its own channel.
  Test posts and dry runs leave the queue untouched.
  `--ignore-fpga <fpga>` (repeatable, for example `--ignore-fpga up --ignore-fpga low`) leaves the FPGAs with
  that `fpga` label out of both the posts and the recovery alarms. A base reconfiguration does not reload the
  HR-TDC mezzanines, so it cannot clear their alarm. The collector and the dashboard still show them.
- `monitor/scaler_discord.py` (posting as "AMANEQ scaler monitor") posts jumps of the scaler rate per detector
  plane to a Discord channel. It reads only the collector's metrics and the run mark, sums the rates of the mapped
  channels of each plane (`e88_amaneq_channel_info{mapped="1"}`) and keeps one-minute means. The typical value of a
  plane is the median of its one-minute means taken during runs over the last 24 hours, kept in a state file across
  restarts (an hour of runs is needed before it is used). A plane is reported when, for two minutes in a row, its
  mean is above 1 kHz and either more than three times the typical value or more than twice the mean of the
  previous ten minutes while that mean was at least half the typical value (a plane coming back with the beam is
  not a jump). Alarms are posted only during a run or within an hour after one; planes starting in the same minute
  share a message, and one message reports a plane back after ten quiet minutes. All factors are options.

  ```sh
  python3 amaneq/monitor/scaler_discord.py --metrics http://<listen>/metrics --data-dir <data dir> --state <file>
  python3 amaneq/monitor/scaler_discord.py --metrics http://<listen>/metrics --data-dir <data dir> --state <file> --webhook <file> --apply
  ```
- The SEM reader is stricter than the scaler reader, because a mezzanine that does not answer a bus-bridge request
  blocks the RBCP of the whole board until a power cycle. It checks every address against a fixed allow list before
  sending (the bus-bridge write command cannot be built; the only writes are the base FPGA's bridge transmit and
  execute registers), sends one byte per transaction, and never resends. Before the first SEM read it checks the
  base and mezzanine firmware versions (BCT `0xE010`, 32 bits) against `expected_base_version` and
  `expected_mezzanine_version` (one value or a list of accepted values). A timeout, bus error, malformed reply or version mismatch stops the board: the
  collector does not access it again, and writes `<archive_dir>/sem-stopped/<board>.json` with the reason and the
  last packet, so that a restarted collector keeps away from it too. Remove that file after checking the board to
  resume, then restart the collector. While a board is stopped, the scaler and board-health readers skip it too
  (`board_stopped`).

## Board settings

Channel masks, thresholds, pairing bypass, and ToT filter settings, and tools to read them back, will be added here.
Firmware is not kept in this repository.

### Detector names from runtime parameters

Set `param_index`, `param_run` and explicit `slot_channel_offsets` in the collector settings to use the parameter
index and channel-map v1 format. The run is a reference for selecting the wiring version; it does not track the
current DAQ run automatically. Verify which physical mezzanine supplies board channels 0..31 and 32..63.
The private parameter files stay outside this repository. They are read at startup, and their hashes, chosen run
and slot offsets are recorded with the raw snapshots. Restart to change the map.

`e88_amaneq_channel_info{board,slot,ch,mapped,detector,module,layer,segment,side,name,plane}` is a mapping gauge.
Join it to the existing raw channel-rate series in Grafana. This preserves the board view and avoids confusing
unmapped inputs with zero-rate detector channels. Plane names are detector/module/layer keys; `name` is the signal
name from the channel map. Rates remain electronics hit rates, not particle counts or detector efficiencies.

### Missing and duplicated heartbeat-frame records

The UDP scaler snapshot contains the instantaneous heartbeat count/frame number, not dedicated lost/duplicate
HBF counters. It cannot establish which HBFs the DAQ received between snapshots. A separate data-side observer
uses the pinned online analyzer's `core/format`; the decoding is not reimplemented here.

```sh
cmake -S amaneq/monitor -B <build-directory>
cmake --build <build-directory>
python3 amaneq/monitor/heartbeat_monitor.py --reader <build-directory>/amq-heartbeat-ids \
  --input <explicit-unfiltered-filesink-file> --unfiltered-input --output <heartbeat-diagnostics.json>
```

Add `--follow` to watch the same growing file after coordinating its disk/CPU load with the DAQ operator.
The observer never discovers files automatically or connects to a live DAQ socket. Start a new observer for each
run/file; no continuity is inferred across runs. Do not use prescaled or filtered inputs: deliberate removal would
look like missing HBFs. A fully absent FEM also needs observation-age monitoring; no terminal-loss estimate is made.

Set `heartbeat_diagnostics` in the scaler collector configuration to the atomic JSON snapshot path. Without a valid
snapshot, only disabled/failed-source health is reported; zero-loss counters are not invented. The output includes
`e88_amaneq_heartbeat_{observed,duplicates,missing,late,recovered,discontinuities,invalid_frames}_total`, pending-gap
and observation-age gauges, and observer readable/running/age status. A finished offline scan reports running=0.

Frame IDs are 24-bit modulo counters. Within the default 512-frame reorder window, late arrivals fill pending gaps;
only gaps older than that window become missing counts. Duplicate detection is bounded by the same window. Large
forward steps (over 65536) or backward steps beyond the window are discontinuities, not millions of missing frames.
A discontinuity abandons pending gaps separately. No initial or terminal losses are inferred. One stored HBF is
counted once even if it contains repeated identical delimiters; missing or conflicting IDs count as invalid records.
These are missing records in the observed input, not proof of which board/network/software stage lost data.
