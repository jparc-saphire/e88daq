# daqctl.py: check the boards and take runs

This page describes the commands and options of `daqctl.py`.

[Back to the README](../README.md)

`daqctl.py` checks the boards listed in the setup file and takes runs.

```bash
set -a; . config/local/nestdaq.env; set +a
CTL=<work-dir of amaneq/build-control-tools.sh>
READER=$CTL/hul-common-lib/install/bin/read_register
WRITER=$CTL/hul-common-lib/install/bin/write_register
SET_HBFSTATE=$CTL/hul-common-lib/install/bin/set_hbfstate
INITIALIZE=$CTL/amaneq-soft/install/StrHRTDC/bin/initialize
RECONFIG_FPGA=$CTL/hul-common-lib/install/bin/reconfig_fpga
RECONFIG_MZN=$CTL/amaneq-soft/install/StrHRTDC/bin/reconfig_mzn

run-control/daqctl.py status  --reader "$READER" --out <new-dir>
run-control/daqctl.py prepare --reader "$READER" --initialize "$INITIALIZE" --out <new-dir>
run-control/daqctl.py reconfig --reader "$READER" --initialize "$INITIALIZE" --reconfig-fpga "$RECONFIG_FPGA" --out <new-dir>
# add --reconfig-mzn "$RECONFIG_MZN" only to reload the HR-TDC mezzanines from flash too (see below)
run-control/daqctl.py run     --reader "$READER" --writer "$WRITER" --set-hbfstate "$SET_HBFSTATE" \
                              --run-number <E88 run number> --seconds 10 --out <new-dir>
```

`run` also takes `--allow-untagged` (a test; see Release check below), `--hul-trgctl hul/trigger/trgctl.py` (read the HUL firmware
version for the run list; needs `HUL_TRIGGER_IP`, see `../config/hul-trigger.env.example`) and `--hul-state <dir>`
(where `trgctl.py --state-dir` leaves the last parameter files written).
`status` and `run` also take `--mezzanines <config> --mzn-reader <read_mzn_register>`: read the HR-TDC mezzanines' firmware version and control
register (read only, see `../amaneq/README.md`). The readings go to the report and the run list entry; `run` refuses when a polarity inversion
named in the configuration is not set, and warns when a firmware version is not the expected one. With `--mzn-writer <write_mzn_register>`,
`run` instead sets the inversions (as `mznctl.py set`, reading them back) when they are the only difference, and checks again; it
still refuses for anything that writing cannot fix (firmware without inversion, an incomplete configuration). Reloading the mezzanine
FPGAs (a power cycle) clears the inversion, so this saves the separate `mznctl.py set` before the next session. Give reader and writer
wrappers that take the shared board-access lock.

- The setup file is `config/local/setup.yaml` (template: `config/setup.yaml.example`); pass another one with `--manifest`.
  Every entry of `data_sources` needs a board entry of the same name under `operational_control.boards`, and exactly one board has the role `receiver`.
  A board whose `link_mask` is `null` is reported but never counts as linked, so `status` shows its link registers and `prepare`/`run` stop.
- `status` checks for every board: the host route and MAC, the firmware identity, the links, and for HR-TDC the receiver enable and DDR alignment.
  Board preparation checks the route/source and firmware registers directly. It does not require a cached ARP entry or a matching configured MAC address, so a replacement board can use the same endpoint.
  It also checks that the root HBF is off.
  A missing or FAILED neighbor entry (for example left while a board was off) is probed once with `ping` and checked again.
- `prepare` runs `initialize` only on HR-TDC boards that are not ready, and checks the success messages and the state afterwards.
  After power-up or a reset, run `status` and, if needed, `prepare`.
- `reconfig` reloads every AMANEQ base FPGA from flash and then prepares, without touching the crates:
  - It first reads every board (identity and links) and checks that the root HBF is off; a board that does not answer stops
    it before any request.
  - The root goes first. Every MIKUMARI link drops while it reloads; the action waits until the root identity and the links
    of every board are back.
  - Then every other board is reloaded. Reloading an HR-TDC base resets the logic of its mezzanines (forced reset), but
    does not reload them from flash.
  - `--reconfig-mzn <reconfig_mzn>` also reloads the HR-TDC mezzanines from flash through the bus bridge, both before the
    base, one at a time with a pause (`--mzn-gap`, 5 s). It is not the default: a mezzanine starts reloading about 150 ns
    before it answers the bridge, and on some boards it does not answer at all, so the bus controller of the base waits
    until a power cycle. Use it only when the flash contents must be loaded again (for example after an uncorrectable
    SEM error), or reload the mezzanine over JTAG instead.
  - It waits until every identity and link is back (`--reconfig-wait`, 60 s each), then initializes the HR-TDC boards as
    `prepare` does. The report records the requests and how long each wait took (`reconfig`).
  - Only identity, link and HBF registers are read while the boards reload, never a mezzanine: a mezzanine that is still
    loading does not answer the bus bridge, and the bus controller of its board then stops until a power cycle.
  - The reply to a reconfiguration request usually times out, because the board is already reloading. A bus error means
    the bus controller of that board is stuck: the board gets no more requests and is not waited for, the other boards go
    on and are prepared, and the action ends with `FAIL_STOP` naming the board, which needs a power cycle
    (`reconfig.stuck`). A stuck root stops the action at once.
  - With `--reconfig-mzn`, `--skip-mzn-reconfig <board>` (repeatable) leaves the mezzanines of that HR-TDC board out; its
    base is still reloaded.
  - The report keeps every request as it is sent (`reconfig.requests`, with the error of a failed one), so the progress
    is recorded also when the action stops.
  - The board-access lock (`--board-lock`) is held from the first read to the end of the preparation, so the scaler
    monitor does not read a board while it reloads.
  - Use it when the data of an HR-TDC mezzanine is shifted by whole heartbeat frames.
