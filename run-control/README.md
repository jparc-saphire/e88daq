# run-control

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
- `session-server.py` serves a small page (loopback only, behind the password-protected proxy of the experiment portal) that
  starts such a `--webctl` session with an explicit run number and shows the result of the last one. Choose the recording mode before starting a session.
  **Filter only** is selected by default. Check **Save main file** beside it to select full recording
  with the normal previous filter settings. Leaving it unchecked in **Filter only** passes `--filter-only-qa`
  to daqctl. It requires an existing `--e88-param` index in the session command and starts `b2tt-sc-qa`
  with 10 workers, prescale 100, slope 8.0003242, 500 records with the drift fit of the filter, a gate of [−1150, −1000] ns and decision windows
  of 10 ns (SC), 16 ns (MRPC) and [−5, 20] ns (warm-up). This overrides any previous filter selection or windows.
  The controller shows the total received by the filter sinks and their activity over the last ten seconds.
  The filter can be adjusted between runs, but cannot be turned off in this mode. **Do not write data files**
  skips both outputs. End the session before changing the recording mode. For the controller page of the running session it also answers `recording.json` (whether the session
  saves data, and the run file the FileSink writes now with the bytes it received and the seconds since data last arrived, read
  from the session's `FileSink.log`; the run file itself is not looked at while it is written, because on a network file system a
  stat of a file being written makes the client write it out and the FileSink's next write then waits for the server), `run-settings.json` / `run-settings` (the side-output filter for the next RUN;
  changes are logged in `run-settings.jsonl` of the session directory), and `run-comment.json` / `run-comment` (the run comment,
  one line of at most 255 bytes, used from the next RUN: the FileSink writes it into the header and trailer of the run file and
  the run hook records it in `hooks.jsonl`; changes are logged in `run-comments.jsonl`). `run-comments.json` lists every comment set from the page in all session directories (newest first, at most 500, with the session and its run number) for the **COMMENTS...** window of the controller page, where a comment can be edited and an earlier one picked with **USE**. Both JSON answers also give `latest`, the
  newest entry of these logs over all session directories, for the LATEST buttons of the controller page. Before starting it checks that no session or other board-touching process is running and that the
  run file does not exist. The command it runs is set in `config/local/session.env` (template: `config/session.env.example`).
  When no session is running, the **Prepare boards** button runs `SESSION_PREPARE_COMMAND` (normally `daqctl.py prepare`) with
  the same checks, in a new `<date>-prepare` directory, and shows its result and the boards that are not READY (also as
  `prepare.json`). No session can start while it runs. Without `SESSION_PREPARE_COMMAND` the button is not shown.
  The **Reconfigure all AMANEQ boards** button, below the session form because a session does not need it, runs `SESSION_RECONFIG_COMMAND` (normally `daqctl.py reconfig`) the same way,
  in a `<date>-reconfig` directory, after a confirmation dialog, and shows its result (also as `reconfig.json`). Sessions,
  Prepare boards and the reconfiguration exclude each other. Without `SESSION_RECONFIG_COMMAND` the button is not shown.
- The session page refreshes itself: every 3 seconds it reads `page-state.json` (a signature of the session and prepare state, and the run
  number to propose). When a session or a prepare starts, becomes ready, or ends, the page is reloaded. The proposed run number is updated
  while the operator has not edited the field; a hand-edited number is never overwritten (a hint shows the latest proposal). A start that
  accepted a proposal which is no longer the latest is refused, so a page left open cannot start a run with a number that was used meanwhile.
- A new session starts the side-output filter with the settings last set from the page in any session (kind and prescale factor,
  from `run-settings.jsonl` of the session directories), not with the values of the session command. The start form shows them
  and warns when the filter is off. The server appends `--initial-filter-settings KIND:N` to the session command (or fills
  `{filter_settings}` where the template has it), except for a session without data files. The launcher writes it to the settings
  file the filter device reads at every RUN; the device itself still starts as `--sc-filter-prescale` or `--prescale-filter` says, and
  the output file names follow that start. Settings the session cannot run (a kind that needs `--e88-param` when none is given, or a
  malformed record) are ignored with a warning, and the session command's values are used. When nothing was set from the page yet,
  the session command's values are used.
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

