# nestdaq

NestDAQ build scripts, run scripts, and E88-specific devices.

## Build NestDAQ (once per host)

Upstream sources are not modified. Their commits are pinned in `../manifests/upstream.yaml`;
sources, build trees, and the install prefix live outside this repository.

```bash
cp config/local.env.example config/local/nestdaq.env   # fill in the paths
set -a; . config/local/nestdaq.env; set +a
nestdaq/scripts/check-prerequisites.sh                  # read-only host survey
nestdaq/scripts/fetch-upstream.sh                       # prints the clone plan
NESTDAQ_FETCH_APPROVED=yes nestdaq/scripts/fetch-upstream.sh --execute
nestdaq/scripts/prepare-nestdaq-source-overlay.sh       # build copy with the Redis subscriber-shutdown and FairMQ link fixes
cmake -DCMAKE_PREFIX_PATH="$NESTDDAQ_PREFIX" -DCMAKE_INSTALL_PREFIX="$NESTDDAQ_PREFIX" \
  -B "$NESTDDAQ_BUILD" -S "$NESTDDAQ_SOURCE_OVERLAY"
cmake --build "$NESTDDAQ_BUILD" --parallel && cmake --install "$NESTDDAQ_BUILD"
nestdaq/scripts/prepare-user-impl-build-copy.sh         # build copy without RHTTP, linked through FairMQ::FairMQ, with patches/nestdaq-user-impl applied
cmake -DCMAKE_PREFIX_PATH="$NESTDDAQ_PREFIX;$NESTDDAQ_FETCH_DIR/uhbook" -DCMAKE_INSTALL_PREFIX="$NESTDDAQ_PREFIX" \
  -B "$NESTDDAQ_USER_IMPL_BUILD" -S "$NESTDDAQ_USER_IMPL_BUILD_COPY"
cmake --build "$NESTDDAQ_USER_IMPL_BUILD" --parallel && cmake --install "$NESTDDAQ_USER_IMPL_BUILD"
nestdaq/scripts/build-devices.sh                        # devices in nestdaq/devices (build/devices)
```

The build copy of nestdaq-user-impl gets the source patches of `patches/nestdaq-user-impl/` (see the README there); a patch that does not
apply exactly to the pinned commit stops the script. One patch makes the TimeFrameBuilder survive a rejected metric write and
recover after its sources fell out of step; another makes the FileSink accept multipart input without a DQM channel and write what is still queued at STOP to the run's file.

## Copy a built prefix to another host

A prefix built once can be copied to the local disk of another host with the same OS and compiler, instead of building it again there:

```bash
nestdaq/scripts/copy-prefix.sh <source-prefix> <new-prefix>     # <new-prefix> must not exist
```

The installed programs search for libraries in `$ORIGIN/../lib64` first and then in the absolute path of the source prefix, and the Boost
libraries are in `lib/`, which `$ORIGIN/../lib64` does not cover. A plain `cp -a` would therefore keep loading Boost from the source prefix.
The script adds a symlink in `lib64/` for every library of `lib/` that `lib64/` lacks, rewrites the source path in text files, checks every program
of `bin/` and library of `lib64/` with `ldd` (the launchers put `<prefix>/lib64:<prefix>/lib` in `LD_LIBRARY_PATH`, which a few programs need), and writes
`SHA256SUMS` and `COPY-MANIFEST.json` in the new prefix. Programs that need ROOT (`TriggerView`) are reported and are not used by the chains.
Start the copy through the launchers with `--prefix <new-prefix>`; build the devices and the online filter against the copy
(`NESTDDAQ_PREFIX=<new-prefix> nestdaq/scripts/build-devices.sh`, `cmake -DCMAKE_PREFIX_PATH=<new-prefix> -DE88_FILTER_BUILD_DEVICES=ON`) so that their
search paths do not point to the source prefix either.

## Run scripts

Normally these are started by `run-control/daqctl.py`, not by hand.

