# daqctl.py: check the boards and take runs

This page describes the four actions of `daqctl.py`, their options and their results.
Read it when you need an option that the run-control README does not show, or when an action stops.

[Back to the run-control README](../README.md) · If a word is new to you, look it up in the [glossary](../../docs/glossary.md).


## The four actions

| Action | What it does |
|---|---|
| `status` | Reads every board and reports whether it is ready |
| `prepare` | Initializes the HR-TDC boards that are not ready |
| `reconfig` | Reloads every AMANEQ base FPGA from flash, then prepares |
| `run` | Takes a run, or a whole session with `--webctl` |

The *base FPGA* is the FPGA of the AMANEQ board itself, as opposed to the FPGAs on its mezzanines.
*Flash* is the memory on the board that keeps the firmware while the power is off.


## Set up the commands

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

The values to replace:

- `<work-dir of amaneq/build-control-tools.sh>`: the directory in which `amaneq/build-control-tools.sh` built the board tools.
- `<new-dir>`: a new directory for the result (see [Rules for every action](#rules-for-every-action)).
- `<E88 run number>`: the number of the run to take.

The board tools read and write board *registers* over RBCP (see the glossary).


## Rules for every action

The boards are listed in the *setup file*.
It is `config/local/setup.yaml` (template: `config/setup.yaml.example`); pass another one with `--manifest`.

- Every entry of `data_sources` needs a board entry of the same name under `operational_control.boards`.
- Exactly one board has the role `receiver`.
- A board whose `link_mask` is `null` is reported but never counts as linked.
  So `status` shows its link registers, and `prepare` and `run` stop.

`<new-dir>` must not exist.
`report.json` there records the result, every command, and every response.

Any unexpected response stops the action.
Nothing is retried, reset, or repaired automatically.


## Check the boards: status

`status` checks for every board:

- the host route and MAC address (the network hardware address of the board),
- the firmware identity,
- the links,
- for HR-TDC boards, the receiver enable and the DDR alignment (whether the data input from the mezzanines is initialized).

Board preparation checks the route/source and firmware registers directly.
It does not require a cached ARP entry (the host's table of the MAC addresses it has seen) or a matching configured MAC address.
So a replacement board can use the same endpoint.

It also checks that the root HBF is off: the heartbeat state of the MIKUMARI root.

A missing or FAILED neighbor entry (for example left while a board was off) is probed once with `ping` and checked again.


## Prepare the boards: prepare

`prepare` runs `initialize` only on HR-TDC boards that are not ready.
Afterwards it checks the success messages and the state.

After power-up or a reset, run `status` and, if needed, `prepare`.


## Reload the AMANEQ boards: reconfig

Use `reconfig` when the data of an HR-TDC mezzanine is shifted by whole heartbeat frames.

`reconfig` reloads every AMANEQ base FPGA from flash and then prepares, without touching the crates.

### What reconfig does

1. It first reads every board (identity and links) and checks that the root HBF is off.
   A board that does not answer stops it before any request.
2. The root goes first.
   Every MIKUMARI link drops while it reloads; the action waits until the root identity and the links of every board are back.
3. Then every other board is reloaded.
   Reloading an HR-TDC base resets the logic of its mezzanines (forced reset), but does not reload them from flash.
4. It waits until every identity and link is back (`--reconfig-wait`, 60 s each).
5. Then it initializes the HR-TDC boards as `prepare` does.

The report records the requests and how long each wait took (`reconfig`).
It keeps every request as it is sent (`reconfig.requests`, with the error of a failed one), so the progress is recorded also when the action stops.

### How reconfig stays safe

Only identity, link and HBF registers are read while the boards reload, never a mezzanine.
A mezzanine that is still loading does not answer the bus bridge (the path through which the board reaches its mezzanines).
The bus controller of its board then stops until a power cycle.

The reply to a reconfiguration request usually times out, because the board is already reloading.

A bus error means the bus controller of that board is stuck:

- the board gets no more requests and is not waited for,
- the other boards go on and are prepared,
- the action ends with `FAIL_STOP` naming the board, which needs a power cycle (`reconfig.stuck`).

A stuck root stops the action at once.

The board-access lock (`--board-lock`) is held from the first read to the end of the preparation.
So the scaler monitor does not read a board while it reloads (see [Sharing board access with the scaler monitor](#sharing-board-access-with-the-scaler-monitor)).

### Reload the mezzanines too: --reconfig-mzn

`--reconfig-mzn <reconfig_mzn>` also reloads the HR-TDC mezzanines from flash through the bus bridge.
Both mezzanines are reloaded before the base, one at a time with a pause (`--mzn-gap`, 5 s).

It is not the default.
A mezzanine starts reloading about 150 ns before it answers the bridge, and on some boards it does not answer at all.
Then the bus controller of the base waits until a power cycle.

Use it only when the flash contents must be loaded again, for example after an uncorrectable SEM error.
SEM (soft error mitigation) is the part of the FPGA that finds and corrects radiation-induced errors in its configuration.
Otherwise reload the mezzanine over JTAG (the programming port of the FPGA) instead.

With `--reconfig-mzn`, `--skip-mzn-reconfig <board>` (repeatable) leaves the mezzanines of that HR-TDC board out.
Its base is still reloaded.


## Take a run: run

### What run does

`run` requires every board ready and the root HBF off.
Then it:

1. enables the Receiver record output (the output of the trigger receiver board),
2. starts `nestdaq/scripts/run-timeframe-chain.py --live`,
3. switches the root HBF on for the capture and off at the end,
4. checks that the HBF is off again,
5. restores the Receiver record output.

By default `run` builds time frames from all boards (a *timeframe run*).
`--builder separate-stf` uses the older one-file-per-board layout.

The run number is given explicitly.
The data file is `runXXXXXX.dat` (six digits) in the storage directory, and an existing file is never overwritten.

### Take runs from the controller page: --webctl

`run --webctl 127.0.0.1:<port>` takes the run from the web controller instead of a fixed `--seconds` capture:

1. initialize the devices,
2. press RUN and STOP as often as needed (change the run number in the page between runs),
3. press END to finish.

The Receiver output stays enabled for the whole session and is restored afterwards, as in a normal run.

The session page starts such a session for you; see the [session page](session-page.md).

### Write filtered files

These options apply to a timeframe run.
The filters read the *side output* of the TimeFrameBuilder; see [online-filter/README.md](https://github.com/jparc-saphire/nestdaq-filter/blob/7200d4e0514fee9048345c15dfd966461b5f5e8b/README.md).

- `run --sc-filter-prescale N --e88-param <e88param>/<series>/index.txt` also writes `runXXXXXX_sc.dat`.
  It holds the time frames kept by the SC coincidence filter, with an unbiased prescale of 1 in N.
- `run --prescale-filter N` writes `runXXXXXX_ps.dat` with the plain prescale (1 of N time frames) instead.

A timeframe run with no side-output filter (and without `--no-file`) still starts.
But it prints a warning and records it under `warnings` in the report.
Take data with at least `--prescale-filter N`.

Build the filter first using the [FairMQ device instructions](https://github.com/jparc-saphire/nestdaq-filter/blob/7200d4e0514fee9048345c15dfd966461b5f5e8b/docs/online-operation.md).

### Run a live monitor

- `run --analyzer-http ADDR:PORT` runs a local live monitor.
- Alternatively `--dqm-bind IPV4:PORT` exports the sampled stream for a remote monitor.

Both use a dedicated output with or without recording.
Set `--monitor-prescale N` to offer one in N frames (default 32).

Rebuild TimeFrameBuilder first.
See [the chain documentation](../../nestdaq/docs/run-timeframe-chain.md#watch-the-data-live) for sampling limits and setup.

### Run without the main file: --no-file

`run --no-file` omits the main FileSink.
Filters are skipped unless requested with `--filter-without-file`.

### Other options of run

- `--allow-untagged`: a test; see [Release check](#release-check).
- `--hul-trgctl hul/trigger/trgctl.py`: read the HUL firmware version for the run list.
  It needs `HUL_TRIGGER_IP`; see [config/hul-trigger.env.example](../../config/hul-trigger.env.example).
- `--hul-state <dir>`: where `trgctl.py --state-dir` leaves the last parameter files written.

### Check the HR-TDC mezzanines: --mezzanines

`status` and `run` also take `--mezzanines <config> --mzn-reader <read_mzn_register>`.
They read the HR-TDC mezzanines' firmware version and control register (read only, see [the mezzanine settings](../../amaneq/docs/mezzanine-settings.md)).
The readings go to the report and the run list entry.

`run` refuses when a polarity inversion named in the configuration is not set.
A polarity inversion is a mezzanine setting that inverts the input signals.
`run` also warns when a firmware version is not the expected one.

With `--mzn-writer <write_mzn_register>`, `run` instead sets the inversions when they are the only difference.
It does so as `mznctl.py set` does, reads them back, and checks again.
It still refuses for anything that writing cannot fix (firmware without inversion, an incomplete configuration).

Reloading the mezzanine FPGAs (a power cycle) clears the inversion.
So this saves the separate `mznctl.py set` before the next session.

Give reader and writer wrappers that take the shared board-access lock.


## Read the result

Every action prints a summary and writes it, with every command and response, to `<new-dir>/report.json`.

`status`, `prepare` and `reconfig` end with `READY`, or with `FAIL_STOP` and an `error` when they stop.

For `status`, `READY` means that every board answered, every link is up and the root HBF is off.
Whether each board is ready to take data is in `ready` under `boards`.

A run ends with one of these results:

| Result | Meaning |
|---|---|
| `CAPTURE_COMPLETED_REQUIRES_DECODE` | The processes ended normally and data can exist |
| `NO_DATA` | The session ended without data |
| `NO_FILE` | A `--no-file` session |
| `FILTER_ONLY`, `FILTER_INCOMPLETE` or `NO_DATA` | A filter-only session |

`CAPTURE_COMPLETED_REQUIRES_DECODE` means the data file of the run number is there, or (with `--webctl`) RUN was pressed at least once (`runs_started`).
If the run number was changed in the page, the file has another name and `note` says so.
Check the data with the tools in [tools/](../../tools/README.md) before trusting it.

`NO_DATA` means no RUN was pressed in the web controller, or a fixed capture wrote no file.
`data_file_exists` and `data_file_bytes` are recorded in both cases.

Filter-only sessions report their result based on worker summaries, without verifying file contents.
A `--no-file` session also records `runs_started`.


## Release check

`run` starts only from a clean tagged checkout of this repository:

- HEAD is exactly on a tag,
- there is no local change. Untracked files and modified or moved submodules count; ignored files such as `build/` and `config/local/` do not.

The check comes before any board is touched.

`--allow-untagged` starts a test anyway.
`report.json` and every run list entry then say `allowed_untagged: true` and list the problems.

`status` and `prepare` are never refused.
Replays are not refused either, but their entries record the release too.

`run-timeframe-chain.py --live` applies the same check when it is started directly.


## Sharing board access with the scaler monitor

The mezzanine scaler collector is a monitor that counts the hits on every channel of the HR-TDC mezzanines (see [the mezzanine scaler monitor](../../amaneq/docs/scaler-monitor.md)).
When it is enabled, pass `--board-lock <file>` to daqctl, using its configured lock path.

The lock covers board inspection, mezzanine surveys and preparation.
Manual commands fail immediately if it is busy.
It is released before the DAQ session starts.

Pass the same option to mznctl and use `flock -n <file>` around vendor utilities.
Existing session launchers must be configured to pass the option before enabling concurrent monitoring.

For automatic reconfiguration the session server sets `E88_AUTO_RECONFIG=1` on the job.
Forward this environment variable through any wrapper.
Before any board access, daqctl retries a busy lock every half second for up to 30 seconds.

The controller and session page show the wait.
Expiry stops recovery and requires manual inspection.

Only acquisition is retried; board commands are issued once.
The job report records `board_lock_retries` and, on timeout, `board_lock_timeout`.