## Disk guard

On hard disks a process that reads while a run is written cuts the write speed to a fraction. `disk-guard.py` runs on the host
that holds the data disk and reports, while a run is being taken, the processes of its user that have files open there, with how
much they read and write. It only reports: no process is signalled.

```bash
run-control/disk-guard.py --data-dir <data dir> --watch <mount point of the data disk> \
    --log <state dir>/disk-guard.jsonl --status <state dir>/disk-guard.json
run-control/disk-guard.py --data-dir <data dir> --watch <mount point> --once --assume-active   # who would be reported now
```

- A run is being taken while the run mark `.daq-active` is in the data directory (see Run list entries), or while the newest
  `runNNNNNN.dat` was modified within `--recent` seconds (10): the FileSink may still be writing out after STOP.
- `--watch` names every directory on the same disks (repeat it); open files under them count. The default is the data directory.
- Events (stdout, and one JSON object per line in `--log`): `run-start`, `reader` (a process first seen during the run, with its
  files), `readers` (every `--summary` seconds: read and write rates from `/proc/<pid>/io`, cache hits included) and `run-end`
  (every process seen, with the bytes it read and wrote). `--status` holds the current state for a status page.
- Not seen: processes of other users (their `/proc` cannot be read) and readers on other hosts through a network file system;
  the writing of the run itself arrives there through the file server and is not a process of the user.

## Run list index

`python3 run-control/runlist-index.py DATA_DIR [--readme] [--force]` reads the run list entries under `DATA_DIR/runlist/` and writes
`runlist/index.md` and `runlist/index.tsv`: one row per run with its type, trigger, boards, file, size and state. With `--readme` it also
writes a `README.md` in `DATA_DIR` that explains the layout. Existing files are not replaced without `--force`. The index is not
updated automatically; run it after a run or a session to refresh it.

The script also checks the entries against the files and lists the problems at the end of the index: a run file that is missing, a size
that differs from the entry, an entry saying there is no file while a file exists, a file without an entry, an entry that cannot be
read, and runs that have other records (`runNNNNNN.*.yaml`) of the same run number.

## Run list entries

Every RUN of a session creates `<data-dir>/runlist/runNNNNNN.yaml`, and every STOP completes it. The fields follow the run list
template of the analysis side (`schema_version` 1: `run`, `beamtime`, `trigger`, `daq`, `file`, `quality`, `record`). A value that is
not known is the string `UNBOUND`, never empty and never a guess; what the shift writes (run type, beam time kind, quality) stays
`UNBOUND` here. An entry is written to a temporary file and renamed, and an existing entry is never overwritten.

- `record.status` is `PARTIAL` from RUN until the run ends and `COMPLETE` after. `run.stop_reason` is `normal` for a STOP,
  `manual` when the session was stopped by a signal during a run, and `error` when it failed; the entries still `PARTIAL` when the
  session ends are completed that way. `record.missing_required` lists the required fields that are still `UNBOUND`.
- `release` is the tag and commit of this repository, the commits of the submodules, and whether the run was allowed from an
  untagged or modified checkout. `daq.software` holds the SHA-256 of the NestDAQ programs and the prefix copy manifest.
- `snapshot` lists the configuration actually used, copied into `runNNNNNN.snapshot/` with the SHA-256 of every file: the setup file,
  the E88 parameter index and the files it selects for the run number (`--e88-param`), the filter settings, the HUL trigger
  parameter files named by `--hul-state`, a dump of the session Redis (the topology, `run_info`, and the parameters), and the board
  status read before the session (`--preflight`, written by `daqctl.py run`).