- `scripts/run-timeframe-chain.py` — the default chain. One `AmQStrTdcSampler` → `STFBuilder` per entry of `data_sources`
  in the setup file (for example the Receiver and several HR-TDC boards), all into one `TimeFrameBuilder` → `FileSink`. Each STF holds one heartbeat frame,
  so the TimeFrameBuilder joins the sources by heartbeat-frame number. Output: `runXXXXXX.dat` in the storage directory.
  - `--live` reads the boards in the setup file; `--set-hbfstate` switches the root HBF on for the capture and off afterwards.
  - `--tfb-out-buffer N` (default 10000, about 5 s of time frames; 0 for the FairMQ default of 1000) is the number of messages queued
    on each side between the TimeFrameBuilder and the FileSink, so that a FileSink waiting a few seconds for its disk does not stop the
    TimeFrameBuilder and the sources. It costs memory only while the FileSink is behind (about 0.5 MB per time frame at 1 GB/s).
  - `--sources NAME ...` uses only the named `data_sources` entries, in that order (default: all, in setup order).
    Service names follow the entry names: `hrtdc2` becomes `Hrtdc2Input` → `Hrtdc2STF`.
  - `--replay FILE ... --sender build/devices/StfPartSender` feeds saved STFs instead of boards, one file per selected source
    (prepare the inputs with `tools/replay_timeframe_inputs.py`).
  - `--sc-filter-prescale N --e88-param INDEX` also runs the SC coincidence filter (`../online-filter`, device
    `e88-sc-filter-device`, built in `build/online-filter`; `--sc-filter-exe` gives another path) on the `dqm` side output
    of the TimeFrameBuilder, and a second FileSink (`FilterSink`) writes the kept time frames to `runXXXXXX_sc.dat` next to
    the run file, with `runXXXXXX_sc.marks.tsv` and `runXXXXXX_sc.summary.json`. The run file is unchanged: the TimeFrameBuilder
    sends to the side output only when the filter can take the time frame. The summaries are copied into the chain report.
    `--prescale-filter N` runs the plain prescale (1 of N time frames, content not read, no parameters) the same way and writes
    `runXXXXXX_ps.dat`. One side-output filter per session. Its kind (`sc`, `sc-mrpc`, `sc-mrpc-pairs`, `e16-sc`, `b2tt-sc`, `trigger`, `prescale`, `off`) and N can be changed between runs:
    the filter reads `run-settings.txt` in the output directory at every RUN (written at the start, replaced by the session page;
    `--initial-filter-settings KIND:N` makes the start value the settings of the previous session instead of the filter options),
    the file names keep the suffix of the session, and the summary of each run records the kind and N used.
  - `--webctl ADDR:PORT` starts `daq-webctl` (the NestDAQ web controller) at that address and leaves the state transitions,
    RUN, STOP, the run number, and END to the browser (`http://ADDR:PORT/daq-webctl.html`). The page is `webctl/daq-webctl.html` of this
    directory (given with `--doc-root`; based on the NestDAQ page, MIT License in `webctl/LICENSE-nestdaq`): its state transition
    buttons can be pressed only when every chosen device is in the state the transition starts from (none during a transition, or for
    up to 5 s after a press until the states change; only RESET DEVICE and END PROCESS, with a confirmation, when the devices disagree,
    one is in ERROR, or a transition has not moved for 30 s; none when the page has lost the controller), it colours the cell of the
    current state of each service, shows whether the session saves data (the newest run file and its size, or "NOT SAVING DATA" for a
    `--no-file` session), sets the side-output filter for the next RUN, and sets the run comment. APPLY LATEST applies the filter
    settings applied most recently from the page and LATEST fills in the comment set most recently (press SET to use it), also from
    an earlier session. The last three use the session page
    (`../run-control/session-server.py`) under the same proxy and show "unknown" when it cannot be reached. After END PROCESS, once the session has ended, the page goes to the session page (`session/`) to start the next one. `scripts/webctl-hook.py` runs around
    RUN and STOP: after RUN it waits until every sampler has connected and then switches the root HBF on; before STOP it switches it off
    and holds STOP until the data path is empty: at least 1 s longer than the TimeFrameBuilder's buffer timeout (so that its last incomplete
    time frames are sent), and until every FileSink has logged two once-a-second rate lines with nothing received; at most 60 s, after which
    STOP is published anyway and the hook record has a warning. The devices stay up between the runs of a session, so a time frame still
    queued at STOP would otherwise be written at the start of the next run's file. The FileSinks receive one time frame as one multipart
    message (`--multipart true`), so a STOP never splits a time frame between two files, and at STOP they write what is still queued to
    the run's file before the trailer (`patches/nestdaq-user-impl/0002-filesink-stop-drain.patch`).
    The session ends when every device has exited (END) or on Ctrl-C/SIGTERM, and the HBF is switched off then as well.
    Hook results are in `hooks.jsonl` in the output directory; the post-run record also holds the run number and the run comment.
    The same hooks create and complete the run list entry of every run (`<data-dir>/runlist/runNNNNNN.yaml` with a snapshot of the configuration, see
    `../run-control/README.md`) from `session-context.json`, which the chain writes in the output directory at its start; a failure to record is
    listed in the hook record and never stops the run. `--live` refuses a checkout that is not a clean tag unless `--allow-untagged` is given;
    `--preflight` and `--hul-state` hand the board status and the last HUL parameter files to the entries.
    The run comment is the Redis key `run_info:run_comment` of the session: the FileSink writes it into the header and trailer of
    the run file at RUN (at most 255 bytes). daq-webctl itself cannot set it, so the controller page sets it through the session page. Bind to 127.0.0.1 and reach it through an SSH tunnel
    or the password-protected proxy of the experiment portal.
    `daq-webctl` aborts when a browser drops its WebSocket abruptly; it keeps no state of its own, so the launcher restarts it
    (recorded as `webctl_restarts` in `report.json`) and the devices and the run continue.
  - `--analyzer-http ADDR:PORT` runs the online analyzer (`../online-analyzer`, `nda-replay --follow`) on the run file being
    written and serves its histograms at that address. It only reads the file, at a lower priority than the DAQ processes, so it
    cannot slow the DAQ down. A new run file (a new run number at RUN) gets a new analyzer; the last one keeps serving until the
    next run or the end of the session. If it fails with the E88 parameters (`--e88-param`), it is restarted once without them.
    A failing analyzer or a port in use is recorded in `online_analyzer` of `report.json` and never stops the run.
    The analyzer is started with an address-space limit of 64 GiB (`--analyzer-memory-gb`, 0 for none) and without core dumps, so that
    an analyzer whose memory keeps growing stops by itself instead of being chosen by the kernel's out-of-memory killer on the
    whole host (a live analyzer once reached 350 GB in five hours of damaged data). This applies to `nda-replay` and to the
    `--no-file` analyzer below.
    The page refreshes the displayed histograms every few seconds (Monitoring) and has two buttons at the top: Reset clears the
    histograms and counters, which then fill again from the next time frame, and Restart starts the analyzer again on the same run
    file from its beginning (the page is unavailable for a few seconds; recorded in `online_analyzer` of `report.json`).
  - In every run the launcher also leaves the TimeFrameBuilder's debug lines for incomplete time frames (`#D Output incomplete TF`,
    `#D TFB Fail.`) out of `TimeFrameBuilder.log`: it counts them and writes one summary line per minute. Sources that lose heartbeat
    frames made these lines 5 GB in eight hours; the number of incomplete time frames stays in the online analyzer.
  - `--dqm-bind IPV4:PORT` (with `--no-file`) lets an online monitor on another host see a run that writes no file: a plain FairMQ proxy
    (`fairmq-proxy`, started by the launcher, `DqmRelay.log`) takes the `dqm` output of the TimeFrameBuilder from its same-host socket and pushes it to
    `tcp://IPV4:PORT`; the monitor (`nda-online-monitor --control static --channel-config name=in,type=pull,method=connect,address=tcp://IPV4:PORT`)
    connects to it. No monitor and no ROOT are needed on the DAQ host. The TimeFrameBuilder skips the output when the proxy cannot take it, so a slow
    or absent monitor does not slow the DAQ down. Without `--no-file` the option is ignored, so one command line serves both kinds of run; it excludes
    `--analyzer-http`. The port is open to every host that can reach the address: bind it to a private network.
  - `--filter-without-file` (with `--no-file` and a side-output filter) keeps the filter instead of skipping it: the filter's files are then the only output of the
    run (no run file, no monitor: the filter takes the `dqm` output). `--filter-kind` sets the kind of the filter at the start (`sc`, `sc-mrpc`, `sc-mrpc-pairs`, `e16-sc`, `b2tt-sc`, `trigger`;
    the output files are named after it) and `--filter-workers N` runs N filter devices on the same `dqm` output, each with its own files (`_w1` ... `_wN`) and its own
    unbiased prescale (1 of N of the time frames it receives). One filter of the `sc-mrpc` kinds handles about 0.3 GB/s of time frames; the TimeFrameBuilder skips
    the time frames that no filter can take, so too few workers lose time frames (without a bias). Marks and summaries are written per worker.
  - `--no-file` starts no FileSink, so no run file is written; the TimeFrameBuilder runs with `--discard-output true` and
    discards the time frames. Its error line for every discarded time frame (about 0.1 kB, some 0.7 GB per hour) is left out of
    `TimeFrameBuilder.log`: the launcher counts these lines, writes one summary line per minute, and records the total in
    `log_lines_left_out` of `report.json`. Side-output filters are skipped (recorded as
    `side_filter_skipped`). With `--analyzer-http`, `nda-online-monitor` reads the `dqm` side output instead of a file: the
    TimeFrameBuilder sends to it only when it can take a time frame, so it never holds the DAQ back. The device takes its run number
    when it starts (the session's first run number), answers HTTP only while RUNNING, and may fail without stopping the session.
    Its page has only the Reset button: the device is part of the chain and is not restarted from the page.
  - Every invocation starts its own Redis on 127.0.0.1 (with the RedisTimeSeries module that TimeFrameBuilder needs for metrics)
    and stops only the processes it started.
- `scripts/run-board-chain.sh` — one board: `AmQStrTdcSampler` → `STFBuilder` → `FileSink`.
- `scripts/run-separate-stf.py` — one `run-board-chain.sh` per board and one shared HBF window from the root
  (the older layout with a separate file per board).

## Online analyzer

The online analyzer is the pinned submodule `../online-analyzer`. Build it in `build/online-analyzer` (both executables;
`nda-online-monitor` needs FairMQ from the NestDAQ prefix):

```bash
set -a; . config/local/nestdaq.env; set +a
cmake -S online-analyzer -B build/online-analyzer -DNDA_BUILD_DEVICES=ON \
      -DCMAKE_PREFIX_PATH="$NESTDDAQ_PREFIX" -DBOOST_ROOT="$NESTDDAQ_PREFIX"
cmake --build build/online-analyzer -j
E88PARAM_DIR=<e88param> ctest --test-dir build/online-analyzer
```

The analyzer of a session is the pinned build above; move the pin only between sessions. To try another analyzer version
while a session runs, build it in a clone of your own (branch `dev` or a branch from it) and run it with
`tools/analyzer-dev.py` of that clone: it only reads the run file, so it does not touch the DAQ or the analyzer of the
session, and it can compare its results with those of the pinned build (see `online-analyzer/README.md`, "Developing next to
a running DAQ"). The page of the session's analyzer has a Reset for one browser only, next to the Reset that clears the
histograms for everybody.

## Devices

- `devices/StfPartSender` — sends saved STF multipart messages (one message per line, hex parts) for replay tests.

## Topology

`topology/` will hold the device chains for other board setups (more HR-TDC boards, online analyzer and filter outputs).