- `run` requires every board ready and the root HBF off. It enables the Receiver record output (and restores it afterwards),
  starts `nestdaq/scripts/run-timeframe-chain.py --live`, switches the root HBF on for the capture and off at the end,
  and checks that the HBF is off again. `--builder separate-stf` uses the older one-file-per-board layout.
- `run --webctl 127.0.0.1:<port>` takes the run from the web controller instead of a fixed `--seconds` capture: initialize the devices,
  press RUN and STOP as often as needed (change the run number in the page between runs), and press END to finish.
  The Receiver output stays enabled for the whole session and is restored afterwards, as in a normal run.
- `run --sc-filter-prescale N --e88-param <e88param>/<series>/index.txt` (timeframe run) also writes `runXXXXXX_sc.dat`, the time frames
  kept by the SC coincidence filter on the TimeFrameBuilder side output (`../online-filter`), with an unbiased prescale of 1 in N.
  `run --prescale-filter N` writes `runXXXXXX_ps.dat` with the plain prescale (1 of N time frames) instead.
  A timeframe run with no side-output filter (and without `--no-file`) still starts, but prints a warning and records it under `warnings` in the report:
  take data with at least `--prescale-filter N`.
  Build the filter first (`../online-filter/README.md`).
- `run --analyzer-http ADDR:PORT` runs a local live monitor. Alternatively `--dqm-bind IPV4:PORT`
  exports the sampled stream for a remote monitor. Both use a dedicated output with or without recording.
  Set `--monitor-prescale N` to offer one in N frames (default 32). Rebuild TimeFrameBuilder first
  and see [the chain documentation](../nestdaq/README.md) for sampling limits and setup.
- `run --no-file` omits the main FileSink. Filters are skipped unless requested with `--filter-without-file`.

- The run number is given explicitly; the page proposes the latest used run number plus one. A run counts as used whether or not it saved a data file: the run files, the run list entries and the post-run records of the session directories are all searched, and a session that was started but never ran uses no number. The data file is `runXXXXXX.dat` (six digits) in the storage directory, and an existing file is never overwritten.
- `<new-dir>` must not exist. `report.json` there records the result, every command, and every response.
- Any unexpected response stops the action. Nothing is retried, reset, or repaired automatically.

`CAPTURE_COMPLETED_REQUIRES_DECODE` means the processes ended normally and data can exist: the data file of the run number is
there, or (with `--webctl`) RUN was pressed at least once (`runs_started`; if the run number was changed in the page, the file
has another name and `note` says so). Check the data with `../tools/` before trusting it. `NO_DATA` means the session ended
without data: no RUN was pressed in the web controller, or a fixed capture wrote no file. `data_file_exists` and
`data_file_bytes` are recorded in both cases. Filter-only sessions report FILTER_ONLY, FILTER_INCOMPLETE or NO_DATA based on worker summaries, without verifying file contents. NO_FILE is the result of a `--no-file` session (with `runs_started`).

## Release check

`run` starts only from a clean tagged checkout of this repository: HEAD exactly on a tag, no local change (untracked files and
modified or moved submodules count; ignored files such as `build/` and `config/local/` do not). The check comes before any board
is touched. `--allow-untagged` starts a test anyway; `report.json` and every run list entry then say `allowed_untagged: true` and
list the problems. `status` and `prepare` are never refused. Replays are not refused either, but their entries record the release too.
`run-timeframe-chain.py --live` applies the same check when it is started directly.

## Sharing board access with the scaler monitor

Pass `--board-lock <file>` to daqctl when the mezzanine scaler collector is enabled, using its configured lock path.
The lock covers board inspection, mezzanine surveys and preparation. Manual commands fail immediately if it is busy.
For automatic reconfiguration the session server sets `E88_AUTO_RECONFIG=1` on the job. Forward this environment
variable through any wrapper. Before any board access, daqctl retries a busy lock every half second for up to
30 seconds. The controller and session page show the wait. Expiry stops recovery and requires manual inspection.
Only acquisition is retried. Board commands are issued once. The job report records `board_lock_retries` and,
on timeout, `board_lock_timeout`.
It is released before the DAQ session starts. Pass the same option to mznctl and use `flock -n <file>` around vendor
utilities. Existing session launchers must be configured to pass the option before enabling concurrent monitoring.