- `daq.samplers` has one row per data source: the address, the femId, the role and TDC type, the firmware identity read from the board, and
  whether its links were ready. `trigger.hul_trigger.firmware` is the HUL firmware version (`--hul-trgctl`, a read only access), and its
  parameter files are named from the last `trgctl.py write` (`--hul-state`; writes made by hand with the upstream programs are not seen).
- `file` names the run file. The FileSink writes the trailer and closes the file a moment after STOP, so the size and the SHA-256 are
  filled in later by a detached process that waits until no process has the file open for writing (the entry shows
  `sha256_state: pending` until then). It reads the whole file again at the lowest CPU and disk priority and gives way to the DAQ:
  it pauses while a run is being taken and resumes after, so with runs back to back the hash advances between runs.
- A run is marked in the data directory by `.daq-active` (JSON: token, session, host, time). The RUN hook writes it before the data
  flow starts (sessions that write run files only); it is removed when the FileSink has closed the run file (by the hasher of that
  run), when a run ends without a run file, and when the session ends. A mark older than 24 hours is ignored as left over by a
  crash. The hasher checks it every 32 MiB, and also pauses while a run file of another run is open for writing (the hashers of
  other runs, which only read their files, do not count). Other programs that read the
  data disk can look at the same mark to stay off the disk during a run. If that process is lost, `python3 nestdaq/lib/runrecord.py hash <entry>` does it by hand.
- A failure to record never stops a run: it is listed in `record.problems`, and in the hook record of `hooks.jsonl`.
- Not recorded yet: the mezzanine settings of the HR-TDC boards (bypass, ToT filter), slow control, the scan of the
  run file (`file_scan`), and the shift's selections before a run (the run cannot be refused for missing ones yet).

### Optional run summary in Google Sheets

With E16_SOURCE=export the run hook saves the observed E16 number at RUN when the local
export is fresh (within three seconds) and RUNNING. Otherwise it stays UNBOUND.
An independent worker can mirror run list entries in either recording mode. It never opens
the data files or sends snapshots. No Google credentials are needed by the DAQ.

Enable the Sheets API in Google Cloud. Choose one authentication method.
Keep COPY_ID (the spreadsheet ID), the tab ID (--gid) and credential paths outside Git.

**Personal account.** Use a private Linux account with a local browser and read access to
the run list. Never leave personal credentials on a shared DAQ login. Install PyYAML and
google-auth-oauthlib in a separate virtual environment. Configure the OAuth consent screen,
add the user as a test user for external testing and download a Desktop app OAuth client
JSON as CLIENT. Set TOKEN to a new path in a private directory outside the checkout.

```sh
python3 run-control/run_sheet.py --spreadsheet "$COPY_ID" --gid 0 --login "$CLIENT" --token "$TOKEN"
```

For a private remote login, forward the same free loopback port on both machines
with `ssh -L localhost:PORT:localhost:PORT USER@HOST` (replace the placeholders).
Add `--login-port PORT` to the login command on the remote machine. Open the
newly printed localhost URL on the local computer within five minutes. It redirects
to Google. Unrelated requests do not end the wait. Check the terminal for the final result. Keep that terminal open
and private. The token remains on the remote machine. Anyone able to use that
remote OS account could use the grant.

Select the intended editor account in the browser. This setup step does not read or write
the spreadsheet. The token file is private to the OS user and includes the destination ID
and tab. The worker rejects other destinations. This is an application check only. The
Google Sheets scope allows access to all spreadsheets available to the account. Protect
the file accordingly. The Google client refreshes access automatically while the grant
remains valid. External projects in Testing have a seven-day refresh token lifetime for
this scope. If revoked or expired, authorize again to a new path and restart the worker.
See [Google's expiration rules](https://developers.google.com/identity/protocols/oauth2#expiration).

**Service account.** Alternatively, share only the copy with a dedicated service account
as Editor. Keep its key private outside Git and use --key instead of --token below.

**Preview.** Set RUNLIST to the runlist directory and FIRST to the first run approved
for export. Preview a synthetic run list against the copy first. A preview reads the
sheet only if there is a matching local entry. It prints counts without sending the run
fields. Check the row before enabling writes.

```sh
python3 run-control/run_sheet.py "$RUNLIST" --first "$FIRST" --spreadsheet "$COPY_ID" --gid 0 --token "$TOKEN"
```

Append --apply for one pass or --apply --watch to check for changes every five seconds.
Use one writer per copy. Keep rows in place and avoid simultaneous edits to the output cells
between its read and update. The worker matches B by run number, or takes the next prepared
row with an ID in A after the last used run. It fills only empty B (run), C (E16), D (start),
G (DAQ comment as literal text) and, on completion, E (stop). Times are JST. Review comments
for sharing before enabling this feature. Existing formulas, presets and manual notes are
left alone. Prepare more numbered rows before the sheet fills. Watch mode retries failures
after a minute in run order. Restarting rechecks entries from FIRST, including completed runs
missed during downtime. A header mismatch, duplicate run or unavailable row requires manual
correction. Run once without --watch for diagnostics.

### Optional Discord data-taking notifications

Use one independent worker per channel. It watches the same run list every five seconds,
even if the Sheets workers are offline. It needs only Python and PyYAML. It never opens
data files or uses the DAQ network. No change to the DAQ release is needed for this worker.

Create an incoming webhook for the intended channel. On a private terminal, set HOOK
to a new file path in a private directory outside Git. Paste the URL at the hidden prompt.
Do not put it in the command line or a unit file.

```sh
python3 run-control/run_discord.py --configure "$HOOK"
python3 run-control/run_discord.py "$RUNLIST" --first "$FIRST" --comments
```

The second command only previews messages locally. Choose FIRST as the first authorized
run. Review who can see DAQ comments before including --comments. Keep the same STATE
path on persistent local storage for every restart of a given channel.

```sh
python3 run-control/run_discord.py "$RUNLIST" --first "$FIRST" --comments --webhook "$HOOK" --state "$STATE" --watch --apply
```

Both events include the filter and unbiased sampling factor recorded at run start.
For example, `b2tt-sc-qa` with prescale 100 is displayed as `B2TT-E16 and SC-OR + unbias 1/100`.
START includes E88 and E16 run numbers and the start time in JST. STOP adds the end
time, elapsed time, stop reason and total filtered data size in decimal units. The
worker sums only the run's filter .dat files using the session suffix. It excludes
the main file, marks, timing sidecars and worker summaries. It reads file metadata
only after STOP and waits for the worker summaries and a two-second settling period.
A pending size is updated on the same STOP message. Missing outputs are marked
incomplete after five minutes. The filter-only QA preset expects ten workers.
For older entries without a worker count outside this preset, the highest observed
worker index determines the expected set. Unknown E16 numbers are marked explicitly. Comments
are limited to one embed field and mentions are disabled. After downtime or for short
runs both events can arrive together. Discord confirmation is recorded in SQLite after
each post. Rewrites of completed run lists and restarts skip confirmed events.
A lost acknowledgement or a crash between sending and recording can duplicate a post.
The worker observes rate-limit delays and otherwise retries after a minute in run order.
A revoked webhook must be replaced before delivery can resume.

### Sharing board access with the scaler monitor

Pass `--board-lock <file>` to daqctl when the mezzanine scaler collector is enabled, using its configured lock path.
The lock covers board inspection, mezzanine surveys and preparation. Manual commands fail immediately if it is busy.
For automatic reconfiguration the session server sets `E88_AUTO_RECONFIG=1` on the job. Forward this environment
variable through any wrapper. Before any board access, daqctl retries a busy lock every half second for up to
30 seconds. The controller and session page show the wait. Expiry stops recovery and requires manual inspection.
Only acquisition is retried. Board commands are issued once. The job report records `board_lock_retries` and,
on timeout, `board_lock_timeout`.
It is released before the DAQ session starts. Pass the same option to mznctl and use `flock -n <file>` around vendor
utilities. Existing session launchers must be configured to pass the option before enabling concurrent monitoring.

### Ending a stuck session

Use STOP and normal END PROCESS when possible. If a missing or stalled device
prevents shutdown, check **Force** next to **END PROCESS**, then press
**FORCE END PROCESS** and confirm. This interrupts the entire session,
including unselected devices, and may leave incomplete files. The checkbox
starts unchecked. Canceling clears it. No command is sent on cancellation.

The controller posts to `session/force-end` through the session proxy.
The server accepts only the current launcher's identifier from `recording.json`.
The launcher checks its own request file in the session's timeframe directory
and enters the same cleanup as an interrupted session. It attempts to turn off
HBF, sends TERM to its remaining children, and uses KILL for each child that
does not exit within five seconds. Cleanup can take longer than five seconds.
Wait for the session page to show that the session has ended. If the launcher
itself is unresponsive, the request cannot complete. Check the session log.
The session server, launcher and controller must all support this feature.

### Auto sync mode (E16)

Set `E16_STATUS_FILE` in the session server configuration to a trusted local
regular file. The input contract is provisional. The producer must atomically
refresh a JSON snapshot such as `{"state":"STOPPED","run":42}` every second,
including while idle. Only STOPPED and RUNNING are accepted. Never refresh
the timestamp of a stale upstream sample. Without this setting sync is unavailable.

The checkbox is shared across controller pages for the same session, including
other browsers. The session server sends the setting through recording.json
every two seconds when pages poll normally. During a failed read the checkbox
is indeterminate. Only the page that enabled tracking polls E16 and issues
automatic commands. Other pages show the shared setting and the controlling
page's last message. Any page can turn it off. A stale change cannot disable
a newer owner. Enabling on two pages at once grants control to only one.

Keep the controlling page open, select all devices and enable auto increment.
Check Auto sync mode even before E88 is READY. Complete setup manually.
If E16 is already RUNNING when E88 reaches READY, the controller confirms
both observations and starts E88. If both are running it adopts the current
E88 run without another RUN. Arming while E16 is idle leaves an unrelated
manual E88 run alone until E16 runs.

E16 STOP stops the tracked E88 run and leaves the checkbox on. The page
polls once a second and waits for READY and the next E16 run. A higher
run number with a changed start time also detects a missed STOP. The two
fields may arrive separately. A STOP during startup survives until E88
reports RUNNING. A pending command is never resent. Check a transition
that takes more than 90 seconds.

Invalid or stale input, another controller holding the lease, or an
unavailable controller suspends commands. The checked page continues
polling. After an error, a polling gap of at least five seconds or a
lease change, it requires two matching samples less than five seconds
apart with the same owner and a new E88 summary between them. It checks
the next E88 number when READY and the latest number when RUNNING.
The second observation can trigger the transition needed now. The page
does not replay intermediate runs. A recent timeout gets one immediate
retry. A closed controller WebSocket requires reloading the page.
Timeout details show the attempt, browser request stage, elapsed time, last valid
sample age and page visibility. Match the poll timestamp to the session server
access log. The Server-Timing header measures the E16 lookup, including lock
wait. Lookups taking at least 500 ms also generate a slow poll log entry.
An unanswered request alone cannot identify the source of the delay.
E88 keeps its own run numbering. Manual setup and transitions on the
controlling page leave the checkbox on. A manual STOP there waits for the next
E16 run. Uncheck before taking independent manual control from another page.
Closing an observer has no effect. Closing or reloading the controlling page
normally requests disarming without sending STOP. During automatic recovery,
after STOP is sent and before END authorization, a reload of the same tab can
resume the remaining steps. The tab exchanges a single-use key from session
storage for control. The previous owner loses control, and the original
three-minute deadline still applies. Keep the tab open. Closing it during
this interval can leave recovery waiting until timeout. To cancel, explicitly
switch Auto sync off. If tab storage is blocked, leaving requests disarming.
After automatic END the
session server owns recovery until the next session starts. Use the session
page to cancel remaining steps during this interval. If the page disappears without
delivering that request, the other pages show a warning after five seconds
without a poll. They never take over automatically. Uncheck, verify E88,
then enable tracking on the desired page. Both options default to off on Start session.
Under Recording mode select **Auto sync mode (E16)** to arm the first
controller page opened for this session. Complete the initial setup manually.
The optional **Auto reconfig (AMANEQ)** setting follows the controller switch
in both directions for this session. Switching off cancels remaining steps.
A command already issued, including a board job, can still finish.

#### Alarm recovery

Configure the standard **Reconfigure all AMANEQ boards** command and at
least one alarm source before selecting this option.

Set `SESSION_ANALYZER_URL` to the live Online Analyzer ROOT HTTP base URL.
The session server samples it in the background every five seconds during
tracked runs. Sampling requires E16 RUNNING, a fresh E88 RUNNING summary
with all devices selected and a matching successful post-run hook. Leaving
RUNNING discards the observation interval and any outstanding result.
No separate process or Discord connection is required. A stall
means that processed frames in `Summary/analyzer_frames` keep increasing
while `DAQ/B2TT/record_types` entries stay flat for 30 seconds
(`SESSION_B2TT_STALL_SECONDS`, minimum 15). This is a possible SEU.
Normal periods without B2TT records can also meet this condition. Choose an
interval longer than normal quiet periods. A reset, failed read or frozen
frame count interrupts the interval. A new run starts a new observation.
Use the live stream for this DAQ only. Histogram counters cannot identify
the run on their own. Check the B2TT status in the controller.

For SEM or external alarm files set `SESSION_ALARM_DIR`. Use a dedicated private
directory owned by the session account (mode 0700), shared with trusted
publishers running with the same UID and synchronized clocks. These publishers
can cause real board writes. Check their inputs before enabling recovery.
Keep the session server reachable through the same proxy while webctl is down.

* Add `--alarm-dir "$SESSION_ALARM_DIR"` to the live SEM Discord monitor
  with `--apply`. Fresh uncorrectable edges qualify independently of delivery.
* Add `--alarm-dir "$SESSION_ALARM_DIR"` to the live `run_discord.py`
  command with `--apply` to forward automatic job launch and confirmed board
  READY to the **same webhook as RUN START and STOP**. Keep the existing
  state file. Upgrade the SEM worker first so only one worker consumes
  notices. The SEM worker retains its own alarm and clear messages.
  Notices include the original E88 run, trigger and start time. READY
  describes the board job only. Manual jobs are silent. Failed deliveries
  remain queued for retry. A lost webhook response can cause a duplicate.
* Only if the built-in monitor is disabled, from an external B2TT stall detector call
  `python3 nestdaq/lib/auto_reconfig.py "$SESSION_ALARM_DIR" --observed "$ALARM_UNIX_SECONDS"`
  once per new stall using its original timestamp in seconds. Never forward
  reminders, test posts, or clears. Alternatively run the same script with
  `--monitor "$LIVE_MONITOR_URL" --stall-seconds "$STALL_SECONDS"` in place of
  `--observed`. Choose at least 15 seconds. This detector samples every five
  seconds and requires advancing analyzer frames with unchanged B2TT record
  entries in the same generation. A frozen monitor alone cannot trigger it.

Only fresh events (at most 30 seconds old) during a tracked run after arming
qualify. Keep the controller open. It requests STOP, RESET TASK, RESET DEVICE
and END in order. At IDLE the controller must receive authorization from
the session server before sending END. The server then waits for process
exit and continues even if the browser disconnects. Recovery requires clean
hooks, file drain and session report,
HBF off, and a successful reconfiguration with all boards READY. It starts a
new session with the next local run number and the same recording mode.
Only on automatic recovery, the launcher restores the same saved comment
as **LATEST** and verifies it in the new Redis before devices start. A saved
empty comment stays empty. No history leaves the new session unchanged.
The automatic copy adds no history entry. Unsaved edits are excluded.
If the controller was closed, open it again for initialization and RUN.
An open controller reloads, waits for matching service names and device counts,
initializes and follows E16 again. E16 STOPPED leaves E88 READY.
No forced termination is used. A failed check, a stop exceeding three minutes,
a reconfiguration exceeding ten minutes or another alarm within ten minutes
of launching the automatic board job requires manual inspection. Cancelling
before the job is launched does not start this cooldown. Check both DAQs and the session
report before taking over. A repeated alarm can leave E88 running.
Check the session page and the `auto-reconfig-phase` entries in
`sessions.jsonl` for the waiting step, run, trigger, END authorization and
age of the last controller poll. A long gap after END is expected.
Restarting the session server discards an in-progress recovery.

For direct Redis reads, unset `E16_STATUS_FILE` and set `E16_SOURCE=redis`.
Supply `E16_METRICS_HOST`, `E16_METRICS_PORT`, `E16_METRICS_DB` and
`E16_RUN_HOST`, `E16_RUN_PORT`, `E16_RUN_DB` independently. Use only
approved read-only endpoints supporting plain RESP and SELECT without
authentication. Never put credentials in these fields.

The default freshness check reads the `TrgBuilder-0` field of
`metrics:last-update-ns` as Unix nanoseconds. A custom `E16_HEARTBEAT_HASH`
with a different name must use Unix seconds. Verify the producer, clock
alignment and update cadence before enabling sync. The reader rejects future
timestamps and samples older than three seconds. This timestamp tracks
process metrics. State changes are written separately and may lag.
It reads the same device's `metrics:state-id` and `metrics:start_time`
before and after GET of `run_info:latest_run_number`. Only READY (11)
and RUNNING (12) are mapped to STOPPED and RUNNING. Both run number
and start time must change on entry to RUNNING. Other states or inconsistent
reads disarm tracking. Verify the actual ordering before using automatic control.

If socket metrics stop in READY, the sender can opt into
`E16_READY_CLOCK=observation` after verifying the state mapping.
Only for READY (11) with a valid, nonfuture `metrics:last-update-ns`
from the current epoch (at least 10^18 ns), this sets `updated_ns` to
the time immediately before the first successful Redis read. Both samples
must agree on state and start time and the read must finish within three
seconds. This proves only that Redis returned READY. A retained READY
value can outlive its producer. Verify publisher liveness independently
before arming. RUNNING requires fresh process metrics. Test with
`python3 e16_status.py --stream --once` on the sender before forwarding.

For RUNNING, the default `E16_RUNNING_CLOCK=heartbeat` checks the metrics
heartbeat. If its clock has a persistent offset, the producer can opt into
`E16_RUNNING_CLOCK=timeseries` after verifying that the state series uses
Redis insertion time, that Redis and the producer clocks agree and that
the producer uses the device's local time zone. For cron, set this option
in the `redis` object of the private sender configuration. This mode reads
`TS.GET ts:TrgBuilder-0:state-id` between the two state reads. It requires
a matching RUNNING point after the run start second and at most three
seconds old. The sender forwards that point's millisecond timestamp in
nanoseconds. An unavailable, inconsistent, future or expired point yields
no sample. The original heartbeat must still be present, well formed and
nonfuture. Redis timestamps indicate ingestion time. Verify that metrics
are delivered promptly and never replayed before enabling tracking.

### Publish status over an existing NFS share

Run the publisher on the Redis side with Linux and Python 3.8 or later.
Copy only `nestdaq/lib/e16_status.py` and `nestdaq/lib/redis_lite.py` into
the same private directory. Export the six Redis connection variables above.
Use a dedicated NFS directory with one trusted writer. The publisher checks
the working directory mount before contacting Redis. Test a single update
before running the foreground loop.

```bash
python3 e16_status.py --once "$STATUS_DIR"
python3 e16_status.py "$STATUS_DIR"
```

Each successful sample replaces `status.json` atomically with mode 0644.
On failure the old file ages out. Use a local path on the receiving server,
set `E16_SOURCE=export` and set `E16_STATUS_FILE` to the full snapshot path.
This mode checks both file age and the upstream timestamp and retains the
run start value. Restrict write access to the trusted producer, since file
changes can drive run transitions. Keep clocks synchronized and verify
actual observations before enabling tracking. A blocked NFS write can stall
the publisher. Stop the publisher before unmounting.

### Stream status over SSH without a shared filesystem

Use a dedicated key approved for status transfer. Keep the private key
on the producer. Install the two Python files listed above in a trusted
directory on each host. On the receiver, use the session server account
and a separate local directory owned by that account with mode 0700.
The receiver writes only status.json (0600) and a lock in that directory.
Use a verified client address and absolute paths in the receiving account's
authorized_keys entry. Replace the placeholders before installation.

```text
restrict,from="<producer-address>",command="/usr/bin/python3 /absolute/code/e16_status.py --receive /absolute/private/status" ssh-ed25519 <public-key>
```

This key can supply run transitions. Protect it accordingly. Verify the
host key independently. Export the six Redis settings on the producer.
Run the following in Bash with the destination and key variables set.

```bash
set -o pipefail
python3 e16_status.py --stream --once |
  ssh -T -o BatchMode=yes -o StrictHostKeyChecking=yes -o IdentitiesOnly=yes \
    -o ControlPath=none -o ClearAllForwardings=yes -i "$STATUS_KEY" "$STATUS_DEST" e16-status
```

Test with tracking off. Verify the file, timestamp units, clock alignment
and run ordering. For continuous operation omit --once. One SSH session
carries the stream. During continuous transmission the sender waits for
a new sample if the heartbeat is stale or in the future, the state or start
time changes during the read, a running device lacks a start time, or the
timestamp regresses. It emits no data during that gap. A single read
still fails immediately. When the state ID is missing, malformed or outside
11 and 12, the continuous sender keeps the SSH stream open and retries
at the normal one-second cadence. It sends no substitute state or run
number. The last snapshot still expires. Once the state is recognized,
missing or malformed run numbers and heartbeats remain errors.
The receiver drops expired or future frames and waits
for a fresh one. It reports the signed age on stderr. EOF after a dropped
frame returns an error. Malformed input, a sender error or a lost connection
still requires a manual restart. The private cache uses atomic replacement
without per-frame fsync. Check controller state manually after a gap.
A checked controller rechecks both runs when delivery resumes. A disconnected receiver leaves the last file to expire. A blocked
connection can hold the writer lock until it closes. Configure the session
server with E16_SOURCE=export and E16_STATUS_FILE pointing to the received
status.json. Never run both publishers against the same file.

### Keep the SSH sender running with user cron

Put `cron_sender.py`, `e16_status.py` and `redis_lite.py` from
`nestdaq/lib` in a private directory on the authorized producer. Use Linux,
Python 3.8 or later, user cron and a noninteractive SSH key. Verify the
host key and manual transfer first. Stop any manually started stream.
Place a private `sender.json` next to the scripts with the following fields.

- `host` is the short local host name and `uid` is the numeric sender UID.
- `destination` is the SSH account and host in user@host form. The key
  path is `~/.ssh/e16-status`. No password prompts or SSH agent are required
  if the dedicated key is usable without an agent.
- `redis` maps the six Redis environment variables above to strings.
  Include optional timing settings only after checking the source.

Run `python3 cron_sender.py install` as the producer user. The installer
adds one marked entry, preserving unrelated entries. Avoid concurrent
crontab edits. Each minute a tick attempts a nonblocking exclusive flock
in a private host-local directory under /tmp. One supervisor holds the lock
for the full stream lifetime. If either side exits the supervisor stops
the other side. The next minute retries. Missing samples may still disarm
automatic tracking. A locked supervisor does not prove fresh data.

Use `python3 cron_sender.py status` to inspect the lock, cron entry and
log location. Verify arrival separately on the receiver. Run
`python3 cron_sender.py remove` to remove the marked entry and signal
the managed stream to stop. Keep the directory in place until it stops.
The manager never starts the controller or enables automatic tracking.
